from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from graph_citation_walk import graph_citation_walk
from hybrid_retrieval import hybrid_related_papers
from llm_client import JSONLLMClient


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _row_node(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "node_id": row["node_id"],
        "node_type": row["node_type"],
        "label": row["label"],
        "title": row["title"],
        "year": row["year"],
        "source": row["source"],
        "source_url": row["source_url"],
    }


def _load_properties(raw: str | None) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _question_terms(question: str) -> list[str]:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff]+", " ", question, flags=re.UNICODE)
    terms = []
    for token in cleaned.split():
        token = token.strip()
        if len(token) >= 2 and token.lower() not in {
            "what",
            "who",
            "where",
            "which",
            "how",
            "the",
            "and",
            "论文",
            "作者",
            "机构",
            "期刊",
            "研究",
            "相关",
            "引用",
            "有哪些",
            "是什么",
        }:
            terms.append(token)
    return terms[:6]


def _has_cjk(value: str) -> bool:
    return re.search(r"[\u4e00-\u9fff]", value) is not None


def _strong_query_term(term: str) -> bool:
    if _has_cjk(term):
        return len(term) >= 2
    return len(term) >= 4 and re.search(r"[a-zA-Z]", term) is not None


def _query_match_terms(question: str) -> list[str]:
    terms: list[str] = []
    for term in _question_terms(question):
        if not _strong_query_term(term):
            continue
        terms.append(term)
        if _has_cjk(term) and len(term) >= 5:
            # Chinese concept queries are often compound phrases. Keep exact
            # matching first, but add strong 4-character windows so
            # "矛盾对立统一" can still retrieve evidence containing "矛盾对立".
            for index in range(0, len(term) - 3):
                terms.append(term[index : index + 4])
    return list(dict.fromkeys(terms))[:12]


def _term_matches_label(term: str, label: str) -> bool:
    lowered_term = term.casefold()
    lowered_label = label.casefold()
    if _has_cjk(term):
        return lowered_term in lowered_label
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(lowered_term)}(?![A-Za-z0-9])", lowered_label) is not None


