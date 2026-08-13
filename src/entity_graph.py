from __future__ import annotations

import csv
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

from fileio import iter_jsonl, normalize_space, write_json, write_jsonl
from graph_connectivity import optimize_entity_database


NODE_LABELS = {
    "paper": "Paper",
    "author": "Author",
    "institution": "Institution",
    "venue": "Venue",
    "topic": "Topic",
    "referenced_work": "ReferencedWork",
    "research_field": "ResearchField",
    "method": "Method",
    "research_school": "ResearchSchool",
    "industry": "Industry",
    "academic_lineage": "AcademicLineage",
    "innovation_type": "InnovationType",
}

DIMENSION_RELATIONS = {
    "research_field": "IN_FIELD",
    "method": "USES_METHOD",
    "research_school": "BELONGS_TO_SCHOOL",
    "industry": "APPLIES_TO_INDUSTRY",
    "academic_lineage": "HAS_LINEAGE_LABEL",
    "innovation_type": "HAS_INNOVATION_TYPE",
}


def _slug(value: Any) -> str:
    text = normalize_space(value).casefold()
    return re.sub(r"\s+", " ", text)


def _stable_id(node_type: str, value: Any, source_code: Any = "") -> str:
    key = _slug(source_code) or _slug(value)
    digest = hashlib.sha256(f"{node_type}\0{key}".encode("utf-8")).hexdigest()[:24]
    return f"{node_type}:{digest}"


def _author_identity(
    name: str, source_code: Any, paper_id: str, position: int
) -> tuple[str, str]:
    """Prefer over-separation when a source has no stable author identifier.

    A paper-scoped author mention can later be merged with graph-context evidence.
    Hashing the bare name would irreversibly collapse unrelated namesakes before
    entity resolution gets a chance to review them.
    """

    if normalize_space(source_code):
        return _stable_id("author", name, source_code), "source_code"
    occurrence_key = f"{name}\0paper:{paper_id}\0position:{position}"
    return _stable_id("author", occurrence_key), "paper_scoped_name_hash"


def _edge_id(source_id: str, relation_type: str, target_id: str, paper_id: str = "") -> str:
    raw = f"{source_id}\0{relation_type}\0{target_id}\0{paper_id}"
    return "edge:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _node(node_id: str, node_type: str, label: str, **properties: Any) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "node_type": node_type,
        "label": normalize_space(label),
        "properties": {key: value for key, value in properties.items() if value not in (None, "", [], {})},
    }


def _edge(
    source_id: str,
    target_id: str,
    relation_type: str,
    paper_id: str,
    evidence_path: str,
    **properties: Any,
) -> dict[str, Any]:
    return {
        "edge_id": _edge_id(source_id, relation_type, target_id, paper_id),
        "source_id": source_id,
        "target_id": target_id,
        "relation_type": relation_type,
        "confidence": 1.0,
        "evidence": {
            "source": "zszwx",
            "source_paper_id": paper_id,
            "evidence_path": evidence_path,
        },
        "properties": {key: value for key, value in properties.items() if value not in (None, "", [], {})},
    }


