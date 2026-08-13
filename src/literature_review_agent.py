from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from llm_client import JSONLLMClient
from opinion_trace_agent import trace_opinion
from semantic_index import SemanticPaperIndex


REVIEW_AGENT_VERSION = "researchkg.literature_review_agent.v2"
_CITATION_PATTERN = re.compile(r"\[(P\d+)\]")


def _evidence_catalog(trace: dict[str, Any]) -> list[dict[str, Any]]:
    incoming = {edge["target_id"]: edge for edge in trace.get("walk_edges", [])}
    catalog = []
    for index, node in enumerate(trace.get("timeline", []), start=1):
        edge = incoming.get(node["node_id"])
        catalog.append(
            {
                "evidence_id": f"P{index}",
                "paper_id": node["node_id"],
                "title": node.get("title") or node.get("label"),
                "year": node.get("year"),
                "source": node.get("source"),
                "source_url": node.get("source_url"),
                "abstract": str(node.get("abstract") or "")[:1600],
                "claims": [
                    {
                        "claim_text": row.get("claim_text"),
                        "evidence_text": row.get("evidence_text"),
                        "extraction_confidence": row.get("extraction_confidence"),
                    }
                    for row in node.get("claims", [])[:3]
                ],
                "path_score": node.get("path_score"),
                "depth": node.get("depth"),
                "selection_evidence": edge.get("selection_evidence", []) if edge else [],
                "verified_citation": bool(edge and edge.get("verified_citation")),
            }
        )
    return catalog


def _evidence_summary(catalog: list[dict[str, Any]]) -> dict[str, Any]:
    years = sorted(
        row["year"] for row in catalog if isinstance(row.get("year"), int)
    )
    verified = sum(bool(row.get("verified_citation")) for row in catalog)
    with_abstract = sum(bool(str(row.get("abstract") or "").strip()) for row in catalog)
    with_claims = sum(bool(row.get("claims")) for row in catalog)
    return {
        "paper_count": len(catalog),
        "year_start": years[0] if years else None,
        "year_end": years[-1] if years else None,
        "year_known_count": len(years),
        "verified_citation_path_count": verified,
        "retrieval_only_count": len(catalog) - verified,
        "abstract_coverage_count": with_abstract,
        "claim_coverage_count": with_claims,
    }


