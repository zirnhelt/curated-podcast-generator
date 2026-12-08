# Sibling Repository Contract
- **Upstream Producer (`zirnhelt/super-rss-feed`):** Fetches, normalizes, deduplicates, and outputs aggregated RSS/Atom XML feeds.
- **Downstream Consumer (`zirnhelt/curated-podcast-generator`):** Ingests the XML feeds produced by `super-rss-feed`, filters items, synthesizes TTS audio, and publishes podcast RSS with `<enclosure>` and `itunes:*` metadata.
- **Shared Invariants:**
  1. XML element names, namespaces, `<guid>` stability, and UTC timestamp formats emitted by `super-rss-feed` must match what `curated-podcast-generator` expects.
  2. Any change to feed item fields, HTML sanitization, or error fallback behavior upstream must be checked for breaking changes downstream.
