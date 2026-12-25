"""Parser agent — turns a Creative (text / image / url / pdf / docx / pptx) into a ParsedCreative."""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os
import re
import socket
import zipfile
import zlib
from collections.abc import Coroutine, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

import docx
import httpx
import pptx
import pymupdf
from bs4 import BeautifulSoup
from docx.opc.exceptions import PackageNotFoundError as DocxPackageNotFoundError
from docx.table import Table as DocxTable
from docx.text.paragraph import Paragraph as DocxParagraph
from lxml import etree
from pptx.enum.shapes import MSO_SHAPE_TYPE
from pptx.exc import PackageNotFoundError as PptxPackageNotFoundError

from ..schemas import (
    BatchImageCreative,
    Creative,
    DocxCreative,
    ImageCreative,
    ParsedCreative,
    PdfCreative,
    PptxCreative,
    TextCreative,
    UrlCreative,
)
from .ocr_engine import extract_image_ocr

logger = logging.getLogger(__name__)


class ParserInputError(ValueError):
    """Raised when an input is rejected before any model call (unsafe URL, too large)."""


# Если текстовый слой PDF выдал меньше символов на страницу — переключаемся на Vision OCR.
_PDF_MIN_CHARS_PER_PAGE = 80
# Растеризация для Vision — 200 DPI хватает для распознавания мелкого шрифта в дисклеймерах.
_PDF_RENDER_DPI = 200
# Decompression-bomb guard: a 1 KB PDF can declare a 200×200 inch MediaBox →
# 40000×40000 px raster ≈ 6.4 GB. 50 MP at 200 DPI ≈ 35×35 inch page, generous
# for any real document.
_PDF_MAX_PAGE_MEGAPIXELS = 50
# Resource caps — bound cost (Vision calls) and memory (rasterization) on adversarial input.
_PDF_MAX_PAGES = int(os.environ.get("PHARMA_AD_PDF_MAX_PAGES", "30"))
_PDF_MAX_OCR_PAGES = int(os.environ.get("PHARMA_AD_PDF_MAX_OCR_PAGES", "15"))
MAX_FILE_BYTES = int(os.environ.get("PHARMA_AD_MAX_FILE_BYTES", str(20 * 1024 * 1024)))  # 20 MB
MAX_ARCHIVE_UNCOMPRESSED_BYTES = int(
    os.environ.get("PHARMA_AD_MAX_ARCHIVE_UNCOMPRESSED_BYTES", str(50 * 1024 * 1024))
)
_ARCHIVE_MAX_ENTRIES = 2000
_ARCHIVE_MAX_COMPRESSION_RATIO = 100
_ARCHIVE_RATIO_MIN_UNCOMPRESSED_BYTES = 1 * 1024 * 1024
_ARCHIVE_READ_CHUNK_BYTES = 64 * 1024
MAX_BATCH_FILES = int(os.environ.get("PHARMA_AD_MAX_BATCH_FILES", "20"))
MAX_BATCH_TOTAL_BYTES = int(
    os.environ.get("PHARMA_AD_MAX_BATCH_TOTAL_BYTES", str(100 * 1024 * 1024))
)
_PPTX_MIN_CHARS_PER_SLIDE = 20
_PPTX_MAX_OCR_IMAGES = _PDF_MAX_OCR_PAGES
_SUPPORTED_OCR_MEDIA_TYPES = frozenset(
    {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}
)

_URL_FETCH_TIMEOUT = httpx.Timeout(10.0, connect=5.0)
_URL_MAX_BYTES = int(os.environ.get("PHARMA_AD_URL_MAX_BYTES", str(5 * 1024 * 1024)))  # 5 MB
_URL_MAX_REDIRECTS = 5
# SSRF guard: reject URLs resolving to private/loopback/link-local/reserved IPs.
# Set PHARMA_AD_ALLOW_PRIVATE_URLS=1 to bypass for local testing (e.g. localhost).
_ALLOW_PRIVATE_URLS = os.environ.get("PHARMA_AD_ALLOW_PRIVATE_URLS", "").strip().lower() not in (
    "",
    "0",
    "false",
    "no",
)
# Emit a single warning per process when the SSRF guard is disabled — set on
# first fetch in _fetch_url so we don't spam logs on every URL.
_PRIVATE_URLS_WARNED = False
_HTML_TAGS_TO_STRIP = ("script", "style", "noscript", "iframe", "svg", "footer", "header", "nav")
# Landing pages routinely yield 10–20 KB of text after strip (carousels, FAQ, reviews).
# Large inputs slow down parallel rule-checker calls and inflate token usage.
# Cap to keep checks fast; ad claims and disclaimers are almost always above the fold.
_URL_TEXT_LIMIT = int(os.environ.get("PHARMA_AD_URL_TEXT_LIMIT", "8000"))


