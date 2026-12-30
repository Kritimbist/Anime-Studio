from __future__ import annotations

import io
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
ALLOWED_EXTENSIONS = frozenset({".docx", ".md", ".txt"})

_MD_HEADING_RE = re.compile(r"^#{1,2}\s+(.+?)\s*$")
_NOVEL_HEADING_RE = re.compile(
    r"^(?:Chapter|Ch\.|Episode|Ep\.|Act)\s+[\dIVXLCDM]+(?:\s*[:.\-–—]\s*.*)?$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ChapterDraft:
    chapter_index: int
    title: str
    content_md: str
    word_count: int


def count_words(text: str) -> int:
    return len(text.split())


def extract_text_from_upload(filename: str, content: bytes) -> str:
    """Extracts clean markdown-flavored text from .docx, .md, or .txt uploads."""
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit.")

    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError(f"Unsupported file type {ext!r}. Allowed: .docx, .md, .txt")

    if ext == ".docx":
        import docx  # lazy import so pure modules don't require python-docx until needed

        document = docx.Document(io.BytesIO(content))
        parts: list[str] = []
        for para in document.paragraphs:
            text = (para.text or "").strip()
            if not text:
                continue
            style_name = (para.style.name if para.style is not None else "") or ""
            lower_style = style_name.lower()
            if lower_style.startswith("heading 1"):
                parts.append(f"# {text}")
            elif lower_style.startswith("heading 2"):
                parts.append(f"## {text}")
            else:
                parts.append(text)
        return "\n\n".join(parts)

    # .md / .txt — strip UTF-8 BOM if present
    try:
        return content.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n").strip()
    except UnicodeDecodeError as exc:
        raise ValueError("Text/Markdown files must be valid UTF-8.") from exc


def _match_heading(line: str) -> str | None:
    stripped = line.strip()
    if not stripped:
        return None
    md_match = _MD_HEADING_RE.match(stripped)
    if md_match:
        return md_match.group(1).strip()
    if _NOVEL_HEADING_RE.match(stripped):
        return stripped
    return None


def split_into_chapters(raw_text: str, fallback_title: str) -> list[dict[str, Any]]:
    """Splits extracted text on Markdown H1/H2 or novel chapter headings."""
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").strip()
    default_title = Path(fallback_title).stem.replace("_", " ").strip() or "Chapter 1"
    if not normalized:
        return [
            {
                "chapter_index": 1,
                "title": default_title,
                "content_md": "",
                "word_count": 0,
            }
        ]

    lines = normalized.split("\n")
    sections: list[tuple[str, list[str]]] = []
    current_title: str | None = None
    current_lines: list[str] = []

    for line in lines:
        heading = _match_heading(line)
        if heading is not None:
            if current_title is not None or any(l.strip() for l in current_lines):
                title_to_save = current_title or f"{default_title} — Intro"
                sections.append((title_to_save, current_lines))
            current_title = heading
            current_lines = []
        else:
            current_lines.append(line)

    if current_title is not None or any(l.strip() for l in current_lines):
        sections.append((current_title or default_title, current_lines))

    # If no headings matched at all, keep one clean chapter titled from filename
    if not sections:
        sections = [(default_title, lines)]

    chapters: list[dict[str, Any]] = []
    for idx, (title, body_lines) in enumerate(sections, start=1):
        body = "\n".join(body_lines).strip()
        chapters.append(
            {
                "chapter_index": idx,
                "title": title[:200],
                "content_md": body,
                "word_count": count_words(body),
            }
        )
    return chapters


def chunk_text_for_llm(
    text: str,
    *,
    max_words: int = 4000,
    overlap_words: int = 200,
) -> list[str]:
    """Splits long chapters on paragraph boundaries with word overlap for LLMs."""
    cleaned = text.strip()
    if not cleaned:
        return [""]
    if count_words(cleaned) <= max_words:
        return [cleaned]

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    chunks: list[str] = []
    current_paras: list[str] = []
    current_words = 0

    for para in paragraphs:
        p_words = count_words(para)
        if current_paras and current_words + p_words > max_words:
            chunks.append("\n\n".join(current_paras))
            # Build trailing overlap buffer from the end of the previous chunk
            overlap_paras: list[str] = []
            ov_count = 0
            for prev_p in reversed(current_paras):
                pw = count_words(prev_p)
                if overlap_paras and ov_count + pw > overlap_words:
                    break
                overlap_paras.insert(0, prev_p)
                ov_count += pw
                if ov_count >= overlap_words:
                    break
            current_paras = overlap_paras
            current_words = sum(count_words(x) for x in current_paras)

        current_paras.append(para)
        current_words += p_words

    if current_paras:
        chunks.append("\n\n".join(current_paras))

    return chunks


def _normalize_name(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", "", name.lower())).strip()


def dedupe_settei_candidates(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Deduplicates extracted Settei entities by (kind, normalized name) and merges anchors."""
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []

    for item in items:
        kind = str(item.get("kind", "character")).strip().lower()
        name = str(item.get("display_name", "")).strip()
        if not name:
            continue
        key = (kind, _normalize_name(name))
        anchors = [str(a).strip() for a in item.get("anchor_phrases", []) if str(a).strip()]

        if key not in seen:
            entry = {
                "kind": kind if kind in {"character", "prop", "environment"} else "character",
                "entity_code": str(item.get("entity_code", "")).strip(),
                "display_name": name,
                "anchor_phrases": list(dict.fromkeys(anchors)),
                "voice_profile": item.get("voice_profile"),
                "notes_md": str(item.get("notes_md", "")).strip(),
            }
            seen[key] = entry
            order.append(key)
        else:
            existing = seen[key]
            merged = list(dict.fromkeys([*existing["anchor_phrases"], *anchors]))
            existing["anchor_phrases"] = merged
            if not existing.get("notes_md") and item.get("notes_md"):
                existing["notes_md"] = str(item["notes_md"]).strip()
            if not existing.get("voice_profile") and item.get("voice_profile"):
                existing["voice_profile"] = item["voice_profile"]

    return [seen[k] for k in order]

