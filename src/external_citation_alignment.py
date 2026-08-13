from __future__ import annotations

import json
import math
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Iterable

from citation_enrichment import _ngrams, _normalize_title, _paper_indexes


SCHEMA_VERSION = "researchkg.external_citation_alignment.v1"
PROVIDER = "openalex"
PROVENANCE_VERSION = "openalex_referenced_works_v1"


@dataclass(frozen=True)
class OpenAlexConfig:
    api_key: str = ""
    allow_anonymous: bool = False
    timeout_seconds: float = 30.0
    delay_seconds: float = 0.15
    max_retries: int = 3
    user_agent: str = "ResearchKGExternalCitationAlignment/0.1"


class OpenAlexClient:
    """Minimal, auditable OpenAlex metadata client.

    The API key is accepted only as configuration and is never included in
    returned records or exception messages.
    """

    base_url = "https://api.openalex.org/works"

    def __init__(
        self,
        config: OpenAlexConfig,
        *,
        opener: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not config.api_key.strip() and not config.allow_anonymous:
            raise ValueError(
                "OpenAlex API key is required unless anonymous access is explicitly enabled"
            )
        if config.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if config.delay_seconds < 0:
            raise ValueError("delay_seconds cannot be negative")
        if config.max_retries < 0:
            raise ValueError("max_retries cannot be negative")
        self.config = config
        self._opener = opener or urllib.request.urlopen
        self._sleep = sleep
        self.request_count = 0

    def search_works(self, title: str, year: int | None, *, limit: int = 10) -> list[dict[str, Any]]:
        params: dict[str, Any] = {
            "search": title,
            "per_page": max(1, min(25, int(limit))),
            "select": _OPENALEX_SELECT,
        }
        if year:
            params["filter"] = f"publication_year:{int(year)}"
        return list(self._request(params).get("results") or [])

    def get_works(self, work_ids: Iterable[str]) -> list[dict[str, Any]]:
        normalized_ids = sorted({_openalex_short_id(value) for value in work_ids if value})
        results: list[dict[str, Any]] = []
        # OpenAlex accepts OR filters, but very large ID filters can exceed the
        # public endpoint's query-cost/URL limits. Keep anonymous and keyed
        # requests on the same conservative batch size.
        for batch in _chunks(normalized_ids, 50):
            payload = self._request(
                {
                    "filter": "ids.openalex:" + "|".join(batch),
                    "per_page": 50,
                    "select": _OPENALEX_SELECT,
                }
            )
            results.extend(payload.get("results") or [])
        return results

    def _request(self, params: dict[str, Any]) -> dict[str, Any]:
        safe_params = dict(params)
        if self.config.api_key.strip():
            safe_params["api_key"] = self.config.api_key
        url = self.base_url + "?" + urllib.parse.urlencode(safe_params)
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": self.config.user_agent},
        )
        last_status = 0
        for attempt in range(self.config.max_retries + 1):
            try:
                with self._opener(request, timeout=self.config.timeout_seconds) as response:
                    raw = response.read()
                self.request_count += 1
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise RuntimeError("OpenAlex returned a non-object response")
                if self.config.delay_seconds:
                    self._sleep(self.config.delay_seconds)
                return payload
            except urllib.error.HTTPError as error:
                self.request_count += 1
                last_status = int(error.code or 0)
                retryable = last_status in {408, 425, 429, 500, 502, 503, 504}
                if not retryable or attempt >= self.config.max_retries:
                    raise RuntimeError(f"OpenAlex request failed with HTTP {last_status}") from None
            except urllib.error.URLError:
                self.request_count += 1
                if attempt >= self.config.max_retries:
                    raise RuntimeError("OpenAlex request failed with a network error") from None
            self._sleep(min(8.0, max(self.config.delay_seconds, 2.0**attempt)))
        raise RuntimeError(f"OpenAlex request failed with HTTP {last_status}")


_OPENALEX_SELECT = ",".join(
    (
        "id",
        "display_name",
        "publication_year",
        "authorships",
        "primary_location",
        "referenced_works",
        "doi",
        "type",
        "language",
        "is_retracted",
    )
)