def _stage_groups(catalog: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    known = sorted(
        (row for row in catalog if isinstance(row.get("year"), int)),
        key=lambda row: (row["year"], row["evidence_id"]),
    )
    unknown = [row for row in catalog if not isinstance(row.get("year"), int)]
    if not known:
        return [unknown] if unknown else []
    group_count = min(3, len(known))
    groups: list[list[dict[str, Any]]] = []
    for group_index in range(group_count):
        start = group_index * len(known) // group_count
        end = (group_index + 1) * len(known) // group_count
        group = known[start:end]
        if group:
            groups.append(group)
    if unknown:
        groups.append(unknown)
    return groups


def _representative_sentence(row: dict[str, Any]) -> str:
    citation = f"[{row['evidence_id']}]"
    claims = row.get("claims") or []
    if claims and claims[0].get("claim_text"):
        return f"《{row['title']}》提出：{claims[0]['claim_text']} {citation}"
    abstract = str(row.get("abstract") or "").strip()
    if abstract:
        sentence = re.split(r"[。！？!?]", abstract, maxsplit=1)[0].strip()
        if sentence:
            return f"《{row['title']}》围绕“{sentence[:90]}”展开研究 {citation}"
    return f"《{row['title']}》是该阶段检索到的代表性工作 {citation}"


def _deterministic_sections(
    trace: dict[str, Any], catalog: list[dict[str, Any]]
) -> dict[str, Any]:
    source = trace["input"].get("query") or trace["input"].get("paper_id")
    summary = _evidence_summary(catalog)
    stages = []
    stage_names = ["早期探索", "发展深化", "近期拓展", "年份待补充"]
    for index, group in enumerate(_stage_groups(catalog)):
        years = [row["year"] for row in group if isinstance(row.get("year"), int)]
        period = (
            f"{min(years)}—{max(years)}"
            if years and min(years) != max(years)
            else str(years[0]) if years else "年份未知"
        )
        representatives = sorted(
            group,
            key=lambda row: (-float(row.get("path_score") or 0.0), row["evidence_id"]),
        )[:4]
        stages.append(
            {
                "title": stage_names[min(index, len(stage_names) - 1)],
                "period": period,
                "narrative": "；".join(_representative_sentence(row) for row in representatives) + "。",
                "citations": [row["evidence_id"] for row in representatives],
            }
        )

    debates = []
    evidence_id_by_paper = {row["paper_id"]: row["evidence_id"] for row in catalog}
    for edge in trace.get("walk_edges", []):
        relation = edge.get("claim_relation")
        if not relation:
            continue
        left = evidence_id_by_paper.get(edge["source_id"])
        right = evidence_id_by_paper.get(edge["target_id"])
        if not left or not right:
            continue
        score = float(relation.get("signed_score") or 0.0)
        relation_text = "观点趋同" if score > 0.15 else "观点存在张力" if score < -0.15 else "观点关系尚不明确"
        debates.append(
            {
                "narrative": f"{relation_text}，当前未校准关系得分为 {score:.3f} [{left}] [{right}]。",
                "citations": [left, right],
                "calibrated": bool(relation.get("calibrated")),
            }
        )

    verified = sum(row.get("verified_citation", False) for row in catalog)
    overview_citations = [row["evidence_id"] for row in catalog[: min(5, len(catalog))]]
    overview_suffix = " ".join(f"[{item}]" for item in overview_citations)
    key_findings = [
        _representative_sentence(row) + "。"
        for row in sorted(
            catalog,
            key=lambda row: (-float(row.get("path_score") or 0.0), row["evidence_id"]),
        )[: min(5, len(catalog))]
    ]
    return {
        "title": f"“{source}”学术观点发展脉络",
        "overview": (
            f"本报告从图谱中选择 {len(catalog)} 篇论文，形成 {len(stages)} 个时间阶段；"
            f"其中 {verified} 篇通过入选路径保留了直接引用证据。语义相似与共享元数据仅用于召回，"
            f"不直接等同于思想继承。{overview_suffix}"
        ),
        "scope_and_method": (
            f"以“{source}”为检索入口，对图谱游走得到的 {summary['paper_count']} 篇论文进行证据约束式综合；"
            f"可识别年份范围为 {summary['year_start'] or '未知'}—{summary['year_end'] or '未知'}，"
            f"区分 {verified} 条直接引用入选路径与 {summary['retrieval_only_count']} 条检索相关路径。"
        ),
        "key_findings": key_findings,
        "thematic_synthesis": [],
        "development_stages": stages,
        "debates": debates,
        "research_gaps": [
            "现有证据不足以把检索相关性解释为思想继承，需补充全文与直接引用证据。",
            "观点支持或冲突关系尚未通过领域标注集校准，需保留人工复核。",
        ],
        "conclusions": (
            "现有证据可以支持论文集合、时间顺序和部分直接引用路径的整理；"
            "对“学派”或“思想源头”的最终判断仍需更多全文证据与人工复核。"
        ),
        "limitations": [
            "未出现直接 CITES 证据的连接只能解释为检索相关性。",
            "观点关系模型输出尚未校准，不应用作确定性事实。",
            "论文年份、摘要或参考文献缺失会使发展阶段与源流判断不完整。",
        ],
    }


def _llm_prompt(
    trace: dict[str, Any], catalog: list[dict[str, Any]], deterministic: dict[str, Any]
) -> str:
    evidence_payload = [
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
    ]
    return (
        "你是一名严谨的中文社会科学文献综述研究员。任务是基于封闭证据集完成分析性综述，而不是逐篇摘抄。\n"
        "证据规则：只能使用给定证据，不得补充外部事实、作者意图或因果判断；每个事实性或比较性句子都要就近标注"
        "一个或多个 [P数字]。verified_citation 只说明存在可核验的直接引用路径，不自动代表支持、反驳或思想传承；"
        "语义相似、共享作者/机构/期刊/主题只能称为检索线索。若证据不足，明确写‘现有证据不足’，不得填补空白。\n"
        "写作要求：使用正式、克制、连贯的学术中文；围绕研究问题、理论视角、作用机制、研究对象与结论差异进行跨文献综合；"
        "避免连续罗列‘某文提出’和大段复述摘要。overview 约 220—350 字；每个阶段和主题的 narrative 约 250—500 字。"
        "全篇至少使用三分之一的证据编号，优先覆盖不同年份和不同主题。\n"
        "输出一个 JSON 对象，字段严格为："
        "title(string), overview(string), scope_and_method(string), key_findings(array of 3—6 strings), "
        "thematic_synthesis(array of 3—6 {title, narrative, citations}), "
        "development_stages(array of 2—4 {title, period, narrative, citations}), "
        "debates(array of {narrative, citations}), research_gaps(array of 2—5 strings), "
        "conclusions(string), limitations(array of strings)。"
        "强制机器门槛：conclusions 必须是非空中文字符串，并至少就近包含一个 [P数字]；"
        "key_findings 与 research_gaps 的每一项，以及 thematic_synthesis、development_stages、debates 的每个 narrative，"
        "都必须在正文中包含 [P数字]。返回 JSON 前逐项自检，任何未满足的候选稿都会被拒绝。\n"
        "citations 数组只写 P数字且必须与该 narrative 内实际出现的编号一致；没有证据支持的争议不要虚构，可返回空 debates。\n"
        f"输入：{json.dumps(trace['input'], ensure_ascii=False)}\n"
        f"确定性草稿：{json.dumps(deterministic, ensure_ascii=False)}\n"
        f"证据目录：{json.dumps(evidence_payload, ensure_ascii=False)}"
    )


def _validate_llm_sections(output: dict[str, Any], valid_ids: set[str]) -> None:
    required = {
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
    missing = required - set(output)
    if missing:
        raise ValueError(f"LLM review is missing fields: {sorted(missing)}")
    serialized = json.dumps(output, ensure_ascii=False)
    used_ids = set(_CITATION_PATTERN.findall(serialized))
    unsupported = used_ids - valid_ids
    if unsupported:
        raise ValueError(f"LLM review cited unsupported evidence IDs: {sorted(unsupported)}")

    def require_cited_text(value: Any, location: str) -> set[str]:
        text = str(value or "").strip()
        if not text:
            raise ValueError(f"LLM review has empty text at {location}")
        citations = set(_CITATION_PATTERN.findall(text))
        if valid_ids and not citations:
            raise ValueError(f"LLM review lacks inline evidence at {location}")
        return citations

    require_cited_text(output.get("overview"), "overview")
    require_cited_text(output.get("conclusions"), "conclusions")
    for key, minimum in (("key_findings", 3), ("research_gaps", 2)):
        rows = output.get(key)
        if not isinstance(rows, list) or len(rows) < minimum:
            raise ValueError(f"LLM review field {key} must contain at least {minimum} rows")
        for index, row in enumerate(rows):
            require_cited_text(row, f"{key}[{index}]")

    for key, minimum in (("thematic_synthesis", 2), ("development_stages", 2), ("debates", 0)):
        rows = output.get(key)
        if not isinstance(rows, list) or len(rows) < minimum:
            raise ValueError(f"LLM review field {key} must contain at least {minimum} rows")
        for index, row in enumerate(rows):
            if not isinstance(row, dict):
                raise ValueError(f"LLM review row {key}[{index}] must be an object")
            inline = require_cited_text(row.get("narrative"), f"{key}[{index}].narrative")
            declared = row.get("citations")
            if not isinstance(declared, list) or set(declared) != inline:
                raise ValueError(
                    f"LLM review citations disagree with narrative at {key}[{index}]"
                )
            if key in {"thematic_synthesis", "development_stages"} and not str(row.get("title") or "").strip():
                raise ValueError(f"LLM review has empty title at {key}[{index}]")

    minimum_used = min(len(valid_ids), max(3, (len(valid_ids) + 2) // 3))
    if len(used_ids) < minimum_used:
        raise ValueError(
            f"LLM review evidence coverage is too low: {len(used_ids)} < {minimum_used}"
        )


def generate_literature_review(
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
    semantic_index: SemanticPaperIndex | None = None,
    llm_client: JSONLLMClient | None = None,
    trace_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    trace = trace_report or trace_opinion(
        db_path,
        query=query,
        paper_id=paper_id,
        depth=depth,
        branching=branching,
        max_nodes=max_nodes,
        claim_limit=claim_limit,
        max_context_chars=max_context_chars,
        min_path_score=min_path_score,
        semantic_index=semantic_index,
    )
    catalog = _evidence_catalog(trace)
    sections = _deterministic_sections(trace, catalog)
    mode = "deterministic"
    llm_model = None
    if llm_client is not None:
        result = llm_client.complete_json(
            task="literature_review_synthesis",
            prompt=_llm_prompt(trace, catalog, sections),
        )
        _validate_llm_sections(result.output, {row["evidence_id"] for row in catalog})
        sections = result.output
        mode = "llm_evidence_constrained"
        llm_model = result.model
    return {
        "review_agent_version": REVIEW_AGENT_VERSION,
        "mode": mode,
        "llm_model": llm_model,
        "input": trace["input"],
        "trace_parameters": trace["parameters"],
        "trace_summary": trace["summary"],
        "sections": sections,
        "evidence_summary": _evidence_summary(catalog),
        "evidence_catalog": catalog,
        "boundaries": trace.get("boundaries", []),
    }


def render_literature_review_markdown(report: dict[str, Any]) -> str:
    sections = report["sections"]
    summary = report.get("evidence_summary") or _evidence_summary(report["evidence_catalog"])
    year_range = (
        f"{summary['year_start']}—{summary['year_end']}"
        if summary.get("year_start") is not None
        else "年份信息不足"
    )
    lines = [
        f"# {sections['title']}",
        "",
        "> **证据使用说明**　本文为图谱证据约束式综述。直接引用路径、检索相关路径与观点关系分开报告；未获证据支持的思想传承或因果关系不作推断。",
        "",
        "## 综述概览",
        "",
        "| 项目 | 结果 |",
        "|---|---:|",
        f"| 纳入论文 | {summary['paper_count']} 篇 |",
        f"| 年份范围 | {year_range} |",
        f"| 直接引用路径 | {summary['verified_citation_path_count']} 篇 |",
        f"| 仅作检索线索 | {summary['retrieval_only_count']} 篇 |",
        f"| 摘要覆盖 | {summary['abstract_coverage_count']}/{summary['paper_count']} |",
        f"| 结构化观点覆盖 | {summary['claim_coverage_count']}/{summary['paper_count']} |",
        "",
        "### 摘要",
        "",
        sections["overview"],
        "",
        "### 核心发现",
        "",
    ]
    key_findings = sections.get("key_findings") or []
    lines.extend(f"- {item}" for item in key_findings)
    lines.extend(
        [
            "",
            "## 研究范围与方法",
            "",
            str(sections.get("scope_and_method") or ""),
            "",
            "## 主题综合",
            "",
        ]
    )
    themes = sections.get("thematic_synthesis") or []
    if themes:
        for theme in themes:
            lines.extend(
                [
                    f"### {theme.get('title')}",
                    "",
                    str(theme.get("narrative") or ""),
                    "",
                ]
            )
    else:
        lines.extend(["当前确定性模式未生成跨文献主题综合；使用 LLM 证据约束模式可生成该部分。", ""])

    lines.extend(["## 发展脉络", ""])
    for stage in sections.get("development_stages", []):
        lines.extend(
            [
                f"### {stage.get('title')}（{stage.get('period')}）",
                "",
                str(stage.get("narrative") or ""),
                "",
            ]
        )
    lines.extend(["## 共识、争议与证据张力", ""])
    debates = sections.get("debates") or []
    if debates:
        lines.extend(f"- {row.get('narrative')}" for row in debates)
    else:
        lines.append("当前证据中暂无足以支持明确观点冲突或支持关系的已校准结果。")
    lines.extend(
        [
            "",
            "## 研究空白与后续方向",
            "",
        ]
    )
    lines.extend(f"- {item}" for item in sections.get("research_gaps", []))
    lines.extend(
        [
            "",
            "## 结论",
            "",
            str(sections.get("conclusions") or ""),
            "",
            "## 局限与适用边界",
            "",
        ]
    )
    lines.extend(f"- {item}" for item in sections.get("limitations", []))
    lines.extend(
        [
            "",
            "## 证据目录",
            "",
            "| 编号 | 年份 | 文献 | 入选证据等级 |",
            "|---|---:|---|---|",
        ]
    )
    for row in report["evidence_catalog"]:
        title = _markdown_cell(str(row.get("title") or ""))
        url = row.get("source_url")
        linked_title = f"[{title}]({url})" if url else title
        evidence_level = "可核验直接引用路径" if row.get("verified_citation") else "检索相关路径"
        lines.append(
            f"| [{row['evidence_id']}] | {row.get('year') or '—'} | {linked_title} | {evidence_level} |"
        )
    lines.extend(["", "## 证据边界", ""])
    lines.extend(f"- {item}" for item in report.get("boundaries", []))
    lines.extend(
        [
            "",
            "---",
            "",
            f"生成模式：`{report.get('mode')}`　｜　模型：`{report.get('llm_model') or '未使用'}`　｜　综述代理：`{report.get('review_agent_version')}`",
        ]
    )
    return "\n".join(lines) + "\n"


def _markdown_cell(value: str) -> str:
    return value.replace("|", "\\|").replace("\n", " ").strip()
