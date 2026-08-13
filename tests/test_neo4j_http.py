from __future__ import annotations

import json

from neo4j_http import Neo4jHTTPClient, load_env_file


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return None

    def read(self):
        return json.dumps(
            {"data": {"fields": ["value"], "values": [[1]]}, "errors": []}
        ).encode("utf-8")


def test_query_api_client_and_env_loading(tmp_path, monkeypatch):
    env_path = tmp_path / "neo4j.env"
    env_path.write_text(
        "NEO4J_AUTH=neo4j/example\nRESEARCHKG_NEO4J_PASSWORD=example\n",
        encoding="utf-8",
    )
    captured = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["payload"] = json.loads(request.data)
        captured["timeout"] = timeout
        return _Response()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert load_env_file(env_path)["RESEARCHKG_NEO4J_PASSWORD"] == "example"
    client = Neo4jHTTPClient.from_env_file(env_path, timeout=3)
    assert client.rows("RETURN $value AS value", {"value": 1}) == [{"value": 1}]
    assert captured["url"].endswith("/db/neo4j/query/v2")
    assert captured["payload"]["parameters"] == {"value": 1}
    assert captured["timeout"] == 3
