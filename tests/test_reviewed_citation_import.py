from __future__ import annotations

import json
import sqlite3

import pytest

from reviewed_citation_import import import_reviewed_citations


def _build_database(path) -> None:
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE nodes(
          node_id TEXT PRIMARY KEY,
          node_type TEXT NOT NULL,
          label TEXT,
          title TEXT,
          year INTEGER,
          source TEXT
        );
        CREATE TABLE edges(
          edge_id TEXT PRIMARY KEY,
          source_id TEXT NOT NULL,
          target_id TEXT NOT NULL,
          relation_type TEXT NOT NULL,
          confidence REAL,
          evidence_json TEXT,
          properties_json TEXT
        );
        CREATE TABLE citation_source_records(
          source_paper_id TEXT PRIMARY KEY,
          endpoint TEXT,
          retrieved_at TEXT
        );
        CREATE TABLE citation_resolution_audit(
          resolution_id TEXT PRIMARY KEY,
          source_paper_id TEXT NOT NULL,
          reference_ordinal INTEGER NOT NULL,
          raw_reference TEXT,
          normalized_reference TEXT,
          status TEXT NOT NULL,
          target_paper_id TEXT,
          target_title TEXT,
          match_method TEXT,
          confidence REAL,
          candidate_count INTEGER,
          evidence_json TEXT,
          created_at TEXT
        );
        """
    )
    connection.executemany(
        "INSERT INTO nodes(node_id,node_type,label,title,year,source) VALUES(?,?,?,?,?,?)",
        [
            ("paper:source", "paper", "Source", "Source", 2022, "fixture"),
            ("paper:target", "paper", "Target", "Target", 2020, "fixture"),
            ("ref:1", "referenced_work", "Reference", "Reference", 2020, "zszwx_reference"),
        ],
    )
    connection.execute(
        "INSERT INTO citation_source_records VALUES(?,?,?)",
        ("paper:source", "https://example.test/source", "2026-08-13T00:00:00+00:00"),
    )
    connection.execute(
        "INSERT INTO citation_resolution_audit VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            "resolution:1",
            "paper:source",
            1,
            "Target, 2020",
            "target 2020",
            "unresolved",
            None,
            None,
            None,
            0.0,
            1,
            "{}",
            "2026-08-13T00:00:00+00:00",
        ),
    )
    connection.execute(
        "INSERT INTO edges VALUES(?,?,?,?,?,?,?)",
        (
            "edge:ref",
            "paper:source",
            "ref:1",
            "REFERENCES_WORK",
            0.5,
            json.dumps({"matches": [{"resolution_id": "resolution:1", "reference_ordinal": 1}]}),
            "{}",
        ),
    )
    connection.commit()
    connection.close()


def _write_review_files(tmp_path, *, title_similarity: float = 0.95):
    report = tmp_path / "review.json"
    approvals = tmp_path / "approvals.json"
    report.write_text(
        json.dumps(
            {
                "schema_version": "test.review.v1",
                "candidates": [
                    {
                        "resolution_id": "resolution:1",
                        "source_paper_id": "paper:source",
                        "reference_ordinal": 1,
                        "candidate_paper_id": "paper:target",
                        "candidate_title": "Target",
                        "candidate_score": 0.96,
                        "candidate_count_examined": 1,
                        "title_similarity": title_similarity,
                        "author_match": True,
                        "year_match": True,
                        "venue_match": True,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    approvals.write_text(
        json.dumps(
            {
                "approvals": [
                    {
                        "resolution_id": "resolution:1",
                        "candidate_paper_id": "paper:target",
                        "decision": "approve",
                        "reviewer": "fixture-reviewer",
                        "rationale": "Exact author and year with near-identical title.",
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return report, approvals


def test_reviewed_import_preview_is_non_mutating_then_apply_rewires_reference(tmp_path):
    db = tmp_path / "graph.sqlite"
    _build_database(db)
    report, approvals = _write_review_files(tmp_path)

    preview = import_reviewed_citations(
        db, review_report_path=report, approvals_path=approvals, apply=False
    )
    assert preview["applied"] is False
    assert preview["unique_edges"] == 1
    with sqlite3.connect(db) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM edges WHERE relation_type='CITES'"
        ).fetchone()[0] == 0

    applied = import_reviewed_citations(
        db, review_report_path=report, approvals_path=approvals, apply=True
    )
    assert applied["new_network_papers"] == 2
    with sqlite3.connect(db) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM edges WHERE relation_type='CITES'"
        ).fetchone()[0] == 1
        assert connection.execute(
            "SELECT status FROM citation_resolution_audit WHERE resolution_id='resolution:1'"
        ).fetchone()[0] == "resolved"
        assert connection.execute(
            "SELECT COUNT(*) FROM edges WHERE relation_type='REFERENCES_WORK'"
        ).fetchone()[0] == 0
        assert connection.execute(
            "SELECT COUNT(*) FROM nodes WHERE node_id='ref:1'"
        ).fetchone()[0] == 0


def test_reviewed_import_fails_closed_below_title_threshold(tmp_path):
    db = tmp_path / "graph.sqlite"
    _build_database(db)
    report, approvals = _write_review_files(tmp_path, title_similarity=0.91)

    with pytest.raises(ValueError, match="title threshold"):
        import_reviewed_citations(
            db, review_report_path=report, approvals_path=approvals, apply=False
        )
