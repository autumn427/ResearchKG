from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from hybrid_retrieval import hybrid_query_seeds, hybrid_related_papers
from semantic_index import SemanticPaperIndex


GRAPH_CITATION_WALK_VERSION = "researchkg.graph_citation_walk.v1"
VALID_DIRECTIONS = {"ancestors", "descendants", "both"}


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _paper_payload(row: sqlite3.Row, *, layer: str, depth: int) -> dict[str, Any]:
    properties = _json(row["properties_json"]) if "properties_json" in row.keys() else {}
    return {
        "node_id": row["node_id"],
        "node_type": "paper",
        "label": row["label"],
        "title": row["title"],
        "year": row["year"],
        "source": row["source"],
        "source_url": row["source_url"],
        "abstract": str(properties.get("abstract") or "")[:600],
        "walk_layer": layer,
        "walk_depth": depth,
    }


def _paper_by_id(connection: sqlite3.Connection, paper_id: str) -> dict[str, Any]:
    row = connection.execute(
        """
        SELECT node_id, label, COALESCE(title, label) AS title, year, source, source_url,
               properties_json
        FROM nodes
        WHERE node_id = ? AND node_type = 'paper'
        """,
        (paper_id,),
    ).fetchone()
    if row is None:
        raise KeyError(f"Paper not found: {paper_id}")
    return _paper_payload(row, layer="seed", depth=0)


def _search_papers(
    connection: sqlite3.Connection,
    query: str,
    *,
    limit: int,
) -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []
    rows: list[dict[str, Any]] = []
    if _table_exists(connection, "paper_fts"):
        try:
            matches = connection.execute(
                """
                SELECT node.node_id, node.label, COALESCE(node.title, node.label) AS title,
                       node.year, node.source, node.source_url, node.properties_json,
                       bm25(paper_fts, 5.0, 1.0) AS lexical_rank
                FROM paper_fts AS search
                JOIN nodes AS node ON node.node_id = search.node_id
                WHERE paper_fts MATCH ?
                ORDER BY lexical_rank, node.node_id
                LIMIT ?
                """,
                (query, limit),
            ).fetchall()
            for rank, row in enumerate(matches, start=1):
                payload = _paper_payload(row, layer="seed", depth=0)
                payload["lexical_rank"] = rank
                payload["lexical_score"] = round(1.0 / (60 + rank), 8)
                rows.append(payload)
            if rows:
                return rows
        except sqlite3.OperationalError:
            pass
    like = f"%{query.replace('%', '').replace('_', '')}%"
    matches = connection.execute(
        """
        SELECT node_id, label, COALESCE(title, label) AS title, year, source, source_url,
               properties_json
        FROM nodes
        WHERE node_type = 'paper' AND (label LIKE ? OR title LIKE ?)
        ORDER BY year DESC, node_id
        LIMIT ?
        """,
        (like, like, limit),
    ).fetchall()
    for rank, row in enumerate(matches, start=1):
        payload = _paper_payload(row, layer="seed", depth=0)
        payload["lexical_rank"] = rank
        payload["lexical_score"] = round(1.0 / (60 + rank), 8)
        rows.append(payload)
    return rows


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type IN ('table','view') AND name=?",
        (name,),
    ).fetchone() is not None


def _citation_neighbors(
    connection: sqlite3.Connection,
    paper_id: str,
    *,
    direction: str,
    limit: int,
) -> list[dict[str, Any]]:
    predicates: list[tuple[str, str]] = []
    if direction in {"ancestors", "both"}:
        predicates.append(("ancestor", "edge.source_id = ?"))
    if direction in {"descendants", "both"}:
        predicates.append(("descendant", "edge.target_id = ?"))
    rows: list[dict[str, Any]] = []
    for traversal, predicate in predicates:
        other_id = "edge.target_id" if traversal == "ancestor" else "edge.source_id"
        matches = connection.execute(
            f"""
            SELECT edge.edge_id, edge.source_id, edge.target_id, edge.confidence,
                   edge.evidence_json, edge.properties_json,
                   other.node_id, other.label, COALESCE(other.title, other.label) AS title,
                   other.year, other.source, other.source_url, other.properties_json
            FROM edges AS edge
            JOIN nodes AS other ON other.node_id = {other_id} AND other.node_type='paper'
            WHERE edge.relation_type='CITES' AND {predicate}
            ORDER BY edge.confidence DESC, other.year, other.node_id, edge.edge_id
            LIMIT ?
            """,
            (paper_id, limit),
        ).fetchall()
        for row in matches:
            evidence = _json(row["evidence_json"])
            properties = _json(row["properties_json"])
            references = evidence.get("matches") if isinstance(evidence.get("matches"), list) else []
            raw_reference = ""
            if references and isinstance(references[0], dict):
                raw_reference = str(references[0].get("raw_reference") or "")
            rows.append(
                {
                    **_paper_payload(row, layer="citation_network", depth=1),
                    "edge_id": row["edge_id"],
                    "source_id": row["source_id"],
                    "target_id": row["target_id"],
                    "citation_traversal": traversal,
                    "citation_confidence": float(row["confidence"] or 0.0),
                    "raw_reference": raw_reference[:300],
                    "resolution_method": properties.get("resolution_method"),
                }
            )
    return rows


