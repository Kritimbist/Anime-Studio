from __future__ import annotations

import copy
import json
from pathlib import Path

from studio_engine.schemas.ekonte import EKonteDocument, validate_ekonte_document

EXAMPLE_PATH = Path(__file__).resolve().parents[1] / "examples" / "rainy_rooftop_ep01_ekonte.json"


def _load_example() -> dict:
    return json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))


def test_example_ekonte_is_valid() -> None:
    doc = EKonteDocument.model_validate(_load_example())
    assert validate_ekonte_document(doc) == []


def test_invariant_1_duration_bounds() -> None:
    raw = _load_example()
    raw["cuts"][0]["duration_sec"] = 50
    doc = EKonteDocument.model_validate(raw)
    errs = validate_ekonte_document(doc)
    assert any("Invariant 1" in e for e in errs)

    raw2 = _load_example()
    raw2["cuts"][0]["routing"]["primary_model"] = "kling_4_0"
    raw2["cuts"][0]["duration_sec"] = 35
    doc2 = EKonteDocument.model_validate(raw2)
    errs2 = validate_ekonte_document(doc2)
    assert any("Invariant 1" in e for e in errs2)


def test_invariant_2_max_ref_slots() -> None:
    raw = _load_example()
    for idx in range(4, 13):
        raw["cuts"][0]["references"]["props"].append(
            {"entity_code": f"PRP-{idx:02d}", "slot": f"@{idx}", "anchor_phrases": []}
        )
    doc = EKonteDocument.model_validate(raw)
    errs = validate_ekonte_document(doc)
    assert any("Invariant 2" in e for e in errs)


def test_invariant_3_prompt_length_cap() -> None:
    raw = _load_example()
    raw["cuts"][0]["kling_4_5_prompt_blocks"]["medium_and_visual_rules"] = "x" * 10050
    doc = EKonteDocument.model_validate(raw)
    errs = validate_ekonte_document(doc)
    assert any("Invariant 3" in e for e in errs)


def test_invariant_4_missing_anchor_phrase() -> None:
    raw = _load_example()
    raw["cuts"][0]["kling_4_5_prompt_blocks"]["subject_and_prop_anchors"] = (
        "Youth in a plain coat."
    )
    doc = EKonteDocument.model_validate(raw)
    errs = validate_ekonte_document(doc)
    assert any("Invariant 4" in e for e in errs)


def test_invariant_5_dag_missing_and_cycle() -> None:
    raw_missing = _load_example()
    raw_missing["cuts"][1]["continuity"]["depends_on_cut"] = "S99-C999"
    doc_missing = EKonteDocument.model_validate(raw_missing)
    errs_missing = validate_ekonte_document(doc_missing)
    assert any("not found" in e for e in errs_missing)

    raw_cycle = copy.deepcopy(_load_example())
    raw_cycle["cuts"][0]["continuity"]["depends_on_cut"] = "S02-C015"
    doc_cycle = EKonteDocument.model_validate(raw_cycle)
    errs_cycle = validate_ekonte_document(doc_cycle)
    assert any("cycle" in e for e in errs_cycle)

