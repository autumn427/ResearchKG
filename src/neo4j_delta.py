from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from entity_graph import NODE_LABELS
from fileio import write_json


DELTA_SCHEMA_VERSION = "researchkg.neo4j_delta.v1"
MUTATION_DELTA_SCHEMA_VERSION = "researchkg.neo4j_mutation_delta.v1"
_SAFE_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _rows_for_ids(
    connection: sqlite3.Connection,
    table: str,
    id_column: str,
    identifiers: Iterable[str],
) -> list[sqlite3.Row]:
    identifiers = list(dict.fromkeys(identifiers))
    if not identifiers:
        return []
    rows: list[sqlite3.Row] = []
    for offset in range(0, len(identifiers), 400):
        chunk = identifiers[offset : offset + 400]
        placeholders = ",".join("?" for _ in chunk)
        rows.extend(
            connection.execute(
                f"SELECT * FROM {table} WHERE {id_column} IN ({placeholders}) ORDER BY {id_column}",
                chunk,
            ).fetchall()
        )
    return rows


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict[str, Any]]) -> None:
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_neo4j_delta(
    output_root: str | Path,
    connection: sqlite3.Connection,
    *,
    run_id: str,
    paper_id: str,
    node_ids: Iterable[str],
    edge_ids: Iterable[str],
) -> dict[str, Any]:
    root = Path(output_root)
    if root.exists():
        raise FileExistsError(f"Neo4j delta output already exists: {root}")
    root.mkdir(parents=True, exist_ok=False)
    package_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", root.name) or "researchkg_delta"

    node_rows = _rows_for_ids(connection, "nodes", "node_id", node_ids)
    edge_rows = _rows_for_ids(connection, "edges", "edge_id", edge_ids)
    node_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    edge_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)

    for row in node_rows:
        node_type = row["node_type"]
        label = NODE_LABELS.get(node_type)
        if label is None or not _SAFE_TOKEN.fullmatch(label):
            raise ValueError(f"Unsafe or unknown Neo4j node label for type: {node_type}")
        node_groups[node_type].append(dict(row))
    for row in edge_rows:
        relation_type = row["relation_type"]
        if not _SAFE_TOKEN.fullmatch(relation_type):
            raise ValueError(f"Unsafe Neo4j relation type: {relation_type}")
        edge_groups[relation_type].append(dict(row))

    files: list[dict[str, Any]] = []
    apply_lines = [
        "// Copy this whole directory into $NEO4J_HOME/import before running.",
        "CREATE CONSTRAINT entity_node_id IF NOT EXISTS FOR (n:Entity) REQUIRE n.node_id IS UNIQUE;",
        "",
    ]
    node_fields = [
        "node_id",
        "node_type",
        "label",
        "title",
        "year",
        "source",
        "source_url",
        "properties_json",
    ]
    for node_type, rows in sorted(node_groups.items()):
        filename = f"nodes_{node_type}.csv"
        path = root / filename
        _write_csv(path, node_fields, rows)
        label = NODE_LABELS[node_type]
        apply_lines.extend(
            [
                f"LOAD CSV WITH HEADERS FROM 'file:///{package_name}/{filename}' AS row",
                f"MERGE (n:Entity:{label} {{node_id: row.node_id}})",
                "SET n.node_type = row.node_type, n.label = row.label,",
                "    n.title = CASE WHEN row.title = '' THEN null ELSE row.title END,",
                "    n.year = CASE WHEN row.year = '' THEN null ELSE toInteger(row.year) END,",
                "    n.source = CASE WHEN row.source = '' THEN null ELSE row.source END,",
                "    n.source_url = CASE WHEN row.source_url = '' THEN null ELSE row.source_url END,",
                "    n.properties_json = row.properties_json;",
                "",
            ]
        )
        files.append(
            {"path": filename, "kind": "nodes", "type": node_type, "rows": len(rows), "sha256": _sha256(path)}
        )

    edge_fields = [
        "edge_id",
        "source_id",
        "target_id",
        "relation_type",
        "confidence",
        "evidence_json",
        "properties_json",
    ]
    for relation_type, rows in sorted(edge_groups.items()):
        filename = f"edges_{relation_type}.csv"
        path = root / filename
        _write_csv(path, edge_fields, rows)
        apply_lines.extend(
            [
                f"LOAD CSV WITH HEADERS FROM 'file:///{package_name}/{filename}' AS row",
                "MATCH (source:Entity {node_id: row.source_id})",
                "MATCH (target:Entity {node_id: row.target_id})",
                f"MERGE (source)-[r:{relation_type} {{edge_id: row.edge_id}}]->(target)",
                "SET r.confidence = toFloat(row.confidence),",
                "    r.evidence_json = row.evidence_json,",
                "    r.properties_json = row.properties_json;",
                "",
            ]
        )
        files.append(
            {
                "path": filename,
                "kind": "edges",
                "type": relation_type,
                "rows": len(rows),
                "sha256": _sha256(path),
            }
        )

    apply_path = root / "apply.cypher"
    apply_path.write_text("\n".join(apply_lines), encoding="utf-8")
    node_id_list = [row["node_id"] for row in node_rows]
    edge_id_list = [row["edge_id"] for row in edge_rows]
    verify_lines: list[str] = []
    if node_id_list:
        verify_lines.extend(
            [
                f"WITH {json.dumps(node_id_list, ensure_ascii=False)} AS expected",
                "UNWIND expected AS node_id",
                "OPTIONAL MATCH (node:Entity {node_id: node_id})",
                "RETURN 'nodes' AS check, size(expected) AS expected, count(node) AS actual;",
                "",
            ]
        )
    if edge_id_list:
        verify_lines.extend(
            [
                f"WITH {json.dumps(edge_id_list, ensure_ascii=False)} AS expected",
                "UNWIND expected AS edge_id",
                "OPTIONAL MATCH ()-[relationship {edge_id: edge_id}]->()",
                "RETURN 'edges' AS check, size(expected) AS expected, count(relationship) AS actual;",
                "",
            ]
        )
    verify_path = root / "verify.cypher"
    verify_path.write_text("\n".join(verify_lines), encoding="utf-8")
    files.extend(
        [
            {"path": "apply.cypher", "kind": "cypher", "rows": None, "sha256": _sha256(apply_path)},
            {"path": "verify.cypher", "kind": "cypher", "rows": None, "sha256": _sha256(verify_path)},
        ]
    )
    manifest = {
        "schema_version": DELTA_SCHEMA_VERSION,
        "run_id": run_id,
        "paper_id": paper_id,
        "neo4j_import_subdirectory": package_name,
        "nodes": len(node_rows),
        "edges": len(edge_rows),
        "node_types": {key: len(value) for key, value in sorted(node_groups.items())},
        "relation_types": {key: len(value) for key, value in sorted(edge_groups.items())},
        "files": files,
        "apply_status": "not_applied",
        "boundary": "Package generation is verified; import into a running Neo4j instance is not claimed.",
    }
    write_json(root / "manifest.json", manifest)
    return {"output_root": str(root), **manifest}


