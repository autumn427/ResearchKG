from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any


QUALITY_VERSION = "evidence_quality_proxy_v2"
CONTENT_AUDIT_VERSION = "abstract_duplicate_guard_v1"

_PART_MARKER = re.compile(
    r"(?:[（(](?:上|中|下|[一二三四五六七八九十]+|续)[）)]|(?:上|中|下)篇?)$"
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_text(value: object) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _normalized_content(value: object) -> str:
    text = unicodedata.normalize("NFKC", _clean_text(value)).casefold()
    return re.sub(r"[^\w\u3400-\u9fff]+", "", text)


def _title_base(value: object) -> str:
    text = unicodedata.normalize("NFKC", _clean_text(value)).casefold()
    text = _PART_MARKER.sub("", text)
    return re.sub(r"[^\w\u3400-\u9fff]+", "", text)


def _has_part_marker(value: object) -> bool:
    text = unicodedata.normalize("NFKC", _clean_text(value)).casefold()
    return _PART_MARKER.search(text) is not None


def title_similarity(left: object, right: object) -> float:
    left_base = _title_base(left)
    right_base = _title_base(right)
    if not left_base or not right_base:
        return 0.0
    return SequenceMatcher(None, left_base, right_base).ratio()


def abstract_fingerprint(value: object) -> str:
    normalized = _normalized_content(value)
    if len(normalized) < 20:
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def likely_same_work(
    title_a: object,
    title_b: object,
    abstract_a: object = "",
    abstract_b: object = "",
) -> bool:
    similarity = title_similarity(title_a, title_b)
    both_parts = _has_part_marker(title_a) and _has_part_marker(title_b)
    same_abstract = bool(abstract_fingerprint(abstract_a)) and (
        abstract_fingerprint(abstract_a) == abstract_fingerprint(abstract_b)
    )
    return similarity >= 0.94 or (both_parts and similarity >= 0.72) or (
        same_abstract and similarity >= 0.72
    )


def ensure_content_audit_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS paper_content_audit (
            paper_id TEXT PRIMARY KEY,
            abstract_fingerprint TEXT NOT NULL,
            duplicate_group_size INTEGER NOT NULL,
            duplicate_status TEXT NOT NULL,
            max_title_similarity REAL NOT NULL CHECK(max_title_similarity BETWEEN 0 AND 1),
            reasons_json TEXT NOT NULL,
            method_version TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_paper_content_audit_status
            ON paper_content_audit(duplicate_status, duplicate_group_size);

        CREATE TABLE IF NOT EXISTS paper_relation_exclusions (
            exclusion_id TEXT PRIMARY KEY,
            paper_a_id TEXT NOT NULL,
            paper_b_id TEXT NOT NULL,
            reason TEXT NOT NULL,
            evidence_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE(paper_a_id, paper_b_id, reason)
        );
        CREATE INDEX IF NOT EXISTS idx_paper_relation_exclusions_a
            ON paper_relation_exclusions(paper_a_id, created_at);
        CREATE INDEX IF NOT EXISTS idx_paper_relation_exclusions_b
            ON paper_relation_exclusions(paper_b_id, created_at);
        """
    )


def audit_paper_content(
    connection: sqlite3.Connection,
    rows: Sequence[sqlite3.Row],
) -> tuple[dict[str, dict[str, Any]], dict[str, int]]:
    """Audit exact normalized-abstract reuse without rewriting source records."""

    ensure_content_audit_schema(connection)
    records: dict[str, dict[str, Any]] = {}
    groups: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        properties = _json_object(row["properties_json"])
        fingerprint = abstract_fingerprint(properties.get("abstract"))
        if fingerprint:
            groups[fingerprint].append(row)

    duplicate_groups = 0
    same_work_groups = 0
    suspicious_groups = 0
    now = _utc_now()
    for row in rows:
        properties = _json_object(row["properties_json"])
        fingerprint = abstract_fingerprint(properties.get("abstract"))
        group = groups.get(fingerprint, []) if fingerprint else []
        peers = [peer for peer in group if peer["node_id"] != row["node_id"]]
        similarities = [
            title_similarity(row["title"] or row["label"], peer["title"] or peer["label"])
            for peer in peers
        ]
        max_similarity = max(similarities, default=0.0)
        if not peers:
            status = "unique"
            reasons: list[str] = []
        else:
            same_work = all(
                likely_same_work(
                    row["title"] or row["label"],
                    peer["title"] or peer["label"],
                    properties.get("abstract"),
                    _json_object(peer["properties_json"]).get("abstract"),
                )
                for peer in peers
            )
            if same_work:
                status = "same_work_duplicate"
                reasons = ["相同摘要来自同题、分篇或高度相似题名，不应作为独立一致证据"]
            else:
                status = "suspicious_duplicate"
                reasons = ["相同摘要出现在题名不相似的论文中，需要核对原始来源"]
        records[row["node_id"]] = {
            "paper_id": row["node_id"],
            "abstract_fingerprint": fingerprint,
            "duplicate_group_size": max(1, len(group)) if fingerprint else 1,
            "duplicate_status": status,
            "max_title_similarity": round(max_similarity, 6),
            "reasons": reasons,
            "method_version": CONTENT_AUDIT_VERSION,
            "created_at": now,
        }

    seen_groups: set[str] = set()
    for record in records.values():
        fingerprint = record["abstract_fingerprint"]
        if not fingerprint or record["duplicate_group_size"] <= 1 or fingerprint in seen_groups:
            continue
        seen_groups.add(fingerprint)
        duplicate_groups += 1
        if record["duplicate_status"] == "same_work_duplicate":
            same_work_groups += 1
        else:
            suspicious_groups += 1

    connection.executemany(
        """
        INSERT INTO paper_content_audit(
            paper_id, abstract_fingerprint, duplicate_group_size,
            duplicate_status, max_title_similarity, reasons_json,
            method_version, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(paper_id) DO UPDATE SET
            abstract_fingerprint=excluded.abstract_fingerprint,
            duplicate_group_size=excluded.duplicate_group_size,
            duplicate_status=excluded.duplicate_status,
            max_title_similarity=excluded.max_title_similarity,
            reasons_json=excluded.reasons_json,
            method_version=excluded.method_version,
            created_at=excluded.created_at
        """,
        (
            (
                record["paper_id"],
                record["abstract_fingerprint"],
                record["duplicate_group_size"],
                record["duplicate_status"],
                record["max_title_similarity"],
                json.dumps(record["reasons"], ensure_ascii=False, separators=(",", ":")),
                record["method_version"],
                record["created_at"],
            )
            for record in records.values()
        ),
    )
    return records, {
        "papers_audited": len(records),
        "duplicate_groups": duplicate_groups,
        "same_work_duplicate_groups": same_work_groups,
        "suspicious_duplicate_groups": suspicious_groups,
        "suspicious_papers": sum(
            record["duplicate_status"] == "suspicious_duplicate"
            for record in records.values()
        ),
    }


def quality_label(score: float) -> str:
    if score >= 0.80:
        return "证据质量高"
    if score >= 0.60:
        return "证据质量中"
    return "证据质量低"


def paper_evidence_quality(
    row: sqlite3.Row,
    properties: Mapping[str, Any],
    claims: Sequence[Any],
    *,
    has_author: bool,
    has_venue: bool,
    max_claims: int,
    content_audit: Mapping[str, Any] | None,
) -> tuple[float, str, dict[str, Any]]:
    """Calculate an auditable evidence-quality proxy, never truth probability."""

    abstract = _clean_text(properties.get("abstract"))
    source_items = [row["source"], row["source_url"], properties.get("reference_number")]
    source_traceability = sum(bool(_clean_text(item)) for item in source_items) / len(source_items)
    bibliographic_items = [row["title"] or row["label"], row["year"], has_author, has_venue]
    bibliographic_completeness = sum(bool(item) for item in bibliographic_items) / len(
        bibliographic_items
    )
    abstract_adequacy = min(1.0, len(_normalized_content(abstract)) / 160) if abstract else 0.0

    adjusted_confidences = []
    for claim in claims:
        method = str(_claim_value(claim, "extraction_method") or "")
        confidence = float(_claim_value(claim, "extraction_confidence") or 0.0)
        if method == "abstract_tail_fallback":
            confidence *= 0.5
        adjusted_confidences.append(confidence)
    if adjusted_confidences:
        confidence = sum(adjusted_confidences) / len(adjusted_confidences)
        coverage = min(1.0, len(adjusted_confidences) / max(1, max_claims))
        claim_extractability = confidence * coverage
    else:
        claim_extractability = 0.0

    audit = dict(content_audit or {})
    duplicate_status = str(audit.get("duplicate_status") or "not_audited")
    if duplicate_status == "suspicious_duplicate":
        content_integrity = 0.0
    elif duplicate_status == "same_work_duplicate":
        content_integrity = 0.80
    elif duplicate_status == "unique":
        content_integrity = 1.0
    else:
        content_integrity = 0.50

    weights = {
        "source_traceability": 0.15,
        "bibliographic_completeness": 0.15,
        "abstract_adequacy": 0.25,
        "claim_extractability": 0.30,
        "content_integrity": 0.15,
    }
    values = {
        "source_traceability": source_traceability,
        "bibliographic_completeness": bibliographic_completeness,
        "abstract_adequacy": abstract_adequacy,
        "claim_extractability": claim_extractability,
        "content_integrity": content_integrity,
    }
    score = sum(weights[name] * values[name] for name in weights)
    warnings = list(audit.get("reasons") or [])
    if not abstract:
        warnings.append("摘要缺失，无法评价论点证据")
    if claims and all(
        str(_claim_value(claim, "extraction_method") or "") == "abstract_tail_fallback"
        for claim in claims
    ):
        warnings.append("仅找到摘要末句候选，尚未识别到明确结果或结论句")
    if duplicate_status == "suspicious_duplicate":
        score = min(score, 0.55)
    score = round(max(0.0, min(1.0, score)), 6)
    components = {
        "values": {name: round(value, 6) for name, value in values.items()},
        "weights": weights,
        "content_audit": {
            "duplicate_status": duplicate_status,
            "duplicate_group_size": int(audit.get("duplicate_group_size") or 1),
            "max_title_similarity": float(audit.get("max_title_similarity") or 0.0),
        },
        "warnings": warnings,
        "note": "这是来源、内容完整性与可审计性的代理分，不代表论文结论为真，也不是同行评审等级。",
    }
    return score, quality_label(score), components


def _claim_value(claim: Any, name: str) -> Any:
    if isinstance(claim, Mapping):
        return claim.get(name)
    try:
        return claim[name]
    except (KeyError, TypeError):
        return getattr(claim, name, None)


def _json_object(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}
