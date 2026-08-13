# Claim and signed paper relations

This layer is derived from the metadata graph and is deliberately stored in
separate SQLite tables. It does not rewrite the authoritative `nodes` or
`edges` tables.

## Claim evidence

`extract-claims` selects exact abstract sentence spans with result or conclusion
cues. It does not ask a model to generate or paraphrase claims. A low-confidence
abstract-tail fallback is allowed only when no cue-bearing sentence exists.
Every claim stores its character offsets, extraction method and confidence,
publication year, and an explicit numeric or qualitative time expression when
one appears in the claim sentence. Publication year is not treated as the
claim's time scope.

Papers without usable abstract text are recorded as `insufficient_text`; no
claim is invented for them. Fallback claims remain visible for inspection but
are not used to score relations. Method-only sentences are filtered unless they
also contain an explicit result cue. Result boilerplate that only says a
robustness, placebo, endogeneity, or sensitivity test left the conclusion
unchanged is also excluded because it does not state the substantive finding.
Pure signpost sentences that only say the paper proposes suggestions, offers
implications, or provides a reference are excluded for the same reason; a
recommendation sentence is retained when it contains the actual recommendation.

Before extraction, `abstract_duplicate_guard_v1` normalizes abstracts and
records duplicate groups in `paper_content_audit`. Likely upper/lower parts of
the same work are marked as dependent evidence, while identical abstracts under
unrelated titles are quarantined as suspicious. Neither class is compared as
independent paper evidence, and every exclusion is recorded in
`paper_relation_exclusions`.

## Signed relation score

For claim texts `A` and `B`, the NLI model runs in both directions and returns
entailment (`E`), contradiction (`C`), and neutral probabilities. ResearchKG
uses:

```text
E_sym = sqrt(E(A -> B) * E(B -> A))
C_sym = sqrt(C(A -> B) * C(B -> A))
S_claim = E_sym - C_sym
```

`S_claim` is bounded to `[-1, 1]`. Positive values are an agreement/support
tendency; negative values are a contradiction/refutation tendency. The raw
directional probabilities and both symmetric terms are retained rather than
only storing the final score.

A claim pair is excluded from paper-level aggregation when its explicit time
intervals do not overlap, when its weighted concept overlap is below the
conservative default floor (`0.15`), or when `E_sym + C_sym` is below the
configured comparability threshold. Concept overlap removes generic
result-reporting phrases and combines bigram containment (`0.65`) with trigram
containment (`0.35`). Candidate discovery combines graph metadata/abstract FTS
with an inverse index built directly from extracted claim bigrams and trigrams.
The latter can recover argument-similar papers even when they share no author,
venue, topic edge, or title wording. Candidates are reranked by claim overlap
and aligned cause/outcome structure. Before NLI, a directional claim pair must
reach `0.45` cause/outcome alignment, while a non-directional pair must reach
`0.50` concept overlap. This avoids spending inference on topically related but
propositionally different claims. The lower technical overlap floor remains
`0.08` and can be disabled only in explicit audit mode. A negative NLI score is exposed only when the
two claims contain explicit opposing effect directions and their cause and
outcome arguments both align. For example, `X promotes Y` versus `X inhibits Y`
can pass, while opposite directions attached to different outcomes cannot.
A positive directional score likewise requires aligned causes, outcomes, and
effect directions. A non-directional positive score requires both stronger
bidirectional entailment (`E_sym >= 0.70`) and stronger concept overlap
(`>= 0.50`). A near-zero NLI result must still align the proposition or it is
not exposed as a neutral relation. Otherwise the raw result remains auditable
but is labeled `不可比较`. These guards intentionally prefer precision over
recall. The public signed score is `NULL` when a guard fails.

Comparable claim pairs are aggregated with:

```text
w_ij = sqrt(extraction_confidence_i * extraction_confidence_j)
S_paper = sum(w_ij * S_ij) / sum(w_ij)
```

The weighted average is also bounded to `[-1, 1]`. Strongest agreement,
strongest contradiction, comparable/total pair counts, and a mixed-evidence
flag are stored so that averaging cannot hide opposing claim pairs.

Paper relation confidence is deliberately separate from direction:

```text
Q_pair = sqrt(Q_paper_a * Q_paper_b)
M = weighted mean(E_sym + C_sym across comparable claim pairs)
R = comparable_claim_pairs / total_claim_pairs
confidence = Q_pair * M * sqrt(R)
```

This is an uncalibrated evidence-assessment confidence, not the probability that
agreement or contradiction is correct.

## Reproducibility

Every scoring run stores the deterministic seed order and offset, candidate
strategy and limits, thresholds, formula version, SHA-256 of the ordered claim
snapshot, and SHA-256 of a local model artifact. A local model revision is
reported as `local-sha256:<prefix>` instead of `unrecorded`. This distinguishes
code-path validation from a reproducible model-and-input run.

## Evidence-quality proxy v2

The displayed “证据质量” is a source, content, and extractability audit score:

```text
0.15 * source traceability
+ 0.15 * bibliographic completeness
+ 0.25 * abstract adequacy
+ 0.30 * claim extractability
+ 0.15 * content integrity
```

Each component lies in `[0, 1]`. Suspicious cross-title abstract duplicates are
capped at `0.55`. This score does not establish that a paper's conclusions are
true, does not detect retractions or fraud, and is not a journal, citation, or
peer-review quality grade.

## Calibration boundary

Model probabilities and the initial display thresholds are explicitly marked
`calibrated = false`. They should be calibrated and validated on a labeled set
from the graph's target disciplines before being used for automatic research
decisions. The web viewer is read-only and exposes the evidence through
`GET /api/claim-relations?paper_id=...`. It also exposes a read-only virtual
paper/claim layer through `GET /api/argument-graph?paper_id=...`, with `ASSERTS`,
`CLAIM_AGREES_WITH`, `CLAIM_CONTRADICTS_WITH`, and `CLAIM_NEUTRAL_TO` edges.
The virtual layer leaves the authoritative `nodes` and `edges` tables unchanged.
