from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


DEFAULT_URL = "http://127.0.0.1:7474/db/neo4j/query/v2"


def load_env_file(path: str | Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip()
    return values


class Neo4jHTTPClient:
    def __init__(
        self,
        *,
        url: str = DEFAULT_URL,
        username: str = "neo4j",
        password: str,
        timeout: float = 20.0,
    ) -> None:
        self.url = url
        self.username = username
        self.password = password
        self.timeout = timeout

    @classmethod
    def from_env_file(
        cls,
        path: str | Path,
        *,
        url: str = DEFAULT_URL,
        timeout: float = 20.0,
    ) -> "Neo4jHTTPClient":
        values = load_env_file(path)
        password = values.get("RESEARCHKG_NEO4J_PASSWORD")
        if not password:
            raise ValueError("RESEARCHKG_NEO4J_PASSWORD is missing from the Neo4j env file")
        return cls(url=url, password=password, timeout=timeout)

    def query(
        self,
        statement: str,
        parameters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload = json.dumps(
            {"statement": statement, "parameters": parameters or {}},
            ensure_ascii=False,
        ).encode("utf-8")
        credentials = base64.b64encode(
            f"{self.username}:{self.password}".encode("utf-8")
        ).decode("ascii")
        request = urllib.request.Request(
            self.url,
            data=payload,
            headers={
                "Authorization": f"Basic {credentials}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                result = json.load(response)
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:2000]
            raise RuntimeError(f"Neo4j Query API returned HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Neo4j Query API is unavailable: {exc.reason}") from exc
        errors = result.get("errors") or []
        if errors:
            raise RuntimeError(f"Neo4j query failed: {json.dumps(errors, ensure_ascii=False)}")
        return result

    def rows(
        self,
        statement: str,
        parameters: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        result = self.query(statement, parameters)
        data = result.get("data") or {}
        fields = data.get("fields") or []
        values = data.get("values") or []
        return [dict(zip(fields, row, strict=False)) for row in values]


def ensure_researchkg_schema(client: Neo4jHTTPClient) -> None:
    statements = [
        "CREATE CONSTRAINT entity_node_id IF NOT EXISTS FOR (n:Entity) REQUIRE n.node_id IS UNIQUE",
        "CREATE INDEX paper_label IF NOT EXISTS FOR (p:Paper) ON (p.label)",
        "CREATE INDEX paper_year IF NOT EXISTS FOR (p:Paper) ON (p.year)",
        "CREATE INDEX author_label IF NOT EXISTS FOR (a:Author) ON (a.label)",
    ]
    for statement in statements:
        client.query(statement)
    client.query("CALL db.awaitIndexes(120)")
