from __future__ import annotations

import json
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


PIPELINE_STATUS_SCHEMA_VERSION = "researchkg.citation_pipeline_status.v1"
VERIFIED_NETWORK_COVERAGE_TARGET = 0.30


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 6) if denominator else 0.0


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table_name,)
    ).fetchone() is not None


def _line_count(path: Path) -> int:
    if not path.is_file():
        return 0
    with path.open("rb") as handle:
        return sum(1 for line in handle if line.strip())


def _load_summary(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _failure_status(path: Path) -> dict[str, Any]:
    attempts = 0
    invalid_records = 0
    paper_ids: set[str] = set()
    latest: dict[str, Any] = {}
    if path.is_file():
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    invalid_records += 1
                    continue
                if not isinstance(row, dict):
                    invalid_records += 1
                    continue
                attempts += 1
                paper_id = str(row.get("source_paper_id") or "").strip()
                if paper_id:
                    paper_ids.add(paper_id)
                latest = row
    return {
        "reference_failure_attempts": attempts,
        "failed_source_papers": len(paper_ids),
        "invalid_failure_records": invalid_records,
        "latest_reference_failure": {
            key: latest.get(key)
            for key in (
                "source_paper_id",
                "source_title",
                "failed_page",
                "response_code",
                "response_message",
                "failed_at",
            )
            if key in latest
        },
        "failures_path": str(path),
    }


def _coverage_forecast_status(db: Path) -> dict[str, Any]:
    data_root = next((parent for parent in db.parents if parent.name == "data"), None)
    if data_root is None:
        return {"available": False, "reason": "project data root not found"}
    path = data_root / "evaluations" / "citation_coverage_forecast_current.json"
    report = _load_summary(path)
    if not report:
        return {
            "available": False,
            "reason": "coverage forecast has not been generated",
            "path": str(path),
        }
    return {**report, "path": str(path)}


def citation_pipeline_status(
    db_path: str | Path,
    references_path: str | Path,
) -> dict[str, Any]:
    """Return a read-only snapshot of collection, import, and graph progress."""
    db = Path(db_path).resolve()
    references = Path(references_path).resolve()
    if not db.is_file():
        raise FileNotFoundError(f"Graph database not found: {db}")

    connection = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        papers = int(
            connection.execute(
                "SELECT COUNT(*) FROM nodes WHERE node_type='paper'"
            ).fetchone()[0]
        )
        imported = (
            int(
                connection.execute(
                    "SELECT COUNT(*) FROM citation_source_records"
                ).fetchone()[0]
            )
            if _table_exists(connection, "citation_source_records")
            else 0
        )
        citation_edges = int(
            connection.execute(
                "SELECT COUNT(*) FROM edges WHERE relation_type='CITES'"
            ).fetchone()[0]
        )
        provisional_edges = int(
            connection.execute(
                "SELECT COUNT(*) FROM edges WHERE relation_type='REFERENCES_WORK'"
            ).fetchone()[0]
        )
        network_papers = int(
            connection.execute(
                """
                SELECT COUNT(DISTINCT paper_id) FROM (
                  SELECT source_id AS paper_id FROM edges WHERE relation_type='CITES'
                  UNION SELECT target_id AS paper_id FROM edges WHERE relation_type='CITES'
                )
                """
            ).fetchone()[0]
        )
    finally:
        connection.close()

    collected = _line_count(references)
    pending_import = max(collected - imported, 0)
    target_network_papers = math.ceil(papers * VERIFIED_NETWORK_COVERAGE_TARGET)
    remaining_network_papers = max(target_network_papers - network_papers, 0)
    seconds_since_update = None
    if references.is_file():
        seconds_since_update = max(
            0,
            int(datetime.now(timezone.utc).timestamp() - references.stat().st_mtime),
        )
    if collected >= papers and pending_import == 0:
        stage = "complete"
    elif pending_import > 0 and seconds_since_update is not None and seconds_since_update <= 180:
        stage = "collecting"
    elif pending_import > 0:
        stage = "pending_import"
    else:
        stage = "ready_for_collection"

    summary_path = references.with_suffix(references.suffix + ".summary.json")
    latest_summary = _load_summary(summary_path)
    failures_path = references.with_suffix(references.suffix + ".failures.jsonl")
    failure_status = _failure_status(failures_path)
    return {
        "schema_version": PIPELINE_STATUS_SCHEMA_VERSION,
        "stage": stage,
        "total_papers": papers,
        "collected_source_records": collected,
        "imported_source_records": imported,
        "pending_import_records": pending_import,
        "collection_coverage": _ratio(collected, papers),
        "import_coverage": _ratio(imported, papers),
        "seconds_since_raw_update": seconds_since_update,
        "citation_edges": citation_edges,
        "provisional_reference_edges": provisional_edges,
        "papers_in_verified_citation_network": network_papers,
        "verified_citation_network_coverage": _ratio(network_papers, papers),
        "verified_citation_network_target": VERIFIED_NETWORK_COVERAGE_TARGET,
        "verified_citation_network_target_papers": target_network_papers,
        "verified_citation_network_papers_remaining": remaining_network_papers,
        "verified_citation_network_target_progress": _ratio(
            network_papers, target_network_papers
        ),
        "verified_citation_network_target_reached": remaining_network_papers == 0,
        "coverage_forecast": _coverage_forecast_status(db),
        **failure_status,
        "last_completed_batch": {
            key: latest_summary.get(key)
            for key in (
                "added_papers",
                "papers_in_output",
                "added_references",
                "references_in_output",
                "started_at",
                "finished_at",
            )
            if key in latest_summary
        },
        "references_path": str(references),
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }


def infer_project_references_path(db_path: str | Path) -> Path | None:
    db = Path(db_path).resolve()
    for parent in db.parents:
        if parent.name == "data":
            return parent / "raw" / "zszwx" / "references_20260808.jsonl"
    return None
