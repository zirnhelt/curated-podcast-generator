"""
Cohere AI enrichment for article selection and deduplication.

Activated by setting USE_COHERE=1 in the environment. All public functions
return None (the sentinel meaning "use the existing fallback") when Cohere
is disabled or when an API call fails, so callers never need to handle errors.

Single revert: set USE_COHERE=0 or unset the variable entirely.

Tunable thresholds (via env vars):
  COHERE_DEDUP_THRESHOLD   — cosine similarity for evolving-story detection (default 0.88)
  COHERE_CLUSTER_THRESHOLD — cosine similarity for same-story clustering (default 0.85)

A failed call is never silent: it appends to `_degradations`, which the
pipeline drains into degrade() rows (this module cannot import degrade()
without a cycle, the same arrangement as native_land and weekly_anchor).
"""

import math
import os
from typing import List

COHERE_ENABLED = os.getenv("USE_COHERE", "0").strip() == "1"

EMBED_DEDUP_THRESHOLD = float(os.getenv("COHERE_DEDUP_THRESHOLD", "0.88"))
EMBED_CLUSTER_THRESHOLD = float(os.getenv("COHERE_CLUSTER_THRESHOLD", "0.85"))

# Cohere's Embed endpoint takes at most 96 texts per request.
EMBED_BATCH_SIZE = 96

_client = None
_degradations: List[str] = []
# True once any call this run returned a result: the episode's "Content
# Enrichment" credit names Cohere only when Cohere actually did something.
_used = False

# List prices (USD) for the two models in use: embed-english-v3.0 per million
# input tokens, rerank-english-v3.0 per 1,000 searches (one search = up to 100
# documents). Metered here because this module cannot import the pipeline's
# `_log_api_call` without a cycle; the pipeline reads `usage()` instead.
EMBED_USD_PER_M_TOKENS = 0.10
RERANK_USD_PER_SEARCH = 0.002
_usage = {"calls": 0, "embed_tokens": 0, "rerank_searches": 0}


def usage() -> dict:
    """Calls made and list-price dollars spent so far this process."""
    usd = (_usage["embed_tokens"] * EMBED_USD_PER_M_TOKENS / 1e6
           + _usage["rerank_searches"] * RERANK_USD_PER_SEARCH)
    return {"calls": _usage["calls"], "usd": usd}


def drain_degradations() -> List[str]:
    """Hand the caller every degradation recorded since the last drain."""
    global _degradations
    drained, _degradations = _degradations, []
    return drained


def was_used() -> bool:
    return _used


def _get_client():
    global _client
    if _client is None:
        import cohere  # deferred — only loaded when USE_COHERE=1
        _client = cohere.ClientV2(api_key=os.environ["COHERE_API_KEY"])
    return _client


