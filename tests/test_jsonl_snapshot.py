from __future__ import annotations

import json

from jsonl_snapshot import snapshot_complete_jsonl


def test_snapshot_stops_before_torn_utf8_json_record(tmp_path):
    source = tmp_path / "live.jsonl"
    output = tmp_path / "snapshot.jsonl"
    complete = (
        json.dumps({"paper_id": "p:1", "title": "完整论文"}, ensure_ascii=False)
        + "\n"
    ).encode("utf-8")
    torn = json.dumps(
        {"paper_id": "p:2", "title": "未完成论文"}, ensure_ascii=False
    ).encode("utf-8")[:-2]
    source.write_bytes(complete + torn)

    report = snapshot_complete_jsonl(source, output)

    assert report["records"] == 1
    assert report["verified"] is True
    assert report["skipped_incomplete_tail"] is True
    assert output.read_bytes() == complete


def test_snapshot_rejects_same_source_and_output(tmp_path):
    source = tmp_path / "live.jsonl"
    source.write_text("{}\n", encoding="utf-8")
    try:
        snapshot_complete_jsonl(source, source)
    except ValueError as exc:
        assert "different" in str(exc)
    else:
        raise AssertionError("Expected ValueError")


def test_snapshot_can_quarantine_complete_invalid_line_and_continue(tmp_path):
    source = tmp_path / "live.jsonl"
    output = tmp_path / "snapshot.jsonl"
    quarantine = tmp_path / "invalid.bin"
    first = b'{"paper_id":"p:1"}\n'
    invalid = b'\x87broken\n'
    second = b'{"paper_id":"p:2"}\n'
    source.write_bytes(first + invalid + second)

    report = snapshot_complete_jsonl(
        source,
        output,
        skip_invalid=True,
        quarantine_path=quarantine,
    )

    assert report["records"] == 2
    assert report["invalid_record_count"] == 1
    assert report["invalid_records"][0]["line_number"] == 2
    assert output.read_bytes() == first + second
    assert quarantine.read_bytes() == invalid
