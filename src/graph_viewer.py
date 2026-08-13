from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import RLock
from typing import Any
from urllib.parse import parse_qs, urlsplit

from claim_relations import get_argument_graph, get_claim_assessment
from citation_lineage import audit_citation_lineage, trace_citation_lineage
from citation_pagerank import citation_pagerank_status as build_citation_pagerank_status
from citation_pipeline import (
    citation_pipeline_status as build_citation_pipeline_status,
    infer_project_references_path,
)
from dimension_enrichment import dimension_enrichment_status
from entity_resolution import (
    entity_resolution_annotations,
    entity_resolution_cluster_detail,
    entity_resolution_status,
)
from graph_citation_walk import graph_citation_walk
from hybrid_retrieval import hybrid_related_papers
from graph_viewer_ui import GRAPH_VIEWER_HTML
from literature_review_agent import generate_literature_review
from llm_client import LLMConfig, OpenAICompatibleJSONClient
from neo4j_http import Neo4jHTTPClient
from opinion_trace_agent import trace_opinion as run_opinion_trace
from qa_agent import ResearchKGQAAgent
from semantic_index import SemanticPaperIndex, semantic_index_status


TYPE_LABELS = {
    "paper": "论文",
    "claim": "论点",
    "author": "作者",
    "institution": "机构",
    "venue": "期刊",
    "topic": "主题",
    "referenced_work": "参考文献",
    "research_field": "研究领域",
    "method": "研究方法",
    "research_school": "研究流派",
    "industry": "行业",
    "academic_lineage": "学术传承",
    "innovation_type": "创新类型",
}


def _read_only_connection(
    db_path: Path,
    *,
    check_same_thread: bool = True,
) -> sqlite3.Connection:
    connection = sqlite3.connect(
        f"{db_path.resolve().as_uri()}?mode=ro",
        uri=True,
        check_same_thread=check_same_thread,
    )
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _bounded_int(value: str | None, default: int, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value) if value is not None else default
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, parsed))


def _bounded_float(
    value: str | None, default: float, minimum: float, maximum: float
) -> float:
    try:
        parsed = float(value) if value is not None else default
    except (TypeError, ValueError):
        parsed = default
    return max(minimum, min(maximum, parsed))


def _escaped_like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