def _json(value: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def graph_citation_walk(
    db_path: str | Path,
    *,
    query: str = "",
    paper_id: str = "",
    seed_limit: int = 3,
    graph_limit: int = 6,
    citation_branching: int = 4,
    direction: str = "both",
    include_text: bool = True,
    connection: sqlite3.Connection | None = None,
    semantic_index: SemanticPaperIndex | None = None,
) -> dict[str, Any]:
    """Walk query -> graph-similar papers -> verified citation neighbors.

    The first layer uses graph/lexical/semantic retrieval signals. The second
    layer only traverses verified CITES edges so citation evidence remains
    distinct from similarity evidence.
    """
    if direction not in VALID_DIRECTIONS:
        raise ValueError(f"direction must be one of {sorted(VALID_DIRECTIONS)}")
    seed_limit = max(1, min(10, int(seed_limit)))
    graph_limit = max(1, min(30, int(graph_limit)))
    citation_branching = max(1, min(20, int(citation_branching)))
    query = query.strip()
    paper_id = paper_id.strip()
    if not query and not paper_id:
        raise ValueError("Provide query or paper_id")

    owns_connection = connection is None
    if connection is None:
        connection = _connect(db_path)
    try:
        seed_candidates: list[dict[str, Any]]
        if paper_id:
            seed_candidates = [_paper_by_id(connection, paper_id)]
        else:
            lexical_rows = _search_papers(connection, query, limit=max(seed_limit * 4, 10))
            semantic_rows = (
                semantic_index.search_query(query, limit=max(seed_limit * 4, 10), connection=connection)
                if semantic_index is not None
                else []
            )
            seed_candidates = hybrid_query_seeds(
                lexical_rows,
                semantic_rows,
                limit=seed_limit,
            )

        nodes: dict[str, dict[str, Any]] = {}
        paths: list[dict[str, Any]] = []
        for seed_rank, seed in enumerate(seed_candidates, start=1):
            seed_id = str(seed["node_id"])
            seed_node = {
                **seed,
                "walk_layer": "seed",
                "walk_depth": 0,
                "seed_rank": seed_rank,
                "matched_walk_layers": ["seed"],
            }
            nodes.setdefault(seed_id, seed_node)
            graph_rows = hybrid_related_papers(
                db_path,
                seed_id,
                graph_limit,
                include_text=include_text,
                connection=connection,
                semantic_index=semantic_index,
            )
            for graph_rank, graph_row in enumerate(graph_rows, start=1):
                graph_id = str(graph_row["node_id"])
                graph_score = float(
                    graph_row.get("hybrid_score")
                    or graph_row.get("relatedness_score")
                    or 0.0
                )
                graph_node = {
                    **graph_row,
                    "node_type": "paper",
                    "walk_layer": "graph_retrieval",
                    "walk_depth": 1,
                    "seed_id": seed_id,
                    "seed_rank": seed_rank,
                    "graph_rank": graph_rank,
                    "walk_score": round(0.7 * graph_score + 0.3 / (60 + seed_rank), 8),
                }
                _merge_node(nodes, graph_id, graph_node)
                paths.append(
                    {
                        "path_type": "graph_retrieval",
                        "source_id": seed_id,
                        "source_label": seed.get("title") or seed.get("label"),
                        "target_id": graph_id,
                        "target_label": graph_row.get("title") or graph_row.get("label"),
                        "target_year": graph_row.get("year"),
                        "target_abstract": graph_row.get("abstract") or "",
                        "score": graph_node["walk_score"],
                        "rank": graph_rank,
                        "assertion_boundary": "retrieval_evidence_not_lineage",
                        "explanations": graph_row.get("explanations", [])[:5],
                    }
                )
                for citation_rank, citation in enumerate(
                    _citation_neighbors(
                        connection,
                        graph_id,
                        direction=direction,
                        limit=citation_branching,
                    ),
                    start=1,
                ):
                    citation_id = str(citation["node_id"])
                    citation_node = {
                        **citation,
                        "seed_id": seed_id,
                        "via_graph_id": graph_id,
                        "citation_rank": citation_rank,
                        "walk_score": round(
                            graph_node["walk_score"]
                            * (0.65 + 0.35 * citation["citation_confidence"])
                            / (1 + 0.12 * citation_rank),
                            8,
                        ),
                    }
                    _merge_node(nodes, citation_id, citation_node)
                    paths.append(
                        {
                            "path_type": "citation_network",
                            "source_id": graph_id,
                            "source_label": graph_row.get("title") or graph_row.get("label"),
                            "target_id": citation_id,
                            "target_label": citation.get("title") or citation.get("label"),
                            "target_year": citation.get("year"),
                            "target_abstract": citation.get("abstract") or "",
                            "edge_id": citation["edge_id"],
                            "edge_source_id": citation["source_id"],
                            "edge_target_id": citation["target_id"],
                            "traversal": citation["citation_traversal"],
                            "score": citation_node["walk_score"],
                            "confidence": citation["citation_confidence"],
                            "raw_reference": citation["raw_reference"],
                            "resolution_method": citation["resolution_method"],
                            "assertion_boundary": "verified_citation_edge",
                        }
                    )

        ranked_nodes = sorted(
            nodes.values(),
            key=lambda row: (
                row["walk_depth"],
                -float(row.get("walk_score") or row.get("seed_retrieval_score") or 0.0),
                str(row["node_id"]),
            ),
        )
        return {
            "version": GRAPH_CITATION_WALK_VERSION,
            "query": query,
            "paper_id": paper_id,
            "policy": {
                "layers": ["seed", "graph_retrieval", "citation_network"],
                "seed_limit": seed_limit,
                "graph_limit": graph_limit,
                "citation_branching": citation_branching,
                "direction": direction,
                "include_text": include_text,
            },
            "summary": {
                "seeds": len(seed_candidates),
                "nodes": len(ranked_nodes),
                "paths": len(paths),
                "graph_retrieval_paths": sum(path["path_type"] == "graph_retrieval" for path in paths),
                "citation_paths": sum(path["path_type"] == "citation_network" for path in paths),
            },
            "nodes": ranked_nodes,
            "paths": paths,
            "assertion_boundary": (
                "graph_retrieval paths are evidence-backed similarity signals; "
                "citation_network paths are verified CITES edges only."
            ),
        }
    finally:
        if owns_connection:
            connection.close()


def _merge_node(
    nodes: dict[str, dict[str, Any]],
    node_id: str,
    candidate: dict[str, Any],
) -> None:
    existing = nodes.get(node_id)
    if existing is None:
        candidate["matched_walk_layers"] = [candidate["walk_layer"]]
        nodes[node_id] = candidate
        return
    layers = list(existing.get("matched_walk_layers") or [existing.get("walk_layer")])
    if candidate.get("walk_layer") not in layers:
        layers.append(candidate["walk_layer"])
    existing["matched_walk_layers"] = layers
    if int(candidate.get("walk_depth", 99)) < int(existing.get("walk_depth", 99)):
        nodes[node_id] = {**existing, **candidate, "matched_walk_layers": layers}
        return
    existing_score = float(existing.get("walk_score") or existing.get("seed_retrieval_score") or 0.0)
    candidate_score = float(candidate.get("walk_score") or candidate.get("seed_retrieval_score") or 0.0)
    if candidate_score > existing_score:
        nodes[node_id] = {
            **existing,
            "best_secondary_score": round(candidate_score, 8),
            "best_secondary_layer": candidate.get("walk_layer"),
            "matched_walk_layers": layers,
        }
