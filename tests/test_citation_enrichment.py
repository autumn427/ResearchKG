from __future__ import annotations

import json
import sqlite3

from citation_enrichment import (
    CITATION_RESOLVER_VERSION,
    CitationCrawlConfig,
    crawl_zszwx_references,
    enrich_citations,
    sync_citations_to_neo4j,
)


def _paper(paper_id, title, source_id, year):
    return {
        "paper_id": paper_id,
        "title": title,
        "year": year,
        "raw": {"source_id": source_id, "reference_number": paper_id.split(":")[-1]},
    }


def test_reference_crawl_is_bounded_paginated_and_resumable(tmp_path):
    papers = tmp_path / "papers.jsonl"
    output = tmp_path / "references.jsonl"
    rows = [_paper("p:1", "论文一", 1, 2022), _paper("p:2", "论文二", 2, 2023)]
    papers.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    calls = []
    transient_failures = {1}

    def fake_open(request, timeout):
        if request.full_url.endswith("/robots.txt"):
            return b"User-agent: *\nAllow: /\n"
        payload = json.loads(request.data)
        calls.append(payload)
        if payload["id"] in transient_failures:
            transient_failures.remove(payload["id"])
            return json.dumps({"code": 501, "msg": "temporary"}).encode("utf-8")
        references = ["[1]作者：《目标论文》，《期刊》2020年第1期."]
        return json.dumps(
            {"code": 200, "data": {"pageList": references, "count": 1}},
            ensure_ascii=False,
        ).encode("utf-8")

    first = crawl_zszwx_references(
        CitationCrawlConfig(papers=papers, output=output, max_papers=1, delay_seconds=1.0),
        opener=fake_open,
        sleep=lambda _: None,
    )
    second = crawl_zszwx_references(
        CitationCrawlConfig(papers=papers, output=output, max_papers=1, delay_seconds=1.0),
        opener=fake_open,
        sleep=lambda _: None,
    )
    records = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert first["added_papers"] == second["added_papers"] == 1
    assert second["references_in_output"] == 2
    assert [row["source_paper_id"] for row in records] == ["p:1", "p:2"]
    assert len(calls) == 3


def test_reference_crawl_quarantines_hard_failure_and_honors_cooldown(tmp_path):
    papers = tmp_path / "papers.jsonl"
    output = tmp_path / "references.jsonl"
    rows = [
        _paper("p:1", "失败论文", 1, 2021),
        _paper("p:2", "成功论文", 2, 2022),
        _paper("p:3", "后续论文", 3, 2023),
    ]
    papers.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    calls = []

    def fake_open(request, timeout):
        if request.full_url.endswith("/robots.txt"):
            return b"User-agent: *\nAllow: /\n"
        payload = json.loads(request.data)
        calls.append(payload["id"])
        if payload["id"] == 1:
            return json.dumps({"code": 501, "msg": "broken detail page"}).encode()
        return json.dumps(
            {"code": 200, "data": {"pageList": [], "count": 0}}
        ).encode()

    config = CitationCrawlConfig(
        papers=papers,
        output=output,
        max_papers=1,
        delay_seconds=1.0,
        max_retries=0,
        failure_cooldown_seconds=3600,
    )
    first = crawl_zszwx_references(config, opener=fake_open, sleep=lambda _: None)
    second = crawl_zszwx_references(config, opener=fake_open, sleep=lambda _: None)

    records = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    failure_path = output.with_suffix(output.suffix + ".failures.jsonl")
    failures = [json.loads(line) for line in failure_path.read_text(encoding="utf-8").splitlines()]
    assert [row["source_paper_id"] for row in records] == ["p:2", "p:3"]
    assert first["added_papers"] == second["added_papers"] == 1
    assert first["failed_papers"] == 1
    assert second["failed_papers"] == 0
    assert second["cooldown_skipped_papers"] == 1
    assert failures[0]["source_paper_id"] == "p:1"
    assert failures[0]["response_code"] == 501
    assert calls == [1, 2, 3]


