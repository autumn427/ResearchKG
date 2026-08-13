from __future__ import annotations

import json
import math
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from fileio import iter_jsonl
from opinion_trace_agent import trace_opinion
from citation_pagerank import citation_pagerank_status
from semantic_index import SemanticPaperIndex, semantic_index_status
from reference_reattachment import reattach_references_in_connection


EVALUATION_VERSION = "researchkg.system_evaluation.v3"
DEFAULT_CITATION_COVERAGE_GATE = 0.285
DEFAULT_CITATION_DELIVERY_TARGET = 0.30


def _connect(db_path: str | Path) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def _table_exists(connection: sqlite3.Connection, table: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _ratio(numerator: int | float, denominator: int | float) -> float:
    return round(float(numerator) / float(denominator), 6) if denominator else 0.0


def _mean(values: Iterable[float]) -> float | None:
    values = list(values)
    return round(sum(values) / len(values), 6) if values else None


def _reference_type(raw_reference: str) -> str:
    """Classify bibliography media without treating non-paper works as resolver failures."""
    normalized = unicodedata.normalize("NFKC", raw_reference or "").upper()
    match = re.search(r"\[(EB/OL|DB/OL|J|M|N|D|C|R|A)\]", normalized)
    marker = match.group(1) if match else ""
    return {
        "J": "journal_article",
        "M": "book",
        "N": "newspaper",
        "D": "thesis",
        "C": "conference_paper",
        "R": "report",
        "A": "book_section",
        "EB/OL": "web_resource",
        "DB/OL": "web_resource",
    }.get(marker, "web_resource" if re.search(r"https?://|www\.", normalized) else "unknown")


def operational_quality_report(
    db_path: str | Path,
    *,
    citation_coverage_gate: float = DEFAULT_CITATION_COVERAGE_GATE,
    citation_delivery_target: float = DEFAULT_CITATION_DELIVERY_TARGET,
) -> dict[str, Any]:
    if not 0.0 <= citation_coverage_gate <= 1.0:
        raise ValueError("citation_coverage_gate must be between 0 and 1")
    if not 0.0 <= citation_delivery_target <= 1.0:
        raise ValueError("citation_delivery_target must be between 0 and 1")
    connection = _connect(db_path)
    try:
        papers = int(
            connection.execute("SELECT COUNT(*) FROM nodes WHERE node_type='paper'").fetchone()[0]
        )
        nodes = int(connection.execute("SELECT COUNT(*) FROM nodes").fetchone()[0])
        edges = int(connection.execute("SELECT COUNT(*) FROM edges").fetchone()[0])
        orphan_sources = int(
            connection.execute(
                "SELECT COUNT(*) FROM edges e LEFT JOIN nodes n ON n.node_id=e.source_id WHERE n.node_id IS NULL"
            ).fetchone()[0]
        )
        orphan_targets = int(
            connection.execute(
                "SELECT COUNT(*) FROM edges e LEFT JOIN nodes n ON n.node_id=e.target_id WHERE n.node_id IS NULL"
            ).fetchone()[0]
        )
        semantic = semantic_index_status(db_path, connection=connection)
        pagerank = citation_pagerank_status(db_path)

        citation: dict[str, Any] = {"available": False}
        if _table_exists(connection, "citation_resolution_audit"):
            status_counts = {
                str(row["status"]): int(row["total"])
                for row in connection.execute(
                    "SELECT status,COUNT(*) AS total FROM citation_resolution_audit GROUP BY status"
                )
            }
            citation_edges = int(
                connection.execute("SELECT COUNT(*) FROM edges WHERE relation_type='CITES'").fetchone()[0]
            )
            papers_in_network = int(
                connection.execute(
                    """
                    SELECT COUNT(DISTINCT paper_id) FROM (
                      SELECT source_id AS paper_id FROM edges WHERE relation_type='CITES'
                      UNION SELECT target_id AS paper_id FROM edges WHERE relation_type='CITES'
                    )
                    """
                ).fetchone()[0]
            )
            missing_raw = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM edges
                    WHERE relation_type='CITES'
                      AND COALESCE(json_extract(evidence_json,'$.matches[0].raw_reference'),'')=''
                    """
                ).fetchone()[0]
            )
            chronology = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM edges e
                    JOIN nodes source ON source.node_id=e.source_id
                    JOIN nodes target ON target.node_id=e.target_id
                    WHERE e.relation_type='CITES' AND source.year IS NOT NULL AND target.year IS NOT NULL
                      AND target.year>source.year
                    """
                ).fetchone()[0]
            )
            source_records = (
                int(connection.execute("SELECT COUNT(*) FROM citation_source_records").fetchone()[0])
                if _table_exists(connection, "citation_source_records")
                else 0
            )
            resolved = status_counts.get("resolved", 0)
            audited = sum(status_counts.values())
            provisional_nodes = int(
                connection.execute(
                    "SELECT COUNT(*) FROM nodes WHERE node_type='referenced_work' AND source='zszwx_reference'"
                ).fetchone()[0]
            )
            provisional_edges = int(
                connection.execute(
                    "SELECT COUNT(*) FROM edges WHERE relation_type='REFERENCES_WORK'"
                ).fetchone()[0]
            )
            provisional_mentions = int(
                connection.execute(
                    """
                    SELECT COALESCE(SUM(json_array_length(json_extract(evidence_json,'$.matches'))),0)
                    FROM edges WHERE relation_type='REFERENCES_WORK'
                    """
                ).fetchone()[0]
            )
            by_type: dict[str, Counter[str]] = defaultdict(Counter)
            for row in connection.execute(
                "SELECT status,raw_reference FROM citation_resolution_audit"
            ):
                reference_type = _reference_type(str(row["raw_reference"] or ""))
                by_type[reference_type]["audited"] += 1
                by_type[reference_type][str(row["status"])] += 1
            reference_types = {
                reference_type: {
                    "audited": counts["audited"],
                    "resolved": counts["resolved"],
                    "resolution_rate": _ratio(counts["resolved"], counts["audited"]),
                }
                for reference_type, counts in sorted(by_type.items())
            }
            journal_counts = by_type.get("journal_article", Counter())
            reattachment = reattach_references_in_connection(connection, apply=False)
            reattachment_runs = (
                int(
                    connection.execute(
                        "SELECT COUNT(*) FROM reference_reattachment_runs"
                    ).fetchone()[0]
                )
                if _table_exists(connection, "reference_reattachment_runs")
                else 0
            )
            citation = {
                "available": True,
                "source_records": source_records,
                "source_paper_coverage": _ratio(source_records, papers),
                "audited_references": audited,
                "status_counts": status_counts,
                "resolved_reference_rate": _ratio(resolved, audited),
                "provisional_reference_nodes": provisional_nodes,
                "provisional_reference_edges": provisional_edges,
                "provisional_reference_mentions": provisional_mentions,
                "bibliography_graph_coverage": _ratio(
                    resolved + provisional_mentions, audited
                ),
                "reference_types": reference_types,
                "journal_article_resolution_rate": _ratio(
                    journal_counts["resolved"], journal_counts["audited"]
                ),
                "citation_edges": citation_edges,
                "papers_in_network": papers_in_network,
                "paper_network_coverage": _ratio(papers_in_network, papers),
                "edges_missing_raw_evidence": missing_raw,
                "raw_evidence_coverage": _ratio(citation_edges - missing_raw, citation_edges),
                "chronology_violations": chronology,
                "reference_reattachment": {
                    "available": bool(reattachment.get("available")),
                    "safe_backlog_edges": int(reattachment.get("eligible_edges") or 0),
                    "duplicate_title_blocks": int(
                        reattachment.get("blocked_duplicate_title") or 0
                    ),
                    "year_mismatch_blocks": int(
                        reattachment.get("blocked_year_mismatch") or 0
                    ),
                    "chronology_blocks": int(
                        reattachment.get("blocked_chronology") or 0
                    ),
                    "applied_runs": reattachment_runs,
                },
            }

        dimensions: dict[str, Any] = {"available": False}
        if _table_exists(connection, "paper_dimension_labels"):
            labels = int(
                connection.execute(
                    "SELECT COUNT(*) FROM paper_dimension_labels WHERE status='active'"
                ).fetchone()[0]
            )
            labeled_papers = int(
                connection.execute(
                    "SELECT COUNT(DISTINCT paper_id) FROM paper_dimension_labels WHERE status='active'"
                ).fetchone()[0]
            )
            missing_evidence = int(
                connection.execute(
                    """
                    SELECT COUNT(*) FROM paper_dimension_labels WHERE status='active' AND
                      (evidence_text='' OR evidence_path='' OR rule_id='' OR content_sha256='')
                    """
                ).fetchone()[0]
            )
            dimensions = {
                "available": True,
                "active_labels": labels,
                "labeled_papers": labeled_papers,
                "paper_coverage": _ratio(labeled_papers, papers),
                "labels_missing_evidence": missing_evidence,
                "evidence_coverage": _ratio(labels - missing_evidence, labels),
            }

        entity_resolution: dict[str, Any] = {"available": False}
        if _table_exists(connection, "entity_resolution_candidates"):
            candidate_counts = {
                str(row["status"]): int(row["total"])
                for row in connection.execute(
                    "SELECT status,COUNT(*) AS total FROM entity_resolution_candidates GROUP BY status"
                )
            }
            assessment_counts: dict[str, int] = {}
            outcome_counts: dict[str, int] = {}
            active_candidates = sum(
                count for status, count in candidate_counts.items() if status != "obsolete"
            )
            if _table_exists(connection, "entity_resolution_current_outcomes") and _table_exists(
                connection, "entity_resolution_outcomes"
            ):
                outcome_counts = {
                    str(row["outcome"]): int(row["total"])
                    for row in connection.execute(
                        """
                        SELECT outcome.outcome,COUNT(*) AS total
                        FROM entity_resolution_current_outcomes AS current
                        JOIN entity_resolution_outcomes AS outcome
                          ON outcome.outcome_id=current.outcome_id
                        JOIN entity_resolution_candidates AS candidate
                          ON candidate.candidate_id=current.candidate_id
                        WHERE candidate.status<>'obsolete'
                        GROUP BY outcome.outcome
                        """
                    )
                }
            elif _table_exists(connection, "entity_resolution_assessments"):
                assessment_counts = {
                    str(row["assessment"]): int(row["total"])
                    for row in connection.execute(
                        """
                        SELECT a.assessment,COUNT(*) AS total
                        FROM entity_resolution_assessments a
                        JOIN entity_resolution_candidates c ON c.candidate_id=a.candidate_id
                        WHERE c.status='pending' GROUP BY a.assessment
                        """
                    )
                }
            reviewed_or_assessed = (
                sum(outcome_counts.values())
                if outcome_counts
                else candidate_counts.get("accepted", 0)
                + candidate_counts.get("rejected", 0)
                + sum(assessment_counts.values())
            )
            entity_resolution = {
                "available": True,
                "candidate_counts": candidate_counts,
                "assessment_counts": assessment_counts,
                "outcome_counts": outcome_counts,
                "resolution_coverage": _ratio(reviewed_or_assessed, active_candidates),
                "review_coverage": _ratio(reviewed_or_assessed, active_candidates),
                "canonical_links": int(
                    connection.execute("SELECT COUNT(*) FROM entity_canonical_map").fetchone()[0]
                )
                if _table_exists(connection, "entity_canonical_map")
                else 0,
            }

        claims = {
            "claim_mentions": int(connection.execute("SELECT COUNT(*) FROM claim_mentions").fetchone()[0])
            if _table_exists(connection, "claim_mentions")
            else 0,
            "paper_relation_scores": int(
                connection.execute("SELECT COUNT(*) FROM paper_relation_scores").fetchone()[0]
            )
            if _table_exists(connection, "paper_relation_scores")
            else 0,
            "claim_relation_scores": int(
                connection.execute("SELECT COUNT(*) FROM claim_relation_scores").fetchone()[0]
            )
            if _table_exists(connection, "claim_relation_scores")
            else 0,
            "claim_nodes": int(
                connection.execute(
                    "SELECT COUNT(*) FROM nodes WHERE node_type='claim'"
                ).fetchone()[0]
            ),
            "assertion_edges": int(
                connection.execute(
                    "SELECT COUNT(*) FROM edges WHERE relation_type='ASSERTS'"
                ).fetchone()[0]
            ),
        }
        claims["materialization_coverage"] = _ratio(
            claims["claim_nodes"], claims["claim_mentions"]
        )
        graph = {
            "nodes": nodes,
            "edges": edges,
            "papers": papers,
            "orphan_sources": orphan_sources,
            "orphan_targets": orphan_targets,
        }
        citation_coverage = float(citation.get("paper_network_coverage") or 0.0)
        delivery_required_papers = math.ceil(citation_delivery_target * papers)
        citation["coverage_policy"] = {
            "operational_gate": citation_coverage_gate,
            "delivery_target": citation_delivery_target,
            "operational_gate_met": citation_coverage >= citation_coverage_gate,
            "delivery_target_met": citation_coverage >= citation_delivery_target,
            "delivery_required_papers": delivery_required_papers,
            "delivery_remaining_papers": max(
                0, delivery_required_papers - int(citation.get("papers_in_network") or 0)
            ),
        }
        gates = {
            "graph_integrity": orphan_sources == 0 and orphan_targets == 0,
            "semantic_index_coverage_99pct": bool(semantic.get("available"))
            and float(semantic.get("coverage_ratio") or 0.0) >= 0.99,
            "citation_raw_evidence_100pct": bool(citation.get("available"))
            and citation.get("edges_missing_raw_evidence") == 0,
            "citation_chronology_clean": bool(citation.get("available"))
            and citation.get("chronology_violations") == 0,
            "citation_network_coverage_gate": bool(citation.get("available"))
            and citation_coverage >= citation_coverage_gate,
            "citation_reattachment_backlog_clean": bool(
                citation.get("reference_reattachment", {}).get("available")
            )
            and citation.get("reference_reattachment", {}).get("safe_backlog_edges") == 0,
            "citation_pagerank_ready": bool(pagerank.get("available"))
            and float(pagerank.get("coverage_ratio") or 0.0) >= 1.0
            and bool((pagerank.get("latest_run") or {}).get("converged"))
            and bool(pagerank.get("fresh")),
            "dimension_evidence_100pct": bool(dimensions.get("available"))
            and dimensions.get("labels_missing_evidence") == 0,
            "entity_resolution_coverage_100pct": bool(entity_resolution.get("available"))
            and float(entity_resolution.get("resolution_coverage") or 0.0) >= 1.0,
            "claim_graph_materialization_100pct": claims["claim_mentions"] > 0
            and float(claims["materialization_coverage"]) >= 1.0
            and claims["assertion_edges"] >= claims["claim_nodes"],
        }
        return {
            "graph": graph,
            "semantic_index": semantic,
            "citations": citation,
            "citation_pagerank": pagerank,
            "dimensions": dimensions,
            "entity_resolution": entity_resolution,
            "claims_and_agent": claims,
            "quality_gates": gates,
            "passed_gates": sum(gates.values()),
            "total_gates": len(gates),
        }
    finally:
        connection.close()


