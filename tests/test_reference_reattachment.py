from __future__ import annotations

import json
import sqlite3

from entity_graph import _edge_id, build_entity_graph, write_entity_graph
from incremental_graph import ingest_paper
from reference_reattachment import reattach_provisional_references
from system_evaluation import operational_quality_report


def _create_database(
    path, *, duplicate=False, duplicate_year=2019, wrong_year=False, future=False
):
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE nodes (
          node_id TEXT PRIMARY KEY,node_type TEXT NOT NULL,label TEXT NOT NULL,
          title TEXT,year INTEGER,source TEXT,source_url TEXT,properties_json TEXT NOT NULL
        );
        CREATE TABLE edges (
          edge_id TEXT PRIMARY KEY,source_id TEXT NOT NULL,target_id TEXT NOT NULL,
          relation_type TEXT NOT NULL,confidence REAL NOT NULL,
          evidence_json TEXT NOT NULL,properties_json TEXT NOT NULL,
          FOREIGN KEY(source_id) REFERENCES nodes(node_id),
          FOREIGN KEY(target_id) REFERENCES nodes(node_id)
        );
        CREATE TABLE citation_source_records (
          source_paper_id TEXT PRIMARY KEY,endpoint TEXT NOT NULL,retrieved_at TEXT NOT NULL,
          reported_count INTEGER NOT NULL,record_sha256 TEXT NOT NULL,record_json TEXT NOT NULL,
          imported_at TEXT NOT NULL
        );
        CREATE TABLE citation_resolution_audit (
          resolution_id TEXT PRIMARY KEY,source_paper_id TEXT NOT NULL,
          reference_ordinal INTEGER NOT NULL,raw_reference TEXT NOT NULL,
          normalized_reference TEXT NOT NULL,status TEXT NOT NULL,target_paper_id TEXT,
          target_title TEXT NOT NULL,match_method TEXT NOT NULL,confidence REAL NOT NULL,
          candidate_count INTEGER NOT NULL,evidence_json TEXT NOT NULL,created_at TEXT NOT NULL
        );
        """
    )
    source_year = 2018 if future else 2024
    work_year = 2019
    target_year = 2020 if wrong_year else 2019
    nodes = [
        ("p:source", "paper", "来源论文", "来源论文", source_year, "zszwx", None, "{}"),
        ("p:target", "paper", "数字治理研究", "数字治理研究", target_year, "zszwx", None, "{}"),
        (
            "referenced_work:1",
            "referenced_work",
            "数字治理研究",
            "数字治理研究",
            work_year,
            "zszwx_reference",
            None,
            json.dumps({"normalized_title": "数字治理研究"}, ensure_ascii=False),
        ),
    ]
    if duplicate:
        nodes.append(
            (
                "p:duplicate", "paper", "数字治理研究", "数字治理研究",
                duplicate_year, "zszwx", None, "{}",
            )
        )
    connection.executemany("INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?)", nodes)
    evidence = {
        "source": "zszwx",
        "source_paper_id": "p:source",
        "evidence_path": "detail.reference",
        "provenance": "zszwx_detail_reference_v1",
        "matches": [
            {
                "resolution_id": "resolution:1",
                "reference_ordinal": 1,
                "raw_reference": "[1] 张三：《数字治理研究》，2019年。",
                "audit_status": "unresolved",
                "candidate_node_ids": [],
            }
        ],
    }
    connection.execute(
        "INSERT INTO edges VALUES(?,?,?,?,?,?,?)",
        (
            _edge_id("p:source", "REFERENCES_WORK", "referenced_work:1", "p:source"),
            "p:source",
            "referenced_work:1",
            "REFERENCES_WORK",
            1.0,
            json.dumps(evidence, ensure_ascii=False),
            "{}",
        ),
    )
    connection.execute(
        "INSERT INTO citation_source_records VALUES(?,?,?,?,?,?,?)",
        ("p:source", "endpoint", "now", 1, "sha", "{}", "now"),
    )
    connection.execute(
        "INSERT INTO citation_resolution_audit VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "resolution:1",
            "p:source",
            1,
            "[1] 张三：《数字治理研究》，2019年。",
            "数字治理研究2019年",
            "unresolved",
            None,
            "",
            "none",
            0.0,
            0,
            "{}",
            "now",
        ),
    )
    connection.commit()
    connection.close()


def test_reattach_is_audited_and_idempotent(tmp_path):
    db = tmp_path / "graph.db"
    _create_database(db)

    planned = reattach_provisional_references(db)
    assert planned["eligible_edges"] == 1
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM edges WHERE relation_type='CITES'").fetchone()[0] == 0

    applied = reattach_provisional_references(db, apply=True)
    assert applied["resolved_edges"] == 1
    assert applied["orphan_nodes_deleted"] == 1
    with sqlite3.connect(db) as connection:
        connection.row_factory = sqlite3.Row
        edge = connection.execute(
            "SELECT target_id,evidence_json FROM edges WHERE relation_type='CITES'"
        ).fetchone()
        assert edge["target_id"] == "p:target"
        assert json.loads(edge["evidence_json"])["matches"][0]["raw_reference"].startswith("[1]")
        audit = connection.execute(
            "SELECT status,target_paper_id,match_method FROM citation_resolution_audit"
        ).fetchone()
        assert tuple(audit) == ("resolved", "p:target", "reattach_exact_title_year")
        assert connection.execute("SELECT COUNT(*) FROM reference_reattachment_runs").fetchone()[0] == 1

    repeated = reattach_provisional_references(db, apply=True)
    assert repeated["resolved_edges"] == 0
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT COUNT(*) FROM edges WHERE relation_type='CITES'").fetchone()[0] == 1
    quality = operational_quality_report(db)
    assert quality["citations"]["reference_reattachment"]["safe_backlog_edges"] == 0
    assert quality["citations"]["reference_reattachment"]["applied_runs"] == 2
    assert quality["quality_gates"]["citation_reattachment_backlog_clean"] is True


def test_reattach_blocks_duplicate_year_and_chronology_conflicts(tmp_path):
    cases = [
        ("duplicate", {"duplicate": True}, "blocked_duplicate_title"),
        ("year", {"wrong_year": True}, "blocked_year_mismatch"),
        ("future", {"future": True}, "blocked_chronology"),
    ]
    for name, options, metric in cases:
        db = tmp_path / f"{name}.db"
        _create_database(db, **options)
        report = reattach_provisional_references(db, apply=True)
        assert report["resolved_edges"] == 0
        assert report[metric] == 1


def test_reattach_uses_year_to_disambiguate_exact_duplicate_titles(tmp_path):
    db = tmp_path / "duplicate_year.db"
    _create_database(db, duplicate=True, duplicate_year=2021)
    report = reattach_provisional_references(db, apply=True)
    assert report["resolved_edges"] == 1
    with sqlite3.connect(db) as connection:
        assert connection.execute(
            "SELECT target_id FROM edges WHERE relation_type='CITES'"
        ).fetchone()[0] == "p:target"


def test_incremental_ingest_reattaches_old_provisional_reference(tmp_path):
    source = {
        "paper_id": "p:source",
        "title": "来源论文",
        "year": 2024,
        "abstract": "讨论数字治理。",
    }
    nodes, edges = build_entity_graph([source])
    write_entity_graph(tmp_path, nodes, edges)
    db = tmp_path / "graph.db"
    connection = sqlite3.connect(db)
    connection.executescript(
        """
        CREATE TABLE citation_source_records (
          source_paper_id TEXT PRIMARY KEY,endpoint TEXT NOT NULL,retrieved_at TEXT NOT NULL,
          reported_count INTEGER NOT NULL,record_sha256 TEXT NOT NULL,record_json TEXT NOT NULL,
          imported_at TEXT NOT NULL
        );
        CREATE TABLE citation_resolution_audit (
          resolution_id TEXT PRIMARY KEY,source_paper_id TEXT NOT NULL,
          reference_ordinal INTEGER NOT NULL,raw_reference TEXT NOT NULL,
          normalized_reference TEXT NOT NULL,status TEXT NOT NULL,target_paper_id TEXT,
          target_title TEXT NOT NULL,match_method TEXT NOT NULL,confidence REAL NOT NULL,
          candidate_count INTEGER NOT NULL,evidence_json TEXT NOT NULL,created_at TEXT NOT NULL
        );
        """
    )
    connection.execute(
        "INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?)",
        (
            "referenced_work:1", "referenced_work", "数字治理研究", "数字治理研究", 2019,
            "zszwx_reference", None,
            json.dumps({"normalized_title": "数字治理研究"}, ensure_ascii=False),
        ),
    )
    evidence = {
        "provenance": "zszwx_detail_reference_v1",
        "matches": [{"resolution_id": "resolution:1", "reference_ordinal": 1, "raw_reference": "原始引文"}],
    }
    connection.execute(
        "INSERT INTO edges VALUES(?,?,?,?,?,?,?)",
        (
            _edge_id("p:source", "REFERENCES_WORK", "referenced_work:1", "p:source"),
            "p:source", "referenced_work:1", "REFERENCES_WORK", 1.0,
            json.dumps(evidence, ensure_ascii=False), "{}",
        ),
    )
    connection.execute(
        "INSERT INTO citation_source_records VALUES(?,?,?,?,?,?,?)",
        ("p:source", "endpoint", "now", 1, "sha", "{}", "now"),
    )
    connection.execute(
        "INSERT INTO citation_resolution_audit VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("resolution:1", "p:source", 1, "原始引文", "数字治理研究", "unresolved", None, "", "none", 0.0, 0, "{}", "now"),
    )
    connection.commit()
    connection.close()

    new_paper = {
        "paper_id": "p:target",
        "title": "数字治理研究",
        "year": 2019,
        "abstract": "研究数字治理理论。",
    }
    preview = ingest_paper(db, new_paper)
    assert preview["delta"]["provisional_reference_edges_reattachable"] == 1
    applied = ingest_paper(db, new_paper, apply=True)
    assert applied["delta"]["provisional_reference_edges_reattached"] == 1
    assert applied["neo4j_citation_sync_required"] is True
    with sqlite3.connect(db) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM edges WHERE source_id='p:source' AND target_id='p:target' AND relation_type='CITES'"
        ).fetchone()[0] == 1
