from __future__ import annotations

import hashlib
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from neo4j_http import Neo4jHTTPClient


PAGERANK_VERSION = "researchkg.citation_pagerank.v1"


def _connect(db_path: str | Path, *, read_only: bool) -> sqlite3.Connection:
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(path)
    if read_only:
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        connection.execute("PRAGMA query_only = ON")
    else:
        connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    return connection


def _table_exists(connection: sqlite3.Connection, name: str) -> bool:
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def _citation_graph(
    connection: sqlite3.Connection,
) -> tuple[list[str], list[tuple[str, str, float]], str]:
    paper_ids = [
        str(row[0])
        for row in connection.execute(
            "SELECT node_id FROM nodes WHERE node_type='paper' ORDER BY node_id"
        )
    ]
    edges = [
        (str(row[0]), str(row[1]), max(0.0, float(row[2] or 0.0)))
        for row in connection.execute(
            """
            SELECT e.source_id, e.target_id, MAX(e.confidence) AS confidence
            FROM edges AS e
            JOIN nodes AS source ON source.node_id=e.source_id AND source.node_type='paper'
            JOIN nodes AS target ON target.node_id=e.target_id AND target.node_type='paper'
            WHERE e.relation_type='CITES'
            GROUP BY e.source_id, e.target_id
            ORDER BY e.source_id, e.target_id
            """
        )
    ]
    return paper_ids, edges, _graph_sha256(edges)


def _graph_sha256(edges: list[tuple[str, str, float]]) -> str:
    digest = hashlib.sha256()
    for source_id, target_id, confidence in edges:
        digest.update(
            f"{source_id}\t{target_id}\t{confidence:.12f}\n".encode("utf-8")
        )
    return digest.hexdigest()


