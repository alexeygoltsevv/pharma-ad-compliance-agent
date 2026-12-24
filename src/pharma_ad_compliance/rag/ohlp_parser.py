"""Section parser and overlap chunker for Russian ОХЛП / ИМП documents."""
from __future__ import annotations

import re
from typing import Final

from pydantic import BaseModel, ConfigDict

# Canonical unnumbered ИМП prose headings mapped to EAEU/RF ОХЛП section codes.
# Ordered longest-first so more specific phrases match before prefixes.
_PROSE_HEADING_MAP: Final[tuple[tuple[str, str], ...]] = (
    ("особые указания и меры предосторожности при применении", "4.4"),
    ("применение при беременности и в период грудного вскармливания", "4.6"),
    ("влияние на способность управлять транспортными средствами, механизмами", "4.7"),
    ("влияние на способность управлять транспортными средствами", "4.7"),
    ("взаимодействие с другими лекарственными препаратами", "4.5"),
    ("взаимодействие с другими лекарственными средствами", "4.5"),
    ("способ применения и режим дозирования", "4.2"),
    ("режим дозирования и способ применения", "4.2"),
    ("фертильность, беременность и лактация", "4.6"),
    ("беременность и лактация", "4.6"),
    ("лекарственное взаимодействие", "4.5"),
    ("способ применения и дозы", "4.2"),
    ("показания к применению", "4.1"),
    ("нежелательные реакции", "4.8"),
    ("меры предосторожности", "4.4"),
    ("побочное действие", "4.8"),
    ("побочные действия", "4.8"),
    ("побочные эффекты", "4.8"),
    ("противопоказания", "4.3"),
    ("режим дозирования", "4.2"),
    ("особые указания", "4.4"),
    ("передозировка", "4.9"),
)

# Canonical prefixes for top-level numbered ОХЛП sections (1. .. 6.) so ordinary
# numbered dosage instructions like "1. Принять таблетку после еды." do not split.
_TOP_LEVEL_PREFIXES: Final[dict[str, tuple[str, ...]]] = {
    "1": ("наименование",),
    "2": ("качественный", "состав"),
    "3": ("лекарственная форма", "лекарственные формы"),
    "4": ("клинические данные", "клинические свойства"),
    "5": ("фармакологические",),
    "6": ("фармацевтические",),
}

_MD_PREFIX_RE: Final = re.compile(r"^\s{0,3}(?:#{1,6}\s+)?")
_NUMERIC_SUBSECTION_RE: Final = re.compile(
    r"^(4\.[1-9]|5\.[1-3]|6\.[1-6])\.?(?:\s+(.*))?$"
)
_NUMERIC_TOP_RE: Final = re.compile(r"^([1-6])\.\s+(.+)$")
_SENTENCE_BOUNDARY_RE: Final = re.compile(r"[.!?;]\s+")
_WHITESPACE_RE: Final = re.compile(r"\s+")


class OhlpSection(BaseModel):
    """Single parsed (and optionally chunked) section of an ОХЛП / ИМП document."""

    model_config = ConfigDict(frozen=True)

    code: str
    title: str
    content: str


