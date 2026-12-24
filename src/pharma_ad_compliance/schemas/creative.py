from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class DrugClass(str, Enum):
    """Pharmaceutical product category — defines which restrictions of FZ-38 art. 24 apply."""

    RX = "RX"        # Prescription-only — most restrictions apply, ads outside professional outlets are largely forbidden
    OTC = "OTC"      # Over-the-counter — most common case for advertising
    BAD = "BAD"      # БАД (dietary supplement) — separate, slightly looser rules
    UNKNOWN = "UNKNOWN"


class TextCreative(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["text"] = "text"
    text: str = Field(..., min_length=1)
    creative_id: str | None = None


class ImageCreative(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["image"] = "image"
    image_path: Path
    creative_id: str | None = None


class UrlCreative(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["url"] = "url"
    url: HttpUrl
    creative_id: str | None = None


class PdfCreative(BaseModel):
    """PDF input — статьи, макеты сайтов, шаблоны email-рассылок.

    Парсер сначала пробует достать текстовый слой (быстро, дёшево). Если слоя нет
    или его недостаточно (макет из дизайнерского экспорта), страницы растеризуются
    и прогоняются через Vision OCR.
    """

    model_config = ConfigDict(frozen=True)

    kind: Literal["pdf"] = "pdf"
    pdf_path: Path
    creative_id: str | None = None


class DocxCreative(BaseModel):
    """DOCX input — пресс-релизы, тексты статей, скрипты визитов, брифы."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["docx"] = "docx"
    docx_path: Path
    creative_id: str | None = None


class PptxCreative(BaseModel):
    """PPTX input — презентации, слайды detailing, выступления на конгрессах."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["pptx"] = "pptx"
    pptx_path: Path
    creative_id: str | None = None


class BatchImageCreative(BaseModel):
    """Batch banner input — набор изображений рекламной кампании."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["batch_images"] = "batch_images"
    image_paths: tuple[Path, ...] = Field(..., min_length=1)
    creative_id: str | None = None


Creative = Annotated[
    TextCreative
    | ImageCreative
    | UrlCreative
    | PdfCreative
    | DocxCreative
    | PptxCreative
    | BatchImageCreative,
    Field(discriminator="kind"),
]


class OhlpSection(BaseModel):
    """Single parsed (and optionally chunked) section of an ОХЛП / ИМП document."""

    model_config = ConfigDict(frozen=True)

    code: str
    title: str
    content: str


class ProductContext(BaseModel):
    """Approved product metadata, ОХЛП/ИМП sections, and brand stopwords for MLR checks."""

    model_config = ConfigDict(frozen=True)

    product_id: str | None = None
    name: str
    inn: str | None = None
    drug_class: DrugClass = DrugClass.UNKNOWN
    ohlp_version_label: str | None = None
    ohlp_sections: tuple[OhlpSection, ...] = ()
    stopwords: tuple[str, ...] = ()


class OcrBox(BaseModel):
    """Single recognized text span with pixel bounding box coordinates."""

    model_config = ConfigDict(frozen=True)

    text: str
    x1: int
    y1: int
    x2: int
    y2: int
    confidence: float


class ParsedCreative(BaseModel):
    """Normalized creative after parser_agent has extracted plain text from any source."""

    model_config = ConfigDict(frozen=True)

    source_kind: Literal["text", "image", "url", "pdf", "docx", "pptx"]
    extracted_text: str
    creative_id: str | None = None
    metadata: dict[str, str] = Field(default_factory=dict)
    ocr_boxes: tuple[OcrBox, ...] = ()
    image_size: tuple[int, int] | None = None
