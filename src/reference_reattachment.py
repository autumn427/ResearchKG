from __future__ import annotations

import json
import sqlite3
import unicodedata
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from entity_graph import _edge_id
from fileio import normalize_space


REATTACH_SCHEMA_VERSION = "researchkg.reference_reattachment.v1"
PROVENANCE_VERSION = "zszwx_detail_reference_v1"


def _normalize_title(value: Any) -> str:
    text = unicodedata.normalize("NFKC", normalize_space(value)).casefold()
    return "".join(character for character in text if character.isalnum())


def _json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def _matches(evidence: dict[str, Any]) -> list[dict[str, Any]]:
    rows = evidence.get("matches")
    if not isinstance(rows, list):
        return []
    return [dict(row) for row in rows if isinstance(row, dict)]


def _match_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return (
        normalize_space(row.get("resolution_id")),
        str(row.get("reference_ordinal") or ""),
        normalize_space(row.get("raw_reference")),
    )


def _merge_matches(*groups: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, str, str], dict[str, Any]] = {}
    for group in groups:
        for row in group:
            merged[_match_key(row)] = row
    return sorted(
        merged.values(),
        key=lambda row: (
            int(row.get("reference_ordinal") or 0),
            normalize_space(row.get("resolution_id")),
            normalize_space(row.get("raw_reference")),
        ),
    )


def _table_names(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )
    }


def _paper_rows(
    connection: sqlite3.Connection,
    additional_papers: Iterable[dict[str, Any]] = (),
) -> list[dict[str, Any]]:
    rows = [
        {
            "node_id": row["node_id"],
            "title": normalize_space(row["title"] or row["label"]),
            "year": row["year"],
        }
        for row in connection.execute(
            "SELECT node_id,label,title,year FROM nodes WHERE node_type='paper'"
        )
    ]
    known = {row["node_id"] for row in rows}
    for paper in additional_papers:
        node_id = normalize_space(paper.get("node_id") or paper.get("paper_id"))
        title = normalize_space(paper.get("title"))
        if node_id and title and node_id not in known:
            rows.append({"node_id": node_id, "title": title, "year": paper.get("year")})
            known.add(node_id)
    return rows