async def parse(creative: Creative) -> ParsedCreative:
    if isinstance(creative, TextCreative):
        return ParsedCreative(
            source_kind="text",
            extracted_text=creative.text,
            creative_id=creative.creative_id,
        )
    if isinstance(creative, UrlCreative):
        text, title, original_length = await _fetch_url(str(creative.url))
        metadata = {"url": str(creative.url), "title": title}
        if original_length > _URL_TEXT_LIMIT:
            metadata["truncated"] = "true"
            metadata["truncated_to"] = str(_URL_TEXT_LIMIT)
            metadata["original_length"] = str(original_length)
        return ParsedCreative(
            source_kind="url",
            extracted_text=text,
            creative_id=creative.creative_id,
            metadata=metadata,
        )
    if isinstance(creative, ImageCreative):
        _check_file_size(creative.image_path, "Изображение")
        try:
            ocr = await extract_image_ocr(
                data=creative.image_path.read_bytes(),
                media_type=_guess_media_type(creative.image_path.name),
            )
        except ValueError as exc:
            raise ParserInputError(str(exc)) from exc
        return ParsedCreative(
            source_kind="image",
            extracted_text=ocr.text,
            creative_id=creative.creative_id,
            ocr_boxes=ocr.boxes,
            image_size=(ocr.image_width, ocr.image_height),
            metadata={
                "image_path": str(creative.image_path),
                "ocr_backend": ocr.backend,
            },
        )
    if isinstance(creative, PdfCreative):
        _check_file_size(creative.pdf_path, "PDF")
        text, meta = await _parse_pdf(creative.pdf_path)
        return ParsedCreative(
            source_kind="pdf",
            extracted_text=text,
            creative_id=creative.creative_id,
            metadata=meta,
        )
    if isinstance(creative, DocxCreative):
        _check_file_size(creative.docx_path, "DOCX")
        text, meta = await _parse_docx(creative.docx_path)
        return ParsedCreative(
            source_kind="docx",
            extracted_text=text,
            creative_id=creative.creative_id,
            metadata=meta,
        )
    if isinstance(creative, PptxCreative):
        _check_file_size(creative.pptx_path, "PPTX")
        text, meta = await _parse_pptx(creative.pptx_path)
        return ParsedCreative(
            source_kind="pptx",
            extracted_text=text,
            creative_id=creative.creative_id,
            metadata=meta,
        )
    if isinstance(creative, BatchImageCreative):
        raise TypeError("Use parse_batch() for BatchImageCreative inputs.")
    raise TypeError(f"Unsupported creative type: {type(creative).__name__}")


def validate_batch_limits(file_sizes: Sequence[int]) -> None:
    """Validate batch image count, per-file size, and total byte caps before reading/OCR."""
    count = len(file_sizes)
    if count == 0:
        raise ParserInputError("Пакет изображений пуст.")
    if count > MAX_BATCH_FILES:
        raise ParserInputError(
            f"Слишком много файлов в пакете: {count} (превышает лимит {MAX_BATCH_FILES})."
        )
    total = 0
    for idx, size in enumerate(file_sizes, start=1):
        if size < 0:
            raise ParserInputError(f"Некорректный размер файла #{idx}.")
        if size > MAX_FILE_BYTES:
            raise ParserInputError(
                f"Изображение #{idx} слишком большое: {size // (1024 * 1024)} МБ "
                f"(превышает лимит {MAX_FILE_BYTES // (1024 * 1024)} МБ)."
            )
        total += size
    if total > MAX_BATCH_TOTAL_BYTES:
        raise ParserInputError(
            f"Суммарный размер пакета ({total // (1024 * 1024)} МБ) "
            f"превышает лимит {MAX_BATCH_TOTAL_BYTES // (1024 * 1024)} МБ."
        )


