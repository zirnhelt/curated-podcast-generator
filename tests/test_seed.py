"""Tests for seed.py, run against a tmp copy of the seeds and tags files."""

import json
import sys

import pytest

import seed


@pytest.mark.parametrize("command", [["url", "https://example.com/a"], ["thought", "An idea"]])
def test_a_tagged_seed_saves_beside_untagged_ones(monkeypatch, tmp_path, command):
    """An untagged seed is stored with "tag": null. The retired bespoke trigger
    called .lower() on it, so every tagged seed after it was lost (2026-12-31)."""
    seeds = tmp_path / "content_seeds.json"
    seeds.write_text(json.dumps({"version": 1, "seeds": [
        {"id": "old", "tag": None, "status": "pending"}]}))
    monkeypatch.setattr(seed, "SEEDS_FILE", seeds)
    monkeypatch.setattr(seed, "TAGS_FILE", tmp_path / "tags.json")
    monkeypatch.setattr(seed, "TAGS_TXT", tmp_path / "tags.txt")
    monkeypatch.setattr(sys, "argv", ["seed.py", *command, "--tag", "Water"])

    seed.main()

    saved = json.loads(seeds.read_text())["seeds"]
    assert [s["tag"] for s in saved] == [None, "water"]
    assert (tmp_path / "tags.txt").read_text() == "water"