def _ndcg(ranked_ids: list[str], relevant: set[str]) -> float:
    dcg = sum(
        1.0 / math.log2(rank + 1)
        for rank, paper_id in enumerate(ranked_ids, start=1)
        if paper_id in relevant
    )
    ideal = sum(1.0 / math.log2(rank + 1) for rank in range(1, min(len(relevant), len(ranked_ids)) + 1))
    return round(dcg / ideal, 6) if ideal else 0.0


def evaluate_gold_cases(
    db_path: str | Path,
    gold_path: str | Path,
    *,
    semantic_model_path: str | Path | None = None,
    retrieval_k: int = 10,
    agent_depth: int = 2,
    agent_branching: int = 4,
    agent_max_nodes: int = 25,
) -> dict[str, Any]:
    cases = list(iter_jsonl(gold_path))
    needs_semantic = any(case.get("task") in {"retrieval", "agent_trace"} for case in cases)
    semantic_index = (
        SemanticPaperIndex(db_path, model_path=semantic_model_path)
        if needs_semantic and semantic_model_path is not None
        else None
    )
    connection = _connect(db_path)
    results: list[dict[str, Any]] = []
    try:
        for case in cases:
            task = str(case.get("task") or "")
            case_id = str(case.get("case_id") or f"case:{len(results) + 1}")
            if task == "retrieval":
                if semantic_index is None:
                    results.append({"case_id": case_id, "task": task, "status": "skipped", "reason": "semantic_model_required"})
                    continue
                k = int(case.get("k") or retrieval_k)
                rows = semantic_index.search_query(str(case["query"]), limit=k, connection=connection)
                ranked = [str(row["node_id"]) for row in rows]
                retrieval_version = (
                    str(rows[0].get("query_retrieval_version") or "unknown")
                    if rows
                    else None
                )
                relevant = {str(value) for value in case.get("relevant_paper_ids", [])}
                hits = [paper_id for paper_id in ranked if paper_id in relevant]
                first_rank = next((rank for rank, paper_id in enumerate(ranked, start=1) if paper_id in relevant), None)
                results.append(
                    {
                        "case_id": case_id,
                        "task": task,
                        "status": "evaluated",
                        "query": case["query"],
                        "k": k,
                        "retrieval_version": retrieval_version,
                        "ranked_paper_ids": ranked,
                        "hits": hits,
                        "precision_at_k": _ratio(len(hits), k),
                        "recall_at_k": _ratio(len(hits), len(relevant)),
                        "reciprocal_rank": round(1.0 / first_rank, 6) if first_rank else 0.0,
                        "ndcg_at_k": _ndcg(ranked, relevant),
                    }
                )
            elif task == "citation_resolution":
                row = connection.execute(
                    """
                    SELECT status,target_paper_id,match_method,confidence
                    FROM citation_resolution_audit
                    WHERE source_paper_id=? AND raw_reference=?
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (case["source_paper_id"], case["raw_reference"]),
                ).fetchone()
                expected_target = case.get("expected_target_paper_id")
                predicted_target = row["target_paper_id"] if row else None
                expected_status = str(case.get("expected_status") or ("resolved" if expected_target else "unresolved"))
                predicted_status = str(row["status"]) if row else "missing"
                results.append(
                    {
                        "case_id": case_id,
                        "task": task,
                        "status": "evaluated",
                        "expected_status": expected_status,
                        "predicted_status": predicted_status,
                        "expected_target_paper_id": expected_target,
                        "predicted_target_paper_id": predicted_target,
                        "correct": predicted_status == expected_status and predicted_target == expected_target,
                        "match_method": row["match_method"] if row else None,
                    }
                )
            elif task == "entity_resolution":
                if _table_exists(connection, "entity_resolution_current_outcomes") and _table_exists(
                    connection, "entity_resolution_outcomes"
                ):
                    row = connection.execute(
                        """
                        SELECT candidate.status,outcome.outcome
                        FROM entity_resolution_candidates AS candidate
                        LEFT JOIN entity_resolution_current_outcomes AS current
                          ON current.candidate_id=candidate.candidate_id
                        LEFT JOIN entity_resolution_outcomes AS outcome
                          ON outcome.outcome_id=current.outcome_id
                        WHERE candidate.candidate_id=?
                        """,
                        (case["candidate_id"],),
                    ).fetchone()
                else:
                    row = connection.execute(
                        "SELECT status,NULL AS outcome FROM entity_resolution_candidates WHERE candidate_id=?",
                        (case["candidate_id"],),
                    ).fetchone()
                status = str(row["status"]) if row else "missing"
                outcome = str(row["outcome"] or "") if row else ""
                predicted = {
                    "canonicalized": "merge",
                    "different_entity": "reject",
                    "insufficient": "defer",
                }.get(
                    outcome,
                    {
                        "accepted": "merge",
                        "canonicalized": "merge",
                        "rejected": "reject",
                        "pending": "defer",
                        "separated": "defer",
                    }.get(status, status),
                )
                expected = str(case["expected_decision"])
                results.append(
                    {
                        "case_id": case_id,
                        "task": task,
                        "status": "evaluated",
                        "expected_decision": expected,
                        "predicted_decision": predicted,
                        "resolution_outcome": outcome or None,
                        "correct": predicted == expected,
                    }
                )
            elif task == "dimension_labels":
                rows = connection.execute(
                    """
                    SELECT dimension_type,label FROM paper_dimension_labels
                    WHERE paper_id=? AND status='active'
                    """,
                    (case["paper_id"],),
                ).fetchall()
                predicted = {(str(row["dimension_type"]), str(row["label"])) for row in rows}
                required = {(str(row["dimension_type"]), str(row["label"])) for row in case.get("required_labels", [])}
                forbidden = {(str(row["dimension_type"]), str(row["label"])) for row in case.get("forbidden_labels", [])}
                missing = sorted(required - predicted)
                violations = sorted(forbidden & predicted)
                results.append(
                    {
                        "case_id": case_id,
                        "task": task,
                        "status": "evaluated",
                        "paper_id": case["paper_id"],
                        "required_recall": _ratio(len(required) - len(missing), len(required)),
                        "missing_required": missing,
                        "forbidden_violations": violations,
                        "correct": not missing and not violations,
                    }
                )
            elif task == "agent_trace":
                if semantic_index is None:
                    results.append({"case_id": case_id, "task": task, "status": "skipped", "reason": "semantic_model_required"})
                    continue
                report = trace_opinion(
                    db_path,
                    query=case.get("query"),
                    paper_id=case.get("paper_id"),
                    depth=int(case.get("depth") or agent_depth),
                    branching=int(case.get("branching") or agent_branching),
                    max_nodes=int(case.get("max_nodes") or agent_max_nodes),
                    connection=connection,
                    semantic_index=semantic_index,
                )
                selected = {str(row["node_id"]) for row in report.get("timeline", [])}
                required = {str(value) for value in case.get("required_paper_ids", [])}
                verified_edges = [row for row in report.get("walk_edges", []) if row.get("verified_citation")]
                faithful = 0
                for edge in verified_edges:
                    exists = connection.execute(
                        """
                        SELECT 1 FROM edges WHERE relation_type='CITES' AND
                          ((source_id=? AND target_id=?) OR (source_id=? AND target_id=?)) LIMIT 1
                        """,
                        (edge["source_id"], edge["target_id"], edge["target_id"], edge["source_id"]),
                    ).fetchone()
                    faithful += int(exists is not None)
                walk_edges = report.get("walk_edges", [])
                with_evidence = sum(bool(row.get("selection_evidence")) for row in walk_edges)
                pagerank_ranked = sum(
                    row.get("citation_pagerank_score") is not None
                    for row in verified_edges
                )
                results.append(
                    {
                        "case_id": case_id,
                        "task": task,
                        "status": "evaluated",
                        "query": case.get("query"),
                        "required_paper_recall": _ratio(len(selected & required), len(required)),
                        "missing_required_papers": sorted(required - selected),
                        "selected_papers": len(selected),
                        "verified_citation_edges": len(verified_edges),
                        "citation_faithfulness": _ratio(faithful, len(verified_edges)) if verified_edges else 1.0,
                        "selection_evidence_coverage": _ratio(with_evidence, len(walk_edges)) if walk_edges else 1.0,
                        "citation_pagerank_coverage": _ratio(
                            pagerank_ranked, len(verified_edges)
                        )
                        if verified_edges
                        else 1.0,
                        "boundary_present": bool(report.get("boundaries")),
                    }
                )
            else:
                results.append({"case_id": case_id, "task": task or "unknown", "status": "skipped", "reason": "unknown_task"})
    finally:
        connection.close()

    by_task: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in results:
        if row.get("status") == "evaluated":
            by_task[str(row["task"])].append(row)
    task_metrics: dict[str, Any] = {}
    if by_task.get("retrieval"):
        rows = by_task["retrieval"]
        task_metrics["retrieval"] = {
            "cases": len(rows),
            "retrieval_versions": sorted(
                {
                    str(row["retrieval_version"])
                    for row in rows
                    if row.get("retrieval_version")
                }
            ),
            "macro_precision_at_k": _mean(row["precision_at_k"] for row in rows),
            "macro_recall_at_k": _mean(row["recall_at_k"] for row in rows),
            "mean_reciprocal_rank": _mean(row["reciprocal_rank"] for row in rows),
            "macro_ndcg_at_k": _mean(row["ndcg_at_k"] for row in rows),
        }
    if by_task.get("citation_resolution"):
        rows = by_task["citation_resolution"]
        positives = [row for row in rows if row["expected_status"] == "resolved"]
        negatives = [row for row in rows if row["expected_status"] != "resolved"]
        true_positives = sum(
            row["predicted_status"] == "resolved"
            and row["predicted_target_paper_id"] == row["expected_target_paper_id"]
            for row in positives
        )
        false_positives = sum(
            row["predicted_status"] == "resolved"
            and not (
                row["expected_status"] == "resolved"
                and row["predicted_target_paper_id"] == row["expected_target_paper_id"]
            )
            for row in rows
        )
        false_negatives = len(positives) - true_positives
        precision = _ratio(true_positives, true_positives + false_positives)
        recall = _ratio(true_positives, true_positives + false_negatives)
        task_metrics["citation_resolution"] = {
            "cases": len(rows),
            "positive_cases": len(positives),
            "negative_cases": len(negatives),
            "exact_case_accuracy": _ratio(
                sum(bool(row["correct"]) for row in rows), len(rows)
            ),
            "resolved_precision": precision,
            "resolved_recall": recall,
            "resolved_f1": round(2 * precision * recall / (precision + recall), 6)
            if precision + recall
            else 0.0,
            "false_positives": false_positives,
            "false_negatives": false_negatives,
        }
    if by_task.get("entity_resolution"):
        rows = by_task["entity_resolution"]
        task_metrics["entity_resolution"] = {
            "cases": len(rows),
            "accuracy": _ratio(sum(bool(row["correct"]) for row in rows), len(rows)),
        }
    if by_task.get("dimension_labels"):
        rows = by_task["dimension_labels"]
        task_metrics["dimension_labels"] = {
            "cases": len(rows),
            "macro_required_recall": _mean(row["required_recall"] for row in rows),
            "cases_with_forbidden_violation": sum(bool(row["forbidden_violations"]) for row in rows),
            "exact_case_accuracy": _ratio(sum(bool(row["correct"]) for row in rows), len(rows)),
        }
    if by_task.get("agent_trace"):
        rows = by_task["agent_trace"]
        task_metrics["agent_trace"] = {
            "cases": len(rows),
            "macro_required_paper_recall": _mean(row["required_paper_recall"] for row in rows),
            "citation_faithfulness": _mean(row["citation_faithfulness"] for row in rows),
            "selection_evidence_coverage": _mean(row["selection_evidence_coverage"] for row in rows),
            "citation_pagerank_coverage": _mean(
                row["citation_pagerank_coverage"] for row in rows
            ),
            "boundary_coverage": _ratio(sum(bool(row["boundary_present"]) for row in rows), len(rows)),
        }
    return {
        "gold_path": str(Path(gold_path)),
        "cases": len(cases),
        "evaluated_cases": sum(row.get("status") == "evaluated" for row in results),
        "skipped_cases": sum(row.get("status") == "skipped" for row in results),
        "task_metrics": task_metrics,
        "case_results": results,
    }


def evaluate_researchkg(
    db_path: str | Path,
    *,
    gold_path: str | Path | None = None,
    semantic_model_path: str | Path | None = None,
    retrieval_k: int = 10,
    agent_depth: int = 2,
    agent_branching: int = 4,
    agent_max_nodes: int = 25,
    citation_coverage_gate: float = DEFAULT_CITATION_COVERAGE_GATE,
    citation_delivery_target: float = DEFAULT_CITATION_DELIVERY_TARGET,
) -> dict[str, Any]:
    report = {
        "schema_version": EVALUATION_VERSION,
        "operational_quality": operational_quality_report(
            db_path,
            citation_coverage_gate=citation_coverage_gate,
            citation_delivery_target=citation_delivery_target,
        ),
        "gold_evaluation": None,
    }
    if gold_path is not None:
        report["gold_evaluation"] = evaluate_gold_cases(
            db_path,
            gold_path,
            semantic_model_path=semantic_model_path,
            retrieval_k=retrieval_k,
            agent_depth=agent_depth,
            agent_branching=agent_branching,
            agent_max_nodes=agent_max_nodes,
        )
    return report


def render_evaluation_markdown(report: dict[str, Any]) -> str:
    quality = report["operational_quality"]
    lines = [
        "# ResearchKG 系统评测报告",
        "",
        f"评测版本：`{report['schema_version']}`",
        "",
        "## 全库质量门禁",
        "",
        "| 门禁 | 结果 |",
        "|---|---|",
    ]
    for name, passed in quality["quality_gates"].items():
        lines.append(f"| `{name}` | {'通过' if passed else '未通过'} |")
    lines.extend(
        [
            "",
            f"通过 {quality['passed_gates']} / {quality['total_gates']} 项。",
            "",
            "## 当前规模与覆盖",
            "",
            f"- 论文：{quality['graph']['papers']:,} 篇；节点：{quality['graph']['nodes']:,}；关系：{quality['graph']['edges']:,}。",
            f"- 语义索引覆盖率：{float(quality['semantic_index'].get('coverage_ratio') or 0):.2%}。",
            f"- 引用网络论文覆盖率：{float(quality['citations'].get('paper_network_coverage') or 0):.2%}。",
            f"- 引用 PageRank 评分覆盖率：{float(quality['citation_pagerank'].get('coverage_ratio') or 0):.2%}；收敛状态：{'是' if (quality['citation_pagerank'].get('latest_run') or {}).get('converged') else '否'}；快照新鲜：{'是' if quality['citation_pagerank'].get('fresh') else '否'}。",
            f"- 已采集引用源论文覆盖率：{float(quality['citations'].get('source_paper_coverage') or 0):.2%}；期刊论文型参考文献解析率：{float(quality['citations'].get('journal_article_resolution_rate') or 0):.2%}。",
            f"- 参考文献图谱保留率：{float(quality['citations'].get('bibliography_graph_coverage') or 0):.2%}（已核验论文边与待解析文献节点分开统计）。",
            f"- 多维标签论文覆盖率：{float(quality['dimensions'].get('paper_coverage') or 0):.2%}。",
            f"- 实体候选审核/分层覆盖率：{float(quality['entity_resolution'].get('review_coverage') or 0):.2%}。",
        ]
    )
    gold = report.get("gold_evaluation")
    if gold:
        lines.extend(["", "## 固定金标集", "", f"共 {gold['cases']} 个样例，执行 {gold['evaluated_cases']} 个，跳过 {gold['skipped_cases']} 个。", ""])
        for task, metrics in gold["task_metrics"].items():
            lines.append(f"### {task}")
            lines.append("")
            for key, value in metrics.items():
                lines.append(f"- `{key}`：{value}")
            lines.append("")
    lines.extend(
        [
            "## 解释边界",
            "",
            "- 覆盖率衡量当前已导入数据，不代表外部文献总体覆盖。",
            "- 语义相似只属于检索证据，不等于引用或思想继承。",
            "- 未经人工金标确认的自动标签不能当作最终学术判断。",
            "",
        ]
    )
    return "\n".join(lines)
