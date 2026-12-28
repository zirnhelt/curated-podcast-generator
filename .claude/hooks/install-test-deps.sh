#!/usr/bin/env bash
# SessionStart: make `python -m pytest tests/` work in a fresh cloud container.
# Local machines are left alone; reinstalls only when requirements-lock.txt changes.
# A 3.11 venv, as in CI: on the container's own Python 3.13, pip can neither build
# docopt nor replace Debian's httplib2, and one failure installs nothing (2026-12-27).
[ "${CLAUDE_CODE_REMOTE:-}" = "true" ] || exit 0
cd "$CLAUDE_PROJECT_DIR" || exit 0
venv="${HOME}/.cache/cariboo-test-venv"
stamp="${venv}/lock.sha"
want="$(sha256sum requirements-lock.txt | cut -d' ' -f1)"
if [ "$(cat "$stamp" 2>/dev/null)" != "$want" ]; then
  if python3.11 -m venv --clear "$venv" >/dev/null 2>&1 &&
     "$venv/bin/python" -m pip install -q --disable-pip-version-check -r requirements-lock.txt pytest >/dev/null 2>&1; then
    echo "$want" > "$stamp"
  else
    echo "test deps install failed; run: python3.11 -m venv venv && venv/bin/pip install -r requirements-lock.txt pytest" >&2
    exit 0
  fi
fi
# Puts the venv's python first on PATH for the session's Bash commands.
if [ -n "${CLAUDE_ENV_FILE:-}" ]; then
  echo "export PATH=\"$venv/bin:\$PATH\"" >> "$CLAUDE_ENV_FILE"
fi
exit 0
