# Sibling Repos: Podcast Generator + Super RSS Feed

This project depends on a sibling repository at runtime. This document covers how the two repos relate and how to coordinate changes across them.

## The Relationship

```
super-rss-feed (producer)          curated-podcast-generator (consumer)
─────────────────────────          ────────────────────────────────────
Scores and categorizes articles    Fetches scored articles at runtime
Deploys JSON to GitHub Pages  ──►  Reads JSON from GitHub Pages URL
```

There is no git submodule, no build-time link, and no shared package. The coupling is entirely through published HTTP endpoints on GitHub Pages.

### Data Endpoints

The podcast generator fetches from `https://zirnhelt.github.io/super-rss-feed/`:

| Endpoint | Purpose |
|---|---|
| `feed-podcast-{monday..sunday}.json` | **The day's article pool** — theme-scored, the main input |
| `scored_articles_cache.json` | Article scores from Claude |
| `feed-local.json` | Local news articles |
| `feed-ai-tech.json` | AI and technology articles |
| `feed-climate.json` | Climate articles |
| `feed-homelab.json` | Homelab articles |
| `feed-news.json` | General news articles |
| `feed-science.json` | Science articles |
| `feed-wellness.json` | Wellness articles: read only when Health, Wellness & Aging is starved (`supplement_feed`) |
| `feed-scifi.json` | Sci-fi articles |

These URLs are configured via `SUPER_RSS_BASE_URL` in `podcast_generator.py`.

Two reads are not over Pages, both for the Sunday Meta Moment and both from the GitHub API:

- On a thin week, `super-rss-feed`'s commit subjects (`get_upstream_changelog`, paths in `UPSTREAM_GENERATION_PATHS`). Commit subjects there can reach the air, so write them in plain language.
- Every week, `weekly-state-article.json` on its `main` (`get_upstream_week_changes`): `date_published` and `_changes`, a list of one-line strings written by `generate_weekly_report.get_week_changes()` in that repo's Saturday weekly run. Older than 7 days is ignored. Renaming either key silently empties the upstream half of the segment, so change both repos together.

---

## Deployment Order

The feed system must deploy before the podcast generator consumes it. For breaking changes to the JSON format:

1. Update `super-rss-feed` with the new format
2. Deploy it to GitHub Pages
3. Verify the data is live at the endpoint URLs above
4. Update `curated-podcast-generator` to consume the new format
5. Test locally, then deploy

**Additive changes** (new fields) are safe — the podcast generator ignores fields it doesn't use. **Removals or renames** are breaking — check which fields `podcast_generator.py` actually reads before changing them.

### The podcast-feed contract

The fields this repo reads from `feed-podcast-{day}.json` are listed once on each side, and each side checks its own half:

| Side | List | Check |
|---|---|---|
| Writer (`super-rss-feed`) | `PODCAST_FEED_CONTRACT` in `super_rss_curator_json.py` | `tests/test_podcast_feed_contract.py` — every listed key is in the item and `_podcast` literals `generate_podcast_feed()` writes |
| Reader (this repo) | `FEED_CONTRACT_ITEM_FIELDS` / `FEED_CONTRACT_FEED_FIELDS` in `podcast_generator.py` | `_check_feed_contract()` degrades `script/feed-contract` at fetch time; `TestFeedContract` checks every listed field is really read |

The two lists must match; change both in the same pair of PRs. A dropped field no longer fails silently: CI in the writer goes red, and the reader's run report carries the row.

---

## Local Development Across Both Repos

### Directory layout

Clone both repos as siblings:

```
~/
├── curated-podcast-generator/
└── super-rss-feed/
```

### Testing integration locally

To test changes to the feed format without deploying:

```bash
# Serve super-rss-feed output locally
cd ~/super-rss-feed
python3 -m http.server 8000

# Temporarily point the podcast generator at localhost
# In podcast_generator.py, change SUPER_RSS_BASE_URL to:
#   "http://localhost:8000"
# Then run the generator as normal
cd ~/curated-podcast-generator
python podcast_generator.py
```

Remember to revert `SUPER_RSS_BASE_URL` before committing.

---

## Keeping Changes in Sync

When a change spans both repos:

- **Reference the other repo** in each commit message (e.g., "Requires zirnhelt/super-rss-feed#12" or "Companion to curated-podcast-generator@abc123")
- **Don't merge the consumer side** (podcast generator) until the producer side (super-rss-feed) is deployed and verified
- **Check shared concepts** — category names and scoring criteria appear in both repos. When updating categories or interests in one, check the other for corresponding changes. The ROADMAP tracks "shared interest/scoring config" as a long-term goal

---

## Shared spend

The two repos draw on one Brave Search key and its monthly cap, which is also the podcast's research budget. Read Brave's per-key usage export before trusting an estimate. Brave Answers is a separate plan with its own monthly credit, used only by this repo.

## Monitoring and Failure

The podcast generator exits cleanly if the feed data is unavailable or stale. This is by design — a feed outage should never produce a bad episode.

To verify integration after deploying feed changes:

1. Check that the GitHub Pages data is live (visit the endpoint URLs)
2. Manually trigger the podcast workflow: **Actions → Daily Podcast Generation → Run workflow**
3. Review the workflow logs for fetch errors

The daily GitHub Actions run is the primary signal that both repos are healthy together. A failed run usually means the feed data is stale, unreachable, or has changed format.
