"""Tests for dedup_articles module."""

import json
from datetime import datetime, timedelta

import pytest
from unittest.mock import MagicMock

import dedup_articles
from dedup_articles import normalize_title, title_similarity, format_evolving_story_context, cluster_and_rescore_corpus, load_recent_citations


class TestNormalizeTitle:
    def test_removes_source_tags(self):
        assert normalize_title("[CNN] Breaking News Story") == "breaking news story"

    def test_strips_whitespace(self):
        assert normalize_title("  Hello World  ") == "hello world"

    def test_lowercases(self):
        assert normalize_title("ALL CAPS TITLE") == "all caps title"

    def test_empty_string(self):
        assert normalize_title("") == ""


class TestTitleSimilarity:
    def test_identical_titles(self):
        assert title_similarity("Breaking News", "Breaking News") == 1.0

    def test_completely_different(self):
        assert title_similarity("abc xyz", "123 456") < 0.3

    def test_similar_titles(self):
        sim = title_similarity(
            "Tesla Announces New Battery Tech",
            "Tesla Reveals New Battery Technology"
        )
        assert sim > 0.6

    def test_source_tags_ignored(self):
        sim = title_similarity(
            "[Reuters] AI Breakthrough",
            "[AP News] AI Breakthrough"
        )
        assert sim > 0.8


class TestFormatEvolvingStoryContext:
    def test_empty_list(self):
        assert format_evolving_story_context([]) == ""

    def test_formats_stories(self):
        stories = [{
            "article": {"title": "New Update on AI Law"},
            "original_date": "2026-01-30",
            "original_title": "AI Law Proposed",
            "similarity": 0.75,
        }]
        result = format_evolving_story_context(stories)
        assert "EVOLVING STORIES" in result
        assert "New Update on AI Law" in result
        assert "2026-01-30" in result


def _write_citations(directory, date_str, url="https://example.com/story"):
    payload = {
        "episode": {"date": date_str},
        "segments": {
            "news": {"articles": [{"url": url, "title": f"Story from {date_str}"}]}
        },
    }
    path = directory / f"citations_{date_str}_some_theme.json"
    path.write_text(json.dumps(payload), encoding="utf-8")


class TestLoadRecentCitations:
    """Window regression tests: the same-weekday episode exactly 7 days ago
    fed by the same rolling feed cache must always be inside the window
    (it was silently excluded by a time-of-day cutoff on 2026-07-03)."""

    def test_exactly_seven_days_ago_included(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dedup_articles, "PODCASTS_DIR", tmp_path)
        date_str = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        _write_citations(tmp_path, date_str)
        citations = load_recent_citations()
        assert [c["episode_date"] for c in citations] == [date_str]

    def test_exactly_eight_days_ago_included(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dedup_articles, "PODCASTS_DIR", tmp_path)
        date_str = (datetime.now() - timedelta(days=8)).strftime("%Y-%m-%d")
        _write_citations(tmp_path, date_str)
        assert len(load_recent_citations()) == 1

    def test_nine_days_ago_excluded(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dedup_articles, "PODCASTS_DIR", tmp_path)
        date_str = (datetime.now() - timedelta(days=9)).strftime("%Y-%m-%d")
        _write_citations(tmp_path, date_str)
        assert load_recent_citations() == []


