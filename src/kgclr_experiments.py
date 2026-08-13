from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import statistics
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from literature_review_agent import (
    _evidence_catalog,
    _evidence_summary,
    _validate_llm_sections,
    generate_literature_review,
)
from llm_client import JSONLLMClient, LLMResult
from neo4j_http import Neo4jHTTPClient
from opinion_trace_agent import _claims, _connect, _context_char_cost, _paper, trace_opinion
from review_loop import (
    _candidate_audit,
    _normalize_peer_review,
    _reviewer_prompt,
    generate_review_with_peer_review,
)
from semantic_index import SemanticPaperIndex


EXPERIMENT_VERSION = "researchkg.kgclr_experiment.v1"
_CITATION_PATTERN = re.compile(r"\[(P\d+)\]")
_REQUIRED_SECTION_FIELDS = {
    "title",
    "overview",
    "scope_and_method",
    "key_findings",
    "thematic_synthesis",
    "development_stages",
    "debates",
    "research_gaps",
    "conclusions",
    "limitations",
}
_GROUP_METHODS = {
    "prompt_only",
    "flat_rag",
    "kg_no_review",
    "kg_review_loop",
}


@dataclass(frozen=True)
class Topic:
    topic_id: str
    query: str
    stratum: str = ""
    review_scope: str = ""


@dataclass(frozen=True)
class Group:
    group_id: str
    method: str
    label: str
    rounds: int = 1
    enabled: bool = True


@dataclass
class CountingClient:
    client: JSONLLMClient
    calls: list[dict[str, Any]] = field(default_factory=list)

    def complete_json(self, *, task: str, prompt: str) -> LLMResult:
        started = time.perf_counter()
        result = self.client.complete_json(task=task, prompt=prompt)
        elapsed = time.perf_counter() - started
        output_text = json.dumps(result.output, ensure_ascii=False)
        self.calls.append(
            {
                "task": task,
                "model": result.model,
                "duration_seconds": round(elapsed, 4),
                "prompt_characters": len(prompt),
                "output_characters": len(output_text),
                "estimated_tokens": _estimated_tokens(prompt, output_text),
            }
        )
        return result


def load_json(path: str | Path) -> dict[str, Any]:
    value = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("experiment config must be a JSON object")
    return value


def load_topics(path: str | Path) -> list[Topic]:
    topics: list[Topic] = []
    for line_number, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not raw.strip():
            continue
        row = json.loads(raw)
        if not isinstance(row, dict) or not row.get("topic_id") or not row.get("query"):
            raise ValueError(f"invalid topic at line {line_number}")
        topics.append(
            Topic(
                topic_id=str(row["topic_id"]),
                query=str(row["query"]),
                stratum=str(row.get("stratum") or ""),
                review_scope=str(row.get("review_scope") or ""),
            )
        )
    if len({row.topic_id for row in topics}) != len(topics):
        raise ValueError("topic_id values must be unique")
    return topics


def groups_from_config(config: dict[str, Any]) -> list[Group]:
    groups: list[Group] = []
    for row in config.get("groups", []):
        method = str(row.get("method") or "")
        if method not in _GROUP_METHODS:
            raise ValueError(f"unsupported experiment method: {method}")
        rounds = int(row.get("rounds") or 1)
        if method == "kg_review_loop" and not 1 <= rounds <= 10:
            raise ValueError("kg_review_loop rounds must be between 1 and 10")
        groups.append(
            Group(
                group_id=str(row.get("group_id") or method),
                method=method,
                label=str(row.get("label") or method),
                rounds=rounds,
                enabled=bool(row.get("enabled", True)),
            )
        )
    enabled = [row for row in groups if row.enabled]
    if not enabled:
        raise ValueError("at least one experiment group must be enabled")
    if len({row.group_id for row in enabled}) != len(enabled):
        raise ValueError("enabled group_id values must be unique")
    return enabled


def selected_topics(
    config: dict[str, Any],
    all_topics: list[Topic],
    *,
    topic_limit: int = 0,
) -> list[Topic]:
    requested = [str(value) for value in config.get("topic_ids", [])]
    lookup = {row.topic_id: row for row in all_topics}
    missing = [value for value in requested if value not in lookup]
    if missing:
        raise ValueError(f"configured topics not found: {missing}")
    output = [lookup[value] for value in requested] if requested else list(all_topics)
    return output[:topic_limit] if topic_limit > 0 else output


def estimate_max_api_calls(
    groups: list[Group],
    *,
    topic_count: int,
    repetitions: int,
    common_evaluator: bool,
) -> dict[str, Any]:
    per_group: dict[str, int] = {}
    for group in groups:
        base = 2 * group.rounds if group.method == "kg_review_loop" else 1
        per_group[group.group_id] = base + int(common_evaluator)
    per_topic_repeat = sum(per_group.values())
    return {
        "per_group_per_run": per_group,
        "per_topic_repeat": per_topic_repeat,
        "topic_count": topic_count,
        "repetitions": repetitions,
        "maximum_calls": per_topic_repeat * topic_count * repetitions,
        "note": "kg_review_loop usually stops before its maximum; this is a hard upper bound.",
    }


