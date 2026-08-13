from __future__ import annotations

import csv
import sqlite3

import pytest

from entity_graph import build_entity_graph, write_entity_graph
from incremental_graph import ingest_paper
from neo4j_delta import verify_neo4j_delta


def test_ingest_writes_replayable_neo4j_delta(tmp_path):
    base = {
        "paper_id": "p:base",
        "title": "数字治理基础",
        "year": 2021,
        "venue": "治理研究",
        "raw": {
            "authors": [
                {
                    "name": "甲",
                    "code": "a1",
                    "institution": "治理大学",
                    "institution_code": "u1",
                }
            ]
        },
    }
    new = {
        "paper_id": "p:new",
        "title": "数字治理演化",
        "abstract": "研究发现数字治理持续演化。",
        "year": 2024,
        "venue": "治理研究",
        "keywords": ["数字治理"],
        "references": ["p:base"],
        "raw": {
            "authors": [
                {
                    "name": "甲",
                    "code": "a1",
                    "institution": "治理大学",
                    "institution_code": "u1",
                }
            ]
        },
    }
    nodes, edges = build_entity_graph([base])
    write_entity_graph(tmp_path / "graph", nodes, edges)
    delta_root = tmp_path / "delta-package"
    report = ingest_paper(
        tmp_path / "graph" / "graph.db",
        new,
        apply=True,
        neo4j_delta_root=delta_root,
    )

    delta = report["neo4j_delta"]
    assert delta["apply_status"] == "not_applied"
    assert delta["nodes"] == report["delta"]["nodes_inserted"]
    assert delta["edges"] == report["delta"]["edges_inserted"] + 1
    assert delta["relation_types"]["AFFILIATED_WITH"] == 1
    assert verify_neo4j_delta(delta_root)["valid"] is True
    assert "MERGE (n:Entity:Paper" in (delta_root / "apply.cypher").read_text(encoding="utf-8")
    assert "MERGE (source)-[r:CITES" in (delta_root / "apply.cypher").read_text(encoding="utf-8")
    with (delta_root / "edges_AFFILIATED_WITH.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 1
    assert '"evidence_count":2' in rows[0]["properties_json"]


def test_delta_generation_failure_rolls_back_sqlite_transaction(tmp_path):
    base = {
        "paper_id": "p:rollback-base",
        "title": "Rollback Base Paper",
        "year": 2020,
        "raw": {"authors": [{"name": "Author A", "code": "author-a"}]},
    }
    incoming = {
        "paper_id": "p:rollback-new",
        "title": "Rollback Incoming Paper",
        "year": 2026,
        "raw": {"authors": [{"name": "Author B", "code": "author-b"}]},
    }
    nodes, edges = build_entity_graph([base])
    write_entity_graph(tmp_path / "graph", nodes, edges)
    db_path = tmp_path / "graph" / "graph.db"
    delta_root = tmp_path / "already-exists"
    delta_root.mkdir()

    connection = sqlite3.connect(db_path)
    before = (
        connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0],
        connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
    )
    connection.close()

    with pytest.raises(FileExistsError):
        ingest_paper(db_path, incoming, apply=True, neo4j_delta_root=delta_root)

    connection = sqlite3.connect(db_path)
    after = (
        connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0],
        connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
    )
    inserted = connection.execute(
        "SELECT COUNT(*) FROM nodes WHERE node_id='p:rollback-new'"
    ).fetchone()[0]
    connection.close()
    assert after == before
    assert inserted == 0