def _write_aired(directory, days_ago, url, discussed=True, segment="news_roundup"):
    date_str = (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d")
    row = {"url": url, "title": f"[Pique] Story aired {date_str}"}
    if discussed is not None:
        row["discussed"] = discussed
    payload = {"episode": {"date": date_str}, "segments": {segment: {"articles": [row]}}}
    (directory / f"citations_{date_str}_some_theme.json").write_text(json.dumps(payload),
                                                                     encoding="utf-8")


class TestAiredLinksNeverReturn:
    """2026-12-28: a gas station's fine aired from the same link it had on 12-12; the
    exact-link check read 8 days and the upstream pool still carried the article."""

    def _dedup(self, url):
        kept, _ = dedup_articles.deduplicate_articles(
            [{"url": url, "title": "[Pique] B.C. gas station fined for a multi-year leak"}])
        return kept

    def test_a_link_that_aired_weeks_ago_is_skipped(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dedup_articles, "PODCASTS_DIR", tmp_path)
        _write_aired(tmp_path, 16, "https://example.com/gas-station-fine")
        assert load_recent_citations() == []
        assert self._dedup("https://example.com/gas-station-fine") == []

    def test_a_deep_dive_link_counts_and_an_old_row_without_the_flag_counts(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dedup_articles, "PODCASTS_DIR", tmp_path)
        _write_aired(tmp_path, 40, "https://example.com/a", segment="deep_dive")
        _write_aired(tmp_path, 200, "https://example.com/b", discussed=None)
        assert dedup_articles.load_aired_urls() == {"https://example.com/a", "https://example.com/b"}

    def test_a_link_cited_but_never_told_can_return_after_the_window(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dedup_articles, "PODCASTS_DIR", tmp_path)
        _write_aired(tmp_path, 16, "https://example.com/untold", discussed=False)
        assert len(self._dedup("https://example.com/untold")) == 1

    def test_inside_the_window_a_cited_link_is_skipped_told_or_not(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dedup_articles, "PODCASTS_DIR", tmp_path)
        _write_aired(tmp_path, 3, "https://example.com/untold", discussed=False)
        assert self._dedup("https://example.com/untold") == []


def _make_client(clusters):
    """Return a mock Anthropic client whose messages.create returns the given clusters."""
    response = MagicMock()
    response.content = [MagicMock(type="text", text=json.dumps({"clusters": clusters}))]
    client = MagicMock()
    client.messages.create.return_value = response
    return client


class TestClusterAndRescore:
    def _articles(self):
        return [
            {"title": "EFF quits X", "summary": "EFF leaves X platform", "_boosted_score": 80, "ai_score": 80},
            {"title": "EFF leaves Twitter", "summary": "EFF departs X", "_boosted_score": 60, "ai_score": 60},
            {"title": "EFF drops X account", "summary": "EFF no longer on X", "_boosted_score": 50, "ai_score": 50},
            {"title": "Unrelated tech story", "summary": "Something else", "_boosted_score": 75, "ai_score": 75},
        ]

    def test_no_client_returns_unchanged(self):
        articles = self._articles()
        result = cluster_and_rescore_corpus(articles, "Tech", client=None)
        assert result is articles

    def test_empty_articles_returns_unchanged(self):
        result = cluster_and_rescore_corpus([], "Tech", client=_make_client([]))
        assert result == []

    def test_no_clusters_returns_unchanged_scores(self):
        articles = self._articles()
        client = _make_client([])
        result = cluster_and_rescore_corpus(articles, "Tech", client=client)
        for orig, res in zip(articles, result):
            assert res["_boosted_score"] == orig["_boosted_score"]

    def test_canonical_article_score_unchanged(self):
        articles = self._articles()
        # Indices 0, 1, 2 form a cluster; article 0 has highest score (80)
        client = _make_client([{"label": "EFF quitting X", "indices": [0, 1, 2]}])
        result = cluster_and_rescore_corpus(articles, "Tech", client=client)
        assert result[0]["_boosted_score"] == 80
        assert not result[0].get("_cluster_suppressed")

    def test_duplicates_are_penalized(self):
        articles = self._articles()
        client = _make_client([{"label": "EFF quitting X", "indices": [0, 1, 2]}])
        result = cluster_and_rescore_corpus(articles, "Tech", client=client)
        # Indices 1 and 2 should be penalized to 30% of original
        assert result[1]["_boosted_score"] == max(1, int(60 * 0.3))
        assert result[2]["_boosted_score"] == max(1, int(50 * 0.3))
        assert result[1]["_cluster_suppressed"] is True
        assert result[2]["_cluster_suppressed"] is True

    def test_topic_cluster_tag_added_to_all_in_cluster(self):
        articles = self._articles()
        client = _make_client([{"label": "EFF quitting X", "indices": [0, 1, 2]}])
        result = cluster_and_rescore_corpus(articles, "Tech", client=client)
        assert result[0]["_topic_cluster"] == "EFF quitting X"
        assert result[1]["_topic_cluster"] == "EFF quitting X"
        assert result[2]["_topic_cluster"] == "EFF quitting X"

    def test_fenced_json_response_parsed(self):
        # 2026-07-07: Haiku wrapped the JSON in ```json fences despite the
        # prompt, and the bare json.loads failed both attempts.
        articles = self._articles()
        fenced = "```json\n" + json.dumps(
            {"clusters": [{"label": "EFF quitting X", "indices": [0, 1, 2]}]}) + "\n```"
        response = MagicMock()
        response.content = [MagicMock(type="text", text=fenced)]
        client = MagicMock()
        client.messages.create.return_value = response

        result = cluster_and_rescore_corpus(articles, "Tech", client=client)
        assert client.messages.create.call_count == 1
        assert result[1]["_cluster_suppressed"] is True
        assert result[0]["_topic_cluster"] == "EFF quitting X"

    def test_singleton_articles_unaffected(self):
        articles = self._articles()
        client = _make_client([{"label": "EFF quitting X", "indices": [0, 1, 2]}])
        result = cluster_and_rescore_corpus(articles, "Tech", client=client)
        # Index 3 is not in any cluster
        assert result[3]["_boosted_score"] == 75
        assert not result[3].get("_cluster_suppressed")
        assert not result[3].get("_topic_cluster")

    def test_invalid_json_fallback_returns_unchanged(self):
        response = MagicMock()
        response.content = [MagicMock(type="text", text="this is not json {{{{")]
        client = MagicMock()
        client.messages.create.return_value = response
        articles = self._articles()
        result = cluster_and_rescore_corpus(articles, "Tech", client=client)
        # Should fall back and return originals unchanged
        for orig, res in zip(articles, result):
            assert res["_boosted_score"] == orig["_boosted_score"]

    def test_claude_exception_fallback_returns_unchanged(self):
        client = MagicMock()
        client.messages.create.side_effect = Exception("API error")
        articles = self._articles()
        result = cluster_and_rescore_corpus(articles, "Tech", client=client)
        assert result is articles

    def test_single_index_cluster_ignored(self):
        articles = self._articles()
        # A "cluster" with only one article should be a no-op
        client = _make_client([{"label": "Lone story", "indices": [0]}])
        result = cluster_and_rescore_corpus(articles, "Tech", client=client)
        for orig, res in zip(articles, result):
            assert res["_boosted_score"] == orig["_boosted_score"]

    def test_original_articles_not_mutated(self):
        articles = self._articles()
        client = _make_client([{"label": "EFF quitting X", "indices": [0, 1, 2]}])
        cluster_and_rescore_corpus(articles, "Tech", client=client)
        # Original list items must not have been modified
        assert articles[1]["_boosted_score"] == 60
        assert not articles[1].get("_cluster_suppressed")


class TestCohereEmbeddings:
    """USE_COHERE was off from the day the module landed, so nothing noticed
    that its embedding path could never work: it read `embeddings.float`
    (the SDK field is `float_`) and sent ~230 texts where Cohere takes 96."""

    @staticmethod
    def _client(calls, fail=False):
        class _Embeddings:
            def __init__(self, n):
                self.float_ = [[1.0, float(i)] for i in range(n)]

        class _Client:
            def embed(self, texts, **kw):
                if fail:
                    raise RuntimeError("boom")
                calls.append(len(texts))
                return type("R", (), {"embeddings": _Embeddings(len(texts))})()
        return _Client()

    @pytest.fixture
    def cohere(self, monkeypatch):
        import cohere_enrichment as ce
        monkeypatch.setattr(ce, "COHERE_ENABLED", True)
        monkeypatch.setattr(ce, "_used", False)
        monkeypatch.setattr(ce, "_degradations", [])
        return ce

    def test_embeds_in_batches_of_96_from_float_(self, cohere, monkeypatch):
        calls = []
        monkeypatch.setattr(cohere, "_get_client", lambda: self._client(calls))
        vectors = cohere._embed([f"t{i}" for i in range(230)])
        assert calls == [96, 96, 38]
        assert len(vectors) == 230
        assert cohere.was_used()

    def test_a_failure_is_a_degradation_not_silence(self, cohere, monkeypatch):
        monkeypatch.setattr(cohere, "_get_client", lambda: self._client([], fail=True))
        assert cohere._embed(["a", "b"], "same-story clustering") is None
        rows = cohere.drain_degradations()
        assert rows and rows[0].startswith("same-story clustering")
        assert "RuntimeError" in rows[0]
        assert cohere.drain_degradations() == []
        assert not cohere.was_used()

    def test_evolving_story_check_survives_a_large_history(self, cohere, monkeypatch):
        calls = []
        monkeypatch.setattr(cohere, "_get_client", lambda: self._client(calls))
        new = [{"title": f"n{i}", "summary": "", "url": f"n{i}"} for i in range(80)]
        past = [{"title": f"p{i}", "summary": "", "url": f"p{i}"} for i in range(150)]
        assert cohere.detect_evolving_stories(new, past) is not None
        assert max(calls) <= cohere.EMBED_BATCH_SIZE

    def test_clustering_vectors_answer_similarity_without_another_call(self, cohere, monkeypatch):
        calls = []
        monkeypatch.setattr(cohere, "_get_client", lambda: self._client(calls))
        monkeypatch.setattr(cohere, "_vectors", {})
        arts = [{"title": t, "summary": "", "url": t} for t in ("a", "b", "c")]
        assert cohere.cluster_articles(arts) is not None
        assert calls == [3]
        pairs = cohere.similar_pairs(arts + [{"title": "never embedded", "url": "x"}])
        assert calls == [3]
        assert [(a["url"], b["url"]) for _, a, b in pairs] == [("b", "c"), ("a", "b"), ("a", "c")]
        assert pairs[0][0] >= pairs[1][0] >= pairs[2][0]
        assert len(cohere.similar_pairs(arts, limit=1)) == 1

    def test_disabled_is_a_no_op(self, monkeypatch):
        import cohere_enrichment as ce
        monkeypatch.setattr(ce, "COHERE_ENABLED", False)
        assert ce.cluster_articles([{"title": "a"}, {"title": "b"}]) is None
        assert ce.rerank_for_deep_dive("Theme", [{"title": "a"}], 1) is None


class TestClosestPastStory:
    """2026-12-30: the update check's cutoff (0.88) was never fitted, and it embedded the past
    side as a bare title. It now reads "title summary" on both sides and logs the night's
    closest pairs, matched or not, so the cutoff can be refit from them."""

    def test_past_rows_carry_their_summary_and_whether_they_aired(self, tmp_path, monkeypatch):
        monkeypatch.setattr(dedup_articles, "PODCASTS_DIR", tmp_path)
        _write_aired(tmp_path, 2, "https://example.com/a", discussed=False)
        row = load_recent_citations()[0]
        assert row["discussed"] is False and "summary" in row

    def test_closest_pairs_are_logged_and_a_match_names_its_past_story(self, monkeypatch, capsys):
        import cohere_enrichment as ce
        monkeypatch.setattr(ce, "COHERE_ENABLED", True)
        monkeypatch.setattr(ce, "_embed", lambda texts, purpose="": [[1.0, 0.0], [0.0, 1.0],
                                                                      [0.99, 0.1], [0.6, 0.8]])
        new = [{"title": "Gas station fined again", "url": "https://n/1"},
               {"title": "Arena budget", "url": "https://n/2"}]
        past = [{"title": "Gas station fined", "url": "https://p/1", "summary": "105,000 litres",
                 "episode_date": "2026-12-12", "discussed": True},
                {"title": "Council meets", "url": "https://p/2", "episode_date": "2026-12-11"}]
        out = ce.detect_evolving_stories(new, past)
        assert out[0]["original_url"] == "https://p/1" and out[0]["original_discussed"] is True
        assert out[0]["original_summary"] == "105,000 litres" and out[1] is None
        log = capsys.readouterr().out
        assert "Closest past story, top 2 of 2" in log
        assert log.index("Gas station fined again") < log.index("Arena budget")
