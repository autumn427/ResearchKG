from __future__ import annotations

import json
import sqlite3

import numpy as np

from semantic_index import (
    QUERY_CANDIDATE_POOL,
    SEMANTIC_QUERY_VERSION,
    SemanticPaperIndex,
    build_semantic_index,
    expanded_query_terms,
    semantic_index_status,
)


class FakeEncoder:
    model_name = "fake-chinese-encoder"
    model_revision = "fake-revision-v1"
    dimensions = 3

    def encode(self, texts: list[str]) -> np.ndarray:
        rows: list[list[float]] = []
        for text in texts:
            if "数字" in text:
                rows.append([1.0, 0.1, 0.0])
            elif "乡村" in text:
                rows.append([0.0, 1.0, 0.1])
            else:
                rows.append([0.0, 0.0, 1.0])
        return np.asarray(rows, dtype=np.float32)


def _make_graph_db(path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE nodes (
              node_id TEXT PRIMARY KEY,
              node_type TEXT NOT NULL,
              label TEXT NOT NULL,
              title TEXT,
              year INTEGER,
              source TEXT,
              source_url TEXT,
              properties_json TEXT NOT NULL
            );
            CREATE TABLE edges (
              edge_id TEXT PRIMARY KEY,
              source_id TEXT NOT NULL,
              target_id TEXT NOT NULL,
              relation_type TEXT NOT NULL,
              confidence REAL NOT NULL,
              evidence_json TEXT NOT NULL,
              properties_json TEXT NOT NULL
            );
            """
        )
        rows = [
            ("paper:digital", "数字经济的治理机制", "数字平台与治理创新", 2024, {}),
            ("paper:rural", "乡村振兴的社会基础", "城乡关系研究", 2023, {}),
            ("paper:history", "社会思想史研究", "思想传统的演变", 2020, {}),
            (
                "paper:deleted",
                "数字经济旧稿",
                "不应进入索引",
                2019,
                {"lifecycle_status": "deleted"},
            ),
        ]
        connection.executemany(
            """
            INSERT INTO nodes(
              node_id, node_type, label, title, year, source, source_url, properties_json
            ) VALUES (?, 'paper', ?, ?, ?, 'test', '', ?)
            """,
            [
                (node_id, title, title, year, json.dumps({**props, "abstract": abstract}))
                for node_id, title, abstract, year, props in rows
            ],
        )
        connection.commit()
    finally:
        connection.close()


def test_semantic_index_is_incremental_and_searchable(tmp_path) -> None:
    db_path = tmp_path / "graph.db"
    _make_graph_db(db_path)
    encoder = FakeEncoder()

    dry_run = build_semantic_index(db_path, encoder=encoder)
    assert dry_run["papers_total"] == 3
    assert dry_run["papers_pending"] == 3
    assert dry_run["applied"] is False

    report = build_semantic_index(db_path, encoder=encoder, apply=True, batch_size=2)
    assert report["papers_indexed"] == 3
    assert report["dimensions"] == 3
    assert report["status"]["coverage_ratio"] == 1.0

    index = SemanticPaperIndex(db_path, encoder=encoder)
    matches = index.search_text("数字治理", limit=2)
    assert matches[0]["node_id"] == "paper:digital"
    assert matches[0]["semantic_score"] > matches[1]["semantic_score"]
    similar = index.similar_papers("paper:digital", limit=2)
    assert all(row["node_id"] != "paper:digital" for row in similar)
    hybrid_matches = index.search_query("数字经济", limit=2)
    assert hybrid_matches[0]["node_id"] == "paper:digital"
    assert "lexical_fts" in hybrid_matches[0]["retrieval_sources"]

    current = build_semantic_index(db_path, encoder=encoder, apply=True)
    assert current["papers_pending"] == 0
    assert current["papers_indexed"] == 0
    assert current["dimensions"] == 3

    connection = sqlite3.connect(db_path)
    try:
        connection.execute(
            "UPDATE nodes SET title='数字乡村协同治理' WHERE node_id='paper:rural'"
        )
        connection.commit()
    finally:
        connection.close()
    changed = build_semantic_index(db_path, encoder=encoder, apply=True)
    assert changed["papers_pending"] == 1
    assert changed["papers_indexed"] == 1

    connection = sqlite3.connect(db_path)
    try:
        properties = json.loads(
            connection.execute(
                "SELECT properties_json FROM nodes WHERE node_id='paper:history'"
            ).fetchone()[0]
        )
        properties["lifecycle_status"] = "deleted"
        connection.execute(
            "UPDATE nodes SET properties_json=? WHERE node_id='paper:history'",
            (json.dumps(properties),),
        )
        connection.commit()
    finally:
        connection.close()
    cleanup = build_semantic_index(db_path, encoder=encoder, apply=True)
    assert cleanup["stale_embeddings"] == 1
    assert cleanup["status"]["papers"] == 2
    assert cleanup["status"]["indexed_papers"] == 2


def test_semantic_status_before_index_exists(tmp_path) -> None:
    db_path = tmp_path / "graph.db"
    _make_graph_db(db_path)
    status = semantic_index_status(db_path)
    assert status == {
        "schema_version": "researchkg.semantic_index.v1",
        "available": False,
        "papers": 3,
        "indexed_papers": 0,
        "coverage_ratio": 0.0,
    }


def test_query_concept_expansion_keeps_auditable_terms() -> None:
    terms = expanded_query_terms("数字经济与制造业转型")
    assert terms[0] == "数字经济与制造业转型"
    assert "数字经济" in terms
    assert "互联网" in terms
    assert "制造业" in terms
    assert "制造业升级" in terms


def test_query_search_uses_stable_candidate_pool(monkeypatch, tmp_path) -> None:
    db_path = tmp_path / "graph.db"
    _make_graph_db(db_path)
    index = SemanticPaperIndex(db_path, encoder=FakeEncoder())
    observed_limits: list[tuple[str, int]] = []

    def semantic_rows(query, *, limit, connection):
        observed_limits.append(("semantic", limit))
        return [{"node_id": "paper:digital", "semantic_score": 0.9}]

    def lexical_rows(connection, query, *, limit):
        observed_limits.append(("lexical", limit))
        return [{"node_id": "paper:digital", "title": "数字经济的治理机制"}]

    def term_rows(connection, terms, *, limit):
        observed_limits.append(("terms", limit))
        return [
            {
                "node_id": "paper:digital",
                "title": "数字经济的治理机制",
                "term_score": 12.0,
                "matched_query_terms": ["数字经济"],
            }
        ]

    monkeypatch.setattr(index, "search_text", semantic_rows)
    monkeypatch.setattr(index, "_lexical_query_rows", lexical_rows)
    monkeypatch.setattr(index, "_lexical_term_rows", term_rows)

    first = index.search_query("数字经济", limit=1)
    expanded = index.search_query("数字经济", limit=20)

    assert [kind for kind, _limit in observed_limits] == [
        "semantic",
        "lexical",
        "terms",
        "semantic",
        "lexical",
        "terms",
    ]
    assert {limit for _kind, limit in observed_limits} == {QUERY_CANDIDATE_POOL}
    assert first[0]["node_id"] == expanded[0]["node_id"] == "paper:digital"
    assert first[0]["query_retrieval_version"] == SEMANTIC_QUERY_VERSION
    assert first[0]["query_score"] == round((0.75 + 2.5 + 4.0) / 61, 8)
