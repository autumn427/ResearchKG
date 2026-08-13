from __future__ import annotations

import hashlib
import json
import os
import re
import signal
import sqlite3
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Callable, Iterable

from entity_graph import _edge_id, _stable_id
from fileio import iter_jsonl, normalize_space, write_json
from neo4j_http import Neo4jHTTPClient
from zszwx_crawler import (
    BASE_URL,
    DEFAULT_USER_AGENT,
    _post_json_with_retry,
    inspect_robots,
)


REFERENCE_ENDPOINT = f"{BASE_URL}/zszwx/detail/reference"
REFERENCE_SCHEMA_VERSION = "researchkg.zszwx_reference_record.v1"
PROVENANCE_VERSION = "zszwx_detail_reference_v1"
CITATION_RESOLVER_VERSION = "researchkg.citation_resolver.v2"


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _column_exists(
    connection: sqlite3.Connection, table_name: str, column_name: str
) -> bool:
    return any(
        str(row[1]) == column_name
        for row in connection.execute(f"PRAGMA table_info({table_name})")
    )


@dataclass(frozen=True)
class CitationCrawlConfig:
    papers: Path
    output: Path
    max_papers: int = 100
    page_size: int = 10
    delay_seconds: float = 1.2
    timeout_seconds: float = 30.0
    max_retries: int = 3
    failure_cooldown_seconds: float = 21600.0
    user_agent: str = DEFAULT_USER_AGENT
    resume: bool = True

    def validate(self) -> None:
        if not self.papers.is_file():
            raise FileNotFoundError(f"Paper JSONL not found: {self.papers}")
        if self.max_papers < 1:
            raise ValueError("max_papers must be at least 1")
        if not 1 <= self.page_size <= 40:
            raise ValueError("page_size must be between 1 and 40")
        if self.delay_seconds < 1.0:
            raise ValueError("delay_seconds must be at least 1.0")
        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if self.max_retries < 0:
            raise ValueError("max_retries cannot be negative")
        if self.failure_cooldown_seconds < 0:
            raise ValueError("failure_cooldown_seconds cannot be negative")


