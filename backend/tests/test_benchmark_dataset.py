"""Tests for the benchmark dataset loader (scripts/run_grounded_benchmark.py's
load_dataset), covering the Phase 2 requirement that the benchmark framework
be reusable across JSON/JSONL/CSV, not hardcoded to one file's shape."""
from __future__ import annotations

import json

import pytest

from scripts.run_grounded_benchmark import load_dataset


def _write(tmp_path, name, content):
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return str(p)


def test_load_json_array():
    items = load_dataset("benchmarks/grounded_synthesis_benchmark.json")
    assert len(items) > 0
    assert all("id" in i and "question" in i and "collection_id" in i for i in items)


def test_load_json_normalizes_defaults(tmp_path):
    path = _write(tmp_path, "d.json", json.dumps([
        {"id": "x1", "question": "Q?", "collection_id": "coll_1"},
    ]))
    items = load_dataset(path)
    assert items[0]["question_type"] == "general"
    assert items[0]["document_id"] is None
    assert items[0]["expected_answer"] == ""
    assert items[0]["expected_sources"] == []
    assert items[0]["must_not_claim"] == []


def test_load_json_missing_required_field_raises(tmp_path):
    path = _write(tmp_path, "d.json", json.dumps([{"id": "x1", "question": "Q?"}]))
    with pytest.raises(ValueError, match="collection_id"):
        load_dataset(path)


def test_load_jsonl_one_item_per_line(tmp_path):
    lines = [
        json.dumps({"id": "a", "question": "Q1?", "collection_id": "coll_1"}),
        json.dumps({"id": "b", "question": "Q2?", "collection_id": "coll_1", "must_not_claim": ["x"]}),
    ]
    path = _write(tmp_path, "d.jsonl", "\n".join(lines) + "\n")
    items = load_dataset(path)
    assert [i["id"] for i in items] == ["a", "b"]
    assert items[1]["must_not_claim"] == ["x"]


def test_load_jsonl_skips_blank_lines(tmp_path):
    content = json.dumps({"id": "a", "question": "Q1?", "collection_id": "coll_1"}) + "\n\n\n"
    path = _write(tmp_path, "d.jsonl", content)
    assert len(load_dataset(path)) == 1


def test_load_csv_splits_pipe_separated_list_fields(tmp_path):
    content = (
        "id,question,collection_id,document_id,question_type,expected_sources,must_not_claim\n"
        'c1,"What is X?",coll_1,doc_1,fact_lookup,doc_1|doc_2,"phrase a|phrase b"\n'
    )
    path = _write(tmp_path, "d.csv", content)
    items = load_dataset(path)
    assert items[0]["expected_sources"] == ["doc_1", "doc_2"]
    assert items[0]["must_not_claim"] == ["phrase a", "phrase b"]
    assert items[0]["document_id"] == "doc_1"


def test_load_csv_empty_list_cell_becomes_empty_list(tmp_path):
    content = "id,question,collection_id,expected_sources\nc1,Q?,coll_1,\n"
    path = _write(tmp_path, "d.csv", content)
    assert load_dataset(path)[0]["expected_sources"] == []


def test_load_unsupported_extension_raises(tmp_path):
    path = _write(tmp_path, "d.yaml", "id: x")
    with pytest.raises(ValueError, match="Unsupported benchmark dataset format"):
        load_dataset(path)


def test_load_missing_file_raises():
    with pytest.raises(FileNotFoundError):
        load_dataset("benchmarks/does_not_exist.json")


def test_all_three_formats_of_the_same_data_normalize_identically(tmp_path):
    item = {"id": "x1", "question": "Q?", "collection_id": "coll_1", "document_id": "doc_1"}
    json_path = _write(tmp_path, "d.json", json.dumps([item]))
    jsonl_path = _write(tmp_path, "d.jsonl", json.dumps(item))
    csv_path = _write(
        tmp_path, "d.csv",
        "id,question,collection_id,document_id\nx1,Q?,coll_1,doc_1\n",
    )
    from_json = load_dataset(json_path)[0]
    from_jsonl = load_dataset(jsonl_path)[0]
    from_csv = load_dataset(csv_path)[0]
    for key in ("id", "question", "collection_id", "document_id", "question_type", "expected_sources", "must_not_claim"):
        assert from_json[key] == from_jsonl[key] == from_csv[key], key