def build_entity_graph(
    papers: Iterable[dict[str, Any]],
    profile_labels: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    papers = list(papers)
    nodes: dict[str, dict[str, Any]] = {}
    edges: dict[str, dict[str, Any]] = {}
    affiliation_evidence: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)

    paper_lookup: dict[str, str] = {}
    for paper in papers:
        paper_id = normalize_space(paper.get("paper_id"))
        title = normalize_space(paper.get("title"))
        raw = paper.get("raw") if isinstance(paper.get("raw"), dict) else {}
        for key in (paper_id, raw.get("reference_number"), title):
            if normalize_space(key):
                paper_lookup[_slug(key)] = paper_id

    for paper in papers:
        paper_id = normalize_space(paper.get("paper_id"))
        title = normalize_space(paper.get("title"))
        if not paper_id or not title:
            continue
        raw = paper.get("raw") if isinstance(paper.get("raw"), dict) else {}
        source_url = normalize_space(raw.get("detail_url"))
        paper_node = _node(
            paper_id,
            "paper",
            title,
            title=title,
            abstract=normalize_space(paper.get("abstract")),
            year=paper.get("year"),
            source="zszwx",
            source_url=source_url,
            reference_number=raw.get("reference_number"),
            retrieved_at=raw.get("retrieved_at"),
        )
        nodes[paper_id] = paper_node

        raw_authors = raw.get("authors") if isinstance(raw.get("authors"), list) else []
        if raw_authors:
            author_rows = [row for row in raw_authors if isinstance(row, dict)]
        else:
            author_rows = [{"name": name} for name in paper.get("authors", [])]

        for position, author in enumerate(author_rows, start=1):
            name = normalize_space(author.get("name"))
            if not name:
                continue
            author_id, identity_strategy = _author_identity(
                name, author.get("code"), paper_id, position
            )
            nodes.setdefault(
                author_id,
                _node(
                    author_id,
                    "author",
                    name,
                    source="zszwx",
                    source_code=author.get("code"),
                    identity_strategy=identity_strategy,
                    source_paper_id=paper_id if identity_strategy == "paper_scoped_name_hash" else "",
                    author_position=position if identity_strategy == "paper_scoped_name_hash" else None,
                ),
            )
            row = _edge(paper_id, author_id, "AUTHORED_BY", paper_id, "raw.authors", author_position=position)
            edges[row["edge_id"]] = row

            institution = normalize_space(author.get("institution"))
            if institution:
                institution_id = _stable_id("institution", institution, author.get("institution_code"))
                nodes.setdefault(
                    institution_id,
                    _node(
                        institution_id,
                        "institution",
                        institution,
                        source="zszwx",
                        source_code=author.get("institution_code"),
                        identity_strategy=(
                            "source_code" if normalize_space(author.get("institution_code")) else "normalized_label_hash"
                        ),
                    ),
                )
                affiliation_evidence[(author_id, institution_id)].append(
                    {
                        "source": "zszwx",
                        "source_paper_id": paper_id,
                        "evidence_path": "raw.authors[].institution",
                        "paper_year": paper.get("year"),
                    }
                )

        venue = normalize_space(paper.get("venue"))
        if venue:
            venue_id = _stable_id("venue", venue)
            nodes.setdefault(venue_id, _node(venue_id, "venue", venue, source="zszwx"))
            row = _edge(paper_id, venue_id, "PUBLISHED_IN", paper_id, "venue")
            edges[row["edge_id"]] = row

        for keyword in paper.get("keywords", []):
            label = normalize_space(keyword)
            if not label:
                continue
            topic_id = _stable_id("topic", label)
            nodes.setdefault(topic_id, _node(topic_id, "topic", label, source="zszwx"))
            row = _edge(paper_id, topic_id, "HAS_TOPIC", paper_id, "keywords")
            edges[row["edge_id"]] = row

        for reference in paper.get("references", []):
            reference_label = normalize_space(reference)
            if not reference_label:
                continue
            target_id = paper_lookup.get(_slug(reference_label))
            if not target_id:
                target_id = _stable_id("referenced_work", reference_label)
                nodes.setdefault(
                    target_id,
                    _node(
                        target_id,
                        "referenced_work",
                        reference_label,
                        source="paper_reference",
                        resolution_status="unresolved",
                    ),
                )
            if target_id == paper_id:
                continue
            row = _edge(paper_id, target_id, "CITES", paper_id, "references")
            edges[row["edge_id"]] = row

        for label_row in (profile_labels or {}).get(paper_id, []):
            dimension_id = normalize_space(label_row.get("dimension_id"))
            label = normalize_space(label_row.get("label"))
            confidence = float(label_row.get("confidence") or 0.0)
            if dimension_id not in DIMENSION_RELATIONS or not label or label.casefold() == "unknown" or confidence < 0.5:
                continue
            dimension_node_id = _stable_id(dimension_id, label)
            nodes.setdefault(
                dimension_node_id,
                _node(
                    dimension_node_id,
                    dimension_id,
                    label,
                    source="paper_profile",
                    dimension_id=dimension_id,
                ),
            )
            row = _edge(
                paper_id,
                dimension_node_id,
                DIMENSION_RELATIONS[dimension_id],
                paper_id,
                f"profile.dimension_labels.{dimension_id}",
                profile_confidence=confidence,
            )
            row["confidence"] = confidence
            edges[row["edge_id"]] = row

    for (author_id, institution_id), evidence in affiliation_evidence.items():
        years = [int(item["paper_year"]) for item in evidence if isinstance(item.get("paper_year"), int)]
        row = {
            "edge_id": _edge_id(author_id, "AFFILIATED_WITH", institution_id),
            "source_id": author_id,
            "target_id": institution_id,
            "relation_type": "AFFILIATED_WITH",
            "confidence": 1.0,
            "evidence": evidence,
            "properties": {
                "evidence_count": len(evidence),
                "source_paper_ids": [item["source_paper_id"] for item in evidence],
                "first_year": min(years) if years else None,
                "last_year": max(years) if years else None,
            },
        }
        edges[row["edge_id"]] = row

    return list(nodes.values()), list(edges.values())