def build_plan(
    config: dict[str, Any],
    *,
    topic_limit: int = 0,
    repetitions_override: int = 0,
    groups_filter: set[str] | None = None,
) -> dict[str, Any]:
    topic_path = _resolve_config_path(config, "topics_path")
    topics = selected_topics(config, load_topics(topic_path), topic_limit=topic_limit)
    groups = groups_from_config(config)
    if groups_filter:
        groups = [row for row in groups if row.group_id in groups_filter]
        missing = groups_filter - {row.group_id for row in groups}
        if missing:
            raise ValueError(f"requested groups not found or disabled: {sorted(missing)}")
    repetitions = repetitions_override or int(config.get("repetitions") or 1)
    if not 1 <= repetitions <= 20:
        raise ValueError("repetitions must be between 1 and 20")
    common_evaluator = bool(config.get("common_evaluator", True))
    estimate = estimate_max_api_calls(
        groups,
        topic_count=len(topics),
        repetitions=repetitions,
        common_evaluator=common_evaluator,
    )
    llm_config = dict(config.get("llm") or {})
    return {
        "experiment_version": EXPERIMENT_VERSION,
        "experiment_id": str(config.get("experiment_id") or "kgclr_experiment"),
        "topics": [row.__dict__ for row in topics],
        "groups": [row.__dict__ for row in groups],
        "repetitions": repetitions,
        "common_evaluator": common_evaluator,
        "model_selection": {
            "configured_default": str(llm_config.get("model") or ""),
            "environment_override_supported": True,
            "role_specific_overrides": [
                str(llm_config.get("generator_model_env") or ""),
                str(llm_config.get("reviewer_model_env") or ""),
                str(llm_config.get("evaluator_model_env") or ""),
            ],
        },
        "api_call_estimate": estimate,
        "primary_metrics": [
            "machine_valid_rate",
            "evaluation_score_total",
            "publishable_without_hard_failure_rate",
        ],
        "diagnostic_metrics": [
            "evidence_coverage_ratio",
            "verified_citation_usage_share",
            "reviewer_subscores",
        ],
        "guardrails": [
            "unsupported_evidence_id_rate",
            "hard_failure_rate",
            "api_calls",
            "duration_seconds",
            "estimated_tokens",
        ],
        "human_only_metrics": [
            "claim_support_precision",
            "cross_document_synthesis_completeness",
            "expert_agent_score_agreement",
        ],
    }


def flat_retrieval_trace(
    db_path: str | Path,
    *,
    query: str,
    semantic_index: SemanticPaperIndex,
    max_nodes: int,
    claim_limit: int,
) -> dict[str, Any]:
    ranked = semantic_index.search_query(query, limit=max_nodes)
    if not ranked:
        raise ValueError(f"No flat retrieval results for query: {query}")
    connection = _connect(db_path)
    try:
        timeline = []
        context_chars = 0
        for rank, item in enumerate(ranked, 1):
            paper = _paper(connection, str(item["node_id"]))
            claims = _claims(connection, str(item["node_id"]), limit=claim_limit)
            cost = _context_char_cost(paper, claims)
            context_chars += cost
            timeline.append(
                {
                    **paper,
                    "claims": claims,
                    "depth": 0,
                    "path_score": round(1.0 / rank, 6),
                    "parent_id": None,
                    "seed": True,
                    "seed_retrieval_sources": item.get("retrieval_sources", ["flat_hybrid_search"]),
                    "seed_retrieval_score": item.get("query_score"),
                    "semantic_score": item.get("semantic_score"),
                    "context_cost_chars": cost,
                }
            )
    finally:
        connection.close()
    return {
        "agent_version": "researchkg.flat_rag_baseline.v1",
        "input": {"query": query, "paper_id": None},
        "parameters": {
            "depth": 0,
            "branching": 0,
            "max_nodes": max_nodes,
            "claim_limit": claim_limit,
            "semantic_retrieval": True,
            "citation_pagerank": False,
        },
        "summary": {
            "seed_papers": len(timeline),
            "requested_seed_papers": len(ranked),
            "selected_papers": len(timeline),
            "walk_edges": 0,
            "claim_scored_edges": 0,
            "verified_citation_edges": 0,
            "pagerank_ranked_edges": 0,
            "context_chars_used": context_chars,
        },
        "timeline": timeline,
        "walk_edges": [],
        "paths": [],
        "boundaries": [
            "Flat RAG results are retrieval evidence only.",
            "No direct citation, support, rebuttal, or intellectual-lineage relation is asserted.",
        ],
    }


