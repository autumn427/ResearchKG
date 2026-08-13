# External citation alignment

ResearchKG can generate review-only citation candidates from external scholarly metadata when the internal bibliography resolver has reached its safe matching limit.

## OpenAlex workflow

The implementation uses two auditable steps:

1. Search OpenAlex by corpus paper title and publication year, then require a strict joint identity match using title similarity, year, author overlap, venue, and candidate margin.
2. Read the matched work's `referenced_works`, fetch referenced works in batches of at most 100 IDs, and align each referenced work back to a corpus paper with a second strict identity gate.

The API key is read only from an environment variable. It is deliberately not accepted as a command-line argument, included in reports, or exposed in request errors.

```bash
export OPENALEX_API_KEY='...'

PYTHONPATH=src python3 -m cli align-external-citations \
  --db data/processed/zszwx/entity_graph_v02/graph.db \
  --max-source-papers 25 \
  --search-results 10 \
  --output data/evaluations/external_citation_alignment_current.json
```

The default source pool contains papers that have not yet entered the verified citation network. Use `--include-connected-sources` only when the review objective includes adding more edges among already connected papers.

## Safety boundary

- The command is preview-only and never creates a `CITES` relationship.
- Every candidate retains the corpus IDs, external IDs, match features, provider assertion, DOI fields, and provenance version.
- Both ends of an external citation must independently pass corpus identity alignment.
- External `referenced_works` metadata is evidence for manual review, not proof that two loosely matching titles are identical.
- Approved candidates require a separate, explicit review import before graph mutation.

## 2026-08-11 pilot status

- The server does not currently expose `OPENALEX_API_KEY` to the project process, so the OpenAlex live pilot safely stopped before making a request.
- A public Crossref feasibility check was run on 10 isolated Chinese social-science papers. None of the top results matched the source paper identity; most were only thematically related, and 9 of 10 returned no reference list.
- Crossref was therefore not promoted to an automatic or review candidate provider for this dataset.
- The next live OpenAlex pilot can run immediately after a project-scoped API key is configured.

Official API references:

- https://developers.openalex.org/api-reference/works/list-works
- https://developers.openalex.org/guides/filtering
- https://www.crossref.org/documentation/retrieve-metadata/rest-api/
