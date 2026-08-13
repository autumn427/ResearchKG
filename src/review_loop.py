from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from literature_review_agent import (
    REVIEW_AGENT_VERSION,
    _deterministic_sections,
    _evidence_catalog,
    _evidence_summary,
    _llm_prompt,
    _validate_llm_sections,
    render_literature_review_markdown,
)
from llm_client import JSONLLMClient
from opinion_trace_agent import trace_opinion
from semantic_index import SemanticPaperIndex


REVIEW_LOOP_VERSION = "researchkg.review_loop.v1"
DEFAULT_REVIEW_ROUNDS = 5
DEFAULT_PUBLICATION_THRESHOLD = 85.0
_CITATION_PATTERN = re.compile(r"\[(P\d+)\]")
_SCORE_LIMITS = {
    "evidence_faithfulness": 30,
    "synthesis_completeness": 25,
    "academic_rigor": 20,
    "structure_readability": 15,
    "citation_traceability": 10,
}


def generate_review_with_peer_review(
    db_path: str | Path,
    *,
    generator_client: JSONLLMClient,
    reviewer_client: JSONLLMClient,
    query: str | None = None,
    paper_id: str | None = None,
    depth: int = 2,
    branching: int = 4,
    max_nodes: int = 25,
    claim_limit: int = 3,
    semantic_index: SemanticPaperIndex | None = None,
    rounds: int = DEFAULT_REVIEW_ROUNDS,
    publication_threshold: float = DEFAULT_PUBLICATION_THRESHOLD,
    trace_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not 1 <= rounds <= 10:
        raise ValueError("rounds must be between 1 and 10")
    if not 0.0 <= publication_threshold <= 100.0:
        raise ValueError("publication_threshold must be between 0 and 100")

    trace = trace_report or trace_opinion(
        db_path,
        query=query,
        paper_id=paper_id,
        depth=depth,
        branching=branching,
        max_nodes=max_nodes,
        claim_limit=claim_limit,
        semantic_index=semantic_index,
    )
    catalog = _evidence_catalog(trace)
    if not catalog:
        raise ValueError("The frozen graph evidence set is empty.")
    deterministic = _deterministic_sections(trace, catalog)
    valid_ids = {row["evidence_id"] for row in catalog}
    previous_sections: dict[str, Any] | None = None
    previous_feedback: dict[str, Any] | None = None
    round_records: list[dict[str, Any]] = []

    for round_number in range(1, rounds + 1):
        generator_prompt = _generator_round_prompt(
            trace,
            catalog,
            deterministic,
            round_number=round_number,
            previous_sections=previous_sections,
            previous_feedback=previous_feedback,
        )
        try:
            generation = generator_client.complete_json(
                task=f"literature_review_generation_round_{round_number}",
                prompt=generator_prompt,
            )
            _validate_llm_sections(generation.output, valid_ids)
            sections = generation.output
            audit = _candidate_audit(sections, valid_ids)
        except Exception as exc:
            previous_feedback = {
                "decision": "revise",
                "score_total": 0.0,
                "hard_failures": [f"生成结果未通过机器校验：{exc}"],
                "revision_instructions": [
                    "严格返回规定 JSON 字段，并确保每段事实性内容使用证据目录中的 [P数字]。"
                ],
            }
            round_records.append(
                {
                    "round": round_number,
                    "status": "generation_invalid",
                    "score_total": 0.0,
                    "publishable": False,
                    "error": str(exc),
                }
            )
            continue

        review_prompt = _reviewer_prompt(
            sections,
            catalog,
            audit,
            publication_threshold=publication_threshold,
            round_number=round_number,
        )
        try:
            peer_review_result = reviewer_client.complete_json(
                task=f"literature_review_peer_review_round_{round_number}",
                prompt=review_prompt,
            )
            peer_review = _normalize_peer_review(
                peer_review_result.output,
                publication_threshold=publication_threshold,
                audit=audit,
            )
        except Exception as exc:
            round_records.append(
                {
                    "round": round_number,
                    "status": "review_invalid",
                    "score_total": 0.0,
                    "publishable": False,
                    "sections": sections,
                    "candidate_audit": audit,
                    "error": str(exc),
                }
            )
            previous_sections = sections
            previous_feedback = {
                "decision": "revise",
                "score_total": 0.0,
                "hard_failures": [f"审稿结果无效：{exc}"],
                "revision_instructions": ["保持证据约束，重新组织论证并等待下一轮完整审稿。"],
            }
            continue

        record = {
            "round": round_number,
            "status": "reviewed",
            "score_total": peer_review["score_total"],
            "publishable": peer_review["publishable"],
            "sections": sections,
            "candidate_audit": audit,
            "peer_review": peer_review,
            "generator_model": generation.model,
            "reviewer_model": peer_review_result.model,
        }
        round_records.append(record)
        previous_sections = sections
        previous_feedback = peer_review
        if peer_review["publishable"]:
            break

    eligible = [row for row in round_records if row.get("status") == "reviewed"]
    if not eligible:
        failure_summary = [
            {
                "round": row.get("round"),
                "status": row.get("status"),
                "error": row.get("error"),
            }
            for row in round_records
        ]
        raise RuntimeError(
            "No review round produced a valid, scored candidate. "
            + json.dumps(failure_summary, ensure_ascii=False)
        )
    selected = max(
        eligible,
        key=lambda row: (
            float(row["score_total"]),
            float(row["candidate_audit"]["evidence_coverage_ratio"]),
            -int(row["round"]),
        ),
    )
    threshold_met = bool(selected["publishable"])
    stop_reason = (
        "publication_threshold_met"
        if threshold_met
        else "best_valid_candidate_after_max_rounds"
    )
    return {
        "review_agent_version": REVIEW_AGENT_VERSION,
        "review_loop_version": REVIEW_LOOP_VERSION,
        "mode": "llm_generate_review_loop",
        "llm_model": selected.get("generator_model"),
        "reviewer_model": selected.get("reviewer_model"),
        "input": trace["input"],
        "trace_parameters": trace["parameters"],
        "trace_summary": trace["summary"],
        "evidence_summary": _evidence_summary(catalog),
        "evidence_catalog": catalog,
        "boundaries": trace.get("boundaries", []),
        "sections": selected["sections"],
        "review_loop": {
            "configured_rounds": rounds,
            "completed_rounds": len(round_records),
            "publication_threshold": publication_threshold,
            "threshold_met": threshold_met,
            "selected_round": selected["round"],
            "selected_score": selected["score_total"],
            "stop_reason": stop_reason,
            "score_limits": _SCORE_LIMITS,
        },
        "selected_peer_review": selected["peer_review"],
        "review_rounds": round_records,
    }


def _generator_round_prompt(
    trace: dict[str, Any],
    catalog: list[dict[str, Any]],
    deterministic: dict[str, Any],
    *,
    round_number: int,
    previous_sections: dict[str, Any] | None,
    previous_feedback: dict[str, Any] | None,
) -> str:
    base_prompt = _llm_prompt(trace, catalog, deterministic)
    if round_number == 1:
        return (
            f"{base_prompt}\n当前为第 1 轮。直接生成完整候选稿；不要输出解释、Markdown 或审稿分数。"
        )
    return (
        f"{base_prompt}\n当前为第 {round_number} 轮修订。以下上一轮候选稿和审稿意见只用于改进，"
        "若审稿意见与证据目录冲突，以证据目录为准；不得为了提高分数添加证据外事实。\n"
        f"上一轮候选稿：{json.dumps(previous_sections or {}, ensure_ascii=False)}\n"
        f"上一轮审稿意见：{json.dumps(previous_feedback or {}, ensure_ascii=False)}\n"
        "请返回一份独立、完整、可直接替换上一轮的 JSON 候选稿。"
    )


def _candidate_audit(
    sections: dict[str, Any], valid_ids: set[str]
) -> dict[str, Any]:
    serialized = json.dumps(sections, ensure_ascii=False)
    used_ids = set(_CITATION_PATTERN.findall(serialized))
    unsupported = sorted(used_ids - valid_ids)
    return {
        "schema_and_citation_validation": "passed",
        "used_evidence_ids": sorted(used_ids, key=_evidence_sort_key),
        "used_evidence_count": len(used_ids),
        "available_evidence_count": len(valid_ids),
        "evidence_coverage_ratio": round(len(used_ids) / len(valid_ids), 4),
        "unsupported_evidence_ids": unsupported,
        "hard_failures": (
            [f"存在越界证据编号：{', '.join(unsupported)}"] if unsupported else []
        ),
    }


def _reviewer_prompt(
    sections: dict[str, Any],
    catalog: list[dict[str, Any]],
    audit: dict[str, Any],
    *,
    publication_threshold: float,
    round_number: int,
) -> str:
    used_ids = set(audit["used_evidence_ids"])
    cited_evidence = [
        {
            "evidence_id": row["evidence_id"],
            "title": row["title"],
            "year": row["year"],
            "abstract": row["abstract"],
            "claims": row["claims"],
            "verified_citation": row["verified_citation"],
            "selection_evidence": row["selection_evidence"],
        }
        for row in catalog
        if row["evidence_id"] in used_ids
    ]
    return (
        "你是独立、严格的中文社会科学期刊审稿人。请逐项核对候选综述与所引证据，"
        "不代替作者改写正文，不因语言流畅而放松事实核查。模型审稿分只代表本流程内部质量门槛，"
        "不能声称获得真实期刊录用。\n"
        "评分量表总分 100：evidence_faithfulness 0—30；synthesis_completeness 0—25；"
        "academic_rigor 0—20；structure_readability 0—15；citation_traceability 0—10。"
        "若发现证据外事实、错误引文、把检索相似写成引用/传承、伪造因果或关键章节缺失，"
        "必须写入 hard_failures，且不得判为 publish。\n"
        f"发表阈值为 {publication_threshold:.1f}。只有总分达到阈值、hard_failures 为空且无需实质修改时，"
        "decision 才能为 publish；否则为 revise。\n"
        "输出 JSON 字段严格为：decision('publish'|'revise'), score_total(number), "
        "subscores(object，恰含上述五项), hard_failures(array of strings), strengths(array of strings), "
        "issues(array of {severity('major'|'minor'), criterion, problem, evidence_ids, recommendation}), "
        "revision_instructions(array of strings), summary(string)。\n"
        f"轮次：{round_number}\n"
        f"机器审计：{json.dumps(audit, ensure_ascii=False)}\n"
        f"候选综述：{json.dumps(sections, ensure_ascii=False)}\n"
        f"候选稿实际引用的证据：{json.dumps(cited_evidence, ensure_ascii=False)}"
    )


def _normalize_peer_review(
    output: dict[str, Any],
    *,
    publication_threshold: float,
    audit: dict[str, Any],
) -> dict[str, Any]:
    if output.get("decision") not in {"publish", "revise"}:
        raise ValueError("Peer review decision must be publish or revise.")
    subscores = output.get("subscores")
    if not isinstance(subscores, dict) or set(subscores) != set(_SCORE_LIMITS):
        raise ValueError("Peer review subscores do not match the scoring rubric.")
    normalized_subscores: dict[str, float] = {}
    for key, limit in _SCORE_LIMITS.items():
        value = float(subscores[key])
        if not 0.0 <= value <= float(limit):
            raise ValueError(f"Peer review subscore {key} is outside 0..{limit}.")
        normalized_subscores[key] = round(value, 2)
    score_total = round(sum(normalized_subscores.values()), 2)
    hard_failures = output.get("hard_failures")
    if not isinstance(hard_failures, list):
        raise ValueError("Peer review hard_failures must be an array.")
    hard_failures = [str(item).strip() for item in hard_failures if str(item).strip()]
    hard_failures.extend(
        item for item in audit.get("hard_failures", []) if item not in hard_failures
    )
    if hard_failures:
        score_total = min(score_total, 59.0)
    publishable = (
        output["decision"] == "publish"
        and score_total >= publication_threshold
        and not hard_failures
    )
    return {
        "decision": output["decision"],
        "reported_score_total": output.get("score_total"),
        "score_total": score_total,
        "subscores": normalized_subscores,
        "hard_failures": hard_failures,
        "strengths": _string_list(output.get("strengths")),
        "issues": output.get("issues") if isinstance(output.get("issues"), list) else [],
        "revision_instructions": _string_list(output.get("revision_instructions")),
        "summary": str(output.get("summary") or "").strip(),
        "publishable": publishable,
    }


def render_review_loop_markdown(report: dict[str, Any]) -> str:
    base = render_literature_review_markdown(report)
    loop = report["review_loop"]
    review = report["selected_peer_review"]
    status = "达到内部发表质量阈值" if loop["threshold_met"] else "未达阈值，采用五轮最高分版本"
    score_lines = [
        "## 审稿闭环结果",
        "",
        "> **说明**　下列分数来自模型审稿 Agent 与机器证据校验，仅用于本系统内部质量控制，不等同于真实期刊审稿或录用结论。",
        "",
        "| 项目 | 结果 |",
        "|---|---:|",
        f"| 最终内部评分 | **{loop['selected_score']:.2f}/100** |",
        f"| 发表质量阈值 | {loop['publication_threshold']:.2f}/100 |",
        f"| 采用轮次 | 第 {loop['selected_round']} 轮 |",
        f"| 实际完成轮次 | {loop['completed_rounds']}/{loop['configured_rounds']} |",
        f"| 选择结果 | {status} |",
        "",
        "### 分项评分",
        "",
        "| 维度 | 得分 | 满分 |",
        "|---|---:|---:|",
    ]
    labels = {
        "evidence_faithfulness": "证据忠实度",
        "synthesis_completeness": "综合完整性",
        "academic_rigor": "学术严谨性",
        "structure_readability": "结构与可读性",
        "citation_traceability": "引文可追溯性",
    }
    for key, limit in _SCORE_LIMITS.items():
        score_lines.append(
            f"| {labels[key]} | {review['subscores'][key]:.2f} | {limit} |"
        )
    score_lines.extend(["", "### 逐轮记录", "", "| 轮次 | 状态 | 得分 | 是否过线 |", "|---:|---|---:|---|"])
    for row in report.get("review_rounds", []):
        score_lines.append(
            f"| {row['round']} | {row.get('status')} | {float(row.get('score_total') or 0):.2f} | {'是' if row.get('publishable') else '否'} |"
        )
    if review.get("summary"):
        score_lines.extend(["", "### 最终审稿意见", "", review["summary"]])
    if review.get("hard_failures"):
        score_lines.extend(["", "### 硬性问题", ""])
        score_lines.extend(f"- {item}" for item in review["hard_failures"])
    score_block = "\n".join(score_lines) + "\n\n"
    marker = "## 综述概览"
    if marker in base:
        return base.replace(marker, score_block + marker, 1)
    return score_block + base


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def _evidence_sort_key(value: str) -> tuple[int, str]:
    try:
        return int(value[1:]), value
    except (TypeError, ValueError):
        return 10**9, str(value)