def evidence_manifest(topic: Topic, graph_trace: dict[str, Any], flat_trace: dict[str, Any]) -> dict[str, Any]:
    graph_catalog = _evidence_catalog(graph_trace)
    flat_catalog = _evidence_catalog(flat_trace)
    return {
        "topic": topic.__dict__,
        "graph": _manifest_for_catalog(graph_catalog, graph_trace),
        "flat_rag": _manifest_for_catalog(flat_catalog, flat_trace),
    }


def rehydrate_frozen_evidence(
    db_path: str | Path,
    *,
    topic: Topic,
    frozen_manifest: dict[str, Any],
    claim_limit: int,
    neo4j_client: Neo4jHTTPClient | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Rebuild full prompt evidence from a previously fingerprinted manifest.

    The paper order and verified-citation flags remain frozen. Text and direct
    CITES relations are read from the graph database, avoiding a second model
    hash/load while preserving the evidence whitelist used by the experiment.
    """

    manifest_topic = dict(frozen_manifest.get("topic") or {})
    if str(manifest_topic.get("topic_id") or "") != topic.topic_id:
        raise ValueError(f"frozen evidence topic mismatch: {topic.topic_id}")
    graph_ids = [str(row.get("paper_id") or "") for row in (frozen_manifest.get("graph") or {}).get("papers", [])]
    flat_ids = [str(row.get("paper_id") or "") for row in (frozen_manifest.get("flat_rag") or {}).get("papers", [])]
    neo4j_rows = (
        _neo4j_frozen_rows(neo4j_client, list(dict.fromkeys(graph_ids + flat_ids)))
        if neo4j_client is not None
        else None
    )
    connection = None if neo4j_client is not None else _connect(db_path)
    try:
        graph_trace = _rehydrate_manifest_trace(
            connection,
            topic=topic,
            part=dict(frozen_manifest.get("graph") or {}),
            claim_limit=claim_limit,
            graph_mode=True,
            neo4j_rows=neo4j_rows,
        )
        flat_trace = _rehydrate_manifest_trace(
            connection,
            topic=topic,
            part=dict(frozen_manifest.get("flat_rag") or {}),
            claim_limit=claim_limit,
            graph_mode=False,
            neo4j_rows=neo4j_rows,
        )
    finally:
        if connection is not None:
            connection.close()
    rebuilt = evidence_manifest(topic, graph_trace, flat_trace)
    for key in ("graph", "flat_rag"):
        expected = str((frozen_manifest.get(key) or {}).get("fingerprint") or "")
        actual = str((rebuilt.get(key) or {}).get("fingerprint") or "")
        if not expected or actual != expected:
            raise RuntimeError(
                f"rehydrated {key} fingerprint mismatch for {topic.topic_id}: "
                f"expected={expected}, actual={actual}"
            )
    return graph_trace, flat_trace


def _rehydrate_manifest_trace(
    connection: Any | None,
    *,
    topic: Topic,
    part: dict[str, Any],
    claim_limit: int,
    graph_mode: bool,
    neo4j_rows: dict[str, Any] | None = None,
) -> dict[str, Any]:
    frozen_papers = list(part.get("papers") or [])
    if not frozen_papers:
        raise ValueError(f"frozen evidence is empty for {topic.topic_id}")
    selected_ids = [str(row.get("paper_id") or "") for row in frozen_papers]
    if any(not value for value in selected_ids) or len(set(selected_ids)) != len(selected_ids):
        raise ValueError(f"invalid or duplicate frozen paper IDs for {topic.topic_id}")
    verified_by_id = {
        str(row["paper_id"]): bool(row.get("verified_citation"))
        for row in frozen_papers
    }
    citation_rows: list[dict[str, Any]] = []
    if graph_mode:
        if neo4j_rows is not None:
            citation_rows = [
                row
                for row in neo4j_rows["citations"]
                if str(row["source_id"]) in selected_ids and str(row["target_id"]) in selected_ids
            ]
        else:
            placeholders = ",".join("?" for _ in selected_ids)
            citation_rows = [
                dict(row)
                for row in connection.execute(
                    f"""
                    SELECT source_id, target_id, confidence, evidence_json, properties_json
                    FROM edges
                    WHERE relation_type='CITES'
                      AND source_id IN ({placeholders})
                      AND target_id IN ({placeholders})
                    ORDER BY source_id, target_id
                    """,
                    (*selected_ids, *selected_ids),
                )
            ]

    walk_edges = []
    for paper_id in selected_ids:
        if not graph_mode or not verified_by_id[paper_id]:
            continue
        candidates = [
            row
            for row in citation_rows
            if paper_id in {str(row["source_id"]), str(row["target_id"])}
        ]
        if not candidates:
            raise RuntimeError(
                f"verified frozen paper has no in-set CITES relation: {paper_id}"
            )
        relation = candidates[0]
        actual_source = str(relation["source_id"])
        actual_target = str(relation["target_id"])
        other_id = actual_target if actual_source == paper_id else actual_source
        direction = "outgoing" if actual_source == paper_id else "incoming"
        walk_edges.append(
            {
                "source_id": other_id,
                "target_id": paper_id,
                "depth": 1,
                "selection_evidence": [
                    {
                        "feature_type": "direct_citation",
                        "relation_type": "CITES",
                        "label": (
                            f"{paper_id} cites {other_id}"
                            if direction == "outgoing"
                            else f"{other_id} cites {paper_id}"
                        ),
                        "confidence": relation.get("confidence"),
                        "assertion_boundary": "verified_citation_not_semantic_support",
                    }
                ],
                "verified_citation": True,
                "citation_directions": [direction],
                "selection_policy": "frozen_manifest_verified_citation",
            }
        )

    timeline = []
    context_chars = 0
    for rank, paper_id in enumerate(selected_ids, start=1):
        if neo4j_rows is not None:
            paper = dict(neo4j_rows["papers"].get(paper_id) or {})
            if not paper:
                raise RuntimeError(f"paper missing from Neo4j frozen evidence source: {paper_id}")
            claims = list(neo4j_rows["claims"].get(paper_id) or [])[:claim_limit]
        else:
            paper = _paper(connection, paper_id)
            claims = _claims(connection, paper_id, limit=claim_limit)
        cost = _context_char_cost(paper, claims)
        context_chars += cost
        timeline.append(
            {
                **paper,
                "claims": claims,
                "depth": 1 if verified_by_id[paper_id] else 0,
                "path_score": round(1.0 / rank, 6),
                "parent_id": None,
                "seed": not verified_by_id[paper_id],
                "context_cost_chars": cost,
            }
        )
    summary = dict(part.get("trace_summary") or {})
    summary["context_chars_used"] = context_chars
    summary["rehydrated_from_frozen_manifest"] = True
    return {
        "agent_version": "researchkg.frozen_evidence_rehydration.v1",
        "input": {"query": topic.query, "paper_id": None},
        "parameters": {
            "claim_limit": claim_limit,
            "frozen_evidence": True,
            "graph_mode": graph_mode,
        },
        "summary": summary,
        "timeline": timeline,
        "walk_edges": walk_edges,
        "paths": [],
        "boundaries": [
            "Paper order and evidence IDs are frozen by a prior manifest fingerprint.",
            "Direct CITES edges are re-read from the graph database.",
            "A verified citation path does not prove semantic support or intellectual lineage.",
        ],
    }


def _neo4j_frozen_rows(
    client: Neo4jHTTPClient,
    paper_ids: list[str],
) -> dict[str, Any]:
    if not paper_ids:
        raise ValueError("frozen Neo4j evidence IDs are empty")
    paper_rows = client.rows(
        """
        MATCH (paper:Entity)
        WHERE paper.node_id IN $paper_ids AND paper.node_type='paper'
        RETURN paper.node_id AS node_id,paper.label AS label,paper.title AS title,
               paper.year AS year,paper.source AS source,paper.source_url AS source_url,
               paper.properties_json AS properties_json
        ORDER BY paper.node_id
        """,
        {"paper_ids": paper_ids},
    )
    papers: dict[str, dict[str, Any]] = {}
    for row in paper_rows:
        try:
            properties = json.loads(row.get("properties_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            properties = {}
        node_id = str(row["node_id"])
        papers[node_id] = {
            "node_id": node_id,
            "label": row.get("label"),
            "title": row.get("title"),
            "year": row.get("year"),
            "source": row.get("source"),
            "source_url": row.get("source_url"),
            "abstract": str(properties.get("abstract") or ""),
        }
    claim_rows = client.rows(
        """
        MATCH (paper:Entity)-[:ASSERTS]->(claim:Entity)
        WHERE paper.node_id IN $paper_ids
        RETURN paper.node_id AS paper_id,claim.node_id AS claim_id,
               claim.properties_json AS properties_json
        ORDER BY paper.node_id,claim.node_id
        """,
        {"paper_ids": paper_ids},
    )
    claims: dict[str, list[dict[str, Any]]] = {paper_id: [] for paper_id in paper_ids}
    for row in claim_rows:
        try:
            properties = json.loads(row.get("properties_json") or "{}")
        except (TypeError, json.JSONDecodeError):
            properties = {}
        claims.setdefault(str(row["paper_id"]), []).append(
            {
                "claim_id": str(row.get("claim_id") or ""),
                "claim_order": properties.get("claim_order"),
                "claim_text": properties.get("claim_text"),
                "evidence_text": properties.get("evidence_text"),
                "extraction_confidence": properties.get("extraction_confidence"),
            }
        )
    citations = client.rows(
        """
        MATCH (source:Entity)-[citation:CITES]->(target:Entity)
        WHERE source.node_id IN $paper_ids AND target.node_id IN $paper_ids
        RETURN source.node_id AS source_id,target.node_id AS target_id,
               citation.confidence AS confidence
        ORDER BY source.node_id,target.node_id
        """,
        {"paper_ids": paper_ids},
    )
    return {"papers": papers, "claims": claims, "citations": citations}


def run_evidence_only(
    config: dict[str, Any],
    *,
    output_dir: str | Path,
    topic_limit: int = 0,
) -> dict[str, Any]:
    plan = build_plan(config, topic_limit=topic_limit)
    db_path = _resolve_config_path(config, "db_path")
    semantic_model = _resolve_config_path(config, "semantic_model_path")
    graph_params = dict(config.get("graph_parameters") or {})
    semantic_index = SemanticPaperIndex(db_path, model_path=semantic_model)
    manifests = []
    for row in plan["topics"]:
        topic = Topic(**row)
        graph_trace = trace_opinion(
            db_path,
            query=topic.query,
            semantic_index=semantic_index,
            **graph_params,
        )
        flat_trace = flat_retrieval_trace(
            db_path,
            query=topic.query,
            semantic_index=semantic_index,
            max_nodes=int(graph_params.get("max_nodes", 25)),
            claim_limit=int(graph_params.get("claim_limit", 3)),
        )
        manifests.append(evidence_manifest(topic, graph_trace, flat_trace))
    result = {
        "experiment_version": EXPERIMENT_VERSION,
        "mode": "evidence_only",
        "created_at": _utc_now(),
        "plan": plan,
        "manifests": manifests,
        "api_calls": 0,
        "status": "passed",
    }
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    _write_json(output / "evidence_manifest.json", result)
    return result


def run_experiment(
    config: dict[str, Any],
    *,
    generator_client: JSONLLMClient,
    reviewer_client: JSONLLMClient,
    evaluator_client: JSONLLMClient,
    output_dir: str | Path,
    topic_limit: int = 0,
    repetitions_override: int = 0,
    groups_filter: set[str] | None = None,
    max_api_calls_override: int = 0,
    force: bool = False,
) -> dict[str, Any]:
    plan = build_plan(
        config,
        topic_limit=topic_limit,
        repetitions_override=repetitions_override,
        groups_filter=groups_filter,
    )
    limit = max_api_calls_override or int(config.get("max_api_calls") or 0)
    estimated = int(plan["api_call_estimate"]["maximum_calls"])
    if limit <= 0 or estimated > limit:
        raise RuntimeError(
            f"Maximum API calls {estimated} exceed configured hard budget {limit}. "
            "Raise the budget explicitly or reduce topics/groups/repetitions."
        )
    db_path = _resolve_config_path(config, "db_path")
    graph_params = dict(config.get("graph_parameters") or {})
    threshold = float(config.get("publication_threshold") or 85.0)
    frozen_manifest_path = str(config.get("frozen_evidence_manifest_path") or "").strip()
    frozen_by_topic: dict[str, dict[str, Any]] = {}
    frozen_neo4j_client: Neo4jHTTPClient | None = None
    semantic_index: SemanticPaperIndex | None = None
    if frozen_manifest_path:
        manifest_config = {**config, "_frozen_manifest": frozen_manifest_path}
        manifest_path = _resolve_config_path(manifest_config, "_frozen_manifest")
        frozen_report = load_json(manifest_path)
        if frozen_report.get("status") != "passed" or int(frozen_report.get("api_calls") or 0) != 0:
            raise RuntimeError("frozen evidence manifest did not pass zero-API validation")
        frozen_by_topic = {
            str((row.get("topic") or {}).get("topic_id") or ""): row
            for row in frozen_report.get("manifests", [])
        }
        neo4j_env_path = str(config.get("neo4j_env_path") or "").strip()
        if neo4j_env_path:
            neo4j_config = {**config, "_neo4j_env": neo4j_env_path}
            frozen_neo4j_client = Neo4jHTTPClient.from_env_file(
                _resolve_config_path(neo4j_config, "_neo4j_env")
            )
    else:
        semantic_model = _resolve_config_path(config, "semantic_model_path")
        semantic_index = SemanticPaperIndex(db_path, model_path=semantic_model)
    generator = CountingClient(generator_client)
    reviewer = CountingClient(reviewer_client)
    evaluator = CountingClient(evaluator_client)
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, Any]] = []

    for topic_row in plan["topics"]:
        topic = Topic(**topic_row)
        if frozen_by_topic:
            frozen = frozen_by_topic.get(topic.topic_id)
            if frozen is None:
                raise RuntimeError(f"topic missing from frozen evidence manifest: {topic.topic_id}")
            graph_trace, flat_trace = rehydrate_frozen_evidence(
                db_path,
                topic=topic,
                frozen_manifest=frozen,
                claim_limit=int(graph_params.get("claim_limit", 3)),
                neo4j_client=frozen_neo4j_client,
            )
        else:
            assert semantic_index is not None
            graph_trace = trace_opinion(
                db_path,
                query=topic.query,
                semantic_index=semantic_index,
                **graph_params,
            )
            flat_trace = flat_retrieval_trace(
                db_path,
                query=topic.query,
                semantic_index=semantic_index,
                max_nodes=int(graph_params.get("max_nodes", 25)),
                claim_limit=int(graph_params.get("claim_limit", 3)),
            )
        _write_json(
            output / "evidence" / f"{_safe_id(topic.topic_id)}.json",
            evidence_manifest(topic, graph_trace, flat_trace),
        )
        for group_row in plan["groups"]:
            group = Group(**group_row)
            for repetition in range(1, int(plan["repetitions"]) + 1):
                path = output / "runs" / _safe_id(topic.topic_id) / group.group_id / f"repeat_{repetition}.json"
                if path.exists() and not force:
                    records.append(json.loads(path.read_text(encoding="utf-8")))
                    continue
                calls_before = len(generator.calls) + len(reviewer.calls) + len(evaluator.calls)
                started = time.perf_counter()
                record = _execute_group(
                    topic,
                    group,
                    repetition=repetition,
                    graph_trace=graph_trace,
                    flat_trace=flat_trace,
                    generator=generator,
                    reviewer=reviewer,
                    evaluator=evaluator,
                    threshold=threshold,
                    common_evaluator=bool(plan["common_evaluator"]),
                )
                record["duration_seconds"] = round(time.perf_counter() - started, 4)
                all_calls = generator.calls + reviewer.calls + evaluator.calls
                record["api_calls"] = len(all_calls) - calls_before
                record["estimated_tokens"] = sum(
                    int(row["estimated_tokens"]) for row in all_calls[-record["api_calls"] :]
                )
                _write_json(path, record)
                records.append(record)

    summary = aggregate_records(records)
    report = {
        "experiment_version": EXPERIMENT_VERSION,
        "mode": "llm_experiment",
        "created_at": _utc_now(),
        "plan": plan,
        "records": records,
        "summary": summary,
        "actual_api_calls": len(generator.calls) + len(reviewer.calls) + len(evaluator.calls),
        "call_audit": {
            "generator": generator.calls,
            "reviewer": reviewer.calls,
            "evaluator": evaluator.calls,
        },
        "caveats": [
            "Whitelist ID validity is not semantic claim-support precision.",
            "LLM reviewer scores are internal proxies until calibrated against blinded experts.",
            "Character-based token estimates are not provider billing records.",
        ],
    }
    _write_json(output / "experiment_results.json", report)
    _write_csv(output / "experiment_results.csv", records)
    (output / "experiment_report.md").write_text(render_markdown(report), encoding="utf-8")
    return report


def _execute_group(
    topic: Topic,
    group: Group,
    *,
    repetition: int,
    graph_trace: dict[str, Any],
    flat_trace: dict[str, Any],
    generator: CountingClient,
    reviewer: CountingClient,
    evaluator: CountingClient,
    threshold: float,
    common_evaluator: bool,
) -> dict[str, Any]:
    generation_error = ""
    internal_selection: dict[str, Any] | None = None
    if group.method == "prompt_only":
        catalog = _evidence_catalog(graph_trace)
        result = generator.complete_json(
            task=f"kgclr_experiment_{group.group_id}_{topic.topic_id}_{repetition}",
            prompt=_prompt_only_prompt(topic),
        )
        sections = result.output
        missing = _REQUIRED_SECTION_FIELDS - set(sections)
        if missing:
            generation_error = f"missing fields: {sorted(missing)}"
    elif group.method in {"flat_rag", "kg_no_review"}:
        trace = flat_trace if group.method == "flat_rag" else graph_trace
        catalog = _evidence_catalog(trace)
        try:
            generated = generate_literature_review(
                "",
                query=topic.query,
                llm_client=generator,
                trace_report=trace,
            )
            sections = generated["sections"]
        except Exception as exc:
            sections = {}
            generation_error = str(exc)
    else:
        catalog = _evidence_catalog(graph_trace)
        try:
            generated = generate_review_with_peer_review(
                "",
                query=topic.query,
                generator_client=generator,
                reviewer_client=reviewer,
                rounds=group.rounds,
                publication_threshold=threshold,
                trace_report=graph_trace,
            )
            sections = generated["sections"]
            internal_selection = {
                "review_loop": generated["review_loop"],
                "selected_peer_review": generated["selected_peer_review"],
            }
        except Exception as exc:
            sections = {}
            generation_error = str(exc)

    valid_ids = {row["evidence_id"] for row in catalog}
    machine_valid = False
    validation_error = generation_error
    if sections and not generation_error:
        try:
            _validate_llm_sections(sections, valid_ids)
            machine_valid = True
        except Exception as exc:
            validation_error = str(exc)
    audit = _candidate_audit(sections, valid_ids) if sections else {
        "used_evidence_ids": [],
        "used_evidence_count": 0,
        "available_evidence_count": len(valid_ids),
        "evidence_coverage_ratio": 0.0,
        "unsupported_evidence_ids": [],
        "hard_failures": ["empty candidate"],
    }
    evaluation: dict[str, Any] | None = None
    if sections and common_evaluator:
        prompt = _reviewer_prompt(
            sections,
            catalog,
            audit,
            publication_threshold=threshold,
            round_number=0,
        )
        try:
            raw = evaluator.complete_json(
                task=f"kgclr_common_evaluator_{group.group_id}_{topic.topic_id}_{repetition}",
                prompt=prompt,
            )
            evaluation = _normalize_peer_review(
                raw.output,
                publication_threshold=threshold,
                audit=audit,
            )
        except Exception as exc:
            evaluation = {
                "score_total": 0.0,
                "subscores": {},
                "hard_failures": [f"common evaluator invalid: {exc}"],
                "publishable": False,
                "decision": "revise",
            }
    metrics = candidate_metrics(sections, catalog, audit, evaluation)
    return {
        "experiment_version": EXPERIMENT_VERSION,
        "topic": topic.__dict__,
        "group": group.__dict__,
        "repetition": repetition,
        "machine_valid": machine_valid,
        "validation_error": validation_error,
        "evidence_fingerprint": _catalog_fingerprint(catalog),
        "candidate_audit": audit,
        "evaluation": evaluation,
        "internal_selection": internal_selection,
        "metrics": metrics,
        "sections": sections,
    }


def candidate_metrics(
    sections: dict[str, Any],
    catalog: list[dict[str, Any]],
    audit: dict[str, Any],
    evaluation: dict[str, Any] | None,
) -> dict[str, Any]:
    serialized = json.dumps(sections, ensure_ascii=False)
    mentions = _CITATION_PATTERN.findall(serialized)
    used = set(audit.get("used_evidence_ids") or [])
    lookup = {row["evidence_id"]: row for row in catalog}
    verified_used = sum(bool(lookup[value].get("verified_citation")) for value in used if value in lookup)
    unsupported = len(audit.get("unsupported_evidence_ids") or [])
    denominator = max(1, len(set(mentions)))
    hard_failures = (evaluation or {}).get("hard_failures") or audit.get("hard_failures") or []
    return {
        "citation_mentions": len(mentions),
        "unique_evidence_ids_used": len(used),
        "evidence_coverage_ratio": float(audit.get("evidence_coverage_ratio") or 0.0),
        "unsupported_evidence_id_count": unsupported,
        "unsupported_evidence_id_rate": round(unsupported / denominator, 6),
        "verified_citation_usage_count": verified_used,
        "verified_citation_usage_share": round(verified_used / max(1, len(used)), 6),
        "evaluation_score_total": float((evaluation or {}).get("score_total") or 0.0),
        "reviewer_subscores": (evaluation or {}).get("subscores") or {},
        "hard_failure_count": len(hard_failures),
        "publishable_without_hard_failure": bool((evaluation or {}).get("publishable")),
        "boundary_statement_present": (
            ("直接引用" in serialized or "direct citation" in serialized.lower())
            and ("检索相关" in serialized or "retrieval" in serialized.lower())
        ),
        "semantic_claim_support_status": "requires_blinded_human_review",
    }


def aggregate_records(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        groups.setdefault(record["group"]["group_id"], []).append(record)
    output = []
    for group_id, rows in sorted(groups.items()):
        metrics = [row["metrics"] for row in rows]
        scores = [float(row["evaluation"]["score_total"]) for row in rows if row.get("evaluation")]
        output.append(
            {
                "group_id": group_id,
                "label": rows[0]["group"]["label"],
                "runs": len(rows),
                "machine_valid_rate": round(sum(bool(row["machine_valid"]) for row in rows) / len(rows), 6),
                "mean_evaluation_score": round(statistics.fmean(scores), 3) if scores else None,
                "median_evaluation_score": round(statistics.median(scores), 3) if scores else None,
                "mean_evidence_coverage": round(
                    statistics.fmean(float(row["evidence_coverage_ratio"]) for row in metrics), 6
                ),
                "unsupported_evidence_id_rate": round(
                    statistics.fmean(float(row["unsupported_evidence_id_rate"]) for row in metrics), 6
                ),
                "hard_failure_rate": round(
                    sum(int(row["hard_failure_count"]) > 0 for row in metrics) / len(metrics), 6
                ),
                "publishable_without_hard_failure_rate": round(
                    sum(bool(row["publishable_without_hard_failure"]) for row in metrics) / len(metrics), 6
                ),
                "mean_api_calls": round(statistics.fmean(int(row.get("api_calls") or 0) for row in rows), 3),
                "mean_duration_seconds": round(
                    statistics.fmean(float(row.get("duration_seconds") or 0.0) for row in rows), 3
                ),
                "estimated_tokens": sum(int(row.get("estimated_tokens") or 0) for row in rows),
            }
        )
    return output


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        "# KGCLR 多主题对比与消融实验结果",
        "",
        "> 模型评分为内部代理指标，不等同于专家盲评或期刊审稿。",
        "",
        "| 组别 | 运行数 | 机器有效率 | 平均内部评分 | 平均证据覆盖 | 硬失败率 | 无硬失败达标率 | 平均API调用 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for row in report["summary"]:
        score = "—" if row["mean_evaluation_score"] is None else f"{row['mean_evaluation_score']:.2f}"
        lines.append(
            f"| {row['label']} | {row['runs']} | {row['machine_valid_rate']:.1%} | {score} | "
            f"{row['mean_evidence_coverage']:.1%} | {row['hard_failure_rate']:.1%} | "
            f"{row['publishable_without_hard_failure_rate']:.1%} | {row['mean_api_calls']:.1f} |"
        )
    lines.extend(
        [
            "",
            "## 必须保留的解释边界",
            "",
            "- 证据ID位于白名单，只能证明引文可定位，不能自动证明句子在语义上得到支持。",
            "- claim_support_precision、跨文献综合完整度和专家—Agent一致性必须由盲评数据计算。",
            "- estimated_tokens由字符数近似，不是服务商账单。",
            "",
        ]
    )
    return "\n".join(lines)


def _prompt_only_prompt(topic: Topic) -> str:
    return (
        "你是一名中文社会科学文献综述写作者。只根据模型已有知识围绕给定主题生成结构化综述，"
        "不得虚构文献编号，也不要输出[P数字]引用。本组是无检索证据基线，其目的不是获得高分。"
        "输出JSON字段严格为：title(string), overview(string), scope_and_method(string), "
        "key_findings(array of strings), thematic_synthesis(array of {title,narrative,citations}), "
        "development_stages(array of {title,period,narrative,citations}), debates(array of {narrative,citations}), "
        "research_gaps(array of strings), conclusions(string), limitations(array of strings)。"
        "所有citations数组必须为空。不要输出Markdown或解释。\n"
        f"主题：{topic.query}\n范围：{topic.review_scope}"
    )


def _manifest_for_catalog(catalog: list[dict[str, Any]], trace: dict[str, Any]) -> dict[str, Any]:
    return {
        "fingerprint": _catalog_fingerprint(catalog),
        "evidence_summary": _evidence_summary(catalog),
        "trace_summary": trace["summary"],
        "papers": [
            {
                "evidence_id": row["evidence_id"],
                "paper_id": row["paper_id"],
                "title": row["title"],
                "year": row["year"],
                "verified_citation": bool(row.get("verified_citation")),
            }
            for row in catalog
        ],
    }


def _catalog_fingerprint(catalog: list[dict[str, Any]]) -> str:
    payload = [
        {
            "evidence_id": row["evidence_id"],
            "paper_id": row["paper_id"],
            "title": row["title"],
            "year": row["year"],
            "verified_citation": bool(row.get("verified_citation")),
        }
        for row in catalog
    ]
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def _estimated_tokens(prompt: str, output: str) -> int:
    return max(1, round((len(prompt) + len(output)) / 2.2))


def _resolve_config_path(config: dict[str, Any], key: str) -> Path:
    value = str(config.get(key) or "")
    if not value:
        raise ValueError(f"missing config path: {key}")
    path = Path(os.path.expandvars(value)).expanduser()
    if not path.is_absolute():
        base = Path(str(config.get("_config_dir") or "."))
        path = base / path
    return path.resolve()


def _safe_id(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", value)


def _utc_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def _write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def _write_csv(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "topic_id",
        "query",
        "group_id",
        "method",
        "repetition",
        "machine_valid",
        "evaluation_score_total",
        "evidence_coverage_ratio",
        "unsupported_evidence_id_rate",
        "hard_failure_count",
        "publishable_without_hard_failure",
        "verified_citation_usage_share",
        "api_calls",
        "duration_seconds",
        "estimated_tokens",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in records:
            metric = row["metrics"]
            writer.writerow(
                {
                    "topic_id": row["topic"]["topic_id"],
                    "query": row["topic"]["query"],
                    "group_id": row["group"]["group_id"],
                    "method": row["group"]["method"],
                    "repetition": row["repetition"],
                    "machine_valid": row["machine_valid"],
                    "evaluation_score_total": metric["evaluation_score_total"],
                    "evidence_coverage_ratio": metric["evidence_coverage_ratio"],
                    "unsupported_evidence_id_rate": metric["unsupported_evidence_id_rate"],
                    "hard_failure_count": metric["hard_failure_count"],
                    "publishable_without_hard_failure": metric["publishable_without_hard_failure"],
                    "verified_citation_usage_share": metric["verified_citation_usage_share"],
                    "api_calls": row.get("api_calls"),
                    "duration_seconds": row.get("duration_seconds"),
                    "estimated_tokens": row.get("estimated_tokens"),
                }
            )
