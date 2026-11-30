"""The actionlint job's steps, run as the runner runs them: the conflict-marker scan, the README
pin check, actionlint over every workflow and both sub-actions, and zizmor."""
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
PIN_STEP = 'Check the README install pin is the newest release or the one before'
RELEASES = 'repos/o/r/releases'
A, B, C = 'a' * 40, 'b' * 40, 'c' * 40

# A `gh api` double: it reads the endpoint, -H, --paginate and --jq as gh does, serves each
# answer in pages of the endpoint's per_page (gh's default 30), only the first page without
# --paginate, applies --jq to each page with jq -r, and refuses every other call.
GH = '''import json, subprocess, sys
from urllib.parse import parse_qs
args, endpoint, jq, paginate = sys.argv[2:], None, None, False
if sys.argv[1:2] != ['api']:
    sys.exit(f'gh refused: {sys.argv[1:]}')
while args:
    arg = args.pop(0)
    if arg == '--paginate':
        paginate = True
    elif arg in ('-H', '--jq'):
        value = args.pop(0)
        jq = value if arg == '--jq' else jq
    elif arg.startswith('-') or endpoint is not None:
        sys.exit(f'gh refused: {arg}')
    else:
        endpoint = arg
path, _, query = endpoint.partition('?')
body = json.load(open(ANSWERS, encoding='utf-8')).get(path)
if body is None:
    sys.exit(f'gh refused: {path}')
size = int(parse_qs(query).get('per_page', ['30'])[0])
pages = ([body[i:i + size] for i in range(0, max(len(body), 1), size)]
         if isinstance(body, list) else [body])
for page in pages if paginate else pages[:1]:
    sys.stdout.write(subprocess.run(['jq', '-r', jq], input=json.dumps(page), text=True,
                                    capture_output=True, check=True).stdout)
'''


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
    assert [step.get('name') for step in steps[setup + 1:setup + 4]] == [
        MARKER_STEP, 'Refuse a commit whose scope names a workflow outside the ci type', PIN_STEP]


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


def _readme(verify=f'{A} # v1.1.0', publish=None):
    """The shipped README with each install pin's `<ref> # <comment>` replaced, whatever it
    reads today."""
    text = (ROOT / 'README.md').read_text(encoding='utf-8')
    for name, pin in (('verify', verify), ('publish', verify if publish is None else publish)):
        text, hits = re.subn(rf'(uses: Nitjsefnie-Actions/release-dispatch/{name}@)\S+ # \S+',
                             lambda found, pin=pin: found[1] + pin, text)
        assert hits == 1, f'README.md must carry one {name} install pin'
    return text


def _released(*tags, drafts=0):
    """The releases list, newest first: `drafts` drafts and prereleases, then `tags`."""
    return ([{'tag_name': f'v9.0.{n}', 'draft': n % 2 == 0, 'prerelease': n % 2 == 1}
             for n in range(drafts)]
            + [{'tag_name': tag, 'draft': False, 'prerelease': False} for tag in tags])


def _commit(tag):
    return f'repos/o/r/commits/{tag}'


@pytest.mark.parametrize('readme,answers,code,message', (
    # No release yet: the placeholder passes and names the pin.
    (_readme('<sha> # v1.0.0'), {RELEASES: []}, 0,
     "No release is published yet, so README.md's pin <sha> names none."),
    (_readme(), {RELEASES: _released('v1.1.0', 'v1.0.0'), _commit('v1.1.0'): {'sha': A}}, 0,
     'README.md pins v1.1.0.'),
    # The release before the newest still counts: the newest tags main after the README moved.
    (_readme(f'{A} # v1.0.0'), {RELEASES: _released('v1.1.0', 'v1.0.0'),
                                _commit('v1.1.0'): {'sha': B}, _commit('v1.0.0'): {'sha': A}},
     0, 'README.md pins v1.0.0.'),
    # Drafts and prereleases never count, however many come first: past one page of them.
    (_readme(f'{A} # v1.0.0'), {RELEASES: _released('v1.1.0', 'v1.0.0', drafts=101),
                                _commit('v1.1.0'): {'sha': B}, _commit('v1.0.0'): {'sha': A}},
     0, 'README.md pins v1.0.0.'),
    (_readme('<sha> # v1.0.0'), {RELEASES: _released('v1.0.0', drafts=12),
                                 _commit('v1.0.0'): {'sha': A}}, 1,
     'README.md pins <sha>, which is neither of the newest two releases (v1.0.0).'),
    (_readme(f'{C} # v1.0.0'), {RELEASES: _released('v1.1.0', 'v1.0.0', 'v0.9.0'),
                                _commit('v1.1.0'): {'sha': B}, _commit('v1.0.0'): {'sha': A},
                                _commit('v0.9.0'): {'sha': C}}, 1,
     f'README.md pins {C}, which is neither of the newest two releases (v1.1.0 v1.0.0).'),
    (_readme(f'{A} # v1.0.1'), {RELEASES: _released('v1.1.0'), _commit('v1.1.0'): {'sha': A}},
     1, "README.md pins v1.1.0 but its comment reads 'v1.0.1'."),
    (_readme(f'{A} # v1.1.0', f'{B} # v1.1.0'), {}, 1,
     'README.md pins verify and publish to different commits or comments.'),
    (_readme('<sha> # v1.0.0', '<sha> # v1.0.1'), {}, 1,
     'README.md pins verify and publish to different commits or comments.'),
    (_readme().replace('Nitjsefnie-Actions/release-dispatch/publish@', 'elsewhere/publish@'),
     {}, 1, "Expected exactly one 'uses: Nitjsefnie-Actions/release-dispatch/verify@' and one"),
    (_readme().replace('/publish@', '/verify@'), {}, 1,
     "Expected exactly one 'uses: Nitjsefnie-Actions/release-dispatch/verify@' and one"),
    # A failed releases read is an error, never an empty release list.
    (_readme('<sha> # v1.0.0'), {}, 1, f'gh refused: {RELEASES}'),
))
def test_the_readme_pin_step_admits_the_newest_two_releases_or_none_published(
        tmp_path, readme, answers, code, message):
    (tmp_path / 'work').mkdir()
    (tmp_path / 'work' / 'README.md').write_bytes(readme.encode('utf-8'))
    (tmp_path / 'answers.json').write_text(json.dumps(answers), encoding='utf-8')
    returncode, output = run_step(PIN_STEP, tmp_path / 'work', {
        'gh': f'ANSWERS = {str(tmp_path / "answers.json")!r}\n{GH}'},
                                  GITHUB_REPOSITORY='o/r', GH_TOKEN='job-token')
    assert (returncode, message in output) == (code, True), output
