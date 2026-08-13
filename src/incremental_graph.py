from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from entity_graph import _edge_id, build_entity_graph
from fileio import normalize_space, read_json_or_jsonl
from reference_reattachment import reattach_references_in_connection


INGEST_SCHEMA_VERSION = "researchkg.incremental_ingest.v1"


def load_single_paper(path: str | Path) -> dict[str, Any]:
    value = read_json_or_jsonl(path)
    if isinstance(value, list):
        if len(value) != 1:
            raise ValueError(f"Incremental ingest requires exactly one paper, got {len(value)}")
        value = value[0]
    if not isinstance(value, dict):
        raise ValueError("Incremental ingest input must be a JSON object")
    return value


def _connect(db_path: str | Path, *, read_only: bool) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Graph database not found: {path}")
    if read_only:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only = ON")
    else:
        connection = sqlite3.connect(path, timeout=30)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
    connection.row_factory = sqlite3.Row
    return connection


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _paper_fingerprint(paper: dict[str, Any]) -> str:
    return hashlib.sha256(_json(paper).encode("utf-8")).hexdigest()


def _resolve_references(
    connection: sqlite3.Connection,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    paper_id: str,
) -> list[dict[str, str]]:
    node_by_id = {row["node_id"]: row for row in nodes}
    resolved: list[dict[str, str]] = []
    used_targets: set[str] = set()
    for edge in edges:
        if edge["relation_type"] != "CITES":
            continue
        target = node_by_id.get(edge["target_id"])
        if target is None or target["node_type"] != "referenced_work":
            used_targets.add(edge["target_id"])
            continue
        label = normalize_space(target["label"])
        match = connection.execute(
            """
            SELECT node_id
            FROM nodes
            WHERE node_type='paper'
              AND (
                node_id=? OR title=? OR label=?
                OR json_extract(properties_json, '$.reference_number')=?
              )
            ORDER BY CASE WHEN node_id=? THEN 0 WHEN title=? OR label=? THEN 1 ELSE 2 END,
                     node_id
            LIMIT 1
            """,
            (label, label, label, label, label, label, label),
        ).fetchone()
        if match is None or match["node_id"] == paper_id:
            used_targets.add(edge["target_id"])
            continue
        old_target = edge["target_id"]
        edge["target_id"] = match["node_id"]
        edge["edge_id"] = _edge_id(paper_id, "CITES", match["node_id"], paper_id)
        used_targets.add(match["node_id"])
        resolved.append(
            {"reference": label, "from_node_id": old_target, "to_paper_id": match["node_id"]}
        )
    nodes[:] = [
        row
        for row in nodes
        if row["node_type"] != "referenced_work" or row["node_id"] in used_targets
    ]
    return resolved


def _merge_affiliation(
    connection: sqlite3.Connection,
    edge: dict[str, Any],
) -> None:
    existing = connection.execute(
        "SELECT evidence_json, properties_json FROM edges WHERE edge_id=?",
        (edge["edge_id"],),
    ).fetchone()
    if existing is None:
        raise KeyError(edge["edge_id"])
    try:
        old_evidence = json.loads(existing["evidence_json"] or "[]")
    except (TypeError, json.JSONDecodeError):
        old_evidence = []
    if not isinstance(old_evidence, list):
        old_evidence = [old_evidence]
    new_evidence = edge.get("evidence") or []
    if not isinstance(new_evidence, list):
        new_evidence = [new_evidence]
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for item in [*old_evidence, *new_evidence]:
        if not isinstance(item, dict):
            continue
        key = (
            normalize_space(item.get("source_paper_id")),
            normalize_space(item.get("evidence_path")),
        )
        merged[key] = item
    evidence = sorted(
        merged.values(),
        key=lambda item: (
            str(item.get("source_paper_id") or ""),
            str(item.get("evidence_path") or ""),
        ),
    )
    years = [
        int(item["paper_year"])
        for item in evidence
        if isinstance(item.get("paper_year"), int)
    ]
    properties = {
        "evidence_count": len(evidence),
        "source_paper_ids": sorted(
            {
                normalize_space(item.get("source_paper_id"))
                for item in evidence
                if normalize_space(item.get("source_paper_id"))
            }
        ),
        "first_year": min(years) if years else None,
        "last_year": max(years) if years else None,
    }
    connection.execute(
        "UPDATE edges SET evidence_json=?, properties_json=? WHERE edge_id=?",
        (_json(evidence), _json(properties), edge["edge_id"]),
    )


