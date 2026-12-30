#!/usr/bin/env python3
"""
Article Deduplication Module for Range Signals Podcast
Checks last 8 days of citations to avoid repeating stories (8, not 7, so the
same-weekday episode a week ago is always inside the window), and every past
episode for a link that already aired (`load_aired_urls`).
Detects evolving stories (same topic, different URL) for contextual references.
"""

import os
import json
import glob
import re
import time
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path

from config_loader import HAIKU_MODEL, message_text, thinking_off
import cohere_enrichment

PODCASTS_DIR = Path(__file__).parent / "podcasts"

def normalize_title(title):
    """Normalize title for comparison by removing source tags and cleaning."""
    # Remove source tags like [Source Name]
    import re
    cleaned = re.sub(r'\[.*?\]\s*', '', title)
    cleaned = cleaned.lower().strip()
    return cleaned

def title_similarity(title1, title2):
    """Calculate similarity ratio between two titles (0.0 to 1.0)."""
    norm1 = normalize_title(title1)
    norm2 = normalize_title(title2)
    return SequenceMatcher(None, norm1, norm2).ratio()

def load_recent_citations(days=8):
    """Load citations from the last N days.

    The cutoff is normalized to midnight so the episode from exactly N days
    ago is included — citation filenames carry dates, not times, so a
    time-of-day cutoff silently dropped the same-weekday episode a week ago,
    which draws from the same rolling 7-day feed cache as today.
    """
    cutoff_date = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days)
    citations_files = glob.glob(str(PODCASTS_DIR / "citations_*.json"))
    
    recent_citations = []
    
    for filename in citations_files:
        try:
            # Extract date from filename: citations_2026-01-24_theme.json
            basename = os.path.basename(filename)
            parts = basename.replace('citations_', '').replace('.json', '').split('_')
            if len(parts) >= 2:
                date_str = parts[0]
                file_date = datetime.strptime(date_str, '%Y-%m-%d')
                
                if file_date >= cutoff_date:
                    with open(filename, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                        episode_date = data.get('episode', {}).get('date', '')
                        if not episode_date:
                            continue

                        # Collect all articles from this episode
                        for segment_name, segment_data in data.get('segments', {}).items():
                            for article in segment_data.get('articles', []):
                                # The summary too, so the update check embeds "title summary" on
                                # both sides (the reader's clusters do); `discussed` says it aired.
                                recent_citations.append({
                                    'url': article['url'],
                                    'title': article['title'],
                                    'summary': article.get('summary', ''),
                                    'discussed': article.get('discussed'),
                                    'episode_date': episode_date,
                                    'segment': segment_name
                                })
        except Exception as e:
            print(f"  ⚠️ Error loading {filename}: {e}")
            continue
    
    print(f"📚 Loaded {len(recent_citations)} articles from last {days} days")
    return recent_citations


AIRED_SEGMENTS = ('news_roundup', 'deep_dive')


def load_aired_urls() -> set[str]:
    """Every link a past episode aired, at any age.

    The exact-link check used to read only `load_recent_citations`' 8 days, and the
    upstream pool can carry an article for weeks: on 2026-12-28 a gas station's fine aired
    from the same link it had on 12-12 (the producer's call, 2026-12-29). A row the script
    never told (`discussed` false) did not air; older rows without the flag count as aired.
    ponytail: one pass over the local citations files (~340, under a second), no index.
    """
    aired = set()
    for filename in glob.glob(str(PODCASTS_DIR / "citations_*.json")):
        try:
            with open(filename, 'r', encoding='utf-8') as f:
                segments = json.load(f).get('segments', {})
        except (OSError, ValueError) as e:
            print(f"  ⚠️ Error loading {filename}: {e}")
            continue
        for name in AIRED_SEGMENTS:
            for article in (segments.get(name) or {}).get('articles', []):
                if article.get('url') and article.get('discussed') is not False:
                    aired.add(article['url'])
    return aired


def _find_evolving_stories(articles, recent_citations, similarity_threshold=0.70):
    """Detect evolving stories using Cohere embeddings or string similarity fallback."""
    cohere_results = cohere_enrichment.detect_evolving_stories(articles, recent_citations)
    if cohere_results is not None:
        return [r for r in cohere_results if r is not None]

    # Original string-similarity path
    evolving = []
    for article in articles:
        article_url = article.get('url', '')
        article_title = article.get('title', '')
        for past_article in recent_citations:
            similarity = title_similarity(article_title, past_article['title'])
            if similarity >= similarity_threshold and article_url != past_article['url']:
                evolving.append({
                    'article': article,
                    'original_date': past_article['episode_date'],
                    'original_title': past_article['title'],
                    'original_url': past_article['url'],
                    'original_summary': past_article.get('summary', ''),
                    'original_discussed': past_article.get('discussed'),
                    'similarity': similarity,
                })
                break
    return evolving


def deduplicate_articles(new_articles, similarity_threshold=0.70):
    """
    Deduplicate articles against recent history, and against every link that ever aired.

    Returns:
        - filtered_articles: Articles not previously covered
        - evolving_stories: Articles that are updates to previous coverage
    """
    recent_citations = load_recent_citations()
    recent_urls = {c['url'] for c in recent_citations}
    # Inside the window every cited link is covered; past it, only links that aired.
    covered_urls = recent_urls | load_aired_urls()

    if not covered_urls:
        print("  ℹ️ No past citations found, no deduplication needed")
        return new_articles, []

    # Exact URL dedup — always fast, no API needed
    filtered_articles = []
    skipped_count = skipped_older = 0
    for article in new_articles:
        url = article.get('url', '')
        if url in covered_urls:
            skipped_count += 1
            skipped_older += url not in recent_urls
        else:
            filtered_articles.append(article)

    # Evolving story detection (Cohere semantic or string-similarity fallback)
    evolving_stories = (_find_evolving_stories(filtered_articles, recent_citations, similarity_threshold)
                        if recent_citations else [])

    print(f"  ✅ Filtered: {len(filtered_articles)} articles")
    print(f"  🔄 Evolving stories: {len(evolving_stories)} updates to previous coverage")
    print(f"  ⏭️  Skipped: {skipped_count} exact duplicates"
          + (f" ({skipped_older} aired more than 8 days ago)" if skipped_older else ""))

    return filtered_articles, evolving_stories

def format_evolving_story_context(evolving_stories):
    """Format evolving stories for Claude prompt context."""
    if not evolving_stories:
        return ""
    
    context_lines = [
        "\n**EVOLVING STORIES - Updates to Previous Coverage:**",
        "(On air, explicitly acknowledge the earlier coverage — e.g. 'we covered "
        "this last week' — then center what has CHANGED since. Never present "
        "these as brand-new stories or rehash the original discussion.)",
    ]

    for story in evolving_stories:
        article = story['article']
        context_lines.append(
            f"- \"{article.get('title', '')}\" is an update to \"{story.get('original_title', '')}\" "
            f"covered on {story['original_date']}"
        )

    return "\n".join(context_lines)

def cluster_and_rescore_corpus(articles, theme_name, client=None, model=None):
    """
    Identify topic clusters within the current article batch and penalize duplicates.

    Tries Cohere embedding similarity first (when USE_COHERE=1), then falls back
    to Claude Haiku if Cohere is disabled or unavailable.

    Within each cluster, the highest-scored article is kept at full score; the
    rest have their _boosted_score reduced to 30% of its original value and are
    tagged _cluster_suppressed=True.

    All clustered articles receive a _topic_cluster string label.

    Falls back silently (returns articles unchanged) if both Cohere and Claude
    are unavailable or return invalid data.

    Args:
        articles: list of article dicts (must have title, summary, _boosted_score or ai_score)
        theme_name: today's theme name (used in the Claude prompt for context)
        client: Anthropic client instance (or None to skip Claude fallback)
        model: Claude model ID to use (defaults to HAIKU_MODEL)

    Returns:
        articles list with updated _boosted_score, _cluster_suppressed, _topic_cluster fields
    """
    if not articles:
        return articles

    # Try Cohere semantic clustering first (zero Claude tokens when it works)
    cohere_result = cohere_enrichment.cluster_articles(articles)
    if cohere_result is not None:
        return cohere_result

    # Fall back to Claude Haiku clustering
    if not client:
        return articles

    if model is None:
        model = HAIKU_MODEL

    # Build compact article list for the prompt
    article_list = []
    for i, a in enumerate(articles):
        article_list.append({
            "index": i,
            "title": a.get("title", ""),
            "summary": a.get("summary", "")[:150],
        })

    prompt = (
        f"You are helping curate a podcast about '{theme_name}'. "
        "Below is a list of articles fetched today. Identify groups where "
        "2 or more articles cover the *same underlying news story* from different "
        "sources (e.g. multiple outlets reporting the same event, announcement, or development).\n\n"
        "Article list (JSON):\n"
        f"{json.dumps(article_list, ensure_ascii=False)}\n\n"
        "Return ONLY valid JSON with no markdown fences:\n"
        '{"clusters": [{"label": "short story label", "indices": [0, 3, 7]}, ...]}\n\n'
        "Rules:\n"
        "- Only include clusters with 2 or more articles.\n"
        "- Each article index may appear in at most one cluster.\n"
        "- If no duplicate stories exist, return {\"clusters\": []}.\n"
        "- Labels should be concise (5 words or fewer)."
    )

    last_exc = None
    for attempt in range(2):
        try:
            response = client.messages.create(
                model=model,
                thinking=thinking_off(model),
                max_tokens=800,
                messages=[{"role": "user", "content": prompt}],
            )
            raw = message_text(response).strip()
            if not raw:
                raise ValueError("empty response from API")
            # Strip markdown code fences if the model adds them anyway
            if raw.startswith("```"):
                raw = re.sub(r"^```[a-z]*\n?", "", raw).rstrip("`").strip()
            # raw_decode (not loads) — Haiku sometimes appends trailing prose
            # after the JSON object, which loads() rejects as "Extra data".
            data, _ = json.JSONDecoder().raw_decode(raw)
            clusters = data.get("clusters", [])
            last_exc = None
            break
        except Exception as e:
            last_exc = e
            if attempt == 0:
                time.sleep(2)
    if last_exc is not None:
        print(f"  ⚠️  cluster_and_rescore_corpus: Claude call failed ({last_exc}), skipping")
        return articles

    if not clusters:
        print("  ✔️  No intra-batch duplicate clusters detected")
        return articles

    # Work on copies so callers get a fresh list
    articles = [a.copy() for a in articles]

    for cluster in clusters:
        label = cluster.get("label", "")
        indices = cluster.get("indices", [])
        # Validate indices
        valid = [i for i in indices if isinstance(i, int) and 0 <= i < len(articles)]
        if len(valid) < 2:
            continue

        # Tag all cluster members
        for i in valid:
            articles[i]["_topic_cluster"] = label

        # Canonical = article with highest _boosted_score (or ai_score as fallback)
        canonical_idx = max(
            valid,
            key=lambda i: articles[i].get("_boosted_score", articles[i].get("ai_score", 0)),
        )

        # Penalize the non-canonical duplicates
        suppressed = [i for i in valid if i != canonical_idx]
        for i in suppressed:
            original = articles[i].get("_boosted_score", articles[i].get("ai_score", 0))
            articles[i]["_boosted_score"] = max(1, int(original * 0.3))
            articles[i]["_cluster_suppressed"] = True

        canonical_title = articles[canonical_idx].get("title", "")[:60]
        print(
            f"  🔗 Cluster \"{label}\": canonical=\"{canonical_title}\","
            f" suppressed {len(suppressed)} duplicate(s)"
        )

    return articles


if __name__ == "__main__":
    # Test the deduplication
    print("Testing deduplication module...")
    recent = load_recent_citations()
    print(f"\nFound {len(recent)} articles in recent history")

    if recent:
        print("\nMost recent articles:")
        for article in recent[:5]:
            print(f"  - [{article['episode_date']}] {article['title'][:80]}...")