def test_reference_crawl_stops_between_verified_records(tmp_path):
    papers = tmp_path / "papers.jsonl"
    output = tmp_path / "references.jsonl"
    rows = [
        _paper("p:1", "first paper", 1, 2021),
        _paper("p:2", "second paper", 2, 2022),
    ]
    papers.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    completed_requests = 0

    def fake_open(request, timeout):
        nonlocal completed_requests
        if request.full_url.endswith("/robots.txt"):
            return b"User-agent: *\nAllow: /\n"
        completed_requests += 1
        return json.dumps(
            {"code": 200, "data": {"pageList": ["reference"], "count": 1}}
        ).encode()

    summary = crawl_zszwx_references(
        CitationCrawlConfig(
            papers=papers,
            output=output,
            max_papers=2,
            delay_seconds=1.0,
        ),
        opener=fake_open,
        sleep=lambda _: None,
        stop_requested=lambda: completed_requests >= 1,
    )

    records = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert summary["stopped_early"] is True
    assert summary["added_papers"] == 1
    assert [row["source_paper_id"] for row in records] == ["p:1"]


def test_enrichment_dry_run_apply_and_idempotency(tmp_path):
    db = tmp_path / "graph.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        CREATE TABLE nodes (
          node_id TEXT PRIMARY KEY, node_type TEXT NOT NULL, label TEXT NOT NULL,
          title TEXT, year INTEGER, source TEXT, source_url TEXT, properties_json TEXT NOT NULL
        );
        CREATE TABLE edges (
          edge_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
          relation_type TEXT NOT NULL, confidence REAL NOT NULL,
          evidence_json TEXT NOT NULL, properties_json TEXT NOT NULL,
          FOREIGN KEY(source_id) REFERENCES nodes(node_id),
          FOREIGN KEY(target_id) REFERENCES nodes(node_id)
        );
        """
    )
    nodes = [
        ("p:source", "paper", "源论文", "源论文", 2022, "{}"),
        ("p:target", "paper", "市场主导与银行主导：金融体系变迁的金融契约理论考察", "市场主导与银行主导：金融体系变迁的金融契约理论考察", 2005, "{}"),
        ("p:future", "paper", "未来论文标题", "未来论文标题", 2025, "{}"),
    ]
    connection.executemany(
        "INSERT INTO nodes(node_id,node_type,label,title,year,properties_json) VALUES(?,?,?,?,?,?)",
        nodes,
    )
    connection.commit()
    connection.close()

    records = tmp_path / "references.jsonl"
    record = {
        "source_paper_id": "p:source",
        "endpoint": "https://example.test/reference",
        "retrieved_at": "2026-08-08T00:00:00+00:00",
        "reported_count": 3,
        "references": [
            "[1]吴某：《市场主导与银行主导：金融体系变迁的金融契约理论考察》，《财贸经济》2005年第6期.",
            "[2]某某：《未来论文标题》，2025年.",
            "[3]张三.未收录的外部论文[J].外部研究，2018：1-8.",
        ],
    }
    records.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")

    dry_run = enrich_citations(db, records)
    assert dry_run["resolved_edges"] == 1
    with sqlite3.connect(db) as check:
        assert check.execute("SELECT COUNT(*) FROM edges").fetchone()[0] == 0

    applied = enrich_citations(db, records, apply=True)
    repeated = enrich_citations(db, records, apply=True)
    incremental = enrich_citations(db, records, apply=True, only_new=True)
    assert applied["resolved_edges"] == repeated["resolved_edges"] == 1
    assert applied["chronology_conflicts"] == 1
    assert applied["unresolved_references"] == 1
    assert applied["provisional_reference_nodes"] == 1
    assert applied["provisional_reference_edges"] == 1
    assert applied["processed_source_paper_ids"] == ["p:source"]
    assert incremental["input_records"] == 1
    assert incremental["records"] == 0
    assert incremental["skipped_unchanged_records"] == 1
    assert incremental["policy_stale_records"] == 0
    assert incremental["resolver_version"] == CITATION_RESOLVER_VERSION
    assert incremental["processed_source_paper_ids"] == []
    with sqlite3.connect(db) as check:
        assert check.execute("SELECT COUNT(*) FROM edges WHERE relation_type='CITES'").fetchone()[0] == 1
        assert check.execute(
            "SELECT COUNT(*) FROM edges WHERE relation_type='REFERENCES_WORK'"
        ).fetchone()[0] == 1
        provisional = check.execute(
            "SELECT label,year,source FROM nodes WHERE node_type='referenced_work'"
        ).fetchone()
        assert provisional == ("未收录的外部论文", 2018, "zszwx_reference")
        evidence = json.loads(check.execute(
            "SELECT evidence_json FROM edges WHERE relation_type='CITES'"
        ).fetchone()[0])
        assert evidence["matches"][0]["raw_reference"].startswith("[1]")
        statuses = dict(check.execute(
            "SELECT status, COUNT(*) FROM citation_resolution_audit GROUP BY status"
        ))
        assert statuses == {"chronology_conflict": 1, "resolved": 1, "unresolved": 1}
        resolver_version = check.execute(
            "SELECT resolver_version FROM citation_source_records WHERE source_paper_id='p:source'"
        ).fetchone()[0]
        assert resolver_version == CITATION_RESOLVER_VERSION

    with sqlite3.connect(db) as stale:
        stale.execute(
            "UPDATE citation_source_records SET resolver_version='legacy-policy' "
            "WHERE source_paper_id='p:source'"
        )
        stale.commit()
    stale_preview = enrich_citations(db, records, only_new=True)
    assert stale_preview["records"] == 1
    assert stale_preview["policy_stale_records"] == 1

    class FakeNeo4jClient:
        def __init__(self):
            self.calls = []

        def query(self, statement, parameters=None):
            self.calls.append((statement, parameters))
            return {}

        def rows(self, statement, parameters=None):
            return [{"count": 1}]

    client = FakeNeo4jClient()
    plan = sync_citations_to_neo4j(db, client)
    synced = sync_citations_to_neo4j(db, client, apply=True)
    assert plan["sqlite_edges"] == synced["neo4j_edges"] == 1
    assert synced["neo4j_provisional_nodes"] == synced["neo4j_provisional_edges"] == 1
    cite_call = next(
        call for call in client.calls
        if call[1] and call[1].get("rows") and "source_ids" in call[1]
    )
    assert cite_call[1]["rows"][0]["target_id"] == "p:target"

    incremental_client = FakeNeo4jClient()
    incremental_sync = sync_citations_to_neo4j(
        db,
        incremental_client,
        source_paper_ids=["p:source"],
        apply=True,
    )
    assert incremental_sync["sync_mode"] == "incremental"
    assert incremental_sync["source_papers"] == 1
    assert incremental_sync["selected_edges"] == 1
    assert incremental_sync["selected_provisional_nodes"] == 1


def test_joint_title_author_year_venue_resolution_is_conservative(tmp_path):
    db = tmp_path / "joint.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        CREATE TABLE nodes (
          node_id TEXT PRIMARY KEY, node_type TEXT NOT NULL, label TEXT NOT NULL,
          title TEXT, year INTEGER, source TEXT, source_url TEXT, properties_json TEXT NOT NULL
        );
        CREATE TABLE edges (
          edge_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
          relation_type TEXT NOT NULL, confidence REAL NOT NULL,
          evidence_json TEXT NOT NULL, properties_json TEXT NOT NULL,
          FOREIGN KEY(source_id) REFERENCES nodes(node_id),
          FOREIGN KEY(target_id) REFERENCES nodes(node_id)
        );
        """
    )
    connection.executemany(
        "INSERT INTO nodes(node_id,node_type,label,title,year,properties_json) VALUES(?,?,?,?,?,?)",
        [
            ("p:source", "paper", "源论文", "源论文", 2022, "{}"),
            (
                "p:target",
                "paper",
                "数字经济、普惠金融与包容性增长",
                "数字经济、普惠金融与包容性增长",
                2019,
                "{}",
            ),
            ("a:zhang", "author", "张三", None, None, "{}"),
            ("v:econ", "venue", "经济研究", None, None, "{}"),
        ],
    )
    connection.executemany(
        "INSERT INTO edges VALUES(?,?,?,?,?,?,?)",
        [
            ("e:author", "p:target", "a:zhang", "AUTHORED_BY", 1.0, "{}", "{}"),
            ("e:venue", "p:target", "v:econ", "PUBLISHED_IN", 1.0, "{}", "{}"),
        ],
    )
    connection.commit()
    connection.close()

    records = tmp_path / "joint.jsonl"
    record = {
        "source_paper_id": "p:source",
        "reported_count": 2,
        "references": [
            "[1]张三.数字经济与普惠金融与包容性增长[J].经济研究，2019.",
            "[2]李四.数字经济与普惠金融与包容性增长[J].经济研究，2019.",
        ],
    }
    records.write_text(json.dumps(record, ensure_ascii=False) + "\n", encoding="utf-8")
    report = enrich_citations(db, records, apply=True)
    assert report["resolved_edges"] == 1
    assert report["unresolved_references"] == 1
    with sqlite3.connect(db) as check:
        properties = json.loads(
            check.execute("SELECT properties_json FROM edges WHERE relation_type='CITES'").fetchone()[0]
        )
        assert properties["resolution_method"] == "joint_title_author_year_venue"
        audit = check.execute(
            "SELECT match_method FROM citation_resolution_audit WHERE status='resolved'"
        ).fetchone()[0]
        assert audit == "joint_title_author_year_venue"