def build_citation_pagerank(
    db_path: str | Path,
    *,
    damping: float = 0.85,
    tolerance: float = 1e-10,
    max_iterations: int = 100,
    apply: bool = False,
) -> dict[str, Any]:
    """Compute confidence-weighted PageRank over audited CITES edges.

    All paper nodes participate.  A CITES edge points from the citing paper to
    the cited paper, so a high score means the paper receives citation prestige
    from the currently verified citation subgraph.
    """
    if not 0.0 < damping < 1.0:
        raise ValueError("damping must be between 0 and 1")
    if tolerance <= 0.0:
        raise ValueError("tolerance must be positive")
    if not 1 <= max_iterations <= 10_000:
        raise ValueError("max_iterations must be between 1 and 10000")

    connection = _connect(db_path, read_only=not apply)
    try:
        paper_ids, edges, graph_sha256 = _citation_graph(connection)
        paper_count = len(paper_ids)
        if not paper_count:
            raise ValueError("The graph contains no paper nodes")

        outgoing: dict[str, list[tuple[str, float]]] = defaultdict(list)
        indegree: dict[str, int] = defaultdict(int)
        outdegree: dict[str, int] = defaultdict(int)
        for source_id, target_id, confidence in edges:
            weight = confidence if confidence > 0.0 else 1.0
            outgoing[source_id].append((target_id, weight))
            outdegree[source_id] += 1
            indegree[target_id] += 1

        ranks = {paper_id: 1.0 / paper_count for paper_id in paper_ids}
        base = (1.0 - damping) / paper_count
        converged = False
        delta = 0.0
        iterations = 0
        for iteration in range(1, max_iterations + 1):
            dangling_mass = sum(
                ranks[paper_id] for paper_id in paper_ids if paper_id not in outgoing
            )
            next_ranks = {
                paper_id: base + damping * dangling_mass / paper_count
                for paper_id in paper_ids
            }
            for source_id, targets in outgoing.items():
                total_weight = sum(weight for _, weight in targets)
                if total_weight <= 0.0:
                    continue
                contribution = damping * ranks[source_id] / total_weight
                for target_id, weight in targets:
                    next_ranks[target_id] += contribution * weight
            delta = sum(abs(next_ranks[node_id] - ranks[node_id]) for node_id in paper_ids)
            ranks = next_ranks
            iterations = iteration
            if delta <= tolerance:
                converged = True
                break

        ranked = sorted(ranks.items(), key=lambda item: (-item[1], item[0]))
        run_id = hashlib.sha256(
            (
                f"{PAGERANK_VERSION}|{graph_sha256}|{damping:.12f}|"
                f"{tolerance:.12g}|{max_iterations}"
            ).encode("utf-8")
        ).hexdigest()[:24]
        updated_at = datetime.now(timezone.utc).isoformat()
        rows = [
            {
                "paper_id": paper_id,
                "score": score,
                "rank": rank,
                "indegree": indegree.get(paper_id, 0),
                "outdegree": outdegree.get(paper_id, 0),
                "connected": bool(indegree.get(paper_id, 0) or outdegree.get(paper_id, 0)),
            }
            for rank, (paper_id, score) in enumerate(ranked, start=1)
        ]

        if apply:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS citation_pagerank_runs (
                    run_id TEXT PRIMARY KEY,
                    algorithm_version TEXT NOT NULL,
                    graph_sha256 TEXT NOT NULL,
                    damping REAL NOT NULL,
                    tolerance REAL NOT NULL,
                    max_iterations INTEGER NOT NULL,
                    iterations INTEGER NOT NULL,
                    converged INTEGER NOT NULL,
                    paper_count INTEGER NOT NULL,
                    edge_count INTEGER NOT NULL,
                    score_sum REAL NOT NULL,
                    final_delta REAL NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS citation_pagerank (
                    paper_id TEXT PRIMARY KEY,
                    score REAL NOT NULL,
                    rank INTEGER NOT NULL,
                    indegree INTEGER NOT NULL,
                    outdegree INTEGER NOT NULL,
                    connected INTEGER NOT NULL,
                    run_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (paper_id) REFERENCES nodes(node_id),
                    FOREIGN KEY (run_id) REFERENCES citation_pagerank_runs(run_id)
                );
                CREATE INDEX IF NOT EXISTS idx_citation_pagerank_rank
                    ON citation_pagerank(rank);
                CREATE INDEX IF NOT EXISTS idx_citation_pagerank_score
                    ON citation_pagerank(score DESC);
                """
            )
            with connection:
                connection.execute("DELETE FROM citation_pagerank")
                connection.execute(
                    """
                    INSERT OR REPLACE INTO citation_pagerank_runs (
                        run_id, algorithm_version, graph_sha256, damping, tolerance,
                        max_iterations, iterations, converged, paper_count, edge_count,
                        score_sum, final_delta, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        PAGERANK_VERSION,
                        graph_sha256,
                        damping,
                        tolerance,
                        max_iterations,
                        iterations,
                        int(converged),
                        paper_count,
                        len(edges),
                        sum(ranks.values()),
                        delta,
                        updated_at,
                    ),
                )
                connection.executemany(
                    """
                    INSERT INTO citation_pagerank (
                        paper_id, score, rank, indegree, outdegree, connected,
                        run_id, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            row["paper_id"],
                            row["score"],
                            row["rank"],
                            row["indegree"],
                            row["outdegree"],
                            int(row["connected"]),
                            run_id,
                            updated_at,
                        )
                        for row in rows
                    ],
                )

        return {
            "schema_version": PAGERANK_VERSION,
            "applied": apply,
            "run_id": run_id,
            "graph_sha256": graph_sha256,
            "parameters": {
                "damping": damping,
                "tolerance": tolerance,
                "max_iterations": max_iterations,
                "edge_weight": "citation_resolution_confidence",
            },
            "summary": {
                "papers": paper_count,
                "citation_edges": len(edges),
                "connected_papers": sum(row["connected"] for row in rows),
                "iterations": iterations,
                "converged": converged,
                "final_delta": delta,
                "score_sum": sum(ranks.values()),
            },
            "top_papers": rows[:20],
            "boundaries": [
                "PageRank uses only audited CITES edges; it does not infer missing citations.",
                "A high score measures influence inside the currently covered citation network, not paper quality or truth.",
                "Scores must be recomputed after citation edges change; graph_sha256 identifies the input snapshot.",
            ],
        }
    finally:
        connection.close()


def citation_pagerank_status(db_path: str | Path) -> dict[str, Any]:
    connection = _connect(db_path, read_only=True)
    try:
        paper_count = int(
            connection.execute(
                "SELECT COUNT(*) FROM nodes WHERE node_type='paper'"
            ).fetchone()[0]
        )
        if not _table_exists(connection, "citation_pagerank"):
            return {
                "schema_version": PAGERANK_VERSION,
                "available": False,
                "papers": paper_count,
                "scored_papers": 0,
                "coverage_ratio": 0.0,
            }
        scored_papers, connected_papers = connection.execute(
            "SELECT COUNT(*), COALESCE(SUM(connected), 0) FROM citation_pagerank"
        ).fetchone()
        run = None
        if _table_exists(connection, "citation_pagerank_runs"):
            row = connection.execute(
                "SELECT * FROM citation_pagerank_runs ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            run = dict(row) if row is not None else None
            if run is not None:
                run["converged"] = bool(run["converged"])
        _, current_edges, current_graph_sha256 = _citation_graph(connection)
        fresh = bool(run) and run.get("graph_sha256") == current_graph_sha256
        top = [
            dict(row)
            for row in connection.execute(
                """
                SELECT pr.paper_id, n.label, COALESCE(n.title, n.label) AS title,
                       n.year, pr.score, pr.rank, pr.indegree, pr.outdegree
                FROM citation_pagerank AS pr
                JOIN nodes AS n ON n.node_id=pr.paper_id
                ORDER BY pr.rank
                LIMIT 20
                """
            )
        ]
        return {
            "schema_version": PAGERANK_VERSION,
            "available": True,
            "papers": paper_count,
            "scored_papers": int(scored_papers),
            "connected_papers": int(connected_papers),
            "coverage_ratio": round(int(scored_papers) / paper_count, 6)
            if paper_count
            else 0.0,
            "latest_run": run,
            "current_citation_edges": len(current_edges),
            "current_graph_sha256": current_graph_sha256,
            "fresh": fresh,
            "top_papers": top,
        }
    finally:
        connection.close()


def sync_citation_pagerank_to_neo4j(
    db_path: str | Path,
    client: Neo4jHTTPClient,
    *,
    batch_size: int = 500,
    apply: bool = False,
) -> dict[str, Any]:
    if not 1 <= batch_size <= 5_000:
        raise ValueError("batch_size must be between 1 and 5000")
    connection = _connect(db_path, read_only=True)
    try:
        if not _table_exists(connection, "citation_pagerank"):
            raise ValueError("citation_pagerank is unavailable; run build-citation-pagerank first")
        rows = [dict(row) for row in connection.execute("SELECT * FROM citation_pagerank ORDER BY rank")]
        run_id = str(rows[0]["run_id"]) if rows else ""
    finally:
        connection.close()

    report = {
        "schema_version": PAGERANK_VERSION,
        "applied": apply,
        "run_id": run_id,
        "planned_papers": len(rows),
        "batch_size": batch_size,
    }
    if not apply:
        return report

    for start in range(0, len(rows), batch_size):
        batch = rows[start : start + batch_size]
        client.query(
            """
            UNWIND $rows AS row
            MATCH (p:Entity:Paper {node_id: row.paper_id})
            SET p.citation_pagerank = row.score,
                p.citation_pagerank_rank = row.rank,
                p.citation_indegree = row.indegree,
                p.citation_outdegree = row.outdegree,
                p.citation_pagerank_run_id = row.run_id,
                p.citation_pagerank_updated_at = row.updated_at
            """,
            {"rows": batch},
        )
    verification = client.rows(
        """
        MATCH (p:Entity:Paper)
        WHERE p.citation_pagerank_run_id = $run_id
        RETURN count(p) AS synced_papers,
               sum(p.citation_pagerank) AS score_sum
        """,
        {"run_id": run_id},
    )[0]
    report["synced_papers"] = int(verification.get("synced_papers") or 0)
    report["score_sum"] = float(verification.get("score_sum") or 0.0)
    report["verified"] = report["synced_papers"] == len(rows)
    return report
