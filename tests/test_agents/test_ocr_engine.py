from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from pharma_ad_compliance.agents import ocr_engine
from pharma_ad_compliance.agents._llm import LLMOutputError, LLMUnavailableError
from pharma_ad_compliance.agents.parser_agent import ParserInputError, _ocr_image_bytes, parse
from pharma_ad_compliance.schemas import ImageCreative, OcrBox


def _make_png_bytes(width: int = 320, height: int = 120) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color=(255, 255, 255)).save(buf, format="PNG")
    return buf.getvalue()


async def test_local_ocr_returns_boxes_and_dimensions(monkeypatch):
    monkeypatch.setenv("PHARMA_AD_VISION_BACKEND", "local_ocr")
    monkeypatch.delenv("PHARMA_AD_VISION_MODEL", raising=False)

    png_bytes = _make_png_bytes(320, 120)

    def fake_engine(data: bytes):
        assert data == png_bytes
        raw = [
            # Line 2 (bottom) placed first to verify reading-order sort
            [[[10.2, 70.1], [210.8, 70.1], [210.8, 95.4], [10.2, 95.4]], "Дисклеймер", 0.91],
            # Line 1 right segment slightly higher y1 than left segment (skew)
            [[[180.0, 19.0], [330.5, 19.0], [330.5, 39.0], [180.0, 39.0]], "помогает", 0.88],
            # Line 1 left segment slightly out of bounds on the left
            [[[-5.0, 22.0], [140.0, 22.0], [140.0, 42.0], [-5.0, 42.0]], "Препарат", 0.97],
            # Empty text entry should be ignored
            [[[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0]], "   ", 0.50],
        ]
        return raw, [0.1, 0.2, 0.3]

    monkeypatch.setattr(ocr_engine, "_get_local_ocr_engine", lambda: fake_engine)

    result = await ocr_engine.extract_image_ocr(data=png_bytes, media_type="image/png")

    assert result.backend == "local_ocr"
    assert result.image_width == 320
    assert result.image_height == 120
    assert result.text == "Препарат\nпомогает\nДисклеймер"
    assert result.boxes == (
        OcrBox(text="Препарат", x1=0, y1=22, x2=140, y2=42, confidence=0.97),
        OcrBox(text="помогает", x1=180, y1=19, x2=320, y2=39, confidence=0.88),
        OcrBox(text="Дисклеймер", x1=10, y1=70, x2=211, y2=96, confidence=0.91),
    )


async def test_local_ocr_handles_empty_result(monkeypatch):
    monkeypatch.setenv("PHARMA_AD_VISION_BACKEND", "local_ocr")
    monkeypatch.setattr(ocr_engine, "_get_local_ocr_engine", lambda: (lambda _data: (None, None)))

    result = await ocr_engine.extract_image_ocr(data=_make_png_bytes(100, 50), media_type="image/png")

    assert result.backend == "local_ocr"
    assert result.text == ""
    assert result.boxes == ()
    assert result.image_width == 100
    assert result.image_height == 50


async def test_vlm_mode_calls_vision_llm_with_empty_boxes(monkeypatch):
    monkeypatch.setenv("PHARMA_AD_VISION_BACKEND", "vlm")
    monkeypatch.delenv("PHARMA_AD_VISION_MODEL", raising=False)
    monkeypatch.setenv("PHARMA_AD_FAST_MODEL", "fast-test-model")

    png_bytes = _make_png_bytes(200, 80)
    captured: dict[str, object] = {}

    async def fake_run_json(*, prompt, system_prompt, schema, model=None, images=None):
        captured["prompt"] = prompt
        captured["system_prompt"] = system_prompt
        captured["model"] = model
        captured["images"] = images
        return schema(text="Имеются противопоказания")

    monkeypatch.setattr(ocr_engine, "run_json", fake_run_json)

    def fail_if_local_called():
        raise AssertionError("local OCR should not run in vlm mode")

    monkeypatch.setattr(ocr_engine, "_get_local_ocr_engine", fail_if_local_called)

    result = await ocr_engine.extract_image_ocr(
        data=png_bytes,
        media_type="image/png",
        hint="баннера",
    )

    assert result.backend == "vlm"
    assert result.text == "Имеются противопоказания"
    assert result.boxes == ()
    assert result.image_width == 200
    assert result.image_height == 80
    assert captured["model"] == "fast-test-model"
    assert captured["images"] == [("image/png", png_bytes)]
    assert "баннера" in str(captured["prompt"])