def write_neo4j_mutation_delta(
    output_root: str | Path,
    connection: sqlite3.Connection,
    *,
    run_id: str,
    paper_id: str,
    operation: str,
    upsert_node_ids: Iterable[str],
    upsert_edge_ids: Iterable[str],
    delete_edge_ids: Iterable[str],
    delete_node_ids: Iterable[str],
) -> dict[str, Any]:
    """Write an idempotent package that deletes stale edges before replaying new state."""
    upsert_node_ids = list(dict.fromkeys(upsert_node_ids))
    upsert_edge_ids = list(dict.fromkeys(upsert_edge_ids))
    delete_edge_ids = list(dict.fromkeys(delete_edge_ids))
    delete_node_ids = list(dict.fromkeys(delete_node_ids))
    final_deleted_edge_ids = [value for value in delete_edge_ids if value not in set(upsert_edge_ids)]
    result = write_neo4j_delta(
        output_root,
        connection,
        run_id=run_id,
        paper_id=paper_id,
        node_ids=upsert_node_ids,
        edge_ids=upsert_edge_ids,
    )
    root = Path(output_root)
    package_name = result["neo4j_import_subdirectory"]
    manifest_path = root / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = [item for item in manifest["files"] if item["path"] not in {"apply.cypher", "verify.cypher"}]

    apply_path = root / "apply.cypher"
    verify_path = root / "verify.cypher"
    apply_body = apply_path.read_text(encoding="utf-8")
    verify_body = verify_path.read_text(encoding="utf-8")
    delete_prefix: list[str] = []
    delete_suffix: list[str] = []
    verify_suffix: list[str] = []

    if delete_edge_ids:
        edge_delete_path = root / "delete_edges.csv"
        _write_csv(edge_delete_path, ["edge_id"], [{"edge_id": value} for value in delete_edge_ids])
        delete_prefix.extend(
            [
                f"LOAD CSV WITH HEADERS FROM 'file:///{package_name}/delete_edges.csv' AS row",
                "MATCH ()-[relationship {edge_id: row.edge_id}]->()",
                "DELETE relationship;",
                "",
            ]
        )
        if final_deleted_edge_ids:
            verify_suffix.extend(
                [
                    f"WITH {json.dumps(final_deleted_edge_ids, ensure_ascii=False)} AS expected",
                    "UNWIND expected AS edge_id",
                    "OPTIONAL MATCH ()-[relationship {edge_id: edge_id}]->()",
                    "RETURN 'deleted_edges' AS check, 0 AS expected, count(relationship) AS actual;",
                    "",
                ]
            )
        files.append(
            {
                "path": "delete_edges.csv",
                "kind": "delete_edges",
                "rows": len(delete_edge_ids),
                "sha256": _sha256(edge_delete_path),
            }
        )

    if delete_node_ids:
        node_delete_path = root / "delete_nodes.csv"
        _write_csv(node_delete_path, ["node_id"], [{"node_id": value} for value in delete_node_ids])
        delete_suffix.extend(
            [
                f"LOAD CSV WITH HEADERS FROM 'file:///{package_name}/delete_nodes.csv' AS row",
                "MATCH (node:Entity {node_id: row.node_id})",
                "WHERE NOT (node)--()",
                "DELETE node;",
                "",
            ]
        )
        verify_suffix.extend(
            [
                f"WITH {json.dumps(delete_node_ids, ensure_ascii=False)} AS expected",
                "UNWIND expected AS node_id",
                "OPTIONAL MATCH (node:Entity {node_id: node_id})",
                "RETURN 'deleted_nodes' AS check, 0 AS expected, count(node) AS actual;",
                "",
            ]
        )
        files.append(
            {
                "path": "delete_nodes.csv",
                "kind": "delete_nodes",
                "rows": len(delete_node_ids),
                "sha256": _sha256(node_delete_path),
            }
        )

    apply_path.write_text("\n".join([*delete_prefix, apply_body, *delete_suffix]), encoding="utf-8")
    verify_path.write_text("\n".join([verify_body, *verify_suffix]), encoding="utf-8")
    files.extend(
        [
            {"path": "apply.cypher", "kind": "cypher", "rows": None, "sha256": _sha256(apply_path)},
            {"path": "verify.cypher", "kind": "cypher", "rows": None, "sha256": _sha256(verify_path)},
        ]
    )
    manifest.update(
        {
            "schema_version": MUTATION_DELTA_SCHEMA_VERSION,
            "operation": operation,
            "delete_edges": len(delete_edge_ids),
            "edges_expected_absent": len(final_deleted_edge_ids),
            "delete_nodes": len(delete_node_ids),
            "files": files,
            "boundary": (
                "Mutation package generation is verified; import into a running Neo4j instance is not claimed."
            ),
        }
    )
    write_json(manifest_path, manifest)
    return {"output_root": str(root), **manifest}


def verify_neo4j_delta(output_root: str | Path) -> dict[str, Any]:
    root = Path(output_root)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    failures = []
    for item in manifest.get("files", []):
        path = root / item["path"]
        if not path.is_file():
            failures.append({"path": item["path"], "reason": "missing"})
        elif _sha256(path) != item["sha256"]:
            failures.append({"path": item["path"], "reason": "sha256_mismatch"})
    return {
        "schema_version": manifest.get("schema_version"),
        "files_checked": len(manifest.get("files", [])),
        "failures": failures,
        "valid": not failures,
    }
