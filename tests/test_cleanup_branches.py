"""The daily branch cleanup deletes finished branches and never unmerged work."""

import os
import subprocess
import textwrap
from pathlib import Path

WORKFLOW = Path(__file__).parent.parent / ".github/workflows/cleanup-branches.yml"

# branch -> (PR rows, tip sha, commits ahead of main); None is a failed lookup.
BRANCHES = {
    "claude/unmerged": ("", "aaa", "2"),
    "claude/open": ("open bbb", "bbb", "1"),
    "claude/merged": ("", "ccc", "0"),
    "claude/squashed": ("closed ddd", "ddd", "1"),
    "claude/reused": ("closed old", "eee", "3"),
    "claude/reopened": ("closed fff\nopen fff", "fff", "0"),
    "claude/pr-lookup-fails": (None, "ggg", "0"),
    "claude/compare-fails": ("", None, None),
}


def _script() -> str:
    return textwrap.dedent(WORKFLOW.read_text("utf-8").split("        run: |\n")[1])


def test_only_finished_branches_are_deleted(tmp_path: Path) -> None:
    def case(pattern: str, value: str | None) -> str:
        body = "exit 1" if value is None else f"printf '%s\\n' '{value}'"
        return f"  {pattern}) {body} ;;\n"

    deleted = tmp_path / "deleted"
    fake = ("#!/usr/bin/env bash\n"
            f"case \"$*\" in *'-X DELETE'*) echo \"$2\" >> '{deleted}'; exit 0 ;; esac\n"
            "case \"$2\" in\n"
            + case("*/branches\\?*", "\n".join(["main", *BRANCHES])))
    for name, (prs, tip, ahead) in BRANCHES.items():
        fake += (case(f"*head=o:{name}\\&*", prs) + case(f"*/ref/heads/{name}", tip)
                 + case(f"*/compare/main...{name}", ahead))
    gh = tmp_path / "gh"
    gh.write_text(fake + "  *) exit 1 ;;\nesac\n")
    gh.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}", "EVENT_NAME": "schedule",
           "OWNER": "o", "GITHUB_REPOSITORY": "o/r", "HEAD_REF": ""}
    # The runner's own shell flags.
    run = subprocess.run(["bash", "-e", "-c", _script()], env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    names = {line.split("/heads/")[1] for line in deleted.read_text().splitlines()}
    assert names == {"claude/merged", "claude/squashed"}, run.stdout