async def test_hybrid_mode_combines_local_boxes_with_vlm_text(monkeypatch):
    monkeypatch.setenv("PHARMA_AD_VISION_BACKEND", "hybrid")
    png_bytes = _make_png_bytes(240, 90)
    expected_boxes = (
        OcrBox(text="Локальный текст", x1=10, y1=10, x2=150, y2=30, confidence=0.95),
    )

    def fake_engine(_data: bytes):
        return (
            [[[[10, 10], [150, 10], [150, 30], [10, 30]], "Локальный текст", 0.95]],
            [0.05],
        )

    monkeypatch.setattr(ocr_engine, "_get_local_ocr_engine", lambda: fake_engine)

    # 1. No vision_model configured -> falls back cleanly to local_ocr text without calling VLM.
    monkeypatch.delenv("PHARMA_AD_VISION_MODEL", raising=False)

    async def fail_run_json(**_kwargs):
        raise AssertionError("VLM should not be called when vision_model is unset")

    monkeypatch.setattr(ocr_engine, "run_json", fail_run_json)
    res_unconfigured = await ocr_engine.extract_image_ocr(data=png_bytes, media_type="image/png")
    assert res_unconfigured.backend == "hybrid"
    assert res_unconfigured.boxes == expected_boxes
    assert res_unconfigured.text == "Локальный текст"

    # 2. vision_model configured and succeeds -> VLM text + local pixel boxes.
    monkeypatch.setenv("PHARMA_AD_VISION_MODEL", "vision-test-model")
    captured_models: list[str | None] = []

    async def ok_run_json(*, schema, model=None, **_kwargs):
        captured_models.append(model)
        return schema(text="Уточнённый текст от VLM")

    monkeypatch.setattr(ocr_engine, "run_json", ok_run_json)
    res_ok = await ocr_engine.extract_image_ocr(data=png_bytes, media_type="image/png")
    assert res_ok.backend == "hybrid"
    assert res_ok.boxes == expected_boxes
    assert res_ok.text == "Уточнённый текст от VLM"
    assert captured_models == ["vision-test-model"]

    # 3. vision_model configured but errors -> falls back cleanly to local_ocr text.
    for exc in (LLMUnavailableError("down"), LLMOutputError("bad json")):

        async def failing_run_json(*_args, _exc=exc, **_kwargs):
            raise _exc

        monkeypatch.setattr(ocr_engine, "run_json", failing_run_json)
        res_fallback = await ocr_engine.extract_image_ocr(data=png_bytes, media_type="image/png")
        assert res_fallback.backend == "hybrid"
        assert res_fallback.boxes == expected_boxes
        assert res_fallback.text == "Локальный текст"


async def test_default_backend_selection(monkeypatch):
    monkeypatch.delenv("PHARMA_AD_VISION_BACKEND", raising=False)
    monkeypatch.delenv("PHARMA_AD_VISION_MODEL", raising=False)
    monkeypatch.setattr(ocr_engine, "_get_local_ocr_engine", lambda: (lambda _data: ([], None)))

    res_no_vlm = await ocr_engine.extract_image_ocr(data=_make_png_bytes(50, 50), media_type="image/png")
    assert res_no_vlm.backend == "local_ocr"

    monkeypatch.setenv("PHARMA_AD_VISION_MODEL", "qwen-vl")

    async def ok_run_json(*, schema, **_kwargs):
        return schema(text="vl text")

    monkeypatch.setattr(ocr_engine, "run_json", ok_run_json)
    res_with_vlm = await ocr_engine.extract_image_ocr(
        data=_make_png_bytes(50, 50),
        media_type="image/png",
    )
    assert res_with_vlm.backend == "hybrid"


async def test_extract_image_ocr_rejects_invalid_and_oversized_images(monkeypatch):
    with pytest.raises(ValueError):
        await ocr_engine.extract_image_ocr(data=b"not-an-image", media_type="image/png")

    monkeypatch.setattr(ocr_engine, "_MAX_IMAGE_PIXELS", 100)
    with pytest.raises(ValueError):
        await ocr_engine.extract_image_ocr(data=_make_png_bytes(20, 20), media_type="image/png")


async def test_parser_image_creative_attaches_ocr_boxes_and_size(tmp_path: Path, monkeypatch):
    img_path = tmp_path / "banner.png"
    img_path.write_bytes(_make_png_bytes(300, 100))

    boxes = (OcrBox(text="Слоган", x1=12, y1=8, x2=180, y2=32, confidence=0.99),)
    expected = ocr_engine.OcrResult(
        text="Слоган",
        boxes=boxes,
        image_width=300,
        image_height=100,
        backend="local_ocr",
    )

    async def fake_extract(*, data, media_type, hint="изображения"):
        assert media_type == "image/png"
        return expected

    monkeypatch.setattr("pharma_ad_compliance.agents.parser_agent.extract_image_ocr", fake_extract)

    parsed = await parse(ImageCreative(image_path=img_path, creative_id="c1"))
    assert parsed.source_kind == "image"
    assert parsed.creative_id == "c1"
    assert parsed.extracted_text == "Слоган"
    assert parsed.ocr_boxes == boxes
    assert parsed.image_size == (300, 100)
    assert parsed.metadata == {"image_path": str(img_path), "ocr_backend": "local_ocr"}

    # _ocr_image_bytes helper delegates cleanly and returns plain text for PDF fallback.
    assert await _ocr_image_bytes(data=b"x", media_type="image/png") == "Слоган"


async def test_parser_image_creative_wraps_bad_image_as_parser_input_error(tmp_path: Path):
    bad_path = tmp_path / "corrupt.png"
    bad_path.write_bytes(b"corrupt")

    with pytest.raises(ParserInputError):
        await parse(ImageCreative(image_path=bad_path))