class GraphViewerData:
    def __init__(
        self,
        db_path: str | Path,
        *,
        neo4j_client: Neo4jHTTPClient | None = None,
        semantic_model_path: str | Path | None = None,
        semantic_index: SemanticPaperIndex | None = None,
        qa_llm_client: OpenAICompatibleJSONClient | None = None,
    ) -> None:
        self.db_path = Path(db_path).resolve()
        if not self.db_path.is_file():
            raise FileNotFoundError(f"Graph database not found: {self.db_path}")
        self._lock = RLock()
        self.neo4j_client = neo4j_client
        if semantic_index is not None and semantic_model_path is not None:
            raise ValueError("Provide semantic_index or semantic_model_path, not both")
        self.semantic_index = semantic_index
        if self.semantic_index is None and semantic_model_path is not None:
            self.semantic_index = SemanticPaperIndex(
                self.db_path, model_path=semantic_model_path
            )
        self.qa_llm_client = qa_llm_client
        self._connection: sqlite3.Connection | None = _read_only_connection(
            self.db_path,
            check_same_thread=False,
        )
        try:
            tables = {
                row[0]
                for row in self._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            if not {"nodes", "edges"} <= tables:
                raise ValueError("Graph database must contain nodes and edges tables")
        except Exception:
            self._connection.close()
            self._connection = None
            raise

    @contextmanager
    def _database(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            if self._connection is None:
                raise RuntimeError("Graph viewer database is closed")
            yield self._connection

    def close(self) -> None:
        with self._lock:
            if self._connection is not None:
                self._connection.close()
                self._connection = None

    def health(self) -> dict[str, Any]:
        with self._database() as connection:
            return {
                "status": "ok",
                "read_only": True,
                "nodes": connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0],
                "edges": connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0],
            }

    def stats(self) -> dict[str, Any]:
        with self._database() as connection:
            node_counts = {
                row["node_type"]: row["total"]
                for row in connection.execute(
                    "SELECT node_type, COUNT(*) AS total FROM nodes GROUP BY node_type ORDER BY node_type"
                )
            }
            relation_counts = {
                row["relation_type"]: row["total"]
                for row in connection.execute(
                    """
                    SELECT relation_type, COUNT(*) AS total
                    FROM edges GROUP BY relation_type ORDER BY relation_type
                    """
                )
            }
            fts_rows = 0
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name = 'paper_fts'"
            ).fetchone():
                fts_rows = connection.execute("SELECT COUNT(*) FROM paper_fts").fetchone()[0]
            derived_counts = {}
            for table_name in (
                "claim_mentions",
                "paper_relation_scores",
                "claim_relation_scores",
                "paper_content_audit",
                "paper_relation_exclusions",
            ):
                if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (table_name,),
                ).fetchone():
                    derived_counts[table_name] = connection.execute(
                        f"SELECT COUNT(*) FROM {table_name}"
                    ).fetchone()[0]
            latest_relation_run = None
            if connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='claim_relation_runs'"
            ).fetchone():
                run_columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(claim_relation_runs)")
                }
                model_hash = (
                    "model_artifact_sha256" if "model_artifact_sha256" in run_columns else "''"
                )
                snapshot_hash = (
                    "claim_snapshot_sha256" if "claim_snapshot_sha256" in run_columns else "''"
                )
                latest = connection.execute(
                    f"""
                    SELECT run_id, status, model_name, model_revision, formula_version,
                           {model_hash} AS model_artifact_sha256,
                           {snapshot_hash} AS claim_snapshot_sha256,
                           paper_pairs_scored, claim_pairs_scored, started_at, finished_at
                    FROM claim_relation_runs
                    ORDER BY started_at DESC LIMIT 1
                    """
                ).fetchone()
                latest_relation_run = dict(latest) if latest else None
            return {
                "nodes": sum(node_counts.values()),
                "edges": sum(relation_counts.values()),
                "node_counts": node_counts,
                "relation_counts": relation_counts,
                "paper_fts_rows": fts_rows,
                "derived_counts": derived_counts,
                "latest_relation_run": latest_relation_run,
                "semantic_index": semantic_index_status(
                    self.db_path, connection=connection
                ),
                "entity_resolution": entity_resolution_status(
                    self.db_path, limit=3
                ),
                "dimension_enrichment": dimension_enrichment_status(self.db_path),
                "read_only": True,
            }

    def neo4j_status(self) -> dict[str, Any]:
        if self.neo4j_client is None:
            return {"status": "not_configured", "available": False}
        totals = self.neo4j_client.rows(
            "MATCH (node) WITH count(node) AS nodes "
            "MATCH ()-[relationship]->() "
            "RETURN nodes, count(relationship) AS relationships"
        )[0]
        component = self.neo4j_client.rows(
            "CALL dbms.components() YIELD name, versions, edition "
            "RETURN name, versions[0] AS version, edition LIMIT 1"
        )[0]
        indexes = self.neo4j_client.rows(
            "SHOW INDEXES YIELD name, state RETURN name, state ORDER BY name"
        )
        try:
            resolution = self.neo4j_client.rows(
                "MATCH (node:Entity) WHERE node.node_type IN ['author','institution'] "
                "RETURN count(node.canonical_id) AS annotated_nodes, "
                "sum(CASE WHEN node.entity_resolution_role='alias' THEN 1 ELSE 0 END) AS aliases"
            )[0]
        except Exception:
            # Base graph health must remain available before the optional identity
            # metadata has been deployed to Neo4j.
            resolution = {"annotated_nodes": 0, "aliases": 0}
        sqlite_health = self.health()
        nodes = int(totals["nodes"])
        relationships = int(totals["relationships"])
        in_sync = nodes == sqlite_health["nodes"] and relationships == sqlite_health["edges"]
        return {
            "status": "ok" if in_sync and all(row["state"] == "ONLINE" for row in indexes) else "mismatch",
            "available": True,
            "in_sync": in_sync,
            "nodes": nodes,
            "relationships": relationships,
            "version": component["version"],
            "edition": component["edition"],
            "indexes_online": sum(row["state"] == "ONLINE" for row in indexes),
            "indexes_total": len(indexes),
            "entity_resolution": {
                "annotated_nodes": int(resolution.get("annotated_nodes") or 0),
                "aliases": int(resolution.get("aliases") or 0),
            },
            "browser_url": "http://127.0.0.1:7474/browser/",
        }

    def citation_pipeline_status(self) -> dict[str, Any]:
        references_path = infer_project_references_path(self.db_path)
        if references_path is None:
            return {"available": False, "stage": "not_configured"}
        return {
            "available": references_path.is_file(),
            **build_citation_pipeline_status(self.db_path, references_path),
        }

    def citation_pagerank_status(self) -> dict[str, Any]:
        return build_citation_pagerank_status(self.db_path)

    def neo4j_search(self, query: str, node_type: str, limit: int) -> dict[str, Any]:
        if self.neo4j_client is None:
            raise RuntimeError("Neo4j is not configured for this viewer")
        query = query.strip()
        node_type = node_type.strip()
        rows = self.neo4j_client.rows(
            "MATCH (node:Entity) "
            "WHERE ($query = '' OR toLower(node.label) CONTAINS toLower($query) OR node.node_id = $query) "
            "AND ($node_type = '' OR node.node_type = $node_type) "
            "OPTIONAL MATCH (node)-[relationship]-() "
            "WITH node, count(relationship) AS degree "
            "RETURN node.node_id AS node_id, node.node_type AS node_type, "
            "node.label AS label, node.title AS title, node.year AS year, "
            "node.source AS source, node.source_url AS source_url, degree, "
            "coalesce(node.canonical_id,node.node_id) AS canonical_id, "
            "node.entity_resolution_role AS resolution_role, "
            "coalesce(node.entity_resolution_cluster_size,1) AS cluster_size "
            "ORDER BY CASE WHEN node.label = $query OR node.node_id = $query THEN 0 ELSE 1 END, "
            "degree DESC, node.label, node.node_id LIMIT $limit",
            {"query": query, "node_type": node_type, "limit": limit},
        )
        return {"query": query, "node_type": node_type, "source": "neo4j", "results": rows}

    def schema(self) -> dict[str, Any]:
        with self._database() as connection:
            node_rows = connection.execute(
                "SELECT node_type, COUNT(*) AS total FROM nodes GROUP BY node_type ORDER BY node_type"
            ).fetchall()
            edge_rows = connection.execute(
                """
                SELECT source.node_type AS source_type,
                       edge.relation_type,
                       target.node_type AS target_type,
                       COUNT(*) AS total
                FROM edges AS edge
                JOIN nodes AS source ON source.node_id = edge.source_id
                JOIN nodes AS target ON target.node_id = edge.target_id
                GROUP BY source.node_type, edge.relation_type, target.node_type
                ORDER BY total DESC, source_type, relation_type, target_type
                """
            ).fetchall()
        nodes = [
            {
                "node_id": f"schema:{row['node_type']}",
                "node_type": row["node_type"],
                "label": TYPE_LABELS.get(row["node_type"], row["node_type"]),
                "count": row["total"],
                "aggregate": True,
            }
            for row in node_rows
        ]
        edges = [
            {
                "edge_id": f"schema:{row['source_type']}:{row['relation_type']}:{row['target_type']}",
                "source_id": f"schema:{row['source_type']}",
                "target_id": f"schema:{row['target_type']}",
                "relation_type": row["relation_type"],
                "count": row["total"],
                "aggregate": True,
            }
            for row in edge_rows
        ]
        return {"nodes": nodes, "edges": edges}

    def search(self, query: str, node_type: str, limit: int) -> dict[str, Any]:
        query = query.strip()
        node_type = node_type.strip()
        with self._database() as connection:
            rows = connection.execute(
                """
                WITH degrees AS (
                    SELECT node_id, SUM(total) AS degree
                    FROM (
                        SELECT source_id AS node_id, COUNT(*) AS total FROM edges GROUP BY source_id
                        UNION ALL
                        SELECT target_id AS node_id, COUNT(*) AS total FROM edges GROUP BY target_id
                    )
                    GROUP BY node_id
                )
                SELECT node.node_id, node.node_type, node.label, node.title, node.year,
                       node.source, node.source_url, COALESCE(degrees.degree, 0) AS degree
                FROM nodes AS node
                LEFT JOIN degrees ON degrees.node_id = node.node_id
                WHERE (? = '' OR node.label LIKE ? ESCAPE '\\' OR node.node_id = ?)
                  AND (? = '' OR node.node_type = ?)
                ORDER BY CASE WHEN node.label = ? OR node.node_id = ? THEN 0 ELSE 1 END,
                         degree DESC, node.label, node.node_id
                LIMIT ?
                """,
                (
                    query,
                    _escaped_like(query),
                    query,
                    node_type,
                    node_type,
                    query,
                    query,
                    limit,
                ),
            ).fetchall()
            raw_results = [dict(row) for row in rows]
            annotations = entity_resolution_annotations(
                connection, [str(row["node_id"]) for row in raw_results]
            )
            resolved_results: dict[str, dict[str, Any]] = {}
            for raw in raw_results:
                raw_id = str(raw["node_id"])
                annotation = annotations.get(raw_id, {})
                canonical_id = str(annotation.get("canonical_id") or raw_id)
                record = dict(raw)
                record.update(annotation)
                record["raw_node_id"] = raw_id
                if canonical_id != raw_id:
                    record["matched_label"] = record["label"]
                    record["node_id"] = canonical_id
                    record["label"] = annotation.get("canonical_label") or record["label"]
                existing = resolved_results.get(canonical_id)
                if existing is None:
                    record["matched_record_ids"] = [raw_id]
                    resolved_results[canonical_id] = record
                else:
                    existing["matched_record_ids"].append(raw_id)
                    existing["degree"] = max(
                        int(existing.get("degree") or 0), int(record.get("degree") or 0)
                    )
            return {
                "query": query,
                "node_type": node_type,
                "results": list(resolved_results.values()),
                "identity_view": "canonical_read_through",
            }

    def _resolved_entity_neighborhood(
        self,
        connection: sqlite3.Connection,
        *,
        selected_id: str,
        canonical_id: str,
        limit: int,
    ) -> dict[str, Any]:
        resolution = entity_resolution_cluster_detail(
            self.db_path, selected_id, member_limit=500, connection=connection
        )
        member_ids = [str(row["node_id"]) for row in resolution["members"]]
        placeholders = ",".join("?" for _ in member_ids)
        center = connection.execute(
            """
            SELECT node_id,node_type,label,title,year,source,source_url,properties_json
            FROM nodes WHERE node_id=?
            """,
            (canonical_id,),
        ).fetchone()
        if center is None:
            raise KeyError(f"Canonical node not found: {canonical_id}")
        raw_total_degree = int(
            connection.execute(
                f"""
                SELECT COUNT(*) FROM edges
                WHERE source_id IN ({placeholders}) OR target_id IN ({placeholders})
                """,
                (*member_ids, *member_ids),
            ).fetchone()[0]
        )
        edge_rows = connection.execute(
            f"""
            SELECT edge.edge_id,edge.source_id,edge.target_id,edge.relation_type,
                   edge.confidence,edge.evidence_json,edge.properties_json,
                   source.node_type AS source_type,source.label AS source_label,
                   source.title AS source_title,source.year AS source_year,
                   source.source AS source_source,source.source_url AS source_source_url,
                   target.node_type AS target_type,target.label AS target_label,
                   target.title AS target_title,target.year AS target_year,
                   target.source AS target_source,target.source_url AS target_source_url
            FROM edges AS edge
            JOIN nodes AS source ON source.node_id=edge.source_id
            JOIN nodes AS target ON target.node_id=edge.target_id
            WHERE edge.source_id IN ({placeholders}) OR edge.target_id IN ({placeholders})
            ORDER BY edge.relation_type,source.label,target.label,edge.edge_id
            LIMIT ?
            """,
            (*member_ids, *member_ids, limit),
        ).fetchall()
        endpoint_ids = {canonical_id}
        for row in edge_rows:
            endpoint_ids.add(str(row["source_id"]))
            endpoint_ids.add(str(row["target_id"]))
        annotations = entity_resolution_annotations(connection, endpoint_ids)
        center_record = dict(center)
        try:
            center_record["properties"] = json.loads(
                center_record.pop("properties_json") or "{}"
            )
        except (TypeError, json.JSONDecodeError):
            center_record["properties"] = {}
        center_record.update(annotations.get(canonical_id, {}))
        center_record["selected_raw_id"] = selected_id
        nodes: dict[str, dict[str, Any]] = {canonical_id: center_record}
        grouped_edges: dict[tuple[str, str, str], dict[str, Any]] = {}

        def add_endpoint(row: sqlite3.Row, side: str, resolved_id: str) -> None:
            if resolved_id in nodes:
                return
            raw_id = str(row[f"{side}_id"])
            annotation = annotations.get(raw_id, {})
            nodes[resolved_id] = {
                "node_id": resolved_id,
                "node_type": row[f"{side}_type"],
                "label": annotation.get("canonical_label") or row[f"{side}_label"],
                "title": row[f"{side}_title"],
                "year": row[f"{side}_year"],
                "source": row[f"{side}_source"],
                "source_url": row[f"{side}_source_url"],
                "raw_node_id": raw_id,
                **annotation,
            }

        for row in edge_rows:
            raw_source_id = str(row["source_id"])
            raw_target_id = str(row["target_id"])
            source_id = str(
                annotations.get(raw_source_id, {}).get("canonical_id") or raw_source_id
            )
            target_id = str(
                annotations.get(raw_target_id, {}).get("canonical_id") or raw_target_id
            )
            if source_id == target_id:
                continue
            add_endpoint(row, "source", source_id)
            add_endpoint(row, "target", target_id)
            key = (source_id, target_id, str(row["relation_type"]))
            existing = grouped_edges.get(key)
            if existing is not None:
                existing["evidence_count"] += 1
                existing["raw_edge_ids"].append(str(row["edge_id"]))
                existing["confidence"] = max(
                    float(existing["confidence"]), float(row["confidence"])
                )
                continue
            edge_record = {
                "edge_id": "resolved:" + str(row["edge_id"]),
                "source_id": source_id,
                "target_id": target_id,
                "relation_type": row["relation_type"],
                "confidence": row["confidence"],
                "evidence_count": 1,
                "raw_edge_ids": [str(row["edge_id"])],
            }
            for source_key, target_key in (
                ("evidence_json", "evidence"),
                ("properties_json", "properties"),
            ):
                try:
                    edge_record[target_key] = json.loads(row[source_key] or "{}")
                except (TypeError, json.JSONDecodeError):
                    edge_record[target_key] = {}
            grouped_edges[key] = edge_record
        edges = list(grouped_edges.values())
        relation_counts: Counter[tuple[str, str]] = Counter()
        for edge in edges:
            if edge["source_id"] == canonical_id:
                relation_counts[(str(edge["relation_type"]), "out")] += 1
            if edge["target_id"] == canonical_id:
                relation_counts[(str(edge["relation_type"]), "in")] += 1
        relation_summary = [
            {"relation_type": relation, "direction": direction, "total": total}
            for (relation, direction), total in sorted(
                relation_counts.items(), key=lambda item: (-item[1], item[0])
            )
        ]
        return {
            "center": center_record,
            "nodes": list(nodes.values()),
            "edges": edges,
            "relation_summary": relation_summary,
            "raw_relation_summary": resolution["raw_relation_summary"],
            "citation_evidence": [],
            "resolution": resolution,
            "total_degree": len(edges),
            "raw_total_degree": raw_total_degree,
            "returned_edges": len(edges),
            "truncated": len(edge_rows) < raw_total_degree,
            "identity_view": "canonical_read_through",
        }

    def neighborhood(self, node_id: str, limit: int) -> dict[str, Any]:
        with self._database() as connection:
            requested_annotation = entity_resolution_annotations(
                connection, [node_id]
            ).get(node_id)
            if requested_annotation and requested_annotation["cluster_size"] > 1:
                return self._resolved_entity_neighborhood(
                    connection,
                    selected_id=node_id,
                    canonical_id=str(requested_annotation["canonical_id"]),
                    limit=limit,
                )
            center = connection.execute(
                """
                SELECT node_id, node_type, label, title, year, source, source_url, properties_json
                FROM nodes WHERE node_id = ?
                """,
                (node_id,),
            ).fetchone()
            if center is None:
                raise KeyError(f"Node not found: {node_id}")
            relation_summary = connection.execute(
                """
                SELECT relation_type, direction, COUNT(*) AS total
                FROM (
                    SELECT relation_type, 'out' AS direction FROM edges WHERE source_id = ?
                    UNION ALL
                    SELECT relation_type, 'in' AS direction FROM edges WHERE target_id = ?
                )
                GROUP BY relation_type, direction
                ORDER BY total DESC, relation_type, direction
                """,
                (node_id, node_id),
            ).fetchall()
            edge_rows = connection.execute(
                """
                WITH candidates AS (
                    SELECT edge.edge_id, edge.source_id, edge.target_id, edge.relation_type,
                           edge.confidence, edge.evidence_json, edge.properties_json,
                           'out' AS direction,
                           other.node_id AS other_id, other.node_type AS other_type,
                           other.label AS other_label, other.title AS other_title,
                           other.year AS other_year, other.source AS other_source,
                           other.source_url AS other_source_url
                    FROM edges AS edge
                    JOIN nodes AS other ON other.node_id = edge.target_id
                    WHERE edge.source_id = ?
                    UNION ALL
                    SELECT edge.edge_id, edge.source_id, edge.target_id, edge.relation_type,
                           edge.confidence, edge.evidence_json, edge.properties_json,
                           'in' AS direction,
                           other.node_id AS other_id, other.node_type AS other_type,
                           other.label AS other_label, other.title AS other_title,
                           other.year AS other_year, other.source AS other_source,
                           other.source_url AS other_source_url
                    FROM edges AS edge
                    JOIN nodes AS other ON other.node_id = edge.source_id
                    WHERE edge.target_id = ?
                ), ranked AS (
                    SELECT *, ROW_NUMBER() OVER (
                        PARTITION BY relation_type, direction
                        ORDER BY other_label, other_id, edge_id
                    ) AS group_rank
                    FROM candidates
                )
                SELECT * FROM ranked
                ORDER BY group_rank, relation_type, direction, other_label, other_id
                LIMIT ?
                """,
                (node_id, node_id, limit),
            ).fetchall()
            citation_rows = connection.execute(
                """
                SELECT edge.edge_id, edge.source_id, edge.target_id, edge.relation_type,
                       edge.confidence,
                       edge.evidence_json, edge.properties_json,
                       source.label AS source_label, source.year AS source_year,
                       target.label AS target_label, target.year AS target_year
                FROM edges AS edge
                JOIN nodes AS source ON source.node_id = edge.source_id
                JOIN nodes AS target ON target.node_id = edge.target_id
                WHERE edge.relation_type IN ('CITES','REFERENCES_WORK')
                  AND (edge.source_id=? OR edge.target_id=?)
                ORDER BY edge.source_id, edge.target_id, edge.edge_id
                LIMIT 20
                """,
                (node_id, node_id),
            ).fetchall()
            node_annotations = entity_resolution_annotations(
                connection,
                [node_id, *(str(row["other_id"]) for row in edge_rows)],
            )
            resolution = (
                entity_resolution_cluster_detail(
                    self.db_path, node_id, connection=connection
                )
                if str(center["node_type"]) in {"author", "institution"}
                else None
            )

        center_record = dict(center)
        try:
            center_record["properties"] = json.loads(center_record.pop("properties_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            center_record["properties"] = {}
        center_record.update(node_annotations.get(node_id, {}))
        nodes: dict[str, dict[str, Any]] = {node_id: center_record}
        edges = []
        for row in edge_rows:
            nodes[row["other_id"]] = {
                "node_id": row["other_id"],
                "node_type": row["other_type"],
                "label": row["other_label"],
                "title": row["other_title"],
                "year": row["other_year"],
                "source": row["other_source"],
                "source_url": row["other_source_url"],
                **node_annotations.get(str(row["other_id"]), {}),
            }
            edge_record = {
                "edge_id": row["edge_id"],
                "source_id": row["source_id"],
                "target_id": row["target_id"],
                "relation_type": row["relation_type"],
                "confidence": row["confidence"],
            }
            for source_key, target_key in (
                ("evidence_json", "evidence"),
                ("properties_json", "properties"),
            ):
                try:
                    edge_record[target_key] = json.loads(row[source_key] or "{}")
                except (TypeError, json.JSONDecodeError):
                    edge_record[target_key] = {}
            edges.append(edge_record)
        citation_evidence = []
        for row in citation_rows:
            try:
                evidence = json.loads(row["evidence_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                evidence = {}
            try:
                properties = json.loads(row["properties_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                properties = {}
            citation_evidence.append(
                {
                    "edge_id": row["edge_id"],
                    "relation_type": row["relation_type"],
                    "direction": "out" if row["source_id"] == node_id else "in",
                    "source": {
                        "node_id": row["source_id"],
                        "label": row["source_label"],
                        "year": row["source_year"],
                    },
                    "target": {
                        "node_id": row["target_id"],
                        "label": row["target_label"],
                        "year": row["target_year"],
                    },
                    "confidence": row["confidence"],
                    "evidence": evidence,
                    "properties": properties,
                }
            )
        total_degree = sum(row["total"] for row in relation_summary)
        return {
            "center": center_record,
            "nodes": list(nodes.values()),
            "edges": edges,
            "relation_summary": [dict(row) for row in relation_summary],
            "citation_evidence": citation_evidence,
            "resolution": resolution,
            "total_degree": total_degree,
            "returned_edges": len(edges),
            "truncated": len(edges) < total_degree,
            "identity_view": "canonical_read_through",
        }

    def related(self, paper_id: str, limit: int, include_text: bool) -> dict[str, Any]:
        with self._database() as connection:
            results = hybrid_related_papers(
                self.db_path,
                paper_id,
                limit,
                include_text=include_text,
                connection=connection,
                semantic_index=self.semantic_index,
            )
        return {"paper_id": paper_id, "matches": len(results), "results": results}

    def graph_citation_walk(
        self,
        *,
        query: str,
        paper_id: str,
        seed_limit: int,
        graph_limit: int,
        citation_branching: int,
        direction: str,
        include_text: bool,
    ) -> dict[str, Any]:
        with self._database() as connection:
            return graph_citation_walk(
                self.db_path,
                query=query,
                paper_id=paper_id,
                seed_limit=seed_limit,
                graph_limit=graph_limit,
                citation_branching=citation_branching,
                direction=direction,
                include_text=include_text,
                connection=connection,
                semantic_index=self.semantic_index,
            )

    def qa(
        self,
        question: str,
        *,
        node_id: str,
        limit: int,
        force_walk: bool = False,
    ) -> dict[str, Any]:
        with self._database() as connection:
            agent = ResearchKGQAAgent(
                str(self.db_path),
                connection,
                semantic_index=self.semantic_index,
                llm_client=self.qa_llm_client,
            )
            return agent.answer(
                question,
                node_id=node_id,
                limit=limit,
                force_walk=force_walk,
            )

    def semantic_search(self, query: str, limit: int) -> dict[str, Any]:
        if self.semantic_index is None:
            raise RuntimeError("Semantic retrieval is not configured")
        with self._database() as connection:
            results = self.semantic_index.search_query(
                query, limit=limit, connection=connection
            )
        return {
            "query": query,
            "matches": len(results),
            "results": results,
            "assertion_boundary": "retrieval_evidence_not_lineage",
        }

    def resolution_status(self, limit: int) -> dict[str, Any]:
        return entity_resolution_status(self.db_path, limit=limit)

    def resolution_cluster(self, entity_id: str) -> dict[str, Any]:
        with self._database() as connection:
            return entity_resolution_cluster_detail(
                self.db_path, entity_id, connection=connection
            )

    def claim_relations(self, paper_id: str, limit: int) -> dict[str, Any]:
        with self._database() as connection:
            return get_claim_assessment(connection, paper_id, limit=limit)

    def argument_graph(self, paper_id: str, limit: int) -> dict[str, Any]:
        with self._database() as connection:
            return get_argument_graph(connection, paper_id, limit=limit)

    def opinion_trace(
        self,
        *,
        query: str,
        paper_id: str,
        depth: int,
        branching: int,
        max_nodes: int,
        max_context_chars: int = 24000,
        min_path_score: float = 0.05,
    ) -> dict[str, Any]:
        with self._database() as connection:
            return run_opinion_trace(
                self.db_path,
                query=query or None,
                paper_id=paper_id or None,
                depth=depth,
                branching=branching,
                max_nodes=max_nodes,
                max_context_chars=max_context_chars,
                min_path_score=min_path_score,
                connection=connection,
                semantic_index=self.semantic_index,
            )

    def citation_lineage(
        self,
        paper_id: str,
        *,
        direction: str,
        depth: int,
        branching: int,
        max_nodes: int,
    ) -> dict[str, Any]:
        with self._database() as connection:
            return trace_citation_lineage(
                self.db_path,
                paper_id,
                direction=direction,
                depth=depth,
                branching=branching,
                max_nodes=max_nodes,
                connection=connection,
            )

    def opinion_review(
        self,
        *,
        query: str,
        paper_id: str,
        depth: int,
        branching: int,
        max_nodes: int,
        max_context_chars: int = 24000,
        min_path_score: float = 0.05,
    ) -> dict[str, Any]:
        trace = self.opinion_trace(
            query=query,
            paper_id=paper_id,
            depth=depth,
            branching=branching,
            max_nodes=max_nodes,
            max_context_chars=max_context_chars,
            min_path_score=min_path_score,
        )
        return generate_literature_review(
            self.db_path,
            query=query or None,
            paper_id=paper_id or None,
            semantic_index=self.semantic_index,
            trace_report=trace,
        )

    def citation_lineage_audit(self, top_limit: int) -> dict[str, Any]:
        with self._database() as connection:
            return audit_citation_lineage(
                self.db_path,
                top_limit=top_limit,
                connection=connection,
            )


class GraphViewerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], data: GraphViewerData) -> None:
        self.graph_data = data
        super().__init__(server_address, GraphViewerHandler)

    def server_close(self) -> None:
        try:
            super().server_close()
        finally:
            self.graph_data.close()


class GraphViewerHandler(BaseHTTPRequestHandler):
    server: GraphViewerHTTPServer

    def log_message(self, format_string: str, *args: Any) -> None:
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:",
        )
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, payload: dict[str, Any], status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        try:
            if parsed.path in {"/", "/index.html"}:
                self._send(
                    HTTPStatus.OK,
                    GRAPH_VIEWER_HTML.encode("utf-8"),
                    "text/html; charset=utf-8",
                )
                return
            if parsed.path == "/api/health":
                self._json(self.server.graph_data.health())
                return
            if parsed.path == "/api/stats":
                self._json(self.server.graph_data.stats())
                return
            if parsed.path == "/api/neo4j/status":
                self._json(self.server.graph_data.neo4j_status())
                return
            if parsed.path == "/api/citation-pipeline/status":
                self._json(self.server.graph_data.citation_pipeline_status())
                return
            if parsed.path == "/api/citation-pagerank/status":
                self._json(self.server.graph_data.citation_pagerank_status())
                return
            if parsed.path == "/api/neo4j/search":
                self._json(
                    self.server.graph_data.neo4j_search(
                        query.get("q", [""])[0],
                        query.get("type", [""])[0],
                        _bounded_int(query.get("limit", [None])[0], 20, 1, 100),
                    )
                )
                return
            if parsed.path == "/api/schema":
                self._json(self.server.graph_data.schema())
                return
            if parsed.path == "/api/search":
                self._json(
                    self.server.graph_data.search(
                        query.get("q", [""])[0],
                        query.get("type", [""])[0],
                        _bounded_int(query.get("limit", [None])[0], 20, 1, 100),
                    )
                )
                return
            if parsed.path == "/api/semantic-search":
                self._json(
                    self.server.graph_data.semantic_search(
                        query.get("q", [""])[0].strip(),
                        _bounded_int(query.get("limit", [None])[0], 20, 1, 100),
                    )
                )
                return
            if parsed.path == "/api/entity-resolution/status":
                self._json(
                    self.server.graph_data.resolution_status(
                        _bounded_int(query.get("limit", [None])[0], 20, 1, 100)
                    )
                )
                return
            if parsed.path == "/api/entity-resolution/cluster":
                entity_id = query.get("entity_id", [""])[0].strip()
                if not entity_id:
                    raise ValueError("Missing entity_id")
                self._json(self.server.graph_data.resolution_cluster(entity_id))
                return
            if parsed.path == "/api/neighborhood":
                node_id = query.get("id", [""])[0].strip()
                if not node_id:
                    raise ValueError("Missing node id")
                self._json(
                    self.server.graph_data.neighborhood(
                        node_id,
                        _bounded_int(query.get("limit", [None])[0], 80, 1, 150),
                    )
                )
                return
            if parsed.path == "/api/related":
                paper_id = query.get("paper_id", [""])[0].strip()
                if not paper_id:
                    raise ValueError("Missing paper_id")
                include_text = query.get("text", ["1"])[0] not in {"0", "false", "no"}
                self._json(
                    self.server.graph_data.related(
                        paper_id,
                        _bounded_int(query.get("limit", [None])[0], 10, 1, 30),
                        include_text,
                    )
                )
                return
            if parsed.path == "/api/graph-citation-walk":
                include_text = query.get("text", ["1"])[0] not in {"0", "false", "no"}
                self._json(
                    self.server.graph_data.graph_citation_walk(
                        query=query.get("q", [""])[0].strip(),
                        paper_id=query.get("paper_id", [""])[0].strip(),
                        seed_limit=_bounded_int(query.get("seed_limit", [None])[0], 3, 1, 10),
                        graph_limit=_bounded_int(query.get("graph_limit", [None])[0], 6, 1, 30),
                        citation_branching=_bounded_int(
                            query.get("citation_branching", [None])[0], 4, 1, 20
                        ),
                        direction=query.get("direction", ["both"])[0].strip() or "both",
                        include_text=include_text,
                    )
                )
                return
            if parsed.path == "/api/qa":
                self._json(
                    self.server.graph_data.qa(
                        query.get("q", [""])[0].strip(),
                        node_id=query.get("node_id", [""])[0].strip(),
                        limit=_bounded_int(query.get("limit", [None])[0], 6, 1, 12),
                        force_walk=query.get("walk", ["0"])[0] in {"1", "true", "yes"},
                    )
                )
                return
            if parsed.path == "/api/claim-relations":
                paper_id = query.get("paper_id", [""])[0].strip()
                if not paper_id:
                    raise ValueError("Missing paper_id")
                self._json(
                    self.server.graph_data.claim_relations(
                        paper_id,
                        _bounded_int(query.get("limit", [None])[0], 12, 1, 30),
                    )
                )
                return
            if parsed.path == "/api/argument-graph":
                paper_id = query.get("paper_id", [""])[0].strip()
                if not paper_id:
                    raise ValueError("Missing paper_id")
                self._json(
                    self.server.graph_data.argument_graph(
                        paper_id,
                        _bounded_int(query.get("limit", [None])[0], 12, 1, 30),
                    )
                )
                return
            if parsed.path == "/api/opinion-trace":
                self._json(
                    self.server.graph_data.opinion_trace(
                        query=query.get("q", [""])[0].strip(),
                        paper_id=query.get("paper_id", [""])[0].strip(),
                        depth=_bounded_int(query.get("depth", [None])[0], 2, 1, 3),
                        branching=_bounded_int(query.get("branching", [None])[0], 4, 1, 8),
                        max_nodes=_bounded_int(query.get("max_nodes", [None])[0], 25, 2, 50),
                        max_context_chars=_bounded_int(
                            query.get("max_context_chars", [None])[0], 24000, 2000, 100000
                        ),
                        min_path_score=_bounded_float(
                            query.get("min_path_score", [None])[0], 0.05, 0.0, 1.0
                        ),
                    )
                )
                return
            if parsed.path == "/api/opinion-review":
                self._json(
                    self.server.graph_data.opinion_review(
                        query=query.get("q", [""])[0].strip(),
                        paper_id=query.get("paper_id", [""])[0].strip(),
                        depth=_bounded_int(query.get("depth", [None])[0], 2, 1, 3),
                        branching=_bounded_int(query.get("branching", [None])[0], 4, 1, 8),
                        max_nodes=_bounded_int(query.get("max_nodes", [None])[0], 25, 2, 50),
                        max_context_chars=_bounded_int(
                            query.get("max_context_chars", [None])[0], 24000, 2000, 100000
                        ),
                        min_path_score=_bounded_float(
                            query.get("min_path_score", [None])[0], 0.05, 0.0, 1.0
                        ),
                    )
                )
                return
            if parsed.path == "/api/citation-lineage":
                paper_id = query.get("paper_id", [""])[0].strip()
                if not paper_id:
                    raise ValueError("Missing paper_id")
                self._json(
                    self.server.graph_data.citation_lineage(
                        paper_id,
                        direction=query.get("direction", ["both"])[0].strip() or "both",
                        depth=_bounded_int(query.get("depth", [None])[0], 2, 1, 3),
                        branching=_bounded_int(query.get("branching", [None])[0], 8, 1, 20),
                        max_nodes=_bounded_int(query.get("max_nodes", [None])[0], 80, 2, 200),
                    )
                )
                return
            if parsed.path == "/api/citation-lineage/audit":
                self._json(
                    self.server.graph_data.citation_lineage_audit(
                        _bounded_int(query.get("top_limit", [None])[0], 10, 1, 100)
                    )
                )
                return
            self._json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
        except KeyError as exc:
            self._json({"error": str(exc)}, HTTPStatus.NOT_FOUND)
        except ValueError as exc:
            self._json({"error": str(exc)}, HTTPStatus.BAD_REQUEST)
        except RuntimeError as exc:
            self._json({"error": str(exc)}, HTTPStatus.SERVICE_UNAVAILABLE)
        except sqlite3.Error:
            self._json({"error": "Database query failed"}, HTTPStatus.INTERNAL_SERVER_ERROR)


def create_graph_viewer_server(
    db_path: str | Path,
    host: str = "127.0.0.1",
    port: int = 8899,
    *,
    allow_remote: bool = False,
    neo4j_env_path: str | Path | None = None,
    neo4j_client: Neo4jHTTPClient | None = None,
    semantic_model_path: str | Path | None = None,
    llm_env_path: str | Path | None = None,
) -> GraphViewerHTTPServer:
    loopback_hosts = {"127.0.0.1", "::1", "localhost"}
    if host not in loopback_hosts and not allow_remote:
        raise ValueError("Non-loopback binding requires allow_remote=True")
    if not 0 <= port <= 65535:
        raise ValueError("Port must be between 0 and 65535")
    if neo4j_client is not None and neo4j_env_path is not None:
        raise ValueError("Provide neo4j_client or neo4j_env_path, not both")
    if neo4j_env_path is not None:
        neo4j_client = Neo4jHTTPClient.from_env_file(neo4j_env_path)
    qa_llm_client = _load_qa_llm_client(llm_env_path) if llm_env_path is not None else None
    return GraphViewerHTTPServer(
        (host, port),
        GraphViewerData(
            db_path,
            neo4j_client=neo4j_client,
            semantic_model_path=semantic_model_path,
            qa_llm_client=qa_llm_client,
        ),
    )


def serve_graph_viewer(
    db_path: str | Path,
    host: str = "127.0.0.1",
    port: int = 8899,
    *,
    allow_remote: bool = False,
    neo4j_env_path: str | Path | None = None,
    semantic_model_path: str | Path | None = None,
    llm_env_path: str | Path | None = None,
) -> None:
    server = create_graph_viewer_server(
        db_path,
        host,
        port,
        allow_remote=allow_remote,
        neo4j_env_path=neo4j_env_path,
        semantic_model_path=semantic_model_path,
        llm_env_path=llm_env_path,
    )
    actual_host, actual_port = server.server_address[:2]
    print(
        json.dumps(
            {
                "status": "ready",
                "url": f"http://{actual_host}:{actual_port}",
                "database": str(Path(db_path).resolve()),
                "read_only": True,
                "neo4j_configured": neo4j_env_path is not None,
                "semantic_retrieval": semantic_model_path is not None,
                "qa_llm_configured": llm_env_path is not None,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _load_qa_llm_client(env_path: str | Path) -> OpenAICompatibleJSONClient:
    values: dict[str, str] = {}
    for line in Path(env_path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        values[name.strip()] = value.strip().strip('"').strip("'")
    api_key = values.get("RESEARCHKG_LLM_API_KEY", "") or os.environ.get(
        "RESEARCHKG_LLM_API_KEY", ""
    )
    base_url = values.get("RESEARCHKG_LLM_BASE_URL", "") or os.environ.get(
        "RESEARCHKG_LLM_BASE_URL", ""
    )
    model = values.get("RESEARCHKG_LLM_MODEL", "") or os.environ.get(
        "RESEARCHKG_LLM_MODEL", ""
    )
    return OpenAICompatibleJSONClient(
        LLMConfig(
            model=model,
            base_url=base_url,
            api_key=api_key,
            api_key_env="RESEARCHKG_LLM_API_KEY",
            json_mode=values.get("RESEARCHKG_LLM_JSON_MODE", "prompt_only"),
            max_tokens=int(values.get("RESEARCHKG_LLM_MAX_TOKENS", "1200") or "1200"),
            timeout_seconds=int(values.get("RESEARCHKG_LLM_TIMEOUT_SECONDS", "60") or "60"),
        )
    )