async def parse_batch(creative: BatchImageCreative) -> list[ParsedCreative]:
    """Validate batch limits upfront and parse all banner images in order."""
    sizes: list[int] = []
    for path in creative.image_paths:
        try:
            sizes.append(path.stat().st_size)
        except OSError as exc:
            raise ParserInputError(f"Не удалось прочитать файл {path.name}: {exc}") from exc
    validate_batch_limits(sizes)
    coros = [
        parse(ImageCreative(image_path=path, creative_id=creative.creative_id))
        for path in creative.image_paths
    ]
    return list(await asyncio.gather(*coros))


def _check_zip_uncompressed_size(path: Path, kind: str = "Документ") -> None:
    """Reject corrupted archives and ZIP bombs before opening with python-docx/python-pptx."""
    try:
        with zipfile.ZipFile(path) as zf:
            infos = zf.infolist()
            if len(infos) > _ARCHIVE_MAX_ENTRIES:
                raise ParserInputError(
                    f"{kind} содержит слишком много файлов ({len(infos)}), "
                    f"превышает лимит {_ARCHIVE_MAX_ENTRIES}."
                )

            total_uncompressed = 0
            total_compressed = 0
            for info in infos:
                if info.file_size < 0 or info.compress_size < 0:
                    raise ParserInputError(f"Некорректные размеры внутри архива {kind}.")
                total_uncompressed += info.file_size
                total_compressed += info.compress_size
                if total_uncompressed > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                    raise ParserInputError(
                        f"Распакованный размер {kind} превышает лимит "
                        f"{MAX_ARCHIVE_UNCOMPRESSED_BYTES // (1024 * 1024)} МБ "
                        f"({total_uncompressed} байт)."
                    )

            if total_uncompressed > _ARCHIVE_RATIO_MIN_UNCOMPRESSED_BYTES and (
                total_compressed == 0
                or total_uncompressed / total_compressed > _ARCHIVE_MAX_COMPRESSION_RATIO
            ):
                raise ParserInputError(
                    f"Подозрительная степень сжатия {kind}: превышает лимит безопасности."
                )

            # Stream-inflate each entry to catch forged/undersized central-directory file_size.
            actual_uncompressed = 0
            for info in infos:
                if info.is_dir():
                    continue
                with zf.open(info, "r") as member:
                    while True:
                        chunk = member.read(_ARCHIVE_READ_CHUNK_BYTES)
                        if not chunk:
                            break
                        actual_uncompressed += len(chunk)
                        if actual_uncompressed > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
                            raise ParserInputError(
                                f"Распакованный размер {kind} превышает лимит "
                                f"{MAX_ARCHIVE_UNCOMPRESSED_BYTES // (1024 * 1024)} МБ "
                                f"({actual_uncompressed} байт)."
                            )
    except ParserInputError:
        raise
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        zlib.error,
        RuntimeError,
        OSError,
        ValueError,
    ) as exc:
        raise ParserInputError(f"Некорректный архив {kind}: {exc}") from exc


def _check_file_size(path: Path, kind: str) -> None:
    """Reject oversized uploads before reading/rasterizing them."""
    try:
        size = path.stat().st_size
    except OSError as e:
        raise ParserInputError(f"Не удалось прочитать файл: {e}") from e
    if size > MAX_FILE_BYTES:
        raise ParserInputError(
            f"{kind} слишком большой: {size // (1024 * 1024)} МБ "
            f"(лимит {MAX_FILE_BYTES // (1024 * 1024)} МБ)."
        )


def _validate_public_url(url: str) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """SSRF guard: allow only http(s) URLs that resolve to globally-routable IPs.

    Returns the list of resolved IPs that passed validation. Callers should pin
    against this list (defense-in-depth against DNS-rebinding / TOCTOU between
    this validation and the actual socket connect performed by httpx).

    When `_ALLOW_PRIVATE_URLS` is set, validation is skipped and an empty list
    is returned (the caller must then skip the post-hoc pin check too).
    """
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise ParserInputError(
            f"Поддерживаются только http(s)-ссылки (получено: {parsed.scheme or '—'})."
        )
    host = parsed.hostname
    if not host:
        raise ParserInputError("Не удалось определить хост ссылки.")
    if _ALLOW_PRIVATE_URLS:
        return []
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as e:
        raise ParserInputError(f"Не удалось разрешить хост «{host}»: {e}") from e
    resolved: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        # `is_global` covers private/loopback/link-local/multicast/reserved/
        # unspecified AND also CGN-NAT 100.64.0.0/10 (RFC 6598) and IETF future-
        # use ranges, which the per-flag chain used to miss.
        if not ip.is_global:
            raise ParserInputError(
                f"Ссылка ведёт на внутренний/непубличный адрес ({ip}) — "
                "это не глобально-маршрутизируемый адрес, запрещено из "
                "соображений безопасности (SSRF)."
            )
        # `is_global` can be lenient on IPv4-mapped IPv6 (::ffff:a.b.c.d):
        # re-check the embedded IPv4 to make sure that too is globally routable.
        if (
            isinstance(ip, ipaddress.IPv6Address)
            and ip.ipv4_mapped is not None
            and not ip.ipv4_mapped.is_global
        ):
            raise ParserInputError(
                f"Ссылка ведёт на внутренний/непубличный адрес ({ip.ipv4_mapped} "
                "через IPv4-mapped IPv6) — не глобально-маршрутизируемый адрес, "
                "запрещено из соображений безопасности (SSRF)."
            )
        resolved.append(ip)
    return resolved


