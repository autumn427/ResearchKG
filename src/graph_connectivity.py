from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


DIRECT_FEATURE_WEIGHTS = {
    "AUTHORED_BY": 4.0,
    "CITES": 3.5,
    "USES_METHOD": 3.0,
    "HAS_LINEAGE_LABEL": 3.0,
    "BELONGS_TO_SCHOOL": 2.5,
    "HAS_TOPIC": 2.5,
    "IN_FIELD": 2.0,
    "HAS_INNOVATION_TYPE": 2.0,
    "APPLIES_TO_INDUSTRY": 1.5,
    "PUBLISHED_IN": 0.8,
}
INSTITUTION_FEATURE_WEIGHT = 1.2
DIRECT_CITATION_WEIGHT = 10.0
LEXICAL_STOP_SUBSTRINGS = frozenset(
    {"分析", "机制", "路径", "问题", "实现", "视角", "研究", "理论", "基于"}
)


class _DisjointSet:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))
        self.component_size = [1] * size

    def find(self, item: int) -> int:
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, left: int, right: int) -> None:
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root == right_root:
            return
        if self.component_size[left_root] < self.component_size[right_root]:
            left_root, right_root = right_root, left_root
        self.parent[right_root] = left_root
        self.component_size[left_root] += self.component_size[right_root]


