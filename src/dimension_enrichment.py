from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from entity_graph import DIMENSION_RELATIONS, NODE_LABELS
from fileio import normalize_space
from neo4j_http import Neo4jHTTPClient, ensure_researchkg_schema


DIMENSION_ENRICHMENT_VERSION = "researchkg.dimension_enrichment.rules.v2"
DIMENSION_SYNC_VERSION = "researchkg.dimension_neo4j_sync.v2"
EXTRACTOR_NAME = "dimension_enrichment"


@dataclass(frozen=True)
class DimensionRule:
    rule_id: str
    dimension_type: str
    label: str
    patterns: tuple[str, ...]
    confidence: float


def _rule(
    rule_id: str,
    dimension_type: str,
    label: str,
    confidence: float,
    *patterns: str,
) -> DimensionRule:
    return DimensionRule(rule_id, dimension_type, label, tuple(patterns), confidence)


# Rules deliberately require explicit textual cues. They do not infer a school or method
# merely from a topic, author, venue, or citation neighborhood.
RULES: tuple[DimensionRule, ...] = (
    # Research methods
    _rule("method.did", "method", "双重差分法（DID）", 0.97, r"双重差分(?:法|模型|方法)?", r"difference[- ]in[- ]differences?", r"(?<![a-z])DID(?![a-z])"),
    _rule("method.rdd", "method", "断点回归", 0.97, r"断点回归", r"regression discontinuity"),
    _rule("method.iv", "method", "工具变量法", 0.95, r"工具变量(?:法|方法|估计)?", r"instrumental variables?"),
    _rule("method.psm", "method", "倾向得分匹配", 0.96, r"倾向得分匹配", r"倾向评分匹配", r"propensity score matching"),
    _rule("method.scm", "method", "合成控制法", 0.96, r"合成控制法?", r"synthetic control"),
    _rule("method.sem", "method", "结构方程模型", 0.96, r"结构方程(?:模型|建模)?", r"structural equation model"),
    _rule("method.panel", "method", "面板数据模型", 0.93, r"面板数据", r"面板模型", r"panel data"),
    _rule("method.spatial", "method", "空间计量", 0.95, r"空间计量", r"空间杜宾", r"空间自回归", r"spatial econometric"),
    _rule("method.regression", "method", "回归分析", 0.88, r"回归分析", r"回归模型", r"多元回归", r"logit回归", r"probit回归"),
    _rule("method.survey", "method", "问卷调查", 0.95, r"问卷调查", r"问卷数据", r"调查问卷", r"questionnaire survey"),
    _rule("method.interview", "method", "访谈法", 0.91, r"深度访谈", r"半结构式访谈", r"访谈法", r"访谈资料", r"访谈数据"),
    _rule("method.case", "method", "案例研究", 0.91, r"案例研究", r"案例分析", r"个案研究", r"case stud(?:y|ies)"),
    _rule("method.grounded", "method", "扎根理论", 0.97, r"扎根理论", r"grounded theory"),
    _rule("method.experiment", "method", "实验研究", 0.92, r"实验研究", r"实验设计", r"现场实验", r"随机对照实验", r"自然实验"),
    _rule("method.text", "method", "文本分析", 0.92, r"文本分析", r"文本挖掘", r"语料库分析", r"text mining"),
    _rule("method.content", "method", "内容分析", 0.92, r"内容分析法?", r"content analysis"),
    _rule("method.comparative", "method", "比较研究", 0.88, r"比较研究", r"比较分析", r"跨国比较", r"跨地区比较"),
    _rule("method.bibliometric", "method", "文献计量", 0.96, r"文献计量", r"知识图谱分析", r"共词分析", r"共被引分析", r"bibliometric"),
    _rule("method.network", "method", "社会网络分析", 0.95, r"社会网络分析", r"社会网络模型", r"social network analysis"),
    _rule("method.ethnography", "method", "民族志与田野调查", 0.95, r"民族志", r"田野调查", r"田野研究", r"参与式观察", r"ethnograph"),
    _rule("method.historical", "method", "历史研究法", 0.87, r"历史研究法", r"历史分析法", r"历史文献法"),
    _rule("method.io", "method", "投入产出分析", 0.96, r"投入产出(?:表|模型|分析)", r"input[- ]output analysis"),
    _rule("method.cge", "method", "可计算一般均衡模型", 0.97, r"可计算一般均衡", r"CGE模型", r"computable general equilibrium"),

    # Explicit schools, traditions, and theoretical currents
    _rule("school.marxism", "research_school", "马克思主义", 0.96, r"马克思主义", r"马克思(?:主义)?政治经济学"),
    _rule("school.new_institutional_economics", "research_school", "新制度经济学", 0.98, r"新制度经济学"),
    _rule("school.historical_institutionalism", "research_school", "历史制度主义", 0.98, r"历史制度主义"),
    _rule("school.institutionalism", "research_school", "制度主义", 0.93, r"(?<!新)(?<!历史)制度主义"),
    _rule("school.keynesian", "research_school", "凯恩斯主义", 0.98, r"凯恩斯主义", r"凯恩斯学派"),
    _rule("school.neoclassical", "research_school", "新古典经济学", 0.98, r"新古典经济学", r"新古典学派"),
    _rule("school.chicago", "research_school", "芝加哥学派", 0.99, r"芝加哥学派"),
    _rule("school.frankfurt", "research_school", "法兰克福学派", 0.99, r"法兰克福学派"),
    _rule("school.behavioral", "research_school", "行为经济学", 0.98, r"行为经济学"),
    _rule("school.evolutionary", "research_school", "演化经济学", 0.98, r"演化经济学", r"进化经济学"),
    _rule("school.rational_choice", "research_school", "理性选择理论", 0.97, r"理性选择理论", r"理性选择学派"),
    _rule("school.structural_functionalism", "research_school", "结构功能主义", 0.98, r"结构功能主义"),
    _rule("school.symbolic_interactionism", "research_school", "符号互动论", 0.98, r"符号互动论", r"符号互动主义"),
    _rule("school.dependency", "research_school", "依附理论", 0.97, r"依附理论", r"依附学派"),
    _rule("school.world_system", "research_school", "世界体系理论", 0.97, r"世界体系理论", r"世界系统理论"),
    _rule("school.feminism", "research_school", "女性主义", 0.96, r"女性主义", r"女权主义"),
    _rule("school.postmodern", "research_school", "后现代主义", 0.96, r"后现代主义", r"后现代思潮"),

    # Application sectors / industries
    _rule("industry.agriculture", "industry", "农业与乡村", 0.90, r"农业(?:产业|生产|发展)?", r"乡村振兴", r"农村(?:经济|发展|治理|金融)", r"农产品", r"粮食安全", r"畜牧业"),
    _rule("industry.manufacturing", "industry", "制造业", 0.94, r"制造业", r"制造企业", r"智能制造", r"工业企业"),
    _rule("industry.finance", "industry", "金融业", 0.92, r"金融业", r"金融市场", r"商业银行", r"银行业", r"保险业", r"证券市场", r"资本市场", r"普惠金融", r"金融科技"),
    _rule("industry.digital", "industry", "数字经济与互联网", 0.92, r"数字经济", r"平台经济", r"互联网平台", r"电子商务", r"数字产业", r"网络平台"),
    _rule("industry.education", "industry", "教育与培训", 0.89, r"教育政策", r"教育治理", r"高等教育", r"职业教育", r"基础教育", r"教育产业", r"学校治理", r"教师教育"),
    _rule("industry.health", "industry", "医疗健康", 0.92, r"医疗服务", r"医疗保障", r"卫生服务", r"公共卫生", r"医院管理", r"医药产业", r"健康产业"),
    _rule("industry.culture", "industry", "文化传媒", 0.91, r"文化产业", r"新闻传播", r"传媒业", r"媒体融合", r"出版业", r"影视产业", r"动漫产业"),
    _rule("industry.tourism", "industry", "旅游业", 0.94, r"旅游业", r"旅游产业", r"旅游市场", r"旅游经济", r"旅游目的地", r"景区治理"),
    _rule("industry.energy_environment", "industry", "能源与环保", 0.90, r"能源产业", r"能源转型", r"电力市场", r"煤炭产业", r"石油产业", r"碳排放", r"环境治理", r"环保产业"),
    _rule("industry.transport", "industry", "交通物流", 0.91, r"交通运输", r"物流业", r"物流产业", r"供应链管理", r"航运业", r"铁路运输", r"航空运输"),
    _rule("industry.real_estate", "industry", "房地产与建筑", 0.93, r"房地产", r"建筑业", r"住房市场", r"住宅市场"),
    _rule("industry.public_service", "industry", "公共治理与社会服务", 0.87, r"公共服务", r"社会保障", r"养老服务", r"基层治理", r"社区治理", r"公共管理"),
    _rule("industry.legal", "industry", "法律与司法", 0.90, r"法律服务", r"司法改革", r"司法实践", r"法院治理", r"检察机关"),

    # Innovation contribution types; only explicit contribution/evidence phrases are used.
    _rule("innovation.theory", "innovation_type", "理论型创新", 0.91, r"理论创新", r"理论贡献", r"理论拓展", r"拓展了.{0,16}理论", r"提出.{0,16}理论框架"),
    _rule("innovation.method", "innovation_type", "方法型创新", 0.93, r"方法创新", r"方法贡献", r"提出.{0,16}新方法", r"改进了.{0,16}方法"),
    _rule("innovation.empirical", "innovation_type", "实证型贡献", 0.88, r"实证研究", r"实证检验", r"经验证据", r"实证结果(?:表明|显示)"),
    _rule("innovation.policy", "innovation_type", "政策应用型贡献", 0.84, r"政策建议", r"政策启示", r"治理路径", r"实践路径", r"对策建议", r"机制设计"),
    _rule("innovation.measurement", "innovation_type", "数据测度型创新", 0.90, r"构建.{0,16}指标体系", r"指标体系构建", r"测度方法", r"测算方法", r"首次测算", r"数据库建设"),

    # Broad research fields are retained because the project taxonomy includes them.
    _rule("field.marxism", "research_field", "马克思主义理论", 0.94, r"马克思主义", r"毛泽东思想", r"中国特色社会主义理论"),
    _rule("field.philosophy", "research_field", "哲学", 0.88, r"哲学研究", r"政治哲学", r"伦理学", r"认识论", r"现象学", r"形而上学"),
    _rule("field.economics", "research_field", "经济学", 0.86, r"经济学", r"经济增长", r"经济发展", r"宏观经济", r"微观经济", r"政治经济学"),
    _rule("field.politics", "research_field", "政治学", 0.88, r"政治学", r"政治制度", r"政治治理", r"国际政治", r"比较政治"),
    _rule("field.sociology", "research_field", "社会学", 0.89, r"社会学", r"社会结构", r"社会分层", r"社会变迁", r"社会治理"),
    _rule("field.law", "research_field", "法学", 0.88, r"法学", r"法律制度", r"法治", r"司法", r"立法"),
    _rule("field.education", "research_field", "教育学", 0.89, r"教育学", r"教育政策", r"教育治理", r"高等教育", r"职业教育", r"基础教育"),
    _rule("field.history", "research_field", "历史学", 0.88, r"历史学", r"历史研究", r"史学", r"近代史", r"现代史"),
    _rule("field.communication", "research_field", "新闻传播学", 0.91, r"新闻传播", r"传播学", r"媒体融合", r"舆论传播"),
    _rule("field.management", "research_field", "管理学", 0.85, r"管理学", r"企业管理", r"组织管理", r"战略管理", r"人力资源管理"),
    _rule("field.public_admin", "research_field", "公共管理", 0.89, r"公共管理", r"公共政策", r"公共治理", r"行政管理"),
    _rule("field.psychology", "research_field", "心理学", 0.91, r"心理学", r"心理机制", r"心理健康", r"认知心理"),
    _rule("field.literature", "research_field", "语言文学", 0.86, r"语言学", r"文学研究", r"文学理论", r"叙事学", r"语用学"),
)