def write_entity_graph(output_root: str | Path, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> dict[str, Any]:
    root = Path(output_root)
    root.mkdir(parents=True, exist_ok=True)
    write_jsonl(root / "nodes.jsonl", nodes)
    write_jsonl(root / "edges.jsonl", edges)
    _write_neo4j_csv(root, nodes, edges)
    _write_sqlite(root / "graph.db", nodes, edges)
    query_optimization = optimize_entity_database(root / "graph.db")

    node_counts = Counter(row["node_type"] for row in nodes)
    edge_counts = Counter(row["relation_type"] for row in edges)
    summary = {
        "schema_version": "researchkg.entity_graph.v2",
        "nodes": len(nodes),
        "edges": len(edges),
        "node_counts": dict(sorted(node_counts.items())),
        "edge_counts": dict(sorted(edge_counts.items())),
        "artifacts": {
            "sqlite": "graph.db",
            "nodes_jsonl": "nodes.jsonl",
            "edges_jsonl": "edges.jsonl",
            "neo4j_nodes": "neo4j/nodes.csv",
            "neo4j_edges": "neo4j/edges.csv",
        },
        "query_optimization": query_optimization,
    }
    write_json(root / "summary.json", summary)
    return summary


def _write_neo4j_csv(root: Path, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> None:
    neo4j = root / "neo4j"
    neo4j.mkdir(parents=True, exist_ok=True)
    with (neo4j / "nodes.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "node_id:ID", "label", ":LABEL", "node_type", "title", "abstract", "year:int",
                "source", "source_code", "source_url", "reference_number", "retrieved_at",
                "resolution_status", "dimension_id", "identity_strategy", "properties_json",
            ]
        )
        for row in nodes:
            props = row["properties"]
            writer.writerow(
                [
                    row["node_id"],
                    row["label"],
                    f"Entity;{NODE_LABELS[row['node_type']]}",
                    row["node_type"],
                    props.get("title", ""),
                    props.get("abstract", ""),
                    props.get("year", ""),
                    props.get("source", ""),
                    props.get("source_code", ""),
                    props.get("source_url", ""),
                    props.get("reference_number", ""),
                    props.get("retrieved_at", ""),
                    props.get("resolution_status", ""),
                    props.get("dimension_id", ""),
                    props.get("identity_strategy", ""),
                    json.dumps(props, ensure_ascii=False),
                ]
            )
    with (neo4j / "edges.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                ":START_ID", ":END_ID", ":TYPE", "edge_id", "confidence:double", "source",
                "source_paper_id", "evidence_path", "evidence_count:int", "first_year:int", "last_year:int",
                "evidence_json", "properties_json",
            ]
        )
        for row in edges:
            evidence = row["evidence"]
            first_evidence = evidence[0] if isinstance(evidence, list) and evidence else evidence
            first_evidence = first_evidence if isinstance(first_evidence, dict) else {}
            writer.writerow(
                [
                    row["source_id"],
                    row["target_id"],
                    row["relation_type"],
                    row["edge_id"],
                    row["confidence"],
                    first_evidence.get("source", ""),
                    first_evidence.get("source_paper_id", ""),
                    first_evidence.get("evidence_path", ""),
                    row["properties"].get("evidence_count", 1),
                    row["properties"].get("first_year", ""),
                    row["properties"].get("last_year", ""),
                    json.dumps(evidence, ensure_ascii=False),
                    json.dumps(row["properties"], ensure_ascii=False),
                ]
            )
    (neo4j / "import.cypher").write_text(
        "CREATE CONSTRAINT entity_node_id IF NOT EXISTS FOR (n:Entity) REQUIRE n.node_id IS UNIQUE;\n"
        "CREATE INDEX paper_label IF NOT EXISTS FOR (p:Paper) ON (p.label);\n"
        "CREATE INDEX paper_year IF NOT EXISTS FOR (p:Paper) ON (p.year);\n"
        "CREATE INDEX author_label IF NOT EXISTS FOR (a:Author) ON (a.label);\n"
        "// For neo4j-admin database import, use nodes.csv and edges.csv while the database is offline.\n",
        encoding="utf-8",
    )
    (neo4j / "examples.cypher").write_text(
        "// Keep visualization queries small; Neo4j Browser truncates large graphs.\n"
        "MATCH (p:Paper)-[r]->(n) RETURN p, r, n LIMIT 30;\n"
        "MATCH path=(p:Paper)-[:AUTHORED_BY]->(:Author)-[:AFFILIATED_WITH]->(:Institution) RETURN path LIMIT 30;\n"
        "MATCH (p:Paper) WHERE p.label CONTAINS '中国资本市场' OPTIONAL MATCH path=(p)-[*1..2]-(n) RETURN path LIMIT 50;\n"
        "MATCH ()-[r]->() RETURN type(r) AS relation_type, count(*) AS total ORDER BY total DESC;\n",
        encoding="utf-8",
    )


