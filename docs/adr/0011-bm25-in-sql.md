# ADR 0011 — Rank lexical search with BM25, computed in SQL over the permitted set

**Status:** Accepted · **Date:** 2026-12-28 · **Deciders:** Raz K. · **Amends:** ADR 0003, ADR 0004

## Context

ADR 0003 and ADR 0004 call the lexical arm "BM25", but it was ranked with `ts_rank_cd`. That function has no inverse document frequency and no BM25 length normalization, so a rare term counted no more than a common one. The query used `plainto_tsquery`, which requires **every** word to appear in a chunk. A natural-language question rarely satisfies that, so search usually fell through to trigrams.

## Decision

Compute Okapi BM25 in the lexical query itself, over the existing `simple` tsvector:

- Any query term may match. IDF decides how much each one is worth.
- `k1 = 1.2` and `b = 0.75`, the usual defaults, configurable as `BM25_K1` and `BM25_B`.
- `chunks.lexical_length` is a generated column holding the token count.
- `N`, `avgdl` and `df` are computed **only over chunks the user may read**.

RRF, the `simple` configuration and the trigram fallback are unchanged.

## Rationale

**Statistics are scoped to the ACL.** With global statistics, a term's score would change when a forbidden document containing it is added. That is a small side channel. Scoping closes it and keeps ADR 0002 intact.

**No extension.** Extensions with native BM25 exist, but they require a different database image from `pgvector/pgvector:pg16`.

## Consequences

- Scores are per user: the same chunk can score differently for two roles. RRF uses rank only, so this does not affect fusion.
- Statistics are computed on every query. That suits thousands of chunks, not millions.
- There is still no Hebrew stemming, so "זיכוי" and "הזיכוי" remain different terms.
- The effect on Recall@5 and MRR has not been measured. Run `v1-vector-only` against `v2-hybrid`.

## Revisit when

- Lexical search dominates retrieval latency, at which point a native BM25 index is the better fit.