async def _fetch_url(url: str) -> tuple[str, str, int]:
    global _PRIVATE_URLS_WARNED
    if _ALLOW_PRIVATE_URLS and not _PRIVATE_URLS_WARNED:
        logger.warning(
            "PHARMA_AD_ALLOW_PRIVATE_URLS=1 — SSRF guard is DISABLED. "
            "URLs resolving to private/loopback/internal IPs will be fetched. "
            "Never enable this in production."
        )
        _PRIVATE_URLS_WARNED = True
    async with httpx.AsyncClient(
        timeout=_URL_FETCH_TIMEOUT,
        follow_redirects=False,  # validate every hop ourselves to prevent SSRF via redirect
        headers={"User-Agent": "pharma-ad-compliance/0.1 (+local research tool)"},
    ) as client:
        current = url
        body = b""
        encoding: str | None = None
        for _ in range(_URL_MAX_REDIRECTS + 1):
            # Pin the IPs we just validated. httpx will do its own getaddrinfo
            # for the actual connect (TOCTOU window); we re-check after the
            # response that the socket landed on one of these IPs, eliminating
            # the DNS-rebinding window as defense-in-depth. (httpx 0.28 has no
            # clean SNI-preserving way to feed it a pre-resolved IP, and
            # rewriting the URL to a literal IP would break TLS SNI for any
            # vhosted https origin.)
            pinned_ips = _validate_public_url(current)
            async with client.stream("GET", current) as resp:
                if not _ALLOW_PRIVATE_URLS and pinned_ips:
                    ns = resp.extensions.get("network_stream")
                    server_addr = ns.get_extra_info("server_addr") if ns is not None else None
                    if server_addr is not None:
                        try:
                            actual_ip = ipaddress.ip_address(server_addr[0])
                        except (ValueError, TypeError):
                            actual_ip = None
                        if actual_ip is None or actual_ip not in pinned_ips:
                            raise ParserInputError(
                                f"Хост подменил IP между проверкой и подключением "
                                f"({actual_ip} не входит в проверенный набор) — "
                                "защита от DNS-rebinding."
                            )
                if resp.is_redirect and "location" in resp.headers:
                    current = urljoin(current, resp.headers["location"])
                    continue
                resp.raise_for_status()
                ctype = resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if not (
                    ctype.startswith("text/")
                    or ctype in {"application/xhtml+xml", "application/xml", ""}
                ):
                    raise ParserInputError(
                        f"Отказ обрабатывать не-текстовый ответ: content-type={ctype!r}"
                    )
                clen = resp.headers.get("content-length")
                if clen and clen.isdigit() and int(clen) > _URL_MAX_BYTES:
                    raise ParserInputError(
                        f"Страница слишком большая (> {_URL_MAX_BYTES // (1024 * 1024)} МБ)."
                    )
                chunks: list[bytes] = []
                total = 0
                async for chunk in resp.aiter_bytes():
                    total += len(chunk)
                    if total > _URL_MAX_BYTES:
                        raise ParserInputError(
                            f"Страница слишком большая (> {_URL_MAX_BYTES // (1024 * 1024)} МБ)."
                        )
                    chunks.append(chunk)
                body = b"".join(chunks)
                encoding = resp.encoding
                break
        else:
            raise ParserInputError(f"Слишком много редиректов (> {_URL_MAX_REDIRECTS}).")

    soup = BeautifulSoup(body.decode(encoding or "utf-8", errors="replace"), "html.parser")
    for tag in soup(list(_HTML_TAGS_TO_STRIP)):
        tag.decompose()
    title = (soup.title.string or "").strip() if soup.title else ""
    # Prefer <main> / <article> if present; fall back to <body>.
    root = soup.find("main") or soup.find("article") or soup.body or soup
    raw = root.get_text(separator="\n")
    text = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", raw)).strip()
    original_length = len(text)
    if original_length > _URL_TEXT_LIMIT:
        # Cut at the nearest space to avoid mid-word truncation; signal continuation.
        text = text[:_URL_TEXT_LIMIT].rsplit(" ", 1)[0] + "…"
    return text, title, original_length