def ingest_paper(
    db_path: str | Path,
    paper: dict[str, Any],
    *,
    apply: bool = False,
    neo4j_delta_root: str | Path | None = None,
) -> dict[str, Any]:
    paper_id = normalize_space(paper.get("paper_id"))
    title = normalize_space(paper.get("title"))
    if not paper_id:
        raise ValueError("paper_id is required")
    if not title:
        raise ValueError("title is required")
    if neo4j_delta_root is not None and not apply:
        raise ValueError("neo4j_delta_root requires apply=True")

    connection = _connect(db_path, read_only=not apply)
    try:
        required_tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('nodes','edges')"
            )
        }
        if required_tables != {"nodes", "edges"}:
            raise ValueError("Graph database must contain nodes and edges tables")
        if connection.execute("SELECT 1 FROM nodes WHERE node_id=?", (paper_id,)).fetchone():
            return {
                "schema_version": INGEST_SCHEMA_VERSION,
                "status": "duplicate",
                "applied": False,
                "paper_id": paper_id,
                "message": "Paper node already exists; insert-only V1 made no changes.",
            }

        nodes, edges = build_entity_graph([paper])
        if not any(row["node_id"] == paper_id for row in nodes):
            raise ValueError("Paper could not be converted into a graph node")
        resolved_references = _resolve_references(connection, nodes, edges, paper_id)
        reattachment_preview = reattach_references_in_connection(
            connection,
            target_paper_ids={paper_id},
            additional_papers=[paper],
            apply=False,
        )
        existing_nodes = {
            row[0]
            for row in connection.execute(
                f"SELECT node_id FROM nodes WHERE node_id IN ({','.join('?' for _ in nodes)})",
                [row["node_id"] for row in nodes],
            )
        }
        existing_edges = (
            {
                row[0]
                for row in connection.execute(
                    f"SELECT edge_id FROM edges WHERE edge_id IN ({','.join('?' for _ in edges)})",
                    [row["edge_id"] for row in edges],
                )
            }
            if edges
            else set()
        )
        affiliation_merges = [
            row
            for row in edges
            if row["relation_type"] == "AFFILIATED_WITH" and row["edge_id"] in existing_edges
        ]
        new_nodes = [row for row in nodes if row["node_id"] not in existing_nodes]
        new_edges = [row for row in edges if row["edge_id"] not in existing_edges]
        report: dict[str, Any] = {
            "schema_version": INGEST_SCHEMA_VERSION,
            "status": "ready" if not apply else "applied",
            "applied": apply,
            "paper_id": paper_id,
            "title": title,
            "source_sha256": _paper_fingerprint(paper),
            "delta": {
                "nodes_inserted": len(new_nodes),
                "edges_inserted": len(new_edges),
                "affiliations_merged": len(affiliation_merges),
                "references_resolved": len(resolved_references),
                "provisional_reference_edges_reattachable": reattachment_preview.get(
                    "eligible_edges", 0
                ),
            },
            "node_types": sorted({row["node_type"] for row in new_nodes}),
            "relation_types": sorted({row["relation_type"] for row in new_edges}),
            "resolved_references": resolved_references,
            "reference_reattachment": reattachment_preview,
        }
        if not apply:
            return report

        before_nodes = connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        before_edges = connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        run_id = "ingest:" + uuid.uuid4().hex
        created_at = datetime.now(timezone.utc).isoformat()
        neo4j_delta_report = None
        with connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS incremental_ingest_runs (
                    run_id TEXT PRIMARY KEY,
                    paper_id TEXT NOT NULL,
                    source_sha256 TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    delta_json TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            connection.executemany(
                "INSERT INTO nodes(node_id,node_type,label,title,year,source,source_url,properties_json) "
                "VALUES (?,?,?,?,?,?,?,?)",
                [
                    (
                        row["node_id"],
                        row["node_type"],
                        row["label"],
                        row["properties"].get("title"),
                        row["properties"].get("year"),
                        row["properties"].get("source"),
                        row["properties"].get("source_url"),
                        _json(row["properties"]),
                    )
                    for row in new_nodes
                ],
            )
            connection.executemany(
                "INSERT INTO edges(edge_id,source_id,target_id,relation_type,confidence,evidence_json,properties_json) "
                "VALUES (?,?,?,?,?,?,?)",
                [
                    (
                        row["edge_id"],
                        row["source_id"],
                        row["target_id"],
                        row["relation_type"],
                        row["confidence"],
                        _json(row["evidence"]),
                        _json(row["properties"]),
                    )
                    for row in new_edges
                ],
            )
            for edge in affiliation_merges:
                _merge_affiliation(connection, edge)
            reattachment_report = reattach_references_in_connection(
                connection,
                target_paper_ids={paper_id},
                apply=True,
            )
            report["reference_reattachment"] = reattachment_report
            report["delta"]["provisional_reference_edges_reattached"] = (
                reattachment_report.get("resolved_edges", 0)
            )
            report["delta"]["provisional_reference_nodes_removed"] = (
                reattachment_report.get("orphan_nodes_deleted", 0)
            )
            report["neo4j_citation_sync_required"] = bool(
                reattachment_report.get("resolved_edges", 0)
            )
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_fts'"
            ).fetchone():
                connection.execute(
                    "INSERT INTO paper_fts(node_id,title,abstract) VALUES (?,?,?)",
                    (paper_id, title, normalize_space(paper.get("abstract"))[:1200]),
                )
            connection.execute(
                "INSERT INTO incremental_ingest_runs VALUES (?,?,?,?,?,?)",
                (
                    run_id,
                    paper_id,
                    report["source_sha256"],
                    INGEST_SCHEMA_VERSION,
                    _json(report["delta"]),
                    created_at,
                ),
            )
            if neo4j_delta_root is not None:
                from neo4j_delta import write_neo4j_delta

                neo4j_delta_report = write_neo4j_delta(
                    neo4j_delta_root,
                    connection,
                    run_id=run_id,
                    paper_id=paper_id,
                    node_ids=[row["node_id"] for row in new_nodes],
                    edge_ids=[
                        *[row["edge_id"] for row in new_edges],
                        *[row["edge_id"] for row in affiliation_merges],
                    ],
                )
        after_nodes = connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        after_edges = connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        report["run_id"] = run_id
        report["counts"] = {
            "nodes_before": before_nodes,
            "nodes_after": after_nodes,
            "edges_before": before_edges,
            "edges_after": after_edges,
        }
        report["foreign_key_violations"] = len(
            connection.execute("PRAGMA foreign_key_check").fetchall()
        )
        if neo4j_delta_report is not None:
            report["neo4j_delta"] = neo4j_delta_report
        return report
    finally:
        connection.close()
