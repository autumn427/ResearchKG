from __future__ import annotations

from entity_graph import build_entity_graph, write_entity_graph
from llm_client import LLMResult
from review_loop import generate_review_with_peer_review, render_review_loop_markdown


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


def _sections(round_number: int) -> dict:
    return {
        "title": f"数字治理研究综述（第{round_number}轮）",
        "overview": "研究由制度条件逐步拓展到协同机制和新技术议题。[P1] [P2] [P3]",
        "scope_and_method": "基于冻结的图谱证据集开展封闭式综合。",
        "key_findings": [
            "制度协调构成早期研究重点。[P1]",
            "跨部门协同成为机制分析对象。[P2]",
            "生成式智能带来新的治理议题。[P3]",
        ],
        "thematic_synthesis": [
            {
                "title": "制度与协同",
                "narrative": "制度条件与协同机制构成相互衔接的研究层次。[P1] [P2]",
                "citations": ["P1", "P2"],
            },
            {
                "title": "技术议题",
                "narrative": "近期证据把生成式智能纳入数字治理议题。[P3]",
                "citations": ["P3"],
            },
        ],
        "development_stages": [
            {
                "title": "基础与机制",
                "period": "2018—2021",
                "narrative": "研究从制度基础推进到跨部门协同。[P1] [P2]",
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
            "现有证据不足以判断制度与技术议题之间的因果关系。[P1] [P3]",
            "协同机制与智能治理之间仍缺少直接比较证据。[P2] [P3]",
        ],
        "conclusions": "证据支持研究主题由制度、协同向新技术议题扩展。[P1] [P2] [P3]",
        "limitations": ["结论仅适用于冻结证据集。"],
    }


def _subscores(total: int) -> dict[str, int]:
    presets = {
        60: [18, 15, 12, 9, 6],
        70: [21, 18, 14, 10, 7],
        72: [22, 18, 14, 11, 7],
        76: [23, 19, 15, 11, 8],
        78: [24, 20, 15, 11, 8],
        88: [27, 22, 17, 13, 9],
    }
    values = presets[total]
    return dict(
        zip(
            [
                "evidence_faithfulness",
                "synthesis_completeness",
                "academic_rigor",
                "structure_readability",
                "citation_traceability",
            ],
            values,
        )
    )


class _LoopLLM:
    def __init__(self, scores: list[int]) -> None:
        self.scores = scores
        self.generation_calls = 0
        self.review_calls = 0

    def complete_json(self, *, task: str, prompt: str) -> LLMResult:
        if "generation" in task:
            self.generation_calls += 1
            output = _sections(self.generation_calls)
        else:
            score = self.scores[self.review_calls]
            self.review_calls += 1
            output = {
                "decision": "publish" if score >= 85 else "revise",
                "score_total": score,
                "subscores": _subscores(score),
                "hard_failures": [],
                "strengths": ["证据编号可追溯。"],
                "issues": [],
                "revision_instructions": ["加强跨文献比较。"],
                "summary": f"内部审稿得分 {score}。",
            }
        return LLMResult(
            task=task,
            model="test-loop-model",
            prompt=prompt,
            output=output,
            raw_text="{}",
        )


def _graph(tmp_path):
    nodes, edges = build_entity_graph(_papers())
    write_entity_graph(tmp_path, nodes, edges)
    return tmp_path / "graph.db"


def test_review_loop_stops_when_publication_threshold_is_met(tmp_path) -> None:
    client = _LoopLLM([70, 88])
    report = generate_review_with_peer_review(
        _graph(tmp_path),
        query="数字治理",
        generator_client=client,
        reviewer_client=client,
        rounds=5,
        publication_threshold=85,
    )
    markdown = render_review_loop_markdown(report)

    assert report["review_loop"]["threshold_met"] is True
    assert report["review_loop"]["selected_round"] == 2
    assert report["review_loop"]["completed_rounds"] == 2
    assert "88.00/100" in markdown
    assert "模型审稿 Agent" in markdown


def test_review_loop_selects_highest_score_after_five_rounds(tmp_path) -> None:
    client = _LoopLLM([60, 78, 72, 76, 70])
    report = generate_review_with_peer_review(
        _graph(tmp_path),
        query="数字治理",
        generator_client=client,
        reviewer_client=client,
        rounds=5,
        publication_threshold=85,
    )

    assert report["review_loop"]["threshold_met"] is False
    assert report["review_loop"]["selected_round"] == 2
    assert report["review_loop"]["selected_score"] == 78
    assert report["review_loop"]["completed_rounds"] == 5
    assert report["review_loop"]["stop_reason"] == "best_valid_candidate_after_max_rounds"