async def _ocr_image_bytes(*, data: bytes, media_type: str, hint: str = "изображения") -> str:
    """Run the configured Vision/OCR engine over a single image blob and return text."""
    try:
        ocr = await extract_image_ocr(data=data, media_type=media_type, hint=hint)
    except ValueError as exc:
        raise ParserInputError(str(exc)) from exc
    return ocr.text


async def _parse_pdf(pdf_path: Path) -> tuple[str, dict[str, str]]:
    """Extract text from a PDF.

    Strategy: first try the embedded text layer (PyMuPDF). If a page yields too
    little text (< `_PDF_MIN_CHARS_PER_PAGE`), that page is likely image-only
    (designer-exported mockup, scan) — re-render it at `_PDF_RENDER_DPI` and pass
    through the configured Vision/OCR engine. Image-only pages are OCR'd concurrently
    (bounded by the shared LLM semaphore when VLM is used) and stitched back in
    document order.
    """
    doc = pymupdf.open(pdf_path)
    try:
        page_count = doc.page_count
        # Cap pages processed and Vision-OCR calls so a huge / image-only PDF
        # can't blow up cost (LLM calls) or memory (rasterization).
        pages_to_process = min(page_count, _PDF_MAX_PAGES)
        per_page_text: list[str] = [""] * pages_to_process
        # First pass: take the embedded text layer where present; rasterize the
        # rest now (while the doc is open) and defer their Vision-OCR.
        ocr_indices: list[int] = []
        ocr_coros: list[Coroutine[Any, Any, str]] = []
        skipped_ocr_pages: list[int] = []
        for i in range(pages_to_process):
            page = doc.load_page(i)
            text = (page.get_text("text") or "").strip()
            if len(text) >= _PDF_MIN_CHARS_PER_PAGE:
                per_page_text[i] = text
            elif len(ocr_indices) < _PDF_MAX_OCR_PAGES:
                # Decompression-bomb guard: PDF units are 1/72 inch; megapixels
                # at render DPI ≈ (w_in * dpi) * (h_in * dpi) / 1e6. Skip pages
                # whose declared geometry would blow up memory.
                width_in = page.rect.width / 72.0
                height_in = page.rect.height / 72.0
                megapixels = (width_in * _PDF_RENDER_DPI) * (height_in * _PDF_RENDER_DPI) / 1e6
                if megapixels > _PDF_MAX_PAGE_MEGAPIXELS:
                    logger.warning(
                        "PDF page %d too large to rasterize (%.1f MP > %d MP cap), skipping",
                        i + 1,
                        megapixels,
                        _PDF_MAX_PAGE_MEGAPIXELS,
                    )
                    skipped_ocr_pages.append(i + 1)
                    continue
                pix = page.get_pixmap(dpi=_PDF_RENDER_DPI, alpha=False)
                png_bytes = pix.tobytes("png")
                ocr_indices.append(i)
                ocr_coros.append(
                    _ocr_image_bytes(
                        data=png_bytes,
                        media_type="image/png",
                        hint=f"страницы {i + 1} PDF",
                    )
                )
            else:
                skipped_ocr_pages.append(i + 1)
        # OCR the image-only pages concurrently (bounded by the shared LLM
        # semaphore in _llm); fill results back into their original slots.
        if ocr_coros:
            for idx, ocr_text in zip(ocr_indices, await asyncio.gather(*ocr_coros), strict=True):
                per_page_text[idx] = ocr_text.strip()
        ocr_pages = [i + 1 for i in ocr_indices]
    finally:
        doc.close()

    combined = "\n\n".join(
        f"--- стр. {idx + 1} ---\n{text}" for idx, text in enumerate(per_page_text) if text
    ).strip()
    meta: dict[str, str] = {
        "pdf_path": str(pdf_path),
        "page_count": str(page_count),
    }
    if pages_to_process < page_count:
        meta["pages_processed"] = str(pages_to_process)
    if ocr_pages:
        meta["ocr_pages"] = ",".join(str(p) for p in ocr_pages)
    if skipped_ocr_pages:
        meta["ocr_skipped_pages"] = ",".join(str(p) for p in skipped_ocr_pages)
    return combined, meta


