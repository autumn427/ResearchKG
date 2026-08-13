from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from entity_graph import build_entity_graph
from fileio import normalize_space
from incremental_graph import _connect, _json, _paper_fingerprint, _resolve_references


MUTATION_SCHEMA_VERSION = "researchkg.paper_mutation.v1"


def _decode(value: Any, default: Any) -> Any:
    if value in (None, ""):
        return default
    try:
        decoded = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return default
    return decoded


def _fingerprint(value: Any) -> str:
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?",
        (name,),
    ).fetchone() is not None


def _edge_from_db(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    value = dict(row)
    return {
        "edge_id": value["edge_id"],
        "source_id": value["source_id"],
        "target_id": value["target_id"],
        "relation_type": value["relation_type"],
        "confidence": float(value["confidence"]),
        "evidence": _decode(value.get("evidence_json"), []),
        "properties": _decode(value.get("properties_json"), {}),
    }


def _snapshot(connection: sqlite3.Connection, paper_id: str) -> dict[str, Any]:
    paper = connection.execute("SELECT * FROM nodes WHERE node_id=?", (paper_id,)).fetchone()
    outgoing = connection.execute(
        "SELECT * FROM edges WHERE source_id=? ORDER BY edge_id",
        (paper_id,),
    ).fetchall()
    incoming = connection.execute(
        "SELECT edge_id FROM edges WHERE target_id=? AND source_id<>? ORDER BY edge_id",
        (paper_id, paper_id),
    ).fetchall()
    affiliations = []
    for row in connection.execute(
        "SELECT * FROM edges WHERE relation_type='AFFILIATED_WITH' ORDER BY edge_id"
    ):
        evidence = _decode(row["evidence_json"], [])
        if any(
            isinstance(item, dict) and normalize_space(item.get("source_paper_id")) == paper_id
            for item in evidence
        ):
            affiliations.append(dict(row))
    return {
        "paper": dict(paper) if paper is not None else None,
        "outgoing_edges": [dict(row) for row in outgoing],
        "affiliation_edges": affiliations,
        "incoming_edge_ids": [row["edge_id"] for row in incoming],
    }


def _affiliation_properties(evidence: list[dict[str, Any]]) -> dict[str, Any]:
    years = [int(item["paper_year"]) for item in evidence if isinstance(item.get("paper_year"), int)]
    return {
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


def _merge_affiliation_state(
    existing: dict[str, Any] | None,
    incoming: dict[str, Any] | None,
    paper_id: str,
) -> dict[str, Any] | None:
    evidence: list[dict[str, Any]] = []
    if existing is not None:
        evidence.extend(existing.get("evidence") or [])
    evidence = [
        item
        for item in evidence
        if isinstance(item, dict) and normalize_space(item.get("source_paper_id")) != paper_id
    ]
    if incoming is not None:
        evidence.extend(item for item in incoming.get("evidence") or [] if isinstance(item, dict))
    deduplicated: dict[tuple[str, str], dict[str, Any]] = {}
    for item in evidence:
        key = (
            normalize_space(item.get("source_paper_id")),
            normalize_space(item.get("evidence_path")),
        )
        deduplicated[key] = item
    evidence = sorted(deduplicated.values(), key=lambda item: (str(item.get("source_paper_id") or ""), str(item.get("evidence_path") or "")))
    if not evidence:
        return None
    template = incoming or existing
    if template is None:
        raise ValueError("Affiliation state has no edge template")
    return {
        "edge_id": template["edge_id"],
        "source_id": template["source_id"],
        "target_id": template["target_id"],
        "relation_type": "AFFILIATED_WITH",
        "confidence": float(template.get("confidence") or 1.0),
        "evidence": evidence,
        "properties": _affiliation_properties(evidence),
    }


def _node_values(row: dict[str, Any]) -> tuple[Any, ...]:
    properties = row["properties"]
    return (
        row["node_id"],
        row["node_type"],
        row["label"],
        properties.get("title"),
        properties.get("year"),
        properties.get("source"),
        properties.get("source_url"),
        _json(properties),
    )


def _edge_values(row: dict[str, Any]) -> tuple[Any, ...]:
    return (
        row["edge_id"],
        row["source_id"],
        row["target_id"],
        row["relation_type"],
        row["confidence"],
        _json(row.get("evidence") or []),
        _json(row.get("properties") or {}),
    )


def _existing_node_ids(connection: sqlite3.Connection, node_ids: Iterable[str]) -> set[str]:
    node_ids = list(dict.fromkeys(node_ids))
    if not node_ids:
        return set()
    result: set[str] = set()
    for offset in range(0, len(node_ids), 400):
        chunk = node_ids[offset : offset + 400]
        placeholders = ",".join("?" for _ in chunk)
        result.update(
            row[0]
            for row in connection.execute(
                f"SELECT node_id FROM nodes WHERE node_id IN ({placeholders})",
                chunk,
            )
        )
    return result


def _orphan_candidates(
    connection: sqlite3.Connection,
    candidate_ids: set[str],
    delete_edge_ids: set[str],
    upsert_edges: list[dict[str, Any]],
) -> list[str]:
    upsert_incident: dict[str, set[str]] = {}
    for edge in upsert_edges:
        upsert_incident.setdefault(edge["source_id"], set()).add(edge["edge_id"])
        upsert_incident.setdefault(edge["target_id"], set()).add(edge["edge_id"])
    orphan_ids = []
    for node_id in sorted(candidate_ids):
        node = connection.execute(
            "SELECT node_type FROM nodes WHERE node_id=?",
            (node_id,),
        ).fetchone()
        if node is None or node["node_type"] == "paper":
            continue
        incident = {
            row["edge_id"]
            for row in connection.execute(
                "SELECT edge_id FROM edges WHERE source_id=? OR target_id=?",
                (node_id, node_id),
            )
            if row["edge_id"] not in delete_edge_ids
        }
        incident.update(upsert_incident.get(node_id, set()))
        if not incident:
            orphan_ids.append(node_id)
    return orphan_ids


def _prepare_mutation(
    connection: sqlite3.Connection,
    *,
    paper_id: str,
    operation: str,
    replacement: dict[str, Any] | None,
    timestamp: str,
) -> dict[str, Any]:
    before = _snapshot(connection, paper_id)
    if before["paper"] is None or before["paper"]["node_type"] != "paper":
        raise KeyError(f"Paper node not found: {paper_id}")
    old_outgoing = [_edge_from_db(row) for row in before["outgoing_edges"]]
    old_affiliations = {
        row["edge_id"]: _edge_from_db(row) for row in before["affiliation_edges"]
    }

    new_nodes: list[dict[str, Any]] = []
    new_edges: list[dict[str, Any]] = []
    resolved_references: list[dict[str, str]] = []
    if operation == "update":
        if replacement is None:
            raise ValueError("Replacement paper is required for update")
        replacement_id = normalize_space(replacement.get("paper_id"))
        if replacement_id != paper_id:
            raise ValueError("Replacement paper_id must exactly match the existing paper_id")
        if not normalize_space(replacement.get("title")):
            raise ValueError("Replacement title is required")
        new_nodes, new_edges = build_entity_graph([replacement])
        resolved_references = _resolve_references(connection, new_nodes, new_edges, paper_id)
        paper_node = next((row for row in new_nodes if row["node_id"] == paper_id), None)
        if paper_node is None:
            raise ValueError("Replacement could not be converted into a paper node")
        paper_node["properties"]["lifecycle_status"] = "active"
        paper_node["properties"]["updated_at"] = timestamp
    elif operation == "delete":
        old_paper = before["paper"]
        properties = _decode(old_paper["properties_json"], {})
        if properties.get("lifecycle_status") == "deleted":
            return {"already_deleted": True, "before": before}
        properties.update(
            {
                "lifecycle_status": "deleted",
                "deleted_at": timestamp,
                "deletion_mode": "soft_delete_preserve_incoming_citations",
            }
        )
        properties.setdefault("title", old_paper["title"] or old_paper["label"])
        properties.setdefault("year", old_paper["year"])
        properties.setdefault("source", old_paper["source"])
        properties.setdefault("source_url", old_paper["source_url"])
        paper_node = {
            "node_id": paper_id,
            "node_type": "paper",
            "label": old_paper["label"],
            "properties": properties,
        }
    else:
        raise ValueError(f"Unsupported mutation operation: {operation}")

    incoming_affiliations = {
        row["edge_id"]: row for row in new_edges if row["relation_type"] == "AFFILIATED_WITH"
    }
    regular_edges = [row for row in new_edges if row["relation_type"] != "AFFILIATED_WITH"]
    affiliation_upserts: list[dict[str, Any]] = []
    affiliation_deletes: list[str] = []
    for edge_id in sorted(set(old_affiliations) | set(incoming_affiliations)):
        existing_row = connection.execute("SELECT * FROM edges WHERE edge_id=?", (edge_id,)).fetchone()
        existing = _edge_from_db(existing_row) if existing_row is not None else None
        final = _merge_affiliation_state(existing, incoming_affiliations.get(edge_id), paper_id)
        if final is None:
            if existing is not None:
                affiliation_deletes.append(edge_id)
        else:
            affiliation_upserts.append(final)

    existing_ids = _existing_node_ids(connection, [row["node_id"] for row in new_nodes])
    metadata_inserts = [
        row for row in new_nodes if row["node_id"] != paper_id and row["node_id"] not in existing_ids
    ]
    delete_edge_ids = {row["edge_id"] for row in old_outgoing}
    delete_edge_ids.update(affiliation_deletes)
    upsert_edges = [*regular_edges, *affiliation_upserts]
    candidate_ids = {row["target_id"] for row in old_outgoing}
    for row in old_affiliations.values():
        candidate_ids.update((row["source_id"], row["target_id"]))
    orphan_node_ids = _orphan_candidates(
        connection,
        candidate_ids,
        delete_edge_ids,
        upsert_edges,
    )
    return {
        "already_deleted": False,
        "before": before,
        "paper_node": paper_node,
        "metadata_inserts": metadata_inserts,
        "upsert_edges": upsert_edges,
        "delete_edge_ids": sorted(delete_edge_ids),
        "orphan_node_ids": orphan_node_ids,
        "resolved_references": resolved_references,
        "source_sha256": _paper_fingerprint(replacement) if replacement is not None else None,
        "delta": {
            "paper_nodes_updated": 1,
            "nodes_inserted": len(metadata_inserts),
            "orphan_nodes_deleted": len(orphan_node_ids),
            "edge_delete_operations": len(delete_edge_ids),
            "edge_upsert_operations": len(upsert_edges),
            "affiliations_updated": len(affiliation_upserts),
            "affiliations_deleted": len(affiliation_deletes),
            "references_resolved": len(resolved_references),
            "incoming_edges_preserved": len(before["incoming_edge_ids"]),
        },
    }


def mutate_paper(
    db_path: str | Path,
    paper_id: str,
    *,
    operation: str,
    replacement: dict[str, Any] | None = None,
    apply: bool = False,
    confirmation: str | None = None,
    neo4j_delta_root: str | Path | None = None,
) -> dict[str, Any]:
    paper_id = normalize_space(paper_id)
    if not paper_id:
        raise ValueError("paper_id is required")
    if operation not in {"update", "delete"}:
        raise ValueError("operation must be update or delete")
    if neo4j_delta_root is not None and not apply:
        raise ValueError("neo4j_delta_root requires apply=True")
    if operation == "delete" and apply and normalize_space(confirmation) != paper_id:
        raise ValueError("Delete apply requires an exact --confirm-paper-id match")

    connection = _connect(db_path, read_only=not apply)
    transaction_started = False
    try:
        if apply:
            connection.execute("BEGIN IMMEDIATE")
            transaction_started = True
        timestamp = datetime.now(timezone.utc).isoformat()
        plan = _prepare_mutation(
            connection,
            paper_id=paper_id,
            operation=operation,
            replacement=replacement,
            timestamp=timestamp,
        )
        if plan["already_deleted"]:
            if transaction_started:
                connection.rollback()
                transaction_started = False
            return {
                "schema_version": MUTATION_SCHEMA_VERSION,
                "status": "already_deleted",
                "applied": False,
                "operation": operation,
                "paper_id": paper_id,
            }
        report: dict[str, Any] = {
            "schema_version": MUTATION_SCHEMA_VERSION,
            "status": "ready" if not apply else "applied",
            "applied": apply,
            "operation": operation,
            "paper_id": paper_id,
            "source_sha256": plan["source_sha256"],
            "delta": plan["delta"],
            "resolved_references": plan["resolved_references"],
            "orphan_node_ids": plan["orphan_node_ids"],
            "delete_edge_ids": plan["delete_edge_ids"],
        }
        if not apply:
            return report

        before_nodes = connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
        before_edges = connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
        run_id = f"mutation:{operation}:" + uuid.uuid4().hex
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS paper_mutation_runs (
                run_id TEXT PRIMARY KEY,
                paper_id TEXT NOT NULL,
                operation TEXT NOT NULL,
                version_number INTEGER NOT NULL,
                before_sha256 TEXT NOT NULL,
                after_sha256 TEXT NOT NULL,
                source_sha256 TEXT,
                before_snapshot_json TEXT NOT NULL,
                after_snapshot_json TEXT NOT NULL,
                delta_json TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(paper_id, version_number)
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_paper_mutation_runs_paper_version
                ON paper_mutation_runs(paper_id, version_number DESC)
            """
        )
        connection.executemany(
            "DELETE FROM edges WHERE edge_id=?",
            [(edge_id,) for edge_id in plan["delete_edge_ids"]],
        )
        connection.execute(
            """
            INSERT INTO nodes(node_id,node_type,label,title,year,source,source_url,properties_json)
            VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(node_id) DO UPDATE SET
                node_type=excluded.node_type,
                label=excluded.label,
                title=excluded.title,
                year=excluded.year,
                source=excluded.source,
                source_url=excluded.source_url,
                properties_json=excluded.properties_json
            """,
            _node_values(plan["paper_node"]),
        )
        connection.executemany(
            "INSERT INTO nodes(node_id,node_type,label,title,year,source,source_url,properties_json) "
            "VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(node_id) DO NOTHING",
            [_node_values(row) for row in plan["metadata_inserts"]],
        )
        connection.executemany(
            """
            INSERT INTO edges(edge_id,source_id,target_id,relation_type,confidence,evidence_json,properties_json)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(edge_id) DO UPDATE SET
                source_id=excluded.source_id,
                target_id=excluded.target_id,
                relation_type=excluded.relation_type,
                confidence=excluded.confidence,
                evidence_json=excluded.evidence_json,
                properties_json=excluded.properties_json
            """,
            [_edge_values(row) for row in plan["upsert_edges"]],
        )
        for node_id in plan["orphan_node_ids"]:
            connection.execute(
                """
                DELETE FROM nodes
                WHERE node_id=? AND node_type<>'paper'
                  AND NOT EXISTS (
                      SELECT 1 FROM edges WHERE source_id=? OR target_id=?
                  )
                """,
                (node_id, node_id, node_id),
            )
        if _table_exists(connection, "paper_fts"):
            connection.execute("DELETE FROM paper_fts WHERE node_id=?", (paper_id,))
            if operation == "update" and replacement is not None:
                connection.execute(
                    "INSERT INTO paper_fts(node_id,title,abstract) VALUES (?,?,?)",
                    (
                        paper_id,
                        normalize_space(replacement.get("title")),
                        normalize_space(replacement.get("abstract"))[:1200],
                    ),
                )
        # A changed or soft-deleted paper must never retain a stale vector.
        # The next incremental semantic-index run will encode the active
        # replacement and record its new content hash.
        if _table_exists(connection, "paper_embeddings"):
            connection.execute(
                "DELETE FROM paper_embeddings WHERE node_id=?", (paper_id,)
            )

        after_snapshot = _snapshot(connection, paper_id)
        version_number = connection.execute(
            "SELECT COALESCE(MAX(version_number),0)+1 FROM paper_mutation_runs WHERE paper_id=?",
            (paper_id,),
        ).fetchone()[0]
        connection.execute(
            "INSERT INTO paper_mutation_runs VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                paper_id,
                operation,
                version_number,
                _fingerprint(plan["before"]),
                _fingerprint(after_snapshot),
                plan["source_sha256"],
                _json(plan["before"]),
                _json(after_snapshot),
                _json(plan["delta"]),
                timestamp,
            ),
        )
        neo4j_report = None
        if neo4j_delta_root is not None:
            from neo4j_delta import write_neo4j_mutation_delta

            neo4j_report = write_neo4j_mutation_delta(
                neo4j_delta_root,
                connection,
                run_id=run_id,
                paper_id=paper_id,
                operation=operation,
                upsert_node_ids=[
                    plan["paper_node"]["node_id"],
                    *[row["node_id"] for row in plan["metadata_inserts"]],
                ],
                upsert_edge_ids=[row["edge_id"] for row in plan["upsert_edges"]],
                delete_edge_ids=plan["delete_edge_ids"],
                delete_node_ids=plan["orphan_node_ids"],
            )
        connection.commit()
        transaction_started = False

        report["run_id"] = run_id
        report["version_number"] = version_number
        report["counts"] = {
            "nodes_before": before_nodes,
            "nodes_after": connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0],
            "edges_before": before_edges,
            "edges_after": connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
        }
        report["foreign_key_violations"] = len(connection.execute("PRAGMA foreign_key_check").fetchall())
        if neo4j_report is not None:
            report["neo4j_delta"] = neo4j_report
        return report
    except Exception:
        if transaction_started:
            connection.rollback()
        raise
    finally:
        connection.close()


def update_paper(
    db_path: str | Path,
    paper: dict[str, Any],
    *,
    apply: bool = False,
    neo4j_delta_root: str | Path | None = None,
) -> dict[str, Any]:
    return mutate_paper(
        db_path,
        normalize_space(paper.get("paper_id")),
        operation="update",
        replacement=paper,
        apply=apply,
        neo4j_delta_root=neo4j_delta_root,
    )


def delete_paper(
    db_path: str | Path,
    paper_id: str,
    *,
    apply: bool = False,
    confirmation: str | None = None,
    neo4j_delta_root: str | Path | None = None,
) -> dict[str, Any]:
    return mutate_paper(
        db_path,
        paper_id,
        operation="delete",
        apply=apply,
        confirmation=confirmation,
        neo4j_delta_root=neo4j_delta_root,
    )


def paper_history(
    db_path: str | Path,
    paper_id: str,
    *,
    limit: int = 20,
    include_snapshots: bool = False,
) -> dict[str, Any]:
    paper_id = normalize_space(paper_id)
    connection = _connect(db_path, read_only=True)
    try:
        if not _table_exists(connection, "paper_mutation_runs"):
            rows: list[sqlite3.Row] = []
        else:
            rows = connection.execute(
                """
                SELECT * FROM paper_mutation_runs
                WHERE paper_id=?
                ORDER BY version_number DESC
                LIMIT ?
                """,
                (paper_id, max(1, min(int(limit), 200))),
            ).fetchall()
        versions = []
        for row in rows:
            item = {
                "run_id": row["run_id"],
                "paper_id": row["paper_id"],
                "operation": row["operation"],
                "version_number": row["version_number"],
                "before_sha256": row["before_sha256"],
                "after_sha256": row["after_sha256"],
                "source_sha256": row["source_sha256"],
                "delta": _decode(row["delta_json"], {}),
                "created_at": row["created_at"],
            }
            if include_snapshots:
                item["before_snapshot"] = _decode(row["before_snapshot_json"], {})
                item["after_snapshot"] = _decode(row["after_snapshot_json"], {})
            versions.append(item)
        return {
            "schema_version": MUTATION_SCHEMA_VERSION,
            "paper_id": paper_id,
            "versions": versions,
            "count": len(versions),
        }
    finally:
        connection.close()