def _connect(db_path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if read_only:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    else:
        connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def _table_exists(connection: sqlite3.Connection, table_name: str) -> bool:
    return (
        connection.execute(
            "SELECT 1 FROM sqlite_master WHERE name = ? AND type IN ('table', 'view')",
            (table_name,),
        ).fetchone()
        is not None
    )


def optimize_entity_database(db_path: str | Path) -> dict[str, Any]:
    """Add idempotent query indexes and a bounded Chinese-friendly paper text index."""

    path = Path(db_path)
    connection = _connect(path)
    fts_enabled = False
    fts_rows = 0
    fts_error = ""
    try:
        if not _table_exists(connection, "nodes") or not _table_exists(connection, "edges"):
            raise ValueError("Entity graph database must contain nodes and edges tables")

        connection.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_nodes_type_label
                ON nodes(node_type, label);
            CREATE INDEX IF NOT EXISTS idx_edges_source_relation_target
                ON edges(source_id, relation_type, target_id);
            CREATE INDEX IF NOT EXISTS idx_edges_target_relation_source
                ON edges(target_id, relation_type, source_id);
            """
        )
        connection.commit()

        try:
            connection.execute("SAVEPOINT rebuild_paper_fts")
            connection.execute("DROP TABLE IF EXISTS paper_fts")
            connection.execute(
                """
                CREATE VIRTUAL TABLE paper_fts USING fts5(
                    node_id UNINDEXED,
                    title,
                    abstract,
                    tokenize='trigram'
                )
                """
            )
            paper_rows = connection.execute(
                """
                SELECT node_id, COALESCE(title, label) AS title, properties_json
                FROM nodes
                WHERE node_type = 'paper'
                ORDER BY node_id
                """
            )

            def indexed_papers() -> Any:
                for row in paper_rows:
                    try:
                        properties = json.loads(row["properties_json"] or "{}")
                    except (TypeError, json.JSONDecodeError):
                        properties = {}
                    abstract = str(properties.get("abstract") or "")[:1200]
                    yield row["node_id"], row["title"] or "", abstract

            connection.executemany(
                "INSERT INTO paper_fts(node_id, title, abstract) VALUES (?, ?, ?)",
                indexed_papers(),
            )
            connection.execute("INSERT INTO paper_fts(paper_fts) VALUES ('optimize')")
            fts_rows = connection.execute("SELECT COUNT(*) FROM paper_fts").fetchone()[0]
            connection.execute("RELEASE rebuild_paper_fts")
            fts_enabled = True
        except sqlite3.OperationalError as exc:
            connection.execute("ROLLBACK TO rebuild_paper_fts")
            connection.execute("RELEASE rebuild_paper_fts")
            fts_error = str(exc)

        connection.execute("ANALYZE")
        connection.execute("PRAGMA optimize")
        connection.commit()
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        indexes = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index' ORDER BY name"
            )
        ]
        return {
            "integrity_check": integrity,
            "composite_indexes": [
                name
                for name in indexes
                if name
                in {
                    "idx_nodes_type_label",
                    "idx_edges_source_relation_target",
                    "idx_edges_target_relation_source",
                }
            ],
            "paper_fts_enabled": fts_enabled,
            "paper_fts_rows": fts_rows,
            "paper_fts_error": fts_error,
            "database_bytes": path.stat().st_size,
        }
    finally:
        connection.close()


def audit_entity_graph(db_path: str | Path) -> dict[str, Any]:
    """Return structural connectivity facts without treating metadata links as lineage."""

    connection = _connect(db_path, read_only=True)
    try:
        integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
        node_rows = connection.execute(
            "SELECT node_id, node_type, label FROM nodes ORDER BY node_id"
        ).fetchall()
        edge_rows = connection.execute(
            "SELECT source_id, target_id, relation_type FROM edges ORDER BY edge_id"
        ).fetchall()
    finally:
        connection.close()

    node_ids = [row["node_id"] for row in node_rows]
    node_types = [row["node_type"] for row in node_rows]
    node_labels = [row["label"] for row in node_rows]
    node_index = {node_id: index for index, node_id in enumerate(node_ids)}
    disjoint_set = _DisjointSet(len(node_rows))
    degree = [0] * len(node_rows)
    indegree = [0] * len(node_rows)
    outdegree = [0] * len(node_rows)
    dangling_edges = 0
    self_loops = 0
    relation_counts: Counter[str] = Counter()
    relation_papers: dict[str, set[str]] = defaultdict(set)
    edge_triples: Counter[tuple[str, str, str]] = Counter()
    direct_paper_edges = 0

    for edge in edge_rows:
        source_id = edge["source_id"]
        target_id = edge["target_id"]
        relation_type = edge["relation_type"]
        relation_counts[relation_type] += 1
        edge_triples[(source_id, target_id, relation_type)] += 1
        if source_id not in node_index or target_id not in node_index:
            dangling_edges += 1
            continue
        source = node_index[source_id]
        target = node_index[target_id]
        if source == target:
            self_loops += 1
        disjoint_set.union(source, target)
        degree[source] += 1
        degree[target] += 1
        outdegree[source] += 1
        indegree[target] += 1
        if node_types[source] == "paper":
            relation_papers[relation_type].add(source_id)
        if node_types[source] == "paper" and node_types[target] == "paper":
            direct_paper_edges += 1

    components: dict[int, list[int]] = defaultdict(list)
    for index in range(len(node_rows)):
        components[disjoint_set.find(index)].append(index)
    ordered_components = sorted(components.values(), key=lambda rows: (-len(rows), rows[0]))
    largest = ordered_components[0] if ordered_components else []
    paper_count = sum(node_type == "paper" for node_type in node_types)
    largest_papers = sum(node_types[index] == "paper" for index in largest)
    outside_giant_papers = [
        {"node_id": node_ids[index], "label": node_labels[index]}
        for component in ordered_components[1:]
        for index in component
        if node_types[index] == "paper"
    ]
    duplicate_groups = sum(count > 1 for count in edge_triples.values())
    duplicate_extra_edges = sum(max(0, count - 1) for count in edge_triples.values())

    return {
        "integrity_check": integrity,
        "nodes": len(node_rows),
        "edges": len(edge_rows),
        "node_counts": dict(sorted(Counter(node_types).items())),
        "relation_counts": dict(sorted(relation_counts.items())),
        "integrity": {
            "dangling_edges": dangling_edges,
            "self_loops": self_loops,
            "duplicate_source_target_relation_groups": duplicate_groups,
            "duplicate_extra_edges": duplicate_extra_edges,
        },
        "weak_connectivity": {
            "components": len(ordered_components),
            "isolated_nodes": sum(value == 0 for value in degree),
            "largest_nodes": len(largest),
            "largest_nodes_pct": round(100 * len(largest) / len(node_rows), 3) if node_rows else 0.0,
            "largest_papers": largest_papers,
            "largest_papers_pct": round(100 * largest_papers / paper_count, 3) if paper_count else 0.0,
            "component_sizes": [len(component) for component in ordered_components[:20]],
            "outside_giant_papers": outside_giant_papers,
        },
        "directed_structure": {
            "zero_indegree_by_type": dict(
                sorted(Counter(node_types[index] for index, value in enumerate(indegree) if value == 0).items())
            ),
            "zero_outdegree_by_type": dict(
                sorted(Counter(node_types[index] for index, value in enumerate(outdegree) if value == 0).items())
            ),
            "direct_paper_to_paper_edges": direct_paper_edges,
        },
        "paper_relation_coverage": {
            relation: {
                "papers": len(papers),
                "coverage_pct": round(100 * len(papers) / paper_count, 3) if paper_count else 0.0,
            }
            for relation, papers in sorted(relation_papers.items())
        },
    }


def _feature_candidates(
    connection: sqlite3.Connection,
    feature_id: str,
    relation_type: str,
) -> list[str]:
    if relation_type == "AFFILIATED_WITH":
        rows = connection.execute(
            """
            SELECT DISTINCT paper_edge.source_id AS paper_id
            FROM edges AS affiliation
            JOIN edges AS paper_edge
              ON paper_edge.target_id = affiliation.source_id
             AND paper_edge.relation_type = 'AUTHORED_BY'
            JOIN nodes AS paper
              ON paper.node_id = paper_edge.source_id
             AND paper.node_type = 'paper'
            WHERE affiliation.target_id = ?
              AND affiliation.relation_type = 'AFFILIATED_WITH'
            ORDER BY paper_edge.source_id
            """,
            (feature_id,),
        ).fetchall()
    else:
        rows = connection.execute(
            """
            SELECT DISTINCT edge.source_id AS paper_id
            FROM edges AS edge
            JOIN nodes AS paper
              ON paper.node_id = edge.source_id
             AND paper.node_type = 'paper'
            WHERE edge.target_id = ? AND edge.relation_type = ?
            ORDER BY edge.source_id
            """,
            (feature_id, relation_type),
        ).fetchall()
    return [row["paper_id"] for row in rows]


def _normalized_characters(value: str, max_characters: int = 1200) -> str:
    return re.sub(r"[^\w\u3400-\u9fff]+", "", value.casefold())[:max_characters]


def _character_ngrams(value: str, size: int = 3) -> set[str]:
    text = _normalized_characters(value)
    if len(text) < size:
        return set()
    return {text[index : index + size] for index in range(len(text) - size + 1)}


def _ordered_character_ngrams(value: str, size: int = 3) -> list[str]:
    text = _normalized_characters(value)
    if len(text) < size:
        return []
    return list(dict.fromkeys(text[index : index + size] for index in range(len(text) - size + 1)))


def _dice(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return 2.0 * len(left & right) / (len(left) + len(right))


def _term_document_frequencies(
    connection: sqlite3.Connection,
    terms: list[str],
) -> dict[str, int]:
    connection.execute(
        "CREATE VIRTUAL TABLE IF NOT EXISTS temp.paper_fts_vocab "
        "USING fts5vocab('main', 'paper_fts', 'row')"
    )
    frequencies: dict[str, int] = {}
    unique_terms = list(dict.fromkeys(terms))
    for offset in range(0, len(unique_terms), 400):
        chunk = unique_terms[offset : offset + 400]
        placeholders = ",".join("?" for _ in chunk)
        for row in connection.execute(
            f"SELECT term, doc FROM temp.paper_fts_vocab WHERE term IN ({placeholders})",
            chunk,
        ):
            frequencies[row["term"]] = int(row["doc"])
    return frequencies


def _select_informative_terms(
    terms: list[str],
    frequencies: dict[str, int],
    *,
    max_document_frequency: int,
    limit: int,
) -> list[str]:
    eligible = [
        (frequencies.get(term, 0), position, term)
        for position, term in enumerate(terms)
        if len(term) == 3
        and not term.isdigit()
        and not any(stop in term for stop in LEXICAL_STOP_SUBSTRINGS)
        and 1 < frequencies.get(term, 0) <= max_document_frequency
    ]
    eligible.sort()
    return [term for _, _, term in eligible[:limit]]


def _add_text_candidates(
    connection: sqlite3.Connection,
    source: sqlite3.Row,
    candidates: dict[str, dict[str, Any]],
    *,
    result_limit: int,
) -> None:
    if not _table_exists(connection, "paper_fts"):
        return
    try:
        source_properties = json.loads(source["properties_json"] or "{}")
    except (TypeError, json.JSONDecodeError):
        source_properties = {}
    source_title = source["title"] or source["label"] or ""
    source_abstract = str(source_properties.get("abstract") or "")
    title_terms = _ordered_character_ngrams(source_title)
    abstract_terms = _ordered_character_ngrams(source_abstract)
    try:
        frequencies = _term_document_frequencies(connection, [*title_terms, *abstract_terms])
    except sqlite3.OperationalError:
        return
    total_documents = connection.execute("SELECT COUNT(*) FROM paper_fts").fetchone()[0]
    max_document_frequency = max(200, round(total_documents * 0.02))
    selected_title_terms = _select_informative_terms(
        title_terms,
        frequencies,
        max_document_frequency=max_document_frequency,
        limit=14,
    )
    selected_abstract_terms = _select_informative_terms(
        abstract_terms,
        frequencies,
        max_document_frequency=max_document_frequency,
        limit=24,
    )
    selected_title_term_set = set(selected_title_terms)
    selected_abstract_terms = [term for term in selected_abstract_terms if term not in selected_title_term_set]
    terms = list(dict.fromkeys([*selected_title_terms, *selected_abstract_terms]))
    if not terms:
        return
    match_query = " OR ".join(f'"{term}"' for term in terms)
    try:
        matches = connection.execute(
            """
            SELECT search.node_id, node.label, node.title, node.properties_json,
                   bm25(paper_fts, 0.0, 5.0, 1.0) AS text_rank
            FROM paper_fts AS search
            JOIN nodes AS node ON node.node_id = search.node_id
            WHERE paper_fts MATCH ? AND search.node_id <> ?
            ORDER BY text_rank, search.node_id
            LIMIT ?
            """,
            (match_query, source["node_id"], max(200, result_limit * 40)),
        ).fetchall()
    except sqlite3.OperationalError:
        return

    source_title_grams = _character_ngrams(source_title)
    source_abstract_grams = _character_ngrams(source_abstract)
    term_weights = {
        term: math.log2((total_documents + 1) / frequencies[term])
        for term in terms
    }
    title_query_weight = sum(term_weights[term] for term in selected_title_terms)
    abstract_query_weight = sum(term_weights[term] for term in selected_abstract_terms)
    for match in matches:
        try:
            properties = json.loads(match["properties_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            properties = {}
        candidate_title_grams = _character_ngrams(match["title"] or match["label"] or "")
        candidate_abstract_grams = _character_ngrams(str(properties.get("abstract") or ""))
        candidate_grams = candidate_title_grams | candidate_abstract_grams
        shared_terms = [term for term in terms if term in candidate_grams]
        if not shared_terms:
            continue
        title_shared_weight = sum(
            term_weights[term] for term in selected_title_terms if term in candidate_grams
        )
        abstract_shared_weight = sum(
            term_weights[term] for term in selected_abstract_terms if term in candidate_grams
        )
        title_coverage = title_shared_weight / title_query_weight if title_query_weight else 0.0
        abstract_coverage = abstract_shared_weight / abstract_query_weight if abstract_query_weight else 0.0
        rarest_shared_frequency = min(frequencies[term] for term in shared_terms)
        rarity_bonus = 0.5 * max(term_weights[term] for term in shared_terms) / max(term_weights.values())
        contribution = 6.0 * title_coverage + 4.0 * abstract_coverage + rarity_bonus
        if contribution < 0.6:
            continue
        if len(shared_terms) < 2 and rarest_shared_frequency > 5:
            continue
        title_similarity = _dice(source_title_grams, candidate_title_grams)
        abstract_similarity = _dice(
            source_abstract_grams,
            candidate_abstract_grams,
        )
        entry = candidates.setdefault(match["node_id"], {"score": 0.0, "explanations": []})
        entry["score"] += contribution
        entry["explanations"].append(
            {
                "feature_type": "lexical_similarity",
                "title_similarity": round(title_similarity, 4),
                "abstract_similarity": round(abstract_similarity, 4),
                "weighted_title_coverage": round(title_coverage, 4),
                "weighted_abstract_coverage": round(abstract_coverage, 4),
                "shared_trigrams": shared_terms[:12],
                "contribution": round(contribution, 6),
            }
        )


def find_related_papers(
    db_path: str | Path,
    paper_id: str,
    limit: int = 10,
    *,
    max_feature_degree: int = 2000,
    include_text: bool = True,
    connection: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    """Rank papers by shared, evidence-backed metadata and optional lexical similarity."""

    if limit < 1:
        return []
    if max_feature_degree < 2:
        raise ValueError("max_feature_degree must be at least 2")
    owns_connection = connection is None
    if connection is None:
        connection = _connect(db_path, read_only=True)
    try:
        source = connection.execute(
            """
            SELECT node_id, node_type, label, title, properties_json
            FROM nodes WHERE node_id = ?
            """,
            (paper_id,),
        ).fetchone()
        if source is None or source["node_type"] != "paper":
            raise ValueError(f"Paper node not found: {paper_id}")
        total_papers = connection.execute(
            "SELECT COUNT(*) FROM nodes WHERE node_type = 'paper'"
        ).fetchone()[0]
        direct_features = connection.execute(
            """
            SELECT edge.target_id AS feature_id, edge.relation_type,
                   node.node_type AS feature_type, node.label
            FROM edges AS edge
            JOIN nodes AS node ON node.node_id = edge.target_id
            WHERE edge.source_id = ?
            ORDER BY edge.relation_type, node.label, edge.target_id
            """,
            (paper_id,),
        ).fetchall()
        institution_features = connection.execute(
            """
            SELECT DISTINCT institution.node_id AS feature_id,
                   'AFFILIATED_WITH' AS relation_type,
                   institution.node_type AS feature_type,
                   institution.label
            FROM edges AS paper_author
            JOIN edges AS affiliation
              ON affiliation.source_id = paper_author.target_id
             AND affiliation.relation_type = 'AFFILIATED_WITH'
            JOIN nodes AS institution ON institution.node_id = affiliation.target_id
            WHERE paper_author.source_id = ?
              AND paper_author.relation_type = 'AUTHORED_BY'
            ORDER BY institution.label, institution.node_id
            """,
            (paper_id,),
        ).fetchall()

        candidates: dict[str, dict[str, Any]] = {}
        citation_rows = connection.execute(
            """
            SELECT edge.edge_id, edge.source_id, edge.target_id, edge.confidence,
                   edge.evidence_json, edge.properties_json,
                   other.node_id AS other_id, other.label AS other_label,
                   CASE WHEN edge.source_id=? THEN 'out' ELSE 'in' END AS direction
            FROM edges AS edge
            JOIN nodes AS other
              ON other.node_id = CASE
                   WHEN edge.source_id=? THEN edge.target_id ELSE edge.source_id
                 END
             AND other.node_type='paper'
            WHERE edge.relation_type='CITES'
              AND (edge.source_id=? OR edge.target_id=?)
            ORDER BY direction, other.label, edge.edge_id
            """,
            (paper_id, paper_id, paper_id, paper_id),
        ).fetchall()
        for citation in citation_rows:
            candidate_id = citation["other_id"]
            if candidate_id == paper_id:
                continue
            contribution = DIRECT_CITATION_WEIGHT * float(citation["confidence"] or 1.0)
            entry = candidates.setdefault(candidate_id, {"score": 0.0, "explanations": []})
            entry["score"] += contribution
            entry["verified_citation"] = True
            entry.setdefault("citation_directions", set()).add(citation["direction"])
            try:
                evidence = json.loads(citation["evidence_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                evidence = {}
            try:
                properties = json.loads(citation["properties_json"] or "{}")
            except (TypeError, json.JSONDecodeError):
                properties = {}
            matches = evidence.get("matches") if isinstance(evidence.get("matches"), list) else []
            entry["explanations"].append(
                {
                    "feature_type": "verified_citation",
                    "relation_type": "CITES",
                    "direction": citation["direction"],
                    "feature_id": citation["edge_id"],
                    "label": citation["other_label"],
                    "feature_degree": 1,
                    "contribution": round(contribution, 6),
                    "evidence": {
                        "raw_reference": matches[0].get("raw_reference") if matches else "",
                        "resolution_method": properties.get("resolution_method"),
                        "confidence": citation["confidence"],
                    },
                }
            )
        seen_features: set[tuple[str, str]] = set()
        for feature in [*direct_features, *institution_features]:
            relation_type = feature["relation_type"]
            feature_id = feature["feature_id"]
            feature_key = (relation_type, feature_id)
            if feature_key in seen_features:
                continue
            seen_features.add(feature_key)
            if relation_type == "AFFILIATED_WITH":
                base_weight = INSTITUTION_FEATURE_WEIGHT
            else:
                base_weight = DIRECT_FEATURE_WEIGHTS.get(relation_type)
            if base_weight is None:
                continue
            linked_papers = _feature_candidates(connection, feature_id, relation_type)
            feature_degree = len(linked_papers)
            if feature_degree < 2 or feature_degree > max_feature_degree:
                continue
            inverse_frequency = math.log2((total_papers + 1) / (feature_degree + 1))
            contribution = base_weight * max(0.0, inverse_frequency)
            for candidate_id in linked_papers:
                if candidate_id == paper_id:
                    continue
                entry = candidates.setdefault(candidate_id, {"score": 0.0, "explanations": []})
                entry["score"] += contribution
                entry["explanations"].append(
                    {
                        "feature_type": feature["feature_type"],
                        "relation_type": relation_type,
                        "feature_id": feature_id,
                        "label": feature["label"],
                        "feature_degree": feature_degree,
                        "contribution": round(contribution, 6),
                    }
                )

        if include_text:
            _add_text_candidates(connection, source, candidates, result_limit=limit)

        ranked = sorted(
            candidates.items(),
            key=lambda item: (
                -int(bool(item[1].get("verified_citation"))),
                -item[1]["score"],
                item[0],
            ),
        )[:limit]
        results = []
        for candidate_id, ranking in ranked:
            candidate = connection.execute(
                """
                SELECT node_id, label, title, year, source, source_url
                FROM nodes WHERE node_id = ? AND node_type = 'paper'
                """,
                (candidate_id,),
            ).fetchone()
            if candidate is None:
                continue
            explanations = sorted(
                ranking["explanations"],
                key=lambda row: (
                    -int(row.get("feature_type") == "verified_citation"),
                    -float(row["contribution"]),
                    str(row.get("feature_type", "")),
                ),
            )
            results.append(
                {
                    **dict(candidate),
                    "relatedness_score": round(ranking["score"], 6),
                    "verified_citation": bool(ranking.get("verified_citation")),
                    "citation_directions": sorted(ranking.get("citation_directions") or []),
                    "explanations": explanations,
                }
            )
        return results
    finally:
        if owns_connection:
            connection.close()
