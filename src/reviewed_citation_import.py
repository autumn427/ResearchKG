from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from citation_enrichment import PROVENANCE_VERSION, _edge_id


SCHEMA_VERSION = "researchkg.reviewed_citation_import.v1"
MATCH_METHOD = "manual_review_near_title"


def _load_json(path: str | Path) -> dict[str, Any]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"Expected a JSON object: {path}")
    return payload


def import_reviewed_citations(
    db_path: str | Path,
    *,
    review_report_path: str | Path,
    approvals_path: str | Path,
    apply: bool = False,
) -> dict[str, Any]:
    """Import explicitly reviewed, high-evidence near-title citation matches.

    The importer fails closed: it accepts only decisions that point to the exact
    candidate in the immutable review report and revalidates the current audit
    row, chronology, author/year evidence, and conservative title threshold.
    """

    db = Path(db_path).resolve()
    report = _load_json(review_report_path)
    approval_payload = _load_json(approvals_path)
    candidates = {
        (str(row["resolution_id"]), str(row["candidate_paper_id"])): row
        for row in report.get("candidates") or []
    }
    approval_rows = approval_payload.get("approvals") or []
    if not isinstance(approval_rows, list) or not approval_rows:
        raise ValueError("Approval file must contain a non-empty approvals list")
    selected: list[dict[str, Any]] = []
    seen_resolution_ids: set[str] = set()
    for approval in approval_rows:
        if approval.get("decision") != "approve":
            continue
        resolution_id = str(approval.get("resolution_id") or "")
        target_id = str(approval.get("candidate_paper_id") or "")
        if not resolution_id or resolution_id in seen_resolution_ids:
            raise ValueError(f"Missing or duplicate resolution_id: {resolution_id!r}")
        seen_resolution_ids.add(resolution_id)
        candidate = candidates.get((resolution_id, target_id))
        if candidate is None:
            raise ValueError(f"Approval is not present in review report: {resolution_id}")
        similarity = float(candidate.get("title_similarity") or 0.0)
        if not candidate.get("year_match") or not candidate.get("author_match"):
            raise ValueError(f"Approval lacks author/year identity evidence: {resolution_id}")
        if similarity < 0.92:
            raise ValueError(f"Approval is below the 0.92 title threshold: {resolution_id}")
        if not candidate.get("venue_match") and similarity < 0.925:
            raise ValueError(f"Approval lacks venue or stronger title evidence: {resolution_id}")
        reviewer = str(approval.get("reviewer") or "").strip()
        rationale = str(approval.get("rationale") or "").strip()
        if not reviewer or not rationale:
            raise ValueError(f"Approval requires reviewer and rationale: {resolution_id}")
        selected.append({**candidate, "reviewer": reviewer, "rationale": rationale})

    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        network_before = {
            value
            for row in connection.execute(
                "SELECT source_id,target_id FROM edges WHERE relation_type='CITES'"
            )
            for value in row
        }
        for item in selected:
            audit = connection.execute(
                """
                SELECT * FROM citation_resolution_audit
                WHERE resolution_id=? AND source_paper_id=? AND reference_ordinal=?
                """,
                (
                    item["resolution_id"],
                    item["source_paper_id"],
                    item["reference_ordinal"],
                ),
            ).fetchone()
            if audit is None or audit["status"] != "unresolved":
                raise ValueError(f"Current audit row is not unresolved: {item['resolution_id']}")
            target = connection.execute(
                "SELECT node_id,title,label,year FROM nodes WHERE node_id=? AND node_type='paper'",
                (item["candidate_paper_id"],),
            ).fetchone()
            source = connection.execute(
                "SELECT node_id,year FROM nodes WHERE node_id=? AND node_type='paper'",
                (item["source_paper_id"],),
            ).fetchone()
            if source is None or target is None:
                raise ValueError(f"Citation endpoint is missing: {item['resolution_id']}")
            if source["year"] and target["year"] and target["year"] > source["year"]:
                raise ValueError(f"Citation violates chronology: {item['resolution_id']}")

        projected = set(network_before)
        for item in selected:
            projected.update((item["source_paper_id"], item["candidate_paper_id"]))
        result: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "applied": apply,
            "approvals": len(selected),
            "unique_edges": len(
                {(item["source_paper_id"], item["candidate_paper_id"]) for item in selected}
            ),
            "network_papers_before": len(network_before),
            "projected_network_papers": len(projected),
            "projected_new_network_papers": len(projected - network_before),
            "resolution_ids": [item["resolution_id"] for item in selected],
            "safety_policy": "explicit reviewer decision; author/year match; title>=0.92; chronology clean",
        }
        if not apply:
            return result

        now = datetime.now(timezone.utc).isoformat()
        approved_ids = {item["resolution_id"] for item in selected}
        affected_sources = sorted({item["source_paper_id"] for item in selected})
        affected_pairs = sorted(
            {(item["source_paper_id"], item["candidate_paper_id"]) for item in selected}
        )
        with connection:
            for item in selected:
                prior_evidence = json.loads(
                    connection.execute(
                        "SELECT evidence_json FROM citation_resolution_audit WHERE resolution_id=?",
                        (item["resolution_id"],),
                    ).fetchone()[0]
                    or "{}"
                )
                prior_evidence["manual_review"] = {
                    "reviewer": item["reviewer"],
                    "rationale": item["rationale"],
                    "reviewed_at": now,
                    "review_report_schema": report.get("schema_version"),
                    "title_similarity": item["title_similarity"],
                    "author_match": True,
                    "year_match": True,
                    "venue_match": bool(item.get("venue_match")),
                }
                connection.execute(
                    """
                    UPDATE citation_resolution_audit
                    SET status='resolved',target_paper_id=?,target_title=?,match_method=?,
                        confidence=?,candidate_count=?,evidence_json=?,created_at=?
                    WHERE resolution_id=? AND status='unresolved'
                    """,
                    (
                        item["candidate_paper_id"],
                        item["candidate_title"],
                        MATCH_METHOD,
                        min(0.99, float(item["candidate_score"])),
                        int(item["candidate_count_examined"]),
                        json.dumps(prior_evidence, ensure_ascii=False, sort_keys=True),
                        now,
                        item["resolution_id"],
                    ),
                )

            for source_id, target_id in affected_pairs:
                matches = [
                    {
                        "reference_ordinal": int(row["reference_ordinal"]),
                        "raw_reference": row["raw_reference"],
                        "match_method": row["match_method"],
                        "confidence": float(row["confidence"]),
                        "target_title": row["target_title"],
                    }
                    for row in connection.execute(
                        """
                        SELECT reference_ordinal,raw_reference,match_method,confidence,target_title
                        FROM citation_resolution_audit
                        WHERE source_paper_id=? AND target_paper_id=? AND status='resolved'
                        ORDER BY reference_ordinal
                        """,
                        (source_id, target_id),
                    )
                ]
                source_record = connection.execute(
                    "SELECT endpoint,retrieved_at FROM citation_source_records WHERE source_paper_id=?",
                    (source_id,),
                ).fetchone()
                methods = sorted({row["match_method"] for row in matches})
                confidence = max(row["confidence"] for row in matches)
                evidence = {
                    "source": "zszwx",
                    "source_paper_id": source_id,
                    "evidence_path": "detail.reference",
                    "endpoint": source_record["endpoint"] if source_record else "",
                    "retrieved_at": source_record["retrieved_at"] if source_record else "",
                    "provenance": PROVENANCE_VERSION,
                    "matches": matches,
                }
                properties = {
                    "resolution_method": methods[0] if len(methods) == 1 else "mixed",
                    "resolution_methods": methods,
                    "resolution_confidence": confidence,
                    "reference_ordinals": [row["reference_ordinal"] for row in matches],
                    "provenance_version": PROVENANCE_VERSION,
                    "manual_review_applied": True,
                }
                connection.execute(
                    """
                    INSERT OR REPLACE INTO edges(
                      edge_id,source_id,target_id,relation_type,confidence,evidence_json,properties_json
                    ) VALUES (?, ?, ?, 'CITES', ?, ?, ?)
                    """,
                    (
                        _edge_id(source_id, "CITES", target_id, source_id),
                        source_id,
                        target_id,
                        confidence,
                        json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                        json.dumps(properties, ensure_ascii=False, sort_keys=True),
                    ),
                )

            for source_id in affected_sources:
                provisional_rows = connection.execute(
                    "SELECT edge_id,evidence_json,properties_json FROM edges WHERE source_id=? AND relation_type='REFERENCES_WORK'",
                    (source_id,),
                ).fetchall()
                for row in provisional_rows:
                    evidence = json.loads(row["evidence_json"] or "{}")
                    old_matches = evidence.get("matches") or []
                    new_matches = [
                        match for match in old_matches
                        if str(match.get("resolution_id") or "") not in approved_ids
                    ]
                    if len(new_matches) == len(old_matches):
                        continue
                    if not new_matches:
                        connection.execute("DELETE FROM edges WHERE edge_id=?", (row["edge_id"],))
                        continue
                    evidence["matches"] = new_matches
                    properties = json.loads(row["properties_json"] or "{}")
                    properties["reference_ordinals"] = [
                        int(match["reference_ordinal"]) for match in new_matches
                    ]
                    connection.execute(
                        "UPDATE edges SET evidence_json=?,properties_json=? WHERE edge_id=?",
                        (
                            json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                            json.dumps(properties, ensure_ascii=False, sort_keys=True),
                            row["edge_id"],
                        ),
                    )
            connection.execute(
                """
                DELETE FROM nodes WHERE node_type='referenced_work' AND source='zszwx_reference'
                  AND NOT EXISTS(
                    SELECT 1 FROM edges WHERE edges.source_id=nodes.node_id OR edges.target_id=nodes.node_id
                  )
                """
            )

        network_after = {
            value
            for row in connection.execute(
                "SELECT source_id,target_id FROM edges WHERE relation_type='CITES'"
            )
            for value in row
        }
        result["network_papers_after"] = len(network_after)
        result["new_network_papers"] = len(network_after - network_before)
        return result
    finally:
        connection.close()
