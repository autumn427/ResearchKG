from __future__ import annotations

import sqlite3
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from citation_enrichment import (
    _ngrams,
    _normalize_title,
    _paper_indexes,
    _parse_bibliographic_reference,
)


CANDIDATE_REVIEW_SCHEMA_VERSION = "researchkg.citation_candidate_review.v1"


def audit_unresolved_citation_candidates(
    db_path: str | Path,
    *,
    limit: int = 500,
    scan_limit: int = 0,
    minimum_similarity: float = 0.94,
) -> dict[str, Any]:
    """Build a manual-review queue without creating citation assertions."""
    if limit < 1:
        raise ValueError("limit must be at least 1")
    if scan_limit < 0:
        raise ValueError("scan_limit cannot be negative")
    if not 0.80 <= minimum_similarity <= 1.0:
        raise ValueError("minimum_similarity must be between 0.80 and 1.0")

    db = Path(db_path).resolve()
    if not db.is_file():
        raise FileNotFoundError(f"Graph database not found: {db}")
    connection = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        papers, title_index, _, trigram_index = _paper_indexes(connection)
        rows = connection.execute(
            """
            SELECT resolution_id,source_paper_id,reference_ordinal,raw_reference
            FROM citation_resolution_audit
            WHERE status='unresolved'
            ORDER BY source_paper_id,reference_ordinal
            """
        )
        unresolved_scanned = 0
        title_bearing_references = 0
        review_rows: list[dict[str, Any]] = []
        for row in rows:
            if scan_limit and unresolved_scanned >= scan_limit:
                break
            unresolved_scanned += 1
            raw_reference = str(row["raw_reference"] or "")
            parsed = _parse_bibliographic_reference(raw_reference)
            if not parsed["titles"]:
                continue
            title_bearing_references += 1
            source = papers.get(str(row["source_paper_id"]))
            if source is None:
                continue
            candidate = _best_review_candidate(
                parsed,
                source=source,
                title_index=title_index,
                trigram_index=trigram_index,
                minimum_similarity=minimum_similarity,
            )
            if candidate is None:
                continue
            review_rows.append(
                {
                    "resolution_id": str(row["resolution_id"]),
                    "source_paper_id": source["node_id"],
                    "source_title": source["title"],
                    "source_year": source.get("year"),
                    "reference_ordinal": int(row["reference_ordinal"]),
                    "raw_reference": raw_reference,
                    **candidate,
                    "automatic_edge_created": False,
                    "recommendation": "manual_review_required",
                }
            )
    finally:
        connection.close()

    review_rows.sort(
        key=lambda row: (
            0 if row["review_tier"] == "high" else 1,
            -row["candidate_score"],
            row["source_paper_id"],
            row["reference_ordinal"],
        )
    )
    selected = review_rows[:limit]
    tier_counts = Counter(row["review_tier"] for row in review_rows)
    return {
        "schema_version": CANDIDATE_REVIEW_SCHEMA_VERSION,
        "db": str(db),
        "minimum_similarity": minimum_similarity,
        "scan_limit": scan_limit,
        "queue_limit": limit,
        "unresolved_scanned": unresolved_scanned,
        "title_bearing_references": title_bearing_references,
        "review_candidates_found": len(review_rows),
        "review_candidates_returned": len(selected),
        "tier_counts": dict(sorted(tier_counts.items())),
        "automatic_edges_created": 0,
        "candidates": selected,
        "boundaries": [
            "Candidates are review suggestions and are not CITES edges.",
            "A matching year or venue supports identity but does not prove it.",
            "Approval requires checking the raw bibliography sentence against paper metadata.",
        ],
    }


def _best_review_candidate(
    parsed: dict[str, Any],
    *,
    source: dict[str, Any],
    title_index: dict[str, list[dict[str, Any]]],
    trigram_index: dict[str, set[str]],
    minimum_similarity: float,
) -> dict[str, Any] | None:
    ranked_by_target: dict[str, dict[str, Any]] = {}
    for cited_title in parsed["titles"]:
        normalized_cited = _normalize_title(cited_title)
        if len(normalized_cited) < 8:
            continue
        overlap: Counter[str] = Counter()
        for trigram in _ngrams(normalized_cited, 3):
            for candidate_title in trigram_index.get(trigram, ()):
                overlap[candidate_title] += 1
        for candidate_title, _ in overlap.most_common(100):
            if candidate_title == normalized_cited:
                continue
            length_ratio = min(len(candidate_title), len(normalized_cited)) / max(
                len(candidate_title), len(normalized_cited)
            )
            if length_ratio < 0.80:
                continue
            similarity = SequenceMatcher(
                None, normalized_cited, candidate_title, autojunk=False
            ).ratio()
            if similarity < minimum_similarity:
                continue
            for target in title_index[candidate_title]:
                if target["node_id"] == source["node_id"]:
                    continue
                if (
                    source.get("year")
                    and target.get("year")
                    and target["year"] > source["year"]
                ):
                    continue
                year_match = bool(
                    target.get("year") and target["year"] in parsed["years"]
                )
                author_match = any(
                    cited_author == target_author
                    or cited_author in target_author
                    or target_author in cited_author
                    for cited_author in parsed["authors"]
                    for target_author in target["authors"]
                    if len(cited_author) >= 2 and len(target_author) >= 2
                )
                venue_match = bool(
                    target.get("venue") and target["venue"] in parsed["venues"]
                )
                score = similarity + (0.03 if year_match else 0.0)
                score += 0.02 if author_match else 0.0
                score += 0.01 if venue_match else 0.0
                item = {
                    "candidate_paper_id": target["node_id"],
                    "candidate_title": target["title"],
                    "candidate_year": target.get("year"),
                    "candidate_authors": sorted(target["authors"]),
                    "candidate_venue": target.get("venue") or "",
                    "cited_title": cited_title,
                    "title_similarity": round(similarity, 6),
                    "year_match": year_match,
                    "author_match": author_match,
                    "venue_match": venue_match,
                    "candidate_score": round(score, 6),
                }
                previous = ranked_by_target.get(target["node_id"])
                if previous is None or item["candidate_score"] > previous["candidate_score"]:
                    ranked_by_target[target["node_id"]] = item

    ranked = sorted(
        ranked_by_target.values(),
        key=lambda row: (-row["candidate_score"], row["candidate_paper_id"]),
    )
    if not ranked:
        return None
    top = ranked[0]
    runner_score = ranked[1]["candidate_score"] if len(ranked) > 1 else 0.0
    margin = top["candidate_score"] - runner_score if len(ranked) > 1 else 1.0
    supported = top["author_match"] or top["venue_match"]
    if (
        top["title_similarity"] >= 0.97
        and top["year_match"]
        and supported
        and margin >= 0.02
    ):
        tier = "high"
    elif (
        top["title_similarity"] >= minimum_similarity
        and top["year_match"]
        and supported
    ) or (
        top["title_similarity"] >= 0.98
        and top["year_match"]
        and margin >= 0.04
    ):
        tier = "medium"
    else:
        return None
    reasons = ["near_title"]
    reasons.extend(
        name
        for name, matched in (
            ("year_match", top["year_match"]),
            ("author_match", top["author_match"]),
            ("venue_match", top["venue_match"]),
        )
        if matched
    )
    return {
        **top,
        "review_tier": tier,
        "candidate_margin": round(margin, 6),
        "candidate_count_examined": len(ranked),
        "review_reasons": reasons,
    }
