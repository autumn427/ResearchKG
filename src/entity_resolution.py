from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from llm_client import JSONLLMClient


ENTITY_RESOLUTION_VERSION = "researchkg.entity_resolution.v3"
ENTITY_RESOLUTION_POLICY_VERSION = "researchkg.entity_resolution.auto_ai.v3"
ENTITY_RESOLUTION_PROMPT_VERSION = "researchkg.entity_resolution.prompt.v1"
SUPPORTED_ENTITY_TYPES = {"author", "institution"}
_AUTHOR_DIMENSION_RELATIONS = {
    "PUBLISHED_IN": "venues",
    "HAS_TOPIC": "topics",
    "IN_FIELD": "research_fields",
    "USES_METHOD": "methods",
    "BELONGS_TO_SCHOOL": "research_schools",
    "APPLIES_TO_INDUSTRY": "industries",
    "HAS_LINEAGE_LABEL": "academic_lineages",
    "HAS_INNOVATION_TYPE": "innovation_types",
}
_EXTERNAL_IDENTIFIER_FIELDS = {
    "author": ("orcid", "openalex_id", "semantic_scholar_id"),
    "institution": ("ror_id", "grid_id", "openalex_id"),
}
_ALIAS_FIELDS = ("aliases", "alias", "name_variants", "alternative_names")
_FORMER_NAME_FIELDS = ("former_names", "former_name", "previous_names")
_SHORT_NAME_FIELDS = ("short_names", "short_name", "abbreviations", "abbreviation")
_PINYIN_FIELDS = ("pinyin", "name_pinyin", "romanized_name", "romanization")
_INSTITUTION_SUFFIXES = (
    "股份有限公司", "有限责任公司", "有限公司", "研究总院", "研究院",
    "科学院", "大学", "学院", "学校", "中心", "实验室",
)

try:
    from pypinyin import lazy_pinyin as _lazy_pinyin
except ImportError:  # Optional enhancement; explicit pinyin metadata still works.
    _lazy_pinyin = None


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


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _view_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='view' AND name=?", (name,)
    ).fetchone() is not None


def _table_columns(connection: sqlite3.Connection, name: str) -> set[str]:
    if not _table_exists(connection, name):
        return set()
    return {str(row[1]) for row in connection.execute(f"PRAGMA table_info({name})")}


def _archive_v2_review_schema(connection: sqlite3.Connection) -> None:
    """Convert active V2 review links to V3 outcomes and archive V2 tables.

    Historical decisions are retained for rollback, but they are deliberately
    removed from the operational schema and all public APIs.
    """

    map_columns = _table_columns(connection, "entity_canonical_map")
    if "decision_id" in map_columns:
        legacy_run_id = "entity-resolution-auto-run:legacy-v2"
        now = datetime.now(timezone.utc).isoformat()
        connection.execute(
            """
            INSERT OR IGNORE INTO entity_resolution_auto_runs(
              run_id,policy_version,model_name,model_revision,prompt_version,
              min_ai_confidence,ai_votes,status,candidates_scanned,rule_merged,
              ai_scored,ai_merged,separated,errors,started_at,finished_at
            ) VALUES (?, ?, 'legacy-v2', '', '', 0, 0, 'migrated', 0, 0, 0, 0, 0, 0, ?, ?)
            """,
            (legacy_run_id, ENTITY_RESOLUTION_POLICY_VERSION, now, now),
        )
        decision_table = (
            "entity_resolution_decisions"
            if _table_exists(connection, "entity_resolution_decisions")
            else "legacy_entity_resolution_decisions_v2"
        )
        decision_columns = _table_columns(connection, decision_table)
        if decision_columns:
            rows = connection.execute(
                f"""
                SELECT mapping.entity_id,mapping.canonical_id,mapping.candidate_id,
                       mapping.decision_id,mapping.created_at,
                       candidate.score,candidate.evidence_json,
                       decision.created_at AS decision_created_at
                FROM entity_canonical_map AS mapping
                JOIN entity_resolution_candidates AS candidate
                  ON candidate.candidate_id=mapping.candidate_id
                LEFT JOIN {decision_table} AS decision
                  ON decision.decision_id=mapping.decision_id
                """
            ).fetchall()
        else:
            rows = connection.execute(
                """
                SELECT mapping.entity_id,mapping.canonical_id,mapping.candidate_id,
                       mapping.decision_id,mapping.created_at,
                       candidate.score,candidate.evidence_json,
                       NULL AS decision_created_at
                FROM entity_canonical_map AS mapping
                JOIN entity_resolution_candidates AS candidate
                  ON candidate.candidate_id=mapping.candidate_id
                """
            ).fetchall()
        outcome_by_entity: dict[str, str] = {}
        for row in rows:
            evidence_json = str(row["evidence_json"] or "{}")
            evidence_sha256 = hashlib.sha256(evidence_json.encode("utf-8")).hexdigest()
            outcome_id = "entity-resolution-outcome:legacy:" + hashlib.sha256(
                f"{row['candidate_id']}|{row['decision_id']}".encode("utf-8")
            ).hexdigest()[:28]
            created_at = str(row["decision_created_at"] or row["created_at"] or now)
            connection.execute(
                """
                INSERT OR IGNORE INTO entity_resolution_outcomes(
                  outcome_id,candidate_id,run_id,outcome,resolution_mode,confidence,
                  canonical_id,alias_id,policy_version,model_name,model_revision,
                  prompt_version,evidence_snapshot_json,response_json,evidence_sha256,created_at
                ) VALUES (?, ?, ?, 'canonicalized', 'legacy_confirmed_v2', ?, ?, ?, ?,
                          'legacy-v2', '', '', ?, ?, ?, ?)
                """,
                (
                    outcome_id,
                    row["candidate_id"],
                    legacy_run_id,
                    float(row["score"] or 0.0),
                    row["canonical_id"],
                    row["entity_id"],
                    ENTITY_RESOLUTION_POLICY_VERSION,
                    evidence_json,
                    json.dumps({"migrated_from": "v2_review_record"}),
                    evidence_sha256,
                    created_at,
                ),
            )
            connection.execute(
                """
                INSERT INTO entity_resolution_current_outcomes(candidate_id,outcome_id,updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(candidate_id) DO UPDATE SET
                  outcome_id=excluded.outcome_id,updated_at=excluded.updated_at
                """,
                (row["candidate_id"], outcome_id, created_at),
            )
            outcome_by_entity[str(row["entity_id"])] = outcome_id

        connection.execute("DROP TABLE IF EXISTS entity_canonical_map_v3")
        connection.execute(
            """
            CREATE TABLE entity_canonical_map_v3 (
              entity_id TEXT PRIMARY KEY REFERENCES nodes(node_id),
              canonical_id TEXT NOT NULL REFERENCES nodes(node_id),
              candidate_id TEXT NOT NULL REFERENCES entity_resolution_candidates(candidate_id),
              outcome_id TEXT NOT NULL REFERENCES entity_resolution_outcomes(outcome_id),
              created_at TEXT NOT NULL,
              CHECK(entity_id <> canonical_id)
            )
            """
        )
        for row in rows:
            connection.execute(
                """
                INSERT INTO entity_canonical_map_v3(
                  entity_id,canonical_id,candidate_id,outcome_id,created_at
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    row["entity_id"],
                    row["canonical_id"],
                    row["candidate_id"],
                    outcome_by_entity[str(row["entity_id"])],
                    row["created_at"],
                ),
            )
        connection.execute("DROP TABLE entity_canonical_map")
        connection.execute("ALTER TABLE entity_canonical_map_v3 RENAME TO entity_canonical_map")

    for active_name, archive_name in (
        ("entity_resolution_decisions", "legacy_entity_resolution_decisions_v2"),
        ("entity_resolution_assessments", "legacy_entity_resolution_assessments_v2"),
    ):
        if _table_exists(connection, active_name) and not _table_exists(connection, archive_name):
            connection.execute(f"ALTER TABLE {active_name} RENAME TO {archive_name}")


def ensure_entity_resolution_schema(connection: sqlite3.Connection) -> None:
    connection.row_factory = sqlite3.Row
    connection.executescript(
        """
        DROP VIEW IF EXISTS entity_resolved_edge_groups;
        DROP VIEW IF EXISTS entity_resolved_edges;
        DROP VIEW IF EXISTS entity_resolved_members;
        """
    )
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS entity_resolution_candidates (
          candidate_id TEXT PRIMARY KEY,
          entity_type TEXT NOT NULL,
          left_id TEXT NOT NULL REFERENCES nodes(node_id),
          right_id TEXT NOT NULL REFERENCES nodes(node_id),
          normalized_label TEXT NOT NULL,
          score REAL NOT NULL,
          evidence_json TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'pending',
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          UNIQUE(left_id, right_id)
        );
        CREATE INDEX IF NOT EXISTS idx_resolution_candidates_status_score
          ON entity_resolution_candidates(status, entity_type, score DESC);
        CREATE TABLE IF NOT EXISTS entity_resolution_runs (
          run_id TEXT PRIMARY KEY,
          schema_version TEXT NOT NULL,
          status TEXT NOT NULL,
          entity_types_json TEXT NOT NULL,
          groups_scanned INTEGER NOT NULL,
          candidates_found INTEGER NOT NULL,
          candidates_written INTEGER NOT NULL,
          started_at TEXT NOT NULL,
          finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS entity_resolution_auto_runs (
          run_id TEXT PRIMARY KEY,
          policy_version TEXT NOT NULL,
          model_name TEXT NOT NULL,
          model_revision TEXT NOT NULL,
          prompt_version TEXT NOT NULL,
          min_ai_confidence REAL NOT NULL,
          ai_votes INTEGER NOT NULL,
          status TEXT NOT NULL,
          candidates_scanned INTEGER NOT NULL,
          rule_merged INTEGER NOT NULL,
          ai_scored INTEGER NOT NULL,
          ai_merged INTEGER NOT NULL,
          separated INTEGER NOT NULL,
          errors INTEGER NOT NULL,
          started_at TEXT NOT NULL,
          finished_at TEXT
        );
        CREATE TABLE IF NOT EXISTS entity_resolution_outcomes (
          outcome_id TEXT PRIMARY KEY,
          candidate_id TEXT NOT NULL REFERENCES entity_resolution_candidates(candidate_id),
          run_id TEXT NOT NULL REFERENCES entity_resolution_auto_runs(run_id),
          outcome TEXT NOT NULL,
          resolution_mode TEXT NOT NULL,
          confidence REAL NOT NULL,
          canonical_id TEXT,
          alias_id TEXT,
          policy_version TEXT NOT NULL,
          model_name TEXT NOT NULL,
          model_revision TEXT NOT NULL,
          prompt_version TEXT NOT NULL,
          evidence_snapshot_json TEXT NOT NULL,
          response_json TEXT NOT NULL,
          evidence_sha256 TEXT NOT NULL,
          created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_resolution_outcome_mode
          ON entity_resolution_outcomes(outcome,resolution_mode,created_at);
        CREATE TABLE IF NOT EXISTS entity_resolution_current_outcomes (
          candidate_id TEXT PRIMARY KEY REFERENCES entity_resolution_candidates(candidate_id),
          outcome_id TEXT NOT NULL REFERENCES entity_resolution_outcomes(outcome_id),
          updated_at TEXT NOT NULL
        );
        """
    )
    _archive_v2_review_schema(connection)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS entity_canonical_map (
          entity_id TEXT PRIMARY KEY REFERENCES nodes(node_id),
          canonical_id TEXT NOT NULL REFERENCES nodes(node_id),
          candidate_id TEXT NOT NULL REFERENCES entity_resolution_candidates(candidate_id),
          outcome_id TEXT NOT NULL REFERENCES entity_resolution_outcomes(outcome_id),
          created_at TEXT NOT NULL,
          CHECK(entity_id <> canonical_id)
        )
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_entity_canonical_map_canonical ON entity_canonical_map(canonical_id)"
    )
    connection.execute(
        "UPDATE entity_resolution_candidates SET status='canonicalized' WHERE status='accepted'"
    )
    connection.execute(
        "UPDATE entity_resolution_candidates SET status='separated' WHERE status='rejected'"
    )
    # These views make automatic mappings operational without deleting or rewriting
    # source nodes and edges. They are deliberately recreated during migrations so
    # an older v1 database cannot silently keep a stale view definition.
    connection.executescript(
        """
        CREATE VIEW entity_resolved_members AS
        WITH mapped AS (
          SELECT node.node_id AS entity_id,
                 COALESCE(mapping.canonical_id, node.node_id) AS canonical_id,
                 node.node_type,
                 node.label,
                 CASE WHEN mapping.entity_id IS NULL THEN 0 ELSE 1 END AS is_alias
          FROM nodes AS node
          LEFT JOIN entity_canonical_map AS mapping
            ON mapping.entity_id=node.node_id
        ), cluster_sizes AS (
          SELECT canonical_id, COUNT(*) AS cluster_size
          FROM mapped
          GROUP BY canonical_id
        )
        SELECT mapped.entity_id, mapped.canonical_id, mapped.node_type,
               mapped.label, mapped.is_alias, cluster_sizes.cluster_size
        FROM mapped
        JOIN cluster_sizes USING(canonical_id);

        CREATE VIEW entity_resolved_edges AS
        SELECT edge.edge_id,
               edge.source_id AS raw_source_id,
               edge.target_id AS raw_target_id,
               COALESCE(source_map.canonical_id, edge.source_id) AS resolved_source_id,
               COALESCE(target_map.canonical_id, edge.target_id) AS resolved_target_id,
               edge.relation_type,
               edge.confidence,
               edge.evidence_json,
               edge.properties_json,
               CASE
                 WHEN COALESCE(source_map.canonical_id, edge.source_id)
                    = COALESCE(target_map.canonical_id, edge.target_id)
                 THEN 1 ELSE 0
               END AS becomes_self_loop
        FROM edges AS edge
        LEFT JOIN entity_canonical_map AS source_map
          ON source_map.entity_id=edge.source_id
        LEFT JOIN entity_canonical_map AS target_map
          ON target_map.entity_id=edge.target_id;

        CREATE VIEW entity_resolved_edge_groups AS
        SELECT resolved_source_id AS source_id,
               resolved_target_id AS target_id,
               relation_type,
               COUNT(*) AS evidence_count,
               MAX(confidence) AS max_confidence,
               AVG(confidence) AS mean_confidence,
               MIN(edge_id) AS representative_edge_id,
               MAX(becomes_self_loop) AS becomes_self_loop
        FROM entity_resolved_edges
        GROUP BY resolved_source_id, resolved_target_id, relation_type;
        """
    )


