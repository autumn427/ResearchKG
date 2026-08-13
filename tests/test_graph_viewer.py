from __future__ import annotations

import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import urlopen

import pytest

from claim_relations import extract_claims_to_database
from entity_graph import build_entity_graph, write_entity_graph
from entity_resolution import (
    generate_entity_resolution_candidates,
    resolve_entities_automatically,
)
import graph_viewer as graph_viewer_module
from graph_viewer import GraphViewerData, create_graph_viewer_server


def _viewer_papers() -> list[dict]:
    return [
        {
            "paper_id": "p:1",
            "title": "Graph retrieval one",
            "abstract": "Evidence graph retrieval.",
            "venue": "Graph Journal",
            "keywords": ["graph"],
            "raw": {
                "authors": [
                    {"name": "Alice", "code": "alice", "institution": "Graph University", "institution_code": "u1"}
                ]
            },
        },
        {
            "paper_id": "p:2",
            "title": "Graph retrieval two",
            "abstract": "Explainable evidence retrieval.",
            "venue": "Graph Journal",
            "keywords": ["graph"],
            "raw": {
                "authors": [
                    {"name": "Alice", "code": "alice", "institution": "Graph University", "institution_code": "u1"}
                ]
            },
        },
    ]


@pytest.fixture
def viewer(tmp_path):
    nodes, edges = build_entity_graph(_viewer_papers())
    write_entity_graph(tmp_path, nodes, edges)
    extract_claims_to_database(tmp_path / "graph.db")
    server = create_graph_viewer_server(tmp_path / "graph.db", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _json(url: str) -> dict:
    with urlopen(url, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))


def test_viewer_page_and_read_only_apis(viewer):
    with urlopen(viewer + "/", timeout=5) as response:
        html = response.read().decode("utf-8")
        assert "ResearchKG 结构查看器" in html
        assert "graphCanvas" in html
        assert "neo4jSearchButton" in html
        assert "semanticSearchButton" in html
        assert "reviewSubmit" in html
        assert "qaForm" in html
        assert "论点关系" in html
        assert "引用谱系" in html
        assert "实体消歧" in html
        assert "https://" not in html
        assert "default-src 'self'" in response.headers["Content-Security-Policy"]

    health = _json(viewer + "/api/health")
    assert health == {"status": "ok", "read_only": True, "nodes": 6, "edges": 7}
    stats = _json(viewer + "/api/stats")
    assert "latest_relation_run" in stats
    assert stats["latest_relation_run"] is None
    neo4j = _json(viewer + "/api/neo4j/status")
    assert neo4j == {"status": "not_configured", "available": False}

    schema = _json(viewer + "/api/schema")
    assert any(node["node_type"] == "paper" and node["count"] == 2 for node in schema["nodes"])
    assert any(edge["relation_type"] == "AUTHORED_BY" for edge in schema["edges"])

    search = _json(viewer + "/api/search?q=Alice&type=author")
    assert search["results"][0]["label"] == "Alice"
    assert search["results"][0]["degree"] == 3

    neighborhood = _json(viewer + "/api/neighborhood?id=" + quote("p:1") + "&limit=20")
    assert neighborhood["center"]["node_id"] == "p:1"
    assert neighborhood["total_degree"] == 3
    assert {edge["relation_type"] for edge in neighborhood["edges"]} == {
        "AUTHORED_BY",
        "HAS_TOPIC",
        "PUBLISHED_IN",
    }

    related = _json(viewer + "/api/related?paper_id=" + quote("p:1") + "&limit=5&text=0")
    assert related["results"][0]["node_id"] == "p:2"

    qa_stats = _json(viewer + "/api/qa?q=" + quote("当前图谱有多少论文和关系"))
    assert qa_stats["intent"] == "stats"
    assert "2" in qa_stats["answer"]
    assert qa_stats["boundary"]

    qa_related = _json(
        viewer
        + "/api/qa?q="
        + quote("有哪些相关论文")
        + "&node_id="
        + quote("p:1")
    )
    assert qa_related["intent"] == "related"
    assert any(item.get("node_id") == "p:2" for item in qa_related["evidence"])

    claims = _json(viewer + "/api/claim-relations?paper_id=" + quote("p:1"))
    assert claims["status"] == "claims_only"
    assert claims["claims"][0]["claim_text"] == "Evidence graph retrieval."
    assert claims["quality"]["quality_score"] >= 0
    assert claims["formula"]["range"] == [-1, 1]

    argument_graph = _json(viewer + "/api/argument-graph?paper_id=" + quote("p:1"))
    assert any(node["node_type"] == "claim" for node in argument_graph["nodes"])
    assert any(edge["relation_type"] == "ASSERTS" for edge in argument_graph["edges"])

    trace = _json(
        viewer
        + "/api/opinion-trace?q="
        + quote("Graph retrieval")
        + "&depth=1&branching=2&max_nodes=6"
    )
    assert trace["summary"]["seed_papers"] == 2
    assert {row["node_id"] for row in trace["timeline"]} == {"p:1", "p:2"}
    assert trace["parameters"]["depth"] == 1

    lineage = _json(
        viewer
        + "/api/citation-lineage?paper_id="
        + quote("p:1")
        + "&direction=both&depth=2"
    )
    assert lineage["seed"]["node_id"] == "p:1"
    assert lineage["summary"]["nodes"] == 1
    assert lineage["summary"]["edges"] == 0
    lineage_audit = _json(viewer + "/api/citation-lineage/audit?top_limit=5")
    assert lineage_audit["papers"] == 2
    assert lineage_audit["citation_edges"] == 0


