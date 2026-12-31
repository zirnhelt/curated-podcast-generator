"""The email queue (listener mail) lives in the private curator-data repo.

`config_loader.private_path` resolves against $CURATOR_DATA_DIR when set (CI checks the
private repo out into _data/) and against this repo otherwise, mirroring super-rss-feed.
The producer's own address comes from the PRODUCER_EMAILS secret, never the repo.
"""
import subprocess
from pathlib import Path

import pytest
import yaml

import config_loader
import review_scripts

REPO = Path(__file__).resolve().parent.parent
WORKFLOWS = REPO / '.github' / 'workflows'
QUEUE = 'podcasts/email_queue.json'
AUTH = 'mx.google.com; dmarc=pass (p=NONE) header.from=example.test'


def test_private_path_defaults_to_repo_root(monkeypatch):
    monkeypatch.delenv('CURATOR_DATA_DIR', raising=False)
    assert config_loader.private_path(QUEUE) == REPO / QUEUE


def test_private_path_uses_data_dir(monkeypatch, tmp_path):
    monkeypatch.setenv('CURATOR_DATA_DIR', str(tmp_path))
    assert config_loader.private_path(QUEUE) == tmp_path / QUEUE


def test_private_path_missing_root_raises(monkeypatch, tmp_path):
    monkeypatch.setenv('CURATOR_DATA_DIR', str(tmp_path / 'nope'))
    with pytest.raises(FileNotFoundError, match='CURATOR_DATA_DIR'):
        config_loader.private_path(QUEUE)


@pytest.mark.parametrize('mod', ['email_ingest', 'podcast_generator', 'standing_notes'])
def test_queue_path_goes_through_private_path(mod):
    src = (REPO / f'{mod}.py').read_text(encoding='utf-8')
    assert 'private_path("podcasts/email_queue.json")' in src, mod
    assert '/ "email_queue.json"' not in src and '"podcasts" / "email_queue.json"' not in src, mod


def test_producer_from_env(monkeypatch):
    monkeypatch.setenv('PRODUCER_EMAILS', 'producer@example.test, other@example.test')
    assert config_loader.is_producer_sender('P <producer@example.test>', AUTH)
    assert config_loader.is_producer_sender('other@example.test', AUTH)


def test_producer_needs_env(monkeypatch):
    monkeypatch.delenv('PRODUCER_EMAILS', raising=False)
    assert not config_loader.is_producer_sender('P <producer@example.test>', AUTH)


# Placeholders only: the producer's real address lives in the PRODUCER_EMAILS secret. A new
# personal-looking address in the repo fails here; add a placeholder only if it is one.
ALLOWED_GMAIL = {'producer.test@gmail.com', 'x@gmail.com', 'mailer-daemon@googlemail.com'}


def test_no_personal_address_in_repo():
    out = subprocess.run(['git', 'grep', '-ohE', r'[A-Za-z0-9._%+-]+@g(oogle)?mail\.com', '--', '.', ':!venv'],
                         capture_output=True, text=True, cwd=REPO).stdout
    assert set(out.split()) <= ALLOWED_GMAIL, set(out.split()) - ALLOWED_GMAIL


def test_review_scripts_reads_private_repo():
    assert review_scripts.FEEDBACK_REPO == 'zirnhelt/curator-data'


def test_queue_is_git_ignored():
    assert subprocess.run(['git', 'check-ignore', '-q', '--no-index', QUEUE], cwd=REPO).returncode == 0
    assert subprocess.run(['git', 'check-ignore', '-q', '--no-index', '_data/x'], cwd=REPO).returncode == 0


def _jobs():
    for wf in sorted(WORKFLOWS.glob('*.yml')):
        for name, job in (yaml.safe_load(wf.read_text(encoding='utf-8')).get('jobs') or {}).items():
            yield wf.name, name, job


QUEUE_USERS = ('python email_ingest.py', 'python standing_notes.py',
               'python podcast_generator.py --stage script', 'python podcast_generator.py --stage all')


def test_queue_jobs_check_out_private_data():
    seen = 0
    for wf, name, job in _jobs():
        steps = job.get('steps', [])
        runs = '\n'.join(str(s.get('run', '')) for s in steps)
        if not any(u in runs for u in QUEUE_USERS):
            continue
        seen += 1
        assert (job.get('env') or {}).get('CURATOR_DATA_DIR') == '${{ github.workspace }}/_data', (wf, name)
        co = [s for s in steps if (s.get('with') or {}).get('repository') == 'zirnhelt/curator-data']
        assert co and co[0]['with'].get('path') == '_data', (wf, name)
        assert 'CURATOR_DATA_TOKEN' in co[0]['with'].get('token', ''), (wf, name)
    assert seen >= 2


