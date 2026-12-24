"""Tenant-scoped repositories enforcing organization, brand, and RBAC isolation."""
from __future__ import annotations

import builtins
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import TenantScope, check_brand_access, require_min_role
from .models import (
    AuditLog,
    Brand,
    CheckRun,
    KnowledgeEntry,
    KnowledgeSource,
    OhlpChunk,
    OhlpVersion,
    Product,
)

__all__ = [
    "AuditRepository",
    "BrandRepository",
    "CheckRunRepository",
    "KnowledgeRepository",
    "OhlpChunkData",
    "ProductRepository",
    "TenantScope",
]


@dataclass(frozen=True, slots=True)
class OhlpChunkData:
    """Chunk payload stored when creating a new OHLP version."""

    section_code: str
    content: str
    section_title: str = ""
    embedding: Sequence[float] | None = None


async def _ensure_brand_in_org(
    session: AsyncSession, scope: TenantScope, brand_id: UUID
) -> Brand:
    if not check_brand_access(scope, brand_id):
        raise PermissionError("Access to target brand is denied for this scope")
    stmt = select(Brand).where(Brand.id == brand_id, Brand.org_id == scope.org_id)
    brand = (await session.execute(stmt)).scalar_one_or_none()
    if brand is None:
        raise LookupError("Brand not found in organization")
    return brand


class BrandRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self, scope: TenantScope) -> builtins.list[Brand]:
        stmt = select(Brand).where(Brand.org_id == scope.org_id)
        if scope.allowed_brand_ids is not None:
            stmt = stmt.where(Brand.id.in_(scope.allowed_brand_ids))
        stmt = stmt.order_by(Brand.name)
        return list((await self._session.execute(stmt)).scalars().all())

    async def get(self, scope: TenantScope, brand_id: UUID) -> Brand | None:
        if not check_brand_access(scope, brand_id):
            return None
        stmt = select(Brand).where(Brand.id == brand_id, Brand.org_id == scope.org_id)
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create(
        self, scope: TenantScope, *, name: str, description: str = ""
    ) -> Brand:
        require_min_role(scope.role, "admin", action="create brands")
        brand = Brand(org_id=scope.org_id, name=name, description=description)
        self._session.add(brand)
        await self._session.flush()
        return brand


class ProductRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(
        self, scope: TenantScope, *, brand_id: UUID | None = None
    ) -> builtins.list[Product]:
        stmt = select(Product).where(Product.org_id == scope.org_id)
        if scope.allowed_brand_ids is not None:
            stmt = stmt.where(Product.brand_id.in_(scope.allowed_brand_ids))
        if brand_id is not None:
            if not check_brand_access(scope, brand_id):
                return []
            stmt = stmt.where(Product.brand_id == brand_id)
        stmt = stmt.order_by(Product.name)
        return list((await self._session.execute(stmt)).scalars().all())

    async def get(self, scope: TenantScope, product_id: UUID) -> Product | None:
        stmt = select(Product).where(
            Product.id == product_id, Product.org_id == scope.org_id
        )
        if scope.allowed_brand_ids is not None:
            stmt = stmt.where(Product.brand_id.in_(scope.allowed_brand_ids))
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def create(
        self,
        scope: TenantScope,
        *,
        brand_id: UUID,
        name: str,
        inn: str = "",
        reg_number: str = "",
        drug_class: str = "UNKNOWN",
        stopwords: Sequence[str] = (),
    ) -> Product:
        require_min_role(scope.role, "reviewer", action="create products")
        await _ensure_brand_in_org(self._session, scope, brand_id)
        product = Product(
            org_id=scope.org_id,
            brand_id=brand_id,
            name=name,
            inn=inn,
            reg_number=reg_number,
            drug_class=drug_class,
            stopwords_json=list(stopwords),
        )
        self._session.add(product)
        await self._session.flush()
        return product

    async def update_stopwords(
        self, scope: TenantScope, product_id: UUID, stopwords: Sequence[str]
    ) -> Product:
        require_min_role(scope.role, "reviewer", action="update product stopwords")
        product = await self.get(scope, product_id)
        if product is None:
            raise LookupError("Product not found in tenant scope")
        product.stopwords_json = list(stopwords)
        await self._session.flush()
        return product

    async def create_ohlp_version(
        self,
        scope: TenantScope,
        product_id: UUID,
        *,
        version_label: str,
        raw_text: str,
        effective_date: date | None = None,
        source_filename: str = "",
        chunks: Sequence[OhlpChunkData] = (),
        activate: bool = True,
    ) -> OhlpVersion:
        require_min_role(scope.role, "reviewer", action="upload OHLP versions")
        product = await self.get(scope, product_id)
        if product is None:
            raise LookupError("Product not found in tenant scope")
        version = OhlpVersion(
            org_id=scope.org_id,
            product_id=product.id,
            version_label=version_label,
            effective_date=effective_date,
            source_filename=source_filename,
            raw_text=raw_text,
            uploaded_by_user_id=scope.user_id,
        )
        self._session.add(version)
        await self._session.flush()
        for chunk in chunks:
            self._session.add(
                OhlpChunk(
                    org_id=scope.org_id,
                    ohlp_version_id=version.id,
                    section_code=chunk.section_code,
                    section_title=chunk.section_title,
                    content=chunk.content,
                    embedding=list(chunk.embedding) if chunk.embedding is not None else None,
                )
            )
        if activate:
            product.active_ohlp_version_id = version.id
        await self._session.flush()
        return version

    async def list_ohlp_versions(
        self, scope: TenantScope, product_id: UUID
    ) -> builtins.list[OhlpVersion]:
        product = await self.get(scope, product_id)
        if product is None:
            return []
        stmt = (
            select(OhlpVersion)
            .where(
                OhlpVersion.org_id == scope.org_id,
                OhlpVersion.product_id == product.id,
            )
            .order_by(OhlpVersion.created_at.desc())
        )
        return list((await self._session.execute(stmt)).scalars().all())

    async def get_ohlp_chunks(
        self, scope: TenantScope, ohlp_version_id: UUID
    ) -> builtins.list[OhlpChunk]:
        stmt = (
            select(OhlpChunk)
            .join(OhlpVersion, OhlpChunk.ohlp_version_id == OhlpVersion.id)
            .join(Product, OhlpVersion.product_id == Product.id)
            .where(
                OhlpChunk.org_id == scope.org_id,
                OhlpChunk.ohlp_version_id == ohlp_version_id,
                OhlpVersion.org_id == scope.org_id,
                Product.org_id == scope.org_id,
            )
        )
        if scope.allowed_brand_ids is not None:
            stmt = stmt.where(Product.brand_id.in_(scope.allowed_brand_ids))
        stmt = stmt.order_by(OhlpChunk.section_code)
        return list((await self._session.execute(stmt)).scalars().all())


class KnowledgeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def _visibility_clause(self, scope: TenantScope) -> Any:
        org_conditions: list[Any] = [
            KnowledgeEntry.scope == "org",
            KnowledgeEntry.org_id == scope.org_id,
        ]
        if scope.allowed_brand_ids is not None:
            org_conditions.append(
                or_(
                    KnowledgeEntry.brand_id.is_(None),
                    KnowledgeEntry.brand_id.in_(scope.allowed_brand_ids),
                )
            )
        return or_(KnowledgeEntry.scope == "global", and_(*org_conditions))

    async def list_visible(
        self,
        scope: TenantScope,
        *,
        source: KnowledgeSource | None = None,
        brand_id: UUID | None = None,
        rule_id: str | None = None,
    ) -> builtins.list[KnowledgeEntry]:
        stmt = select(KnowledgeEntry).where(self._visibility_clause(scope))
        if source is not None:
            stmt = stmt.where(KnowledgeEntry.source == source)
        if brand_id is not None:
            if not check_brand_access(scope, brand_id):
                return []
            stmt = stmt.where(
                or_(
                    KnowledgeEntry.scope == "global",
                    KnowledgeEntry.brand_id.is_(None),
                    KnowledgeEntry.brand_id == brand_id,
                )
            )
        stmt = stmt.order_by(KnowledgeEntry.created_at.desc())
        rows = list((await self._session.execute(stmt)).scalars().all())
        if rule_id is not None:
            rows = [row for row in rows if rule_id in (row.rule_ids_json or [])]
        return rows

    async def get_visible(
        self, scope: TenantScope, entry_id: UUID
    ) -> KnowledgeEntry | None:
        stmt = select(KnowledgeEntry).where(
            KnowledgeEntry.id == entry_id,
            self._visibility_clause(scope),
        )
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def add_approved(
        self,
        scope: TenantScope,
        *,
        case_id: str,
        rule_ids: Sequence[str] = (),
        brand_id: UUID | None = None,
        party: str = "",
        case_date: date | None = None,
        fine_rub: int | None = None,
        url: str = "",
        short_quote: str = "",
        content: str = "",
        original_text: str = "",
        embedding: Sequence[float] | None = None,
    ) -> KnowledgeEntry:
        require_min_role(scope.role, "reviewer", action="approve knowledge entries")
        if brand_id is not None:
            await _ensure_brand_in_org(self._session, scope, brand_id)
        elif scope.allowed_brand_ids is not None:
            raise PermissionError("Brand-restricted scope must specify an assigned brand")
        entry = KnowledgeEntry(
            scope="org",
            org_id=scope.org_id,
            brand_id=brand_id,
            source="approved",
            case_id=case_id,
            party=party,
            case_date=case_date,
            fine_rub=fine_rub,
            url=url,
            rule_ids_json=list(rule_ids),
            short_quote=short_quote,
            content=content,
            original_text=original_text,
            embedding=list(embedding) if embedding is not None else None,
            created_by_user_id=scope.user_id,
        )
        self._session.add(entry)
        await self._session.flush()
        return entry


class CheckRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def create(
        self,
        scope: TenantScope,
        *,
        source_kind: str,
        creative_sha256: str,
        is_compliant: bool,
        critical_count: int = 0,
        report_json: dict[str, Any] | None = None,
        brand_id: UUID | None = None,
        product_id: UUID | None = None,
        ohlp_version_id: UUID | None = None,
        waiver_note: str | None = None,
        raw_expires_at: datetime | None = None,
    ) -> CheckRun:
        resolved_brand_id = brand_id
        if product_id is not None:
            product = await ProductRepository(self._session).get(scope, product_id)
            if product is None:
                raise LookupError("Product not found in tenant scope")
            if resolved_brand_id is None:
                resolved_brand_id = product.brand_id
            elif resolved_brand_id != product.brand_id:
                raise ValueError("Product does not belong to the specified brand")

        if ohlp_version_id is not None:
            stmt = (
                select(OhlpVersion, Product)
                .join(Product, OhlpVersion.product_id == Product.id)
                .where(
                    OhlpVersion.id == ohlp_version_id,
                    OhlpVersion.org_id == scope.org_id,
                    Product.org_id == scope.org_id,
                )
            )
            row = (await self._session.execute(stmt)).one_or_none()
            if row is None:
                raise LookupError("OHLP version not found in tenant scope")
            version, version_product = row
            if not check_brand_access(scope, version_product.brand_id):
                raise PermissionError("Access to target brand is denied for this scope")
            if product_id is not None and version.product_id != product_id:
                raise ValueError("OHLP version does not belong to the specified product")
            if resolved_brand_id is None:
                resolved_brand_id = version_product.brand_id
            elif resolved_brand_id != version_product.brand_id:
                raise ValueError("OHLP version does not belong to the specified brand")

        if resolved_brand_id is not None:
            await _ensure_brand_in_org(self._session, scope, resolved_brand_id)
        elif scope.allowed_brand_ids is not None:
            raise PermissionError("Brand-restricted scope must specify an assigned brand")

        run = CheckRun(
            org_id=scope.org_id,
            brand_id=resolved_brand_id,
            product_id=product_id,
            ohlp_version_id=ohlp_version_id,
            user_id=scope.user_id,
            source_kind=source_kind,
            creative_sha256=creative_sha256,
            is_compliant=is_compliant,
            critical_count=critical_count,
            report_json=dict(report_json or {}),
            waiver_note=waiver_note,
            raw_expires_at=raw_expires_at,
        )
        self._session.add(run)
        await self._session.flush()
        return run

    async def get(self, scope: TenantScope, run_id: UUID) -> CheckRun | None:
        stmt = select(CheckRun).where(
            CheckRun.id == run_id, CheckRun.org_id == scope.org_id
        )
        if scope.allowed_brand_ids is not None:
            stmt = stmt.where(CheckRun.brand_id.in_(scope.allowed_brand_ids))
        return (await self._session.execute(stmt)).scalar_one_or_none()

    async def list(
        self,
        scope: TenantScope,
        *,
        brand_id: UUID | None = None,
        product_id: UUID | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> builtins.list[CheckRun]:
        stmt = select(CheckRun).where(CheckRun.org_id == scope.org_id)
        if scope.allowed_brand_ids is not None:
            stmt = stmt.where(CheckRun.brand_id.in_(scope.allowed_brand_ids))
        if brand_id is not None:
            if not check_brand_access(scope, brand_id):
                return []
            stmt = stmt.where(CheckRun.brand_id == brand_id)
        if product_id is not None:
            stmt = stmt.where(CheckRun.product_id == product_id)
        stmt = stmt.order_by(CheckRun.created_at.desc()).limit(limit).offset(offset)
        return list((await self._session.execute(stmt)).scalars().all())


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def record(
        self,
        scope: TenantScope,
        action: str,
        resource_type: str,
        resource_id: str = "",
        details: dict[str, Any] | None = None,
    ) -> AuditLog:
        entry = AuditLog(
            org_id=scope.org_id,
            user_id=scope.user_id,
            action=action,
            resource_type=resource_type,
            resource_id=resource_id,
            details_json=dict(details or {}),
        )
        self._session.add(entry)
        await self._session.flush()
        return entry

    async def list(
        self,
        scope: TenantScope,
        *,
        action: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> builtins.list[AuditLog]:
        require_min_role(scope.role, "admin", action="read audit logs")
        stmt = select(AuditLog).where(AuditLog.org_id == scope.org_id)
        if action is not None:
            stmt = stmt.where(AuditLog.action == action)
        stmt = stmt.order_by(AuditLog.created_at.desc()).limit(limit).offset(offset)
        return list((await self._session.execute(stmt)).scalars().all())
