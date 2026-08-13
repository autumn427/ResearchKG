# ResearchKG connectivity optimization

## Boundary

The entity graph stores directed, evidence-backed source relationships. Shared
authors, institutions, venues, topics, or text do not prove that one paper cites,
extends, or inherits from another. The optimization layer therefore improves
retrieval and traversal without writing synthetic lineage edges.

## Database optimization

`optimize-entity-db` adds three idempotent composite indexes:

- `edges(source_id, relation_type, target_id)`;
- `edges(target_id, relation_type, source_id)`;
- `nodes(node_type, label)`.

It also runs SQLite statistics maintenance and, when the bundled SQLite build
supports FTS5, rebuilds a bounded `paper_fts` index. The index uses character
trigrams so Chinese title and abstract substrings remain searchable. Abstracts
are capped at 1,200 characters in the retrieval index; source records are not
truncated.

## Related-paper ranking

`related-papers` first adds incoming and outgoing neighbors connected by a
verified `CITES` edge. These candidates are ranked ahead of metadata and lexical
candidates and retain the citation direction, edge ID, raw bibliography sentence,
resolution method, and confidence. A direct citation remains an evidence-backed
relation but does not by itself assert support, contradiction, or intellectual
inheritance.

For remaining candidates, `related-papers` generates candidates from shared evidence nodes and applies an
inverse-frequency penalty. A shared author contributes more than a shared venue,
and a rare institution contributes more than a high-degree institution. This
prevents major universities and journals from dominating every result.

The default structural weights are:

| Feature | Base weight |
|---|---:|
| Verified direct citation | 10.0 and priority rank |
| Shared author | 4.0 |
| Shared cited target | 3.5 |
| Shared method or lineage label | 3.0 |
| Shared research school or topic | 2.5 |
| Shared field or innovation type | 2.0 |
| Shared industry | 1.5 |
| Shared institution | 1.2 |
| Shared venue | 0.8 |

Lexical title and abstract similarity is a separate explanation in the result.
It selects informative trigrams by corpus document frequency and suppresses
generic Chinese phrases such as `研究`, `机制`, and `路径` before scoring.
It is a discovery signal only. Use `--no-text` to return metadata-only matches,
and `--max-feature-degree` to exclude overly broad connector nodes.

## Connectivity audit

`audit-entity-graph` reports SQLite integrity, dangling and duplicate edges,
weak components, papers outside the giant component, relation coverage, and
directed source/sink counts. Weak connectivity must be interpreted separately
from scholarly connectivity: a graph can be almost entirely connected through
venues and institutions while containing no paper-to-paper citation edges.