class ResearchKGQAAgent:
    def __init__(
        self,
        db_path: str,
        connection: sqlite3.Connection,
        *,
        semantic_index: Any = None,
        llm_client: JSONLLMClient | None = None,
    ) -> None:
        self.db_path = db_path
        self.connection = connection
        self.semantic_index = semantic_index
        self.llm_client = llm_client

    def answer(
        self,
        question: str,
        *,
        node_id: str = "",
        limit: int = 6,
        force_walk: bool = False,
    ) -> dict[str, Any]:
        question = question.strip()
        node_id = node_id.strip()
        if not question:
            raise ValueError("Missing question")
        limit = max(1, min(12, int(limit)))
        intent = "walk" if force_walk else self._intent(question, node_id)
        if intent == "stats":
            return self._answer_stats(question)
        if intent == "walk":
            return self._with_llm_answer(
                self._answer_walk(question, node_id=node_id, limit=limit)
            )
        if node_id:
            node = self._node_by_id(node_id)
        else:
            node = self._best_node(question)
        if node is None:
            return self._answer_search(question, limit)
        if intent == "related" and node["node_type"] == "paper":
            return self._with_llm_answer(self._answer_related(question, node, limit))
        if intent == "citation" and node["node_type"] == "paper":
            return self._with_llm_answer(self._answer_citations(question, node, limit))
        if intent == "claim" and node["node_type"] == "paper":
            return self._with_llm_answer(self._answer_claims(question, node, limit))
        return self._with_llm_answer(self._answer_node(question, node, limit))

    def _intent(self, question: str, node_id: str) -> str:
        lowered = question.lower()
        if re.search(r"多少|数量|规模|统计|节点|关系|count|stats", lowered):
            return "stats"
        if re.search(r"两层|游走|图谱检索|引用网络|walk|two[- ]?layer|graph retrieval", lowered):
            return "walk"
        if re.search(r"引用|被引|参考文献|谱系|cites?|citation", lowered):
            return "citation"
        if re.search(r"相关|相似|推荐|related|similar", lowered):
            return "related"
        if re.search(r"观点|论点|主张|claim|argument", lowered):
            return "claim"
        if node_id:
            return "node"
        return "search"

    def _node_by_id(self, node_id: str) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            SELECT node_id, node_type, label, title, year, source, source_url, properties_json
            FROM nodes WHERE node_id = ?
            """,
            (node_id,),
        ).fetchone()
        if row is None:
            return None
        node = _row_node(row)
        node["properties"] = _load_properties(row["properties_json"])
        return node

    def _best_node(self, question: str) -> dict[str, Any] | None:
        terms = _query_match_terms(question)
        if not terms:
            return None
        clauses = " OR ".join(["node.label LIKE ? ESCAPE '\\'" for _ in terms])
        rows = self.connection.execute(
            f"""
            WITH degrees AS (
                SELECT node_id, SUM(total) AS degree FROM (
                    SELECT source_id AS node_id, COUNT(*) AS total FROM edges GROUP BY source_id
                    UNION ALL
                    SELECT target_id AS node_id, COUNT(*) AS total FROM edges GROUP BY target_id
                ) GROUP BY node_id
            )
            SELECT node.node_id, node.node_type, node.label, node.title, node.year,
                   node.source, node.source_url, node.properties_json,
                   COALESCE(degrees.degree, 0) AS degree
            FROM nodes AS node
            LEFT JOIN degrees ON degrees.node_id = node.node_id
            WHERE {clauses}
            ORDER BY CASE WHEN node.node_type='paper' THEN 0 ELSE 1 END,
                     degree DESC, length(node.label), node.label
            LIMIT 1
            """,
            tuple(_like(term) for term in terms),
        ).fetchone()
        if rows is None:
            return None
        label = " ".join(
            str(rows[key] or "")
            for key in ("label", "title")
        )
        matched_terms = [
            term for term in terms if _term_matches_label(term, label)
        ]
        if not matched_terms:
            return None
        has_exact_phrase = question.casefold().strip() in label.casefold()
        cjk_terms = [term for term in terms if _has_cjk(term)]
        if cjk_terms:
            coverage = len([term for term in cjk_terms if term in matched_terms]) / len(cjk_terms)
            has_strong_cjk_match = any(len(term) >= 4 for term in matched_terms if _has_cjk(term))
            if not has_exact_phrase and not has_strong_cjk_match and coverage < 0.5:
                return None
        elif not has_exact_phrase and len(matched_terms) < min(2, len(terms)):
            return None
        node = _row_node(rows)
        node["properties"] = _load_properties(rows["properties_json"])
        node["degree"] = rows["degree"]
        return node

    def _answer_stats(self, question: str) -> dict[str, Any]:
        node_counts = {
            row["node_type"]: row["total"]
            for row in self.connection.execute(
                "SELECT node_type, COUNT(*) AS total FROM nodes GROUP BY node_type"
            )
        }
        relation_counts = {
            row["relation_type"]: row["total"]
            for row in self.connection.execute(
                "SELECT relation_type, COUNT(*) AS total FROM edges GROUP BY relation_type"
            )
        }
        nodes = sum(node_counts.values())
        edges = sum(relation_counts.values())
        top_relations = sorted(relation_counts.items(), key=lambda item: (-item[1], item[0]))[:5]
        answer = (
            f"当前只读图谱包含 {nodes:,} 个节点、{edges:,} 条关系；"
            f"其中论文 {node_counts.get('paper', 0):,} 篇、作者 {node_counts.get('author', 0):,} 个、"
            f"机构 {node_counts.get('institution', 0):,} 个。"
        )
        if top_relations:
            answer += " 主要关系包括：" + "，".join(
                f"{name} {count:,}" for name, count in top_relations
            ) + "。"
        return {
            "question": question,
            "intent": "stats",
            "answer": answer,
            "evidence": [
                {"kind": "统计", "title": "SQLite 只读聚合", "text": answer}
            ],
            "nodes": [],
            "boundary": "统计来自当前 SQLite 图谱快照，不代表外部数据库实时状态。",
        }

    def _answer_walk(
        self,
        question: str,
        *,
        node_id: str,
        limit: int,
    ) -> dict[str, Any]:
        walk = graph_citation_walk(
            self.db_path,
            query="" if node_id else question,
            paper_id=node_id,
            seed_limit=3,
            graph_limit=limit,
            citation_branching=4,
            direction="both",
            include_text=True,
            connection=self.connection,
            semantic_index=self.semantic_index,
        )
        summary = walk["summary"]
        answer = (
            f"已执行两层游走：先选取 {summary['seeds']} 个种子，"
            f"再产生 {summary['graph_retrieval_paths']} 条图谱检索路径，"
            f"并沿已核验 CITES 边扩展出 {summary['citation_paths']} 条引用网络路径；"
            f"共返回 {summary['nodes']} 个论文节点。"
        )
        evidence = []
        seed_nodes = [row for row in walk["nodes"] if row.get("walk_layer") == "seed"]
        for seed in seed_nodes[:3]:
            evidence.append(
                {
                    "kind": "游走种子",
                    "title": seed.get("title") or seed.get("label") or seed["node_id"],
                    "node_id": seed["node_id"],
                    "text": (
                        f"种子论文={seed.get('title') or seed.get('label')}; "
                        f"年份={seed.get('year') or '未知'}; "
                        f"摘要={str(seed.get('abstract') or '')[:320] or '当前图谱未收录摘要'}; "
                        f"该论文是本次两层游走的起点。"
                    ),
                    "score": seed.get("seed_retrieval_score") or 1.0,
                }
            )
        for path in walk["paths"][:limit]:
            if path["path_type"] == "citation_network":
                title = f"{path.get('source_label') or path['source_id']} 引用相关论文 {path.get('target_label') or path['target_id']}"
                text = (
                    f"引用方向={path.get('traversal')}; "
                    f"目标论文={path.get('target_label') or path['target_id']}; "
                    f"年份={path.get('target_year') or '未知'}; "
                    f"摘要={str(path.get('target_abstract') or '')[:220]}; "
                    f"参考文献原文={path.get('raw_reference') or '无'}"
                )
            else:
                reasons = []
                for item in path.get("explanations", [])[:4]:
                    if isinstance(item, dict):
                        label = item.get("label") or item.get("feature_type")
                        relation = item.get("relation_type")
                        if label:
                            reasons.append(f"{relation or 'feature'}:{label}")
                title = f"{path.get('source_label') or path['source_id']} 图谱检索到 {path.get('target_label') or path['target_id']}"
                text = (
                    f"目标论文={path.get('target_label') or path['target_id']}; "
                    f"年份={path.get('target_year') or '未知'}; "
                    f"摘要={str(path.get('target_abstract') or '')[:260]}; "
                    f"检索理由={'；'.join(reasons) or path.get('assertion_boundary')}"
                )
            evidence.append(
                {
                    "kind": "引用网络" if path["path_type"] == "citation_network" else "图谱检索",
                    "title": title,
                    "node_id": path["target_id"],
                    "text": text,
                    "score": path.get("score"),
                }
            )
        return {
            "question": question,
            "intent": "walk",
            "answer": answer,
            "evidence": evidence,
            "nodes": walk["nodes"],
            "walk": walk,
            "boundary": walk["assertion_boundary"],
        }

    def _with_llm_answer(self, report: dict[str, Any]) -> dict[str, Any]:
        if self.llm_client is None:
            return report
        evidence = report.get("evidence") or []
        if not evidence:
            return report
        prompt = json.dumps(
            {
                "instruction": (
                    "You are ResearchKG QA. Answer the user's question in Chinese "
                    "using only the supplied graph evidence. Do not add outside facts. "
                    "If evidence is insufficient, say so. Return JSON with keys: "
                    "answer, used_evidence_indexes, confidence_note."
                ),
                "question": report.get("question", ""),
                "intent": report.get("intent", ""),
                "deterministic_answer": report.get("answer", ""),
                "boundary": report.get("boundary", ""),
                "evidence": [
                    {
                        "index": index,
                        "kind": item.get("kind"),
                        "title": item.get("title"),
                        "text": item.get("text"),
                        "score": item.get("score"),
                    }
                    for index, item in enumerate(evidence[:10], start=1)
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
        try:
            result = self.llm_client.complete_json(task="qa_answer", prompt=prompt)
        except Exception as exc:
            report["llm_error"] = str(exc)
            report["answer_mode"] = "deterministic_fallback"
            return report
        output = result.output
        answer = str(output.get("answer") or "").strip()
        if answer:
            report["deterministic_answer"] = report["answer"]
            report["answer"] = answer
            report["answer_mode"] = "llm_evidence_constrained"
            report["llm_model"] = result.model
            report["llm_confidence_note"] = str(output.get("confidence_note") or "")
            used = output.get("used_evidence_indexes")
            report["llm_used_evidence_indexes"] = used if isinstance(used, list) else []
            self._attach_llm_node_selection(report)
        return report

    def _attach_llm_node_selection(self, report: dict[str, Any]) -> None:
        evidence = report.get("evidence") or []
        used_indexes = {
            int(index)
            for index in report.get("llm_used_evidence_indexes", [])
            if isinstance(index, int) or (isinstance(index, str) and index.isdigit())
        }
        nodes_by_id = {
            str(node.get("node_id")): node
            for node in report.get("nodes", [])
            if isinstance(node, dict) and node.get("node_id")
        }

        def payload(item: dict[str, Any], index: int) -> dict[str, Any]:
            node_id = str(item.get("node_id") or "")
            node = nodes_by_id.get(node_id, {})
            return {
                "evidence_index": index,
                "node_id": node_id,
                "title": item.get("title") or node.get("title") or node.get("label") or node_id,
                "kind": item.get("kind"),
                "score": item.get("score"),
                "text": item.get("text") or "",
                "walk_layer": node.get("walk_layer"),
            }

        mentioned = []
        excluded = []
        for index, item in enumerate(evidence, start=1):
            if not isinstance(item, dict) or not item.get("node_id"):
                continue
            record = payload(item, index)
            if index in used_indexes:
                mentioned.append(record)
            else:
                excluded.append(record)
        report["llm_mentioned_nodes"] = mentioned
        report["llm_excluded_nodes"] = excluded

    def _answer_search(self, question: str, limit: int) -> dict[str, Any]:
        terms = _query_match_terms(question)
        if not terms:
            return {
                "question": question,
                "intent": "search",
                "answer": "没有识别出足够明确的论文、作者、机构或主题名称。请补充关键词，或先在图中选择节点后提问。",
                "evidence": [],
                "nodes": [],
                "boundary": "问答 agent 只使用当前图谱中的可检索字段和已入库证据。",
            }
        clauses = " OR ".join(["label LIKE ? ESCAPE '\\'" for _ in terms])
        rows = self.connection.execute(
            f"""
            SELECT node_id, node_type, label, title, year, source, source_url
            FROM nodes
            WHERE {clauses}
            ORDER BY CASE WHEN node_type='paper' THEN 0 ELSE 1 END, label
            LIMIT ?
            """,
            (*[_like(term) for term in terms], max(limit * 5, 20)),
        ).fetchall()
        cjk_terms = [term for term in terms if _has_cjk(term)]
        nodes = []
        for row in rows:
            label = " ".join(str(row[key] or "") for key in ("label", "title"))
            matched_terms = [term for term in terms if _term_matches_label(term, label)]
            if not matched_terms:
                continue
            if cjk_terms:
                coverage = len([term for term in cjk_terms if term in matched_terms]) / len(cjk_terms)
                has_strong_cjk_match = any(len(term) >= 4 for term in matched_terms if _has_cjk(term))
                if not has_strong_cjk_match and coverage < 0.5:
                    continue
            elif len(matched_terms) < min(2, len(terms)):
                continue
            nodes.append(_row_node(row))
            if len(nodes) >= limit:
                break
        if not nodes:
            answer = "当前图谱没有找到与问题关键词直接匹配的节点。"
        else:
            answer = "找到这些可能相关的节点：" + "；".join(
                f"{node['label']}（{node['node_type']}）" for node in nodes[:5]
            ) + "。"
        return {
            "question": question,
            "intent": "search",
            "answer": answer,
            "evidence": [
                {"kind": "节点检索", "title": node["label"], "node_id": node["node_id"], "text": node["node_type"]}
                for node in nodes
            ],
            "nodes": nodes,
            "boundary": "这是候选检索结果，需要打开节点查看具体证据边。",
        }

    def _answer_node(self, question: str, node: dict[str, Any], limit: int) -> dict[str, Any]:
        rows = self.connection.execute(
            """
            SELECT edge.relation_type, edge.source_id, edge.target_id,
                   other.node_id, other.node_type, other.label, other.title, other.year,
                   other.source, other.source_url
            FROM edges AS edge
            JOIN nodes AS other
              ON other.node_id = CASE WHEN edge.source_id = ? THEN edge.target_id ELSE edge.source_id END
            WHERE edge.source_id = ? OR edge.target_id = ?
            ORDER BY edge.relation_type, other.label
            LIMIT ?
            """,
            (node["node_id"], node["node_id"], node["node_id"], limit),
        ).fetchall()
        neighbors = [_row_node(row) for row in rows]
        abstract = node.get("properties", {}).get("abstract", "")
        answer = f"{node['label']} 是图谱中的{node['node_type']}节点。"
        if node.get("year"):
            answer += f" 年份为 {node['year']}。"
        if abstract:
            answer += " 摘要片段：" + str(abstract)[:180]
        if neighbors:
            answer += " 相关关系包括：" + "；".join(
                f"{row['relation_type']} -> {row['label']}" for row in rows[:5]
            ) + "。"
        return {
            "question": question,
            "intent": "node",
            "answer": answer,
            "evidence": [
                {
                    "kind": row["relation_type"],
                    "title": row["label"],
                    "node_id": row["node_id"],
                    "text": f"{row['source_id']} {row['relation_type']} {row['target_id']}",
                }
                for row in rows
            ],
            "nodes": [node, *neighbors],
            "boundary": "节点说明来自节点属性与一跳关系，不推断未入库事实。",
        }

    def _answer_related(self, question: str, node: dict[str, Any], limit: int) -> dict[str, Any]:
        rows = hybrid_related_papers(
            self.db_path,
            node["node_id"],
            limit,
            include_text=True,
            connection=self.connection,
            semantic_index=self.semantic_index,
        )
        answer = f"与《{node['label']}》最相关的论文有 {len(rows)} 篇。"
        if rows:
            answer += " 排名前列：" + "；".join(
                f"{row['label']}（{float(row.get('relatedness_score') or row.get('hybrid_score') or 0):.2f}）"
                for row in rows[:5]
            ) + "。"
        return {
            "question": question,
            "intent": "related",
            "answer": answer,
            "evidence": [
                {
                    "kind": "相关论文",
                    "title": row["label"],
                    "node_id": row["node_id"],
                    "text": "；".join(
                        str(item.get("label") or item.get("feature_type") or item)
                        for item in row.get("explanations", [])[:3]
                    ),
                    "score": row.get("hybrid_score", row.get("relatedness_score")),
                }
                for row in rows
            ],
            "nodes": [node, *[
                {
                    "node_id": row["node_id"],
                    "node_type": "paper",
                    "label": row["label"],
                    "title": row.get("title"),
                    "year": row.get("year"),
                    "source": row.get("source"),
                    "source_url": row.get("source_url"),
                }
                for row in rows
            ]],
            "boundary": "相关性是检索信号，不等同于引用、因果或学术传承关系。",
        }

    def _answer_citations(self, question: str, node: dict[str, Any], limit: int) -> dict[str, Any]:
        rows = self.connection.execute(
            """
            SELECT edge.relation_type, edge.source_id, edge.target_id, edge.confidence,
                   edge.evidence_json, source.label AS source_label, target.label AS target_label,
                   source.year AS source_year, target.year AS target_year
            FROM edges AS edge
            JOIN nodes AS source ON source.node_id = edge.source_id
            JOIN nodes AS target ON target.node_id = edge.target_id
            WHERE edge.relation_type IN ('CITES','REFERENCES_WORK')
              AND (edge.source_id = ? OR edge.target_id = ?)
            ORDER BY edge.relation_type, source.label, target.label
            LIMIT ?
            """,
            (node["node_id"], node["node_id"], limit),
        ).fetchall()
        cites = [row for row in rows if row["relation_type"] == "CITES"]
        provisional = [row for row in rows if row["relation_type"] == "REFERENCES_WORK"]
        answer = (
            f"《{node['label']}》当前邻域内有 {len(cites)} 条已核验 CITES 边、"
            f"{len(provisional)} 条待解析参考文献边。"
        )
        if rows:
            answer += " 示例：" + "；".join(
                f"{row['source_label']} -> {row['target_label']}" for row in rows[:4]
            ) + "。"
        return {
            "question": question,
            "intent": "citation",
            "answer": answer,
            "evidence": [
                {
                    "kind": row["relation_type"],
                    "title": f"{row['source_label']} -> {row['target_label']}",
                    "node_id": row["target_id"] if row["source_id"] == node["node_id"] else row["source_id"],
                    "text": self._citation_evidence_text(row),
                    "score": row["confidence"],
                }
                for row in rows
            ],
            "nodes": [node],
            "boundary": "只统计当前图谱中已入库引用边；没有边不代表论文实际没有引用。",
        }

    def _citation_evidence_text(self, row: sqlite3.Row) -> str:
        evidence = _load_properties(row["evidence_json"])
        matches = evidence.get("matches") if isinstance(evidence.get("matches"), list) else []
        if matches and isinstance(matches[0], dict):
            return str(matches[0].get("raw_reference") or "")[:300]
        return f"{row['source_id']} {row['relation_type']} {row['target_id']}"

    def _answer_claims(self, question: str, node: dict[str, Any], limit: int) -> dict[str, Any]:
        table = self.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='claim_mentions'"
        ).fetchone()
        if table is None:
            rows = []
        else:
            rows = self.connection.execute(
                """
                SELECT claim_id, claim_text, claim_order, extraction_confidence,
                       temporal_text, publication_year
                FROM claim_mentions
                WHERE paper_id = ?
                ORDER BY claim_order
                LIMIT ?
                """,
                (node["node_id"], limit),
            ).fetchall()
        answer = f"《{node['label']}》当前抽取到 {len(rows)} 条可定位论点。"
        if rows:
            answer += " 主要论点：" + "；".join(row["claim_text"] for row in rows[:3]) + "。"
        return {
            "question": question,
            "intent": "claim",
            "answer": answer,
            "evidence": [
                {
                    "kind": "论点",
                    "title": f"论点 {row['claim_order']}",
                    "node_id": row["claim_id"],
                    "text": row["claim_text"],
                    "score": row["extraction_confidence"],
                }
                for row in rows
            ],
            "nodes": [node],
            "boundary": "论点来自摘要中的可定位句子；NLI 分数未校准，需结合原文证据审核。",
        }