def _write_sqlite(path: Path, nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> None:
    if path.exists():
        path.unlink()
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE nodes (
                node_id TEXT PRIMARY KEY, node_type TEXT NOT NULL, label TEXT NOT NULL,
                title TEXT, year INTEGER, source TEXT, source_url TEXT, properties_json TEXT NOT NULL
            );
            CREATE TABLE edges (
                edge_id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
                relation_type TEXT NOT NULL, confidence REAL NOT NULL,
                evidence_json TEXT NOT NULL, properties_json TEXT NOT NULL,
                FOREIGN KEY(source_id) REFERENCES nodes(node_id),
                FOREIGN KEY(target_id) REFERENCES nodes(node_id)
            );
            CREATE INDEX idx_nodes_type ON nodes(node_type);
            CREATE INDEX idx_nodes_label ON nodes(label);
            CREATE INDEX idx_edges_source ON edges(source_id);
            CREATE INDEX idx_edges_target ON edges(target_id);
            CREATE INDEX idx_edges_type ON edges(relation_type);
            """
        )
        connection.executemany(
            "INSERT INTO nodes VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    row["node_id"], row["node_type"], row["label"], row["properties"].get("title"),
                    row["properties"].get("year"), row["properties"].get("source"),
                    row["properties"].get("source_url"), json.dumps(row["properties"], ensure_ascii=False),
                )
                for row in nodes
            ),
        )
        connection.executemany(
            "INSERT INTO edges VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                (
                    row["edge_id"], row["source_id"], row["target_id"], row["relation_type"], row["confidence"],
                    json.dumps(row["evidence"], ensure_ascii=False), json.dumps(row["properties"], ensure_ascii=False),
                )
                for row in edges
            ),
        )
        connection.commit()
    finally:
        connection.close()


def load_profile_labels(path: str | Path | None) -> dict[str, list[dict[str, Any]]]:
    labels: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if path is None:
        return labels
    for profile in iter_jsonl(path):
        paper_id = normalize_space(profile.get("paper_id"))
        if paper_id:
            labels[paper_id].extend(row for row in profile.get("dimension_labels", []) if isinstance(row, dict))
    return labels


def build_entity_graph_from_jsonl(
    papers_path: str | Path,
    output_root: str | Path,
    profiles_path: str | Path | None = None,
) -> dict[str, Any]:
    nodes, edges = build_entity_graph(iter_jsonl(papers_path), load_profile_labels(profiles_path))
    return write_entity_graph(output_root, nodes, edges)


def search_entity_graph(db_path: str | Path, query: str, limit: int = 10) -> list[dict[str, Any]]:
    pattern = f"%{normalize_space(query)}%"
    connection = sqlite3.connect(f"{Path(db_path).resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        matches = connection.execute(
            """
            SELECT node_id, node_type, label
            FROM nodes
            WHERE label LIKE ?
            ORDER BY CASE WHEN label = ? THEN 0 ELSE 1 END, node_type, label, node_id
            LIMIT ?
            """,
            (pattern, normalize_space(query), limit),
        ).fetchall()
        results = []
        for match in matches:
            neighbors = connection.execute(
                """
                SELECT relation_type, node_id, node_type, label, direction
                FROM (
                    SELECT e.relation_type, n.node_id, n.node_type, n.label, 'out' AS direction
                    FROM edges e JOIN nodes n ON n.node_id = e.target_id WHERE e.source_id = ?
                    UNION ALL
                    SELECT e.relation_type, n.node_id, n.node_type, n.label, 'in' AS direction
                    FROM edges e JOIN nodes n ON n.node_id = e.source_id WHERE e.target_id = ?
                )
                ORDER BY relation_type, direction, node_type, label, node_id
                LIMIT 30
                """,
                (match["node_id"], match["node_id"]),
            ).fetchall()
            neighbor_counts = connection.execute(
                """
                SELECT relation_type, direction, COUNT(*) AS total
                FROM (
                    SELECT e.relation_type, 'out' AS direction
                    FROM edges e WHERE e.source_id = ?
                    UNION ALL
                    SELECT e.relation_type, 'in' AS direction
                    FROM edges e WHERE e.target_id = ?
                )
                GROUP BY relation_type, direction
                ORDER BY relation_type, direction
                """,
                (match["node_id"], match["node_id"]),
            ).fetchall()
            results.append(
                {
                    **dict(match),
                    "neighbor_count": sum(row["total"] for row in neighbor_counts),
                    "neighbor_counts": [dict(row) for row in neighbor_counts],
                    "neighbors": [dict(row) for row in neighbors],
                }
            )
        return results
    finally:
        connection.close()
