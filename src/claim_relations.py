from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import product
from pathlib import Path
from typing import Any, Protocol, Sequence

from evidence_quality import (
    QUALITY_VERSION,
    audit_paper_content,
    ensure_content_audit_schema,
    likely_same_work,
    paper_evidence_quality,
)
from graph_connectivity import find_related_papers


EXTRACTOR_VERSION = "abstract_claims_v4_substantive_guard"
FORMULA_VERSION = "bidirectional_nli_geomean_guarded_v6"
DEFAULT_NLI_MODEL = "IDEA-CCNL/Erlangshen-Roberta-110M-NLI"

_SENTENCE_PATTERN = re.compile(r"[^。！？!?；;\n]+[。！？!?；;]?")
_STRUCTURED_RESULT = re.compile(r"[\[【（(](?:结果|结论|发现)(?:\s*/\s*(?:结果|结论|发现))*[\]】）)]")
_STRONG_CUE = re.compile(
    r"(?:研究|结果|分析|检验|调查|实验|实证(?:结果)?)(?:发现|表明|显示|证明|证实|揭示)|"
    r"本文(?:认为|发现|证明|证实|揭示|指出|提出)|"
    r"(?:结论|研究结论)(?:是|为|表明|显示)|"
    r"(?:由此|这|上述结果)(?:说明|揭示|证实|证明)"
)
_WEAK_CUE = re.compile(r"(?:发现|认为|指出|意味着|可见|由此可见|表明|显示|影响|促进|抑制|导致|有助于)")
_METHOD_ONLY = re.compile(
    r"^(?:[\[【（(](?:目的|方法)[\]】）)]|(?:研究目标|研究目的|研究方法)[:：]?|"
    r"(?:本文|本研究|文章|我们)?(?:以|基于|采用|运用|选取|利用|通过|为探讨).{0,90}"
    r"(?:研究对象|样本|数据|模型|方法|视角|测度|评价|实证(?:检验|分析)|调查分析|考察|探讨)|"
    r".{0,24}(?:模型|方法)[，,])"
)
_NON_SUBSTANTIVE_RESULT = re.compile(
    r"^(?:(?:此外|同时|另外)[，,]?)?(?:(?:经过|通过)(?:一系列)?)?"
    r"(?:稳健性|安慰剂|内生性|敏感性)(?:检验|测试|分析)(?:后)?"
    r"(?:发现|表明|显示)?(?:研究)?(?:结论|结果).{0,18}(?:不变|成立|稳健|可靠)"
)
_NON_SUBSTANTIVE_ADVICE = re.compile(
    r"^(?:(?:在此基础上|在此|基于此|据此|由此|最后|进而|"
    r"针对(?:上述|以上|这些)?(?:问题|结论|发现)|基于(?:上述)?研究结论)[，,]?)?"
    r"(?:(?:本文|本研究|文章|研究)?(?:进一步)?(?:提出|给出|提供|形成)(?:了|出)?"
    r"(?:相应的?|相关的?|若干|一些|几点|针对性的?)?"
    r"(?:政策|管理|实践)?(?:建议|启示|对策|参考|借鉴)|"
    r"(?:(?:本文|本研究|文章|研究结论|研究结果)?(?:可|能够|有助于)?为)"
    r".{0,20}(?:提供|带来)(?:了)?(?:一定的?|有益的?|重要的?)?"
    r"(?:启示|参考|借鉴))"
    r"[。！？!?；;]?$"
)
_YEAR_RANGE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*年?\s*(?:至|到|—|–|-|~|～)\s*((?:19|20)\d{2})\s*年?"
)
_YEAR_SINGLE = re.compile(r"(?<!\d)((?:19|20)\d{2})\s*年")
_QUALITATIVE_TIME = re.compile(r"(?:改革开放以来|新中国成立以来|近年来|当前|现阶段|新时代|未来|长期|短期)")
_GENERIC_CLAIM_CUE = re.compile(
    r"(?:(?:研究|结果|分析|检验|调查|实验|实证)(?:发现|表明|显示|证明|证实|揭示)|"
    r"本文|本研究|文章|这表明|这说明)"
)
_UPWARD_POLARITY = re.compile(
    r"(?:上升|提高|提升|促进|推动|增强|改善|增加|扩大|加剧|正向|正相关|显著高于|"
    r"有显著(?:的)?(?:作用|影响|关系)|显著(?:促进|提升|增加|改善))"
)
_DOWNWARD_POLARITY = re.compile(
    r"(?:下降|降低|减少|抑制|削弱|恶化|缩小|缓解|负向|负相关|显著低于|"
    r"不显著|无显著|没有.{0,12}(?:作用|影响|关系)|未.{0,12}(?:作用|影响|关系))"
)
_EFFECT_DUI = re.compile(
    r"(?P<cause>[^。！？!?；;]{1,120}?)对(?P<target>[^。！？!?；;]{1,80}?)"
    r"(?:具有|产生|存在|呈现|表现出|有)?(?:(?:显著|重要|明显)(?:的)?)?"
    r"(?P<marker>正向|负向|正相关|负相关|促进|抑制|提高|降低|提升|减少|"
    r"增加|改善|恶化|增强|削弱|扩大|缩小|加剧|缓解)(?:预测)?(?:作用|影响|关系|效应)?"
)
_EFFECT_VERB = re.compile(
    r"(?P<cause>[^。！？!?；;，,]{1,80}?)"
    r"(?:显著(?:地|的)?|直接|明显|能够|可以|会|将)*"
    r"(?P<marker>正向影响|负向影响|促进|推动|抑制|提高|降低|提升|减少|增加|"
    r"改善|恶化|增强|削弱|扩大|缩小|加剧|缓解)"
    r"(?:了)?(?P<target>[^。！？!?；;，,]{1,80})"
)


@dataclass(frozen=True)
class ClaimMention:
    claim_text: str
    evidence_text: str
    evidence_start: int
    evidence_end: int
    extraction_method: str
    extraction_confidence: float
    temporal_start: int | None
    temporal_end: int | None
    temporal_text: str


class NLIScorer(Protocol):
    model_name: str
    model_revision: str

    def score_pairs(self, pairs: Sequence[tuple[str, str]]) -> list[dict[str, float]]:
        ...


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _stable_id(prefix: str, *parts: object) -> str:
    payload = "\x1f".join(str(part) for part in parts).encode("utf-8")
    return f"{prefix}:{hashlib.sha256(payload).hexdigest()[:32]}"


