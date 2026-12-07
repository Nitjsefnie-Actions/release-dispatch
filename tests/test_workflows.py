"""The actionlint job's steps, run as the runner runs them: the conflict-marker scan, actionlint
over every workflow and both sub-actions, and zizmor."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
MARKER_STEP = 'Check no tracked file carries a merge-conflict marker'


def _steps():
    workflow = yaml.load((ROOT / '.github/workflows/actionlint.yml').read_text(encoding='utf-8'),
                         Loader=yaml.BaseLoader)
    return workflow['jobs']['actionlint']['steps']


def _run(name):
    runs = [step['run'] for step in _steps() if step.get('name') == name]
    assert len(runs) == 1, f'expected exactly one step named {name!r}'
    return runs[0]


def run_step(name, cwd, tools=None, **env):
    """Step `name`'s shipped `run:` text under bash -eo pipefail, as the runner runs it, in
    `cwd`, with `tools` (file name -> Python source) as executables ahead of PATH."""
    if sys.platform == 'win32':
        pytest.skip('the job runs on ubuntu-latest; Windows has no POSIX shell stub to drive it')
    bin_dir = cwd.parent / 'bin'
    bin_dir.mkdir(exist_ok=True)
    for tool, source in (tools or {}).items():
        (bin_dir / tool).write_text(f'#!{sys.executable}\n{source}', encoding='utf-8')
        (bin_dir / tool).chmod(0o755)
    bash = shutil.which('bash')
    assert bash, 'bash is not on PATH'
    done = subprocess.run([bash, '--noprofile', '--norc', '-eo', 'pipefail', '-c', _run(name)],
                          cwd=cwd, env={**os.environ, 'PATH': f'{bin_dir}{os.pathsep}'
                                        f'{os.environ["PATH"]}', **env},
                          capture_output=True, text=True, timeout=60, check=False)
    return done.returncode, done.stdout + done.stderr


def _published(event):
    """Check names (a job's `name:`, else its id) the workflows `event` runs publish. A push
    counts only on main; a path-filtered trigger, which no required context can have, counts for
    neither."""
    names = set()
    for path in sorted((ROOT / '.github/workflows').glob('*.yml')):
        workflow = yaml.load(path.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
        if event not in workflow['on']:
            continue
        trigger = workflow['on'][event] or {}
        if {'paths', 'paths-ignore'} & set(trigger) or (
                event == 'push' and 'main' not in trigger.get('branches', ['main'])):
            continue
        names |= {job.get('name', job_id) for job_id, job in workflow['jobs'].items()
                  if 'event_name' not in job.get('if', '')}
    return names


def test_every_check_a_pull_request_run_publishes_is_also_published_on_main():
    # verify waits for every required context but the pull-request-only `gate` (pr-gate.yml, a
    # pull_request_target workflow) on a push run of main's head, so a check the pull request
    # requires and main's push never publishes would refuse every release.
    pull_request = _published('pull_request')
    assert pull_request, 'no workflow runs on pull_request: the reader is broken'
    assert pull_request <= _published('push'), pull_request - _published('push')


def test_the_checks_follow_setup_python_directly():
    # On the interpreter setup-python put on PATH; a stale, mis-scoped head never pays for
    # the installs.
    steps = _steps()
    setup = next(index for index, step in enumerate(steps)
                 if step.get('uses', '').startswith('actions/setup-python@'))
    assert [step.get('name') for step in steps[setup + 1:setup + 3]] == [
        MARKER_STEP, 'Refuse a commit whose scope names a workflow outside the ci type']


def _repo(path, files):
    path.mkdir()
    subprocess.run(['git', 'init', '-q', str(path)], check=True)
    for name, text in files.items():
        (path / name).write_bytes(text.encode('utf-8'))
    subprocess.run(['git', '-C', str(path), 'add', '.'], check=True)
    return path


@pytest.mark.parametrize('files,code,message', (
    ({'a.md': 'prose\n=======x\n<<<<<<<x\n'}, 0, ''),
    ({'a.md': 'prose\n<<<<<<< HEAD\n'}, 1, 'A merge-conflict marker is committed.'),
    ({'a.md': 'prose\n>>>>>>> theirs\n'}, 1, 'A merge-conflict marker is committed.'),
    ({'a.md': 'prose\n=======\n'}, 1, 'A merge-conflict marker is committed.'),
))
def test_the_marker_step_refuses_a_tracked_conflict_marker(tmp_path, files, code, message):
    returncode, output = run_step(MARKER_STEP, _repo(tmp_path / 'repo', files))
    assert (returncode, message in output) == (code, True), output


def test_the_marker_step_reads_a_failed_git_grep_as_a_failure(tmp_path):
    (tmp_path / 'outside').mkdir()
    returncode, output = run_step(MARKER_STEP, tmp_path / 'outside',
                                  GIT_CEILING_DIRECTORIES=str(tmp_path))
    assert (returncode, 'so no marker was looked for' in output) == (128, True), output


def test_actionlint_reads_every_workflow_and_a_wrapper_mirroring_each_sub_action(tmp_path):
    work, temp = tmp_path / 'work', tmp_path / 'runner-temp'
    temp.mkdir()
    shutil.copytree(ROOT / '.github/workflows', work / '.github/workflows')
    for name in ('verify', 'publish'):
        shutil.copytree(ROOT / name, work / name, ignore=shutil.ignore_patterns('__pycache__'))
    record = tmp_path / 'actionlint.json'
    (work / 'actionlint').write_text(
        f'#!{sys.executable}\nimport json, sys\n'
        f'json.dump(sys.argv[1:], open({str(record)!r}, "w"))\n', encoding='utf-8')
    (work / 'actionlint').chmod(0o755)
    python = 'import os, sys\nos.execv(sys.executable, [sys.executable, *sys.argv[1:]])\n'
    returncode, output = run_step('actionlint', work, {'python': python}, RUNNER_TEMP=str(temp))
    assert returncode == 0, output
    wrappers = {name: temp / f'release-dispatch-{name}-workflow.yml'
                for name in ('verify', 'publish')}
    argv = json.loads(record.read_text(encoding='utf-8'))
    assert argv[0] == '-color'
    assert sorted(argv[1:]) == sorted(
        [f'.github/workflows/{path.name}' for path in (ROOT / '.github/workflows').glob('*.yml')]
        + [str(path) for path in wrappers.values()])
    for name, path in wrappers.items():
        action = yaml.load((ROOT / name / 'action.yml').read_text(encoding='utf-8'),
                           Loader=yaml.BaseLoader)
        wrapper = yaml.load(path.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)
        inputs = {key: {'description': spec['description'], 'type': 'string'}
                  for key, spec in action['inputs'].items()}
        assert wrapper['on'] == {'workflow_dispatch': {'inputs': inputs}}
        assert wrapper['permissions'] == {}
        assert wrapper['jobs']['action']['runs-on'] == 'ubuntu-latest'
        # The composite steps verbatim, so actionlint reads the action, not a retyped copy.
        assert wrapper['jobs']['action']['steps'] == [{'uses': f'./{name}'},
                                                      *action['runs']['steps']]


# 0 is a clean audit and 13 a finding (zizmor exits 11-14 on findings, 1 on an audit error it
# retries); the step must hand a finding's status on at once.
@pytest.mark.parametrize('status', (0, 13))
def test_zizmor_audits_every_action_and_the_workflows(tmp_path, status):
    (tmp_path / 'work').mkdir()
    record = tmp_path / 'zizmor.json'
    returncode, output = run_step('zizmor', tmp_path / 'work', {'zizmor': (
        f'import json, sys\njson.dump(sys.argv[1:], open({str(record)!r}, "w"))\n'
        f'sys.exit({status})\n')})
    assert returncode == status, output
    audited = [arg for arg in json.loads(record.read_text(encoding='utf-8'))
               if not arg.startswith('-')]
    assert sorted(audited) == sorted(['.github/workflows/', *(
        path.relative_to(ROOT).as_posix() for path in ROOT.glob('*/action.yml'))])


def test_readme_pin_workflow_checks_each_install_pin_the_readme_carries():
    # readme-pin reads one `uses: <action>@` line per step: one step per README install line.
    pinned = re.findall(r'uses: (Nitjsefnie-Actions/release-dispatch/\w+)@',
                        (ROOT / 'README.md').read_text(encoding='utf-8'))
    workflow = yaml.safe_load(
        (ROOT / '.github/workflows/readme-pin.yml').read_text(encoding='utf-8'))
    steps = workflow['jobs']['readme-pin']['steps']
    checked = [step['with']['action'] for step in steps
               if step.get('uses', '').startswith('Nitjsefnie-Actions/readme-pin@')]
    assert sorted(pinned) == sorted(checked) and len(pinned) == 2, (pinned, checked)
