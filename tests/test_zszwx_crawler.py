from __future__ import annotations

import json

from zszwx_crawler import CrawlConfig, crawl_zszwx, normalize_zszwx_row


SAMPLE_ROW = {
    "id": 24494,
    "referenceNumber": "804666",
    "title": "中国资本市场：第三种模式",
    "originInfo": "《财贸经济》(京)2022年第5期 第19-35页",
    "journalName": "《投资与证券》",
    "period": "2022年10期",
    "authorList": [
        {
            "code": "wuxiaoqiu",
            "name": "吴晓求",
            "organization": {"code": "zhongguorenmindaxue", "name": "中国人民大学"},
        }
    ],
    "mainContent": "摘要内容",
    "subjectTitleList": [{"id": 1, "name": "资本市场"}],
    "cnList": [],
    "statistics": {"clickNum": 10},
}


def test_normalize_zszwx_row_maps_to_paper_schema():
    record = normalize_zszwx_row(SAMPLE_ROW)
    assert record["paper_id"] == "zszwx:804666"
    assert record["title"] == SAMPLE_ROW["title"]
    assert record["abstract"] == "摘要内容"
    assert record["year"] == 2022
    assert record["authors"] == ["吴晓求"]
    assert record["institutions"] == ["中国人民大学"]
    assert record["venue"] == "财贸经济"
    assert record["keywords"] == ["资本市场"]
    assert record["raw"]["detail_url"].endswith("id=24494&referenceNumber=804666")
    assert len(record["raw"]["dedup_key"]) == 64


def test_normalize_repairs_utf8_latin1_mojibake():
    row = {**SAMPLE_ROW, "title": "ä¸­å›½èµ„æœ¬å¸‚åœº"}
    assert normalize_zszwx_row(row)["title"] == "中国资本市场"


def test_crawl_is_bounded_and_resumable(tmp_path):
    output = tmp_path / "papers.jsonl"
    calls = []

    def fake_open(request, timeout):
        if request.full_url.endswith("/robots.txt"):
            return b"User-agent: *\nAllow: /\n"
        payload = json.loads(request.data)
        calls.append(payload)
        row = {**SAMPLE_ROW, "id": payload["page"], "referenceNumber": str(payload["page"])}
        return json.dumps({"code": 200, "data": {"total": 2, "rows": [row]}}).encode()

    first = crawl_zszwx(
        CrawlConfig(output=output, max_records=1, page_size=1, delay_seconds=1.0),
        opener=fake_open,
        sleep=lambda _: None,
    )
    second = crawl_zszwx(
        CrawlConfig(output=output, max_records=1, page_size=1, delay_seconds=1.0),
        opener=fake_open,
        sleep=lambda _: None,
    )

    rows = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert first["added"] == 1
    assert second["added"] == 1
    assert [row["paper_id"] for row in rows] == ["zszwx:1", "zszwx:2"]
    assert [call["page"] for call in calls] == [1, 2]


def test_resume_rejects_changed_page_size(tmp_path):
    output = tmp_path / "papers.jsonl"
    output.write_text("", encoding="utf-8")
    output.with_suffix(".jsonl.state.json").write_text(
        json.dumps({"next_page": 2, "page_size": 10}), encoding="utf-8"
    )
    try:
        crawl_zszwx(
            CrawlConfig(output=output, max_records=1, page_size=50, delay_seconds=1.0),
            opener=lambda request, timeout: b"User-agent: *\nAllow: /\n",
            sleep=lambda _: None,
        )
    except ValueError as exc:
        assert "page_size=10" in str(exc)
    else:
        raise AssertionError("expected changed checkpoint page size to be rejected")