def test_viewer_rejects_unknown_routes_and_public_binding(viewer, tmp_path):
    with pytest.raises(HTTPError) as error:
        urlopen(viewer + "/missing", timeout=5)
    assert error.value.code == 404

    empty_db = tmp_path / "missing.db"
    with pytest.raises(ValueError, match="Non-loopback"):
        create_graph_viewer_server(empty_db, host="0.0.0.0", port=0)


def test_viewer_reuses_one_read_only_database_connection(tmp_path, monkeypatch):
    nodes, edges = build_entity_graph(_viewer_papers())
    write_entity_graph(tmp_path, nodes, edges)
    connection_calls = 0
    original_connect = graph_viewer_module._read_only_connection

    def counting_connect(*args, **kwargs):
        nonlocal connection_calls
        connection_calls += 1
        return original_connect(*args, **kwargs)

    monkeypatch.setattr(graph_viewer_module, "_read_only_connection", counting_connect)
    data = GraphViewerData(tmp_path / "graph.db")
    try:
        assert data.health()["nodes"] == 6
        assert data.stats()["edges"] == 7
        assert data.schema()["edges"]
        assert data.search("Alice", "author", 5)["results"]
        assert data.neighborhood("p:1", 20)["edges"]
        assert data.related("p:1", 5, False)["results"]
        assert data.opinion_trace(
            query="Graph retrieval",
            paper_id="",
            depth=1,
            branching=2,
            max_nodes=6,
        )["timeline"]
        with data._database() as connection:
            with pytest.raises(sqlite3.OperationalError):
                connection.execute("CREATE TABLE forbidden(value TEXT)")
    finally:
        data.close()

    assert connection_calls == 1


def test_viewer_reads_automatically_resolved_clusters_as_one_canonical_identity(tmp_path):
    nodes, edges = build_entity_graph(_viewer_papers())
    write_entity_graph(tmp_path, nodes, edges)
    db_path = tmp_path / "graph.db"
    connection = sqlite3.connect(db_path)
    try:
        author = connection.execute(
            "SELECT * FROM nodes WHERE node_type='author' AND label='Alice'"
        ).fetchone()
        assert author is not None
        columns = [row[1] for row in connection.execute("PRAGMA table_info(nodes)")]
        record = dict(zip(columns, author, strict=False))
        canonical_id = record["node_id"]
        alias_id = canonical_id + ":source-b"
        record["node_id"] = alias_id
        properties = json.loads(record["properties_json"])
        properties["source_code"] = "alice"
        record["properties_json"] = json.dumps(properties)
        connection.execute(
            f"INSERT INTO nodes({','.join(columns)}) VALUES ({','.join('?' for _ in columns)})",
            tuple(record[column] for column in columns),
        )
        paper_two_edge = connection.execute(
            "SELECT * FROM edges WHERE source_id='p:2' AND relation_type='AUTHORED_BY'"
        ).fetchone()
        edge_columns = [row[1] for row in connection.execute("PRAGMA table_info(edges)")]
        edge_record = dict(zip(edge_columns, paper_two_edge, strict=False))
        connection.execute("DELETE FROM edges WHERE edge_id=?", (edge_record["edge_id"],))
        edge_record["edge_id"] = edge_record["edge_id"] + ":source-b"
        edge_record["target_id"] = alias_id
        connection.execute(
            f"INSERT INTO edges({','.join(edge_columns)}) VALUES ({','.join('?' for _ in edge_columns)})",
            tuple(edge_record[column] for column in edge_columns),
        )
        affiliation = connection.execute(
            "SELECT * FROM edges WHERE source_id=? AND relation_type='AFFILIATED_WITH'",
            (canonical_id,),
        ).fetchone()
        affiliation_record = dict(zip(edge_columns, affiliation, strict=False))
        affiliation_record["edge_id"] = affiliation_record["edge_id"] + ":source-b"
        affiliation_record["source_id"] = alias_id
        connection.execute(
            f"INSERT INTO edges({','.join(edge_columns)}) VALUES ({','.join('?' for _ in edge_columns)})",
            tuple(affiliation_record[column] for column in edge_columns),
        )
        connection.commit()
    finally:
        connection.close()

    generated = generate_entity_resolution_candidates(
        db_path, entity_types=("author",), apply=True
    )
    assert generated["candidates_preview"][0]["evidence"]["same_source_code"] is True
    resolve_entities_automatically(db_path, apply=True)
    data = GraphViewerData(db_path)
    try:
        search = data.search("Alice", "author", 10)
        assert len(search["results"]) == 1
        assert search["results"][0]["node_id"] == canonical_id
        assert search["results"][0]["cluster_size"] == 2
        neighborhood = data.neighborhood(alias_id, 20)
        assert neighborhood["center"]["node_id"] == canonical_id
        assert neighborhood["resolution"]["selected_id"] == alias_id
        assert neighborhood["resolution"]["cluster_size"] == 2
        affiliation_edge = next(
            edge
            for edge in neighborhood["edges"]
            if edge["relation_type"] == "AFFILIATED_WITH"
        )
        assert affiliation_edge["evidence_count"] == 2
        cluster = data.resolution_cluster(alias_id)
        assert cluster["canonical_id"] == canonical_id
    finally:
        data.close()