def _extract_docx_table_lines(table: DocxTable) -> list[str]:
    """Extract row text from a DOCX table while deduplicating merged cells."""
    lines: list[str] = []
    seen_tcs: set[object] = set()
    for row in table.rows:
        cells: list[str] = []
        for cell in row.cells:
            tc = cell._tc
            if tc in seen_tcs:
                continue
            seen_tcs.add(tc)
            text = re.sub(r"\s+", " ", cell.text).strip()
            if text:
                cells.append(text)
        if cells:
            lines.append(" | ".join(cells))
    return lines


def _extract_docx_container_lines(container: Any) -> list[str]:
    lines: list[str] = []
    for paragraph in container.paragraphs:
        text = paragraph.text.strip()
        if text:
            lines.append(text)
    for table in container.tables:
        lines.extend(_extract_docx_table_lines(table))
    return lines


_OFFICE_PARSE_ERRORS = (
    zipfile.BadZipFile,
    zipfile.LargeZipFile,
    zlib.error,
    etree.LxmlError,
    AttributeError,
    OSError,
    KeyError,
    ValueError,
    RuntimeError,
)


def _extract_docx_sync(docx_path: Path) -> tuple[str, dict[str, str]]:
    try:
        document = docx.Document(str(docx_path))

        headers: list[str] = []
        seen_headers: set[str] = set()
        footers: list[str] = []
        seen_footers: set[str] = set()
        odd_even = bool(document.settings.odd_and_even_pages_header_footer)

        for section in document.sections:
            header_objs = [section.header]
            footer_objs = [section.footer]
            if section.different_first_page_header_footer:
                header_objs.append(section.first_page_header)
                footer_objs.append(section.first_page_footer)
            if odd_even:
                header_objs.append(section.even_page_header)
                footer_objs.append(section.even_page_footer)

            for hdr in header_objs:
                block = "\n".join(_extract_docx_container_lines(hdr)).strip()
                if block and block not in seen_headers:
                    seen_headers.add(block)
                    headers.append(block)
            for ftr in footer_objs:
                block = "\n".join(_extract_docx_container_lines(ftr)).strip()
                if block and block not in seen_footers:
                    seen_footers.add(block)
                    footers.append(block)

        body_lines: list[str] = []
        para_count = 0
        table_count = 0
        for item in document.iter_inner_content():
            if isinstance(item, DocxParagraph):
                text = item.text.strip()
                if text:
                    body_lines.append(text)
                    para_count += 1
            elif isinstance(item, DocxTable):
                table_count += 1
                body_lines.extend(_extract_docx_table_lines(item))
    except (DocxPackageNotFoundError, *_OFFICE_PARSE_ERRORS) as exc:
        raise ParserInputError(f"Не удалось прочитать DOCX: {exc}") from exc

    parts = [*headers, *body_lines, *footers]
    meta: dict[str, str] = {
        "docx_path": str(docx_path),
        "paragraph_count": str(para_count),
        "table_count": str(table_count),
    }
    return "\n\n".join(parts).strip(), meta


async def _parse_docx(docx_path: Path) -> tuple[str, dict[str, str]]:
    """Validate ZIP-bomb bounds before opening DOCX and extract body, tables, headers/footers."""
    _check_zip_uncompressed_size(docx_path, "DOCX")
    return await asyncio.to_thread(_extract_docx_sync, docx_path)