def normalize_entity_label(value: str) -> str:
    text = unicodedata.normalize("NFKC", value or "").casefold().strip()
    return re.sub(r"[^\w\u3400-\u9fff]+", "", text)


def _property_texts(properties: dict[str, Any], fields: tuple[str, ...]) -> list[str]:
    values: list[str] = []
    for field in fields:
        value = properties.get(field)
        if isinstance(value, str):
            values.append(value)
        elif isinstance(value, list):
            values.extend(str(item) for item in value if str(item).strip())
    return values


def _phonetic_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKC", value).casefold())


def _generated_pinyin(value: str) -> str:
    if _lazy_pinyin is None or not re.search(r"[\u3400-\u9fff]", value or ""):
        return ""
    return _phonetic_key("".join(_lazy_pinyin(value)))


def entity_match_keys(
    entity_type: str, label: str, properties: dict[str, Any]
) -> dict[str, set[str]]:
    """Return conservative blocking keys and the evidence strategy for each key."""

    keys: dict[str, set[str]] = defaultdict(set)

    def add_name(value: str, strategy: str) -> None:
        normalized = normalize_entity_label(value)
        if normalized:
            keys[f"name:{normalized}"].add(strategy)

    add_name(label, "exact_label")
    for value in _property_texts(properties, _ALIAS_FIELDS):
        add_name(value, "declared_alias")
    for value in _property_texts(properties, _FORMER_NAME_FIELDS):
        add_name(value, "former_name")
    for value in _property_texts(properties, _SHORT_NAME_FIELDS):
        add_name(value, "declared_short_name")

    for value in _property_texts(properties, _PINYIN_FIELDS):
        phonetic = _phonetic_key(value)
        if phonetic:
            keys[f"phonetic:{phonetic}"].add("declared_pinyin")
    generated = _generated_pinyin(label)
    if generated:
        keys[f"phonetic:{generated}"].add("generated_pinyin")
    elif re.search(r"[a-zA-Z]", label or ""):
        latin_label = _phonetic_key(label)
        if latin_label:
            keys[f"phonetic:{latin_label}"].add("latin_label")

    if entity_type == "institution":
        normalized = normalize_entity_label(label)
        for suffix in _INSTITUTION_SUFFIXES:
            normalized_suffix = normalize_entity_label(suffix)
            if normalized.endswith(normalized_suffix) and len(normalized) > len(normalized_suffix) + 1:
                keys[f"name:{normalized[:-len(normalized_suffix)]}"].add(
                    "institution_suffix_variant"
                )
                break
    return dict(keys)


def _candidate_id(left_id: str, right_id: str) -> str:
    left_id, right_id = sorted((left_id, right_id))
    digest = hashlib.sha256(f"{left_id}\0{right_id}".encode("utf-8")).hexdigest()[:28]
    return "resolution-candidate:" + digest


