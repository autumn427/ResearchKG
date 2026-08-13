from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from neo4j_http import Neo4jHTTPClient, ensure_researchkg_schema


CLAIM_GRAPH_VERSION = "researchkg.claim_graph.v2"
CLAIM_GRAPH_SYNC_VERSION = "researchkg.claim_graph.neo4j_sync.v2"
CLAIM_GRAPH_SOURCE = "claim_graph_materializer"
CLAIM_RELATION_TYPES = {
    "ASSERTS",
    "CLAIM_AGREES_WITH",
    "CLAIM_CONTRADICTS_WITH",
    "CLAIM_NEUTRAL_TO",
    "CLAIM_RELATED_TO",
}


def _connect(db_path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if read_only:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only = ON")
    else:
        connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _stable_edge_id(source_id: str, relation_type: str, target_id: str, version: str) -> str:
    raw = f"{source_id}\0{relation_type}\0{target_id}\0{version}"
    return "edge:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _ensure_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS claim_graph_materialization_runs (
          run_id TEXT PRIMARY KEY,
          schema_version TEXT NOT NULL,
          status TEXT NOT NULL,
          claims_scanned INTEGER NOT NULL,
          claim_nodes_upserted INTEGER NOT NULL,
          assertion_edges_upserted INTEGER NOT NULL,
          relation_edges_upserted INTEGER NOT NULL,
          stale_edges_deleted INTEGER NOT NULL,
          stale_nodes_deleted INTEGER NOT NULL,
          started_at TEXT NOT NULL,
          finished_at TEXT NOT NULL,
          report_json TEXT NOT NULL
        );
        """
    )


def _claim_rows(
    connection: sqlite3.Connection,
    *,
    paper_ids: Iterable[str] | None = None,
    limit: int = 0,
) -> list[sqlite3.Row]:
    requested = list(dict.fromkeys(str(value) for value in (paper_ids or []) if str(value)))
    parameters: list[Any] = []
    clauses = ["paper.node_type='paper'"]
    if requested:
        clauses.append("claim.paper_id IN (" + ",".join("?" for _ in requested) + ")")
        parameters.extend(requested)
    statement = """
        SELECT claim.claim_id,claim.paper_id,claim.claim_order,claim.claim_text,
               claim.evidence_text,claim.evidence_start,claim.evidence_end,
               claim.publication_year,claim.temporal_start,claim.temporal_end,
               claim.temporal_text,claim.extraction_method,
               claim.extraction_confidence,claim.extractor_version,
               paper.source AS paper_source,paper.source_url AS paper_source_url
        FROM claim_mentions AS claim
        JOIN nodes AS paper ON paper.node_id=claim.paper_id
        WHERE """ + " AND ".join(clauses) + " ORDER BY claim.paper_id,claim.claim_order"
    if limit:
        statement += " LIMIT ?"
        parameters.append(limit)
    return connection.execute(statement, parameters).fetchall()


def _relation_rows(
    connection: sqlite3.Connection, claim_ids: set[str]
) -> list[sqlite3.Row]:
    if not claim_ids or not _table_exists(connection, "claim_relation_scores"):
        return []
    connection.execute("CREATE TEMP TABLE selected_claim_graph_ids(claim_id TEXT PRIMARY KEY)")
    connection.executemany(
        "INSERT INTO selected_claim_graph_ids(claim_id) VALUES (?)",
        [(claim_id,) for claim_id in sorted(claim_ids)],
    )
    try:
        return connection.execute(
            """
            WITH latest AS (
              SELECT score.*,
                     ROW_NUMBER() OVER (
                       PARTITION BY score.claim_a_id,score.claim_b_id
                       ORDER BY score.created_at DESC,score.relation_id DESC
                     ) AS recency_rank
              FROM claim_relation_scores AS score
              JOIN selected_claim_graph_ids AS left_claim
                ON left_claim.claim_id=score.claim_a_id
              JOIN selected_claim_graph_ids AS right_claim
                ON right_claim.claim_id=score.claim_b_id
              WHERE (score.is_comparable=1 AND score.signed_score IS NOT NULL)
                 OR (
                   score.is_comparable=0
                   AND score.incomparability_reason='nli_neutral_or_uncertain'
                   AND score.lexical_overlap>=0.50
                 )
            )
            SELECT latest.*,
                   paper_relation.assessment_confidence,
                   claim_a.claim_text AS claim_a_text,
                   claim_b.claim_text AS claim_b_text
            FROM latest
            LEFT JOIN paper_relation_scores AS paper_relation
              ON paper_relation.relation_id=latest.paper_relation_id
            JOIN claim_mentions AS claim_a ON claim_a.claim_id=latest.claim_a_id
            JOIN claim_mentions AS claim_b ON claim_b.claim_id=latest.claim_b_id
            WHERE latest.recency_rank=1
            ORDER BY latest.claim_a_id,latest.claim_b_id
            """
        ).fetchall()
    finally:
        connection.execute("DROP TABLE selected_claim_graph_ids")


def _relation_type(score: float | None) -> str:
    if score is None:
        return "CLAIM_RELATED_TO"
    if score >= 0.20:
        return "CLAIM_AGREES_WITH"
    if score <= -0.20:
        return "CLAIM_CONTRADICTS_WITH"
    return "CLAIM_NEUTRAL_TO"


def materialize_claim_graph(
    db_path: str | Path,
    *,
    paper_ids: Iterable[str] | None = None,
    limit: int = 0,
    include_relations: bool = True,
    prune_stale: bool = True,
    apply: bool = False,
) -> dict[str, Any]:
    """Persist extracted claims as first-class graph nodes with auditable edges.

    A full run may prune only rows previously created by this materializer. Partial
    runs never delete graph data outside their selected papers.
    """

    if limit < 0:
        raise ValueError("limit must be non-negative")
    requested = list(dict.fromkeys(str(value) for value in (paper_ids or []) if str(value)))
    connection = _connect(db_path)
    started_at = datetime.now(timezone.utc).isoformat()
    try:
        required = {"nodes", "edges", "claim_mentions"}
        missing = sorted(name for name in required if not _table_exists(connection, name))
        if missing:
            raise ValueError(f"Claim graph dependencies are missing: {missing}")
        claims = _claim_rows(connection, paper_ids=requested, limit=limit)
        claim_ids = {str(row["claim_id"]) for row in claims}
        relations = (
            _relation_rows(connection, claim_ids) if include_relations else []
        )
        relation_counts = Counter(
            _relation_type(
                float(row["signed_score"]) if row["signed_score"] is not None else None
            )
            for row in relations
        )
        full_refresh = not requested and limit == 0
        report: dict[str, Any] = {
            "schema_version": CLAIM_GRAPH_VERSION,
            "applied": apply,
            "full_refresh": full_refresh,
            "claims_scanned": len(claims),
            "papers_with_claims": len({str(row["paper_id"]) for row in claims}),
            "claim_nodes": len(claims),
            "assertion_edges": len(claims),
            "claim_relation_edges": len(relations),
            "relation_types": dict(sorted(relation_counts.items())),
            "prune_stale_requested": bool(prune_stale),
            "prune_stale_effective": bool(prune_stale and full_refresh),
            "evidence_policy": (
                "claim text remains an exact abstract span; relation scores retain model, "
                "formula, confidence, calibration, and temporal metadata"
            ),
            "preview": [
                {
                    "claim_id": row["claim_id"],
                    "paper_id": row["paper_id"],
                    "claim_text": row["claim_text"],
                    "extraction_confidence": row["extraction_confidence"],
                }
                for row in claims[:10]
            ],
        }
        if not apply:
            return report

        _ensure_schema(connection)
        current_edge_ids: set[str] = set()
        stale_edges_deleted = 0
        stale_nodes_deleted = 0
        now = datetime.now(timezone.utc).isoformat()
        with connection:
            for row in claims:
                properties = {
                    "materializer": CLAIM_GRAPH_SOURCE,
                    "claim_graph_version": CLAIM_GRAPH_VERSION,
                    "paper_id": row["paper_id"],
                    "claim_order": row["claim_order"],
                    "evidence_text": row["evidence_text"],
                    "evidence_start": row["evidence_start"],
                    "evidence_end": row["evidence_end"],
                    "temporal_start": row["temporal_start"],
                    "temporal_end": row["temporal_end"],
                    "temporal_text": row["temporal_text"],
                    "extraction_method": row["extraction_method"],
                    "extraction_confidence": row["extraction_confidence"],
                    "extractor_version": row["extractor_version"],
                }
                connection.execute(
                    """
                    INSERT INTO nodes(
                      node_id,node_type,label,title,year,source,source_url,properties_json
                    ) VALUES (?, 'claim', ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                      node_type='claim',label=excluded.label,title=excluded.title,
                      year=excluded.year,source=excluded.source,
                      source_url=excluded.source_url,properties_json=excluded.properties_json
                    """,
                    (
                        row["claim_id"], row["claim_text"], row["claim_text"],
                        row["publication_year"], CLAIM_GRAPH_SOURCE,
                        row["paper_source_url"] or "",
                        json.dumps(properties, ensure_ascii=False),
                    ),
                )
                edge_id = _stable_edge_id(
                    str(row["paper_id"]), "ASSERTS", str(row["claim_id"]),
                    CLAIM_GRAPH_VERSION,
                )
                current_edge_ids.add(edge_id)
                evidence = {
                    "source": "claim_mentions",
                    "source_paper_id": row["paper_id"],
                    "evidence_path": "properties.abstract",
                    "evidence_text": row["evidence_text"],
                    "evidence_start": row["evidence_start"],
                    "evidence_end": row["evidence_end"],
                    "extractor_version": row["extractor_version"],
                }
                edge_properties = {
                    "materializer": CLAIM_GRAPH_SOURCE,
                    "claim_graph_version": CLAIM_GRAPH_VERSION,
                    "claim_order": row["claim_order"],
                }
                connection.execute(
                    """
                    INSERT INTO edges(
                      edge_id,source_id,target_id,relation_type,confidence,
                      evidence_json,properties_json
                    ) VALUES (?, ?, ?, 'ASSERTS', ?, ?, ?)
                    ON CONFLICT(edge_id) DO UPDATE SET
                      confidence=excluded.confidence,
                      evidence_json=excluded.evidence_json,
                      properties_json=excluded.properties_json
                    """,
                    (
                        edge_id, row["paper_id"], row["claim_id"],
                        row["extraction_confidence"],
                        json.dumps(evidence, ensure_ascii=False),
                        json.dumps(edge_properties, ensure_ascii=False),
                    ),
                )

            for row in relations:
                signed_score = (
                    float(row["signed_score"])
                    if row["signed_score"] is not None
                    else None
                )
                relation_type = _relation_type(signed_score)
                edge_id = _stable_edge_id(
                    str(row["claim_a_id"]), relation_type,
                    str(row["claim_b_id"]), CLAIM_GRAPH_VERSION,
                )
                current_edge_ids.add(edge_id)
                evidence = {
                    "source": "claim_relation_scores",
                    "paper_relation_id": row["paper_relation_id"],
                    "claim_a_text": row["claim_a_text"],
                    "claim_b_text": row["claim_b_text"],
                    "signed_score": signed_score,
                    "raw_signed_score": row["raw_signed_score"],
                    "relation_label": row["relation_label"],
                    "direction_status": (
                        "audited_signed_relation"
                        if signed_score is not None
                        else "related_but_direction_unresolved"
                    ),
                    "temporal_status": row["temporal_status"],
                }
                edge_properties = {
                    "materializer": CLAIM_GRAPH_SOURCE,
                    "claim_graph_version": CLAIM_GRAPH_VERSION,
                    "symmetric": True,
                    "signed_score": signed_score,
                    "assessment_confidence": row["assessment_confidence"],
                    "model_name": row["model_name"],
                    "model_revision": row["model_revision"],
                    "formula_version": row["formula_version"],
                    "calibrated": bool(row["calibrated"]),
                    "direction_resolved": signed_score is not None,
                    "lexical_overlap": row["lexical_overlap"],
                }
                connection.execute(
                    """
                    INSERT INTO edges(
                      edge_id,source_id,target_id,relation_type,confidence,
                      evidence_json,properties_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(edge_id) DO UPDATE SET
                      relation_type=excluded.relation_type,
                      confidence=excluded.confidence,
                      evidence_json=excluded.evidence_json,
                      properties_json=excluded.properties_json
                    """,
                    (
                        edge_id, row["claim_a_id"], row["claim_b_id"], relation_type,
                        row["assessment_confidence"]
                        or row["aggregation_weight"]
                        or row["lexical_overlap"],
                        json.dumps(evidence, ensure_ascii=False),
                        json.dumps(edge_properties, ensure_ascii=False),
                    ),
                )

            if prune_stale and full_refresh:
                existing = {
                    str(row[0])
                    for row in connection.execute(
                        """
                        SELECT edge_id FROM edges
                        WHERE json_extract(properties_json, '$.materializer')=?
                        """,
                        (CLAIM_GRAPH_SOURCE,),
                    )
                }
                stale = sorted(existing - current_edge_ids)
                for offset in range(0, len(stale), 400):
                    chunk = stale[offset : offset + 400]
                    connection.execute(
                        "DELETE FROM edges WHERE edge_id IN ("
                        + ",".join("?" for _ in chunk) + ")",
                        chunk,
                    )
                stale_edges_deleted = len(stale)
                before = connection.total_changes
                connection.execute(
                    """
                    DELETE FROM nodes
                    WHERE node_type='claim' AND source=?
                      AND NOT EXISTS (
                        SELECT 1 FROM edges
                        WHERE edges.source_id=nodes.node_id OR edges.target_id=nodes.node_id
                      )
                    """,
                    (CLAIM_GRAPH_SOURCE,),
                )
                stale_nodes_deleted = connection.total_changes - before

            run_id = "claim-graph-run:" + uuid.uuid4().hex
            report.update(
                {
                    "run_id": run_id,
                    "claim_nodes_upserted": len(claims),
                    "assertion_edges_upserted": len(claims),
                    "relation_edges_upserted": len(relations),
                    "stale_edges_deleted": stale_edges_deleted,
                    "stale_nodes_deleted": stale_nodes_deleted,
                }
            )
            connection.execute(
                """
                INSERT INTO claim_graph_materialization_runs VALUES (
                  ?, ?, 'completed', ?, ?, ?, ?, ?, ?, ?, ?, ?
                )
                """,
                (
                    run_id, CLAIM_GRAPH_VERSION, len(claims), len(claims),
                    len(claims), len(relations), stale_edges_deleted,
                    stale_nodes_deleted, started_at, now,
                    json.dumps(report, ensure_ascii=False),
                ),
            )
        return report
    finally:
        connection.close()


def claim_graph_status(db_path: str | Path) -> dict[str, Any]:
    connection = _connect(db_path, read_only=True)
    try:
        if not _table_exists(connection, "nodes"):
            return {"schema_version": CLAIM_GRAPH_VERSION, "available": False}
        claim_nodes = int(
            connection.execute(
                "SELECT COUNT(*) FROM nodes WHERE node_type='claim'"
            ).fetchone()[0]
        )
        relation_types = {
            str(row["relation_type"]): int(row["total"])
            for row in connection.execute(
                """
                SELECT relation_type,COUNT(*) AS total FROM edges
                WHERE relation_type IN ('ASSERTS','CLAIM_AGREES_WITH',
                  'CLAIM_CONTRADICTS_WITH','CLAIM_NEUTRAL_TO','CLAIM_RELATED_TO')
                GROUP BY relation_type ORDER BY relation_type
                """
            )
        }
        latest = None
        if _table_exists(connection, "claim_graph_materialization_runs"):
            row = connection.execute(
                """
                SELECT run_id,schema_version,status,claims_scanned,
                       claim_nodes_upserted,assertion_edges_upserted,
                       relation_edges_upserted,stale_edges_deleted,
                       stale_nodes_deleted,started_at,finished_at
                FROM claim_graph_materialization_runs
                ORDER BY finished_at DESC LIMIT 1
                """
            ).fetchone()
            latest = dict(row) if row else None
        return {
            "schema_version": CLAIM_GRAPH_VERSION,
            "available": claim_nodes > 0,
            "claim_nodes": claim_nodes,
            "relation_types": relation_types,
            "latest_run": latest,
        }
    finally:
        connection.close()


def sync_claim_graph_to_neo4j(
    db_path: str | Path,
    client: Neo4jHTTPClient,
    *,
    batch_size: int = 500,
    apply: bool = False,
) -> dict[str, Any]:
    if not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be between 1 and 1000")
    connection = _connect(db_path, read_only=True)
    try:
        nodes = [
            dict(row)
            for row in connection.execute(
                """
                SELECT node_id,node_type,label,title,year,source,source_url,properties_json
                FROM nodes WHERE node_type='claim' AND source=? ORDER BY node_id
                """,
                (CLAIM_GRAPH_SOURCE,),
            )
        ]
        edges_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in connection.execute(
            """
            SELECT edge_id,source_id,target_id,relation_type,confidence,
                   evidence_json,properties_json
            FROM edges
            WHERE json_extract(properties_json, '$.materializer')=?
            ORDER BY relation_type,source_id,target_id
            """,
            (CLAIM_GRAPH_SOURCE,),
        ):
            relation_type = str(row["relation_type"])
            if relation_type not in CLAIM_RELATION_TYPES:
                raise ValueError(f"Unsupported claim relation type: {relation_type}")
            edges_by_type[relation_type].append(dict(row))
    finally:
        connection.close()
    report: dict[str, Any] = {
        "schema_version": CLAIM_GRAPH_SYNC_VERSION,
        "applied": apply,
        "nodes": len(nodes),
        "edges": sum(len(rows) for rows in edges_by_type.values()),
        "relation_types": {
            relation_type: len(rows)
            for relation_type, rows in sorted(edges_by_type.items())
        },
        "batches": 0,
    }
    if not apply:
        return report

    ensure_researchkg_schema(client)
    client.query(
        """
        MATCH ()-[relationship]->()
        WHERE relationship.provenance STARTS WITH $provenance_prefix
        DELETE relationship
        """,
        {"provenance_prefix": "researchkg.claim_graph."},
    )
    # Keep existing materialized Claim nodes and upsert them below.  Deleting
    # apparently orphaned nodes before the relationship rebuild is racy when a
    # previous HTTP request timed out client-side but is still committing in
    # Neo4j.  Stale-node cleanup is intentionally left to an explicit audit.
    node_statement = """
        UNWIND $rows AS row
        MERGE (claim:Entity:Claim {node_id: row.node_id})
        SET claim.node_type='claim',claim.label=row.label,claim.title=row.title,
            claim.year=row.year,claim.source=row.source,
            claim.source_url=row.source_url,claim.properties_json=row.properties_json
        RETURN count(claim) AS merged
    """
    for offset in range(0, len(nodes), batch_size):
        client.query(node_statement, {"rows": nodes[offset : offset + batch_size]})
        report["batches"] += 1

    for relation_type, rows in sorted(edges_by_type.items()):
        statement = f"""
        UNWIND $rows AS row
        MATCH (source:Entity {{node_id: row.source_id}})
        MATCH (target:Entity {{node_id: row.target_id}})
        MERGE (source)-[relationship:{relation_type} {{edge_id: row.edge_id}}]->(target)
        SET relationship.confidence=row.confidence,
            relationship.evidence_json=row.evidence_json,
            relationship.properties_json=row.properties_json,
            relationship.provenance=$provenance
        RETURN count(relationship) AS merged
        """
        for offset in range(0, len(rows), batch_size):
            client.query(
                statement,
                {
                    "rows": rows[offset : offset + batch_size],
                    "provenance": CLAIM_GRAPH_VERSION,
                },
            )
            report["batches"] += 1

    counts = client.rows(
        """
        MATCH ()-[relationship]->()
        WHERE relationship.provenance STARTS WITH $provenance_prefix
        RETURN type(relationship) AS relation_type,count(*) AS total
        ORDER BY relation_type
        """,
        {"provenance_prefix": "researchkg.claim_graph."},
    )
    report["neo4j_relation_types"] = {
        str(row["relation_type"]): int(row["total"]) for row in counts
    }
    if sum(report["neo4j_relation_types"].values()) != report["edges"]:
        raise RuntimeError("Neo4j claim edge count does not match SQLite materialization")
    return report
