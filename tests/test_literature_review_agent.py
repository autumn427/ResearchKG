from __future__ import annotations

from entity_graph import build_entity_graph, write_entity_graph
from literature_review_agent import (
    generate_literature_review,
    render_literature_review_markdown,
)
from llm_client import LLMResult


def _papers() -> list[dict]:
    return [
        {
            "paper_id": "p:early",
            "title": "数字治理的制度基础",
            "abstract": "数字治理依赖制度协调与公共参与。",
            "year": 2018,
            "venue": "治理研究",
            "keywords": ["数字治理"],
            "raw": {"authors": [{"name": "甲"}]},
        },
        {
            "paper_id": "p:middle",
            "title": "数字治理的协同机制",
            "abstract": "跨部门协同影响公共服务能力。",
            "year": 2021,
            "venue": "治理研究",
            "keywords": ["数字治理"],
            "raw": {"authors": [{"name": "乙"}]},
            "references": ["p:early"],
        },
        {
            "paper_id": "p:recent",
            "title": "生成式智能与数字治理",
            "abstract": "生成式智能带来新的治理议题。",
            "year": 2025,
            "venue": "治理研究",
            "keywords": ["数字治理"],
            "raw": {"authors": [{"name": "丙"}]},
            "references": ["p:middle"],
        },
    ]


def test_deterministic_review_has_citations_and_boundaries(tmp_path) -> None:
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    report = generate_literature_review(
        tmp_path / "graph.db",
        query="数字治理",
        depth=2,
        branching=2,
        max_nodes=8,
    )
    markdown = render_literature_review_markdown(report)

    assert report["mode"] == "deterministic"
    assert len(report["evidence_catalog"]) == 3
    assert report["sections"]["development_stages"]
    assert "[P1]" in markdown
    assert "## 主题综合" in markdown
    assert "| 纳入论文 | 3 篇 |" in markdown
    assert "证据目录" in markdown
    assert "语义相似" in "".join(report["boundaries"])


class _ReviewLLM:
    def complete_json(self, *, task: str, prompt: str) -> LLMResult:
        output = {
            "title": "数字治理研究综述",
            "overview": "现有研究从制度基础逐步拓展到协同机制与智能治理议题。[P1] [P2] [P3]",
            "scope_and_method": "基于给定图谱证据进行封闭式综合。",
            "key_findings": [
                "制度协调构成早期研究重点。[P1]",
                "跨部门协同成为机制分析对象。[P2]",
                "生成式智能带来新的治理议题。[P3]",
            ],
            "thematic_synthesis": [
                {
                    "title": "制度与协同",
                    "narrative": "制度基础与跨部门协同分别对应治理条件和实现机制。[P1] [P2]",
                    "citations": ["P1", "P2"],
                },
                {
                    "title": "技术议题拓展",
                    "narrative": "近期研究把生成式智能纳入数字治理问题域。[P3]",
                    "citations": ["P3"],
                },
            ],
            "development_stages": [
                {
                    "title": "基础形成",
                    "period": "2018—2021",
                    "narrative": "研究由制度基础推进到跨部门协同机制。[P1] [P2]",
                    "citations": ["P1", "P2"],
                },
                {
                    "title": "议题拓展",
                    "period": "2025",
                    "narrative": "生成式智能成为新的治理议题。[P3]",
                    "citations": ["P3"],
                },
            ],
            "debates": [],
            "research_gaps": [
                "现有证据尚不足以判断制度与技术议题之间的因果关系。[P1] [P3]",
                "跨部门协同与智能治理之间仍缺少直接比较证据。[P2] [P3]",
            ],
            "conclusions": "证据支持研究主题由制度条件、协同机制向新技术议题扩展。[P1] [P2] [P3]",
            "limitations": ["样本规模有限，结论只适用于给定证据集。"],
        }
        return LLMResult(task=task, model="test-model", prompt=prompt, output=output, raw_text="{}")


def test_llm_review_requires_and_renders_cross_paper_synthesis(tmp_path) -> None:
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    report = generate_literature_review(
        tmp_path / "graph.db",
        query="数字治理",
        depth=2,
        branching=2,
        max_nodes=8,
        llm_client=_ReviewLLM(),
    )
    markdown = render_literature_review_markdown(report)

    assert report["mode"] == "llm_evidence_constrained"
    assert report["review_agent_version"].endswith(".v2")
    assert "### 制度与协同" in markdown
    assert "模型：`test-model`" in markdown