def _cosine(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    mag = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    return dot / mag if mag else 0.0


def _embed(texts, purpose: str = "embedding", input_type: str = "search_document"):
    """Embed a list of strings; returns list-of-vectors or None on failure.

    Batched at EMBED_BATCH_SIZE, and read from `embeddings.float_`: the SDK
    names the field `float_` (alias "float"). Until 2026-10-03 this read
    `.float`, an AttributeError on every SDK the requirements allow, and sent
    the evolving-story check's ~230 texts in one request, so neither embedding
    path could ever have worked; nothing said so because USE_COHERE was off.
    """
    global _used
    if not texts:
        return []
    try:
        client = _get_client()
        vectors = []
        for start in range(0, len(texts), EMBED_BATCH_SIZE):
            resp = client.embed(
                texts=texts[start:start + EMBED_BATCH_SIZE],
                model="embed-english-v3.0",
                input_type=input_type,
                embedding_types=["float"],
            )
            vectors.extend(resp.embeddings.float_)
            batch = texts[start:start + EMBED_BATCH_SIZE]
            billed = getattr(getattr(getattr(resp, "meta", None), "billed_units", None),
                             "input_tokens", None)
            _usage["calls"] += 1
            _usage["embed_tokens"] += (int(billed) if isinstance(billed, (int, float))
                                       else sum(len(t) for t in batch) // 4)
        _used = True
        return vectors
    except Exception as exc:
        print(f"  ⚠️  Cohere embed failed ({exc}), falling back")
        _degradations.append(f"{purpose}: Cohere embed failed ({type(exc).__name__}) — "
                             "fell back to the non-Cohere path")
        return None


def detect_evolving_stories(new_articles, past_articles):
    """
    Find semantically similar past articles for each new article.

    Returns a list parallel to new_articles where each element is either an
    evolving-story dict (same shape as dedup_articles.py uses) or None when
    no close match was found. Returns None (not a list) when Cohere is
    disabled or the API call fails, signalling callers to use the original
    string-similarity path.
    """
    if not COHERE_ENABLED or not new_articles or not past_articles:
        return None

    new_texts = [f"{a.get('title', '')} {a.get('summary', '')[:150]}" for a in new_articles]
    past_texts = [f"{a.get('title', '')} {a.get('summary', '')[:150]}" for a in past_articles]

    embeddings = _embed(new_texts + past_texts, "evolving-story detection")
    if embeddings is None:
        return None

    new_emb = embeddings[:len(new_texts)]
    past_emb = embeddings[len(new_texts):]

    results, closest = [], []
    for article, emb in zip(new_articles, new_emb):
        article_url = article.get("url", "")
        best_sim, best_past = 0.0, None
        for past, p_emb in zip(past_articles, past_emb):
            if past.get("url", "") == article_url:
                continue  # its own earlier copy: the exact-link check's case, not a new report
            sim = _cosine(emb, p_emb)
            if sim > best_sim:
                best_sim, best_past = sim, past
        if best_past:
            closest.append((best_sim, article, best_past))

        if best_sim >= EMBED_DEDUP_THRESHOLD and best_past:
            results.append({
                "article": article,
                "original_date": best_past.get("episode_date", ""),
                "original_title": best_past.get("title", ""),
                "original_url": best_past.get("url", ""),
                "original_summary": best_past.get("summary", ""),
                "original_discussed": best_past.get("discussed"),
                "similarity": best_sim,
            })
        else:
            results.append(None)

    _log_closest_past(closest)
    return results


# How many of the night's closest new-to-past pairs the log shows. The update cutoff
# (EMBED_DEDUP_THRESHOLD, 0.88) was never fitted: on 2026-12-17 a third outlet's report of a
# story told five days earlier found no match. These lines are what the cutoff is refit
# from, the way SAME_STORY_MIN_SIMILARITY was (the producer's call, 2026-12-30).
EVOLVING_LOG_PAIRS = 8


def _log_closest_past(closest: list) -> None:
    """Print the night's closest new-to-past pairs, matched or not. Titles only (public)."""
    if not closest:
        return
    top = sorted(closest, key=lambda c: -c[0])[:EVOLVING_LOG_PAIRS]
    print(f"  🔁 Closest past story, top {len(top)} of {len(closest)} "
          f"(update cutoff {EMBED_DEDUP_THRESHOLD:.2f}):")
    for sim, article, past in top:
        print(f"     {sim:.3f}  {article.get('title', '')[:60]}  ~  "
              f"{past.get('episode_date', '')} {past.get('title', '')[:60]}")


# url -> the vector `cluster_articles` embedded for it this run, so later steps can
# compare stories without a second Embed call (`similar_pairs`).
_vectors: dict = {}


def similar_pairs(articles, min_score: float = 0.0, limit: int = 10) -> list:
    """[(score, a, b)] for pairs among `articles`, best first, from this run's vectors.

    No API call: an article the clustering pass didn't embed is skipped. The
    deep dive logs these to fit a same-story cutoff (the producer, 2026-12-01).
    """
    have = [a for a in articles if a.get('url') in _vectors]
    pairs = [(_cosine(_vectors[x['url']], _vectors[y['url']]), x, y)
             for i, x in enumerate(have) for y in have[i + 1:]]
    pairs = [p for p in pairs if p[0] >= min_score]
    return sorted(pairs, key=lambda p: -p[0])[:limit]


def embed_queries(texts: list) -> list | None:
    """Vectors for short query texts (a focus lens, a past question), or None
    when Cohere is off or the call failed."""
    if not COHERE_ENABLED or not texts:
        return None
    return _embed(list(texts), "focus-fit lenses", input_type="search_query")


def vector_for(url):
    """The vector the clustering pass embedded for `url` this run, or None."""
    return _vectors.get(url)


def cosine(a, b) -> float:
    return _cosine(a, b)


def cluster_articles(articles):
    """
    Detect duplicate-story clusters using embedding cosine similarity.

    Returns a copy of articles with _topic_cluster, _cluster_suppressed, and
    _boosted_score fields set — the same contract as cluster_and_rescore_corpus.
    Returns None when Cohere is disabled or the API call fails.
    """
    if not COHERE_ENABLED or len(articles) < 2:
        return None

    texts = [f"{a.get('title', '')} {a.get('summary', '')[:150]}" for a in articles]
    embeddings = _embed(texts, "same-story clustering")
    if embeddings is None:
        return None
    _vectors.update({a.get('url'): v for a, v in zip(articles, embeddings) if a.get('url')})

    articles = [a.copy() for a in articles]
    assigned = [-1] * len(articles)
    cluster_id = 0

    for i in range(len(articles)):
        if assigned[i] != -1:
            continue
        members = [i]
        for j in range(i + 1, len(articles)):
            if assigned[j] != -1:
                continue
            if _cosine(embeddings[i], embeddings[j]) >= EMBED_CLUSTER_THRESHOLD:
                members.append(j)
                assigned[j] = cluster_id

        if len(members) < 2:
            continue

        assigned[i] = cluster_id
        cluster_id += 1
        label = f"cluster-{cluster_id}"

        for idx in members:
            articles[idx]["_topic_cluster"] = label

        canonical = max(
            members,
            key=lambda idx: articles[idx].get("_boosted_score", articles[idx].get("ai_score", 0)),
        )
        suppressed = [idx for idx in members if idx != canonical]
        for idx in suppressed:
            orig = articles[idx].get("_boosted_score", articles[idx].get("ai_score", 0))
            articles[idx]["_boosted_score"] = max(1, int(orig * 0.3))
            articles[idx]["_cluster_suppressed"] = True

        canonical_title = articles[canonical].get("title", "")[:60]
        print(
            f"  🔗 Semantic cluster \"{label}\": canonical=\"{canonical_title}\","
            f" suppressed {len(suppressed)} duplicate(s)"
        )

    if cluster_id == 0:
        print("  ✔️  No intra-batch duplicate clusters detected (semantic)")
    return articles


def rerank_scored(query: str, articles: list, top_n: int) -> list | None:
    """(article, relevance score) pairs against *query*, best first.

    None when Cohere is disabled or the call fails; the caller keeps its keyword
    answer. Used to ask whether a pool is about the week's focus at all.
    """
    global _used
    if not COHERE_ENABLED or not articles:
        return None
    try:
        client = _get_client()
        docs = [f"{a.get('title', '')} {a.get('summary', '')[:300]}" for a in articles]
        resp = client.rerank(query=query, documents=docs, model="rerank-english-v3.0",
                             top_n=min(top_n, len(docs)))
        _usage["calls"] += 1
        _usage["rerank_searches"] += -(-len(docs) // 100)
        _used = True
        return [(articles[r.index], float(r.relevance_score)) for r in resp.results]
    except Exception as exc:
        print(f"  ⚠️  Cohere focus rerank failed ({exc}), keeping the keyword focus count")
        _degradations.append(f"focus rerank: Cohere rerank failed ({type(exc).__name__}) — "
                             "kept the keyword focus count")
        return None


def rerank_for_deep_dive(theme_name, articles, top_n, query=None):
    """
    Rerank candidate articles against the day's theme using Cohere Rerank.

    *query* overrides the default theme-name query (the live selector passes
    the theme description and the week's focus). Returns a list of length
    top_n in relevance order, or None when Cohere is disabled or the API call
    fails (caller keeps its keyword ranking).
    """
    global _used
    if not COHERE_ENABLED or not articles:
        return None
    try:
        client = _get_client()
        docs = [f"{a.get('title', '')} {a.get('summary', '')[:300]}" for a in articles]
        resp = client.rerank(
            query=query or f"Best articles for a podcast deep dive on: {theme_name}",
            documents=docs,
            model="rerank-english-v3.0",
            top_n=top_n,
        )
        reranked = [articles[r.index] for r in resp.results]
        _usage["calls"] += 1
        _usage["rerank_searches"] += -(-len(docs) // 100)
        _used = True
        print(f"  🎯 Cohere rerank: selected {len(reranked)} deep-dive articles for '{theme_name}'")
        for a in reranked:
            print(f"    - {a.get('title', '')[:70]}...")
        return reranked
    except Exception as exc:
        print(f"  ⚠️  Cohere rerank failed ({exc}), falling back to keyword sort")
        _degradations.append(f"deep-dive rerank: Cohere rerank failed ({type(exc).__name__}) — "
                             "kept the keyword ranking")
        return None