# Journal classification is used only as evidence for the broad research-field
# dimension. It is never used to infer a method, school, industry, or innovation
# type. Patterns intentionally cover discipline-specific venues and exclude
# general social-science journals.
VENUE_FIELD_RULES: tuple[DimensionRule, ...] = (
    _rule("venue_field.marxism", "research_field", "马克思主义理论", 0.95, r"马克思主义研究", r"毛泽东邓小平理论研究"),
    _rule("venue_field.philosophy", "research_field", "哲学", 0.94, r"哲学研究", r"哲学动态", r"世界哲学", r"现代哲学", r"中国哲学史", r"道德与文明", r"伦理学研究", r"逻辑学研究", r"周易研究"),
    _rule("venue_field.economics", "research_field", "经济学", 0.94, r"经济研究", r"经济学(?:季刊)?", r"世界经济", r"财贸经济", r"金融研究", r"中国工业经济", r"保险研究", r"数量经济技术经济研究", r"国际金融研究"),
    _rule("venue_field.politics", "research_field", "政治学", 0.94, r"政治学研究", r"世界经济与政治", r"国际政治研究", r"当代亚太", r"外交评论"),
    _rule("venue_field.sociology", "research_field", "社会学", 0.95, r"社会学研究", r"^社会$", r"人口研究", r"人口学刊"),
    _rule("venue_field.law", "research_field", "法学", 0.95, r"中国法学", r"法学研究", r"现代法学", r"法律科学", r"法商研究", r"法学家", r"法制与社会发展"),
    _rule("venue_field.education", "research_field", "教育学", 0.94, r"教育研究", r"高等教育研究", r"教育发展研究", r"比较教育研究", r"课程[·•]教材[·•]教法", r"教师教育研究"),
    _rule("venue_field.history", "research_field", "历史学", 0.95, r"历史研究", r"近代史研究", r"史学月刊", r"中国史研究", r"世界历史", r"中共党史研究", r"考古(?:学报)?"),
    _rule("venue_field.communication", "research_field", "新闻传播学", 0.95, r"新闻与传播研究", r"国际新闻界", r"现代传播", r"新闻大学"),
    _rule("venue_field.management", "research_field", "管理学", 0.94, r"管理世界", r"管理科学学报", r"南开管理评论", r"科研管理", r"会计研究", r"科学学研究", r"中国软科学"),
    _rule("venue_field.public_admin", "research_field", "公共管理", 0.95, r"公共管理学报", r"中国行政管理", r"行政论坛"),
    _rule("venue_field.psychology", "research_field", "心理学", 0.96, r"心理学报", r"心理科学(?:进展)?", r"心理发展与教育", r"应用心理学"),
    _rule("venue_field.literature", "research_field", "语言文学", 0.94, r"文艺研究", r"文学评论", r"文艺争鸣", r"中国现代文学研究丛刊", r"外国文学评论", r"中国语文", r"外语教学与研究", r"语言研究"),
)