def _plan_actions(
    connection: sqlite3.Connection,
    *,
    target_paper_ids: set[str] | None = None,
    additional_papers: Iterable[dict[str, Any]] = (),
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    papers = _paper_rows(connection, additional_papers)
    paper_by_id = {row["node_id"]: row for row in papers}
    title_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for paper in papers:
        normalized = _normalize_title(paper["title"])
        if len(normalized) >= 4:
            title_index[normalized].append(paper)

    rows = connection.execute(
        """
        SELECT edge.edge_id,edge.source_id,edge.target_id,edge.confidence,
               edge.evidence_json,edge.properties_json,
               work.label AS work_label,work.title AS work_title,work.year AS work_year,
               work.properties_json AS work_properties,
               source.year AS source_year
        FROM edges AS edge
        JOIN nodes AS work ON work.node_id=edge.target_id
        JOIN nodes AS source ON source.node_id=edge.source_id
        WHERE edge.relation_type='REFERENCES_WORK'
          AND work.node_type='referenced_work'
          AND work.source='zszwx_reference'
          AND json_extract(edge.evidence_json, '$.provenance')=?
        ORDER BY edge.source_id,edge.target_id
        """,
        (PROVENANCE_VERSION,),
    ).fetchall()
    summary: dict[str, Any] = {
        "schema_version": REATTACH_SCHEMA_VERSION,
        "provenance_version": PROVENANCE_VERSION,
        "provisional_edges_scanned": len(rows),
        "provisional_nodes_scanned": len({row["target_id"] for row in rows}),
        "eligible_edges": 0,
        "references_to_resolve": 0,
        "target_papers": 0,
        "blocked_no_title": 0,
        "blocked_no_paper": 0,
        "blocked_duplicate_title": 0,
        "blocked_year_mismatch": 0,
        "blocked_chronology": 0,
        "blocked_self_reference": 0,
        "examples": [],
    }
    actions: list[dict[str, Any]] = []
    targets: set[str] = set()
    for row in rows:
        work_properties = _json_object(row["work_properties"])
        title = normalize_space(row["work_title"] or row["work_label"])
        normalized = normalize_space(work_properties.get("normalized_title")) or _normalize_title(title)
        if len(normalized) < 4:
            summary["blocked_no_title"] += 1
            continue
        candidates = title_index.get(normalized, [])
        if not candidates:
            summary["blocked_no_paper"] += 1
            continue
        work_year = row["work_year"]
        if len(candidates) > 1 and work_year is not None:
            same_year = [
                candidate
                for candidate in candidates
                if candidate["year"] is not None
                and int(candidate["year"]) == int(work_year)
            ]
            if len(same_year) == 1:
                candidates = same_year
        if len(candidates) != 1:
            summary["blocked_duplicate_title"] += 1
            continue
        target = candidates[0]
        if target_paper_ids is not None and target["node_id"] not in target_paper_ids:
            continue
        if row["source_id"] == target["node_id"]:
            summary["blocked_self_reference"] += 1
            continue
        target_year = target["year"]
        if work_year is not None and target_year is not None and int(work_year) != int(target_year):
            summary["blocked_year_mismatch"] += 1
            continue
        if row["source_year"] is not None and target_year is not None and int(target_year) > int(row["source_year"]):
            summary["blocked_chronology"] += 1
            continue
        method = "reattach_exact_title_year" if work_year is not None and target_year is not None else "reattach_unique_exact_title"
        confidence = 0.99 if method.endswith("_year") else 0.97
        old_evidence = _json_object(row["evidence_json"])
        enriched_matches = []
        for match in _matches(old_evidence):
            enriched_matches.append(
                {
                    **match,
                    "audit_status": "resolved",
                    "target_paper_id": target["node_id"],
                    "target_title": target["title"],
                    "match_method": method,
                    "confidence": confidence,
                }
            )
        action = {
            "old_edge_id": row["edge_id"],
            "source_id": row["source_id"],
            "old_target_id": row["target_id"],
            "target_id": target["node_id"],
            "target_title": target["title"],
            "target_year": target_year,
            "method": method,
            "confidence": confidence,
            "old_evidence": old_evidence,
            "matches": enriched_matches,
        }
        actions.append(action)
        targets.add(target["node_id"])
        summary["references_to_resolve"] += len(enriched_matches)
        if len(summary["examples"]) < 10:
            summary["examples"].append(
                {
                    "source_paper_id": row["source_id"],
                    "provisional_node_id": row["target_id"],
                    "provisional_title": title,
                    "target_paper_id": target["node_id"],
                    "target_title": target["title"],
                    "match_method": method,
                }
            )
    summary["eligible_edges"] = len(actions)
    summary["target_papers"] = len(targets)
    return actions, summary


def _apply_actions(
    connection: sqlite3.Connection,
    actions: list[dict[str, Any]],
    *,
    run_id: str,
) -> dict[str, int]:
    audit_exists = "citation_resolution_audit" in _table_names(connection)
    merged_existing_edges = 0
    affected_sources: set[str] = set()
    old_targets: set[str] = set()
    for action in actions:
        edge_id = _edge_id(
            action["source_id"], "CITES", action["target_id"], action["source_id"]
        )
        existing = connection.execute(
            "SELECT evidence_json FROM edges WHERE edge_id=?", (edge_id,)
        ).fetchone()
        existing_evidence = _json_object(existing["evidence_json"]) if existing else {}
        matches = _merge_matches(
            _matches(existing_evidence), action["matches"]
        )
        source_evidence = action["old_evidence"]
        evidence = {
            "source": source_evidence.get("source", "zszwx"),
            "source_paper_id": action["source_id"],
            "evidence_path": source_evidence.get("evidence_path", "detail.reference"),
            "endpoint": source_evidence.get("endpoint", ""),
            "retrieved_at": source_evidence.get("retrieved_at", ""),
            "provenance": PROVENANCE_VERSION,
            "reattachment_run_id": run_id,
            "matches": matches,
        }
        methods = sorted(
            {
                normalize_space(match.get("match_method"))
                for match in matches
                if normalize_space(match.get("match_method"))
            }
        )
        confidences = [
            float(match.get("confidence"))
            for match in matches
            if isinstance(match.get("confidence"), (int, float))
        ]
        properties = {
            "resolution_method": methods[0] if len(methods) == 1 else "mixed",
            "resolution_methods": methods,
            "resolution_confidence": max(confidences, default=action["confidence"]),
            "reference_ordinals": sorted(
                {
                    int(match["reference_ordinal"])
                    for match in matches
                    if str(match.get("reference_ordinal") or "").isdigit()
                }
            ),
            "provenance_version": PROVENANCE_VERSION,
            "reattachment_run_id": run_id,
        }
        connection.execute(
            """
            INSERT OR REPLACE INTO edges(
              edge_id,source_id,target_id,relation_type,confidence,evidence_json,properties_json
            ) VALUES (?, ?, ?, 'CITES', ?, ?, ?)
            """,
            (
                edge_id,
                action["source_id"],
                action["target_id"],
                properties["resolution_confidence"],
                json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                json.dumps(properties, ensure_ascii=False, sort_keys=True),
            ),
        )
        merged_existing_edges += int(existing is not None)
        if audit_exists:
            for match in action["matches"]:
                resolution_id = normalize_space(match.get("resolution_id"))
                if not resolution_id:
                    continue
                row = connection.execute(
                    "SELECT evidence_json FROM citation_resolution_audit WHERE resolution_id=?",
                    (resolution_id,),
                ).fetchone()
                if row is None:
                    continue
                audit_evidence = _json_object(row["evidence_json"])
                audit_evidence.update(
                    {
                        "candidate_node_ids": [action["target_id"]],
                        "reattached_from_node_id": action["old_target_id"],
                        "reattachment_run_id": run_id,
                    }
                )
                connection.execute(
                    """
                    UPDATE citation_resolution_audit
                    SET status='resolved',target_paper_id=?,target_title=?,match_method=?,
                        confidence=?,candidate_count=1,evidence_json=?
                    WHERE resolution_id=?
                    """,
                    (
                        action["target_id"],
                        action["target_title"],
                        action["method"],
                        action["confidence"],
                        json.dumps(audit_evidence, ensure_ascii=False, sort_keys=True),
                        resolution_id,
                    ),
                )
        connection.execute("DELETE FROM edges WHERE edge_id=?", (action["old_edge_id"],))
        affected_sources.add(action["source_id"])
        old_targets.add(action["old_target_id"])
    deleted_nodes = 0
    for node_id in old_targets:
        cursor = connection.execute(
            """
            DELETE FROM nodes
            WHERE node_id=? AND node_type='referenced_work' AND source='zszwx_reference'
              AND NOT EXISTS (SELECT 1 FROM edges WHERE source_id=? OR target_id=?)
            """,
            (node_id, node_id, node_id),
        )
        deleted_nodes += max(cursor.rowcount, 0)
    return {
        "resolved_edges": len(actions),
        "merged_existing_cites": merged_existing_edges,
        "orphan_nodes_deleted": deleted_nodes,
        "affected_source_papers": len(affected_sources),
        "affected_source_paper_ids": sorted(affected_sources),
    }


def reattach_references_in_connection(
    connection: sqlite3.Connection,
    *,
    target_paper_ids: set[str] | None = None,
    additional_papers: Iterable[dict[str, Any]] = (),
    apply: bool = False,
) -> dict[str, Any]:
    tables = _table_names(connection)
    if not {"nodes", "edges"}.issubset(tables):
        raise ValueError("Graph database must contain nodes and edges tables")
    if "citation_source_records" not in tables:
        return {
            "schema_version": REATTACH_SCHEMA_VERSION,
            "applied": False,
            "available": False,
            "message": "Citation enrichment has not been applied; no provisional references exist.",
            "provisional_edges_scanned": 0,
            "eligible_edges": 0,
            "resolved_edges": 0,
        }
    actions, summary = _plan_actions(
        connection,
        target_paper_ids=target_paper_ids,
        additional_papers=additional_papers,
    )
    summary.update({"applied": apply, "available": True, "resolved_edges": 0})
    if not apply:
        return summary
    run_id = "reference-reattach:" + uuid.uuid4().hex
    applied = _apply_actions(connection, actions, run_id=run_id)
    summary.update(applied)
    summary["run_id"] = run_id
    summary["finished_at"] = datetime.now(timezone.utc).isoformat()
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS reference_reattachment_runs(
          run_id TEXT PRIMARY KEY,
          schema_version TEXT NOT NULL,
          target_paper_ids_json TEXT NOT NULL,
          report_json TEXT NOT NULL,
          created_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "INSERT INTO reference_reattachment_runs VALUES(?,?,?,?,?)",
        (
            run_id,
            REATTACH_SCHEMA_VERSION,
            json.dumps(sorted(target_paper_ids or []), ensure_ascii=False),
            json.dumps(summary, ensure_ascii=False, sort_keys=True),
            summary["finished_at"],
        ),
    )
    return summary


def reattach_provisional_references(
    db_path: str | Path,
    *,
    target_paper_ids: Iterable[str] | None = None,
    apply: bool = False,
) -> dict[str, Any]:
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Graph database not found: {path}")
    uri = f"file:{path.as_posix()}?mode=ro"
    connection = sqlite3.connect(path if apply else uri, uri=not apply, timeout=30)
    connection.row_factory = sqlite3.Row
    if apply:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
    targets = (
        {normalize_space(value) for value in target_paper_ids if normalize_space(value)}
        if target_paper_ids is not None
        else None
    )
    try:
        if apply:
            connection.execute("BEGIN IMMEDIATE")
        report = reattach_references_in_connection(
            connection, target_paper_ids=targets, apply=apply
        )
        if apply:
            connection.commit()
        return report
    except Exception:
        if apply:
            connection.rollback()
        raise
    finally:
        connection.close()