def align_external_citations(
    db_path: str | Path,
    *,
    client: OpenAlexClient,
    max_source_papers: int = 25,
    search_results: int = 10,
    isolated_only: bool = True,
    minimum_source_score: float = 0.92,
    minimum_source_margin: float = 0.04,
) -> dict[str, Any]:
    """Generate review-only OpenAlex citation candidates for corpus papers."""
    if max_source_papers < 1:
        raise ValueError("max_source_papers must be at least 1")
    if not 1 <= search_results <= 25:
        raise ValueError("search_results must be between 1 and 25")
    if not 0.0 <= minimum_source_score <= 1.0:
        raise ValueError("minimum_source_score must be between 0 and 1")
    if not 0.0 <= minimum_source_margin <= 1.0:
        raise ValueError("minimum_source_margin must be between 0 and 1")

    db = Path(db_path).resolve()
    if not db.is_file():
        raise FileNotFoundError(f"Graph database not found: {db}")
    connection = sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        papers, title_index, _, trigram_index = _paper_indexes(connection)
        existing_edges = {
            (str(row["source_id"]), str(row["target_id"]))
            for row in connection.execute(
                "SELECT source_id,target_id FROM edges WHERE relation_type='CITES'"
            )
        }
        network_papers = {paper_id for edge in existing_edges for paper_id in edge}
        sources = _select_sources(
            papers,
            network_papers=network_papers,
            isolated_only=isolated_only,
            limit=max_source_papers,
        )

        source_audits: list[dict[str, Any]] = []
        accepted_sources: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
        for source in sources:
            try:
                results = client.search_works(
                    source["title"], source.get("year"), limit=search_results
                )
            except RuntimeError as error:
                source_audits.append(
                    {
                        "source_paper_id": source["node_id"],
                        "source_title": source["title"],
                        "source_year": source.get("year"),
                        "status": "provider_error",
                        "reason": str(error),
                        "openalex_id": "",
                        "openalex_title": "",
                        "openalex_year": None,
                        "referenced_works_count": 0,
                    }
                )
                continue
            match, audit = _match_source_work(
                source,
                results,
                minimum_score=minimum_source_score,
                minimum_margin=minimum_source_margin,
            )
            source_audits.append(audit)
            if match is not None:
                accepted_sources.append((source, match, audit))

        referenced_ids = {
            work_id
            for _, work, _ in accepted_sources
            for work_id in (work.get("referenced_works") or [])
        }
        referenced_metadata = {
            _openalex_short_id(work.get("id")): work
            for work in client.get_works(referenced_ids)
            if work.get("id")
        }

        candidates: list[dict[str, Any]] = []
        unresolved_external_references = 0
        ambiguous_external_references = 0
        for source, source_work, source_audit in accepted_sources:
            for ordinal, external_target_id in enumerate(source_work.get("referenced_works") or [], 1):
                target_work = referenced_metadata.get(_openalex_short_id(external_target_id))
                if target_work is None:
                    unresolved_external_references += 1
                    continue
                target, target_audit = _match_target_paper(
                    target_work,
                    source=source,
                    title_index=title_index,
                    trigram_index=trigram_index,
                )
                if target is None:
                    unresolved_external_references += int(target_audit["status"] == "unresolved")
                    ambiguous_external_references += int(target_audit["status"] == "ambiguous")
                    continue
                edge_key = (source["node_id"], target["node_id"])
                if edge_key in existing_edges:
                    continue
                candidates.append(
                    {
                        "source_paper_id": source["node_id"],
                        "source_title": source["title"],
                        "source_year": source.get("year"),
                        "target_paper_id": target["node_id"],
                        "target_title": target["title"],
                        "target_year": target.get("year"),
                        "source_openalex_id": _openalex_short_id(source_work.get("id")),
                        "target_openalex_id": _openalex_short_id(target_work.get("id")),
                        "reference_ordinal": ordinal,
                        "source_match": {
                            key: source_audit[key]
                            for key in (
                                "score",
                                "margin",
                                "title_similarity",
                                "year_match",
                                "author_overlap",
                                "venue_match",
                            )
                        },
                        "target_match": target_audit,
                        "provider": PROVIDER,
                        "provenance_version": PROVENANCE_VERSION,
                        "external_evidence": {
                            "assertion": "source OpenAlex work lists target OpenAlex work in referenced_works",
                            "source_work_id": _openalex_short_id(source_work.get("id")),
                            "target_work_id": _openalex_short_id(target_work.get("id")),
                            "source_doi": source_work.get("doi"),
                            "target_doi": target_work.get("doi"),
                        },
                        "recommendation": "manual_review_required",
                        "automatic_edge_created": False,
                    }
                )
    finally:
        connection.close()

    unique_edge_keys = {(row["source_paper_id"], row["target_paper_id"]) for row in candidates}
    projected_network = set(network_papers)
    for source_id, target_id in unique_edge_keys:
        projected_network.update((source_id, target_id))
    matched_source_ids = {row[0]["node_id"] for row in accepted_sources}
    return {
        "schema_version": SCHEMA_VERSION,
        "provider": PROVIDER,
        "provenance_version": PROVENANCE_VERSION,
        "db": str(db),
        "applied": False,
        "parameters": {
            "max_source_papers": max_source_papers,
            "search_results": search_results,
            "isolated_only": isolated_only,
            "minimum_source_score": minimum_source_score,
            "minimum_source_margin": minimum_source_margin,
        },
        "summary": {
            "corpus_papers": len(papers),
            "existing_citation_edges": len(existing_edges),
            "existing_network_papers": len(network_papers),
            "sources_scanned": len(sources),
            "sources_matched": len(matched_source_ids),
            "sources_rejected": len(sources) - len(matched_source_ids),
            "sources_provider_error": sum(
                audit.get("status") == "provider_error" for audit in source_audits
            ),
            "external_referenced_works": len(referenced_ids),
            "external_referenced_metadata_found": len(referenced_metadata),
            "review_candidates": len(candidates),
            "unique_candidate_edges": len(unique_edge_keys),
            "projected_new_network_papers_if_all_approved": len(projected_network - network_papers),
            "projected_network_papers_if_all_approved": len(projected_network),
            "projected_network_coverage_if_all_approved": round(
                len(projected_network) / max(1, len(papers)), 6
            ),
            "unresolved_external_references": unresolved_external_references,
            "ambiguous_external_references": ambiguous_external_references,
            "api_requests": int(getattr(client, "request_count", 0)),
        },
        "source_audits": source_audits,
        "candidates": candidates,
        "boundaries": [
            "The report is review-only and creates no CITES relationships.",
            "OpenAlex referenced_works is external metadata evidence, not a substitute for identity checks.",
            "Both source and target works must be aligned to corpus papers before review.",
            "Approval must retain provider IDs, match features, and provenance version.",
        ],
    }