def _normalize_heading_key(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", text.strip().lower().replace("ё", "е"))


def _strip_heading_decorations(line: str) -> tuple[str, bool]:
    """Strip leading markdown `#` / bold markers; return `(cleaned, is_markdown_heading)`."""
    md_match = _MD_PREFIX_RE.match(line)
    is_md = bool(md_match and "#" in md_match.group(0))
    cleaned = line[md_match.end() :] if md_match else line
    cleaned = cleaned.strip()
    if cleaned.startswith("**") and cleaned.endswith("**") and len(cleaned) > 4:
        cleaned = cleaned[2:-2].strip()
        is_md = True
    return cleaned, is_md


def _match_heading(line: str) -> tuple[str, str, str] | None:
    """Return `(section_code, title, inline_body)` if `line` is an ОХЛП/ИМП heading."""
    cleaned, is_md = _strip_heading_decorations(line)
    if not cleaned:
        return None

    sub_match = _NUMERIC_SUBSECTION_RE.match(cleaned)
    if sub_match:
        code = sub_match.group(1)
        rest = (sub_match.group(2) or "").strip()
        if not rest:
            return code, "", ""
        if len(rest) > 160 and ":" not in rest:
            return None
        title, sep, inline = rest.partition(":")
        title_clean = title.strip().rstrip(".")
        if sep and inline.strip():
            return code, title_clean, inline.strip()
        return code, rest.rstrip(":.").strip(), ""

    top_match = _NUMERIC_TOP_RE.match(cleaned)
    if top_match:
        code = top_match.group(1)
        rest = top_match.group(2).strip()
        norm_rest = _normalize_heading_key(rest)
        prefixes = _TOP_LEVEL_PREFIXES.get(code, ())
        is_canonical = any(norm_rest.startswith(prefix) for prefix in prefixes)
        is_upper_heading = (
            len(rest) <= 100
            and not rest.endswith(".")
            and any(ch.isalpha() for ch in rest)
            and rest == rest.upper()
        )
        if is_canonical or is_md or is_upper_heading:
            title, sep, inline = rest.partition(":")
            if sep and inline.strip():
                return code, title.strip().rstrip("."), inline.strip()
            return code, rest.rstrip(":.").strip(), ""

    # Unnumbered classic ИМП prose heading (standalone or `Heading: inline body`).
    norm_full = _normalize_heading_key(cleaned)
    for phrase, code in _PROSE_HEADING_MAP:
        if not norm_full.startswith(phrase):
            continue
        raw_suffix = cleaned[len(phrase) :].strip()
        if raw_suffix in ("", ":", "."):
            return code, cleaned.rstrip(":.").strip(), ""
        if raw_suffix.startswith(":"):
            inline = raw_suffix[1:].strip()
            title = cleaned[: len(phrase)].strip()
            return code, title, inline
        # Guard against prose sentences like "Противопоказания указаны выше."
        return None
    return None


def _find_clean_cut(text: str, start: int, end: int, min_cut: int) -> int:
    """Pick the cleanest break offset in `[min_cut, end]`, preferring paragraph/sentence ends."""
    window_start = max(start, min_cut)
    window = text[window_start:end]

    para_idx = window.rfind("\n\n")
    if para_idx != -1:
        return window_start + para_idx

    line_idx = window.rfind("\n")
    if line_idx != -1:
        return window_start + line_idx

    last_sent_end = -1
    for match in _SENTENCE_BOUNDARY_RE.finditer(window):
        last_sent_end = match.end()
    if last_sent_end != -1:
        return window_start + last_sent_end

    ws_idx = -1
    for idx in range(len(window) - 1, -1, -1):
        if window[idx].isspace():
            ws_idx = idx
            break
    if ws_idx != -1:
        return window_start + ws_idx

    return end


def _split_with_overlap(
    text: str,
    *,
    max_chunk_chars: int,
    overlap_chars: int,
) -> list[str]:
    """Split `text` into non-empty chunks `<= max_chunk_chars` with character/word overlap."""
    stripped = text.strip()
    if not stripped:
        return []
    if len(stripped) <= max_chunk_chars:
        return [stripped]

    chunks: list[str] = []
    n = len(stripped)
    start = 0

    while start < n:
        end = min(n, start + max_chunk_chars)
        if end == n:
            tail = stripped[start:end].strip()
            if tail:
                chunks.append(tail)
            break

        min_cut = start + max(overlap_chars + 1, max_chunk_chars // 2)
        min_cut = min(min_cut, end)
        cut = _find_clean_cut(stripped, start, end, min_cut)
        if cut <= start:
            cut = end

        chunk = stripped[start:cut].strip()
        if chunk:
            chunks.append(chunk)

        if cut >= n:
            break

        if overlap_chars == 0:
            next_start = cut
            while next_start < n and stripped[next_start].isspace():
                next_start += 1
        else:
            raw_next = max(start + 1, cut - overlap_chars)
            next_start = raw_next
            # Snap forward to a word boundary when inside a word so overlap stays readable.
            if (
                raw_next > start
                and not stripped[raw_next].isspace()
                and not stripped[raw_next - 1].isspace()
            ):
                ws_pos = next_start
                while ws_pos < cut and not stripped[ws_pos].isspace():
                    ws_pos += 1
                if ws_pos < cut:
                    while ws_pos < cut and stripped[ws_pos].isspace():
                        ws_pos += 1
                    if ws_pos < cut:
                        next_start = ws_pos

        if next_start <= start:
            next_start = start + 1
        start = next_start

    return chunks


def parse_ohlp_sections(
    raw_text: str,
    *,
    max_chunk_chars: int = 1500,
    overlap_chars: int = 150,
) -> list[OhlpSection]:
    """Parse raw Russian ОХЛП / ИМП text into typed, length-bounded sections."""
    if max_chunk_chars <= 0:
        raise ValueError("max_chunk_chars must be positive")
    if overlap_chars < 0 or overlap_chars >= max_chunk_chars:
        raise ValueError("overlap_chars must satisfy 0 <= overlap_chars < max_chunk_chars")

    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []

    raw_sections: list[tuple[str, str, list[str]]] = []
    current_code = "other"
    current_title = "Общие сведения"
    current_lines: list[str] = []

    def _flush() -> None:
        body = "\n".join(current_lines).strip()
        if body:
            raw_sections.append((current_code, current_title, [body]))

    for line in normalized.splitlines():
        heading = _match_heading(line)
        if heading is not None:
            _flush()
            current_code, current_title, inline_body = heading
            current_lines = [inline_body] if inline_body else []
        else:
            current_lines.append(line)
    _flush()

    sections: list[OhlpSection] = []
    for code, title, parts in raw_sections:
        body = "\n".join(parts).strip()
        for chunk in _split_with_overlap(
            body,
            max_chunk_chars=max_chunk_chars,
            overlap_chars=overlap_chars,
        ):
            sections.append(OhlpSection(code=code, title=title, content=chunk))
    return sections
