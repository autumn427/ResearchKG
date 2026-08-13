from __future__ import annotations

import json
import sqlite3

from citation_pipeline import citation_pipeline_status, infer_project_references_path
from graph_viewer import GraphViewerData
from graph_viewer_ui import GRAPH_VIEWER_HTML


def _database(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE nodes(
          node_id TEXT PRIMARY KEY,node_type TEXT NOT NULL,label TEXT NOT NULL,
          title TEXT,year INTEGER,source TEXT,source_url TEXT,properties_json TEXT NOT NULL
        );
        CREATE TABLE edges(
          edge_id TEXT PRIMARY KEY,source_id TEXT NOT NULL,target_id TEXT NOT NULL,
          relation_type TEXT NOT NULL,confidence REAL NOT NULL,
          evidence_json TEXT NOT NULL,properties_json TEXT NOT NULL
        );
        CREATE TABLE citation_source_records(source_paper_id TEXT PRIMARY KEY);
        """
    )
    connection.executemany(
        "INSERT INTO nodes VALUES(?,?,?,?,?,?,?,?)",
        [
            ("p:1", "paper", "论文一", "论文一", 2020, "test", None, "{}"),
            ("p:2", "paper", "论文二", "论文二", 2021, "test", None, "{}"),
            ("p:3", "paper", "论文三", "论文三", 2022, "test", None, "{}"),
        ],
    )
    connection.execute(
        "INSERT INTO edges VALUES(?,?,?,?,?,?,?)",
        ("e:1", "p:2", "p:1", "CITES", 0.99, "{}", "{}"),
    )
    connection.execute("INSERT INTO citation_source_records VALUES('p:1')")
    connection.commit()
    connection.close()


def test_pipeline_status_reports_collection_import_and_network_progress(tmp_path):
    db = tmp_path / "data" / "processed" / "zszwx" / "entity_graph_v02" / "graph.db"
    references = tmp_path / "data" / "raw" / "zszwx" / "references_20260808.jsonl"
    _database(db)
    references.parent.mkdir(parents=True)
    references.write_text(
        json.dumps({"source_paper_id": "p:1"}) + "\n"
        + json.dumps({"source_paper_id": "p:2"}) + "\n",
        encoding="utf-8",
    )
    references.with_suffix(references.suffix + ".summary.json").write_text(
        json.dumps({"added_papers": 1, "papers_in_output": 1, "finished_at": "now"}),
        encoding="utf-8",
    )
    references.with_suffix(references.suffix + ".failures.jsonl").write_text(
        json.dumps(
            {
                "source_paper_id": "p:3",
                "source_title": "论文三",
                "failed_page": 2,
                "response_code": 501,
                "failed_at": "2026-08-10T00:00:00+00:00",
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )
    forecast_path = tmp_path / "data" / "evaluations" / "citation_coverage_forecast_current.json"
    forecast_path.parent.mkdir(parents=True)
    forecast_path.write_text(
        json.dumps(
            {
                "available": True,
                "estimated_additional_source_records": 10,
                "marginal_network_papers_per_source": 0.2,
            }
        ),
        encoding="utf-8",
    )

    report = citation_pipeline_status(db, references)
    assert report["stage"] == "collecting"
    assert report["total_papers"] == 3
    assert report["collected_source_records"] == 2
    assert report["imported_source_records"] == 1
    assert report["pending_import_records"] == 1
    assert report["collection_coverage"] == 0.666667
    assert report["papers_in_verified_citation_network"] == 2
    assert report["verified_citation_network_coverage"] == 0.666667
    assert report["verified_citation_network_target"] == 0.30
    assert report["verified_citation_network_target_papers"] == 1
    assert report["verified_citation_network_papers_remaining"] == 0
    assert report["verified_citation_network_target_progress"] == 2.0
    assert report["verified_citation_network_target_reached"] is True
    assert report["coverage_forecast"]["available"] is True
    assert report["coverage_forecast"]["estimated_additional_source_records"] == 10
    assert report["reference_failure_attempts"] == 1
    assert report["failed_source_papers"] == 1
    assert report["invalid_failure_records"] == 0
    assert report["latest_reference_failure"]["source_paper_id"] == "p:3"
    assert report["last_completed_batch"]["added_papers"] == 1
    assert infer_project_references_path(db) == references

    viewer = GraphViewerData(db)
    try:
        viewer_status = viewer.citation_pipeline_status()
    finally:
        viewer.close()
    assert viewer_status["available"] is True
    assert viewer_status["pending_import_records"] == 1
    assert "pipelineStage" in GRAPH_VIEWER_HTML
    assert "failed_source_papers" in GRAPH_VIEWER_HTML
    assert "verified_citation_network_papers_remaining" in GRAPH_VIEWER_HTML
    assert "marginal_network_papers_per_source" in GRAPH_VIEWER_HTML
    assert "/api/citation-pipeline/status" in GRAPH_VIEWER_HTML
    assert "/api/citation-pagerank/status" in GRAPH_VIEWER_HTML
    assert 'id="traceContextBudget"' in GRAPH_VIEWER_HTML
    assert 'id="traceMinPathScore"' in GRAPH_VIEWER_HTML
    assert "max_context_chars=" in GRAPH_VIEWER_HTML
    assert "min_path_score=" in GRAPH_VIEWER_HTML
    assert "pruned_by_reason" in GRAPH_VIEWER_HTML