def _select_sources(
    papers: dict[str, dict[str, Any]],
    *,
    network_papers: set[str],
    isolated_only: bool,
    limit: int,
) -> list[dict[str, Any]]:
    eligible = [
        paper
        for paper in papers.values()
        if paper.get("title")
        and len(_normalize_title(paper["title"])) >= 8
        and (not isolated_only or paper["node_id"] not in network_papers)
    ]
    eligible.sort(
        key=lambda paper: (
            0 if paper.get("authors") else 1,
            0 if paper.get("venue") else 1,
            -(int(paper.get("year") or 0)),
            -len(_normalize_title(paper["title"])),
            paper["node_id"],
        )
    )
    return eligible[:limit]


def _match_source_work(
    source: dict[str, Any],
    results: list[dict[str, Any]],
    *,
    minimum_score: float,
    minimum_margin: float,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    ranked: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for work in results:
        if work.get("is_retracted"):
            continue
        features = _match_features(source, work)
        if features["title_similarity"] < 0.80:
            continue
        score = 0.76 * features["title_similarity"]
        score += 0.12 if features["year_match"] else 0.0
        score += 0.08 * min(1.0, features["author_overlap"])
        score += 0.04 if features["venue_match"] else 0.0
        ranked.append((score, work, features))
    ranked.sort(key=lambda row: (-row[0], _openalex_short_id(row[1].get("id"))))
    if not ranked:
        return None, _source_audit(source, status="unresolved", reason="no_plausible_result")
    top_score, top_work, features = ranked[0]
    runner_score = ranked[1][0] if len(ranked) > 1 else 0.0
    margin = top_score - runner_score if len(ranked) > 1 else 1.0
    evidence_supported = bool(features["author_overlap"] or features["venue_match"])
    accepted = (
        top_score >= minimum_score
        and margin >= minimum_margin
        and features["year_match"]
        and features["title_similarity"] >= 0.94
        and (evidence_supported or features["title_similarity"] == 1.0)
    )
    return (
        top_work if accepted else None,
        _source_audit(
            source,
            status="matched" if accepted else "rejected",
            reason="strict_joint_match" if accepted else "below_joint_match_gate",
            work=top_work,
            score=round(top_score, 6),
            margin=round(margin, 6),
            **features,
        ),
    )


def _match_target_paper(
    work: dict[str, Any],
    *,
    source: dict[str, Any],
    title_index: dict[str, list[dict[str, Any]]],
    trigram_index: dict[str, set[str]],
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    title = str(work.get("display_name") or "").strip()
    normalized = _normalize_title(title)
    if len(normalized) < 6:
        return None, {"status": "unresolved", "reason": "missing_or_short_title"}
    work_year = _integer_or_none(work.get("publication_year"))
    ranked_titles: Counter[str] = Counter()
    if normalized in title_index:
        ranked_titles[normalized] = 10_000
    for trigram in _ngrams(normalized, 3):
        for candidate_title in trigram_index.get(trigram, ()):
            ranked_titles[candidate_title] += 1
    ranked: list[tuple[float, dict[str, Any], dict[str, Any]]] = []
    for candidate_title, _ in ranked_titles.most_common(100):
        similarity = SequenceMatcher(None, normalized, candidate_title, autojunk=False).ratio()
        if similarity < 0.94:
            continue
        for paper in title_index.get(candidate_title, ()):
            if paper["node_id"] == source["node_id"]:
                continue
            if source.get("year") and paper.get("year") and paper["year"] > source["year"]:
                continue
            features = _match_features(paper, work)
            year_match = bool(work_year and paper.get("year") and work_year == paper["year"])
            score = 0.80 * similarity
            score += 0.12 if year_match else 0.0
            score += 0.06 * min(1.0, features["author_overlap"])
            score += 0.02 if features["venue_match"] else 0.0
            ranked.append(
                (
                    score,
                    paper,
                    {
                        "title_similarity": round(similarity, 6),
                        "year_match": year_match,
                        "author_overlap": features["author_overlap"],
                        "venue_match": features["venue_match"],
                    },
                )
            )
    ranked.sort(key=lambda row: (-row[0], row[1]["node_id"]))
    if not ranked:
        return None, {"status": "unresolved", "reason": "no_corpus_title_candidate"}
    top_score, top, features = ranked[0]
    runner_score = ranked[1][0] if len(ranked) > 1 else 0.0
    margin = top_score - runner_score if len(ranked) > 1 else 1.0
    exact_unique = features["title_similarity"] == 1.0 and sum(
        1 for _, paper, _ in ranked if paper["title"] == top["title"]
    ) == 1
    accepted = (
        features["year_match"]
        and margin >= 0.03
        and (
            exact_unique
            or (
                features["title_similarity"] >= 0.97
                and bool(features["author_overlap"] or features["venue_match"])
            )
        )
    )
    status = "matched" if accepted else ("ambiguous" if margin < 0.03 else "unresolved")
    return (
        top if accepted else None,
        {
            "status": status,
            "reason": "strict_joint_match" if accepted else "below_target_match_gate",
            "score": round(top_score, 6),
            "margin": round(margin, 6),
            **features,
        },
    )


def _match_features(paper: dict[str, Any], work: dict[str, Any]) -> dict[str, Any]:
    title_similarity = SequenceMatcher(
        None,
        _normalize_title(paper.get("title")),
        _normalize_title(work.get("display_name")),
        autojunk=False,
    ).ratio()
    paper_year = _integer_or_none(paper.get("year"))
    work_year = _integer_or_none(work.get("publication_year"))
    paper_authors = {_normalize_title(value) for value in paper.get("authors") or () if value}
    work_authors = _openalex_authors(work)
    overlap = _name_overlap(paper_authors, work_authors)
    paper_venue = _normalize_title(paper.get("venue"))
    work_venue = _normalize_title(
        (((work.get("primary_location") or {}).get("source") or {}).get("display_name"))
    )
    return {
        "title_similarity": round(title_similarity, 6),
        "year_match": bool(paper_year and work_year and paper_year == work_year),
        "author_overlap": round(overlap, 6),
        "venue_match": bool(paper_venue and work_venue and paper_venue == work_venue),
    }


def _source_audit(
    source: dict[str, Any],
    *,
    status: str,
    reason: str,
    work: dict[str, Any] | None = None,
    **features: Any,
) -> dict[str, Any]:
    return {
        "source_paper_id": source["node_id"],
        "source_title": source["title"],
        "source_year": source.get("year"),
        "status": status,
        "reason": reason,
        "openalex_id": _openalex_short_id((work or {}).get("id")) if work else "",
        "openalex_title": (work or {}).get("display_name") or "",
        "openalex_year": (work or {}).get("publication_year"),
        "referenced_works_count": len((work or {}).get("referenced_works") or []),
        **features,
    }


def _openalex_authors(work: dict[str, Any]) -> set[str]:
    result = set()
    for authorship in work.get("authorships") or []:
        author = authorship.get("author") or {}
        name = _normalize_title(author.get("display_name"))
        if name:
            result.add(name)
    return result


def _name_overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    matches = 0
    remaining = set(right)
    for first in left:
        matched = next(
            (
                second
                for second in remaining
                if first == second
                or (len(first) >= 2 and len(second) >= 2 and (first in second or second in first))
            ),
            None,
        )
        if matched is not None:
            matches += 1
            remaining.remove(matched)
    return matches / max(1, min(len(left), len(right)))


def _openalex_short_id(value: Any) -> str:
    text = str(value or "").strip().rstrip("/")
    return text.rsplit("/", 1)[-1] if text else ""


def _integer_or_none(value: Any) -> int | None:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _chunks(values: list[str], size: int) -> Iterable[list[str]]:
    for index in range(0, len(values), size):
        yield values[index : index + size]