def crawl_zszwx_references(
    config: CitationCrawlConfig,
    *,
    opener: Callable[[Any, float], bytes] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    stop_requested: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Collect references under a lock and finish the current durable append on stop."""
    config.validate()
    config.output.parent.mkdir(parents=True, exist_ok=True)
    lock_path = config.output.with_suffix(config.output.suffix + ".lock")
    local_stop_requested = False
    previous_signal_handlers: dict[int, Any] = {}

    def request_stop(_signum: int, _frame: Any) -> None:
        nonlocal local_stop_requested
        local_stop_requested = True

    def should_stop() -> bool:
        return local_stop_requested or bool(
            stop_requested is not None and stop_requested()
        )

    with lock_path.open("a+b") as lock_handle:
        if os.name == "posix":
            import fcntl

            try:
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError(
                    f"Another citation crawler holds the output lock: {lock_path}"
                ) from exc
        if os.name == "posix" and threading.current_thread() is threading.main_thread():
            for stop_signal in (signal.SIGTERM, signal.SIGINT):
                previous_signal_handlers[stop_signal] = signal.getsignal(stop_signal)
                signal.signal(stop_signal, request_stop)
        try:
            return _crawl_zszwx_references_unlocked(
                config,
                opener=opener,
                sleep=sleep,
                stop_requested=should_stop,
            )
        finally:
            if os.name == "posix":
                fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
            for stop_signal, previous_handler in previous_signal_handlers.items():
                signal.signal(stop_signal, previous_handler)


def _crawl_zszwx_references_unlocked(
    config: CitationCrawlConfig,
    *,
    opener: Callable[[Any, float], bytes] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    stop_requested: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Collect public reference-list metadata with bounded, resumable requests."""
    request_bytes = opener
    robots = inspect_robots(config.user_agent, opener=request_bytes)
    seen = _read_existing_source_ids(config.output) if config.resume else set()
    failures_path = config.output.with_suffix(config.output.suffix + ".failures.jsonl")
    recent_failures = (
        _read_latest_reference_failures(failures_path) if config.resume else {}
    )
    config.output.parent.mkdir(parents=True, exist_ok=True)
    mode = "a+b" if config.resume and config.output.exists() else "w+b"
    failure_mode = "a+b" if config.resume and failures_path.exists() else "w+b"
    added = 0
    failed_papers = 0
    cooldown_skipped_papers = 0
    requests = 0
    references = 0
    zero_reference_papers = 0
    stopped_early = False
    started_at = datetime.now(timezone.utc).isoformat()

    with config.output.open(mode) as handle, failures_path.open(failure_mode) as failure_handle:
        for paper in iter_jsonl(config.papers):
            if stop_requested is not None and stop_requested():
                stopped_early = True
                break
            paper_id = normalize_space(paper.get("paper_id"))
            if not paper_id or paper_id in seen:
                continue
            last_failure = recent_failures.get(paper_id)
            if (
                last_failure is not None
                and config.failure_cooldown_seconds > 0
                and (datetime.now(timezone.utc) - last_failure).total_seconds()
                < config.failure_cooldown_seconds
            ):
                cooldown_skipped_papers += 1
                continue
            if added >= config.max_papers:
                break
            raw = paper.get("raw") if isinstance(paper.get("raw"), dict) else {}
            source_id = raw.get("source_id")
            title = normalize_space(paper.get("title"))
            if source_id in (None, "") or not title:
                continue

            page = 1
            page_rows: list[str] = []
            reported_count = 0
            paper_failure: dict[str, Any] | None = None
            paper_interrupted = False
            while True:
                if stop_requested is not None and stop_requested():
                    stopped_early = True
                    paper_interrupted = True
                    break
                payload = {
                    "id": source_id,
                    "title": title,
                    "page": page,
                    "pageRow": config.page_size,
                }
                for application_attempt in range(config.max_retries + 1):
                    if stop_requested is not None and stop_requested():
                        stopped_early = True
                        paper_interrupted = True
                        break
                    response = _post_json_with_retry(
                        REFERENCE_ENDPOINT,
                        payload,
                        user_agent=config.user_agent,
                        timeout=config.timeout_seconds,
                        max_retries=config.max_retries,
                        opener=request_bytes or _default_open,
                        sleep=sleep,
                    )
                    requests += 1
                    if response.get("code") == 200:
                        break
                    retryable = response.get("code") in {408, 425, 429, 500, 501, 502, 503, 504}
                    if not retryable or application_attempt >= config.max_retries:
                        break
                    sleep(max(config.delay_seconds, min(30.0, 2.0**application_attempt)))
                if paper_interrupted:
                    break
                if response.get("code") != 200:
                    failed_at = datetime.now(timezone.utc)
                    paper_failure = {
                        "schema_version": REFERENCE_SCHEMA_VERSION,
                        "source": "zszwx",
                        "source_paper_id": paper_id,
                        "source_reference_number": normalize_space(raw.get("reference_number")),
                        "source_id": source_id,
                        "source_title": title,
                        "source_year": paper.get("year"),
                        "failed_page": page,
                        "response_code": response.get("code"),
                        "response_message": normalize_space(response.get("msg")),
                        "endpoint": REFERENCE_ENDPOINT,
                        "failed_at": failed_at.isoformat(),
                    }
                    _append_verified_jsonl_record(
                        failure_handle, failures_path, paper_failure
                    )
                    recent_failures[paper_id] = failed_at
                    failed_papers += 1
                    break
                data = response.get("data") or {}
                rows = [normalize_space(row) for row in (data.get("pageList") or [])]
                rows = [row for row in rows if row]
                page_rows.extend(rows)
                reported_count = int(data.get("count") or len(page_rows))
                if not rows or len(page_rows) >= reported_count:
                    break
                page += 1
                sleep(config.delay_seconds)

            if paper_interrupted:
                break
            if paper_failure is not None:
                continue

            record = {
                "schema_version": REFERENCE_SCHEMA_VERSION,
                "source_paper_id": paper_id,
                "source_reference_number": normalize_space(raw.get("reference_number")),
                "source_id": source_id,
                "source_title": title,
                "source_year": paper.get("year"),
                "references": page_rows,
                "reported_count": reported_count,
                "pages_fetched": page,
                "endpoint": REFERENCE_ENDPOINT,
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
            }
            _append_verified_jsonl_record(handle, config.output, record)
            seen.add(paper_id)
            added += 1
            references += len(page_rows)
            zero_reference_papers += int(not page_rows)
            if added < config.max_papers:
                sleep(config.delay_seconds)

    references_in_output, zero_reference_papers_in_output = _reference_output_totals(config.output)
    summary = {
        "schema_version": REFERENCE_SCHEMA_VERSION,
        "source": "zszwx",
        "endpoint": REFERENCE_ENDPOINT,
        "output": str(config.output),
        "added_papers": added,
        "failed_papers": failed_papers,
        "cooldown_skipped_papers": cooldown_skipped_papers,
        "failures_output": str(failures_path),
        "papers_in_output": len(seen),
        "requests": requests,
        "added_references": references,
        "references_in_output": references_in_output,
        "zero_reference_papers_added": zero_reference_papers,
        "zero_reference_papers_in_output": zero_reference_papers_in_output,
        "stopped_early": stopped_early,
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "robots": robots,
    }
    write_json(config.output.with_suffix(config.output.suffix + ".summary.json"), summary)
    return summary


def _append_verified_jsonl_record(
    handle: Any,
    output_path: str | Path,
    record: dict[str, Any],
    *,
    max_attempts: int = 3,
) -> None:
    """Append one record and verify the exact persisted bytes before returning."""
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")
    path = Path(output_path)
    encoded = (json.dumps(record, ensure_ascii=False) + "\n").encode("utf-8")
    last_error = ""
    for _ in range(max_attempts):
        handle.seek(0, os.SEEK_END)
        offset = handle.tell()
        written = handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
        with path.open("rb") as verification_handle:
            verification_handle.seek(offset)
            persisted = verification_handle.read(len(encoded))
        if written == len(encoded) and persisted == encoded:
            return
        last_error = (
            f"written={written}/{len(encoded)}, persisted_sha256="
            f"{hashlib.sha256(persisted).hexdigest()}"
        )
        handle.seek(offset)
        handle.truncate()
        handle.flush()
        os.fsync(handle.fileno())
    raise OSError(
        f"JSONL append verification failed after {max_attempts} attempts: {last_error}"
    )


def enrich_citations(
    db_path: str | Path,
    references_path: str | Path,
    *,
    apply: bool = False,
    only_new: bool = False,
) -> dict[str, Any]:
    """Resolve paper citations and retain titled unresolved works as provisional graph nodes."""
    db_path = Path(db_path).resolve()
    references_path = Path(references_path).resolve()
    if not db_path.is_file():
        raise FileNotFoundError(f"Graph database not found: {db_path}")
    if not references_path.is_file():
        raise FileNotFoundError(f"Reference JSONL not found: {references_path}")
    connection = sqlite3.connect(db_path if apply else f"file:{db_path.as_posix()}?mode=ro", uri=not apply)
    connection.row_factory = sqlite3.Row
    if apply:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 30000")
        _ensure_citation_tables(connection)

    papers, title_index, prefix_index, trigram_index = _paper_indexes(connection)
    existing_records = (
        {
            str(row["source_paper_id"]): (
                str(row["record_sha256"]),
                str(row["resolver_version"]),
            )
            for row in connection.execute(
                "SELECT source_paper_id, record_sha256, resolver_version "
                "FROM citation_source_records"
            )
        }
        if only_new
        and _table_exists(connection, "citation_source_records")
        and _column_exists(connection, "citation_source_records", "resolver_version")
        else {}
    )
    summary: dict[str, Any] = {
        "schema_version": "researchkg.citation_enrichment.v1",
        "applied": apply,
        "records": 0,
        "input_records": 0,
        "skipped_unchanged_records": 0,
        "policy_stale_records": 0,
        "only_new": only_new,
        "resolver_version": CITATION_RESOLVER_VERSION,
        "processed_source_paper_ids": [],
        "references": 0,
        "resolved_references": 0,
        "resolved_edges": 0,
        "unresolved_references": 0,
        "ambiguous_references": 0,
        "chronology_conflicts": 0,
        "self_references": 0,
        "missing_source_papers": 0,
        "provenance_version": PROVENANCE_VERSION,
        "resolved_examples": [],
        "joint_examples": [],
        "resolution_methods": {},
        "provisional_reference_nodes": 0,
        "provisional_reference_edges": 0,
        "provisional_skipped_no_title": 0,
    }
    provisional_node_ids: set[str] = set()
    if apply:
        connection.execute("BEGIN IMMEDIATE")
    try:
        for record in iter_jsonl(references_path):
            summary["input_records"] += 1
            source_id = normalize_space(record.get("source_paper_id"))
            source = papers.get(source_id)
            if source is None:
                summary["missing_source_papers"] += 1
                continue
            record_sha256 = _record_sha256(record)
            if only_new:
                existing = existing_records.get(source_id)
                if existing == (record_sha256, CITATION_RESOLVER_VERSION):
                    summary["skipped_unchanged_records"] += 1
                    continue
                if existing is not None and existing[0] == record_sha256:
                    summary["policy_stale_records"] += 1
            summary["processed_source_paper_ids"].append(source_id)
            references = [normalize_space(row) for row in record.get("references", [])]
            references = [row for row in references if row]
            summary["records"] += 1
            summary["references"] += len(references)
            audit_rows, resolved = _resolve_record(
                source,
                references,
                title_index=title_index,
                prefix_index=prefix_index,
                trigram_index=trigram_index,
            )
            provisional = _provisional_references(audit_rows)
            provisional_node_ids.update(provisional)
            summary["provisional_reference_edges"] += len(provisional)
            summary["provisional_skipped_no_title"] += sum(
                row["status"] in {"unresolved", "ambiguous"}
                for row in audit_rows
            ) - sum(len(item["matches"]) for item in provisional.values())
            for row in audit_rows:
                status = row["status"]
                if status == "resolved":
                    summary["resolved_references"] += 1
                    method = row["match_method"]
                    summary["resolution_methods"][method] = (
                        summary["resolution_methods"].get(method, 0) + 1
                    )
                    if method.startswith("joint_") and len(summary["joint_examples"]) < 10:
                        summary["joint_examples"].append(
                            {
                                "source_paper_id": source_id,
                                "source_title": source["title"],
                                "source_year": source["year"],
                                "target_paper_id": row["target_paper_id"],
                                "target_title": row["target_title"],
                                "match_method": method,
                                "confidence": row["confidence"],
                                "raw_reference": row["raw_reference"],
                            }
                        )
                elif status == "unresolved":
                    summary["unresolved_references"] += 1
                elif status == "ambiguous":
                    summary["ambiguous_references"] += 1
                elif status == "chronology_conflict":
                    summary["chronology_conflicts"] += 1
                elif status == "self_reference":
                    summary["self_references"] += 1
            summary["resolved_edges"] += len(resolved)
            if len(summary["resolved_examples"]) < 10:
                for target_id, matches in resolved.items():
                    target = papers[target_id]
                    summary["resolved_examples"].append(
                        {
                            "source_paper_id": source_id,
                            "source_title": source["title"],
                            "source_year": source["year"],
                            "target_paper_id": target_id,
                            "target_title": target["title"],
                            "target_year": target["year"],
                            "match_method": matches[0]["match_method"],
                            "raw_reference": matches[0]["raw_reference"],
                        }
                    )
                    if len(summary["resolved_examples"]) >= 10:
                        break
            if apply:
                _replace_source_citations(
                    connection, record, audit_rows, resolved, provisional
                )
        summary["provisional_reference_nodes"] = len(provisional_node_ids)
        if apply:
            connection.commit()
    except Exception:
        if apply:
            connection.rollback()
        raise
    finally:
        connection.close()
    return summary


def sync_citations_to_neo4j(
    db_path: str | Path,
    client: Neo4jHTTPClient,
    *,
    batch_size: int = 200,
    apply: bool = False,
    source_paper_ids: Iterable[str] | None = None,
) -> dict[str, Any]:
    if batch_size < 1 or batch_size > 1000:
        raise ValueError("batch_size must be between 1 and 1000")
    connection = sqlite3.connect(f"file:{Path(db_path).resolve().as_posix()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    table_exists = connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='citation_source_records'"
    ).fetchone()
    if table_exists is None:
        connection.close()
        raise RuntimeError("Citation enrichment tables do not exist; apply enrichment first")
    all_source_ids = [
        row["source_paper_id"]
        for row in connection.execute(
            "SELECT source_paper_id FROM citation_source_records ORDER BY source_paper_id"
        )
    ]
    incremental = source_paper_ids is not None
    if incremental:
        requested = {
            normalize_space(value) for value in (source_paper_ids or ()) if normalize_space(value)
        }
        unknown = sorted(requested - set(all_source_ids))
        if unknown:
            connection.close()
            raise ValueError(
                f"Source paper IDs are not imported citation sources: {unknown[:10]}"
            )
        source_ids = sorted(requested)
    else:
        source_ids = all_source_ids
    all_edge_rows = [
        dict(row)
        for row in connection.execute(
            """
            SELECT edge_id, source_id, target_id, confidence, evidence_json, properties_json
            FROM edges
            WHERE relation_type='CITES'
              AND json_extract(evidence_json, '$.provenance')=?
            ORDER BY source_id, target_id
            """,
            (PROVENANCE_VERSION,),
        )
    ]
    all_provisional_node_rows = [
        dict(row)
        for row in connection.execute(
            """
            SELECT DISTINCT node.node_id,node.label,node.title,node.year,node.source,
                            node.properties_json
            FROM nodes AS node
            JOIN edges AS edge ON edge.target_id=node.node_id
            WHERE node.node_type='referenced_work'
              AND node.source='zszwx_reference'
              AND edge.relation_type='REFERENCES_WORK'
              AND json_extract(edge.evidence_json, '$.provenance')=?
            ORDER BY node.node_id
            """,
            (PROVENANCE_VERSION,),
        )
    ]
    all_provisional_edge_rows = [
        dict(row)
        for row in connection.execute(
            """
            SELECT edge_id,source_id,target_id,confidence,evidence_json,properties_json
            FROM edges
            WHERE relation_type='REFERENCES_WORK'
              AND json_extract(evidence_json, '$.provenance')=?
            ORDER BY source_id,target_id
            """,
            (PROVENANCE_VERSION,),
        )
    ]
    connection.close()
    if incremental:
        selected_sources = set(source_ids)
        edge_rows = [row for row in all_edge_rows if row["source_id"] in selected_sources]
        provisional_edge_rows = [
            row for row in all_provisional_edge_rows if row["source_id"] in selected_sources
        ]
        selected_targets = {row["target_id"] for row in provisional_edge_rows}
        provisional_node_rows = [
            row for row in all_provisional_node_rows if row["node_id"] in selected_targets
        ]
    else:
        edge_rows = all_edge_rows
        provisional_node_rows = all_provisional_node_rows
        provisional_edge_rows = all_provisional_edge_rows
    report = {
        "schema_version": "researchkg.citation_neo4j_sync.v3",
        "applied": apply,
        "sync_mode": "incremental" if incremental else "full",
        "source_papers": len(source_ids),
        "sqlite_source_papers_total": len(all_source_ids),
        "selected_edges": len(edge_rows),
        "selected_provisional_nodes": len(provisional_node_rows),
        "selected_provisional_edges": len(provisional_edge_rows),
        "sqlite_edges": len(all_edge_rows),
        "sqlite_provisional_nodes": len(all_provisional_node_rows),
        "sqlite_provisional_edges": len(all_provisional_edge_rows),
        "batches": 0,
        "neo4j_edges": None,
        "neo4j_provisional_nodes": None,
        "neo4j_provisional_edges": None,
        "provisional_node_upsert_skipped": False,
        "provenance_version": PROVENANCE_VERSION,
    }
    if not apply:
        return report

    edges_by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in edge_rows:
        edges_by_source[row["source_id"]].append(row)
    provisional_edges_by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in provisional_edge_rows:
        provisional_edges_by_source[row["source_id"]].append(row)
    node_statement = """
    UNWIND $rows AS row
    MERGE (node:Entity {node_id: row.node_id})
    SET node:ReferencedWork,
        node.label = row.label,
        node.node_type = 'referenced_work',
        node.title = row.title,
        node.year = row.year,
        node.source = row.source,
        node.properties_json = row.properties_json
    RETURN count(node) AS merged
    """
    existing_provisional_nodes = client.rows(
        "MATCH (node:Entity:ReferencedWork) WHERE node.source='zszwx_reference' "
        "RETURN count(node) AS count"
    )
    existing_provisional_node_count = int(
        existing_provisional_nodes[0]["count"] if existing_provisional_nodes else 0
    )
    if not incremental and existing_provisional_node_count >= len(provisional_node_rows):
        # A prior HTTP request may time out after Neo4j commits. Relationship
        # count verification below still fails closed if any required target is
        # actually missing. A larger Neo4j count is expected after reattachment;
        # the orphan cleanup below removes superseded placeholders.
        report["provisional_node_upsert_skipped"] = True
    else:
        for start in range(0, len(provisional_node_rows), batch_size):
            client.query(
                node_statement,
                {"rows": provisional_node_rows[start : start + batch_size]},
            )
    statement = """
    UNWIND $source_ids AS source_id
    MATCH (source:Entity {node_id: source_id})
    OPTIONAL MATCH (source)-[old]->()
    WHERE type(old) IN ['CITES', 'REFERENCES_WORK'] AND old.provenance = $provenance
    WITH collect(old) AS old_relations
    FOREACH (relationship IN old_relations | DELETE relationship)
    WITH size(old_relations) AS deleted
    CALL {
      UNWIND $rows AS row
      MATCH (source:Entity {node_id: row.source_id})
      MATCH (target:Entity {node_id: row.target_id})
      MERGE (source)-[relationship:CITES {edge_id: row.edge_id}]->(target)
      SET relationship.confidence = row.confidence,
          relationship.evidence_json = row.evidence_json,
          relationship.properties_json = row.properties_json,
          relationship.provenance = $provenance
      RETURN count(relationship) AS merged
    }
    RETURN deleted, merged
    """
    provisional_statement = """
    UNWIND $rows AS row
    MATCH (source:Entity {node_id: row.source_id})
    MATCH (target:Entity:ReferencedWork {node_id: row.target_id})
    MERGE (source)-[relationship:REFERENCES_WORK {edge_id: row.edge_id}]->(target)
    SET relationship.confidence = row.confidence,
        relationship.evidence_json = row.evidence_json,
        relationship.properties_json = row.properties_json,
        relationship.provenance = $provenance
    RETURN count(relationship) AS merged
    """
    for start in range(0, len(source_ids), batch_size):
        batch_sources = source_ids[start : start + batch_size]
        batch_rows = [row for source_id in batch_sources for row in edges_by_source[source_id]]
        client.query(
            statement,
            {
                "source_ids": batch_sources,
                "rows": batch_rows,
                "provenance": PROVENANCE_VERSION,
            },
        )
        batch_provisional_rows = [
            row
            for source_id in batch_sources
            for row in provisional_edges_by_source[source_id]
        ]
        if batch_provisional_rows:
            client.query(
                provisional_statement,
                {"rows": batch_provisional_rows, "provenance": PROVENANCE_VERSION},
            )
        report["batches"] += 1
    client.query(
        """
        MATCH (node:Entity:ReferencedWork)
        WHERE node.source='zszwx_reference'
        OPTIONAL MATCH ()-[incoming:REFERENCES_WORK]->(node)
        WITH node,count(incoming) AS references
        WHERE references=0
        DETACH DELETE node
        RETURN count(node) AS deleted
        """
    )
    result = client.rows(
        "MATCH ()-[relationship:CITES]->() WHERE relationship.provenance=$provenance "
        "RETURN count(relationship) AS count",
        {"provenance": PROVENANCE_VERSION},
    )
    report["neo4j_edges"] = int(result[0]["count"] if result else 0)
    provisional_nodes_result = client.rows(
        "MATCH (node:Entity:ReferencedWork) WHERE node.source='zszwx_reference' "
        "RETURN count(node) AS count"
    )
    provisional_edges_result = client.rows(
        "MATCH ()-[relationship:REFERENCES_WORK]->() "
        "WHERE relationship.provenance=$provenance RETURN count(relationship) AS count",
        {"provenance": PROVENANCE_VERSION},
    )
    report["neo4j_provisional_nodes"] = int(
        provisional_nodes_result[0]["count"] if provisional_nodes_result else 0
    )
    report["neo4j_provisional_edges"] = int(
        provisional_edges_result[0]["count"] if provisional_edges_result else 0
    )
    if report["neo4j_edges"] != report["sqlite_edges"]:
        raise RuntimeError(
            f"Neo4j citation count {report['neo4j_edges']} does not match SQLite {report['sqlite_edges']}"
        )
    if report["neo4j_provisional_nodes"] != report["sqlite_provisional_nodes"]:
        raise RuntimeError(
            "Neo4j provisional reference node count "
            f"{report['neo4j_provisional_nodes']} does not match SQLite "
            f"{report['sqlite_provisional_nodes']}"
        )
    if report["neo4j_provisional_edges"] != report["sqlite_provisional_edges"]:
        raise RuntimeError(
            "Neo4j provisional reference edge count "
            f"{report['neo4j_provisional_edges']} does not match SQLite "
            f"{report['sqlite_provisional_edges']}"
        )
    return report


def _resolve_record(
    source: dict[str, Any],
    references: list[str],
    *,
    title_index: dict[str, list[dict[str, Any]]],
    prefix_index: dict[str, set[str]],
    trigram_index: dict[str, set[str]],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    audit_rows: list[dict[str, Any]] = []
    resolved: dict[str, list[dict[str, Any]]] = defaultdict(list)
    previous_reference_authors: set[str] = set()
    for ordinal, raw_reference in enumerate(references, start=1):
        parsed_reference = _parse_bibliographic_reference(raw_reference)
        inherited_author = False
        if parsed_reference["authors"]:
            previous_reference_authors = set(parsed_reference["authors"])
        elif _uses_repeated_author_marker(raw_reference) and previous_reference_authors:
            parsed_reference = {
                **parsed_reference,
                "authors": set(previous_reference_authors),
            }
            inherited_author = True
        else:
            previous_reference_authors = set()
        normalized_reference = _normalize_title(raw_reference)
        quoted = {_normalize_title(value) for value in _quoted_titles(raw_reference)}
        candidate_titles = set()
        for title in quoted:
            if title in title_index:
                candidate_titles.add(title)
        if len(normalized_reference) >= 6:
            for index in range(len(normalized_reference) - 5):
                candidate_titles.update(prefix_index.get(normalized_reference[index : index + 6], ()))
        candidate_titles = {
            title
            for title in candidate_titles
            if title and title in normalized_reference
        }
        maximal_titles = {
            title
            for title in candidate_titles
            if not any(title != other and title in other for other in candidate_titles)
        }
        if not maximal_titles:
            joint_match, joint_candidates = _joint_reference_match(
                raw_reference,
                title_index=title_index,
                trigram_index=trigram_index,
                parsed=parsed_reference,
                inherited_author=inherited_author,
            )
            if joint_match is not None:
                target, method, confidence = joint_match
                if target["node_id"] == source["node_id"]:
                    audit_rows.append(
                        _audit_row(
                            source, ordinal, raw_reference, "self_reference", target, method, 1, 0.0
                        )
                    )
                    continue
                if source.get("year") and target.get("year") and target["year"] > source["year"]:
                    audit_rows.append(
                        _audit_row(
                            source,
                            ordinal,
                            raw_reference,
                            "chronology_conflict",
                            target,
                            method,
                            1,
                            0.0,
                        )
                    )
                    continue
                row = _audit_row(
                    source, ordinal, raw_reference, "resolved", target, method, 1, confidence
                )
                audit_rows.append(row)
                resolved[target["node_id"]].append(
                    {
                        "reference_ordinal": ordinal,
                        "raw_reference": raw_reference,
                        "match_method": method,
                        "confidence": confidence,
                        "target_title": target["title"],
                    }
                )
                continue
            audit_rows.append(
                _audit_row(
                    source,
                    ordinal,
                    raw_reference,
                    "unresolved",
                    None,
                    "joint_candidate_rejected" if joint_candidates else "",
                    len(joint_candidates),
                    0.0,
                    candidates=joint_candidates,
                )
            )
            continue
        for normalized_title in sorted(maximal_titles, key=lambda value: (-len(value), value)):
            candidates = title_index[normalized_title]
            method = "exact_quoted_title" if normalized_title in quoted else "exact_title_in_reference"
            if len(candidates) != 1:
                audit_rows.append(
                    _audit_row(
                        source,
                        ordinal,
                        raw_reference,
                        "ambiguous",
                        None,
                        method,
                        len(candidates),
                        0.0,
                        candidates=candidates,
                    )
                )
                continue
            target = candidates[0]
            if target["node_id"] == source["node_id"]:
                audit_rows.append(
                    _audit_row(source, ordinal, raw_reference, "self_reference", target, method, 1, 0.0)
                )
                continue
            if source.get("year") and target.get("year") and target["year"] > source["year"]:
                audit_rows.append(
                    _audit_row(
                        source,
                        ordinal,
                        raw_reference,
                        "chronology_conflict",
                        target,
                        method,
                        1,
                        0.0,
                    )
                )
                continue
            confidence = 0.99 if method == "exact_quoted_title" else 0.97
            row = _audit_row(
                source, ordinal, raw_reference, "resolved", target, method, 1, confidence
            )
            audit_rows.append(row)
            resolved[target["node_id"]].append(
                {
                    "reference_ordinal": ordinal,
                    "raw_reference": raw_reference,
                    "match_method": method,
                    "confidence": confidence,
                    "target_title": target["title"],
                }
            )
    return audit_rows, dict(resolved)


def _audit_row(
    source: dict[str, Any],
    ordinal: int,
    raw_reference: str,
    status: str,
    target: dict[str, Any] | None,
    method: str,
    candidate_count: int,
    confidence: float,
    *,
    candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    target_id = target["node_id"] if target else ""
    digest = hashlib.sha256(
        f"{source['node_id']}\0{ordinal}\0{target_id}\0{status}".encode("utf-8")
    ).hexdigest()[:32]
    evidence = {
        "source_paper_id": source["node_id"],
        "reference_ordinal": ordinal,
        "raw_reference": raw_reference,
        "candidate_node_ids": [row["node_id"] for row in (candidates or [])],
    }
    return {
        "resolution_id": f"citation-resolution:{digest}",
        "source_paper_id": source["node_id"],
        "reference_ordinal": ordinal,
        "raw_reference": raw_reference,
        "normalized_reference": _normalize_title(raw_reference),
        "status": status,
        "target_paper_id": target_id or None,
        "target_title": target["title"] if target else "",
        "match_method": method,
        "confidence": confidence,
        "candidate_count": candidate_count,
        "evidence_json": json.dumps(evidence, ensure_ascii=False, sort_keys=True),
    }


def _reference_type(raw_reference: str) -> str:
    normalized = unicodedata.normalize("NFKC", raw_reference or "").upper()
    match = re.search(r"\[(EB/OL|DB/OL|J|M|N|D|C|R|A)\]", normalized)
    marker = match.group(1) if match else ""
    return {
        "J": "journal_article",
        "M": "book",
        "N": "newspaper",
        "D": "thesis",
        "C": "conference_paper",
        "R": "report",
        "A": "book_section",
        "EB/OL": "web_resource",
        "DB/OL": "web_resource",
    }.get(marker, "web_resource" if re.search(r"https?://|www\.", normalized) else "unknown")


def _provisional_references(
    audit_rows: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Create conservative, deduplicated placeholders without asserting paper identity."""
    provisional: dict[str, dict[str, Any]] = {}
    for row in audit_rows:
        if row["status"] not in {"unresolved", "ambiguous"}:
            continue
        raw_reference = str(row["raw_reference"] or "")
        parsed = _parse_bibliographic_reference(raw_reference)
        title = normalize_space(parsed["titles"][0]) if parsed["titles"] else ""
        normalized_title = _normalize_title(title)
        if len(normalized_title) < 4:
            continue
        year_values = re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", raw_reference)
        year = int(year_values[-1]) if year_values else None
        reference_type = _reference_type(raw_reference)
        identity_key = f"{normalized_title}\0{year or ''}\0{reference_type}"
        node_id = _stable_id("referenced_work", identity_key)
        item = provisional.setdefault(
            node_id,
            {
                "node_id": node_id,
                "label": title,
                "title": title,
                "year": year,
                "reference_type": reference_type,
                "normalized_title": normalized_title,
                "authors": sorted(parsed["authors"]),
                "matches": [],
            },
        )
        item["matches"].append(
            {
                "resolution_id": row["resolution_id"],
                "reference_ordinal": row["reference_ordinal"],
                "raw_reference": raw_reference,
                "audit_status": row["status"],
                "candidate_node_ids": json.loads(row["evidence_json"]).get(
                    "candidate_node_ids", []
                ),
            }
        )
    return provisional


def _replace_source_citations(
    connection: sqlite3.Connection,
    record: dict[str, Any],
    audit_rows: list[dict[str, Any]],
    resolved: dict[str, list[dict[str, Any]]],
    provisional: dict[str, dict[str, Any]],
) -> None:
    source_id = normalize_space(record.get("source_paper_id"))
    record_json = json.dumps(record, ensure_ascii=False, sort_keys=True)
    record_sha256 = _record_sha256(record)
    old_provisional_targets = [
        row[0]
        for row in connection.execute(
            """
            SELECT target_id FROM edges
            WHERE source_id=? AND relation_type='REFERENCES_WORK'
              AND json_extract(evidence_json, '$.provenance')=?
            """,
            (source_id, PROVENANCE_VERSION),
        )
    ]
    connection.execute(
        """
        DELETE FROM edges
        WHERE source_id=? AND relation_type='CITES'
          AND json_extract(evidence_json, '$.provenance')=?
        """,
        (source_id, PROVENANCE_VERSION),
    )
    connection.execute(
        """
        DELETE FROM edges
        WHERE source_id=? AND relation_type='REFERENCES_WORK'
          AND json_extract(evidence_json, '$.provenance')=?
        """,
        (source_id, PROVENANCE_VERSION),
    )
    connection.execute("DELETE FROM citation_resolution_audit WHERE source_paper_id=?", (source_id,))
    connection.execute(
        """
        INSERT OR REPLACE INTO citation_source_records (
          source_paper_id, endpoint, retrieved_at, reported_count,
          record_sha256, resolver_version, record_json, imported_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            source_id,
            normalize_space(record.get("endpoint")) or REFERENCE_ENDPOINT,
            normalize_space(record.get("retrieved_at")),
            int(record.get("reported_count") or len(record.get("references", []))),
            record_sha256,
            CITATION_RESOLVER_VERSION,
            record_json,
            datetime.now(timezone.utc).isoformat(),
        ),
    )
    connection.executemany(
        """
        INSERT INTO citation_resolution_audit (
          resolution_id, source_paper_id, reference_ordinal, raw_reference,
          normalized_reference, status, target_paper_id, target_title,
          match_method, confidence, candidate_count, evidence_json, created_at
        ) VALUES (
          :resolution_id, :source_paper_id, :reference_ordinal, :raw_reference,
          :normalized_reference, :status, :target_paper_id, :target_title,
          :match_method, :confidence, :candidate_count, :evidence_json, :created_at
        )
        """,
        [
            {**row, "created_at": datetime.now(timezone.utc).isoformat()}
            for row in audit_rows
        ],
    )
    for target_id, matches in resolved.items():
        edge_id = _edge_id(source_id, "CITES", target_id, source_id)
        evidence = {
            "source": "zszwx",
            "source_paper_id": source_id,
            "evidence_path": "detail.reference",
            "endpoint": normalize_space(record.get("endpoint")) or REFERENCE_ENDPOINT,
            "retrieved_at": normalize_space(record.get("retrieved_at")),
            "provenance": PROVENANCE_VERSION,
            "matches": matches,
        }
        resolution_methods = sorted({match["match_method"] for match in matches})
        properties = {
            "resolution_method": resolution_methods[0] if len(resolution_methods) == 1 else "mixed",
            "resolution_methods": resolution_methods,
            "resolution_confidence": max(match["confidence"] for match in matches),
            "reference_ordinals": [match["reference_ordinal"] for match in matches],
            "provenance_version": PROVENANCE_VERSION,
        }
        connection.execute(
            """
            INSERT OR REPLACE INTO edges (
              edge_id, source_id, target_id, relation_type,
              confidence, evidence_json, properties_json
            ) VALUES (?, ?, ?, 'CITES', ?, ?, ?)
            """,
            (
                edge_id,
                source_id,
                target_id,
                properties["resolution_confidence"],
                json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                json.dumps(properties, ensure_ascii=False, sort_keys=True),
            ),
        )
    for target_id, item in provisional.items():
        node_properties = {
            "title": item["title"],
            "year": item["year"],
            "source": "zszwx_reference",
            "resolution_status": "provisional",
            "reference_type": item["reference_type"],
            "normalized_title": item["normalized_title"],
            "authors": item["authors"],
            "provenance_version": PROVENANCE_VERSION,
        }
        connection.execute(
            """
            INSERT OR IGNORE INTO nodes (
              node_id,node_type,label,title,year,source,source_url,properties_json
            ) VALUES (?, 'referenced_work', ?, ?, ?, 'zszwx_reference', NULL, ?)
            """,
            (
                target_id,
                item["label"],
                item["title"],
                item["year"],
                json.dumps(node_properties, ensure_ascii=False, sort_keys=True),
            ),
        )
        edge_id = _edge_id(source_id, "REFERENCES_WORK", target_id, source_id)
        evidence = {
            "source": "zszwx",
            "source_paper_id": source_id,
            "evidence_path": "detail.reference",
            "endpoint": normalize_space(record.get("endpoint")) or REFERENCE_ENDPOINT,
            "retrieved_at": normalize_space(record.get("retrieved_at")),
            "provenance": PROVENANCE_VERSION,
            "matches": item["matches"],
        }
        properties = {
            "resolution_status": "provisional",
            "reference_type": item["reference_type"],
            "reference_ordinals": [match["reference_ordinal"] for match in item["matches"]],
            "provenance_version": PROVENANCE_VERSION,
        }
        connection.execute(
            """
            INSERT OR REPLACE INTO edges (
              edge_id,source_id,target_id,relation_type,confidence,evidence_json,properties_json
            ) VALUES (?, ?, ?, 'REFERENCES_WORK', 1.0, ?, ?)
            """,
            (
                edge_id,
                source_id,
                target_id,
                json.dumps(evidence, ensure_ascii=False, sort_keys=True),
                json.dumps(properties, ensure_ascii=False, sort_keys=True),
            ),
        )
    for target_id in old_provisional_targets:
        connection.execute(
            """
            DELETE FROM nodes
            WHERE node_id=? AND node_type='referenced_work' AND source='zszwx_reference'
              AND NOT EXISTS (SELECT 1 FROM edges WHERE target_id=?)
            """,
            (target_id, target_id),
        )


def _record_sha256(record: dict[str, Any]) -> str:
    record_json = json.dumps(record, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(record_json.encode("utf-8")).hexdigest()


def _paper_indexes(connection: sqlite3.Connection):
    papers: dict[str, dict[str, Any]] = {}
    title_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
    prefix_index: dict[str, set[str]] = defaultdict(set)
    trigram_index: dict[str, set[str]] = defaultdict(set)
    for row in connection.execute(
        "SELECT node_id, COALESCE(title, label) AS title, year FROM nodes WHERE node_type='paper'"
    ):
        paper = {
            "node_id": row["node_id"],
            "title": row["title"],
            "year": row["year"],
            "authors": set(),
            "venue": "",
        }
        papers[paper["node_id"]] = paper
        normalized = _normalize_title(paper["title"])
        if len(normalized) >= 4:
            title_index[normalized].append(paper)
        if len(normalized) >= 6:
            prefix_index[normalized[:6]].add(normalized)
            for trigram in _ngrams(normalized, 3):
                trigram_index[trigram].add(normalized)
    for row in connection.execute(
        """
        SELECT edge.source_id AS paper_id, author.label AS author_label
        FROM edges AS edge
        JOIN nodes AS author ON author.node_id=edge.target_id
        WHERE edge.relation_type='AUTHORED_BY' AND author.node_type='author'
        """
    ):
        if row["paper_id"] in papers:
            papers[row["paper_id"]]["authors"].add(_normalize_title(row["author_label"]))
    for row in connection.execute(
        """
        SELECT edge.source_id AS paper_id, venue.label AS venue_label
        FROM edges AS edge
        JOIN nodes AS venue ON venue.node_id=edge.target_id
        WHERE edge.relation_type='PUBLISHED_IN' AND venue.node_type='venue'
        """
    ):
        if row["paper_id"] in papers:
            papers[row["paper_id"]]["venue"] = _normalize_title(row["venue_label"])
    return papers, dict(title_index), dict(prefix_index), dict(trigram_index)


def _joint_reference_match(
    raw_reference: str,
    *,
    title_index: dict[str, list[dict[str, Any]]],
    trigram_index: dict[str, set[str]],
    parsed: dict[str, Any] | None = None,
    inherited_author: bool = False,
) -> tuple[tuple[dict[str, Any], str, float] | None, list[dict[str, Any]]]:
    parsed = parsed or _parse_bibliographic_reference(raw_reference)
    ranked: list[tuple[float, float, dict[str, Any], bool]] = []
    for cited_title in parsed["titles"]:
        normalized_cited_title = _normalize_title(cited_title)
        if len(normalized_cited_title) < 6:
            continue
        overlap: Counter[str] = Counter()
        for trigram in _ngrams(normalized_cited_title, 3):
            for candidate_title in trigram_index.get(trigram, ()):
                overlap[candidate_title] += 1
        for candidate_title, _ in overlap.most_common(200):
            length_ratio = min(len(candidate_title), len(normalized_cited_title)) / max(
                len(candidate_title), len(normalized_cited_title)
            )
            if length_ratio < 0.75:
                continue
            similarity = SequenceMatcher(
                None, normalized_cited_title, candidate_title, autojunk=False
            ).ratio()
            if similarity < 0.88:
                continue
            for candidate in title_index[candidate_title]:
                year_match = bool(
                    candidate.get("year") and candidate["year"] in parsed["years"]
                )
                author_match = any(
                    source_author == target_author
                    or source_author in target_author
                    or target_author in source_author
                    for source_author in parsed["authors"]
                    for target_author in candidate["authors"]
                    if len(source_author) >= 2 and len(target_author) >= 2
                )
                venue_match = bool(
                    candidate.get("venue")
                    and candidate["venue"] in parsed["venues"]
                )
                accepted = year_match and author_match and (
                    similarity >= 0.94 or (similarity >= 0.88 and venue_match)
                )
                if not accepted:
                    continue
                score = similarity + 0.03 + (0.02 if venue_match else 0.0)
                ranked.append((score, similarity, candidate, venue_match))
    ranked.sort(key=lambda row: (-row[0], row[2]["node_id"]))
    unique_candidates: list[tuple[float, float, dict[str, Any], bool]] = []
    seen_ids: set[str] = set()
    for row in ranked:
        if row[2]["node_id"] not in seen_ids:
            unique_candidates.append(row)
            seen_ids.add(row[2]["node_id"])
    candidates = [row[2] for row in unique_candidates[:5]]
    if not unique_candidates:
        return None, candidates
    if len(unique_candidates) > 1 and unique_candidates[0][0] - unique_candidates[1][0] < 0.03:
        return None, candidates
    _, similarity, target, venue_match = unique_candidates[0]
    if inherited_author:
        method = (
            "joint_title_inherited_author_year_venue"
            if venue_match
            else "joint_title_inherited_author_year"
        )
    else:
        method = "joint_title_author_year_venue" if venue_match else "joint_title_author_year"
    confidence = min(0.96, round(0.80 + 0.14 * similarity + (0.02 if venue_match else 0.0), 4))
    return (target, method, confidence), candidates


def _parse_bibliographic_reference(reference: str) -> dict[str, Any]:
    quoted = _quoted_titles(reference)
    titles: list[str] = quoted[:1]
    journal_match = re.search(
        r"^[^。．.]{1,120}[。．.]\s*(.+?)\s*[\[［][JjDdMmCc][\]］]",
        reference,
    )
    if journal_match:
        title = re.sub(r"^(?:19|20)\d{2}[。．.]", "", journal_match.group(1)).strip()
        if title:
            titles.append(title)
    titles = list(dict.fromkeys(normalize_space(title) for title in titles if normalize_space(title)))
    title_position = min(
        (reference.find(title) for title in titles if reference.find(title) >= 0),
        default=-1,
    )
    author_prefix = reference[:title_position] if title_position >= 0 else ""
    author_prefix = re.sub(r"^\s*[\[［(（]?\d+(?:[\]］)）、,，;；\s\d]*)?", "", author_prefix)
    author_prefix = re.sub(r"(?:19|20)\d{2}年?", "", author_prefix)
    authors = {
        _normalize_title(part.removesuffix("等"))
        for part in re.split(r"[、,，;；和&]", author_prefix)
        if 2 <= len(_normalize_title(part.removesuffix("等"))) <= 30
    }
    years = {int(value) for value in re.findall(r"(?<!\d)((?:19|20)\d{2})(?!\d)", reference)}
    venues = set()
    if len(quoted) > 1:
        venues.add(_normalize_title(quoted[1]))
    venue_match = re.search(
        r"[\[［][Jj][\]］]\s*[。．.]?\s*([^,，。；;\d]{2,40})",
        reference,
    )
    if venue_match:
        venues.add(_normalize_title(venue_match.group(1)))
    return {
        "titles": titles,
        "authors": {value for value in authors if value},
        "years": years,
        "venues": {value for value in venues if value},
    }


def _uses_repeated_author_marker(reference: str) -> bool:
    return bool(
        re.match(
            r"^\s*(?:[\[［(（]?\d+(?:[\]］)）、,，.．\s]*)?)?"
            r"(?:—{1,}|–{1,}|-{2,}|同上)(?:\s|[,，。．.:：;；])*",
            reference,
        )
    )


def _ngrams(value: str, size: int) -> set[str]:
    if len(value) < size:
        return {value} if value else set()
    return {value[index : index + size] for index in range(len(value) - size + 1)}


def _normalize_title(value: Any) -> str:
    text = unicodedata.normalize("NFKC", normalize_space(value)).casefold()
    return "".join(character for character in text if character.isalnum())


def _quoted_titles(reference: str) -> list[str]:
    values: list[str] = []
    for pattern in (r"《([^》]+)》", r"“([^”]+)”", r'"([^"\\]+)"'):
        values.extend(re.findall(pattern, reference))
    return [normalize_space(value) for value in values if normalize_space(value)]


def _ensure_citation_tables(connection: sqlite3.Connection) -> None:
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS citation_source_records (
          source_paper_id TEXT PRIMARY KEY,
          endpoint TEXT NOT NULL,
          retrieved_at TEXT NOT NULL,
          reported_count INTEGER NOT NULL,
          record_sha256 TEXT NOT NULL,
          resolver_version TEXT NOT NULL DEFAULT 'researchkg.citation_resolver.v2',
          record_json TEXT NOT NULL,
          imported_at TEXT NOT NULL,
          FOREIGN KEY(source_paper_id) REFERENCES nodes(node_id)
        );
        CREATE TABLE IF NOT EXISTS citation_resolution_audit (
          resolution_id TEXT PRIMARY KEY,
          source_paper_id TEXT NOT NULL,
          reference_ordinal INTEGER NOT NULL,
          raw_reference TEXT NOT NULL,
          normalized_reference TEXT NOT NULL,
          status TEXT NOT NULL,
          target_paper_id TEXT,
          target_title TEXT NOT NULL,
          match_method TEXT NOT NULL,
          confidence REAL NOT NULL CHECK(confidence BETWEEN 0 AND 1),
          candidate_count INTEGER NOT NULL,
          evidence_json TEXT NOT NULL,
          created_at TEXT NOT NULL,
          FOREIGN KEY(source_paper_id) REFERENCES nodes(node_id),
          FOREIGN KEY(target_paper_id) REFERENCES nodes(node_id)
        );
        CREATE INDEX IF NOT EXISTS idx_citation_audit_source
          ON citation_resolution_audit(source_paper_id, reference_ordinal);
        CREATE INDEX IF NOT EXISTS idx_citation_audit_status
          ON citation_resolution_audit(status, source_paper_id);
        CREATE INDEX IF NOT EXISTS idx_citation_audit_target
          ON citation_resolution_audit(target_paper_id, status);
        """
    )
    if not _column_exists(
        connection, "citation_source_records", "resolver_version"
    ):
        connection.execute(
            "ALTER TABLE citation_source_records ADD COLUMN resolver_version "
            "TEXT NOT NULL DEFAULT 'researchkg.citation_resolver.v1'"
        )


def _read_existing_source_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    return {
        normalize_space(record.get("source_paper_id"))
        for record in iter_jsonl(path)
        if normalize_space(record.get("source_paper_id"))
    }


def _read_latest_reference_failures(path: Path) -> dict[str, datetime]:
    latest: dict[str, datetime] = {}
    if not path.exists():
        return latest
    for record in iter_jsonl(path):
        paper_id = normalize_space(record.get("source_paper_id"))
        failed_at = normalize_space(record.get("failed_at"))
        if not paper_id or not failed_at:
            continue
        try:
            timestamp = datetime.fromisoformat(failed_at.replace("Z", "+00:00"))
        except ValueError:
            continue
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)
        previous = latest.get(paper_id)
        if previous is None or timestamp > previous:
            latest[paper_id] = timestamp
    return latest


def _reference_output_totals(path: Path) -> tuple[int, int]:
    references = 0
    zero_reference_papers = 0
    for record in iter_jsonl(path):
        rows = record.get("references") if isinstance(record.get("references"), list) else []
        references += len(rows)
        zero_reference_papers += int(not rows)
    return references, zero_reference_papers


def _default_open(request: Any, timeout: float) -> bytes:
    import urllib.request

    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()