MAX_LABELS_PER_DIMENSION = {
    "research_field": 2,
    "method": 4,
    "research_school": 3,
    "industry": 3,
    "innovation_type": 3,
}


def _connect(db_path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if read_only:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only = ON")
    else:
        connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def _stable_id(node_type: str, value: str) -> str:
    key = normalize_space(value).casefold()
    digest = hashlib.sha256(f"{node_type}\0{key}".encode("utf-8")).hexdigest()[:24]
    return f"{node_type}:{digest}"


def _edge_id(source_id: str, relation_type: str, target_id: str, paper_id: str) -> str:
    raw = f"{source_id}\0{relation_type}\0{target_id}\0{paper_id}"
    return "edge:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _label_id(paper_id: str, dimension_type: str, label: str) -> str:
    raw = f"{paper_id}\0{dimension_type}\0{label}"
    return "dimension-label:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _content_hash(title: str, abstract: str, venues: Iterable[str] = ()) -> str:
    venue_text = "\0".join(sorted({normalize_space(value) for value in venues if value}))
    return hashlib.sha256(f"{title}\0{abstract}\0{venue_text}".encode("utf-8")).hexdigest()


def _snippet(text: str, start: int, end: int, radius: int = 52) -> str:
    left = max(0, start - radius)
    right = min(len(text), end + radius)
    prefix = "…" if left else ""
    suffix = "…" if right < len(text) else ""
    return prefix + normalize_space(text[left:right]) + suffix


def extract_paper_dimensions(
    *, paper_id: str, title: str, abstract: str, venues: Iterable[str] = ()
) -> list[dict[str, Any]]:
    fields = (("title", normalize_space(title)), ("properties.abstract", normalize_space(abstract)))
    selected: dict[tuple[str, str], dict[str, Any]] = {}
    for rule in RULES:
        found: dict[str, Any] | None = None
        for evidence_path, text in fields:
            if not text:
                continue
            for pattern in rule.patterns:
                match = re.search(pattern, text, flags=re.IGNORECASE)
                if match is None:
                    continue
                confidence = min(0.99, rule.confidence + (0.02 if evidence_path == "title" else 0.0))
                found = {
                    "label_id": _label_id(paper_id, rule.dimension_type, rule.label),
                    "paper_id": paper_id,
                    "dimension_type": rule.dimension_type,
                    "label": rule.label,
                    "confidence": round(confidence, 4),
                    "evidence_path": evidence_path,
                    "evidence_text": _snippet(text, match.start(), match.end()),
                    "matched_text": match.group(0),
                    "rule_id": rule.rule_id,
                }
                break
            if found is not None:
                break
        if found is None:
            continue
        key = (rule.dimension_type, rule.label)
        previous = selected.get(key)
        if previous is None or found["confidence"] > previous["confidence"]:
            selected[key] = found

    for venue in sorted({normalize_space(value) for value in venues if normalize_space(value)}):
        for rule in VENUE_FIELD_RULES:
            match = next(
                (re.search(pattern, venue, flags=re.IGNORECASE) for pattern in rule.patterns if re.search(pattern, venue, flags=re.IGNORECASE)),
                None,
            )
            if match is None:
                continue
            found = {
                "label_id": _label_id(paper_id, rule.dimension_type, rule.label),
                "paper_id": paper_id,
                "dimension_type": rule.dimension_type,
                "label": rule.label,
                "confidence": round(rule.confidence, 4),
                "evidence_path": "relations.PUBLISHED_IN.label",
                "evidence_text": venue,
                "matched_text": match.group(0),
                "rule_id": rule.rule_id,
            }
            key = (rule.dimension_type, rule.label)
            previous = selected.get(key)
            if previous is None or found["confidence"] > previous["confidence"]:
                selected[key] = found
            break

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for result in selected.values():
        grouped[result["dimension_type"]].append(result)
    output: list[dict[str, Any]] = []
    for dimension_type, results in sorted(grouped.items()):
        results.sort(key=lambda row: (-row["confidence"], row["rule_id"], row["label"]))
        output.extend(results[: MAX_LABELS_PER_DIMENSION[dimension_type]])
    return output


def ensure_dimension_enrichment_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS paper_dimension_labels (
          label_id TEXT PRIMARY KEY,
          paper_id TEXT NOT NULL REFERENCES nodes(node_id),
          dimension_type TEXT NOT NULL,
          label TEXT NOT NULL,
          confidence REAL NOT NULL,
          evidence_path TEXT NOT NULL,
          evidence_text TEXT NOT NULL,
          matched_text TEXT NOT NULL,
          rule_id TEXT NOT NULL,
          content_sha256 TEXT NOT NULL,
          extractor_version TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'active',
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_dimension_labels_paper_status
          ON paper_dimension_labels(paper_id, status, dimension_type);
        CREATE INDEX IF NOT EXISTS idx_dimension_labels_type_label
          ON paper_dimension_labels(dimension_type, label, status);
        CREATE TABLE IF NOT EXISTS dimension_enrichment_runs (
          run_id TEXT PRIMARY KEY,
          schema_version TEXT NOT NULL,
          status TEXT NOT NULL,
          papers_scanned INTEGER NOT NULL,
          papers_labeled INTEGER NOT NULL,
          labels_written INTEGER NOT NULL,
          edges_deleted INTEGER NOT NULL,
          started_at TEXT NOT NULL,
          finished_at TEXT,
          report_json TEXT NOT NULL
        );
        """
    )


def enrich_paper_dimensions(
    db_path: str | Path,
    *,
    paper_ids: Iterable[str] | None = None,
    limit: int = 0,
    apply: bool = False,
) -> dict[str, Any]:
    if limit < 0:
        raise ValueError("limit must be non-negative")
    requested_ids = list(dict.fromkeys(str(value) for value in (paper_ids or []) if str(value)))
    connection = _connect(db_path)
    started_at = datetime.now(timezone.utc).isoformat()
    try:
        parameters: list[Any] = []
        clauses = ["node_type='paper'", "COALESCE(json_extract(properties_json, '$.lifecycle'), 'active')<>'deleted'"]
        if requested_ids:
            clauses.append("node_id IN (" + ",".join("?" for _ in requested_ids) + ")")
            parameters.extend(requested_ids)
        query = (
            "SELECT node_id, title, label, properties_json FROM nodes WHERE "
            + " AND ".join(clauses)
            + " ORDER BY node_id"
        )
        if limit:
            query += " LIMIT ?"
            parameters.append(limit)
        papers = connection.execute(query, parameters).fetchall()
        venue_by_paper: dict[str, list[str]] = defaultdict(list)
        for row in connection.execute(
            """
            SELECT e.source_id AS paper_id, n.label AS venue
            FROM edges e JOIN nodes n ON n.node_id=e.target_id
            WHERE e.relation_type='PUBLISHED_IN' AND n.node_type='venue'
            """
        ):
            venue_by_paper[str(row["paper_id"])].append(normalize_space(row["venue"]))
        labels: list[dict[str, Any]] = []
        scanned_ids: list[str] = []
        for paper in papers:
            props = json.loads(paper["properties_json"] or "{}")
            paper_id = str(paper["node_id"])
            title = normalize_space(paper["title"] or paper["label"])
            abstract = normalize_space(props.get("abstract"))
            venues = venue_by_paper.get(paper_id, [])
            content_sha256 = _content_hash(title, abstract, venues)
            scanned_ids.append(paper_id)
            for result in extract_paper_dimensions(
                paper_id=paper_id, title=title, abstract=abstract, venues=venues
            ):
                result["content_sha256"] = content_sha256
                labels.append(result)

        label_counts = Counter((row["dimension_type"], row["label"]) for row in labels)
        paper_coverage: dict[str, set[str]] = defaultdict(set)
        for row in labels:
            paper_coverage[row["dimension_type"]].add(row["paper_id"])
        report: dict[str, Any] = {
            "schema_version": DIMENSION_ENRICHMENT_VERSION,
            "applied": apply,
            "papers_scanned": len(papers),
            "papers_labeled": len({row["paper_id"] for row in labels}),
            "labels_found": len(labels),
            "coverage_by_dimension": {
                dimension: {
                    "papers": len(paper_coverage.get(dimension, set())),
                    "coverage": round(len(paper_coverage.get(dimension, set())) / len(papers), 6)
                    if papers
                    else 0.0,
                    "labels": sum(count for (kind, _), count in label_counts.items() if kind == dimension),
                }
                for dimension in MAX_LABELS_PER_DIMENSION
            },
            "top_labels": {
                dimension: [
                    {"label": label, "count": count}
                    for (kind, label), count in label_counts.most_common()
                    if kind == dimension
                ][:20]
                for dimension in MAX_LABELS_PER_DIMENSION
            },
            "evidence_policy": "explicit title/abstract cue, plus discipline-specific venue evidence for research_field only; stored snippet, path, rule, content hash, and version",
        }
        if not apply:
            report["preview"] = labels[:20]
            return report

        ensure_dimension_enrichment_schema(connection)
        now = datetime.now(timezone.utc).isoformat()
        current_edge_ids: set[str] = set()
        dimension_node_ids: set[str] = set()
        with connection:
            connection.execute("CREATE TEMP TABLE selected_dimension_papers(paper_id TEXT PRIMARY KEY)")
            connection.executemany(
                "INSERT INTO selected_dimension_papers(paper_id) VALUES (?)",
                [(paper_id,) for paper_id in scanned_ids],
            )
            connection.execute(
                """
                UPDATE paper_dimension_labels SET status='stale', updated_at=?
                WHERE status='active' AND paper_id IN (SELECT paper_id FROM selected_dimension_papers)
                """,
                (now,),
            )
            old_edge_ids = {
                str(row[0])
                for row in connection.execute(
                    """
                    SELECT edge_id FROM edges
                    WHERE source_id IN (SELECT paper_id FROM selected_dimension_papers)
                      AND json_extract(properties_json, '$.extractor')=?
                    """,
                    (EXTRACTOR_NAME,),
                )
            }
            for row in labels:
                dimension_type = row["dimension_type"]
                relation_type = DIMENSION_RELATIONS[dimension_type]
                node_id = _stable_id(dimension_type, row["label"])
                edge_id = _edge_id(row["paper_id"], relation_type, node_id, row["paper_id"])
                dimension_node_ids.add(node_id)
                current_edge_ids.add(edge_id)
                node_props = {
                    "source": EXTRACTOR_NAME,
                    "dimension_id": dimension_type,
                    "taxonomy_version": DIMENSION_ENRICHMENT_VERSION,
                }
                connection.execute(
                    """
                    INSERT INTO nodes(node_id,node_type,label,title,year,source,source_url,properties_json)
                    VALUES (?, ?, ?, NULL, NULL, ?, '', ?)
                    ON CONFLICT(node_id) DO UPDATE SET label=excluded.label
                    """,
                    (
                        node_id,
                        dimension_type,
                        row["label"],
                        EXTRACTOR_NAME,
                        json.dumps(node_props, ensure_ascii=False),
                    ),
                )
                evidence = {
                    "source": EXTRACTOR_NAME,
                    "source_paper_id": row["paper_id"],
                    "evidence_path": row["evidence_path"],
                    "evidence_text": row["evidence_text"],
                    "matched_text": row["matched_text"],
                    "rule_id": row["rule_id"],
                    "extractor_version": DIMENSION_ENRICHMENT_VERSION,
                }
                edge_props = {
                    "extractor": EXTRACTOR_NAME,
                    "label_id": row["label_id"],
                    "rule_id": row["rule_id"],
                    "matched_text": row["matched_text"],
                    "content_sha256": row["content_sha256"],
                    "extractor_version": DIMENSION_ENRICHMENT_VERSION,
                }
                connection.execute(
                    """
                    INSERT INTO edges(edge_id,source_id,target_id,relation_type,confidence,evidence_json,properties_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(edge_id) DO UPDATE SET
                      confidence=excluded.confidence,
                      evidence_json=excluded.evidence_json,
                      properties_json=excluded.properties_json
                    """,
                    (
                        edge_id,
                        row["paper_id"],
                        node_id,
                        relation_type,
                        row["confidence"],
                        json.dumps(evidence, ensure_ascii=False),
                        json.dumps(edge_props, ensure_ascii=False),
                    ),
                )
                connection.execute(
                    """
                    INSERT INTO paper_dimension_labels(
                      label_id,paper_id,dimension_type,label,confidence,evidence_path,
                      evidence_text,matched_text,rule_id,content_sha256,extractor_version,
                      status,created_at,updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
                    ON CONFLICT(label_id) DO UPDATE SET
                      confidence=excluded.confidence,
                      evidence_path=excluded.evidence_path,
                      evidence_text=excluded.evidence_text,
                      matched_text=excluded.matched_text,
                      rule_id=excluded.rule_id,
                      content_sha256=excluded.content_sha256,
                      extractor_version=excluded.extractor_version,
                      status='active', updated_at=excluded.updated_at
                    """,
                    (
                        row["label_id"], row["paper_id"], dimension_type, row["label"],
                        row["confidence"], row["evidence_path"], row["evidence_text"],
                        row["matched_text"], row["rule_id"], row["content_sha256"],
                        DIMENSION_ENRICHMENT_VERSION, now, now,
                    ),
                )
            stale_edge_ids = sorted(old_edge_ids - current_edge_ids)
            for offset in range(0, len(stale_edge_ids), 400):
                chunk = stale_edge_ids[offset : offset + 400]
                connection.execute(
                    "DELETE FROM edges WHERE edge_id IN (" + ",".join("?" for _ in chunk) + ")",
                    chunk,
                )
            connection.execute(
                """
                DELETE FROM nodes
                WHERE source=? AND node_type IN ('research_field','method','research_school','industry','innovation_type')
                  AND NOT EXISTS (
                    SELECT 1 FROM edges WHERE source_id=nodes.node_id OR target_id=nodes.node_id
                  )
                """,
                (EXTRACTOR_NAME,),
            )
            run_id = "dimension-enrichment-run:" + uuid.uuid4().hex
            report.update(
                {
                    "run_id": run_id,
                    "labels_written": len(labels),
                    "dimension_nodes_upserted": len(dimension_node_ids),
                    "edges_upserted": len(current_edge_ids),
                    "stale_edges_deleted": len(stale_edge_ids),
                }
            )
            connection.execute(
                """
                INSERT INTO dimension_enrichment_runs
                VALUES (?, ?, 'completed', ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id, DIMENSION_ENRICHMENT_VERSION, len(papers),
                    report["papers_labeled"], len(labels), len(stale_edge_ids),
                    started_at, now, json.dumps(report, ensure_ascii=False),
                ),
            )
        return report
    finally:
        connection.close()


def dimension_enrichment_status(db_path: str | Path) -> dict[str, Any]:
    connection = _connect(db_path, read_only=True)
    try:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_dimension_labels'"
        ).fetchone()
        if table is None:
            return {"schema_version": DIMENSION_ENRICHMENT_VERSION, "available": False}
        counts = [
            dict(row)
            for row in connection.execute(
                """
                SELECT dimension_type, COUNT(*) AS labels, COUNT(DISTINCT paper_id) AS papers
                FROM paper_dimension_labels WHERE status='active'
                GROUP BY dimension_type ORDER BY dimension_type
                """
            )
        ]
        latest = connection.execute(
            """
            SELECT run_id, schema_version, status, papers_scanned, papers_labeled,
                   labels_written, edges_deleted, started_at, finished_at
            FROM dimension_enrichment_runs ORDER BY started_at DESC LIMIT 1
            """
        ).fetchone()
        return {
            "schema_version": DIMENSION_ENRICHMENT_VERSION,
            "available": True,
            "dimensions": counts,
            "latest_run": dict(latest) if latest else None,
        }
    finally:
        connection.close()


def sync_dimensions_to_neo4j(
    db_path: str | Path,
    client: Neo4jHTTPClient,
    *,
    batch_size: int = 500,
    apply: bool = False,
) -> dict[str, Any]:
    if not 1 <= batch_size <= 1000:
        raise ValueError("batch_size must be between 1 and 1000")
    connection = _connect(db_path, read_only=True)
    try:
        nodes_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in connection.execute(
            """
            SELECT DISTINCT n.node_id,n.node_type,n.label,n.source,n.properties_json
            FROM nodes AS n JOIN edges AS e ON e.target_id=n.node_id
            WHERE json_extract(e.properties_json, '$.extractor')=?
            ORDER BY n.node_type,n.node_id
            """,
            (EXTRACTOR_NAME,),
        ):
            nodes_by_type[str(row["node_type"])].append(dict(row))
        edges_by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in connection.execute(
            """
            SELECT edge_id,source_id,target_id,relation_type,confidence,evidence_json,properties_json
            FROM edges WHERE json_extract(properties_json, '$.extractor')=?
            ORDER BY relation_type,source_id,target_id
            """,
            (EXTRACTOR_NAME,),
        ):
            edges_by_type[str(row["relation_type"])].append(dict(row))
        paper_ids = [
            str(row[0])
            for row in connection.execute(
                "SELECT node_id FROM nodes WHERE node_type='paper' ORDER BY node_id"
            )
        ]
    finally:
        connection.close()
    report: dict[str, Any] = {
        "schema_version": DIMENSION_SYNC_VERSION,
        "applied": apply,
        "nodes": sum(len(rows) for rows in nodes_by_type.values()),
        "edges": sum(len(rows) for rows in edges_by_type.values()),
        "node_types": {kind: len(rows) for kind, rows in sorted(nodes_by_type.items())},
        "relation_types": {kind: len(rows) for kind, rows in sorted(edges_by_type.items())},
        "batches": 0,
    }
    if not apply:
        return report

    ensure_researchkg_schema(client)
    for node_type, rows in sorted(nodes_by_type.items()):
        label = NODE_LABELS[node_type]
        statement = f"""
        UNWIND $rows AS row
        MERGE (node:Entity:{label} {{node_id: row.node_id}})
        SET node.node_type=row.node_type, node.label=row.label, node.source=row.source,
            node.properties_json=row.properties_json
        RETURN count(node) AS merged
        """
        for offset in range(0, len(rows), batch_size):
            client.query(statement, {"rows": rows[offset : offset + batch_size]})
            report["batches"] += 1

    source_batches = [paper_ids[offset : offset + batch_size] for offset in range(0, len(paper_ids), batch_size)]
    for relation_type in sorted(set(DIMENSION_RELATIONS.values())):
        rows = edges_by_type.get(relation_type, [])
        by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in rows:
            by_source[row["source_id"]].append(row)
        statement = f"""
        UNWIND $source_ids AS source_id
        MATCH (source:Entity {{node_id: source_id}})
        OPTIONAL MATCH (source)-[old:{relation_type}]->()
        WHERE old.provenance STARTS WITH $provenance_prefix
        WITH collect(old) AS old_relations
        FOREACH (relationship IN old_relations | DELETE relationship)
        WITH size(old_relations) AS deleted
        CALL {{
          UNWIND $rows AS row
          MATCH (source:Entity {{node_id: row.source_id}})
          MATCH (target:Entity {{node_id: row.target_id}})
          MERGE (source)-[relationship:{relation_type} {{edge_id: row.edge_id}}]->(target)
          SET relationship.confidence=row.confidence,
              relationship.evidence_json=row.evidence_json,
              relationship.properties_json=row.properties_json,
              relationship.provenance=$provenance
          RETURN count(relationship) AS merged
        }}
        RETURN deleted, merged
        """
        for source_ids in source_batches:
            batch_rows = [row for source_id in source_ids for row in by_source.get(source_id, [])]
            client.query(
                statement,
                {
                    "source_ids": source_ids,
                    "rows": batch_rows,
                    "provenance": DIMENSION_ENRICHMENT_VERSION,
                    "provenance_prefix": "researchkg.dimension_enrichment.rules.",
                },
            )
            report["batches"] += 1
    client.query(
        """
        MATCH (node:Entity)
        WHERE node.source=$source AND node.node_type IN $types AND NOT (node)--()
        DELETE node
        """,
        {"source": EXTRACTOR_NAME, "types": list(MAX_LABELS_PER_DIMENSION)},
    )
    neo4j_counts = client.rows(
        """
        MATCH ()-[relationship]->()
        WHERE relationship.provenance STARTS WITH $provenance_prefix
        RETURN type(relationship) AS relation_type, count(relationship) AS count
        ORDER BY relation_type
        """,
        {"provenance_prefix": "researchkg.dimension_enrichment.rules."},
    )
    report["neo4j_relation_types"] = {
        str(row["relation_type"]): int(row["count"]) for row in neo4j_counts
    }
    if sum(report["neo4j_relation_types"].values()) != report["edges"]:
        raise RuntimeError("Neo4j dimension edge count does not match SQLite")
    return report