def _node_properties(row: sqlite3.Row) -> dict[str, Any]:
    try:
        return json.loads(row["properties_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        return {}


def _normalized_external_identifiers(
    entity_type: str, properties: dict[str, Any]
) -> dict[str, str]:
    identifiers: dict[str, str] = {}
    for field in _EXTERNAL_IDENTIFIER_FIELDS.get(entity_type, ()):
        value = properties.get(field)
        if value is None:
            continue
        normalized = normalize_entity_label(str(value))
        if normalized:
            identifiers[field] = normalized
    return identifiers


def _identifier_evidence(
    entity_type: str,
    left_properties: dict[str, Any],
    right_properties: dict[str, Any],
) -> tuple[list[str], list[dict[str, str]]]:
    left = _normalized_external_identifiers(entity_type, left_properties)
    right = _normalized_external_identifiers(entity_type, right_properties)
    matching: list[str] = []
    conflicts: list[dict[str, str]] = []
    for field in sorted(set(left) & set(right)):
        if left[field] == right[field]:
            matching.append(field)
        else:
            conflicts.append(
                {"field": field, "left": left[field], "right": right[field]}
            )
    return matching, conflicts


def entity_resolution_annotations(
    connection: sqlite3.Connection, entity_ids: list[str] | tuple[str, ...] | set[str]
) -> dict[str, dict[str, Any]]:
    """Return read-through canonical metadata for a small batch of graph nodes."""

    identifiers = list(dict.fromkeys(str(value) for value in entity_ids if str(value)))
    if not identifiers:
        return {}
    has_map = _table_exists(connection, "entity_canonical_map")
    annotations: dict[str, dict[str, Any]] = {}
    for offset in range(0, len(identifiers), 400):
        chunk = identifiers[offset : offset + 400]
        placeholders = ",".join("?" for _ in chunk)
        if has_map:
            rows = connection.execute(
                f"""
                SELECT node.node_id AS entity_id, node.node_type,
                       COALESCE(mapping.canonical_id, node.node_id) AS canonical_id,
                       canonical.label AS canonical_label,
                       CASE WHEN mapping.entity_id IS NULL THEN 0 ELSE 1 END AS is_alias,
                       1 + (
                         SELECT COUNT(*) FROM entity_canonical_map AS members
                         WHERE members.canonical_id=COALESCE(mapping.canonical_id, node.node_id)
                       ) AS cluster_size
                FROM nodes AS node
                LEFT JOIN entity_canonical_map AS mapping
                  ON mapping.entity_id=node.node_id
                LEFT JOIN nodes AS canonical
                  ON canonical.node_id=COALESCE(mapping.canonical_id, node.node_id)
                WHERE node.node_id IN ({placeholders})
                """,
                chunk,
            )
        else:
            rows = connection.execute(
                f"""
                SELECT node_id AS entity_id, node_type, node_id AS canonical_id,
                       label AS canonical_label, 0 AS is_alias, 1 AS cluster_size
                FROM nodes WHERE node_id IN ({placeholders})
                """,
                chunk,
            )
        for row in rows:
            annotations[str(row["entity_id"])] = {
                "canonical_id": str(row["canonical_id"]),
                "canonical_label": str(row["canonical_label"] or ""),
                "is_alias": bool(row["is_alias"]),
                "cluster_size": int(row["cluster_size"]),
                "resolution_applied": int(row["cluster_size"]) > 1,
            }
    return annotations


def _preferred_canonical_id(
    connection: sqlite3.Connection, left_id: str, right_id: str
) -> str:
    """Choose the better-populated record deterministically when review omits a root."""

    rows = connection.execute(
        """
        WITH degrees AS (
          SELECT node_id, SUM(total) AS degree
          FROM (
            SELECT source_id AS node_id, COUNT(*) AS total FROM edges GROUP BY source_id
            UNION ALL
            SELECT target_id AS node_id, COUNT(*) AS total FROM edges GROUP BY target_id
          ) GROUP BY node_id
        )
        SELECT node.node_id, node.properties_json,
               COALESCE(degrees.degree, 0) AS degree
        FROM nodes AS node
        LEFT JOIN degrees ON degrees.node_id=node.node_id
        WHERE node.node_id IN (?, ?)
        """,
        (left_id, right_id),
    ).fetchall()
    ranked: list[tuple[int, int, str]] = []
    for row in rows:
        properties = _node_properties(row)
        metadata_fields = sum(
            bool(properties.get(field))
            for field in ("source_code", "orcid", "openalex_id", "ror_id", "aliases")
        )
        ranked.append((int(row["degree"]), metadata_fields, str(row["node_id"])))
    if not ranked:
        return min(left_id, right_id)
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
    return ranked[0][2]


def _author_context(connection: sqlite3.Connection) -> dict[str, dict[str, set[str]]]:
    context: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: {
            "papers": set(), "institutions": set(), "coauthors": set(),
            "coauthor_labels": set(), "rare_coauthor_labels": set(),
            "years": set(), "venues": set(), "topics": set(),
            "research_fields": set(), "methods": set(),
            "research_schools": set(), "industries": set(),
            "academic_lineages": set(), "innovation_types": set(),
        }
    )
    author_labels = {
        str(row["node_id"]): normalize_entity_label(str(row["label"] or ""))
        for row in connection.execute(
            "SELECT node_id,label FROM nodes WHERE node_type='author'"
        )
    }
    author_label_frequency = Counter(
        label for label in author_labels.values() if label
    )
    paper_authors: dict[str, list[str]] = defaultdict(list)
    for row in connection.execute(
        "SELECT source_id, target_id FROM edges WHERE relation_type='AUTHORED_BY'"
    ):
        paper_authors[str(row["source_id"])].append(str(row["target_id"]))
        context[str(row["target_id"])]["papers"].add(str(row["source_id"]))
    for authors in paper_authors.values():
        for author_id in authors:
            context[author_id]["coauthors"].update(
                other_id for other_id in authors if other_id != author_id
            )
            context[author_id]["coauthor_labels"].update(
                author_labels.get(other_id, "")
                for other_id in authors
                if other_id != author_id and author_labels.get(other_id, "")
            )
            context[author_id]["rare_coauthor_labels"].update(
                author_labels.get(other_id, "")
                for other_id in authors
                if other_id != author_id
                and author_labels.get(other_id, "")
                and author_label_frequency[author_labels[other_id]] <= 3
            )
    for row in connection.execute(
        "SELECT source_id, target_id FROM edges WHERE relation_type='AFFILIATED_WITH'"
    ):
        context[str(row["source_id"])]["institutions"].add(str(row["target_id"]))

    paper_context: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: {key: set() for key in {"years", *_AUTHOR_DIMENSION_RELATIONS.values()}}
    )
    for row in connection.execute(
        "SELECT node_id,year FROM nodes WHERE node_type='paper' AND year IS NOT NULL"
    ):
        paper_context[str(row["node_id"])]["years"].add(str(row["year"]))
    relation_placeholders = ",".join("?" for _ in _AUTHOR_DIMENSION_RELATIONS)
    for row in connection.execute(
        f"""
        SELECT source_id, target_id, relation_type
        FROM edges WHERE relation_type IN ({relation_placeholders})
        """,
        tuple(_AUTHOR_DIMENSION_RELATIONS),
    ):
        paper_context[str(row["source_id"])][
            _AUTHOR_DIMENSION_RELATIONS[str(row["relation_type"])]
        ].add(str(row["target_id"]))
    for paper_id, authors in paper_authors.items():
        details = paper_context.get(paper_id, {})
        for author_id in authors:
            for key, values in details.items():
                context[author_id][key].update(values)
    return context


def _institution_context(connection: sqlite3.Connection) -> dict[str, dict[str, set[str]]]:
    context: dict[str, dict[str, set[str]]] = defaultdict(
        lambda: {
            "authors": set(), "author_labels": set(),
            "rare_author_labels": set(), "papers": set(),
        }
    )
    author_labels = {
        str(row["node_id"]): normalize_entity_label(str(row["label"] or ""))
        for row in connection.execute(
            "SELECT node_id,label FROM nodes WHERE node_type='author'"
        )
    }
    author_label_frequency = Counter(
        label for label in author_labels.values() if label
    )
    author_papers: dict[str, set[str]] = defaultdict(set)
    for row in connection.execute(
        "SELECT source_id, target_id FROM edges WHERE relation_type='AUTHORED_BY'"
    ):
        author_papers[str(row["target_id"])].add(str(row["source_id"]))
    for row in connection.execute(
        "SELECT source_id, target_id FROM edges WHERE relation_type='AFFILIATED_WITH'"
    ):
        author_id = str(row["source_id"])
        institution_id = str(row["target_id"])
        context[institution_id]["authors"].add(author_id)
        if author_labels.get(author_id):
            context[institution_id]["author_labels"].add(author_labels[author_id])
            if author_label_frequency[author_labels[author_id]] <= 3:
                context[institution_id]["rare_author_labels"].add(
                    author_labels[author_id]
                )
        context[institution_id]["papers"].update(author_papers.get(author_id, set()))
    return context


def _overlap(left: set[str], right: set[str]) -> list[str]:
    return sorted(left & right)


