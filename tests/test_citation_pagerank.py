from __future__ import annotations

import sqlite3

from citation_pagerank import build_citation_pagerank, citation_pagerank_status
from entity_graph import build_entity_graph, write_entity_graph


def _database(tmp_path):
    papers = [
        {"paper_id": "p:root", "title": "Root", "year": 2018},
        {"paper_id": "p:left", "title": "Left", "year": 2020, "references": ["p:root"]},
        {"paper_id": "p:right", "title": "Right", "year": 2021, "references": ["p:root"]},
        {"paper_id": "p:leaf", "title": "Leaf", "year": 2022, "references": ["p:left"]},
        {"paper_id": "p:isolated", "title": "Isolated", "year": 2023},
    ]
    nodes, edges = build_entity_graph(papers)
    write_entity_graph(tmp_path, nodes, edges)
    return tmp_path / "graph.db"


def test_pagerank_dry_run_is_non_mutating_and_root_is_top(tmp_path):
    database = _database(tmp_path)
    report = build_citation_pagerank(database)

    assert report["applied"] is False
    assert report["summary"]["papers"] == 5
    assert report["summary"]["citation_edges"] == 3
    assert report["summary"]["converged"] is True
    assert abs(report["summary"]["score_sum"] - 1.0) < 1e-9
    assert report["top_papers"][0]["paper_id"] == "p:root"
    with sqlite3.connect(database) as connection:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='citation_pagerank'"
        ).fetchone()
    assert table is None


def test_pagerank_apply_persists_complete_reproducible_snapshot(tmp_path):
    database = _database(tmp_path)
    first = build_citation_pagerank(database, apply=True)
    second = build_citation_pagerank(database, apply=True)
    status = citation_pagerank_status(database)

    assert first["run_id"] == second["run_id"]
    assert first["graph_sha256"] == second["graph_sha256"]
    assert status["available"] is True
    assert status["scored_papers"] == 5
    assert status["coverage_ratio"] == 1.0
    assert status["latest_run"]["converged"] is True
    assert status["fresh"] is True
    assert status["top_papers"][0]["paper_id"] == "p:root"
