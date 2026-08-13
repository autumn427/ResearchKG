from __future__ import annotations

import json
import sqlite3
import urllib.error

import pytest

from external_citation_alignment import (
    OpenAlexClient,
    OpenAlexConfig,
    align_external_citations,
)


class FakeOpenAlexClient:
    def __init__(self, searches, works):
        self.searches = searches
        self.works = works
        self.request_count = 0

    def search_works(self, title, year, *, limit=10):
        self.request_count += 1
        return list(self.searches.get((title, year), []))[:limit]

    def get_works(self, work_ids):
        self.request_count += 1
        requested = {str(value).rsplit("/", 1)[-1] for value in work_ids}
        return [work for key, work in self.works.items() if key in requested]


def _work(work_id, title, year, author, venue, *, references=(), retracted=False):
    return {
        "id": f"https://openalex.org/{work_id}",
        "display_name": title,
        "publication_year": year,
        "authorships": [{"author": {"display_name": author}}],
        "primary_location": {"source": {"display_name": venue}},
        "referenced_works": [f"https://openalex.org/{value}" for value in references],
        "doi": None,
        "is_retracted": retracted,
    }


def _database(tmp_path):
    path = tmp_path / "graph.db"
    connection = sqlite3.connect(path)
    connection.executescript(
        """
        CREATE TABLE nodes (
          node_id TEXT PRIMARY KEY,
          node_type TEXT NOT NULL,
          label TEXT NOT NULL,
          title TEXT,
          year INTEGER,
          source TEXT,
          source_url TEXT,
          properties_json TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE edges (
          edge_id TEXT PRIMARY KEY,
          source_id TEXT NOT NULL,
          target_id TEXT NOT NULL,
          relation_type TEXT NOT NULL,
          properties_json TEXT NOT NULL DEFAULT '{}'
        );
        """
    )
    papers = [
        ("p:source", "数字经济与制造业转型", 2022),
        ("p:target", "产业数字化的生产率效应", 2020),
    ]
    connection.executemany(
        "INSERT INTO nodes(node_id,node_type,label,title,year,source) VALUES (?, 'paper', ?, ?, ?, 'test')",
        [(node_id, title, title, year) for node_id, title, year in papers],
    )
    connection.executemany(
        "INSERT INTO nodes(node_id,node_type,label) VALUES (?, ?, ?)",
        [
            ("a:source", "author", "张三"),
            ("a:target", "author", "李四"),
            ("v:source", "venue", "经济研究"),
            ("v:target", "venue", "管理世界"),
        ],
    )
    connection.executemany(
        "INSERT INTO edges(edge_id,source_id,target_id,relation_type) VALUES (?,?,?,?)",
        [
            ("e:a1", "p:source", "a:source", "AUTHORED_BY"),
            ("e:a2", "p:target", "a:target", "AUTHORED_BY"),
            ("e:v1", "p:source", "v:source", "PUBLISHED_IN"),
            ("e:v2", "p:target", "v:target", "PUBLISHED_IN"),
        ],
    )
    connection.commit()
    connection.close()
    return path


def test_alignment_generates_review_only_candidate(tmp_path):
    db = _database(tmp_path)
    source = _work(
        "Wsource",
        "数字经济与制造业转型",
        2022,
        "张三",
        "经济研究",
        references=("Wtarget",),
    )
    target = _work(
        "Wtarget",
        "产业数字化的生产率效应",
        2020,
        "李四",
        "管理世界",
    )
    client = FakeOpenAlexClient(
        {("数字经济与制造业转型", 2022): [source]},
        {"Wtarget": target},
    )

    report = align_external_citations(db, client=client, max_source_papers=1)

    assert report["applied"] is False
    assert report["summary"]["sources_matched"] == 1
    assert report["summary"]["review_candidates"] == 1
    assert report["summary"]["projected_new_network_papers_if_all_approved"] == 2
    candidate = report["candidates"][0]
    assert candidate["source_paper_id"] == "p:source"
    assert candidate["target_paper_id"] == "p:target"
    assert candidate["source_openalex_id"] == "Wsource"
    assert candidate["target_openalex_id"] == "Wtarget"
    assert candidate["automatic_edge_created"] is False
    assert candidate["recommendation"] == "manual_review_required"


def test_alignment_rejects_unverified_source_identity(tmp_path):
    db = _database(tmp_path)
    wrong_year = _work(
        "Wwrong",
        "数字经济与制造业转型",
        2018,
        "另一作者",
        "另一期刊",
        references=("Wtarget",),
    )
    client = FakeOpenAlexClient(
        {("数字经济与制造业转型", 2022): [wrong_year]},
        {"Wtarget": _work("Wtarget", "产业数字化的生产率效应", 2020, "李四", "管理世界")},
    )

    report = align_external_citations(db, client=client, max_source_papers=1)

    assert report["summary"]["sources_matched"] == 0
    assert report["summary"]["review_candidates"] == 0
    assert report["source_audits"][0]["status"] == "rejected"


def test_openalex_error_does_not_expose_api_key():
    secret = "secret-test-key"

    def failing_opener(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "forbidden", {}, None)

    client = OpenAlexClient(
        OpenAlexConfig(api_key=secret, max_retries=0, delay_seconds=0),
        opener=failing_opener,
        sleep=lambda _: None,
    )

    with pytest.raises(RuntimeError) as error:
        client.search_works("测试论文", 2022)
    assert "HTTP 403" in str(error.value)
    assert secret not in str(error.value)


def test_openalex_anonymous_request_omits_api_key():
    observed_url = ""

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def read(self):
            return b'{"results":[]}'

    def opener(request, timeout):
        nonlocal observed_url
        observed_url = request.full_url
        return FakeResponse()

    client = OpenAlexClient(
        OpenAlexConfig(allow_anonymous=True, delay_seconds=0),
        opener=opener,
        sleep=lambda _: None,
    )

    assert client.search_works("测试论文", 2022) == []
    assert "api_key" not in observed_url


def test_openalex_anonymous_access_must_be_explicit():
    with pytest.raises(ValueError, match="explicitly enabled"):
        OpenAlexClient(OpenAlexConfig())


def test_alignment_records_provider_error_and_continues(tmp_path):
    db = _database(tmp_path)

    class FailingClient:
        request_count = 1

        def search_works(self, title, year, *, limit=10):
            raise RuntimeError("OpenAlex request failed with HTTP 400")

        def get_works(self, work_ids):
            return []

    report = align_external_citations(db, client=FailingClient(), max_source_papers=1)

    assert report["summary"]["sources_provider_error"] == 1
    assert report["summary"]["sources_matched"] == 0
    assert report["source_audits"][0]["status"] == "provider_error"