def test_repeated_author_marker_inherits_previous_bibliography_author(tmp_path):
    db = tmp_path / "repeated-author.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        CREATE TABLE nodes (
          node_id TEXT PRIMARY KEY, node_type TEXT NOT NULL, label TEXT NOT NULL,
          title TEXT, year INTEGER, source TEXT, source_url TEXT, properties_json TEXT NOT NULL
        );
        CREATE TABLE edges (
          edge_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
          relation_type TEXT NOT NULL, confidence REAL NOT NULL,
          evidence_json TEXT NOT NULL, properties_json TEXT NOT NULL
        );
        """
    )
    connection.executemany(
        "INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?)",
        [
            ("p:source", "paper", "源论文", "源论文", 2020, "test", None, "{}"),
            (
                "p:target",
                "paper",
                "零和扩张思维与前现代帝国的宗教政策",
                "零和扩张思维与前现代帝国的宗教政策",
                2019,
                "test",
                None,
                "{}",
            ),
            ("a:sun", "author", "孙砚菲", None, None, "test", None, "{}"),
            ("v:soc", "venue", "社会学研究", None, None, "test", None, "{}"),
        ],
    )
    connection.executemany(
        "INSERT INTO edges VALUES(?,?,?,?,?,?,?)",
        [
            ("e:author", "p:target", "a:sun", "AUTHORED_BY", 1.0, "{}", "{}"),
            ("e:venue", "p:target", "v:soc", "PUBLISHED_IN", 1.0, "{}", "{}"),
        ],
    )
    connection.commit()
    connection.close()

    records = tmp_path / "repeated-author.jsonl"
    records.write_text(
        json.dumps(
            {
                "source_paper_id": "p:source",
                "reported_count": 2,
                "references": [
                    "[1]孙砚菲，2014，《未收录的前一篇论文》，《学海》第2期.",
                    "——，2019，《零和扩张思维和前现代帝国的宗教政策》，《社会学研究》第2期.",
                ],
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    report = enrich_citations(db, records, apply=True)

    assert report["resolved_edges"] == 1
    assert report["resolution_methods"] == {
        "joint_title_inherited_author_year_venue": 1
    }
    with sqlite3.connect(db) as check:
        audit = check.execute(
            "SELECT match_method FROM citation_resolution_audit WHERE status='resolved'"
        ).fetchone()[0]
        assert audit == "joint_title_inherited_author_year_venue"
        evidence = json.loads(
            check.execute(
                "SELECT evidence_json FROM edges WHERE relation_type='CITES'"
            ).fetchone()[0]
        )
        assert evidence["matches"][0]["raw_reference"].startswith("——")
