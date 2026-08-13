from __future__ import annotations

import json

from citation_enrichment import _append_verified_jsonl_record


def test_verified_jsonl_append_persists_exact_utf8_records(tmp_path):
    output = tmp_path / "records.jsonl"
    records = [
        {"paper_id": "p:1", "title": "第一篇论文"},
        {"paper_id": "p:2", "title": "第二篇论文"},
    ]
    with output.open("w+b") as handle:
        for record in records:
            _append_verified_jsonl_record(handle, output, record)

    actual = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert actual == records