def test_queue_never_committed_or_deployed_publicly():
    # The security audit may still mention the file; what may not happen is a public
    # commit (commit-push paths, git add) or a copy into the Pages output.
    for wf, name, job in _jobs():
        for step in job.get('steps', []):
            if 'commit-push' in str(step.get('uses', '')):
                w = step.get('with') or {}
                if w.get('working-directory') != '_data':
                    assert 'email_queue' not in str(w.get('paths', '')), (wf, name, step.get('name'))
            run = str(step.get('run', ''))
            if run.lstrip().startswith('cd _data'):
                continue   # the private checkout
            for line in run.splitlines():
                if 'email_queue' in line and ('git add' in line or line.strip().startswith('cp ')):
                    assert '_data' in line, (wf, name, line)


PRIVATE_FILES = ['claims_left', 'outside_grade_lines']


@pytest.mark.parametrize('stem', PRIVATE_FILES)
def test_doubted_claims_are_git_ignored_and_committed_only_to_curator_data(stem):
    """The claim check's left claims (2026-12-29) and the outside grader's doubted ones: private only."""
    assert subprocess.run(['git', 'check-ignore', '-q', '--no-index', f'podcasts/{stem}.json'],
                          cwd=REPO).returncode == 0
    staged = []
    for wf, name, job in _jobs():
        for step in job.get('steps', []):
            w = step.get('with') or {}
            if 'commit-push' in str(step.get('uses', '')) and stem in str(w.get('paths', '')):
                staged.append((wf, w.get('working-directory')))
            assert stem not in str(step.get('run', '')), (wf, name, step.get('name'))
    assert staged == [('daily-podcast.yml', '_data')]


def test_review_scripts_step_uses_private_token():
    found = False
    for wf, name, job in _jobs():
        for step in job.get('steps', []):
            if 'review_scripts.py' in str(step.get('run', '')):
                found = True
                assert (step.get('env') or {}).get('GH_TOKEN') == '${{ secrets.CURATOR_DATA_TOKEN }}', (wf, name)
    assert found


def test_ingest_passes_producer_secret():
    for wf, name, job in _jobs():
        for step in job.get('steps', []):
            if 'python email_ingest.py' in str(step.get('run', '')):
                assert (step.get('env') or {}).get('PRODUCER_EMAILS') == '${{ secrets.PRODUCER_EMAILS }}', (wf, name)


def test_private_commits_go_through_commit_push_and_never_fail_the_run():
    # The house rule (workflows commit only through commit-push) holds for curator-data too,
    # and a private push that misses must not cost the episode (fatal stays off).
    private = []
    for wf, name, job in _jobs():
        for step in job.get('steps', []):
            run = str(step.get('run', ''))
            assert not ('_data' in run and 'git push' in run), (wf, name, step.get('name'))
            w = step.get('with') or {}
            if 'commit-push' in str(step.get('uses', '')) and w.get('working-directory') == '_data':
                private.append((wf, name))
                assert str(w.get('fatal', 'false')) == 'false', (wf, name, step.get('name'))
    assert {('daily-podcast.yml', 'generate-podcast'), ('ingest-emails.yml', 'ingest'),
            ('periodic-review.yml', 'review')} <= set(private), private


def test_commit_push_action_takes_a_working_directory():
    action = yaml.safe_load((REPO / '.github/actions/commit-push/action.yml').read_text(encoding='utf-8'))
    assert 'working-directory' in action['inputs']
    run = action['runs']['steps'][0]['run']
    assert 'cd "$INPUT_WORKING_DIRECTORY"' in run


def test_review_job_writes_the_verdict_table_to_curator_data():
    job = yaml.safe_load((WORKFLOWS / 'periodic-review.yml').read_text(encoding='utf-8'))['jobs']['review']
    assert (job.get('env') or {}).get('CURATOR_DATA_DIR') == '${{ github.workspace }}/_data'
    co = [s for s in job['steps'] if (s.get('with') or {}).get('repository') == 'zirnhelt/curator-data']
    assert co and co[0]['with'].get('path') == '_data'
    commits = [s.get('with') or {} for s in job['steps'] if 'commit-push' in str(s.get('uses', ''))]
    assert any(c.get('working-directory') == '_data' and 'reviews/' in c.get('paths', '') for c in commits)
