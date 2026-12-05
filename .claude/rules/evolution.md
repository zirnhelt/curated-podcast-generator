---
paths:
  - "evolution/**"
  - "config/podcast.json"
  - ".github/workflows/evolve.yml"
---
<!-- Claude Code loads this file when a matching path is read or edited. Keep each rule to
     one or two lines; the story goes in docs/decisions/evolution.md. -->

### Evolution policy — see [docs/decisions/evolution.md](../../docs/decisions/evolution.md)

- **Hands off unless asked.** Never edit `evolution/` (code, `tunables.yaml` bounds or anchors, ledger, grades) or `evolve.yml` unless the producer asks in that session. A value in `config/podcast.json` that `tunables.yaml` lists is the auto-tuner's: change it by hand only when the producer asks, and expect it to show up as a confounder.
- **Only `evolve.yml` merges `auto-tune` PRs**, and only after `config_loader.py`, the full suite and `evolve.py check` pass in the same job. `GITHUB_TOKEN` PRs trigger no other CI.
- **Shadow is the default.** `MODE` is `live` only when `vars.EVOLUTION_MODE` is exactly `live`. Every step that pushes, opens a PR or merges is gated on `env.MODE == 'live'` (`tests/test_evolve_workflow.py`); shadow never opens even a draft.
- **Propose order is load-bearing:** nothing writes a tracked file before `propose`; the ledger is committed on `main` through `commit-push` before the branch is checked out. A non-zero `propose` stops the job with nothing committed.
- **Fail closed.** An unreadable sibling ledger (not 404) or a failed open-PR count holds the lock. An inconclusive change reverts.
- **Every ledger write goes through `append_event`** (atomic, schema-checked). Tests use `tmp_path` ledgers, never `evolution/*.jsonl`.