def generate_entity_resolution_candidates(
    db_path: str | Path,
    *,
    entity_types: tuple[str, ...] = ("author", "institution"),
    min_score: float = 0.55,
    max_group_size: int = 30,
    apply: bool = False,
) -> dict[str, Any]:
    requested_types = tuple(dict.fromkeys(entity_types))
    if not requested_types:
        raise ValueError("At least one entity type is required")
    invalid = set(requested_types) - SUPPORTED_ENTITY_TYPES
    if invalid:
        raise ValueError(f"Unsupported entity types: {sorted(invalid)}")
    if not 0.0 <= min_score <= 1.0:
        raise ValueError("min_score must be in [0, 1]")
    if max_group_size < 2:
        raise ValueError("max_group_size must be at least 2")

    connection = _connect(db_path)
    started_at = datetime.now(timezone.utc).isoformat()
    try:
        rows_by_type: dict[str, list[sqlite3.Row]] = {}
        for entity_type in requested_types:
            rows_by_type[entity_type] = connection.execute(
                """
                SELECT node_id, node_type, label, properties_json
                FROM nodes WHERE node_type=? ORDER BY label, node_id
                """,
                (entity_type,),
            ).fetchall()

        author_context = _author_context(connection) if "author" in requested_types else {}
        institution_context = (
            _institution_context(connection) if "institution" in requested_types else {}
        )
        candidates: list[dict[str, Any]] = []
        groups_scanned = 0
        oversized_groups: list[dict[str, Any]] = []
        base_scores = {
            "declared_alias": 0.50,
            "former_name": 0.50,
            "declared_short_name": 0.45,
            "declared_pinyin": 0.45,
            "generated_pinyin": 0.42,
            "latin_label": 0.42,
            "institution_suffix_variant": 0.38,
        }
        for entity_type, rows in rows_by_type.items():
            row_by_id = {str(row["node_id"]): row for row in rows}
            exact_label_frequency = Counter(
                normalize_entity_label(str(row["label"] or "")) for row in rows
            )
            keys_by_id: dict[str, dict[str, set[str]]] = {}
            groups: dict[str, list[str]] = defaultdict(list)
            for row in rows:
                entity_id = str(row["node_id"])
                match_keys = entity_match_keys(
                    entity_type, str(row["label"] or ""), _node_properties(row)
                )
                keys_by_id[entity_id] = match_keys
                for match_key in match_keys:
                    groups[match_key].append(entity_id)

            pair_matches: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(
                lambda: {"keys": set(), "strategies": set()}
            )
            for match_key, entity_ids in sorted(groups.items()):
                unique_ids = sorted(set(entity_ids))
                if len(unique_ids) < 2:
                    continue
                groups_scanned += 1
                if len(unique_ids) > max_group_size:
                    oversized_groups.append(
                        {
                            "entity_type": entity_type,
                            "match_key": match_key,
                            "size": len(unique_ids),
                        }
                    )
                    continue
                for left_index in range(len(unique_ids) - 1):
                    for right_index in range(left_index + 1, len(unique_ids)):
                        left_id = unique_ids[left_index]
                        right_id = unique_ids[right_index]
                        match = pair_matches[(left_id, right_id)]
                        match["keys"].add(match_key)
                        match["strategies"].update(keys_by_id[left_id][match_key])
                        match["strategies"].update(keys_by_id[right_id][match_key])

            for (left_id, right_id), match in sorted(pair_matches.items()):
                left = row_by_id[left_id]
                right = row_by_id[right_id]
                left_props = _node_properties(left)
                right_props = _node_properties(right)
                left_normalized = normalize_entity_label(str(left["label"] or ""))
                right_normalized = normalize_entity_label(str(right["label"] or ""))
                normalized_exact = bool(
                    left_normalized and left_normalized == right_normalized
                )
                same_source_code = bool(
                    left_props.get("source_code")
                    and left_props.get("source_code") == right_props.get("source_code")
                )
                different_source_codes = bool(
                    left_props.get("source_code")
                    and right_props.get("source_code")
                    and left_props.get("source_code") != right_props.get("source_code")
                )
                matching_identifiers, conflicting_identifiers = _identifier_evidence(
                    entity_type, left_props, right_props
                )
                strategies = sorted(match["strategies"])
                label_score = 0.55 if normalized_exact else max(
                    (base_scores.get(strategy, 0.0) for strategy in strategies),
                    default=0.0,
                )
                evidence: dict[str, Any] = {
                    "labels": [str(left["label"]), str(right["label"])],
                    "normalized_label_exact": normalized_exact,
                    "label_match_score": label_score,
                    "matched_keys": sorted(match["keys"])[:10],
                    "match_strategies": strategies,
                    "same_source_code": same_source_code,
                    "different_source_codes": different_source_codes,
                    "matching_external_identifiers": matching_identifiers,
                    "conflicting_external_identifiers": conflicting_identifiers,
                    "exact_label_group_size": (
                        exact_label_frequency[left_normalized] if normalized_exact else 0
                    ),
                    "common_name": bool(
                        normalized_exact and exact_label_frequency[left_normalized] >= 5
                    ),
                }
                score = label_score + (
                    0.35 if same_source_code or matching_identifiers else 0.0
                )
                if entity_type == "author":
                    left_context = author_context.get(left_id, {})
                    right_context = author_context.get(right_id, {})
                    shared_institutions = _overlap(
                        left_context.get("institutions", set()),
                        right_context.get("institutions", set()),
                    )
                    shared_coauthors = _overlap(
                        left_context.get("coauthors", set()),
                        right_context.get("coauthors", set()),
                    )
                    shared_coauthor_labels = _overlap(
                        left_context.get("coauthor_labels", set()),
                        right_context.get("coauthor_labels", set()),
                    )
                    shared_rare_coauthor_labels = _overlap(
                        left_context.get("rare_coauthor_labels", set()),
                        right_context.get("rare_coauthor_labels", set()),
                    )
                    shared_papers = _overlap(
                        left_context.get("papers", set()),
                        right_context.get("papers", set()),
                    )
                    score += 0.2 if shared_institutions else 0.0
                    score += (
                        0.15
                        if shared_coauthors or shared_rare_coauthor_labels
                        else (0.05 if shared_coauthor_labels else 0.0)
                    )
                    score += 0.1 if shared_papers else 0.0
                    shared_dimensions = {
                        key: _overlap(
                            left_context.get(key, set()), right_context.get(key, set())
                        )[:10]
                        for key in _AUTHOR_DIMENSION_RELATIONS.values()
                    }
                    left_years = sorted(
                        int(value) for value in left_context.get("years", set()) if value.isdigit()
                    )
                    right_years = sorted(
                        int(value) for value in right_context.get("years", set()) if value.isdigit()
                    )
                    publication_years = {
                        "left": [left_years[0], left_years[-1]] if left_years else [],
                        "right": [right_years[0], right_years[-1]] if right_years else [],
                    }
                    implausible_year_span = bool(
                        left_years
                        and right_years
                        and max(left_years + right_years) - min(left_years + right_years) > 70
                    )
                    evidence.update(
                        {
                            "shared_institutions": shared_institutions[:10],
                            "shared_coauthors": shared_coauthors[:10],
                            "shared_coauthor_labels": shared_coauthor_labels[:10],
                            "shared_rare_coauthor_labels": shared_rare_coauthor_labels[:10],
                            "shared_papers": shared_papers[:10],
                            "shared_dimensions": shared_dimensions,
                            "publication_year_ranges": publication_years,
                            "implausible_publication_year_span": implausible_year_span,
                        }
                    )
                else:
                    left_context = institution_context.get(left_id, {})
                    right_context = institution_context.get(right_id, {})
                    shared_authors = _overlap(
                        left_context.get("authors", set()),
                        right_context.get("authors", set()),
                    )
                    shared_author_labels = _overlap(
                        left_context.get("author_labels", set()),
                        right_context.get("author_labels", set()),
                    )
                    shared_rare_author_labels = _overlap(
                        left_context.get("rare_author_labels", set()),
                        right_context.get("rare_author_labels", set()),
                    )
                    shared_papers = _overlap(
                        left_context.get("papers", set()),
                        right_context.get("papers", set()),
                    )
                    score += (
                        0.25
                        if shared_authors or shared_rare_author_labels
                        else (0.08 if shared_author_labels else 0.0)
                    )
                    score += 0.1 if shared_papers else 0.0
                    evidence.update(
                        {
                            "shared_authors": shared_authors[:10],
                            "shared_author_labels": shared_author_labels[:10],
                            "shared_rare_author_labels": shared_rare_author_labels[:10],
                            "shared_papers": shared_papers[:10],
                        }
                    )
                hard_conflicts = []
                if conflicting_identifiers:
                    hard_conflicts.append("conflicting_external_identifier")
                if evidence.get("implausible_publication_year_span"):
                    hard_conflicts.append("implausible_publication_year_span")
                evidence["hard_conflicts"] = hard_conflicts
                evidence["advisory_flags"] = [
                    flag
                    for flag, enabled in (
                        ("different_source_codes", different_source_codes),
                        ("common_name", evidence["common_name"]),
                    )
                    if enabled
                ]
                score = round(min(1.0, score), 6)
                if score < min_score:
                    continue
                representative_key = sorted(match["keys"])[0]
                candidates.append(
                    {
                        "candidate_id": _candidate_id(left_id, right_id),
                        "entity_type": entity_type,
                        "left_id": left_id,
                        "right_id": right_id,
                        "normalized_label": representative_key.split(":", 1)[-1],
                        "score": score,
                        "evidence": evidence,
                    }
                )

        report: dict[str, Any] = {
            "schema_version": ENTITY_RESOLUTION_VERSION,
            "applied": apply,
            "entity_types": list(requested_types),
            "groups_scanned": groups_scanned,
            "candidates_found": len(candidates),
            "score_bands": {
                "high_0.9_plus": sum(row["score"] >= 0.9 for row in candidates),
                "medium_0.7_to_0.9": sum(0.7 <= row["score"] < 0.9 for row in candidates),
                "automatic_separation_below_0.7": sum(
                    row["score"] < 0.7 for row in candidates
                ),
            },
            "oversized_groups": oversized_groups[:50],
            "candidates_preview": sorted(
                candidates, key=lambda row: (-row["score"], row["candidate_id"])
            )[:20],
        }
        if not apply:
            return report

        ensure_entity_resolution_schema(connection)
        now = datetime.now(timezone.utc).isoformat()
        connection.execute(
            "CREATE TEMP TABLE current_resolution_candidates(candidate_id TEXT PRIMARY KEY)"
        )
        connection.executemany(
            "INSERT INTO current_resolution_candidates(candidate_id) VALUES (?)",
            [(candidate["candidate_id"],) for candidate in candidates],
        )
        placeholders = ",".join("?" for _ in requested_types)
        stale_ids = [
            str(row[0])
            for row in connection.execute(
                f"""
                SELECT candidate_id FROM entity_resolution_candidates
                WHERE status<>'obsolete'
                  AND entity_type IN ({placeholders})
                  AND NOT EXISTS (
                    SELECT 1 FROM current_resolution_candidates AS current
                    WHERE current.candidate_id=entity_resolution_candidates.candidate_id
                  )
                """,
                requested_types,
            )
        ]
        if stale_ids:
            stale_placeholders = ",".join("?" for _ in stale_ids)
            connection.execute(
                f"DELETE FROM entity_canonical_map WHERE candidate_id IN ({stale_placeholders})",
                stale_ids,
            )
            connection.execute(
                f"DELETE FROM entity_resolution_current_outcomes WHERE candidate_id IN ({stale_placeholders})",
                stale_ids,
            )
        before_obsolete = connection.total_changes
        connection.execute(
            f"""
            UPDATE entity_resolution_candidates
            SET status='obsolete', updated_at=?
            WHERE status<>'obsolete'
              AND entity_type IN ({placeholders})
              AND NOT EXISTS (
                SELECT 1 FROM current_resolution_candidates AS current
                WHERE current.candidate_id=entity_resolution_candidates.candidate_id
              )
            """,
            (now, *requested_types),
        )
        obsoleted = connection.total_changes - before_obsolete
        written = 0
        for candidate in candidates:
            evidence_json = json.dumps(
                candidate["evidence"], ensure_ascii=False, sort_keys=True
            )
            previous = connection.execute(
                """
                SELECT status,evidence_json FROM entity_resolution_candidates
                WHERE candidate_id=?
                """,
                (candidate["candidate_id"],),
            ).fetchone()
            evidence_changed = previous is not None and str(previous["evidence_json"]) != evidence_json
            if evidence_changed and str(previous["status"]) in {"canonicalized", "separated"}:
                connection.execute(
                    "DELETE FROM entity_canonical_map WHERE candidate_id=?",
                    (candidate["candidate_id"],),
                )
                connection.execute(
                    "DELETE FROM entity_resolution_current_outcomes WHERE candidate_id=?",
                    (candidate["candidate_id"],),
                )
            before = connection.total_changes
            connection.execute(
                """
                INSERT INTO entity_resolution_candidates(
                  candidate_id, entity_type, left_id, right_id, normalized_label,
                  score, evidence_json, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT(left_id, right_id) DO UPDATE SET
                  score=excluded.score,
                  evidence_json=excluded.evidence_json,
                  status=CASE
                    WHEN entity_resolution_candidates.status='obsolete' THEN 'pending'
                    WHEN entity_resolution_candidates.evidence_json<>excluded.evidence_json THEN 'pending'
                    ELSE entity_resolution_candidates.status
                  END,
                  updated_at=excluded.updated_at
                """,
                (
                    candidate["candidate_id"],
                    candidate["entity_type"],
                    candidate["left_id"],
                    candidate["right_id"],
                    candidate["normalized_label"],
                    candidate["score"],
                    evidence_json,
                    now,
                    now,
                ),
            )
            written += int(connection.total_changes > before)
        run_id = "entity-resolution-run:" + uuid.uuid4().hex
        connection.execute(
            """
            INSERT INTO entity_resolution_runs VALUES (?, ?, 'completed', ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                ENTITY_RESOLUTION_VERSION,
                json.dumps(requested_types, ensure_ascii=False),
                groups_scanned,
                len(candidates),
                written,
                started_at,
                now,
            ),
        )
        connection.commit()
        report.update(
            {
                "run_id": run_id,
                "candidates_written": written,
                "candidates_obsoleted": obsoleted,
            }
        )
        return report
    finally:
        connection.close()


def _shared_context_counts(evidence: dict[str, Any]) -> dict[str, int]:
    return {
        "institutions": len(evidence.get("shared_institutions") or []),
        "coauthors": max(
            len(evidence.get("shared_coauthors") or []),
            len(evidence.get("shared_coauthor_labels") or []),
        ),
        "rare_coauthors": max(
            len(evidence.get("shared_coauthors") or []),
            len(evidence.get("shared_rare_coauthor_labels") or []),
        ),
        "papers": len(evidence.get("shared_papers") or []),
        "authors": max(
            len(evidence.get("shared_authors") or []),
            len(evidence.get("shared_author_labels") or []),
        ),
        "rare_authors": max(
            len(evidence.get("shared_authors") or []),
            len(evidence.get("shared_rare_author_labels") or []),
        ),
        "dimensions": sum(
            bool(values) for values in (evidence.get("shared_dimensions") or {}).values()
        ),
    }


def _automatic_route(candidate: sqlite3.Row, *, ai_min_score: float) -> tuple[str, str, float]:
    evidence = json.loads(candidate["evidence_json"] or "{}")
    shared = _shared_context_counts(evidence)
    hard_conflicts = list(evidence.get("hard_conflicts") or [])
    if hard_conflicts:
        return "rule_conflict", "stable identifier or implausible time-span conflict", 1.0
    if evidence.get("same_source_code") or evidence.get("matching_external_identifiers"):
        return "rule_strong_identifier", "matching stable source or external identifier", 1.0
    if (
        candidate["entity_type"] == "author"
        and evidence.get("normalized_label_exact")
        and shared["institutions"]
        and shared["rare_coauthors"]
        and not evidence.get("common_name")
    ):
        return (
            "rule_strong_author_context",
            "exact name with independent institution and rare-coauthor evidence",
            0.96,
        )
    if (
        candidate["entity_type"] == "institution"
        and evidence.get("normalized_label_exact")
        and shared["rare_authors"]
        and shared["papers"]
    ):
        return (
            "rule_strong_institution_context",
            "exact name with independent rare-author and publication evidence",
            0.96,
        )
    if float(candidate["score"]) >= ai_min_score:
        return "ai", "medium evidence requires conservative AI adjudication", 0.0
    return "rule_insufficient", "name similarity lacks independent identity evidence", 0.0


def _node_ai_context(
    connection: sqlite3.Connection, entity_id: str, entity_type: str
) -> dict[str, Any]:
    row = connection.execute(
        "SELECT node_id,label,source,properties_json FROM nodes WHERE node_id=?",
        (entity_id,),
    ).fetchone()
    if row is None:
        raise ValueError(f"Candidate entity is missing: {entity_id}")
    try:
        properties = json.loads(row["properties_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        properties = {}
    result: dict[str, Any] = {
        "entity_id": entity_id,
        "label": str(row["label"] or ""),
        "source": str(row["source"] or ""),
        "source_code": properties.get("source_code"),
        "external_identifiers": _normalized_external_identifiers(entity_type, properties),
    }
    if entity_type == "author":
        result["institutions"] = [
            str(item[0])
            for item in connection.execute(
                """
                SELECT DISTINCT institution.label
                FROM edges AS edge JOIN nodes AS institution ON institution.node_id=edge.target_id
                WHERE edge.source_id=? AND edge.relation_type='AFFILIATED_WITH'
                ORDER BY institution.label LIMIT 12
                """,
                (entity_id,),
            )
        ]
        result["papers"] = [
            {"title": str(item[0] or ""), "year": item[1]}
            for item in connection.execute(
                """
                SELECT paper.title,paper.year
                FROM edges AS edge JOIN nodes AS paper ON paper.node_id=edge.source_id
                WHERE edge.target_id=? AND edge.relation_type='AUTHORED_BY'
                ORDER BY paper.year,paper.node_id LIMIT 8
                """,
                (entity_id,),
            )
        ]
        result["coauthors"] = [
            str(item[0])
            for item in connection.execute(
                """
                SELECT DISTINCT coauthor.label
                FROM edges AS own
                JOIN edges AS shared_paper
                  ON shared_paper.source_id=own.source_id
                 AND shared_paper.relation_type='AUTHORED_BY'
                JOIN nodes AS coauthor ON coauthor.node_id=shared_paper.target_id
                WHERE own.target_id=? AND own.relation_type='AUTHORED_BY'
                  AND shared_paper.target_id<>?
                ORDER BY coauthor.label LIMIT 16
                """,
                (entity_id, entity_id),
            )
        ]
    else:
        result["authors"] = [
            str(item[0])
            for item in connection.execute(
                """
                SELECT DISTINCT author.label
                FROM edges AS edge JOIN nodes AS author ON author.node_id=edge.source_id
                WHERE edge.target_id=? AND edge.relation_type='AFFILIATED_WITH'
                ORDER BY author.label LIMIT 16
                """,
                (entity_id,),
            )
        ]
        result["papers"] = [
            {"title": str(item[0] or ""), "year": item[1]}
            for item in connection.execute(
                """
                SELECT DISTINCT paper.title,paper.year
                FROM edges AS affiliation
                JOIN edges AS authorship
                  ON authorship.target_id=affiliation.source_id
                 AND authorship.relation_type='AUTHORED_BY'
                JOIN nodes AS paper ON paper.node_id=authorship.source_id
                WHERE affiliation.target_id=? AND affiliation.relation_type='AFFILIATED_WITH'
                ORDER BY paper.year,paper.node_id LIMIT 8
                """,
                (entity_id,),
            )
        ]
    return result


def _candidate_ai_context(
    connection: sqlite3.Connection, candidate: sqlite3.Row
) -> dict[str, Any]:
    evidence = json.loads(candidate["evidence_json"] or "{}")
    return {
        "candidate_id": str(candidate["candidate_id"]),
        "entity_type": str(candidate["entity_type"]),
        "candidate_score": float(candidate["score"]),
        "left": _node_ai_context(
            connection, str(candidate["left_id"]), str(candidate["entity_type"])
        ),
        "right": _node_ai_context(
            connection, str(candidate["right_id"]), str(candidate["entity_type"])
        ),
        "pair_evidence": evidence,
    }


def _ai_prompt(contexts: list[dict[str, Any]]) -> str:
    return (
        "你是学术知识图谱实体消歧器。判断每组记录是否指向完全相同的真实作者或机构，"
        "不是判断名称或研究内容是否相似。相同拼音、相同姓名、同一机构或相似主题单独都不足以合并；"
        "source_code 属于来源内部编号，不同编号只作提示，不是稳定标识冲突。遇到同名常见姓名、证据冲突、"
        "无法排除不同个体或信息不足时必须选择 insufficient。不得补充输入中没有的事实。\n"
        "只返回一个 JSON 对象，格式严格为："
        '{"decisions":[{"candidate_id":"原值","decision":"same_entity|different_entity|insufficient",'
        '"confidence":0到1之间数字,"rationale":"简短依据","evidence_keys":["使用过的输入字段"]}]}。'
        "必须为每个 candidate_id 返回且仅返回一条，不能遗漏或新增。\n候选数据：\n"
        + json.dumps(contexts, ensure_ascii=False, sort_keys=True)
    )


def _validated_ai_decisions(
    output: dict[str, Any], expected_ids: set[str]
) -> dict[str, dict[str, Any]]:
    rows = output.get("decisions")
    if not isinstance(rows, list):
        raise ValueError("AI output is missing decisions array")
    decisions: dict[str, dict[str, Any]] = {}
    for raw in rows:
        if not isinstance(raw, dict):
            raise ValueError("AI decision must be an object")
        candidate_id = str(raw.get("candidate_id") or "")
        decision = str(raw.get("decision") or "")
        if candidate_id not in expected_ids or candidate_id in decisions:
            raise ValueError("AI output has an unknown or duplicate candidate_id")
        if decision not in {"same_entity", "different_entity", "insufficient"}:
            raise ValueError("AI output has an invalid decision")
        confidence = float(raw.get("confidence"))
        if not 0.0 <= confidence <= 1.0:
            raise ValueError("AI confidence must be between 0 and 1")
        evidence_keys = raw.get("evidence_keys") or []
        if not isinstance(evidence_keys, list) or not all(
            isinstance(item, str) for item in evidence_keys
        ):
            raise ValueError("AI evidence_keys must be an array of strings")
        decisions[candidate_id] = {
            "decision": decision,
            "confidence": confidence,
            "rationale": str(raw.get("rationale") or "")[:1000],
            "evidence_keys": evidence_keys[:30],
        }
    if set(decisions) != expected_ids:
        raise ValueError("AI output omitted one or more candidate IDs")
    return decisions


def _canonical_root(connection: sqlite3.Connection, entity_id: str) -> str:
    row = connection.execute(
        "SELECT canonical_id FROM entity_canonical_map WHERE entity_id=?", (entity_id,)
    ).fetchone()
    return str(row[0]) if row else entity_id


def _automatic_merge_plan(
    connection: sqlite3.Connection, candidate: sqlite3.Row
) -> tuple[bool, str | None, str | None, str]:
    left_id = str(candidate["left_id"])
    right_id = str(candidate["right_id"])
    node_types = {
        str(row["node_id"]): str(row["node_type"])
        for row in connection.execute(
            "SELECT node_id,node_type FROM nodes WHERE node_id IN (?, ?)",
            (left_id, right_id),
        )
    }
    if len(node_types) != 2 or set(node_types.values()) != {str(candidate["entity_type"])}:
        return False, None, None, "candidate node types do not match"
    left_root = _canonical_root(connection, left_id)
    right_root = _canonical_root(connection, right_id)
    if left_root == right_root:
        return True, left_root, None, "records already belong to the same canonical cluster"
    left_members = int(
        connection.execute(
            "SELECT COUNT(*) FROM entity_canonical_map WHERE canonical_id=?", (left_root,)
        ).fetchone()[0]
    )
    right_members = int(
        connection.execute(
            "SELECT COUNT(*) FROM entity_canonical_map WHERE canonical_id=?", (right_root,)
        ).fetchone()[0]
    )
    if left_members and right_members:
        return False, None, None, "AI pair would combine two established canonical clusters"
    if left_members:
        canonical_id, alias_id = left_root, right_root
    elif right_members:
        canonical_id, alias_id = right_root, left_root
    else:
        canonical_id = _preferred_canonical_id(connection, left_root, right_root)
        alias_id = right_root if canonical_id == left_root else left_root
    alias_members = int(
        connection.execute(
            "SELECT COUNT(*) FROM entity_canonical_map WHERE canonical_id=?", (alias_id,)
        ).fetchone()[0]
    )
    if alias_members:
        return False, None, None, "proposed alias is already a canonical cluster root"
    return True, canonical_id, alias_id, "automatic merge passed topology guards"


def _record_automatic_outcome(
    connection: sqlite3.Connection,
    candidate: sqlite3.Row,
    *,
    run_id: str,
    outcome: str,
    resolution_mode: str,
    confidence: float,
    model_name: str,
    model_revision: str,
    response: dict[str, Any],
    request_merge: bool,
) -> dict[str, Any]:
    canonical_id: str | None = None
    alias_id: str | None = None
    if request_merge:
        allowed, canonical_id, alias_id, guard_reason = _automatic_merge_plan(
            connection, candidate
        )
        response = {**response, "topology_guard": guard_reason}
        if not allowed:
            outcome = "insufficient"
            resolution_mode = "separated_topology_guard"
            confidence = 0.0
            request_merge = False
    evidence_json = str(candidate["evidence_json"] or "{}")
    evidence_sha256 = hashlib.sha256(evidence_json.encode("utf-8")).hexdigest()
    now = datetime.now(timezone.utc).isoformat()
    outcome_id = "entity-resolution-outcome:" + uuid.uuid4().hex
    connection.execute(
        """
        INSERT INTO entity_resolution_outcomes(
          outcome_id,candidate_id,run_id,outcome,resolution_mode,confidence,
          canonical_id,alias_id,policy_version,model_name,model_revision,prompt_version,
          evidence_snapshot_json,response_json,evidence_sha256,created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            outcome_id,
            candidate["candidate_id"],
            run_id,
            outcome,
            resolution_mode,
            max(0.0, min(1.0, float(confidence))),
            canonical_id,
            alias_id,
            ENTITY_RESOLUTION_POLICY_VERSION,
            model_name,
            model_revision,
            ENTITY_RESOLUTION_PROMPT_VERSION,
            evidence_json,
            json.dumps(response, ensure_ascii=False, sort_keys=True),
            evidence_sha256,
            now,
        ),
    )
    if request_merge and alias_id is not None and canonical_id is not None:
        connection.execute(
            """
            INSERT INTO entity_canonical_map(
              entity_id,canonical_id,candidate_id,outcome_id,created_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (alias_id, canonical_id, candidate["candidate_id"], outcome_id, now),
        )
    elif not request_merge:
        connection.execute(
            "DELETE FROM entity_canonical_map WHERE candidate_id=?",
            (candidate["candidate_id"],),
        )
    connection.execute(
        """
        INSERT INTO entity_resolution_current_outcomes(candidate_id,outcome_id,updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(candidate_id) DO UPDATE SET
          outcome_id=excluded.outcome_id,updated_at=excluded.updated_at
        """,
        (candidate["candidate_id"], outcome_id, now),
    )
    status = "canonicalized" if request_merge else "separated"
    connection.execute(
        "UPDATE entity_resolution_candidates SET status=?,updated_at=? WHERE candidate_id=?",
        (status, now, candidate["candidate_id"]),
    )
    return {
        "candidate_id": str(candidate["candidate_id"]),
        "outcome_id": outcome_id,
        "outcome": outcome,
        "resolution_mode": resolution_mode,
        "confidence": float(confidence),
        "status": status,
        "canonical_id": canonical_id,
        "alias_id": alias_id,
    }


def resolve_entities_automatically(
    db_path: str | Path,
    *,
    llm_client: JSONLLMClient | None = None,
    ai_min_score: float = 0.7,
    min_ai_confidence: float = 0.9,
    ai_batch_size: int = 8,
    ai_votes: int = 2,
    model_revision: str = "",
    apply: bool = False,
) -> dict[str, Any]:
    """Resolve every pending candidate without a human-review queue."""

    if not 0.0 <= ai_min_score <= 1.0:
        raise ValueError("ai_min_score must be between 0 and 1")
    if not 0.0 <= min_ai_confidence <= 1.0:
        raise ValueError("min_ai_confidence must be between 0 and 1")
    if ai_batch_size < 1 or ai_votes < 1:
        raise ValueError("ai_batch_size and ai_votes must be positive")
    connection = _connect(db_path)
    run_id = ""
    try:
        if not _table_exists(connection, "entity_resolution_candidates"):
            raise ValueError("Entity resolution candidates have not been generated")
        if apply:
            ensure_entity_resolution_schema(connection)
        candidates = connection.execute(
            """
            SELECT * FROM entity_resolution_candidates
            WHERE status='pending' ORDER BY score DESC,candidate_id
            """
        ).fetchall()
        routed = [
            (candidate, *_automatic_route(candidate, ai_min_score=ai_min_score))
            for candidate in candidates
        ]
        route_counts = Counter(route for _, route, _, _ in routed)
        report: dict[str, Any] = {
            "schema_version": ENTITY_RESOLUTION_VERSION,
            "policy_version": ENTITY_RESOLUTION_POLICY_VERSION,
            "prompt_version": ENTITY_RESOLUTION_PROMPT_VERSION,
            "applied": apply,
            "candidates_scanned": len(candidates),
            "route_counts": dict(sorted(route_counts.items())),
            "ai_min_score": ai_min_score,
            "min_ai_confidence": min_ai_confidence,
            "ai_votes": ai_votes,
            "safety_policy": "AI merge requires unanimous high-confidence votes; all uncertainty stays separate",
            "raw_nodes_and_edges_preserved": True,
        }
        if not apply:
            return report
        ai_candidates = [item for item in routed if item[1] == "ai"]
        if ai_candidates and llm_client is None:
            raise ValueError("llm_client is required when medium-evidence candidates exist")
        model_name = str(
            getattr(getattr(llm_client, "config", None), "model", "") or "not_used"
        )
        started_at = datetime.now(timezone.utc).isoformat()
        run_id = "entity-resolution-auto-run:" + uuid.uuid4().hex
        connection.execute(
            """
            INSERT INTO entity_resolution_auto_runs(
              run_id,policy_version,model_name,model_revision,prompt_version,
              min_ai_confidence,ai_votes,status,candidates_scanned,rule_merged,
              ai_scored,ai_merged,separated,errors,started_at,finished_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', ?, 0, 0, 0, 0, 0, ?, NULL)
            """,
            (
                run_id,
                ENTITY_RESOLUTION_POLICY_VERSION,
                model_name,
                model_revision,
                ENTITY_RESOLUTION_PROMPT_VERSION,
                min_ai_confidence,
                ai_votes,
                len(candidates),
                started_at,
            ),
        )
        connection.commit()

        results: list[dict[str, Any]] = []
        errors = 0
        with connection:
            for candidate, route, reason, confidence in routed:
                if route == "ai":
                    continue
                if route.startswith("rule_strong_"):
                    result = _record_automatic_outcome(
                        connection,
                        candidate,
                        run_id=run_id,
                        outcome="canonicalized",
                        resolution_mode=route,
                        confidence=confidence,
                        model_name="rule",
                        model_revision="",
                        response={"reason": reason},
                        request_merge=True,
                    )
                else:
                    result = _record_automatic_outcome(
                        connection,
                        candidate,
                        run_id=run_id,
                        outcome="different_entity" if route == "rule_conflict" else "insufficient",
                        resolution_mode=route,
                        confidence=confidence,
                        model_name="rule",
                        model_revision="",
                        response={"reason": reason},
                        request_merge=False,
                    )
                results.append(result)

        for offset in range(0, len(ai_candidates), ai_batch_size):
            batch_rows = ai_candidates[offset : offset + ai_batch_size]
            batch_candidates = [item[0] for item in batch_rows]
            contexts = [_candidate_ai_context(connection, candidate) for candidate in batch_candidates]
            expected_ids = {str(candidate["candidate_id"]) for candidate in batch_candidates}
            votes_by_candidate: dict[str, list[dict[str, Any]]] = {
                candidate_id: [] for candidate_id in expected_ids
            }
            response_records: list[dict[str, Any]] = []
            def request_vote(vote_index: int) -> tuple[int, Any]:
                return vote_index, llm_client.complete_json(
                    task=f"entity_resolution_vote_{vote_index + 1}",
                    prompt=_ai_prompt(contexts),
                )

            with ThreadPoolExecutor(max_workers=min(4, ai_votes)) as executor:
                futures = {
                    executor.submit(request_vote, vote_index): vote_index
                    for vote_index in range(ai_votes)
                }
                completed_votes: list[tuple[int, Any | None, Exception | None]] = []
                for future in as_completed(futures):
                    vote_index = futures[future]
                    try:
                        _, llm_result = future.result()
                        completed_votes.append((vote_index, llm_result, None))
                    except Exception as exc:
                        completed_votes.append((vote_index, None, exc))

            for vote_index, llm_result, request_error in sorted(completed_votes):
                try:
                    if request_error is not None:
                        raise request_error
                    vote = _validated_ai_decisions(llm_result.output, expected_ids)
                    for candidate_id, decision in vote.items():
                        votes_by_candidate[candidate_id].append(decision)
                    response_records.append(
                        {
                            "vote": vote_index + 1,
                            "model": llm_result.model,
                            "decision_count": len(vote),
                        }
                    )
                except Exception as exc:
                    errors += 1
                    response_records.append(
                        {"vote": vote_index + 1, "error": f"{type(exc).__name__}: {exc}"[:1200]}
                    )

            with connection:
                for candidate in batch_candidates:
                    candidate_id = str(candidate["candidate_id"])
                    votes = votes_by_candidate[candidate_id]
                    vote_decisions = [str(vote["decision"]) for vote in votes]
                    unanimous = len(votes) == ai_votes and len(set(vote_decisions)) == 1
                    if (
                        unanimous
                        and vote_decisions[0] == "same_entity"
                        and min(float(vote["confidence"]) for vote in votes)
                        >= min_ai_confidence
                    ):
                        outcome = "canonicalized"
                        mode = "ai_same"
                        confidence = min(float(vote["confidence"]) for vote in votes)
                        request_merge = True
                    elif unanimous and vote_decisions[0] == "different_entity":
                        outcome = "different_entity"
                        mode = "ai_different"
                        confidence = min(float(vote["confidence"]) for vote in votes)
                        request_merge = False
                    elif unanimous and vote_decisions[0] == "insufficient":
                        outcome = "insufficient"
                        mode = "ai_insufficient"
                        confidence = min(float(vote["confidence"]) for vote in votes)
                        request_merge = False
                    else:
                        outcome = "insufficient"
                        mode = "ai_uncertain" if votes else "ai_unavailable"
                        confidence = 0.0
                        request_merge = False
                    result = _record_automatic_outcome(
                        connection,
                        candidate,
                        run_id=run_id,
                        outcome=outcome,
                        resolution_mode=mode,
                        confidence=confidence,
                        model_name=model_name,
                        model_revision=model_revision,
                        response={
                            "candidate_votes": votes,
                            "batch_responses": response_records,
                            "unanimous": unanimous,
                            "minimum_merge_confidence": min_ai_confidence,
                        },
                        request_merge=request_merge,
                    )
                    results.append(result)

        outcome_counts = dict(Counter(row["outcome"] for row in results))
        mode_counts = dict(Counter(row["resolution_mode"] for row in results))
        rule_merged = sum(
            row["status"] == "canonicalized" and row["resolution_mode"].startswith("rule_")
            for row in results
        )
        ai_merged = sum(row["resolution_mode"] == "ai_same" for row in results)
        separated = sum(row["status"] == "separated" for row in results)
        finished_at = datetime.now(timezone.utc).isoformat()
        connection.execute(
            """
            UPDATE entity_resolution_auto_runs
            SET status='completed',rule_merged=?,ai_scored=?,ai_merged=?,separated=?,
                errors=?,finished_at=? WHERE run_id=?
            """,
            (
                rule_merged,
                len(ai_candidates),
                ai_merged,
                separated,
                errors,
                finished_at,
                run_id,
            ),
        )
        connection.commit()
        report.update(
            {
                "run_id": run_id,
                "model_name": model_name,
                "model_revision": model_revision,
                "outcome_counts": outcome_counts,
                "resolution_mode_counts": mode_counts,
                "canonicalized": sum(row["status"] == "canonicalized" for row in results),
                "separated": separated,
                "errors": errors,
                "finished_at": finished_at,
            }
        )
        return report
    except Exception:
        if run_id:
            connection.execute(
                """
                UPDATE entity_resolution_auto_runs SET status='failed',finished_at=?
                WHERE run_id=? AND status='running'
                """,
                (datetime.now(timezone.utc).isoformat(), run_id),
            )
            connection.commit()
        raise
    finally:
        connection.close()


def entity_resolution_status(db_path: str | Path, *, limit: int = 20) -> dict[str, Any]:
    connection = _connect(db_path, read_only=True)
    try:
        if not _table_exists(connection, "entity_resolution_candidates"):
            return {
                "schema_version": ENTITY_RESOLUTION_VERSION,
                "available": False,
                "candidate_counts": {},
                "canonical_links": 0,
                "canonical_clusters": 0,
                "operational_views": False,
                "outcome_counts": {},
                "resolution_mode_counts": {},
                "latest_auto_run": None,
                "recent_outcomes": [],
            }
        counts = {
            row["status"]: int(row["total"])
            for row in connection.execute(
                "SELECT status, COUNT(*) AS total FROM entity_resolution_candidates GROUP BY status"
            )
        }
        outcome_counts: dict[str, int] = {}
        resolution_mode_counts: dict[str, int] = {}
        recent_outcomes: list[dict[str, Any]] = []
        if _table_exists(connection, "entity_resolution_outcomes"):
            outcome_counts = {
                str(row["outcome"]): int(row["total"])
                for row in connection.execute(
                    """
                    SELECT outcome.outcome,COUNT(*) AS total
                    FROM entity_resolution_current_outcomes AS current
                    JOIN entity_resolution_outcomes AS outcome
                      ON outcome.outcome_id=current.outcome_id
                    JOIN entity_resolution_candidates AS candidate
                      ON candidate.candidate_id=current.candidate_id
                    WHERE candidate.status<>'obsolete'
                    GROUP BY outcome.outcome
                    """
                )
            }
            resolution_mode_counts = {
                str(row["resolution_mode"]): int(row["total"])
                for row in connection.execute(
                    """
                    SELECT outcome.resolution_mode,COUNT(*) AS total
                    FROM entity_resolution_current_outcomes AS current
                    JOIN entity_resolution_outcomes AS outcome
                      ON outcome.outcome_id=current.outcome_id
                    JOIN entity_resolution_candidates AS candidate
                      ON candidate.candidate_id=current.candidate_id
                    WHERE candidate.status<>'obsolete'
                    GROUP BY outcome.resolution_mode
                    """
                )
            }
            recent_outcomes = [
                dict(row)
                for row in connection.execute(
                    """
                    SELECT candidate.candidate_id,candidate.entity_type,
                           left_node.label AS left_label,right_node.label AS right_label,
                           outcome.outcome,outcome.resolution_mode,outcome.confidence,
                           outcome.model_name,outcome.created_at
                    FROM entity_resolution_current_outcomes AS current
                    JOIN entity_resolution_outcomes AS outcome
                      ON outcome.outcome_id=current.outcome_id
                    JOIN entity_resolution_candidates AS candidate
                      ON candidate.candidate_id=current.candidate_id
                    JOIN nodes AS left_node ON left_node.node_id=candidate.left_id
                    JOIN nodes AS right_node ON right_node.node_id=candidate.right_id
                    WHERE candidate.status<>'obsolete'
                    ORDER BY outcome.created_at DESC,outcome.outcome_id DESC LIMIT ?
                    """,
                    (max(1, min(100, int(limit))),),
                )
            ]
        latest_auto_run = None
        if _table_exists(connection, "entity_resolution_auto_runs"):
            latest = connection.execute(
                """
                SELECT run_id,policy_version,model_name,model_revision,prompt_version,
                       min_ai_confidence,ai_votes,status,candidates_scanned,rule_merged,
                       ai_scored,ai_merged,separated,errors,started_at,finished_at
                FROM entity_resolution_auto_runs ORDER BY started_at DESC LIMIT 1
                """
            ).fetchone()
            latest_auto_run = dict(latest) if latest else None
        canonical_links = int(
            connection.execute("SELECT COUNT(*) FROM entity_canonical_map").fetchone()[0]
        )
        canonical_clusters = int(
            connection.execute(
                "SELECT COUNT(DISTINCT canonical_id) FROM entity_canonical_map"
            ).fetchone()[0]
        )
        raw_entity_counts = {
            str(row["node_type"]): int(row["total"])
            for row in connection.execute(
                """
                SELECT node_type,COUNT(*) AS total FROM nodes
                WHERE node_type IN ('author','institution') GROUP BY node_type
                """
            )
        }
        alias_counts = {
            str(row["node_type"]): int(row["total"])
            for row in connection.execute(
                """
                SELECT node.node_type,COUNT(*) AS total
                FROM entity_canonical_map AS mapping
                JOIN nodes AS node ON node.node_id=mapping.entity_id
                GROUP BY node.node_type
                """
            )
        }
        resolved_entity_counts = {
            entity_type: total - alias_counts.get(entity_type, 0)
            for entity_type, total in raw_entity_counts.items()
        }
        return {
            "schema_version": ENTITY_RESOLUTION_VERSION,
            "available": True,
            "candidate_counts": counts,
            "canonical_links": canonical_links,
            "canonical_clusters": canonical_clusters,
            "cluster_members": canonical_links + canonical_clusters,
            "raw_entity_counts": raw_entity_counts,
            "resolved_entity_counts": resolved_entity_counts,
            "operational_views": all(
                _view_exists(connection, name)
                for name in (
                    "entity_resolved_members",
                    "entity_resolved_edges",
                    "entity_resolved_edge_groups",
                )
            ),
            "outcome_counts": outcome_counts,
            "resolution_mode_counts": resolution_mode_counts,
            "latest_auto_run": latest_auto_run,
            "recent_outcomes": recent_outcomes,
            "policy": {
                "automatic_merge": True,
                "human_review": False,
                "ai_unanimous_votes_required": 2,
                "minimum_ai_merge_confidence": 0.9,
                "uncertainty_action": "keep_separate",
                "raw_nodes_and_edges_preserved": True,
            },
        }
    finally:
        connection.close()


def entity_resolution_cluster_detail(
    db_path: str | Path,
    entity_id: str,
    *,
    member_limit: int = 100,
    connection: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Describe the canonical cluster used by operational graph reads."""

    owns_connection = connection is None
    active = connection or _connect(db_path, read_only=True)
    try:
        node = active.execute(
            """
            SELECT node_id,node_type,label,title,year,source,source_url,properties_json
            FROM nodes WHERE node_id=?
            """,
            (entity_id,),
        ).fetchone()
        if node is None:
            raise ValueError(f"Entity not found: {entity_id}")
        annotation = entity_resolution_annotations(active, [entity_id])[entity_id]
        canonical_id = str(annotation["canonical_id"])
        limit = max(1, min(500, int(member_limit)))
        has_map = _table_exists(active, "entity_canonical_map")
        all_member_ids = [canonical_id]
        if has_map:
            all_member_ids.extend(
                str(row[0])
                for row in active.execute(
                    "SELECT entity_id FROM entity_canonical_map WHERE canonical_id=? ORDER BY entity_id",
                    (canonical_id,),
                )
            )
            member_rows = active.execute(
                """
                WITH member_ids AS (
                  SELECT ? AS entity_id
                  UNION
                  SELECT entity_id FROM entity_canonical_map WHERE canonical_id=?
                ), degrees AS (
                  SELECT node_id,SUM(total) AS degree FROM (
                    SELECT source_id AS node_id,COUNT(*) AS total
                    FROM edges WHERE source_id IN (SELECT entity_id FROM member_ids)
                    GROUP BY source_id
                    UNION ALL
                    SELECT target_id AS node_id,COUNT(*) AS total
                    FROM edges WHERE target_id IN (SELECT entity_id FROM member_ids)
                    GROUP BY target_id
                  ) GROUP BY node_id
                )
                SELECT node.node_id,node.node_type,node.label,node.source,node.source_url,
                       node.properties_json,COALESCE(degrees.degree,0) AS raw_degree,
                       CASE WHEN node.node_id=? THEN 1 ELSE 0 END AS is_canonical
                FROM member_ids
                JOIN nodes AS node ON node.node_id=member_ids.entity_id
                LEFT JOIN degrees ON degrees.node_id=node.node_id
                ORDER BY is_canonical DESC,raw_degree DESC,node.label,node.node_id
                LIMIT ?
                """,
                (canonical_id, canonical_id, canonical_id, limit),
            ).fetchall()
        else:
            member_rows = active.execute(
                """
                SELECT node_id,node_type,label,source,source_url,properties_json,
                       0 AS raw_degree,1 AS is_canonical
                FROM nodes WHERE node_id=?
                """,
                (canonical_id,),
            ).fetchall()
        members: list[dict[str, Any]] = []
        for row in member_rows:
            member = dict(row)
            member["is_canonical"] = bool(member["is_canonical"])
            try:
                properties = json.loads(member.pop("properties_json") or "{}")
            except (TypeError, json.JSONDecodeError):
                properties = {}
            member["source_code"] = properties.get("source_code")
            member["external_identifiers"] = _normalized_external_identifiers(
                str(member["node_type"]), properties
            )
            members.append(member)
        member_ids = all_member_ids
        raw_relation_summary: list[dict[str, Any]] = []
        if member_ids:
            placeholders = ",".join("?" for _ in member_ids)
            raw_relation_summary = [
                dict(row)
                for row in active.execute(
                    f"""
                    SELECT relation_type,direction,COUNT(*) AS total FROM (
                      SELECT relation_type,'out' AS direction FROM edges
                      WHERE source_id IN ({placeholders})
                      UNION ALL
                      SELECT relation_type,'in' AS direction FROM edges
                      WHERE target_id IN ({placeholders})
                    ) GROUP BY relation_type,direction
                    ORDER BY total DESC,relation_type,direction
                    """,
                    (*member_ids, *member_ids),
                )
            ]
        resolution_links: list[dict[str, Any]] = []
        if has_map and "outcome_id" in _table_columns(active, "entity_canonical_map"):
            resolution_links = [
                dict(row)
                for row in active.execute(
                    """
                    SELECT mapping.entity_id,mapping.canonical_id,mapping.candidate_id,
                           outcome.resolution_mode,outcome.confidence,outcome.policy_version,
                           outcome.model_name,outcome.model_revision,outcome.created_at
                    FROM entity_canonical_map AS mapping
                    JOIN entity_resolution_outcomes AS outcome
                      ON outcome.outcome_id=mapping.outcome_id
                    WHERE mapping.canonical_id=?
                    ORDER BY outcome.created_at,mapping.entity_id
                    """,
                    (canonical_id,),
                )
            ]
        canonical = next(
            (member for member in members if member["node_id"] == canonical_id),
            members[0],
        )
        return {
            "schema_version": ENTITY_RESOLUTION_VERSION,
            "available": has_map,
            "selected_id": entity_id,
            "selected_label": str(node["label"] or ""),
            "entity_type": str(node["node_type"]),
            "canonical_id": canonical_id,
            "canonical_label": canonical.get("label", annotation["canonical_label"]),
            "is_alias": bool(annotation["is_alias"]),
            "cluster_size": int(annotation["cluster_size"]),
            "members": members,
            "resolution_links": resolution_links,
            "raw_relation_summary": raw_relation_summary,
            "policy": {
                "raw_nodes_and_edges_preserved": True,
                "read_through_canonical_mapping": True,
                "automatic_merge": True,
                "human_review": False,
                "uncertainty_action": "keep_separate",
            },
        }
    finally:
        if owns_connection:
            active.close()


def sync_entity_resolution_to_neo4j(
    db_path: str | Path,
    client: Any,
    *,
    batch_size: int = 500,
    apply: bool = False,
) -> dict[str, Any]:
    """Mirror canonical metadata onto Neo4j nodes without changing graph topology."""

    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    connection = _connect(db_path, read_only=True)
    try:
        has_map = _table_exists(connection, "entity_canonical_map")
        map_join = (
            "LEFT JOIN entity_canonical_map AS mapping ON mapping.entity_id=node.node_id"
            if has_map
            else "LEFT JOIN (SELECT NULL AS entity_id,NULL AS canonical_id) AS mapping ON 0"
        )
        cluster_cte = (
            "SELECT canonical_id,COUNT(*) + 1 AS cluster_size "
            "FROM entity_canonical_map GROUP BY canonical_id"
            if has_map
            else "SELECT NULL AS canonical_id,1 AS cluster_size WHERE 0"
        )
        rows = [
            dict(row)
            for row in connection.execute(
                f"""
                WITH clusters AS ({cluster_cte})
                SELECT node.node_id,node.node_type,
                       COALESCE(mapping.canonical_id,node.node_id) AS canonical_id,
                       COALESCE(clusters.cluster_size,1) AS cluster_size,
                       CASE
                         WHEN mapping.entity_id IS NOT NULL THEN 'alias'
                         WHEN clusters.canonical_id IS NOT NULL THEN 'canonical'
                         ELSE 'singleton'
                       END AS resolution_role
                FROM nodes AS node
                {map_join}
                LEFT JOIN clusters
                  ON clusters.canonical_id=COALESCE(mapping.canonical_id,node.node_id)
                WHERE node.node_type IN ('author','institution')
                ORDER BY node.node_type,node.node_id
                """
            )
        ]
    finally:
        connection.close()
    report: dict[str, Any] = {
        "schema_version": ENTITY_RESOLUTION_VERSION,
        "applied": apply,
        "nodes_prepared": len(rows),
        "aliases": sum(row["resolution_role"] == "alias" for row in rows),
        "canonical_clusters": sum(
            row["resolution_role"] == "canonical" for row in rows
        ),
        "batch_size": batch_size,
        "topology_unchanged": True,
    }
    if not apply:
        return report
    statement = """
    UNWIND $rows AS row
    MATCH (node:Entity {node_id: row.node_id})
    SET node.canonical_id=row.canonical_id,
        node.entity_resolution_role=row.resolution_role,
        node.entity_resolution_cluster_size=toInteger(row.cluster_size),
        node.entity_resolution_version=$schema_version
    """
    for offset in range(0, len(rows), batch_size):
        client.query(
            statement,
            {
                "rows": rows[offset : offset + batch_size],
                "schema_version": ENTITY_RESOLUTION_VERSION,
            },
        )
    verification = client.rows(
        """
        MATCH (node:Entity)
        WHERE node.node_type IN ['author','institution']
        RETURN count(node) AS supported_nodes,
               count(node.canonical_id) AS annotated_nodes,
               sum(CASE WHEN node.entity_resolution_role='alias' THEN 1 ELSE 0 END) AS aliases,
               sum(CASE WHEN node.entity_resolution_role='canonical' THEN 1 ELSE 0 END) AS canonical_clusters
        """
    )[0]
    report["neo4j_verification"] = {
        key: int(value or 0) for key, value in verification.items()
    }
    report["verified"] = (
        report["neo4j_verification"]["annotated_nodes"] == len(rows)
        and report["neo4j_verification"]["aliases"] == report["aliases"]
    )
    return report
