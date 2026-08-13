from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path

from neo4j_http import Neo4jHTTPClient, ensure_researchkg_schema


PROJECT = Path(os.environ.get("RESEARCHKG_PROJECT_ROOT", Path(__file__).resolve().parents[1])).resolve()
DEFAULT_DB = PROJECT / "data/processed/zszwx/entity_graph_v02/graph.db"
DEFAULT_SECRET = PROJECT / ".secrets/neo4j.env"
DEFAULT_OUTPUT = PROJECT / "data/runtime/neo4j/verification.json"


def _counts_by(connection: sqlite3.Connection, table: str, column: str) -> dict[str, int]:
    return {
        str(key): int(total)
        for key, total in connection.execute(
            f"SELECT {column}, COUNT(*) FROM {table} GROUP BY {column} ORDER BY {column}"
        )
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--secret", type=Path, default=DEFAULT_SECRET)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--ensure-schema", action="store_true")
    args = parser.parse_args()

    client = Neo4jHTTPClient.from_env_file(args.secret)
    if args.ensure_schema:
        ensure_researchkg_schema(client)

    connection = sqlite3.connect(args.db)
    try:
        sqlite_summary = {
            "nodes": connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0],
            "relationships": connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
            "node_types": _counts_by(connection, "nodes", "node_type"),
            "relation_types": _counts_by(connection, "edges", "relation_type"),
        }
    finally:
        connection.close()

    totals = client.rows(
        "MATCH (node) WITH count(node) AS nodes "
        "MATCH ()-[relationship]->() "
        "RETURN nodes, count(relationship) AS relationships"
    )[0]
    node_types = {
        str(row["node_type"]): int(row["total"])
        for row in client.rows(
            "MATCH (node) RETURN node.node_type AS node_type, count(*) AS total ORDER BY node_type"
        )
    }
    relation_types = {
        str(row["relation_type"]): int(row["total"])
        for row in client.rows(
            "MATCH ()-[relationship]->() "
            "RETURN type(relationship) AS relation_type, count(*) AS total ORDER BY relation_type"
        )
    }
    invalid_nodes = client.rows(
        "MATCH (node) WHERE NOT node:Entity OR node.node_id IS NULL RETURN count(node) AS total"
    )[0]["total"]
    indexes = client.rows(
        "SHOW INDEXES YIELD name, type, state, labelsOrTypes, properties "
        "RETURN name, type, state, labelsOrTypes, properties ORDER BY name"
    )
    constraints = client.rows(
        "SHOW CONSTRAINTS YIELD name, type, labelsOrTypes, properties "
        "RETURN name, type, labelsOrTypes, properties ORDER BY name"
    )
    neo4j_summary = {
        "nodes": int(totals["nodes"]),
        "relationships": int(totals["relationships"]),
        "node_types": node_types,
        "relation_types": relation_types,
    }
    checks = {
        "totals_match": (
            sqlite_summary["nodes"] == neo4j_summary["nodes"]
            and sqlite_summary["relationships"] == neo4j_summary["relationships"]
        ),
        "node_types_match": sqlite_summary["node_types"] == neo4j_summary["node_types"],
        "relation_types_match": sqlite_summary["relation_types"] == neo4j_summary["relation_types"],
        "all_nodes_have_entity_label_and_id": int(invalid_nodes) == 0,
        "all_indexes_online": bool(indexes) and all(row["state"] == "ONLINE" for row in indexes),
        "entity_id_constraint_present": any(row["name"] == "entity_node_id" for row in constraints),
    }
    report = {
        "status": "passed" if all(checks.values()) else "failed",
        "checks": checks,
        "sqlite": sqlite_summary,
        "neo4j": neo4j_summary,
        "indexes": indexes,
        "constraints": constraints,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
