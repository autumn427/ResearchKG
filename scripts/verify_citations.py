#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path


def verify(database: Path) -> dict:
    connection = sqlite3.connect(f"file:{database.resolve().as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
    tables = {
        row[0]
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    required = {"nodes", "edges", "citation_source_records", "citation_resolution_audit"}
    missing_tables = sorted(required - tables)
    if missing_tables:
        connection.close()
        return {"status": "failed", "missing_tables": missing_tables}

    statuses = {
        row["status"]: row["total"]
        for row in connection.execute(
            "SELECT status, COUNT(*) AS total FROM citation_resolution_audit GROUP BY status"
        )
    }
    counts = {
        "source_records": connection.execute("SELECT COUNT(*) FROM citation_source_records").fetchone()[0],
        "reported_references": connection.execute(
            "SELECT COALESCE(SUM(reported_count), 0) FROM citation_source_records"
        ).fetchone()[0],
        "audit_rows": connection.execute("SELECT COUNT(*) FROM citation_resolution_audit").fetchone()[0],
        "cites_edges": connection.execute(
            "SELECT COUNT(*) FROM edges WHERE relation_type='CITES'"
        ).fetchone()[0],
        "audited_cites_edges": connection.execute(
            """
            SELECT COUNT(*) FROM edges
            WHERE relation_type='CITES'
              AND json_extract(evidence_json, '$.provenance')='zszwx_detail_reference_v1'
            """
        ).fetchone()[0],
    }
    temporal_violations = connection.execute(
        """
        SELECT COUNT(*)
        FROM edges AS edge
        JOIN nodes AS source ON source.node_id=edge.source_id
        JOIN nodes AS target ON target.node_id=edge.target_id
        WHERE edge.relation_type='CITES' AND target.year > source.year
        """
    ).fetchone()[0]
    endpoint_violations = connection.execute(
        """
        SELECT COUNT(*)
        FROM edges AS edge
        JOIN nodes AS source ON source.node_id=edge.source_id
        JOIN nodes AS target ON target.node_id=edge.target_id
        WHERE edge.relation_type='CITES'
          AND (source.node_type!='paper' OR target.node_type!='paper')
        """
    ).fetchone()[0]
    evidence_violations = connection.execute(
        """
        SELECT COUNT(*)
        FROM edges
        WHERE relation_type='CITES'
          AND json_extract(evidence_json, '$.provenance')='zszwx_detail_reference_v1'
          AND COALESCE(json_array_length(json_extract(evidence_json, '$.matches')), 0)=0
        """
    ).fetchone()[0]
    invalid_hashes = 0
    for row in connection.execute("SELECT record_sha256, record_json FROM citation_source_records"):
        actual = hashlib.sha256(row["record_json"].encode("utf-8")).hexdigest()
        invalid_hashes += int(actual != row["record_sha256"])
    connection.close()

    checks = {
        "sqlite_integrity": integrity == "ok",
        "citation_endpoints_are_papers": endpoint_violations == 0,
        "citation_chronology_valid": temporal_violations == 0,
        "citation_evidence_present": evidence_violations == 0,
        "source_record_hashes_valid": invalid_hashes == 0,
        "resolved_evidence_present": counts["audited_cites_edges"] > 0,
    }
    return {
        "status": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "counts": counts,
        "resolution_statuses": statuses,
        "violations": {
            "temporal": temporal_violations,
            "endpoint_type": endpoint_violations,
            "missing_evidence": evidence_violations,
            "invalid_source_hash": invalid_hashes,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify audited citation enrichment state.")
    parser.add_argument("--db", required=True, type=Path)
    args = parser.parse_args()
    report = verify(args.db)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
