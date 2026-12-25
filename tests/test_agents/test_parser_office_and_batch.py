"""Unit tests for DOCX, PPTX, ZIP-bomb guard, and batch banner parsing."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import docx
import pptx
import pytest
from PIL import Image
from pptx.util import Inches

from pharma_ad_compliance.agents import parser_agent
from pharma_ad_compliance.agents.ocr_engine import OcrResult
from pharma_ad_compliance.agents.parser_agent import (
    MAX_ARCHIVE_UNCOMPRESSED_BYTES,
    MAX_BATCH_FILES,
    MAX_BATCH_TOTAL_BYTES,
    ParserInputError,
    _check_zip_uncompressed_size,
    parse,
    parse_batch,
    validate_batch_limits,
)
from pharma_ad_compliance.schemas import (
    BatchImageCreative,
    DocxCreative,
    OcrBox,
    PptxCreative,
)


def _make_png_bytes(width: int = 32, height: int = 32) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


def test_public_limits_match_contract():
    assert MAX_ARCHIVE_UNCOMPRESSED_BYTES == 50 * 1024 * 1024
    assert MAX_BATCH_FILES == 20
    assert MAX_BATCH_TOTAL_BYTES == 100 * 1024 * 1024


async def test_parse_docx_extracts_paragraphs_tables_and_footers(tmp_path: Path):
    doc_path = tmp_path / "promo.docx"
    document = docx.Document()
    section = document.sections[0]
    section.header.paragraphs[0].text = "Заголовок бренда ФармаПлюс"
    document.add_paragraph("Препарат помогает при сезонной простуде.")
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Форма выпуска"
    table.cell(0, 1).text = "Таблетки 500 мг"
    section.footer.paragraphs[0].text = (
        "Имеются противопоказания, проконсультируйтесь со специалистом."
    )
    document.save(doc_path)

    parsed = await parse(DocxCreative(docx_path=doc_path, creative_id="docx-1"))

    assert parsed.source_kind == "docx"
    assert parsed.creative_id == "docx-1"
    assert "Заголовок бренда ФармаПлюс" in parsed.extracted_text
    assert "Препарат помогает при сезонной простуде." in parsed.extracted_text
    assert "Форма выпуска" in parsed.extracted_text
    assert "Таблетки 500 мг" in parsed.extracted_text
    assert "Имеются противопоказания, проконсультируйтесь со специалистом." in parsed.extracted_text
    assert parsed.metadata["docx_path"] == str(doc_path)
    assert parsed.metadata["paragraph_count"] == "1"
    assert parsed.metadata["table_count"] == "1"


async def test_parse_docx_deduplicates_merged_cells_and_linked_footers(tmp_path: Path):
    doc_path = tmp_path / "merged.docx"
    document = docx.Document()
    sec1 = document.sections[0]
    sec1.footer.paragraphs[0].text = "Единый дисклеймер"
    table = document.add_table(rows=1, cols=2)
    merged = table.cell(0, 0).merge(table.cell(0, 1))
    merged.text = "Объединённая ячейка"
    sec2 = document.add_section()
    sec2.footer.is_linked_to_previous = True
    document.save(doc_path)

    parsed = await parse(DocxCreative(docx_path=doc_path))

    assert parsed.extracted_text.count("Объединённая ячейка") == 1
    assert parsed.extracted_text.count("Единый дисклеймер") == 1


async def test_parse_pptx_extracts_slides_and_speaker_notes(tmp_path: Path):
    pptx_path = tmp_path / "deck.pptx"
    pres = pptx.Presentation()
    slide_layout = pres.slide_layouts[5]

    slide1 = pres.slides.add_slide(slide_layout)
    tb1 = slide1.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    tb1.text_frame.text = "Первый слайд: быстрое действие"
    slide1.notes_slide.notes_text_frame.text = "Комментарий спикера для слайда 1"

    slide2 = pres.slides.add_slide(slide_layout)
    tb2 = slide2.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(1))
    tb2.text_frame.text = "Второй слайд: схема приёма"
    table_shape = slide2.shapes.add_table(1, 2, Inches(1), Inches(2), Inches(4), Inches(1))
    table_shape.table.cell(0, 0).text = "Дозировка"
    table_shape.table.cell(0, 1).text = "1 капсула"
    slide2.notes_slide.notes_text_frame.text = "Напомнить про противопоказания"

    pres.save(pptx_path)

    parsed = await parse(PptxCreative(pptx_path=pptx_path, creative_id="pptx-1"))

    assert parsed.source_kind == "pptx"
    assert parsed.creative_id == "pptx-1"
    idx_s1 = parsed.extracted_text.index("--- слайд 1 ---")
    idx_s1_body = parsed.extracted_text.index("Первый слайд: быстрое действие")
    idx_s1_notes = parsed.extracted_text.index("Комментарий спикера для слайда 1")
    idx_s2 = parsed.extracted_text.index("--- слайд 2 ---")
    idx_s2_body = parsed.extracted_text.index("Второй слайд: схема приёма")
    idx_s2_table = parsed.extracted_text.index("Дозировка | 1 капсула")
    idx_s2_notes = parsed.extracted_text.index("Напомнить про противопоказания")
    assert idx_s1 < idx_s1_body < idx_s1_notes < idx_s2 < idx_s2_body < idx_s2_table < idx_s2_notes
    assert parsed.metadata["slide_count"] == "2"


async def test_parse_pptx_ocrs_embedded_picture_when_slide_text_sparse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pptx_path = tmp_path / "image_slide.pptx"
    pres = pptx.Presentation()
    slide = pres.slides.add_slide(pres.slide_layouts[6])
    slide.shapes.add_picture(io.BytesIO(_make_png_bytes()), Inches(1), Inches(1))
    pres.save(pptx_path)

    calls: list[str] = []

    async def fake_ocr(*, data: bytes, media_type: str, hint: str = "изображения") -> str:
        calls.append(hint)
        assert data
        assert media_type == "image/png"
        return "Текст с баннера на слайде"

    monkeypatch.setattr(parser_agent, "_ocr_image_bytes", fake_ocr)

    parsed = await parse(PptxCreative(pptx_path=pptx_path))

    assert calls == ["изображения на слайде 1 PPTX"]
    assert "Текст с баннера на слайде" in parsed.extracted_text
    assert parsed.metadata["ocr_slides"] == "1"


async def test_parse_docx_rejects_zip_bomb_before_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    bomb_path = tmp_path / "bomb.docx"
    with zipfile.ZipFile(bomb_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", "A" * 50_000)

    monkeypatch.setattr(parser_agent, "MAX_ARCHIVE_UNCOMPRESSED_BYTES", 10_000)

    def _explode(*_args, **_kwargs):
        raise AssertionError("python-docx should not be called for a ZIP bomb")

    monkeypatch.setattr(docx, "Document", _explode)

    with pytest.raises(ParserInputError, match="превышает лимит"):
        await parse(DocxCreative(docx_path=bomb_path))


async def test_parse_pptx_rejects_zip_bomb_before_opening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    bomb_path = tmp_path / "bomb.pptx"
    with zipfile.ZipFile(bomb_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("ppt/slides/slide1.xml", "B" * 50_000)

    monkeypatch.setattr(parser_agent, "MAX_ARCHIVE_UNCOMPRESSED_BYTES", 10_000)

    def _explode(*_args, **_kwargs):
        raise AssertionError("python-pptx should not be called for a ZIP bomb")

    monkeypatch.setattr(pptx, "Presentation", _explode)

    with pytest.raises(ParserInputError, match="превышает лимит"):
        await parse(PptxCreative(pptx_path=bomb_path))


def test_check_zip_uncompressed_size_rejects_corrupt_ratio_and_entry_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    corrupt = tmp_path / "corrupt.docx"
    corrupt.write_bytes(b"not a zip")
    with pytest.raises(ParserInputError):
        _check_zip_uncompressed_size(corrupt, "DOCX")

    many_entries = tmp_path / "many.docx"
    with zipfile.ZipFile(many_entries, "w") as zf:
        for i in range(10):
            zf.writestr(f"entry_{i}.xml", "<a/>")
    monkeypatch.setattr(parser_agent, "_ARCHIVE_MAX_ENTRIES", 5)
    with pytest.raises(ParserInputError, match="превышает лимит"):
        _check_zip_uncompressed_size(many_entries, "DOCX")

    monkeypatch.setattr(parser_agent, "_ARCHIVE_MAX_ENTRIES", 2000)
    high_ratio = tmp_path / "ratio.docx"
    with zipfile.ZipFile(high_ratio, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", b"0" * (2 * 1024 * 1024))
    with pytest.raises(ParserInputError, match="превышает лимит"):
        _check_zip_uncompressed_size(high_ratio, "DOCX")


async def test_batch_creative_enforces_max_files_and_total_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # > 20 files rejected before any OCR
    with pytest.raises(ParserInputError, match="превышает лимит"):
        validate_batch_limits([100] * (MAX_BATCH_FILES + 1))

    # > 100 MiB total rejected even when each file is <= 20 MiB
    with pytest.raises(ParserInputError, match="превышает лимит"):
        validate_batch_limits([15 * 1024 * 1024] * 7)  # 105 MiB

    # Empty list rejected
    with pytest.raises(ParserInputError):
        validate_batch_limits([])

    # Single oversized file rejected
    with pytest.raises(ParserInputError, match="превышает лимит"):
        validate_batch_limits([parser_agent.MAX_FILE_BYTES + 1])

    # parse_batch validates before calling OCR on any file
    p1 = tmp_path / "b1.png"
    p2 = tmp_path / "b2.png"
    p1.write_bytes(b"a" * 60)
    p2.write_bytes(b"b" * 60)
    monkeypatch.setattr(parser_agent, "MAX_BATCH_TOTAL_BYTES", 100)

    async def _explode_ocr(**_kwargs):
        raise AssertionError("OCR must not run when batch limits are exceeded")

    monkeypatch.setattr(parser_agent, "extract_image_ocr", _explode_ocr)

    with pytest.raises(ParserInputError, match="превышает лимит"):
        await parse_batch(BatchImageCreative(image_paths=(p1, p2)))


async def test_parse_batch_parses_multiple_images_in_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    p1 = tmp_path / "first.png"
    p2 = tmp_path / "second.png"
    p1.write_bytes(_make_png_bytes(100, 50))
    p2.write_bytes(_make_png_bytes(200, 80))

    async def fake_ocr(*, data: bytes, media_type: str, hint: str = "изображения") -> OcrResult:
        assert media_type == "image/png"
        idx = 1 if data == p1.read_bytes() else 2
        return OcrResult(
            text=f"Баннер {idx}",
            boxes=(OcrBox(text=f"Баннер {idx}", x1=0, y1=0, x2=50, y2=10, confidence=0.95),),
            image_width=100 * idx,
            image_height=50 if idx == 1 else 80,
            backend="local_ocr",
        )

    monkeypatch.setattr(parser_agent, "extract_image_ocr", fake_ocr)

    results = await parse_batch(BatchImageCreative(image_paths=(p1, p2), creative_id="batch-1"))

    assert [r.extracted_text for r in results] == ["Баннер 1", "Баннер 2"]
    assert [r.image_size for r in results] == [(100, 50), (200, 80)]
    assert all(r.source_kind == "image" for r in results)
    assert all(r.creative_id == "batch-1" for r in results)
    assert len(results[0].ocr_boxes) == 1


async def test_parse_rejects_batch_creative_with_type_error(tmp_path: Path):
    img = tmp_path / "x.png"
    img.write_bytes(_make_png_bytes())
    with pytest.raises(TypeError, match="parse_batch"):
        await parse(BatchImageCreative(image_paths=(img,)))


def _rewrite_zip_entry(src: Path, dst: Path, entry_name: str, payload: bytes) -> None:
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w") as zout:
        for info in zin.infolist():
            data = payload if info.filename == entry_name else zin.read(info.filename)
            zout.writestr(info, data)


async def test_parse_docx_and_pptx_convert_corrupt_xml_to_parser_input_error(tmp_path: Path):
    valid_docx = tmp_path / "valid.docx"
    document = docx.Document()
    document.sections[0].header.paragraphs[0].text = "Заголовок"
    document.add_paragraph("Тело документа")
    document.save(valid_docx)

    corrupt_docx = tmp_path / "corrupt_xml.docx"
    _rewrite_zip_entry(valid_docx, corrupt_docx, "word/header1.xml", b"<w:hdr><unclosed")
    with pytest.raises(ParserInputError, match="Не удалось прочитать DOCX"):
        await parse(DocxCreative(docx_path=corrupt_docx))

    minimal_docx = tmp_path / "minimal_malformed.docx"
    with zipfile.ZipFile(minimal_docx, "w") as zf:
        zf.writestr("[Content_Types].xml", '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
        zf.writestr("word/document.xml", "<w:document/>")
    with pytest.raises(ParserInputError, match="Не удалось прочитать DOCX"):
        await parse(DocxCreative(docx_path=minimal_docx))

    valid_pptx = tmp_path / "valid.pptx"
    pres = pptx.Presentation()
    slide = pres.slides.add_slide(pres.slide_layouts[5])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(3), Inches(1)).text_frame.text = "Слайд"
    pres.save(valid_pptx)

    corrupt_pptx = tmp_path / "corrupt_xml.pptx"
    _rewrite_zip_entry(valid_pptx, corrupt_pptx, "ppt/slides/slide1.xml", b"<p:sld><unclosed")
    with pytest.raises(ParserInputError, match="Не удалось прочитать PPTX"):
        await parse(PptxCreative(pptx_path=corrupt_pptx))


def test_check_zip_uncompressed_size_catches_forged_central_directory_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import struct

    forged = tmp_path / "forged_size.docx"
    payload = b"abcd1234" * 2000  # 16_000 actual inflated bytes
    with zipfile.ZipFile(forged, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", payload)

    raw = bytearray(forged.read_bytes())
    lfh = raw.index(b"PK\x03\x04")
    cdh = raw.index(b"PK\x01\x02")
    # Forge uncompressed size to 10 bytes in both local header and central directory.
    raw[lfh + 22 : lfh + 26] = struct.pack("<I", 10)
    raw[cdh + 24 : cdh + 28] = struct.pack("<I", 10)
    forged.write_bytes(bytes(raw))

    monkeypatch.setattr(parser_agent, "MAX_ARCHIVE_UNCOMPRESSED_BYTES", 10_000)
    monkeypatch.setattr(parser_agent, "_ARCHIVE_RATIO_MIN_UNCOMPRESSED_BYTES", 1_000_000)

    # CPython's ZipExtFile caps reads at info.file_size and fails CRC-32 on real forged headers.
    with pytest.raises(ParserInputError, match="CRC-32"):
        _check_zip_uncompressed_size(forged, "DOCX")

    # Verify the streaming actual-bytes cap rejects any member stream exceeding MAX_ARCHIVE_UNCOMPRESSED_BYTES.
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda self, info, mode="r": io.BytesIO(payload))
    with pytest.raises(ParserInputError, match="превышает лимит"):
        _check_zip_uncompressed_size(forged, "DOCX")