def _walk_pptx_shapes(
    shapes: Any,
    text_lines: list[str],
    pictures: list[tuple[bytes, str]],
) -> None:
    for shape in shapes:
        if shape.shape_type == MSO_SHAPE_TYPE.GROUP:
            _walk_pptx_shapes(shape.shapes, text_lines, pictures)
            continue
        if shape.has_text_frame:
            text = shape.text_frame.text.strip()
            if text:
                text_lines.append(text)
        if shape.has_table:
            seen_tcs: set[object] = set()
            for row in shape.table.rows:
                cells: list[str] = []
                for cell in row.cells:
                    tc = cell._tc
                    if tc in seen_tcs:
                        continue
                    seen_tcs.add(tc)
                    cell_text = re.sub(r"\s+", " ", cell.text).strip()
                    if cell_text:
                        cells.append(cell_text)
                if cells:
                    text_lines.append(" | ".join(cells))
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE:
            try:
                blob = shape.image.blob
                content_type = (shape.image.content_type or "").split(";", 1)[0].strip().lower()
            except (AttributeError, KeyError, ValueError):
                continue
            if content_type == "image/jpg":
                content_type = "image/jpeg"
            if content_type in _SUPPORTED_OCR_MEDIA_TYPES and 0 < len(blob) <= MAX_FILE_BYTES:
                pictures.append((blob, content_type))


def _extract_pptx_sync(
    pptx_path: Path,
) -> tuple[int, list[list[str]], list[str], list[list[tuple[bytes, str]]]]:
    try:
        presentation = pptx.Presentation(str(pptx_path))

        slide_texts: list[list[str]] = []
        slide_notes: list[str] = []
        slide_pictures: list[list[tuple[bytes, str]]] = []
        for slide in presentation.slides:
            lines: list[str] = []
            pictures: list[tuple[bytes, str]] = []
            _walk_pptx_shapes(slide.shapes, lines, pictures)
            notes = ""
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None:
                notes = slide.notes_slide.notes_text_frame.text.strip()
            slide_texts.append(lines)
            slide_notes.append(notes)
            slide_pictures.append(pictures)
    except (PptxPackageNotFoundError, *_OFFICE_PARSE_ERRORS) as exc:
        raise ParserInputError(f"Не удалось прочитать PPTX: {exc}") from exc

    return len(slide_texts), slide_texts, slide_notes, slide_pictures


async def _parse_pptx(pptx_path: Path) -> tuple[str, dict[str, str]]:
    """Validate ZIP-bomb bounds before opening PPTX and extract slides, notes, and sparse-slide OCR."""
    _check_zip_uncompressed_size(pptx_path, "PPTX")
    slide_count, slide_texts, slide_notes, slide_pictures = await asyncio.to_thread(
        _extract_pptx_sync, pptx_path
    )

    ocr_targets: list[int] = []
    ocr_coros: list[Coroutine[Any, Any, str]] = []
    skipped_ocr_images = 0
    for idx in range(slide_count):
        visual_text = "\n".join(slide_texts[idx]).strip()
        if len(visual_text) >= _PPTX_MIN_CHARS_PER_SLIDE:
            continue
        for blob, media_type in slide_pictures[idx]:
            if len(ocr_coros) >= _PPTX_MAX_OCR_IMAGES:
                skipped_ocr_images += 1
                continue
            ocr_targets.append(idx)
            ocr_coros.append(
                _ocr_image_bytes(
                    data=blob,
                    media_type=media_type,
                    hint=f"изображения на слайде {idx + 1} PPTX",
                )
            )

    ocr_slides: list[int] = []
    if ocr_coros:
        ocr_results = await asyncio.gather(*ocr_coros)
        seen_ocr_slides: set[int] = set()
        for idx, ocr_text in zip(ocr_targets, ocr_results, strict=True):
            cleaned = ocr_text.strip()
            if cleaned:
                slide_texts[idx].append(cleaned)
                if idx + 1 not in seen_ocr_slides:
                    seen_ocr_slides.add(idx + 1)
                    ocr_slides.append(idx + 1)

    blocks: list[str] = []
    for idx in range(slide_count):
        sections = list(slide_texts[idx])
        if slide_notes[idx]:
            sections.append(f"[Заметки спикера]\n{slide_notes[idx]}")
        if sections:
            blocks.append(f"--- слайд {idx + 1} ---\n" + "\n\n".join(sections))

    meta: dict[str, str] = {
        "pptx_path": str(pptx_path),
        "slide_count": str(slide_count),
    }
    if ocr_slides:
        meta["ocr_slides"] = ",".join(str(s) for s in ocr_slides)
    if skipped_ocr_images:
        meta["ocr_skipped_images"] = str(skipped_ocr_images)
    return "\n\n".join(blocks).strip(), meta


def _guess_media_type(filename: str) -> str:
    name = filename.lower()
    if name.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if name.endswith(".webp"):
        return "image/webp"
    if name.endswith(".gif"):
        return "image/gif"
    return "image/png"
