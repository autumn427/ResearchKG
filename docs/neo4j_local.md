# ResearchKG local Neo4j

The local Community Edition instance listens only on `127.0.0.1`.
Anonymous usage reporting, Fleet Manager, and LAN discovery are disabled.

## Start and open

```powershell
powershell -ExecutionPolicy Bypass -File scripts\start_neo4j.ps1
```

Open <http://127.0.0.1:7474/browser/> and connect to
`neo4j://127.0.0.1:7687` as user `neo4j`. Keep the password outside the
repository and change the initial local password after handoff.

## Useful queries

Dataset totals:

```cypher
MATCH (n)
WITH count(n) AS nodes
MATCH ()-[r]->()
RETURN nodes, count(r) AS relationships;
```

Search a paper and visualize its one-hop neighborhood:

```cypher
MATCH (p:Paper)-[r]->(n)
WHERE p.label CONTAINS '中国资本市场'
RETURN p, r, n
LIMIT 25;
```

Do not use `LIMIT 3000` for graph rendering. Neo4j Browser initially displays
at most 1,000 nodes, so a large unordered result is truncated and becomes an
unreadable point cloud. Use a title, author, year, venue, or topic filter and
keep visual subgraphs below roughly 30-100 paths.

Show a paper, authors, and institutions:

```cypher
MATCH path=(p:Paper)-[:AUTHORED_BY]->(:Author)-[:AFFILIATED_WITH]->(:Institution)
WHERE p.label CONTAINS '中国资本市场'
RETURN path
LIMIT 30;
```

Query native paper properties:

```cypher
MATCH (p:Paper)
WHERE p.year >= 2020 AND p.label CONTAINS '资本市场'
RETURN p.label, p.year, p.source_url
ORDER BY p.year DESC
LIMIT 30;
```

Inspect aggregated affiliation evidence:

```cypher
MATCH (a:Author)-[r:AFFILIATED_WITH]->(i:Institution)
WHERE r.evidence_count > 1
RETURN a.label, i.label, r.evidence_count, r.first_year, r.last_year
ORDER BY r.evidence_count DESC
LIMIT 30;
```

Show authors and venues for papers matching a phrase:

```cypher
MATCH (a:Author)<-[:AUTHORED_BY]-(p:Paper)-[:PUBLISHED_IN]->(v:Venue)
WHERE p.label CONTAINS '中国资本市场'
RETURN p.label AS paper, collect(DISTINCT a.label) AS authors, v.label AS venue
LIMIT 20;
```

The current source does not contain complete references. Do not interpret the
metadata relationships as citation or intellectual-lineage evidence.
