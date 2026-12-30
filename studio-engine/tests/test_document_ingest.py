from __future__ import annotations

import io

import docx
import pytest

from studio_engine.ingest.documents import (
    MAX_UPLOAD_BYTES,
    chunk_text_for_llm,
    dedupe_settei_candidates,
    extract_text_from_upload,
    split_into_chapters,
)


@pytest.mark.unit
def test_extract_docx_headings_and_paragraphs() -> None:
    d = docx.Document()
    d.add_heading("Chapter 1: Rainy Rooftop", level=1)
    d.add_paragraph("The bell rang six minutes late.")
    d.add_heading("Scene Notes", level=2)
    d.add_paragraph("Rain hit the rusted brass pocket watch.")
    buf = io.BytesIO()
    d.save(buf)

    text = extract_text_from_upload("novel.docx", buf.getvalue())
    assert "# Chapter 1: Rainy Rooftop" in text
    assert "## Scene Notes" in text
    assert "The bell rang six minutes late." in text


@pytest.mark.unit
def test_extract_md_strips_utf8_bom() -> None:
    raw = b"\xef\xbb\xbf# Chapter 1\n\nHello anime world."
    out = extract_text_from_upload("script.md", raw)
    assert out.startswith("# Chapter 1")
    assert not out.startswith("\ufeff")


@pytest.mark.unit
def test_extract_rejects_bad_extension_and_oversize() -> None:
    with pytest.raises(ValueError, match="Unsupported file type"):
        extract_text_from_upload("archive.pdf", b"data")
    with pytest.raises(ValueError, match="25 MB"):
        extract_text_from_upload("huge.txt", b"a" * (MAX_UPLOAD_BYTES + 1))


@pytest.mark.unit
def test_split_into_chapters_regex_and_fallback() -> None:
    novel = "Chapter 1: Bell\n\nFirst beat.\n\nChapter 2: Roof\n\nSecond beat."
    chs = split_into_chapters(novel, "book.txt")
    assert len(chs) == 2
    assert chs[0]["title"] == "Chapter 1: Bell"
    assert chs[1]["chapter_index"] == 2
    assert chs[1]["content_md"] == "Second beat."

    single = split_into_chapters("Just plain prose with no headings.", "my_story.txt")
    assert len(single) == 1
    assert single[0]["title"] == "my story"


@pytest.mark.unit
def test_chunk_text_for_llm_with_overlap() -> None:
    para = " ".join(f"word{i}" for i in range(150))
    long_text = "\n\n".join([para] * 12)  # 1,800 words
    chunks = chunk_text_for_llm(long_text, max_words=500, overlap_words=150)
    assert len(chunks) >= 4
    # Overlap guarantees trailing paragraph appears at start of next chunk
    assert chunks[0].split("\n\n")[-1] == chunks[1].split("\n\n")[0]


@pytest.mark.unit
def test_dedupe_settei_candidates_merges_anchors() -> None:
    items = [
        {"kind": "character", "entity_code": "CHR-01", "display_name": "Ren", "anchor_phrases": ["torn left cuff"]},
        {"kind": "character", "entity_code": "CHR-02", "display_name": "Ren!", "anchor_phrases": ["silver ear stud", "torn left cuff"]},
        {"kind": "prop", "entity_code": "PRP-01", "display_name": "Watch", "anchor_phrases": ["cracked glass"]},
    ]
    out = dedupe_settei_candidates(items)
    assert len(out) == 2
    assert out[0]["anchor_phrases"] == ["torn left cuff", "silver ear stud"]