def _hash_model_artifact(model_path: str | Path) -> str | None:
    root = Path(model_path).expanduser()
    if not root.is_dir():
        return None
    digest = hashlib.sha256()
    files = sorted(
        path
        for path in root.rglob("*")
        if path.is_file() and not path.name.endswith((".lock", ".tmp"))
    )
    if not files:
        return None
    for path in files:
        relative = path.relative_to(root).as_posix()
        stat = path.stat()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(stat.st_size).encode("ascii"))
        digest.update(b"\0")
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def _json_object(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clean_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _temporal_scope(text: str) -> tuple[int | None, int | None, str]:
    ranges = list(_YEAR_RANGE.finditer(text))
    if ranges:
        starts = [int(match.group(1)) for match in ranges]
        ends = [int(match.group(2)) for match in ranges]
        return min(starts), max(ends), "；".join(match.group(0) for match in ranges)
    singles = list(_YEAR_SINGLE.finditer(text))
    if singles:
        years = [int(match.group(1)) for match in singles]
        return min(years), max(years), "；".join(match.group(0) for match in singles)
    qualitative = list(dict.fromkeys(_QUALITATIVE_TIME.findall(text)))
    return None, None, "；".join(qualitative)


def extract_claim_mentions(abstract: str, max_claims: int = 3) -> list[ClaimMention]:
    """Extract exact, auditable claim sentences from an abstract.

    The function never generates or paraphrases a claim. It ranks exact abstract
    spans with result/conclusion cues and uses one explicitly low-confidence tail
    sentence only when no cue-bearing sentence exists.
    """

    if max_claims < 1:
        return []
    abstract = str(abstract or "")
    candidates: list[tuple[int, float, str, re.Match[str]]] = []
    for match in _SENTENCE_PATTERN.finditer(abstract):
        sentence = _clean_text(match.group(0))
        if len(sentence) < 12:
            continue
        if _NON_SUBSTANTIVE_RESULT.search(sentence) or _NON_SUBSTANTIVE_ADVICE.search(sentence):
            continue
        explicit_result = bool(_STRUCTURED_RESULT.search(sentence) or _STRONG_CUE.search(sentence))
        if _METHOD_ONLY.search(sentence) and not explicit_result:
            continue
        if _STRUCTURED_RESULT.search(sentence):
            candidates.append((3, 0.95, "structured_result_sentence", match))
        elif _STRONG_CUE.search(sentence):
            candidates.append((2, 0.86, "conclusion_cue_sentence", match))
        elif _WEAK_CUE.search(sentence) and not _METHOD_ONLY.search(sentence):
            candidates.append((1, 0.72, "assertion_cue_sentence", match))

    if not candidates:
        fallback = [
            match
            for match in _SENTENCE_PATTERN.finditer(abstract)
            if len(_clean_text(match.group(0))) >= 18
            and not _METHOD_ONLY.search(_clean_text(match.group(0)))
            and not _NON_SUBSTANTIVE_RESULT.search(_clean_text(match.group(0)))
            and not _NON_SUBSTANTIVE_ADVICE.search(_clean_text(match.group(0)))
        ]
        if fallback:
            candidates.append((0, 0.50, "abstract_tail_fallback", fallback[-1]))

    ranked = sorted(candidates, key=lambda row: (-row[0], -row[1], row[3].start()))
    selected: list[tuple[float, str, re.Match[str]]] = []
    seen: set[str] = set()
    for _, confidence, method, match in ranked:
        sentence = _clean_text(match.group(0))
        normalized = re.sub(r"[^\w\u3400-\u9fff]+", "", sentence.casefold())
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        selected.append((confidence, method, match))
        if len(selected) >= max_claims:
            break

    claims = []
    for confidence, method, match in sorted(selected, key=lambda row: row[2].start()):
        sentence = _clean_text(match.group(0))
        temporal_start, temporal_end, temporal_text = _temporal_scope(sentence)
        claims.append(
            ClaimMention(
                claim_text=sentence,
                evidence_text=sentence,
                evidence_start=match.start(),
                evidence_end=match.end(),
                extraction_method=method,
                extraction_confidence=confidence,
                temporal_start=temporal_start,
                temporal_end=temporal_end,
                temporal_text=temporal_text,
            )
        )
    return claims


def _ensure_column(
    connection: sqlite3.Connection,
    table_name: str,
    column_name: str,
    declaration: str,
) -> None:
    columns = {
        row[1] for row in connection.execute(f"PRAGMA table_info({table_name})")
    }
    if column_name not in columns:
        connection.execute(
            f"ALTER TABLE {table_name} ADD COLUMN {column_name} {declaration}"
        )


def ensure_claim_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS claim_processing (
            paper_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            abstract_sha256 TEXT NOT NULL,
            claims_count INTEGER NOT NULL,
            extractor_version TEXT NOT NULL,
            message TEXT NOT NULL DEFAULT '',
            processed_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS claim_mentions (
            claim_id TEXT PRIMARY KEY,
            paper_id TEXT NOT NULL,
            claim_order INTEGER NOT NULL,
            claim_text TEXT NOT NULL,
            evidence_text TEXT NOT NULL,
            evidence_start INTEGER NOT NULL,
            evidence_end INTEGER NOT NULL,
            publication_year INTEGER,
            temporal_start INTEGER,
            temporal_end INTEGER,
            temporal_text TEXT NOT NULL DEFAULT '',
            extraction_method TEXT NOT NULL,
            extraction_confidence REAL NOT NULL CHECK(extraction_confidence BETWEEN 0 AND 1),
            extractor_version TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(paper_id, claim_order)
        );
        CREATE INDEX IF NOT EXISTS idx_claim_mentions_paper ON claim_mentions(paper_id, claim_order);

        CREATE TABLE IF NOT EXISTS paper_evidence_quality (
            paper_id TEXT PRIMARY KEY,
            quality_score REAL NOT NULL CHECK(quality_score BETWEEN 0 AND 1),
            quality_label TEXT NOT NULL,
            components_json TEXT NOT NULL,
            method_version TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS claim_relation_runs (
            run_id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            model_name TEXT NOT NULL,
            model_revision TEXT NOT NULL,
            formula_version TEXT NOT NULL,
            model_artifact_sha256 TEXT NOT NULL DEFAULT '',
            claim_snapshot_sha256 TEXT NOT NULL DEFAULT '',
            config_json TEXT NOT NULL,
            paper_pairs_scored INTEGER NOT NULL DEFAULT 0,
            claim_pairs_scored INTEGER NOT NULL DEFAULT 0,
            error TEXT NOT NULL DEFAULT '',
            started_at TEXT NOT NULL,
            finished_at TEXT
        );

        CREATE TABLE IF NOT EXISTS paper_relation_scores (
            relation_id TEXT PRIMARY KEY,
            run_id TEXT NOT NULL,
            paper_a_id TEXT NOT NULL,
            paper_b_id TEXT NOT NULL,
            signed_score REAL CHECK(signed_score IS NULL OR signed_score BETWEEN -1 AND 1),
            relation_label TEXT NOT NULL,
            comparable_pairs INTEGER NOT NULL,
            total_claim_pairs INTEGER NOT NULL,
            strongest_agreement REAL CHECK(strongest_agreement IS NULL OR strongest_agreement BETWEEN -1 AND 1),
            strongest_contradiction REAL CHECK(strongest_contradiction IS NULL OR strongest_contradiction BETWEEN -1 AND 1),
            mixed_evidence INTEGER NOT NULL CHECK(mixed_evidence IN (0, 1)),
            assessment_confidence REAL CHECK(assessment_confidence IS NULL OR assessment_confidence BETWEEN 0 AND 1),
            quality_a REAL CHECK(quality_a IS NULL OR quality_a BETWEEN 0 AND 1),
            quality_b REAL CHECK(quality_b IS NULL OR quality_b BETWEEN 0 AND 1),
            dependency_status TEXT NOT NULL DEFAULT 'independent',
            candidate_relatedness REAL,
            candidate_evidence_json TEXT NOT NULL,
            model_name TEXT NOT NULL,
            model_revision TEXT NOT NULL,
            formula_version TEXT NOT NULL,
            calibrated INTEGER NOT NULL DEFAULT 0 CHECK(calibrated IN (0, 1)),
            created_at TEXT NOT NULL,
            UNIQUE(paper_a_id, paper_b_id, model_name, model_revision, formula_version)
        );
        CREATE INDEX IF NOT EXISTS idx_paper_relations_a ON paper_relation_scores(paper_a_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_paper_relations_b ON paper_relation_scores(paper_b_id, created_at);

        CREATE TABLE IF NOT EXISTS claim_relation_scores (
            relation_id TEXT PRIMARY KEY,
            paper_relation_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            claim_a_id TEXT NOT NULL,
            claim_b_id TEXT NOT NULL,
            paper_a_id TEXT NOT NULL,
            paper_b_id TEXT NOT NULL,
            entailment_ab REAL NOT NULL CHECK(entailment_ab BETWEEN 0 AND 1),
            neutral_ab REAL NOT NULL CHECK(neutral_ab BETWEEN 0 AND 1),
            contradiction_ab REAL NOT NULL CHECK(contradiction_ab BETWEEN 0 AND 1),
            entailment_ba REAL NOT NULL CHECK(entailment_ba BETWEEN 0 AND 1),
            neutral_ba REAL NOT NULL CHECK(neutral_ba BETWEEN 0 AND 1),
            contradiction_ba REAL NOT NULL CHECK(contradiction_ba BETWEEN 0 AND 1),
            entailment_symmetric REAL NOT NULL CHECK(entailment_symmetric BETWEEN 0 AND 1),
            contradiction_symmetric REAL NOT NULL CHECK(contradiction_symmetric BETWEEN 0 AND 1),
            comparability_strength REAL NOT NULL CHECK(comparability_strength BETWEEN 0 AND 1),
            raw_signed_score REAL NOT NULL CHECK(raw_signed_score BETWEEN -1 AND 1),
            signed_score REAL CHECK(signed_score IS NULL OR signed_score BETWEEN -1 AND 1),
            relation_label TEXT NOT NULL,
            is_comparable INTEGER NOT NULL CHECK(is_comparable IN (0, 1)),
            incomparability_reason TEXT NOT NULL DEFAULT '',
            temporal_status TEXT NOT NULL DEFAULT 'unknown',
            lexical_overlap REAL NOT NULL CHECK(lexical_overlap BETWEEN 0 AND 1),
            aggregation_weight REAL NOT NULL CHECK(aggregation_weight BETWEEN 0 AND 1),
            model_name TEXT NOT NULL,
            model_revision TEXT NOT NULL,
            formula_version TEXT NOT NULL,
            calibrated INTEGER NOT NULL DEFAULT 0 CHECK(calibrated IN (0, 1)),
            created_at TEXT NOT NULL,
            UNIQUE(claim_a_id, claim_b_id, model_name, model_revision, formula_version)
        );
        CREATE INDEX IF NOT EXISTS idx_claim_relations_paper_relation
            ON claim_relation_scores(paper_relation_id, is_comparable, raw_signed_score);
        """
    )
    ensure_content_audit_schema(connection)
    _ensure_column(
        connection,
        "claim_relation_runs",
        "model_artifact_sha256",
        "TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(
        connection,
        "claim_relation_runs",
        "claim_snapshot_sha256",
        "TEXT NOT NULL DEFAULT ''",
    )
    _ensure_column(connection, "paper_relation_scores", "assessment_confidence", "REAL")
    _ensure_column(connection, "paper_relation_scores", "quality_a", "REAL")
    _ensure_column(connection, "paper_relation_scores", "quality_b", "REAL")
    _ensure_column(
        connection,
        "paper_relation_scores",
        "dependency_status",
        "TEXT NOT NULL DEFAULT 'independent'",
    )
    _ensure_column(
        connection,
        "claim_relation_scores",
        "temporal_status",
        "TEXT NOT NULL DEFAULT 'unknown'",
    )


def _invalidate_paper_relations(connection: sqlite3.Connection, paper_id: str) -> None:
    relation_ids = [
        row[0]
        for row in connection.execute(
            "SELECT relation_id FROM paper_relation_scores WHERE paper_a_id = ? OR paper_b_id = ?",
            (paper_id, paper_id),
        )
    ]
    if relation_ids:
        connection.executemany(
            "DELETE FROM claim_relation_scores WHERE paper_relation_id = ?",
            [(relation_id,) for relation_id in relation_ids],
        )
    connection.execute(
        "DELETE FROM paper_relation_scores WHERE paper_a_id = ? OR paper_b_id = ?",
        (paper_id, paper_id),
    )


def _record_relation_exclusion(
    connection: sqlite3.Connection,
    paper_a: str,
    paper_b: str,
    reason: str,
    evidence: dict[str, Any],
) -> None:
    paper_a, paper_b = _canonical_paper_pair(paper_a, paper_b)
    exclusion_id = _stable_id("relation-exclusion", paper_a, paper_b, reason)
    connection.execute(
        """
        INSERT INTO paper_relation_exclusions(
            exclusion_id, paper_a_id, paper_b_id, reason, evidence_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(paper_a_id, paper_b_id, reason) DO UPDATE SET
            evidence_json=excluded.evidence_json,
            created_at=excluded.created_at
        """,
        (
            exclusion_id,
            paper_a,
            paper_b,
            reason,
            json.dumps(evidence, ensure_ascii=False, separators=(",", ":")),
            _utc_now(),
        ),
    )


def _purge_unsafe_relations(
    connection: sqlite3.Connection,
    paper_rows: Sequence[sqlite3.Row],
    content_audits: dict[str, dict[str, Any]],
) -> int:
    papers = {row["node_id"]: row for row in paper_rows}
    purged = 0
    for relation in connection.execute(
        "SELECT relation_id, paper_a_id, paper_b_id, signed_score FROM paper_relation_scores"
    ).fetchall():
        left = papers.get(relation["paper_a_id"])
        right = papers.get(relation["paper_b_id"])
        if left is None or right is None:
            continue
        left_audit = content_audits.get(left["node_id"], {})
        right_audit = content_audits.get(right["node_id"], {})
        if "suspicious_duplicate" in {
            left_audit.get("duplicate_status"),
            right_audit.get("duplicate_status"),
        }:
            reason = "suspicious_duplicate_abstract"
        else:
            left_properties = _json_object(left["properties_json"])
            right_properties = _json_object(right["properties_json"])
            if not likely_same_work(
                left["title"] or left["label"],
                right["title"] or right["label"],
                left_properties.get("abstract"),
                right_properties.get("abstract"),
            ):
                continue
            reason = "likely_same_work_not_independent_evidence"
        _record_relation_exclusion(
            connection,
            left["node_id"],
            right["node_id"],
            reason,
            {
                "title_a": left["title"] or left["label"],
                "title_b": right["title"] or right["label"],
                "previous_signed_score": relation["signed_score"],
            },
        )
        connection.execute(
            "DELETE FROM claim_relation_scores WHERE paper_relation_id=?",
            (relation["relation_id"],),
        )
        connection.execute(
            "DELETE FROM paper_relation_scores WHERE relation_id=?",
            (relation["relation_id"],),
        )
        purged += 1
    return purged


def extract_claims_to_database(
    db_path: str | Path,
    *,
    limit: int = 0,
    max_claims: int = 3,
    force: bool = False,
) -> dict[str, Any]:
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Graph database not found: {path}")
    if limit < 0:
        raise ValueError("limit must be zero or positive")
    if not 1 <= max_claims <= 10:
        raise ValueError("max_claims must be between 1 and 10")

    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    try:
        ensure_claim_schema(connection)
        edge_presence: dict[str, set[str]] = {}
        for edge in connection.execute(
            """
            SELECT source_id, relation_type
            FROM edges
            WHERE relation_type IN ('AUTHORED_BY', 'PUBLISHED_IN')
            GROUP BY source_id, relation_type
            """
        ):
            edge_presence.setdefault(edge["source_id"], set()).add(edge["relation_type"])
        sql = """
            SELECT node_id, label, title, year, source, source_url, properties_json
            FROM nodes WHERE node_type = 'paper' ORDER BY node_id
        """
        all_rows = connection.execute(sql).fetchall()
        content_audits, content_audit_summary = audit_paper_content(connection, all_rows)
        purged_relations = _purge_unsafe_relations(connection, all_rows, content_audits)
        rows = all_rows[:limit] if limit else all_rows
        now = _utc_now()
        summary = {
            "papers_seen": len(rows),
            "processed": 0,
            "skipped_unchanged": 0,
            "quality_refreshed": 0,
            "with_claims": 0,
            "insufficient_text": 0,
            "claims": 0,
            "purged_unsafe_relations": purged_relations,
            "content_audit": content_audit_summary,
        }
        for index, row in enumerate(rows, start=1):
            properties = _json_object(row["properties_json"])
            abstract = str(properties.get("abstract") or "")
            abstract_hash = hashlib.sha256(abstract.encode("utf-8")).hexdigest()
            current = connection.execute(
                "SELECT abstract_sha256, extractor_version FROM claim_processing WHERE paper_id = ?",
                (row["node_id"],),
            ).fetchone()
            unchanged = (
                not force
                and current is not None
                and current["abstract_sha256"] == abstract_hash
                and current["extractor_version"] == EXTRACTOR_VERSION
            )
            if unchanged:
                claims = connection.execute(
                    """
                    SELECT evidence_text, evidence_start, evidence_end,
                           extraction_method, extraction_confidence,
                           temporal_start, temporal_end, temporal_text
                    FROM claim_mentions WHERE paper_id=? ORDER BY claim_order
                    """,
                    (row["node_id"],),
                ).fetchall()
                summary["skipped_unchanged"] += 1
                summary["quality_refreshed"] += 1
            else:
                claims = extract_claim_mentions(abstract, max_claims=max_claims) if abstract.strip() else []
                _invalidate_paper_relations(connection, row["node_id"])
                connection.execute("DELETE FROM claim_mentions WHERE paper_id = ?", (row["node_id"],))
            for claim_order, claim in (
                enumerate(claims, start=1) if not unchanged else []
            ):
                claim_id = _stable_id("claim", row["node_id"], abstract_hash, claim_order, claim.claim_text)
                connection.execute(
                    """
                    INSERT INTO claim_mentions(
                        claim_id, paper_id, claim_order, claim_text, evidence_text,
                        evidence_start, evidence_end, publication_year, temporal_start,
                        temporal_end, temporal_text, extraction_method,
                        extraction_confidence, extractor_version, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        claim_id,
                        row["node_id"],
                        claim_order,
                        claim.claim_text,
                        claim.evidence_text,
                        claim.evidence_start,
                        claim.evidence_end,
                        row["year"],
                        claim.temporal_start,
                        claim.temporal_end,
                        claim.temporal_text,
                        claim.extraction_method,
                        claim.extraction_confidence,
                        EXTRACTOR_VERSION,
                        now,
                    ),
                )
            if not unchanged:
                status = "extracted" if claims else "insufficient_text"
                message = "" if claims else (
                    "摘要缺失" if not abstract.strip() else "摘要中未找到可审计论点句"
                )
                connection.execute(
                    """
                    INSERT INTO claim_processing(
                        paper_id, status, abstract_sha256, claims_count,
                        extractor_version, message, processed_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(paper_id) DO UPDATE SET
                        status=excluded.status,
                        abstract_sha256=excluded.abstract_sha256,
                        claims_count=excluded.claims_count,
                        extractor_version=excluded.extractor_version,
                        message=excluded.message,
                        processed_at=excluded.processed_at
                    """,
                    (row["node_id"], status, abstract_hash, len(claims), EXTRACTOR_VERSION, message, now),
                )
            relations = edge_presence.get(row["node_id"], set())
            quality_score, quality_label, components = paper_evidence_quality(
                row,
                properties,
                claims,
                has_author="AUTHORED_BY" in relations,
                has_venue="PUBLISHED_IN" in relations,
                max_claims=max_claims,
                content_audit=content_audits.get(row["node_id"]),
            )
            connection.execute(
                """
                INSERT INTO paper_evidence_quality(
                    paper_id, quality_score, quality_label, components_json,
                    method_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(paper_id) DO UPDATE SET
                    quality_score=excluded.quality_score,
                    quality_label=excluded.quality_label,
                    components_json=excluded.components_json,
                    method_version=excluded.method_version,
                    created_at=excluded.created_at
                """,
                (
                    row["node_id"],
                    quality_score,
                    quality_label,
                    json.dumps(components, ensure_ascii=False, separators=(",", ":")),
                    QUALITY_VERSION,
                    now,
                ),
            )
            if not unchanged:
                summary["processed"] += 1
                summary["claims"] += len(claims)
                summary["with_claims" if claims else "insufficient_text"] += 1
            if index % 500 == 0:
                connection.commit()
        connection.commit()
        summary.update(
            {
                "db": str(path),
                "extractor_version": EXTRACTOR_VERSION,
                "quality_version": QUALITY_VERSION,
                "max_claims": max_claims,
            }
        )
        return summary
    finally:
        connection.close()


def signed_nli_score(
    forward: dict[str, float],
    reverse: dict[str, float],
) -> dict[str, float]:
    entailment = math.sqrt(max(0.0, forward["entailment"]) * max(0.0, reverse["entailment"]))
    contradiction = math.sqrt(
        max(0.0, forward["contradiction"]) * max(0.0, reverse["contradiction"])
    )
    score = max(-1.0, min(1.0, entailment - contradiction))
    return {
        "entailment_symmetric": entailment,
        "contradiction_symmetric": contradiction,
        "comparability_strength": min(1.0, entailment + contradiction),
        "raw_signed_score": score,
    }


def relation_label(score: float | None, *, comparable: bool = True) -> str:
    if not comparable or score is None:
        return "不可比较"
    if score >= 0.60:
        return "高度一致"
    if score >= 0.20:
        return "部分一致"
    if score <= -0.60:
        return "高度矛盾"
    if score <= -0.20:
        return "部分矛盾"
    return "中性/不确定"


def _character_ngrams(text: str, size: int = 3) -> set[str]:
    normalized = _GENERIC_CLAIM_CUE.sub("", text)
    normalized = re.sub(r"[^\w\u3400-\u9fff]+", "", normalized.casefold())
    if len(normalized) < size:
        return {normalized} if normalized else set()
    return {normalized[index : index + size] for index in range(len(normalized) - size + 1)}


def _lexical_overlap(left: str, right: str) -> float:
    containments = []
    for size in (2, 3):
        left_grams = _character_ngrams(left, size)
        right_grams = _character_ngrams(right, size)
        if not left_grams or not right_grams:
            containments.append(0.0)
            continue
        containments.append(
            len(left_grams & right_grams) / min(len(left_grams), len(right_grams))
        )
    return min(1.0, 0.65 * containments[0] + 0.35 * containments[1])


def _polarity_direction(text: str) -> int:
    cleaned = re.sub(r"(?:相互|互相)促进", "", text)
    upward = bool(_UPWARD_POLARITY.search(cleaned))
    downward = bool(_DOWNWARD_POLARITY.search(cleaned))
    if upward == downward:
        return 0
    return 1 if upward else -1


def _has_explicit_polarity_conflict(left: str, right: str) -> bool:
    left_direction = _polarity_direction(left)
    right_direction = _polarity_direction(right)
    return left_direction != 0 and right_direction != 0 and left_direction != right_direction


def _clean_effect_argument(value: str, *, cause: bool) -> str:
    cleaned = _GENERIC_CLAIM_CUE.sub("", value)
    cleaned = _YEAR_RANGE.sub("", cleaned)
    cleaned = _YEAR_SINGLE.sub("", cleaned)
    parts = re.split(r"[，,：:]", cleaned)
    cleaned = parts[-1] if cause else parts[0]
    cleaned = re.sub(r"^[\s\W_]*(?:\d+[）).、:]?)?", "", cleaned)
    cleaned = re.sub(r"^(?:在控制了?.{0,30}后|在.{0,20}条件下)", "", cleaned)
    cleaned = re.sub(r"^(?:从而|进而|因此|因而|由此|故)(?:使得|使|导致)?", "", cleaned)
    cleaned = re.sub(r"(?:显著|直接|明显|能够|可以|会|将|总体|整体|平均|呈)$", "", cleaned)
    cleaned = re.sub(
        r"(?:的发生|的变化|具有|产生|存在|呈现|表现出|预测|作用|影响|关系|效应|趋势)+$",
        "",
        cleaned,
    )
    return re.sub(r"[^\w\u3400-\u9fff]+", "", cleaned.casefold())


def _effect_frames(text: str) -> list[tuple[int, str, str]]:
    frames: list[tuple[int, str, str]] = []
    spans: list[tuple[int, int]] = []
    for pattern in (_EFFECT_DUI, _EFFECT_VERB):
        for match in pattern.finditer(text):
            span = match.span()
            marker_start = match.start("marker")
            if match.group("marker") == "促进" and re.search(
                r"(?:相互|互相)$", text[:marker_start]
            ):
                continue
            if any(
                text.rfind(opening, 0, marker_start) > text.rfind(closing, 0, marker_start)
                for opening, closing in (("《", "》"), ("“", "”"), ("「", "」"), ("『", "』"))
            ):
                continue
            if pattern is _EFFECT_VERB and any(
                span[0] < occupied_end and occupied_start < span[1]
                for occupied_start, occupied_end in spans
            ):
                continue
            spans.append(span)
            direction = _polarity_direction(match.group("marker"))
            cause = _clean_effect_argument(match.group("cause"), cause=True)
            target = _clean_effect_argument(match.group("target"), cause=False)
            if direction and len(cause) >= 2 and len(target) >= 2:
                frames.append((direction, cause, target))
    return frames


def _has_aligned_effect(
    left: str,
    right: str,
    *,
    opposing: bool,
    threshold: float = 0.45,
) -> bool:
    for left_direction, left_cause, left_target in _effect_frames(left):
        for right_direction, right_cause, right_target in _effect_frames(right):
            directions_match = left_direction == right_direction
            if directions_match == opposing:
                continue
            cause_overlap = _lexical_overlap(left_cause, right_cause)
            target_overlap = _lexical_overlap(left_target, right_target)
            if cause_overlap >= threshold and target_overlap >= threshold:
                return True
    return False


def _has_aligned_opposing_effect(left: str, right: str) -> bool:
    return _has_aligned_effect(left, right, opposing=True)


def _positive_proposition_alignment(
    left: str,
    right: str,
    *,
    entailment_symmetric: float,
    lexical_overlap: float,
) -> bool:
    if _polarity_direction(left) or _polarity_direction(right):
        return _has_aligned_effect(left, right, opposing=False)
    return entailment_symmetric >= 0.70 and lexical_overlap >= 0.50


def _neutral_proposition_alignment(
    left: str,
    right: str,
    *,
    lexical_overlap: float,
) -> bool:
    if _polarity_direction(left) or _polarity_direction(right):
        return _effect_alignment_score(left, right) >= 0.45
    return lexical_overlap >= 0.50


def _temporal_status(left: sqlite3.Row, right: sqlite3.Row) -> str:
    if left["temporal_start"] is None or right["temporal_start"] is None:
        if left["temporal_text"] or right["temporal_text"]:
            return "partial_or_qualitative_time"
        return "time_not_reported"
    left_end = left["temporal_end"] if left["temporal_end"] is not None else left["temporal_start"]
    right_end = right["temporal_end"] if right["temporal_end"] is not None else right["temporal_start"]
    if left_end < right["temporal_start"] or right_end < left["temporal_start"]:
        return "non_overlapping_explicit_time"
    return "overlapping_explicit_time"


class HuggingFaceNLIScorer:
    def __init__(
        self,
        model_name: str = DEFAULT_NLI_MODEL,
        *,
        revision: str | None = None,
        device: str = "cpu",
        batch_size: int = 16,
        cache_dir: str | Path | None = None,
        local_files_only: bool = False,
        torch_threads: int = 0,
    ) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        try:
            import torch
            from transformers import AutoModelForSequenceClassification, AutoTokenizer
        except ImportError as exc:  # pragma: no cover - exercised only without optional runtime
            raise RuntimeError(
                "NLI scoring requires the optional 'torch' and 'transformers' packages"
            ) from exc
        if torch_threads > 0:
            torch.set_num_threads(torch_threads)
        self._torch = torch
        self.device = device
        self.batch_size = batch_size
        common: dict[str, Any] = {
            "revision": revision,
            "cache_dir": str(cache_dir) if cache_dir else None,
            "local_files_only": local_files_only,
        }
        common = {key: value for key, value in common.items() if value is not None}
        self.tokenizer = AutoTokenizer.from_pretrained(model_name, **common)
        self.model = AutoModelForSequenceClassification.from_pretrained(model_name, **common)
        self.model.to(device)
        self.model.eval()
        self.model_name = model_name
        commit_hash = getattr(self.model.config, "_commit_hash", None)
        self.model_artifact_sha256 = _hash_model_artifact(model_name)
        if commit_hash or revision:
            self.model_revision = str(commit_hash or revision)
        elif self.model_artifact_sha256:
            self.model_revision = f"local-sha256:{self.model_artifact_sha256[:16]}"
        else:
            self.model_revision = "unrecorded"
        self._label_indices = self._resolve_label_indices(self.model.config)

    @staticmethod
    def _resolve_label_indices(config: Any) -> dict[str, int]:
        indices: dict[str, int] = {}
        for key, value in dict(getattr(config, "id2label", {}) or {}).items():
            label = str(value).upper()
            index = int(key)
            if "CONTRAD" in label:
                indices["contradiction"] = index
            elif "NEUTRAL" in label:
                indices["neutral"] = index
            elif "ENTAIL" in label:
                indices["entailment"] = index
        if set(indices) != {"contradiction", "neutral", "entailment"}:
            if int(getattr(config, "num_labels", 0)) != 3:
                raise ValueError(f"Unsupported NLI label mapping: {getattr(config, 'id2label', {})}")
            indices = {"contradiction": 0, "neutral": 1, "entailment": 2}
        return indices

    def score_pairs(self, pairs: Sequence[tuple[str, str]]) -> list[dict[str, float]]:
        results: list[dict[str, float]] = []
        for start in range(0, len(pairs), self.batch_size):
            batch = pairs[start : start + self.batch_size]
            premises = [pair[0] for pair in batch]
            hypotheses = [pair[1] for pair in batch]
            encoded = self.tokenizer(
                premises,
                hypotheses,
                padding=True,
                truncation=True,
                max_length=512,
                return_tensors="pt",
            )
            encoded = {key: value.to(self.device) for key, value in encoded.items()}
            with self._torch.inference_mode():
                probabilities = self._torch.softmax(self.model(**encoded).logits, dim=-1).cpu().tolist()
            for row in probabilities:
                results.append(
                    {
                        label: float(row[index])
                        for label, index in self._label_indices.items()
                    }
                )
        return results


def _canonical_paper_pair(left: str, right: str) -> tuple[str, str]:
    return (left, right) if left < right else (right, left)


def _claim_rows(
    connection: sqlite3.Connection,
    paper_id: str,
    *,
    include_fallback: bool = False,
) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT claim_id, paper_id, claim_order, claim_text, evidence_text,
               publication_year, temporal_start, temporal_end, temporal_text,
               extraction_method, extraction_confidence
        FROM claim_mentions
        WHERE paper_id = ?
          AND (? OR extraction_method <> 'abstract_tail_fallback')
        ORDER BY claim_order
        """,
        (paper_id, int(include_fallback)),
    ).fetchall()


def _claims_by_paper(connection: sqlite3.Connection) -> dict[str, list[sqlite3.Row]]:
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in connection.execute(
        """
        SELECT claim_id, paper_id, claim_order, claim_text, evidence_text,
               publication_year, temporal_start, temporal_end, temporal_text,
               extraction_method, extraction_confidence, extractor_version
        FROM claim_mentions
        WHERE extraction_method <> 'abstract_tail_fallback'
        ORDER BY paper_id, claim_order, claim_id
        """
    ):
        grouped[row["paper_id"]].append(row)
    return dict(grouped)


def _claim_snapshot_sha256(claims_by_paper: dict[str, list[sqlite3.Row]]) -> str:
    digest = hashlib.sha256()
    for paper_id in sorted(claims_by_paper):
        for claim in claims_by_paper[paper_id]:
            payload = (
                paper_id,
                claim["claim_id"],
                claim["claim_text"],
                claim["temporal_start"],
                claim["temporal_end"],
                claim["temporal_text"],
                claim["extraction_method"],
                claim["extractor_version"],
            )
            digest.update(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            )
            digest.update(b"\n")
    return digest.hexdigest()


def _claim_index_terms(text: str) -> set[str]:
    return {
        *(f"2:{gram}" for gram in _character_ngrams(text, 2)),
        *(f"3:{gram}" for gram in _character_ngrams(text, 3)),
    }


class _ClaimCandidateIndex:
    """Small in-memory inverse index for retrieving papers by extracted claim text."""

    def __init__(self, claims_by_paper: dict[str, list[sqlite3.Row]]) -> None:
        paper_terms: dict[str, set[str]] = {}
        postings: dict[str, set[str]] = defaultdict(set)
        for paper_id, claims in claims_by_paper.items():
            terms: set[str] = set()
            for claim in claims:
                terms.update(_claim_index_terms(claim["claim_text"]))
            paper_terms[paper_id] = terms
            for term in terms:
                postings[term].add(paper_id)

        self.paper_count = len(paper_terms)
        max_posting = max(2, min(500, int(max(2, self.paper_count * 0.025))))
        self.paper_terms = paper_terms
        self.postings = {
            term: tuple(sorted(papers))
            for term, papers in postings.items()
            if 2 <= len(papers) <= max_posting
        }
        self.idf = {
            term: math.log((self.paper_count + 1) / (len(papers) + 1)) + 1.0
            for term, papers in self.postings.items()
        }

    def search(self, paper_id: str, limit: int) -> list[dict[str, Any]]:
        if limit < 1:
            return []
        seed_terms = self.paper_terms.get(paper_id, set()) & self.postings.keys()
        if not seed_terms:
            return []
        total_weight = sum(self.idf[term] for term in seed_terms)
        scores: dict[str, float] = defaultdict(float)
        shared: dict[str, list[tuple[float, str]]] = defaultdict(list)
        for term in seed_terms:
            weight = self.idf[term]
            for candidate_id in self.postings[term]:
                if candidate_id == paper_id:
                    continue
                scores[candidate_id] += weight
                shared[candidate_id].append((weight, term[2:]))
        ranked = sorted(scores, key=lambda item: (-scores[item], item))[:limit]
        return [
            {
                "node_id": candidate_id,
                "claim_index_score": scores[candidate_id] / max(total_weight, 1e-12),
                "explanations": [
                    {
                        "feature_type": "claim_text_index",
                        "label": "论点全文索引",
                        "contribution": round(scores[candidate_id] / max(total_weight, 1e-12), 6),
                        "shared_ngrams": [
                            term
                            for _, term in sorted(
                                shared[candidate_id], key=lambda item: (-item[0], item[1])
                            )[:8]
                        ],
                    }
                ],
            }
            for candidate_id in ranked
        ]


def _effect_alignment_score(left: str, right: str) -> float:
    best = 0.0
    for _, left_cause, left_target in _effect_frames(left):
        for _, right_cause, right_target in _effect_frames(right):
            cause_overlap = _lexical_overlap(left_cause, right_cause)
            target_overlap = _lexical_overlap(left_target, right_target)
            best = max(best, math.sqrt(cause_overlap * target_overlap))
    return best


def _pre_nli_proposition_alignment(left: str, right: str) -> tuple[float, float, float]:
    lexical_overlap = _lexical_overlap(left, right)
    effect_alignment = _effect_alignment_score(left, right)
    if _polarity_direction(left) or _polarity_direction(right):
        eligible_alignment = effect_alignment if effect_alignment >= 0.45 else 0.0
    else:
        eligible_alignment = lexical_overlap if lexical_overlap >= 0.50 else 0.0
    return lexical_overlap, effect_alignment, eligible_alignment


def _seed_paper_ids(
    connection: sqlite3.Connection,
    paper_ids: Sequence[str] | None,
    paper_limit: int,
    seed_offset: int = 0,
) -> list[str]:
    if paper_ids:
        unique = list(dict.fromkeys(paper_ids))
        found = {
            row[0]
            for row in connection.execute(
                f"SELECT node_id FROM nodes WHERE node_type='paper' AND node_id IN ({','.join('?' for _ in unique)})",
                unique,
            )
        }
        missing = [paper_id for paper_id in unique if paper_id not in found]
        if missing:
            raise ValueError(f"Paper node not found: {missing[0]}")
        return unique[:paper_limit] if paper_limit else unique
    sql = """
        SELECT processing.paper_id
        FROM claim_processing AS processing
        WHERE processing.status = 'extracted'
          AND EXISTS (
              SELECT 1 FROM claim_mentions AS claim
              WHERE claim.paper_id=processing.paper_id
                AND claim.extraction_method <> 'abstract_tail_fallback'
          )
          AND NOT EXISTS (
              SELECT 1 FROM paper_content_audit AS audit
              WHERE audit.paper_id=processing.paper_id
                AND audit.duplicate_status='suspicious_duplicate'
          )
    """
    eligible = [row[0] for row in connection.execute(sql)]
    eligible.sort(key=lambda paper_id: hashlib.sha256(paper_id.encode("utf-8")).hexdigest())
    eligible = eligible[seed_offset:]
    return eligible[:paper_limit] if paper_limit else eligible


def score_claim_relations(
    db_path: str | Path,
    *,
    scorer: NLIScorer | None = None,
    model_name: str = DEFAULT_NLI_MODEL,
    revision: str | None = None,
    device: str = "cpu",
    batch_size: int = 16,
    cache_dir: str | Path | None = None,
    local_files_only: bool = False,
    torch_threads: int = 0,
    paper_ids: Sequence[str] | None = None,
    paper_limit: int = 20,
    seed_offset: int = 0,
    candidate_limit: int = 3,
    pair_limit: int = 50,
    include_text: bool = True,
    comparability_threshold: float = 0.45,
    min_lexical_overlap: float = 0.15,
    candidate_min_overlap: float = 0.08,
    claim_candidate_limit: int = 60,
    proposition_prefilter: bool = True,
    force: bool = False,
) -> dict[str, Any]:
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Graph database not found: {path}")
    if (
        paper_limit < 0
        or seed_offset < 0
        or pair_limit < 1
        or candidate_limit < 1
        or claim_candidate_limit < 0
    ):
        raise ValueError(
            "paper_limit and seed_offset must be non-negative; "
            "pair_limit and candidate_limit must be positive; "
            "claim_candidate_limit must be non-negative"
        )
    if not 0 <= comparability_threshold <= 1:
        raise ValueError("comparability_threshold must be between 0 and 1")
    if not 0 <= min_lexical_overlap <= 1:
        raise ValueError("min_lexical_overlap must be between 0 and 1")
    if not 0 <= candidate_min_overlap <= 1:
        raise ValueError("candidate_min_overlap must be between 0 and 1")

    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    run_id = ""
    try:
        ensure_claim_schema(connection)
        seeds = _seed_paper_ids(connection, paper_ids, paper_limit, seed_offset)
        claims_by_paper = _claims_by_paper(connection)
        claim_snapshot_sha256 = _claim_snapshot_sha256(claims_by_paper)
        claim_candidate_index = (
            _ClaimCandidateIndex(claims_by_paper) if claim_candidate_limit else None
        )
        paper_records = {
            row["node_id"]: row
            for row in connection.execute(
                """
                SELECT node_id, label, title, properties_json
                FROM nodes WHERE node_type='paper'
                """
            )
        }
        audit_records = {
            row["paper_id"]: row
            for row in connection.execute(
                """
                SELECT paper_id, duplicate_status, duplicate_group_size,
                       abstract_fingerprint, max_title_similarity
                FROM paper_content_audit
                """
            )
        }
        candidates: dict[tuple[str, str], dict[str, Any]] = {}
        missing_claims = 0
        skipped_contaminated = 0
        skipped_dependent = 0
        skipped_low_overlap = 0
        skipped_proposition_mismatch = 0
        claim_index_candidates_considered = 0
        claim_index_pairs_selected = 0
        for seed in seeds:
            ranked_candidates = []
            candidate_pool_limit = min(200, max(50, candidate_limit * 30))
            combined_candidates = {
                candidate["node_id"]: dict(candidate)
                for candidate in find_related_papers(
                path,
                seed,
                candidate_pool_limit,
                include_text=include_text,
                connection=connection,
                )
            }
            indexed_candidates = (
                claim_candidate_index.search(seed, claim_candidate_limit)
                if claim_candidate_index is not None
                else []
            )
            claim_index_candidates_considered += len(indexed_candidates)
            for indexed in indexed_candidates:
                candidate_id = indexed["node_id"]
                if candidate_id not in paper_records:
                    continue
                existing_candidate = combined_candidates.get(candidate_id)
                if existing_candidate is None:
                    record = paper_records[candidate_id]
                    combined_candidates[candidate_id] = {
                        "node_id": candidate_id,
                        "label": record["label"],
                        "title": record["title"],
                        "relatedness_score": 0.0,
                        "verified_citation": False,
                        "citation_directions": [],
                        "claim_index_score": indexed["claim_index_score"],
                        "explanations": list(indexed["explanations"]),
                    }
                else:
                    existing_candidate["claim_index_score"] = max(
                        float(existing_candidate.get("claim_index_score", 0.0)),
                        float(indexed["claim_index_score"]),
                    )
                    existing_candidate.setdefault("explanations", []).extend(
                        indexed["explanations"]
                    )

            for candidate in combined_candidates.values():
                pair = _canonical_paper_pair(seed, candidate["node_id"])
                left = paper_records[pair[0]]
                right = paper_records[pair[1]]
                left_audit = audit_records.get(pair[0])
                right_audit = audit_records.get(pair[1])
                if any(
                    audit is not None
                    and audit["duplicate_status"] == "suspicious_duplicate"
                    for audit in (left_audit, right_audit)
                ):
                    skipped_contaminated += 1
                    _record_relation_exclusion(
                        connection,
                        pair[0],
                        pair[1],
                        "suspicious_duplicate_abstract",
                        {
                            "title_a": left["title"] or left["label"],
                            "title_b": right["title"] or right["label"],
                        },
                    )
                    continue
                left_properties = _json_object(left["properties_json"])
                right_properties = _json_object(right["properties_json"])
                if likely_same_work(
                    left["title"] or left["label"],
                    right["title"] or right["label"],
                    left_properties.get("abstract"),
                    right_properties.get("abstract"),
                ):
                    skipped_dependent += 1
                    _record_relation_exclusion(
                        connection,
                        pair[0],
                        pair[1],
                        "likely_same_work_not_independent_evidence",
                        {
                            "title_a": left["title"] or left["label"],
                            "title_b": right["title"] or right["label"],
                        },
                    )
                    continue
                claims_left = claims_by_paper.get(pair[0], [])
                claims_right = claims_by_paper.get(pair[1], [])
                if not claims_left or not claims_right:
                    missing_claims += 1
                    continue
                alignment_rows = [
                    _pre_nli_proposition_alignment(
                        left["claim_text"], right["claim_text"]
                    )
                    for left, right in product(claims_left, claims_right)
                ]
                claim_overlap = max(row[0] for row in alignment_rows)
                proposition_alignment = max(row[1] for row in alignment_rows)
                eligible_alignment = max(row[2] for row in alignment_rows)
                if proposition_prefilter and eligible_alignment <= 0:
                    skipped_proposition_mismatch += 1
                    continue
                candidate_alignment = (
                    eligible_alignment
                    if proposition_prefilter
                    else max(claim_overlap, proposition_alignment)
                )
                if candidate_alignment < candidate_min_overlap:
                    skipped_low_overlap += 1
                    continue
                enriched = dict(candidate)
                enriched["claim_lexical_overlap"] = claim_overlap
                enriched["proposition_alignment"] = proposition_alignment
                enriched["candidate_alignment"] = candidate_alignment
                ranked_candidates.append(enriched)
            ranked_candidates.sort(
                key=lambda row: (
                    -float(row["candidate_alignment"]),
                    -float(row["proposition_alignment"]),
                    -float(row["claim_lexical_overlap"]),
                    -float(row.get("claim_index_score", 0.0)),
                    -float(row.get("relatedness_score", 0.0)),
                    str(row["node_id"]),
                )
            )
            for candidate in ranked_candidates[:candidate_limit]:
                pair = _canonical_paper_pair(seed, candidate["node_id"])
                if pair in candidates:
                    continue
                candidates[pair] = candidate
                if float(candidate.get("claim_index_score", 0.0)) > 0:
                    claim_index_pairs_selected += 1
                if len(candidates) >= pair_limit:
                    break
            if len(candidates) >= pair_limit:
                break

        if not candidates:
            connection.commit()
            return {
                "db": str(path),
                "seed_papers": len(seeds),
                "candidate_pairs": 0,
                "paper_pairs_scored": 0,
                "claim_pairs_scored": 0,
                "skipped_missing_claims": missing_claims,
                "skipped_contaminated": skipped_contaminated,
                "skipped_dependent": skipped_dependent,
                "skipped_low_overlap": skipped_low_overlap,
                "skipped_proposition_mismatch": skipped_proposition_mismatch,
                "claim_index_candidates_considered": claim_index_candidates_considered,
                "claim_index_pairs_selected": claim_index_pairs_selected,
                "claim_snapshot_sha256": claim_snapshot_sha256,
                "message": "No candidate paper pair had extracted claims",
            }
        if scorer is None:
            scorer = HuggingFaceNLIScorer(
                model_name,
                revision=revision,
                device=device,
                batch_size=batch_size,
                cache_dir=cache_dir,
                local_files_only=local_files_only,
                torch_threads=torch_threads,
            )
        now = _utc_now()
        model_artifact_sha256 = str(
            getattr(scorer, "model_artifact_sha256", "") or ""
        )
        config = {
            "paper_ids": list(paper_ids or []),
            "paper_limit": paper_limit,
            "seed_offset": seed_offset,
            "seed_order": "sha256_paper_id",
            "candidate_limit": candidate_limit,
            "pair_limit": pair_limit,
            "include_text": include_text,
            "comparability_threshold": comparability_threshold,
            "min_lexical_overlap": min_lexical_overlap,
            "candidate_min_overlap": candidate_min_overlap,
            "claim_candidate_limit": claim_candidate_limit,
            "candidate_strategy": "graph_metadata_plus_claim_ngram_index_v1",
            "proposition_prefilter": proposition_prefilter,
            "claim_snapshot_sha256": claim_snapshot_sha256,
            "model_artifact_sha256": model_artifact_sha256,
            "duplicate_guard": True,
            "fallback_claims_excluded": True,
            "negative_polarity_guard": True,
            "opposing_effect_alignment_guard": True,
            "positive_proposition_alignment_guard": True,
            "neutral_proposition_alignment_guard": True,
            "device": device,
            "batch_size": batch_size,
        }
        run_id = _stable_id("claim-run", now, scorer.model_name, scorer.model_revision, json.dumps(config, sort_keys=True))
        connection.execute(
            """
            INSERT INTO claim_relation_runs(
                run_id, status, model_name, model_revision, formula_version,
                model_artifact_sha256, claim_snapshot_sha256, config_json, started_at
            ) VALUES (?, 'running', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                scorer.model_name,
                scorer.model_revision,
                FORMULA_VERSION,
                model_artifact_sha256,
                claim_snapshot_sha256,
                json.dumps(config, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                now,
            ),
        )
        connection.commit()

        scored_papers = 0
        scored_claims = 0
        skipped_existing = 0
        incomparable_claims = 0
        quality_scores = {
            row["paper_id"]: float(row["quality_score"])
            for row in connection.execute(
                "SELECT paper_id, quality_score FROM paper_evidence_quality"
            )
        }
        for (paper_a, paper_b), candidate in candidates.items():
            existing = connection.execute(
                """
                SELECT relation_id FROM paper_relation_scores
                WHERE paper_a_id=? AND paper_b_id=? AND model_name=?
                  AND model_revision=? AND formula_version=?
                """,
                (paper_a, paper_b, scorer.model_name, scorer.model_revision, FORMULA_VERSION),
            ).fetchone()
            if existing is not None and not force:
                skipped_existing += 1
                continue
            claims_a = claims_by_paper.get(paper_a, [])
            claims_b = claims_by_paper.get(paper_b, [])
            claim_pairs = list(product(claims_a, claims_b))
            directions: list[tuple[str, str]] = []
            for claim_a, claim_b in claim_pairs:
                directions.extend(
                    [
                        (claim_a["claim_text"], claim_b["claim_text"]),
                        (claim_b["claim_text"], claim_a["claim_text"]),
                    ]
                )
            probabilities = scorer.score_pairs(directions)
            if len(probabilities) != len(directions):
                raise RuntimeError("NLI scorer returned a different number of results than inputs")

            paper_relation_id = _stable_id(
                "paper-relation",
                paper_a,
                paper_b,
                scorer.model_name,
                scorer.model_revision,
                FORMULA_VERSION,
            )
            connection.execute(
                "DELETE FROM claim_relation_scores WHERE paper_relation_id = ?",
                (paper_relation_id,),
            )
            relation_rows: list[dict[str, Any]] = []
            created_at = _utc_now()
            for index, (claim_a, claim_b) in enumerate(claim_pairs):
                forward = probabilities[2 * index]
                reverse = probabilities[2 * index + 1]
                metrics = signed_nli_score(forward, reverse)
                temporal_status = _temporal_status(claim_a, claim_b)
                time_ok = temporal_status != "non_overlapping_explicit_time"
                strength_ok = metrics["comparability_strength"] >= comparability_threshold
                lexical_overlap = _lexical_overlap(claim_a["claim_text"], claim_b["claim_text"])
                lexical_ok = lexical_overlap >= min_lexical_overlap
                negative_claim = metrics["raw_signed_score"] <= -0.20
                polarity_ok = not negative_claim or _has_explicit_polarity_conflict(
                    claim_a["claim_text"], claim_b["claim_text"]
                )
                effect_alignment_ok = (
                    not negative_claim
                    or (
                        polarity_ok
                        and _has_aligned_opposing_effect(
                            claim_a["claim_text"], claim_b["claim_text"]
                        )
                    )
                )
                positive_claim = metrics["raw_signed_score"] >= 0.20
                positive_alignment_ok = (
                    not positive_claim
                    or _positive_proposition_alignment(
                        claim_a["claim_text"],
                        claim_b["claim_text"],
                        entailment_symmetric=metrics["entailment_symmetric"],
                        lexical_overlap=lexical_overlap,
                    )
                )
                neutral_claim = not negative_claim and not positive_claim
                neutral_alignment_ok = (
                    not neutral_claim
                    or _neutral_proposition_alignment(
                        claim_a["claim_text"],
                        claim_b["claim_text"],
                        lexical_overlap=lexical_overlap,
                    )
                )
                comparable = (
                    time_ok
                    and lexical_ok
                    and strength_ok
                    and polarity_ok
                    and effect_alignment_ok
                    and positive_alignment_ok
                    and neutral_alignment_ok
                )
                if not time_ok:
                    reason = "non_overlapping_explicit_time"
                elif not lexical_ok:
                    reason = "insufficient_claim_overlap"
                elif not strength_ok:
                    reason = "nli_neutral_or_uncertain"
                elif not polarity_ok:
                    reason = "no_explicit_opposing_polarity"
                elif not effect_alignment_ok:
                    reason = "unaligned_opposing_effect"
                elif not positive_alignment_ok:
                    reason = "insufficient_proposition_alignment"
                elif not neutral_alignment_ok:
                    reason = "insufficient_neutral_alignment"
                else:
                    reason = ""
                score = metrics["raw_signed_score"] if comparable else None
                label = relation_label(score, comparable=comparable)
                weight = math.sqrt(
                    float(claim_a["extraction_confidence"]) * float(claim_b["extraction_confidence"])
                ) if comparable else 0.0
                claim_relation_id = _stable_id(
                    "claim-relation",
                    claim_a["claim_id"],
                    claim_b["claim_id"],
                    scorer.model_name,
                    scorer.model_revision,
                    FORMULA_VERSION,
                )
                connection.execute(
                    """
                    INSERT INTO claim_relation_scores(
                        relation_id, paper_relation_id, run_id, claim_a_id, claim_b_id,
                        paper_a_id, paper_b_id, entailment_ab, neutral_ab,
                        contradiction_ab, entailment_ba, neutral_ba, contradiction_ba,
                        entailment_symmetric, contradiction_symmetric,
                        comparability_strength, raw_signed_score, signed_score,
                        relation_label, is_comparable, incomparability_reason,
                        temporal_status, lexical_overlap, aggregation_weight, model_name, model_revision,
                        formula_version, calibrated, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        claim_relation_id,
                        paper_relation_id,
                        run_id,
                        claim_a["claim_id"],
                        claim_b["claim_id"],
                        paper_a,
                        paper_b,
                        forward["entailment"],
                        forward["neutral"],
                        forward["contradiction"],
                        reverse["entailment"],
                        reverse["neutral"],
                        reverse["contradiction"],
                        metrics["entailment_symmetric"],
                        metrics["contradiction_symmetric"],
                        metrics["comparability_strength"],
                        metrics["raw_signed_score"],
                        score,
                        label,
                        int(comparable),
                        reason,
                        temporal_status,
                        lexical_overlap,
                        weight,
                        scorer.model_name,
                        scorer.model_revision,
                        FORMULA_VERSION,
                        created_at,
                    ),
                )
                relation_rows.append(
                    {
                        **metrics,
                        "signed_score": score,
                        "weight": weight,
                        "temporal_status": temporal_status,
                    }
                )
                scored_claims += 1
                if not comparable:
                    incomparable_claims += 1

            comparable_rows = [row for row in relation_rows if row["signed_score"] is not None]
            if comparable_rows:
                weight_sum = sum(row["weight"] for row in comparable_rows)
                paper_score = sum(row["weight"] * row["signed_score"] for row in comparable_rows) / weight_sum
                paper_score = max(-1.0, min(1.0, paper_score))
                model_strength = sum(
                    row["weight"] * row["comparability_strength"]
                    for row in comparable_rows
                ) / weight_sum
                positives = [row["signed_score"] for row in comparable_rows if row["signed_score"] > 0]
                negatives = [row["signed_score"] for row in comparable_rows if row["signed_score"] < 0]
                strongest_agreement = max(positives) if positives else None
                strongest_contradiction = min(negatives) if negatives else None
                mixed = any(score >= 0.20 for score in positives) and any(score <= -0.20 for score in negatives)
            else:
                paper_score = None
                model_strength = 0.0
                strongest_agreement = None
                strongest_contradiction = None
                mixed = False
            quality_a = quality_scores.get(paper_a)
            quality_b = quality_scores.get(paper_b)
            if comparable_rows and quality_a is not None and quality_b is not None:
                comparable_coverage = len(comparable_rows) / max(1, len(relation_rows))
                assessment_confidence = math.sqrt(quality_a * quality_b) * model_strength * math.sqrt(
                    comparable_coverage
                )
                assessment_confidence = max(0.0, min(1.0, assessment_confidence))
            else:
                assessment_confidence = None
            connection.execute(
                """
                INSERT INTO paper_relation_scores(
                    relation_id, run_id, paper_a_id, paper_b_id, signed_score,
                    relation_label, comparable_pairs, total_claim_pairs,
                    strongest_agreement, strongest_contradiction, mixed_evidence,
                    assessment_confidence, quality_a, quality_b, dependency_status,
                    candidate_relatedness, candidate_evidence_json, model_name,
                    model_revision, formula_version, calibrated, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                ON CONFLICT(paper_a_id, paper_b_id, model_name, model_revision, formula_version)
                DO UPDATE SET
                    relation_id=excluded.relation_id,
                    run_id=excluded.run_id,
                    signed_score=excluded.signed_score,
                    relation_label=excluded.relation_label,
                    comparable_pairs=excluded.comparable_pairs,
                    total_claim_pairs=excluded.total_claim_pairs,
                    strongest_agreement=excluded.strongest_agreement,
                    strongest_contradiction=excluded.strongest_contradiction,
                    mixed_evidence=excluded.mixed_evidence,
                    assessment_confidence=excluded.assessment_confidence,
                    quality_a=excluded.quality_a,
                    quality_b=excluded.quality_b,
                    dependency_status=excluded.dependency_status,
                    candidate_relatedness=excluded.candidate_relatedness,
                    candidate_evidence_json=excluded.candidate_evidence_json,
                    calibrated=excluded.calibrated,
                    created_at=excluded.created_at
                """,
                (
                    paper_relation_id,
                    run_id,
                    paper_a,
                    paper_b,
                    paper_score,
                    relation_label(paper_score, comparable=paper_score is not None),
                    len(comparable_rows),
                    len(relation_rows),
                    strongest_agreement,
                    strongest_contradiction,
                    int(mixed),
                    assessment_confidence,
                    quality_a,
                    quality_b,
                    "independent",
                    candidate.get("relatedness_score"),
                    json.dumps(
                        [
                            {
                                "feature_type": "claim_lexical_overlap",
                                "label": "论点词面重合",
                                "contribution": candidate.get("claim_lexical_overlap", 0.0),
                            },
                            {
                                "feature_type": "proposition_alignment",
                                "label": "原因与结果对齐",
                                "contribution": candidate.get("proposition_alignment", 0.0),
                            },
                            *candidate.get("explanations", []),
                        ],
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    scorer.model_name,
                    scorer.model_revision,
                    FORMULA_VERSION,
                    created_at,
                ),
            )
            connection.commit()
            scored_papers += 1

        connection.execute(
            """
            UPDATE claim_relation_runs
            SET status='completed', paper_pairs_scored=?, claim_pairs_scored=?, finished_at=?
            WHERE run_id=?
            """,
            (scored_papers, scored_claims, _utc_now(), run_id),
        )
        connection.commit()
        return {
            "db": str(path),
            "run_id": run_id,
            "seed_papers": len(seeds),
            "candidate_pairs": len(candidates),
            "paper_pairs_scored": scored_papers,
            "claim_pairs_scored": scored_claims,
            "incomparable_claim_pairs": incomparable_claims,
            "skipped_existing": skipped_existing,
            "skipped_missing_claims": missing_claims,
            "skipped_contaminated": skipped_contaminated,
            "skipped_dependent": skipped_dependent,
            "skipped_low_overlap": skipped_low_overlap,
            "skipped_proposition_mismatch": skipped_proposition_mismatch,
            "claim_index_candidates_considered": claim_index_candidates_considered,
            "claim_index_pairs_selected": claim_index_pairs_selected,
            "claim_snapshot_sha256": claim_snapshot_sha256,
            "model_name": scorer.model_name,
            "model_revision": scorer.model_revision,
            "model_artifact_sha256": model_artifact_sha256,
            "formula_version": FORMULA_VERSION,
            "calibrated": False,
        }
    except Exception as exc:
        if run_id:
            connection.execute(
                "UPDATE claim_relation_runs SET status='failed', error=?, finished_at=? WHERE run_id=?",
                (str(exc)[:2000], _utc_now(), run_id),
            )
            connection.commit()
        raise
    finally:
        connection.close()


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table_name,),
    ).fetchone() is not None


def get_claim_assessment(
    connection: sqlite3.Connection,
    paper_id: str,
    *,
    limit: int = 12,
    evidence_limit: int = 3,
) -> dict[str, Any]:
    paper = connection.execute(
        "SELECT node_id, node_type, label, title, year, source, source_url FROM nodes WHERE node_id=?",
        (paper_id,),
    ).fetchone()
    if paper is None or paper["node_type"] != "paper":
        raise ValueError(f"Paper node not found: {paper_id}")
    required = {"claim_processing", "claim_mentions", "paper_relation_scores", "claim_relation_scores"}
    if not all(_table_exists(connection, table) for table in required):
        return {
            "paper_id": paper_id,
            "status": "not_initialized",
            "claims": [],
            "relations": [],
            "quality": None,
            "content_audit": None,
            "formula": {
                "version": FORMULA_VERSION,
                "expression": "sqrt(E_ab * E_ba) - sqrt(C_ab * C_ba)",
                "range": [-1, 1],
                "calibrated": False,
            },
        }

    processing = connection.execute(
        "SELECT status, claims_count, extractor_version, message, processed_at FROM claim_processing WHERE paper_id=?",
        (paper_id,),
    ).fetchone()
    claims = [
        dict(row)
        for row in connection.execute(
            """
            SELECT claim_id, claim_order, claim_text, evidence_text, publication_year,
                   temporal_start, temporal_end, temporal_text, extraction_method,
                   extraction_confidence, extractor_version
            FROM claim_mentions WHERE paper_id=? ORDER BY claim_order
            """,
            (paper_id,),
        )
    ]
    quality = None
    if _table_exists(connection, "paper_evidence_quality"):
        quality_row = connection.execute(
            """
            SELECT quality_score, quality_label, components_json, method_version, created_at
            FROM paper_evidence_quality WHERE paper_id=?
            """,
            (paper_id,),
        ).fetchone()
        if quality_row:
            quality = dict(quality_row)
            quality["components"] = _json_object(quality.pop("components_json"))
    content_audit = None
    if _table_exists(connection, "paper_content_audit"):
        audit_row = connection.execute(
            """
            SELECT abstract_fingerprint, duplicate_group_size, duplicate_status,
                   max_title_similarity, reasons_json, method_version, created_at
            FROM paper_content_audit WHERE paper_id=?
            """,
            (paper_id,),
        ).fetchone()
        if audit_row:
            content_audit = dict(audit_row)
            content_audit["reasons"] = json.loads(
                content_audit.pop("reasons_json") or "[]"
            )

    relation_rows = connection.execute(
        """
        WITH oriented AS (
            SELECT relation.*,
                   CASE WHEN relation.paper_a_id=? THEN relation.paper_b_id ELSE relation.paper_a_id END AS other_paper_id,
                   ROW_NUMBER() OVER (
                       PARTITION BY CASE WHEN relation.paper_a_id=? THEN relation.paper_b_id ELSE relation.paper_a_id END
                       ORDER BY relation.created_at DESC, relation.relation_id DESC
                   ) AS recency_rank
            FROM paper_relation_scores AS relation
            WHERE relation.paper_a_id=? OR relation.paper_b_id=?
        )
        SELECT oriented.*, paper.label AS other_label, paper.title AS other_title,
               paper.year AS other_year, paper.source AS other_source,
               paper.source_url AS other_source_url
        FROM oriented
        JOIN nodes AS paper ON paper.node_id=oriented.other_paper_id
        WHERE oriented.recency_rank=1
        ORDER BY oriented.signed_score IS NULL,
                 ABS(oriented.signed_score) DESC,
                 oriented.created_at DESC
        LIMIT ?
        """,
        (paper_id, paper_id, paper_id, paper_id, limit),
    ).fetchall()
    relations = []
    for row in relation_rows:
        relation = dict(row)
        relation.pop("recency_rank", None)
        relation["mixed_evidence"] = bool(relation["mixed_evidence"])
        relation["calibrated"] = bool(relation["calibrated"])
        relation["candidate_evidence"] = json.loads(relation.pop("candidate_evidence_json") or "[]")
        evidence_rows = connection.execute(
            """
            SELECT score.*, claim_a.claim_text AS claim_a_text,
                   claim_a.temporal_text AS claim_a_time,
                   claim_b.claim_text AS claim_b_text,
                   claim_b.temporal_text AS claim_b_time
            FROM claim_relation_scores AS score
            JOIN claim_mentions AS claim_a ON claim_a.claim_id=score.claim_a_id
            JOIN claim_mentions AS claim_b ON claim_b.claim_id=score.claim_b_id
            WHERE score.paper_relation_id=?
            ORDER BY score.is_comparable DESC, ABS(score.raw_signed_score) DESC
            LIMIT ?
            """,
            (row["relation_id"], evidence_limit),
        ).fetchall()
        evidence = []
        for evidence_row in evidence_rows:
            item = dict(evidence_row)
            selected_is_a = row["paper_a_id"] == paper_id
            item["selected_claim_id"] = item["claim_a_id"] if selected_is_a else item["claim_b_id"]
            item["other_claim_id"] = item["claim_b_id"] if selected_is_a else item["claim_a_id"]
            item["selected_claim"] = item["claim_a_text"] if selected_is_a else item["claim_b_text"]
            item["selected_time"] = item["claim_a_time"] if selected_is_a else item["claim_b_time"]
            item["other_claim"] = item["claim_b_text"] if selected_is_a else item["claim_a_text"]
            item["other_time"] = item["claim_b_time"] if selected_is_a else item["claim_a_time"]
            for key in ("claim_a_text", "claim_a_time", "claim_b_text", "claim_b_time"):
                item.pop(key, None)
            item["is_comparable"] = bool(item["is_comparable"])
            item["calibrated"] = bool(item["calibrated"])
            evidence.append(item)
        relation["evidence_pairs"] = evidence
        relation["other_paper"] = {
            "node_id": relation.pop("other_paper_id"),
            "label": relation.pop("other_label"),
            "title": relation.pop("other_title"),
            "year": relation.pop("other_year"),
            "source": relation.pop("other_source"),
            "source_url": relation.pop("other_source_url"),
        }
        relations.append(relation)

    if relations:
        status = "scored"
    elif claims:
        status = "claims_only"
    elif processing:
        status = processing["status"]
    else:
        status = "not_processed"
    return {
        "paper_id": paper_id,
        "paper": dict(paper),
        "status": status,
        "processing": dict(processing) if processing else None,
        "claims": claims,
        "quality": quality,
        "content_audit": content_audit,
        "relations": relations,
        "formula": {
            "version": FORMULA_VERSION,
            "expression": "sqrt(E_ab * E_ba) - sqrt(C_ab * C_ba)",
            "range": [-1, 1],
            "positive": "论点一致/支持倾向",
            "negative": "论点矛盾/反驳倾向",
            "zero": "中性或不确定",
            "calibrated": False,
        },
    }


def get_argument_graph(
    connection: sqlite3.Connection,
    paper_id: str,
    *,
    limit: int = 12,
    evidence_limit: int = 5,
) -> dict[str, Any]:
    """Expose claims and signed relations as a bounded, read-only virtual graph."""

    assessment = get_claim_assessment(
        connection,
        paper_id,
        limit=limit,
        evidence_limit=evidence_limit,
    )
    paper = assessment.get("paper")
    if not paper:
        return {
            "paper_id": paper_id,
            "nodes": [],
            "edges": [],
            "summary": {"claims": 0, "comparable_relations": 0},
        }

    nodes: dict[str, dict[str, Any]] = {
        paper_id: {**paper, "virtual": False, "central": True}
    }
    edges: dict[str, dict[str, Any]] = {}

    def add_claim_node(
        claim_id: str,
        claim_text: str,
        *,
        temporal_text: str = "",
        publication_year: int | None = None,
        extraction_method: str = "",
        extraction_confidence: float | None = None,
    ) -> None:
        if claim_id in nodes:
            return
        nodes[claim_id] = {
            "node_id": claim_id,
            "node_type": "claim",
            "label": claim_text,
            "title": claim_text,
            "year": publication_year,
            "source": paper.get("source"),
            "source_url": paper.get("source_url"),
            "virtual": True,
            "properties": {
                "temporal_text": temporal_text,
                "extraction_method": extraction_method,
                "extraction_confidence": extraction_confidence,
            },
        }

    def add_assertion(paper_node_id: str, claim_id: str) -> None:
        edge_id = _stable_id("virtual-edge", paper_node_id, "ASSERTS", claim_id)
        edges[edge_id] = {
            "edge_id": edge_id,
            "source_id": paper_node_id,
            "target_id": claim_id,
            "relation_type": "ASSERTS",
            "confidence": 1.0,
            "virtual": True,
        }

    for claim in assessment.get("claims", []):
        add_claim_node(
            claim["claim_id"],
            claim["claim_text"],
            temporal_text=claim.get("temporal_text") or "",
            publication_year=claim.get("publication_year"),
            extraction_method=claim.get("extraction_method") or "",
            extraction_confidence=claim.get("extraction_confidence"),
        )
        add_assertion(paper_id, claim["claim_id"])

    comparable_relations = 0
    for relation in assessment.get("relations", []):
        comparable_evidence = [
            evidence
            for evidence in relation.get("evidence_pairs", [])
            if evidence.get("is_comparable") and evidence.get("signed_score") is not None
        ]
        if not comparable_evidence:
            continue
        other_paper = relation["other_paper"]
        nodes[other_paper["node_id"]] = {
            **other_paper,
            "node_type": "paper",
            "virtual": False,
        }
        for evidence in comparable_evidence:
            add_claim_node(
                evidence["selected_claim_id"],
                evidence["selected_claim"],
                temporal_text=evidence.get("selected_time") or "",
            )
            add_claim_node(
                evidence["other_claim_id"],
                evidence["other_claim"],
                temporal_text=evidence.get("other_time") or "",
            )
            add_assertion(paper_id, evidence["selected_claim_id"])
            add_assertion(other_paper["node_id"], evidence["other_claim_id"])
            signed_score = float(evidence["signed_score"])
            if signed_score >= 0.20:
                relation_type = "CLAIM_AGREES_WITH"
            elif signed_score <= -0.20:
                relation_type = "CLAIM_CONTRADICTS_WITH"
            else:
                relation_type = "CLAIM_NEUTRAL_TO"
            edge_id = _stable_id(
                "virtual-edge",
                evidence["selected_claim_id"],
                relation_type,
                evidence["other_claim_id"],
                relation["relation_id"],
            )
            edges[edge_id] = {
                "edge_id": edge_id,
                "source_id": evidence["selected_claim_id"],
                "target_id": evidence["other_claim_id"],
                "relation_type": relation_type,
                "confidence": relation.get("assessment_confidence"),
                "signed_score": signed_score,
                "relation_label": evidence["relation_label"],
                "assessment_confidence": relation.get("assessment_confidence"),
                "calibrated": bool(relation.get("calibrated")),
                "temporal_status": evidence.get("temporal_status", "unknown"),
                "virtual": True,
                "symmetric": True,
            }
            comparable_relations += 1

    return {
        "paper_id": paper_id,
        "nodes": list(nodes.values()),
        "edges": list(edges.values()),
        "summary": {
            "claims": len(assessment.get("claims", [])),
            "paper_relations": len(assessment.get("relations", [])),
            "comparable_claim_relations": comparable_relations,
            "uncalibrated": True,
        },
        "quality": assessment.get("quality"),
        "content_audit": assessment.get("content_audit"),
    }
