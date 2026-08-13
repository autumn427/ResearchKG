from __future__ import annotations

import hashlib
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Callable

from schema_versions import PAPER_INPUT_SCHEMA_VERSION


BASE_URL = "https://zszwx.cn"
API_URL = f"{BASE_URL}/zszwx/literatureInfoList/search"
ROBOTS_URL = f"{BASE_URL}/robots.txt"
DEFAULT_USER_AGENT = "ResearchKGAcademicCrawler/0.1 (public-metadata research crawler)"


@dataclass(frozen=True)
class CrawlConfig:
    output: Path
    max_records: int = 100
    page_size: int = 10
    delay_seconds: float = 1.5
    timeout_seconds: float = 30.0
    max_retries: int = 3
    query: str = ""
    start_year: str = ""
    end_year: str = ""
    user_agent: str = DEFAULT_USER_AGENT
    resume: bool = True

    def validate(self) -> None:
        if self.max_records < 1:
            raise ValueError("max_records must be at least 1")
        if not 1 <= self.page_size <= 50:
            raise ValueError("page_size must be between 1 and 50")
        if self.delay_seconds < 1.0:
            raise ValueError("delay_seconds must be at least 1.0")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.max_retries < 0:
            raise ValueError("max_retries cannot be negative")


def crawl_zszwx(
    config: CrawlConfig,
    *,
    opener: Callable[[urllib.request.Request, float], bytes] | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Incrementally collect public metadata from the ZSZWX search endpoint.

    The crawler intentionally does not log in, solve challenges, download PDFs,
    or call the site's click-count endpoint. Output records follow ResearchKG's
    paper-input schema and retain source fields under ``raw``.
    """
    config.validate()
    request_bytes = opener or _open_request
    robots = inspect_robots(config.user_agent, opener=request_bytes)

    output = config.output
    output.parent.mkdir(parents=True, exist_ok=True)
    state_path = output.with_suffix(output.suffix + ".state.json")
    seen_ids = _read_existing_ids(output) if config.resume else set()
    state = _read_state(state_path) if config.resume else {}
    state_page_size = state.get("page_size")
    if state_page_size is not None and int(state_page_size) != config.page_size:
        raise ValueError(
            f"checkpoint page_size={state_page_size} does not match requested page_size={config.page_size}; "
            "resume with the original page size or use a new output file"
        )
    page = max(1, int(state.get("next_page", 1)))
    added = 0
    fetched_rows = 0
    total_available: int | None = None
    started_at = datetime.now(timezone.utc).isoformat()

    mode = "a" if config.resume and output.exists() else "w"
    with output.open(mode, encoding="utf-8") as handle:
        while added < config.max_records:
            requested = min(config.page_size, config.max_records - added)
            payload = _search_payload(config, page=page, page_size=requested)
            response = _post_json_with_retry(
                API_URL,
                payload,
                user_agent=config.user_agent,
                timeout=config.timeout_seconds,
                max_retries=config.max_retries,
                opener=request_bytes,
                sleep=sleep,
            )
            if response.get("code") != 200:
                raise RuntimeError(f"ZSZWX API error: {response.get('code')} {response.get('msg', '')}")
            data = response.get("data") or {}
            rows = data.get("rows") or []
            total_available = int(data.get("total") or 0)
            if not rows:
                break

            for row in rows:
                fetched_rows += 1
                record = normalize_zszwx_row(row)
                if record["paper_id"] in seen_ids:
                    continue
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
                handle.flush()
                seen_ids.add(record["paper_id"])
                added += 1
                if added >= config.max_records:
                    break

            page += 1
            _write_state(
                state_path,
                {
                    "source": "zszwx",
                    "endpoint": API_URL,
                    "next_page": page,
                    "page_size": config.page_size,
                    "records_in_output": len(seen_ids),
                    "last_total_available": total_available,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "query": config.query,
                    "start_year": config.start_year,
                    "end_year": config.end_year,
                },
            )
            if page * config.page_size > (total_available or 0) + config.page_size:
                break
            if added < config.max_records:
                sleep(config.delay_seconds)

    summary = {
        "source": "zszwx",
        "output": str(output),
        "added": added,
        "fetched_rows": fetched_rows,
        "records_in_output": len(seen_ids),
        "total_available": total_available,
        "next_page": page,
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "robots": robots,
    }
    _write_state(output.with_suffix(output.suffix + ".summary.json"), summary)
    return summary


def normalize_zszwx_row(row: dict[str, Any]) -> dict[str, Any]:
    reference_number = _clean(row.get("referenceNumber")) or str(row.get("id") or "")
    if not reference_number:
        raise ValueError("ZSZWX row has neither referenceNumber nor id")
    title = _clean(row.get("title"))
    if not title:
        raise ValueError(f"ZSZWX row {reference_number} has no title")

    authors: list[str] = []
    institutions: list[str] = []
    source_authors: list[dict[str, str]] = []
    for author in row.get("authorList") or []:
        if not isinstance(author, dict):
            continue
        name = _clean(author.get("name"))
        organization = author.get("organization") or {}
        institution = _clean(organization.get("name")) if isinstance(organization, dict) else ""
        if name and name not in authors:
            authors.append(name)
        if institution and institution not in institutions:
            institutions.append(institution)
        source_authors.append(
            {
                "name": name,
                "code": _clean(author.get("code")),
                "institution": institution,
                "institution_code": _clean(organization.get("code")) if isinstance(organization, dict) else "",
            }
        )

    origin_info = _clean(row.get("originInfo"))
    keywords = _names(row.get("subjectTitleList")) + _names(row.get("cnList"))
    keywords = list(dict.fromkeys(keywords))
    venue_match = re.search(r"《([^》]+)》", origin_info)
    venue = venue_match.group(1).strip() if venue_match else _clean(row.get("journalName")).strip("《》 ")
    year = _extract_year(origin_info, _clean(row.get("period")))
    detail_url = f"{BASE_URL}/mainDetails?{urllib.parse.urlencode({'id': row.get('id', ''), 'referenceNumber': reference_number})}"
    dedup_text = "|".join([title.casefold(), str(year or ""), ";".join(authors)]).encode("utf-8")

    return {
        "schema_version": PAPER_INPUT_SCHEMA_VERSION,
        "paper_id": f"zszwx:{reference_number}",
        "title": title,
        "abstract": _clean(row.get("mainContent")),
        "year": year,
        "authors": authors,
        "institutions": institutions,
        "venue": venue,
        "keywords": keywords,
        "references": [],
        "full_text": "",
        "raw": {
            "source": "zszwx",
            "source_id": row.get("id"),
            "reference_number": reference_number,
            "detail_url": detail_url,
            "origin_info": origin_info,
            "reprint_journal": _clean(row.get("journalName")),
            "reprint_period": _clean(row.get("period")),
            "authors": source_authors,
            "statistics": row.get("statistics") or {},
            "awards": row.get("awardsList") or [],
            "is_reprint": row.get("isReprint"),
            "dedup_key": hashlib.sha256(dedup_text).hexdigest(),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        },
    }


def inspect_robots(
    user_agent: str = DEFAULT_USER_AGENT,
    *,
    opener: Callable[[urllib.request.Request, float], bytes] | None = None,
) -> dict[str, Any]:
    request_bytes = opener or _open_request
    request = urllib.request.Request(ROBOTS_URL, headers={"User-Agent": user_agent})
    try:
        body = request_bytes(request, 20.0).decode("utf-8", errors="replace")
    except (OSError, urllib.error.URLError) as exc:
        return {"url": ROBOTS_URL, "status": "unavailable", "detail": str(exc)}
    has_directives = bool(re.search(r"(?im)^\s*(user-agent|allow|disallow|crawl-delay)\s*:", body))
    if not has_directives:
        return {
            "url": ROBOTS_URL,
            "status": "no_standard_directives",
            "detail": "The URL returned the site application rather than a standard robots policy.",
        }
    disallow_api = _robots_disallows(body, "/zszwx/literatureInfoList/search", user_agent)
    if disallow_api:
        raise PermissionError("robots.txt disallows the ZSZWX literature search endpoint")
    return {"url": ROBOTS_URL, "status": "allowed"}


def _search_payload(config: CrawlConfig, *, page: int, page_size: int) -> dict[str, Any]:
    return {
        "page": page,
        "pageSize": page_size,
        "sortName": "PUB_YEAR",
        "sort": "desc",
        "searchMap": {
            "lv1dcList": [],
            "lv2dcList": [],
            "easySearch": config.query,
            "search": "",
            "startTime": config.start_year,
            "endTime": config.end_year,
            "rnList": [],
            "tagContentList": [],
        },
    }


def _post_json_with_retry(
    url: str,
    payload: dict[str, Any],
    *,
    user_agent: str,
    timeout: float,
    max_retries: int,
    opener: Callable[[urllib.request.Request, float], bytes],
    sleep: Callable[[float], None],
) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": user_agent},
        method="POST",
    )
    for attempt in range(max_retries + 1):
        try:
            return json.loads(opener(request, timeout).decode("utf-8"))
        except urllib.error.HTTPError as exc:
            # This SPA-backed endpoint occasionally returns a transient CDN 404
            # for otherwise valid deep result pages. Retry it alongside normal
            # throttling/time-out and server errors; a persistent 404 still
            # fails after the configured retry budget.
            retryable = exc.code in {404, 408, 425, 429} or 500 <= exc.code < 600
            if not retryable or attempt >= max_retries:
                raise
            sleep(_retry_delay(exc.headers.get("Retry-After"), attempt))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            if attempt >= max_retries:
                raise
            sleep(min(30.0, 2.0**attempt))
    raise RuntimeError("unreachable retry state")


def _open_request(request: urllib.request.Request, timeout: float) -> bytes:
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def _retry_delay(value: str | None, attempt: int) -> float:
    if value:
        try:
            return min(120.0, max(1.0, float(value)))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value)
                return min(120.0, max(1.0, retry_at.timestamp() - time.time()))
            except (TypeError, ValueError, OverflowError):
                pass
    return min(30.0, 2.0**attempt)


def _extract_year(*values: str) -> int | None:
    for value in values:
        match = re.search(r"(?<!\d)((?:19|20)\d{2})(?!\d)", value or "")
        if match:
            return int(match.group(1))
    return None


def _names(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    names = []
    for item in value:
        name = _clean(item.get("name")) if isinstance(item, dict) else _clean(item)
        if name:
            names.append(name)
    return names


def _clean(value: Any) -> str:
    text = " ".join(str(value or "").split())
    return _repair_mojibake(text)


def _repair_mojibake(text: str) -> str:
    """Repair UTF-8 bytes accidentally decoded as Latin-1, conservatively."""
    if not text:
        return text
    original_cjk = sum("\u3400" <= char <= "\u9fff" for char in text)
    best = text
    best_cjk = original_cjk
    for encoding in ("latin-1", "cp1252"):
        try:
            candidate = text.encode(encoding).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        candidate_cjk = sum("\u3400" <= char <= "\u9fff" for char in candidate)
        if candidate_cjk > best_cjk:
            best = candidate
            best_cjk = candidate_cjk
    return best


def _read_existing_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    ids: set[str] = set()
    with path.open("r", encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                paper_id = json.loads(line).get("paper_id")
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSONL in {path}:{line_no}") from exc
            if paper_id:
                ids.add(str(paper_id))
    return ids


def _read_state(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _write_state(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _robots_disallows(body: str, path: str, user_agent: str) -> bool:
    active = False
    best_rule: tuple[int, bool] | None = None
    agent_token = user_agent.split("/", 1)[0].casefold()
    for raw_line in body.splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        field, value = (part.strip() for part in line.split(":", 1))
        field = field.casefold()
        if field == "user-agent":
            candidate = value.casefold()
            active = candidate == "*" or candidate in agent_token
        elif active and field in {"allow", "disallow"} and value:
            if path.startswith(value):
                rule = (len(value), field == "disallow")
                if best_rule is None or rule[0] >= best_rule[0]:
                    best_rule = rule
    return bool(best_rule and best_rule[1])
