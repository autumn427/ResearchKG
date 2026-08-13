from __future__ import annotations

import heapq
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from hybrid_retrieval import hybrid_query_seeds, hybrid_related_papers
from semantic_index import SemanticPaperIndex


AGENT_VERSION = "researchkg.opinion_trace_agent.v4_context_budget"
CONTEXT_ABSTRACT_CHARS = 1600


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _paper(connection: sqlite3.Connection, paper_id: str) -> dict[str, Any]:
    row = connection.execute(
        """
        SELECT node_id, label, title, year, source, source_url, properties_json
        FROM nodes WHERE node_id=? AND node_type='paper'
        """,
        (paper_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Paper node not found: {paper_id}")
    result = dict(row)
    try:
        properties = json.loads(result.pop("properties_json") or "{}")
    except (TypeError, json.JSONDecodeError):
        properties = {}
    result["abstract"] = str(properties.get("abstract") or "")
    return result


def _pagerank_map(
    connection: sqlite3.Connection, paper_ids: list[str], *, available: bool
) -> dict[str, dict[str, Any]]:
    if not available or not paper_ids:
        return {}
    placeholders = ",".join("?" for _ in paper_ids)
    return {
        str(row["paper_id"]): {
            "citation_pagerank_score": float(row["score"]),
            "citation_pagerank_rank": int(row["rank"]),
        }
        for row in connection.execute(
            f"SELECT paper_id, score, rank FROM citation_pagerank WHERE paper_id IN ({placeholders})",
            paper_ids,
        )
    }


def _query_seeds(
    connection: sqlite3.Connection, query: str, *, limit: int = 3
) -> list[dict[str, Any]]:
    normalized = " ".join(query.split())
    if not normalized:
        raise ValueError("query must not be empty")
    pattern = f"%{normalized}%"
    rows = connection.execute(
        """
        SELECT node_id, label, title, year, source, source_url,
               CASE
                 WHEN title = ? OR label = ? THEN 0
                 WHEN title LIKE ? OR label LIKE ? THEN 1
                 ELSE 2
               END AS match_rank
        FROM nodes
        WHERE node_type='paper'
          AND (title LIKE ? OR label LIKE ? OR properties_json LIKE ?)
        ORDER BY match_rank, year DESC, node_id
        LIMIT ?
        """,
        (normalized, normalized, pattern, pattern, pattern, pattern, pattern, limit),
    ).fetchall()
    return [dict(row) for row in rows]


def _claims(
    connection: sqlite3.Connection, paper_id: str, *, limit: int
) -> list[dict[str, Any]]:
    if not _table_exists(connection, "claim_mentions"):
        return []
    return [
        dict(row)
        for row in connection.execute(
            """
            SELECT claim_id, claim_order, claim_text, evidence_text,
                   temporal_start, temporal_end, temporal_text,
                   extraction_method, extraction_confidence
            FROM claim_mentions
            WHERE paper_id=?
            ORDER BY claim_order
            LIMIT ?
            """,
            (paper_id, limit),
        )
    ]


def _context_char_cost(
    paper: dict[str, Any], claims: list[dict[str, Any]]
) -> int:
    """Approximate the evidence characters that would enter review synthesis."""

    return (
        len(str(paper.get("title") or paper.get("label") or ""))
        + len(str(paper.get("abstract") or "")[:CONTEXT_ABSTRACT_CHARS])
        + sum(
            len(str(row.get("claim_text") or ""))
            + len(str(row.get("evidence_text") or ""))
            for row in claims
        )
    )


def _claim_relation(
    connection: sqlite3.Connection, left_id: str, right_id: str
) -> dict[str, Any] | None:
    if not _table_exists(connection, "paper_relation_scores"):
        return None
    row = connection.execute(
        """
        SELECT relation_id, signed_score, relation_label, comparable_pairs,
               total_claim_pairs, strongest_agreement, strongest_contradiction,
               mixed_evidence, model_name, model_revision, formula_version,
               calibrated, created_at
        FROM paper_relation_scores
        WHERE (paper_a_id=? AND paper_b_id=?) OR (paper_a_id=? AND paper_b_id=?)
        ORDER BY created_at DESC, relation_id DESC
        LIMIT 1
        """,
        (left_id, right_id, right_id, left_id),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["mixed_evidence"] = bool(result["mixed_evidence"])
    result["calibrated"] = bool(result["calibrated"])
    return result


def _explanation_summary(explanations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    result = []
    for row in explanations[:4]:
        if row.get("feature_type") == "verified_citation":
            result.append(
                {
                    "type": "verified_citation",
                    "relation_type": "CITES",
                    "direction": row.get("direction"),
                    "feature_id": row.get("feature_id"),
                    "label": row.get("label"),
                    "contribution": row.get("contribution"),
                    "evidence": row.get("evidence") or {},
                }
            )
            continue
        if row.get("feature_type") == "lexical_similarity":
            result.append(
                {
                    "type": "lexical_similarity",
                    "shared_trigrams": row.get("shared_trigrams", [])[:8],
                    "contribution": row.get("contribution"),
                }
            )
        elif row.get("feature_type") == "semantic_similarity":
            result.append(
                {
                    "type": "semantic_similarity",
                    "semantic_score": row.get("semantic_score"),
                    "model_revision": row.get("feature_id"),
                    "contribution": row.get("contribution"),
                    "assertion_boundary": "retrieval_evidence_not_lineage",
                }
            )
        else:
            result.append(
                {
                    "type": row.get("relation_type") or row.get("feature_type"),
                    "label": row.get("label"),
                    "feature_id": row.get("feature_id"),
                    "feature_degree": row.get("feature_degree"),
                    "contribution": row.get("contribution"),
                }
            )
    return result


def _normalized_text(value: str) -> str:
    return re.sub(r"[^\w\u3400-\u9fff]+", "", value.casefold())


def _query_relevance(query: str, paper: dict[str, Any]) -> float:
    anchor = _normalized_text(query)
    text = _normalized_text(
        f"{paper.get('title') or paper.get('label') or ''}{paper.get('abstract') or ''}"
    )
    if not anchor or not text:
        return 0.0
    if anchor in text:
        return 1.0
    # Four-character concepts such as “数字经济” must not match merely because
    # an unrelated paper contains the generic suffix “经济”.  Use trigrams as
    # soon as the normalized query is long enough, retaining bigrams only for
    # genuinely short concepts.
    size = 2 if len(anchor) < 4 else 3
    anchor_grams = {
        anchor[index : index + size]
        for index in range(max(0, len(anchor) - size + 1))
    }
    text_grams = {
        text[index : index + size]
        for index in range(max(0, len(text) - size + 1))
    }
    if not anchor_grams or not text_grams:
        return 0.0
    return len(anchor_grams & text_grams) / len(anchor_grams)


def trace_opinion(
    db_path: str | Path,
    *,
    query: str | None = None,
    paper_id: str | None = None,
    depth: int = 2,
    branching: int = 4,
    max_nodes: int = 25,
    claim_limit: int = 2,
    max_context_chars: int = 24000,
    min_path_score: float = 0.05,
    connection: sqlite3.Connection | None = None,
    semantic_index: SemanticPaperIndex | None = None,
) -> dict[str, Any]:
    """Run a bounded, evidence-preserving paper walk for an opinion or seed paper."""

    if bool(query) == bool(paper_id):
        raise ValueError("Provide exactly one of query or paper_id")
    if depth not in {1, 2, 3}:
        raise ValueError("depth must be 1, 2, or 3")
    if not 1 <= branching <= 12:
        raise ValueError("branching must be between 1 and 12")
    if not 2 <= max_nodes <= 100:
        raise ValueError("max_nodes must be between 2 and 100")
    if not 1 <= claim_limit <= 5:
        raise ValueError("claim_limit must be between 1 and 5")
    if not 2000 <= max_context_chars <= 200000:
        raise ValueError("max_context_chars must be between 2000 and 200000")
    if not 0.0 <= min_path_score <= 1.0:
        raise ValueError("min_path_score must be in [0, 1]")

    owns_connection = connection is None
    if connection is None:
        connection = _connect(db_path)
    try:
        pagerank_available = _table_exists(connection, "citation_pagerank")
        if paper_id:
            seed_rows = [_paper(connection, paper_id)]
        else:
            # Reserve enough direct query seeds before graph expansion. Three seeds
            # were too narrow for broad review questions and hid relevant papers
            # ranked 4-10 even when retrieval itself found them.
            seed_count = min(10, max(3, max_nodes // 2))
            candidate_seed_count = max(12, seed_count * 3)
            lexical_seeds = _query_seeds(
                connection, query or "", limit=candidate_seed_count
            )
            if semantic_index is not None:
                # Use the same audited multi-concept fusion as user-facing search;
                # a raw sentence-vector rank alone is too weak for Chinese topic queries.
                semantic_seeds = semantic_index.search_query(
                    query or "", limit=candidate_seed_count, connection=connection
                )
                seed_rows = hybrid_query_seeds(
                    lexical_seeds, semantic_seeds, limit=seed_count
                )
            else:
                seed_rows = lexical_seeds[:seed_count]
            if not seed_rows:
                raise ValueError(f"No paper matched query: {query}")

        nodes: dict[str, dict[str, Any]] = {}
        edges: list[dict[str, Any]] = []
        edge_keys: set[tuple[str, str]] = set()
        frontier: list[tuple[float, int, str]] = []
        expanded: set[str] = set()
        context_chars_used = 0
        pruned = Counter()

        for index, seed in enumerate(seed_rows):
            seed_id = seed["node_id"]
            full_seed = _paper(connection, seed_id)
            seed_claims = _claims(connection, seed_id, limit=claim_limit)
            seed_context_cost = _context_char_cost(full_seed, seed_claims)
            if nodes and context_chars_used + seed_context_cost > max_context_chars:
                pruned["context_budget_seed"] += 1
                continue
            seed_pagerank = _pagerank_map(
                connection, [seed_id], available=pagerank_available
            ).get(seed_id, {})
            seed_score = round(max(0.6, 1.0 - index * 0.15), 6)
            nodes[seed_id] = {
                **full_seed,
                **seed_pagerank,
                "depth": 0,
                "path_score": seed_score,
                "parent_id": None,
                "seed": True,
                "seed_retrieval_sources": seed.get("seed_retrieval_sources", ["exact_id"]),
                "seed_retrieval_score": seed.get("seed_retrieval_score"),
                "semantic_score": seed.get("semantic_score"),
                "claims": seed_claims,
                "context_cost_chars": seed_context_cost,
            }
            context_chars_used += seed_context_cost
            heapq.heappush(frontier, (-seed_score, 0, seed_id))

        while frontier and len(nodes) < max_nodes:
            neg_score, current_depth, current_id = heapq.heappop(frontier)
            if current_id in expanded or current_depth >= depth:
                continue
            expanded.add(current_id)
            related = hybrid_related_papers(
                db_path,
                current_id,
                limit=max(branching * 2, branching),
                include_text=True,
                connection=connection,
                semantic_index=semantic_index,
            )
            if not related:
                continue
            score_field = "hybrid_score" if semantic_index is not None else "relatedness_score"
            top_score = max(float(row.get(score_field) or 0.0) for row in related) or 1.0
            candidate_pageranks = _pagerank_map(
                connection,
                [str(row["node_id"]) for row in related],
                available=pagerank_available,
            )
            verified_scores = [
                candidate_pageranks.get(str(row["node_id"]), {}).get(
                    "citation_pagerank_score", 0.0
                )
                for row in related
                if row.get("verified_citation")
            ]
            max_verified_pagerank = max(verified_scores, default=0.0)
            for candidate in related:
                pagerank = candidate_pageranks.get(str(candidate["node_id"]), {})
                candidate.update(pagerank)
                raw_pagerank = float(candidate.get("citation_pagerank_score") or 0.0)
                candidate["citation_pagerank_normalized"] = (
                    raw_pagerank / max_verified_pagerank
                    if candidate.get("verified_citation") and max_verified_pagerank > 0.0
                    else None
                )
                candidate["citation_walk_priority"] = (
                    2.0 + float(candidate["citation_pagerank_normalized"] or 0.0)
                    + 0.01 * float(candidate.get(score_field) or 0.0) / top_score
                    if candidate.get("verified_citation")
                    else float(candidate.get(score_field) or 0.0) / top_score
                )
            related.sort(
                key=lambda row: (
                    -float(row.get("citation_walk_priority") or 0.0),
                    str(row["node_id"]),
                )
            )
            accepted = 0
            for candidate in related:
                candidate_id = candidate["node_id"]
                # The traversal output is a bounded discovery tree.  A direct
                # citation can be observed from both endpoints, so revisiting an
                # already selected paper would otherwise add the same evidence
                # twice in opposite directions and create a two-node cycle.
                if candidate_id == current_id or candidate_id in nodes:
                    pruned["already_selected"] += 1
                    continue
                candidate_paper = _paper(connection, candidate_id)
                anchor_relevance = (
                    _query_relevance(query or "", candidate_paper) if query else None
                )
                # candidate.semantic_score measures similarity to the current
                # paper, not to the user's query.  It must not be reused as
                # query relevance.  Non-citation expansion therefore needs a
                # direct lexical anchor; verified citations may cross the
                # wording boundary because they retain explicit provenance.
                if (
                    query
                    and anchor_relevance < 0.25
                    and not candidate.get("verified_citation")
                ):
                    pruned["weak_query_anchor"] += 1
                    continue
                # A verified bibliography edge is the strongest available
                # traversal anchor even when a prolific shared author produces
                # a numerically larger metadata-retrieval score.
                normalized_edge_score = (
                    0.9 + 0.1 * float(candidate.get("citation_pagerank_normalized") or 1.0)
                    if candidate.get("verified_citation")
                    else min(
                        1.0,
                        float(candidate.get(score_field) or 0.0) / top_score,
                    )
                )
                anchor_factor = 0.65 + 0.35 * anchor_relevance if anchor_relevance is not None else 1.0
                path_score = round(
                    (-neg_score) * normalized_edge_score * anchor_factor * 0.82, 6
                )
                if path_score < min_path_score:
                    pruned["low_path_score"] += 1
                    continue
                candidate_claims = _claims(
                    connection, candidate_id, limit=claim_limit
                )
                candidate_context_cost = _context_char_cost(
                    candidate_paper, candidate_claims
                )
                if context_chars_used + candidate_context_cost > max_context_chars:
                    pruned["context_budget"] += 1
                    continue
                key = (current_id, candidate_id)
                if key not in edge_keys:
                    edges.append(
                        {
                            "source_id": current_id,
                            "target_id": candidate_id,
                            "depth": current_depth + 1,
                            "relatedness_score": candidate.get("relatedness_score"),
                            "hybrid_score": candidate.get("hybrid_score"),
                            "semantic_score": candidate.get("semantic_score"),
                            "retrieval_sources": candidate.get("retrieval_sources", []),
                            "normalized_edge_score": round(normalized_edge_score, 6),
                            "query_anchor_relevance": (
                                round(anchor_relevance, 6)
                                if anchor_relevance is not None
                                else None
                            ),
                            "selection_evidence": _explanation_summary(
                                candidate.get("explanations", [])
                            ),
                            "verified_citation": bool(candidate.get("verified_citation")),
                            "citation_directions": candidate.get("citation_directions", []),
                            "citation_pagerank_score": candidate.get(
                                "citation_pagerank_score"
                            ),
                            "citation_pagerank_rank": candidate.get(
                                "citation_pagerank_rank"
                            ),
                            "citation_pagerank_normalized": candidate.get(
                                "citation_pagerank_normalized"
                            ),
                            "selection_policy": (
                                "verified_citation_pagerank_walk"
                                if candidate.get("verified_citation")
                                and pagerank_available
                                else "hybrid_retrieval_walk"
                            ),
                            "claim_relation": _claim_relation(
                                connection, current_id, candidate_id
                            ),
                        }
                    )
                    edge_keys.add(key)
                if candidate_id not in nodes and len(nodes) < max_nodes:
                    nodes[candidate_id] = {
                        **candidate_paper,
                        **candidate_pageranks.get(candidate_id, {}),
                        "depth": current_depth + 1,
                        "path_score": path_score,
                        "parent_id": current_id,
                        "seed": False,
                        "claims": candidate_claims,
                        "context_cost_chars": candidate_context_cost,
                    }
                    context_chars_used += candidate_context_cost
                    heapq.heappush(frontier, (-path_score, current_depth + 1, candidate_id))
                    accepted += 1
                if accepted >= branching:
                    break

        node_rows = sorted(
            nodes.values(),
            key=lambda row: (
                row.get("year") is None,
                row.get("year") or 9999,
                row["depth"],
                -float(row["path_score"]),
                row["node_id"],
            ),
        )
        paths = []
        for node in sorted(nodes.values(), key=lambda row: (-row["depth"], -row["path_score"])):
            if node["seed"]:
                continue
            path = [node["node_id"]]
            parent_id = node["parent_id"]
            while parent_id:
                path.append(parent_id)
                parent_id = nodes[parent_id]["parent_id"]
            paths.append(list(reversed(path)))

        scored_edges = sum(edge["claim_relation"] is not None for edge in edges)
        verified_citation_edges = sum(edge["verified_citation"] for edge in edges)
        pagerank_ranked_edges = sum(
            edge["verified_citation"] and edge.get("citation_pagerank_score") is not None
            for edge in edges
        )
        return {
            "agent_version": AGENT_VERSION,
            "input": {"query": query, "paper_id": paper_id},
            "parameters": {
                "depth": depth,
                "branching": branching,
                "max_nodes": max_nodes,
                "claim_limit": claim_limit,
                "max_context_chars": max_context_chars,
                "min_path_score": min_path_score,
                "context_abstract_chars": CONTEXT_ABSTRACT_CHARS,
                "semantic_retrieval": semantic_index is not None,
                "citation_pagerank": pagerank_available,
            },
            "summary": {
                "seed_papers": sum(bool(row.get("seed")) for row in node_rows),
                "requested_seed_papers": len(seed_rows),
                "selected_papers": len(node_rows),
                "walk_edges": len(edges),
                "claim_scored_edges": scored_edges,
                "verified_citation_edges": verified_citation_edges,
                "pagerank_ranked_edges": pagerank_ranked_edges,
                "context_chars_used": context_chars_used,
                "context_budget_utilization": round(
                    context_chars_used / max_context_chars, 6
                ),
                "pruned_candidates": sum(pruned.values()),
                "pruned_by_reason": dict(sorted(pruned.items())),
            },
            "timeline": node_rows,
            "walk_edges": edges,
            "paths": paths[:20],
            "boundaries": [
                "Walk edges marked verified_citation come from explicit CITES evidence and retain direction and bibliography text.",
                "Metadata and lexical walk edges remain retrieval evidence, not citation or intellectual-lineage assertions.",
                "Claim-relation scores are uncalibrated model outputs and must retain their evidence sentences.",
                "No CITES relation is inferred when the source data has no verified reference evidence.",
                "Semantic similarity（语义相似）expands retrieval recall but is never presented as a citation, inheritance, or lineage assertion.",
                "Citation PageRank only prioritizes verified walk candidates; it measures network prestige, not paper quality or truth.",
                "Traversal is bounded by depth, branching, node count, minimum path score, and an explicit evidence-character budget; pruned counts are reported for audit.",
            ],
        }
    finally:
        if owns_connection:
            connection.close()


def render_trace_markdown(report: dict[str, Any]) -> str:
    source = report["input"].get("paper_id") or report["input"].get("query")
    summary = report["summary"]
    lines = [
        "# 学术观点溯源报告",
        "",
        f"- 输入：`{source}`",
        f"- 图游走：{report['parameters']['depth']} 层，分支上限 {report['parameters']['branching']}",
        f"- 选中论文：{summary['selected_papers']} 篇；游走边：{summary['walk_edges']} 条；已核验引用边：{summary['verified_citation_edges']} 条；已评分观点边：{summary['claim_scored_edges']} 条",
        f"- 上下文预算：{summary.get('context_chars_used', 0)}/{report['parameters'].get('max_context_chars', 0)} 字符；剪枝候选：{summary.get('pruned_candidates', 0)} 个",
        "",
        "## 时间脉络",
        "",
    ]
    edge_by_target = {edge["target_id"]: edge for edge in report["walk_edges"]}
    for node in report["timeline"]:
        year = node.get("year") or "年份未知"
        lines.append(
            f"### {year} · {node.get('title') or node.get('label')}"
        )
        lines.append(
            f"- 节点：`{node['node_id']}`；层级：{node['depth']}；路径分数：{node['path_score']:.4f}"
        )
        if node.get("source"):
            source_line = f"- 来源：{node['source']}"
            if node.get("source_url"):
                source_line += f"（{node['source_url']}）"
            lines.append(source_line)
        incoming = None if node["seed"] else edge_by_target.get(node["node_id"])
        if incoming:
            evidence_text = "；".join(
                str(item.get("label") or "/".join(item.get("shared_trigrams", [])) or item.get("type"))
                for item in incoming["selection_evidence"]
            )
            lines.append(f"- 入选依据：{evidence_text or '相关论文检索'}")
            citation = next(
                (
                    item
                    for item in incoming["selection_evidence"]
                    if item.get("type") == "verified_citation"
                ),
                None,
            )
            if citation:
                direction = "当前论文引用目标论文" if citation.get("direction") == "out" else "目标论文引用当前论文"
                raw_reference = (citation.get("evidence") or {}).get("raw_reference") or ""
                lines.append(f"- 引用方向：{direction}")
                if raw_reference:
                    lines.append(f"- 参考文献原文：{raw_reference}")
            relation = incoming.get("claim_relation")
            if relation:
                score = relation.get("signed_score")
                score_text = "不可比较" if score is None else f"{score:.4f}"
                lines.append(
                    f"- 观点关系：{relation['relation_label']}；有符号分数：{score_text}（未校准）"
                )
        for claim in node.get("claims", []):
            lines.append(
                f"- 观点证据：{claim['claim_text']}（抽取置信度 {claim['extraction_confidence']:.2f}）"
            )
        lines.append("")

    lines.extend(["## 判定边界", ""])
    lines.extend(f"- {boundary}" for boundary in report["boundaries"])
    return "\n".join(lines) + "\n"