def test_viewer_returns_audited_citation_evidence(tmp_path):
    papers = _viewer_papers()
    papers[1]["references"] = ["Graph retrieval one"]
    nodes, edges = build_entity_graph(papers)
    citation = next(edge for edge in edges if edge["relation_type"] == "CITES")
    citation["evidence"] = {
        "source": "zszwx",
        "provenance": "zszwx_detail_reference_v1",
        "matches": [{"raw_reference": "[1] Alice. Graph retrieval one."}],
    }
    citation["properties"] = {"resolution_method": "exact_bibliographic_title"}
    write_entity_graph(tmp_path, nodes, edges)

    data = GraphViewerData(tmp_path / "graph.db")
    try:
        neighborhood = data.neighborhood("p:2", 20)
    finally:
        data.close()
    assert neighborhood["citation_evidence"][0]["direction"] == "out"
    assert neighborhood["citation_evidence"][0]["target"]["node_id"] == "p:1"
    assert neighborhood["citation_evidence"][0]["evidence"]["matches"][0]["raw_reference"].startswith("[1]")
    citation_edge = next(edge for edge in neighborhood["edges"] if edge["relation_type"] == "CITES")
    assert citation_edge["properties"]["resolution_method"] == "exact_bibliographic_title"


def test_viewer_serializes_concurrent_queries(viewer):
    urls = [
        viewer + "/api/health",
        viewer + "/api/stats",
        viewer + "/api/schema",
        viewer + "/api/search?q=Graph&type=paper",
        viewer + "/api/neighborhood?id=" + quote("p:1") + "&limit=20",
        viewer + "/api/related?paper_id=" + quote("p:1") + "&limit=5&text=0",
        viewer + "/api/qa?q=" + quote("Graph retrieval 有哪些相关论文") + "&node_id=" + quote("p:1"),
        viewer + "/api/claim-relations?paper_id=" + quote("p:1"),
        viewer + "/api/opinion-trace?paper_id=" + quote("p:1") + "&depth=1",
        viewer + "/api/citation-lineage?paper_id=" + quote("p:1") + "&depth=1",
        viewer + "/api/citation-lineage/audit?top_limit=5",
    ]
    with ThreadPoolExecutor(max_workers=len(urls)) as executor:
        responses = list(executor.map(_json, urls))

    assert len(responses) == len(urls)
    assert all("error" not in response for response in responses)


def test_viewer_exposes_live_neo4j_status_and_search(tmp_path):
    nodes, edges = build_entity_graph(_viewer_papers())
    write_entity_graph(tmp_path, nodes, edges)

    class FakeNeo4jClient:
        def rows(self, statement, parameters=None):
            if "dbms.components" in statement:
                return [{"name": "Neo4j Kernel", "version": "2026.06.0", "edition": "community"}]
            if statement.startswith("SHOW INDEXES"):
                return [{"name": "entity_node_id", "state": "ONLINE"}]
            if "WITH count(node) AS nodes" in statement:
                return [{"nodes": 6, "relationships": 7}]
            if "OPTIONAL MATCH (node)-[relationship]-()" in statement:
                assert parameters["query"] == "Alice"
                return [
                    {
                        "node_id": "author:alice",
                        "node_type": "author",
                        "label": "Alice",
                        "title": None,
                        "year": None,
                        "source": "zszwx",
                        "source_url": None,
                        "degree": 3,
                    }
                ]
            raise AssertionError(statement)

    server = create_graph_viewer_server(
        tmp_path / "graph.db",
        port=0,
        neo4j_client=FakeNeo4jClient(),
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address[:2]
    root = f"http://{host}:{port}"
    try:
        status = _json(root + "/api/neo4j/status")
        assert status["status"] == "ok"
        assert status["in_sync"] is True
        assert status["version"] == "2026.06.0"
        search = _json(root + "/api/neo4j/search?q=Alice&type=author")
        assert search["source"] == "neo4j"
        assert search["results"][0]["label"] == "Alice"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
