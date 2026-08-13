from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict, deque
from pathlib import Path
from typing import Any


LINEAGE_DIRECTIONS = {"ancestors", "descendants", "both"}


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _json_object(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    try:
        parsed = json.loads(value)
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _pagerank(
    connection: sqlite3.Connection, paper_id: str, *, available: bool
) -> dict[str, Any]:
    if not available:
        return {"citation_pagerank_score": None, "citation_pagerank_rank": None}
    row = connection.execute(
        "SELECT score, rank FROM citation_pagerank WHERE paper_id=?", (paper_id,)
    ).fetchone()
    return {
        "citation_pagerank_score": float(row["score"]) if row is not None else None,
        "citation_pagerank_rank": int(row["rank"]) if row is not None else None,
    }


def _paper(connection: sqlite3.Connection, paper_id: str) -> dict[str, Any]:
    row = connection.execute(
        """
        SELECT node_id, label, COALESCE(title, label) AS title, year,
               source, source_url, properties_json
        FROM nodes
        WHERE node_id=? AND node_type='paper'
        """,
        (paper_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"Paper not found: {paper_id}")
    record = dict(row)
    properties = _json_object(record.pop("properties_json", "{}"))
    record["abstract"] = str(properties.get("abstract") or "")
    return record


def _citation_rows(
    connection: sqlite3.Connection,
    paper_id: str,
    traversal: str,
    limit: int,
    *,
    pagerank_available: bool,
) -> list[sqlite3.Row]:
    if traversal == "ancestor":
        predicate = "edge.source_id=?"
        other = "edge.target_id"
    elif traversal == "descendant":
        predicate = "edge.target_id=?"
        other = "edge.source_id"
    else:
        raise ValueError(f"Unsupported traversal direction: {traversal}")
    pagerank_join = (
        "LEFT JOIN citation_pagerank AS pr ON pr.paper_id=other.node_id"
        if pagerank_available
        else ""
    )
    pagerank_select = (
        "pr.score AS other_pagerank_score, pr.rank AS other_pagerank_rank"
        if pagerank_available
        else "NULL AS other_pagerank_score, NULL AS other_pagerank_rank"
    )
    pagerank_order = "COALESCE(pr.score, 0.0) DESC," if pagerank_available else ""
    return connection.execute(
        f"""
        SELECT edge.edge_id, edge.source_id, edge.target_id, edge.confidence,
               edge.evidence_json, edge.properties_json,
               other.node_id AS other_id, other.label AS other_label,
               COALESCE(other.title, other.label) AS other_title,
               other.year AS other_year, other.source AS other_source,
               other.source_url AS other_source_url,
               other.properties_json AS other_properties_json,
               {pagerank_select}
        FROM edges AS edge
        JOIN nodes AS other ON other.node_id={other} AND other.node_type='paper'
        {pagerank_join}
        WHERE edge.relation_type='CITES' AND {predicate}
        ORDER BY edge.confidence DESC, {pagerank_order} other.year, other.node_id, edge.edge_id
        LIMIT ?
        """,
        (paper_id, limit),
    ).fetchall()


def _edge_payload(row: sqlite3.Row, traversal: str, depth: int) -> dict[str, Any]:
    evidence = _json_object(row["evidence_json"])
    properties = _json_object(row["properties_json"])
    matches = evidence.get("matches") if isinstance(evidence.get("matches"), list) else []
    raw_references = [
        str(match.get("raw_reference") or "")
        for match in matches
        if isinstance(match, dict) and match.get("raw_reference")
    ]
    return {
        "edge_id": row["edge_id"],
        "source_id": row["source_id"],
        "target_id": row["target_id"],
        "relation_type": "CITES",
        "traversal": traversal,
        "depth": depth,
        "confidence": float(row["confidence"] or 0.0),
        "resolution_method": properties.get("resolution_method"),
        "resolution_methods": properties.get("resolution_methods") or [],
        "reference_ordinals": properties.get("reference_ordinals") or [],
        "raw_references": raw_references,
        "provenance": evidence.get("provenance") or properties.get("provenance_version"),
        "walk_target_pagerank_score": (
            float(row["other_pagerank_score"])
            if row["other_pagerank_score"] is not None
            else None
        ),
        "walk_target_pagerank_rank": (
            int(row["other_pagerank_rank"])
            if row["other_pagerank_rank"] is not None
            else None
        ),
        "selection_policy": "citation_confidence_then_pagerank",
    }


def trace_citation_lineage(
    db_path: str | Path,
    paper_id: str,
    *,
    direction: str = "both",
    depth: int = 2,
    branching: int = 8,
    max_nodes: int = 80,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Trace only verified CITES edges, retaining direction and bibliography evidence."""
    if direction not in LINEAGE_DIRECTIONS:
        raise ValueError(f"direction must be one of {sorted(LINEAGE_DIRECTIONS)}")
    if depth not in {1, 2, 3}:
        raise ValueError("depth must be between 1 and 3")
    if not 1 <= branching <= 20:
        raise ValueError("branching must be between 1 and 20")
    if not 2 <= max_nodes <= 200:
        raise ValueError("max_nodes must be between 2 and 200")

    owns_connection = connection is None
    if connection is None:
        connection = _connect(db_path)
    try:
        pagerank_available = _table_exists(connection, "citation_pagerank")
        seed = _paper(connection, paper_id)
        seed.update(_pagerank(connection, paper_id, available=pagerank_available))
        nodes: dict[str, dict[str, Any]] = {
            paper_id: {
                **seed,
                "depth": 0,
                "lineage_role": "seed",
                "parent_id": None,
            }
        }
        seed_branch = "both" if direction == "both" else (
            "ancestor" if direction == "ancestors" else "descendant"
        )
        queue: deque[tuple[str, int, str]] = deque([(paper_id, 0, seed_branch)])
        expanded: set[tuple[str, str]] = set()
        edges: dict[str, dict[str, Any]] = {}
        truncated = False
        while queue:
            current_id, current_depth, branch = queue.popleft()
            expansion_key = (current_id, branch)
            if expansion_key in expanded or current_depth >= depth:
                continue
            expanded.add(expansion_key)
            traversals = ["ancestor", "descendant"] if branch == "both" else [branch]
            for traversal in traversals:
                rows = _citation_rows(
                    connection,
                    current_id,
                    traversal,
                    branching + 1,
                    pagerank_available=pagerank_available,
                )
                if len(rows) > branching:
                    truncated = True
                for row in rows[:branching]:
                    other_id = row["other_id"]
                    if other_id not in nodes:
                        if len(nodes) >= max_nodes:
                            truncated = True
                            continue
                        other_properties = _json_object(row["other_properties_json"])
                        nodes[other_id] = {
                            "node_id": other_id,
                            "label": row["other_label"],
                            "title": row["other_title"],
                            "year": row["other_year"],
                            "source": row["other_source"],
                            "source_url": row["other_source_url"],
                            "abstract": str(other_properties.get("abstract") or ""),
                            "depth": current_depth + 1,
                            "lineage_role": traversal,
                            "parent_id": current_id,
                            "citation_pagerank_score": (
                                float(row["other_pagerank_score"])
                                if row["other_pagerank_score"] is not None
                                else None
                            ),
                            "citation_pagerank_rank": (
                                int(row["other_pagerank_rank"])
                                if row["other_pagerank_rank"] is not None
                                else None
                            ),
                        }
                        queue.append((other_id, current_depth + 1, traversal))
                    elif nodes[other_id]["lineage_role"] not in {"seed", traversal}:
                        nodes[other_id]["lineage_role"] = "mixed"
                        queue.append((other_id, current_depth + 1, traversal))
                    if row["source_id"] in nodes and row["target_id"] in nodes:
                        edges.setdefault(
                            row["edge_id"],
                            _edge_payload(row, traversal, current_depth + 1),
                        )

        node_rows = sorted(
            nodes.values(),
            key=lambda row: (
                row["depth"],
                row.get("year") is None,
                row.get("year") or 9999,
                row["node_id"],
            ),
        )
        edge_rows = sorted(
            edges.values(),
            key=lambda row: (row["depth"], row["source_id"], row["target_id"]),
        )
        role_counts = Counter(row["lineage_role"] for row in node_rows)
        return {
            "schema_version": "researchkg.citation_lineage.v2",
            "seed": seed,
            "parameters": {
                "direction": direction,
                "depth": depth,
                "branching": branching,
                "max_nodes": max_nodes,
                "selection_policy": (
                    "citation_confidence_then_pagerank"
                    if pagerank_available
                    else "citation_confidence"
                ),
            },
            "summary": {
                "nodes": len(node_rows),
                "edges": len(edge_rows),
                "ancestors": role_counts["ancestor"],
                "descendants": role_counts["descendant"],
                "mixed": role_counts["mixed"],
                "max_depth_reached": max(row["depth"] for row in node_rows),
                "truncated": truncated,
            },
            "nodes": node_rows,
            "edges": edge_rows,
            "boundaries": [
                "Every displayed edge is an explicit audited CITES relation.",
                "A citation does not by itself prove support, contradiction, or intellectual inheritance.",
                "Branching and node limits can truncate dense neighborhoods; inspect summary.truncated.",
                "PageRank prioritizes traversal candidates but does not prove quality, truth, or intellectual inheritance.",
            ],
        }
    finally:
        if owns_connection:
            connection.close()


def audit_citation_lineage(
    db_path: str | Path,
    *,
    top_limit: int = 10,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    if not 1 <= top_limit <= 100:
        raise ValueError("top_limit must be between 1 and 100")
    owns_connection = connection is None
    if connection is None:
        connection = _connect(db_path)
    try:
        paper_count = int(
            connection.execute("SELECT COUNT(*) FROM nodes WHERE node_type='paper'").fetchone()[0]
        )
        rows = connection.execute(
            """
            SELECT edge.edge_id, edge.source_id, edge.target_id, edge.confidence,
                   edge.evidence_json, edge.properties_json,
                   source.year AS source_year, target.year AS target_year
            FROM edges AS edge
            JOIN nodes AS source ON source.node_id=edge.source_id
            JOIN nodes AS target ON target.node_id=edge.target_id
            WHERE edge.relation_type='CITES'
            ORDER BY edge.source_id, edge.target_id
            """
        ).fetchall()
        indegree: Counter[str] = Counter()
        outdegree: Counter[str] = Counter()
        adjacency: dict[str, set[str]] = defaultdict(set)
        methods: Counter[str] = Counter()
        chronology_violations = 0
        missing_evidence = 0
        for row in rows:
            outdegree[row["source_id"]] += 1
            indegree[row["target_id"]] += 1
            adjacency[row["source_id"]].add(row["target_id"])
            adjacency[row["target_id"]].add(row["source_id"])
            properties = _json_object(row["properties_json"])
            methods[str(properties.get("resolution_method") or "unknown")] += 1
            evidence = _json_object(row["evidence_json"])
            matches = evidence.get("matches") if isinstance(evidence.get("matches"), list) else []
            missing_evidence += int(
                not any(
                    isinstance(match, dict) and match.get("raw_reference")
                    for match in matches
                )
            )
            chronology_violations += int(
                row["source_year"] is not None
                and row["target_year"] is not None
                and row["target_year"] > row["source_year"]
            )

        connected = set(adjacency)
        visited: set[str] = set()
        component_sizes: list[int] = []
        for start in sorted(connected):
            if start in visited:
                continue
            stack = [start]
            visited.add(start)
            size = 0
            while stack:
                current = stack.pop()
                size += 1
                for neighbor in adjacency[current]:
                    if neighbor not in visited:
                        visited.add(neighbor)
                        stack.append(neighbor)
            component_sizes.append(size)
        component_sizes.sort(reverse=True)

        def top_papers(degrees: Counter[str]) -> list[dict[str, Any]]:
            result = []
            for node_id, degree in sorted(
                degrees.items(), key=lambda item: (-item[1], item[0])
            )[:top_limit]:
                paper = _paper(connection, node_id)
                result.append({**paper, "degree": degree})
            return result

        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        source_records = 0
        reported_references = 0
        resolution_statuses: dict[str, int] = {}
        if "citation_source_records" in tables:
            source_records, reported_references = connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(reported_count), 0) FROM citation_source_records"
            ).fetchone()
        if "citation_resolution_audit" in tables:
            resolution_statuses = {
                row["status"]: row["total"]
                for row in connection.execute(
                    "SELECT status, COUNT(*) AS total FROM citation_resolution_audit GROUP BY status"
                )
            }
        return {
            "schema_version": "researchkg.citation_lineage_audit.v1",
            "papers": paper_count,
            "citation_edges": len(rows),
            "source_records": int(source_records),
            "reported_references": int(reported_references),
            "coverage": {
                "papers_with_outgoing_citations": len(outdegree),
                "papers_with_incoming_citations": len(indegree),
                "papers_in_citation_network": len(connected),
                "paper_coverage_ratio": round(len(connected) / paper_count, 6)
                if paper_count
                else 0.0,
                "papers_outside_citation_network": paper_count - len(connected),
            },
            "weak_connectivity": {
                "components": len(component_sizes),
                "largest_component_papers": component_sizes[0] if component_sizes else 0,
                "largest_component_ratio": round(component_sizes[0] / len(connected), 6)
                if component_sizes and connected
                else 0.0,
            },
            "quality": {
                "chronology_violations": chronology_violations,
                "edges_missing_raw_evidence": missing_evidence,
                "resolution_methods": dict(sorted(methods.items())),
                "resolution_statuses": dict(sorted(resolution_statuses.items())),
            },
            "top_cited": top_papers(indegree),
            "top_citing": top_papers(outdegree),
            "boundaries": [
                "Coverage measures only the currently imported and resolved bibliography evidence.",
                "Weak components describe citation connectivity, not research-school identity.",
            ],
        }
    finally:
        if owns_connection:
            connection.close()
