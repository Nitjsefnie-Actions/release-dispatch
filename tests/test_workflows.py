"""CI audits both sub-actions and every workflow, and holds the README install pin to a release."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PIN_STEP = 'Check the README install pin is the newest release or the one before'
RELEASES = ('api repos/o/r/releases?per_page=10 --jq '
            '[.[] | select((.draft or .prerelease) | not)][:2][].tag_name')
A, B, C = 'a' * 40, 'b' * 40, 'c' * 40


def _workflow(name):
    path = ROOT / '.github/workflows' / name
    assert path.is_file(), f'missing workflow: {name}'
    return yaml.load(path.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)


def _named_run(steps, name):
    runs = [step['run'] for step in steps if step.get('name') == name]
    assert len(runs) == 1, f'expected exactly one step named {name!r}'
    return runs[0]


def test_the_audit_lints_both_sub_actions_and_every_workflow():
    workflow = _workflow('actionlint.yml')
    assert workflow['permissions'] == {'contents': 'read'}
    assert workflow['on']['push'] == {'branches': ['main']}
    steps = workflow['jobs']['actionlint']['steps']
    # The checks follow setup-python directly, on the interpreter it put on
    # PATH; a stale, mis-scoped head never pays for the installs.
    setup = next(index for index, step in enumerate(steps)
                 if step.get('uses', '').startswith('actions/setup-python@'))
    checks = ['Check no tracked file carries a merge-conflict marker',
              'Refuse a commit whose scope names a workflow outside the ci type', PIN_STEP]
    assert [step.get('name') for step in steps[setup + 1:setup + 4]] == checks
    marker = steps[setup + 1]['run']
    assert "git grep -nI -E '^(<{7}( |$)|>{7}( |$)|={7}$)' -- ." in marker
    assert '${{' not in marker
    actionlint_run = _named_run(steps, 'actionlint')
    assert ('./actionlint -color .github/workflows/*.yml \\\n'
            '  "$RUNNER_TEMP/release-dispatch-verify-workflow.yml" \\\n'
            '  "$RUNNER_TEMP/release-dispatch-publish-workflow.yml"') in actionlint_run, (
        'the audit must read both generated wrappers, not only the workflows')
    assert "python - <<'PYTHON'" in actionlint_run, (
        'the wrappers are generated in the step, never a committed copy')
    assert ('zizmor --no-progress verify/action.yml publish/action.yml .github/workflows/'
            in _named_run(steps, 'zizmor'))


# The actionlint step derives its lint input from each action.yml, never a
# hand-kept copy: the step's own generation code is executed against the
# real action files and the wrappers it writes are compared with them.
def test_the_generated_wrappers_mirror_the_composite_actions(tmp_path):
    step = _named_run(_workflow('actionlint.yml')['jobs']['actionlint']['steps'], 'actionlint')
    heredoc = step.split("python - <<'PYTHON'\n", 1)[1].split('\nPYTHON\n', 1)[0]
    staging, wrapper_dir = tmp_path / 'stage', tmp_path / 'runner-temp'
    wrapper_dir.mkdir()
    for name in ('verify', 'publish'):
        (staging / name).mkdir(parents=True)
        shutil.copyfile(ROOT / name / 'action.yml', staging / name / 'action.yml')
    subprocess.run([sys.executable, '-c', heredoc], cwd=staging,
                   env={**os.environ, 'RUNNER_TEMP': str(wrapper_dir)},
                   check=True, capture_output=True, text=True)
    for name in ('verify', 'publish'):
        action = yaml.load((ROOT / name / 'action.yml').read_text(encoding='utf-8'),
                           Loader=yaml.BaseLoader)
        wrapper = yaml.load(
            (wrapper_dir / f'release-dispatch-{name}-workflow.yml').read_text(encoding='utf-8'),
            Loader=yaml.BaseLoader)
        inputs = {key: {'description': spec['description'], 'type': 'string'}
                  for key, spec in action['inputs'].items()}
        assert wrapper['on'] == {'workflow_dispatch': {'inputs': inputs}}
        assert wrapper['permissions'] == {}
        assert wrapper['jobs']['action']['runs-on'] == 'ubuntu-latest'
        steps = wrapper['jobs']['action']['steps']
        assert steps[0] == {'uses': f'./{name}'}
        assert steps[1:] == action['runs']['steps'], (
            'the wrapper carries the composite steps verbatim so actionlint '
            'reads the action, not a retyped copy')


def test_the_actions_and_the_type_ratchet_are_shipped():
    ignore = (ROOT / '.gitignore').read_text(encoding='utf-8').splitlines()
    assert ignore[0] == '*'
    for name in ('verify/action.yml', 'verify/main.py', 'publish/action.yml', 'publish/main.py',
                 'scripts/ci/type_ratchet.py', 'tests/test_type_ratchet.py'):
        assert (ROOT / name).is_file(), f'missing: {name}'
        assert f'!{name}' in ignore, f'{name} must be shipped'


def _readme(verify=f'{A} # v1.1.0', publish=None):
    """The shipped README with each install pin's `<ref> # <comment>` replaced."""
    text = (ROOT / 'README.md').read_text(encoding='utf-8')
    for name, pin in (('verify', verify), ('publish', verify if publish is None else publish)):
        line = f'uses: Nitjsefnie-Actions/release-dispatch/{name}@<sha> # v1.0.0'
        assert text.count(line) == 1
        text = text.replace(line, line.replace('<sha> # v1.0.0', pin))
    return text


def run_pin_step(tmp_path, readme, answers):
    """The pin step's shipped `run:` text under bash -eo pipefail, as the runner runs it, with a
    `gh` on PATH answering only the exact calls in `answers` (argv -> stdout, or None to fail)
    and refusing every other call."""
    if sys.platform == 'win32':
        pytest.skip('the step runs on ubuntu-latest; Windows has no POSIX gh stub to drive it')
    run = _named_run(_workflow('actionlint.yml')['jobs']['actionlint']['steps'], PIN_STEP)
    (tmp_path / 'README.md').write_bytes(readme.encode('utf-8'))
    (tmp_path / 'bin').mkdir()
    (tmp_path / 'answers.json').write_text(json.dumps(answers), encoding='utf-8')
    gh = tmp_path / 'bin' / 'gh'
    gh.write_text(f'#!{sys.executable}\nimport json, sys\n'
                  f'answers = json.load(open({str(tmp_path / "answers.json")!r}))\n'
                  "call = ' '.join(sys.argv[1:])\n"
                  "if answers.get(call) is None:\n"
                  "    sys.exit(f'gh refused: {call}')\n"
                  "print(answers[call])\n", encoding='utf-8')
    gh.chmod(0o755)
    env = {**os.environ, 'PATH': f'{gh.parent}{os.pathsep}{os.environ["PATH"]}',
           'GITHUB_REPOSITORY': 'o/r', 'GH_TOKEN': 'job-token'}
    bash = shutil.which('bash')
    assert bash, 'bash is not on PATH'
    done = subprocess.run([bash, '--noprofile', '--norc', '-eo', 'pipefail', '-c', run],
                          cwd=tmp_path, env=env, capture_output=True, text=True, timeout=30,
                          check=False)
    return done.returncode, done.stdout + done.stderr


def _commit(tag):
    return f'api repos/o/r/commits/{tag} --jq .sha'


@pytest.mark.parametrize('readme,answers,code,message', (
    # No release yet: the shipped placeholder passes and names the pin.
    (_readme('<sha> # v1.0.0'), {RELEASES: ''}, 0,
     "No release is published yet, so README.md's pin <sha> names none."),
    (_readme(), {RELEASES: 'v1.1.0\nv1.0.0', _commit('v1.1.0'): A}, 0, 'README.md pins v1.1.0.'),
    # The release before the newest still counts: the newest tags main after the README moved.
    (_readme(f'{A} # v1.0.0'), {RELEASES: 'v1.1.0\nv1.0.0', _commit('v1.1.0'): B,
                                _commit('v1.0.0'): A}, 0, 'README.md pins v1.0.0.'),
    (_readme(f'{C} # v1.0.0'), {RELEASES: 'v1.1.0\nv1.0.0', _commit('v1.1.0'): B,
                                _commit('v1.0.0'): A}, 1,
     f'README.md pins {C}, which is neither of the newest two releases (v1.1.0 v1.0.0).'),
    # Once a release exists the placeholder no longer passes.
    (_readme('<sha> # v1.0.0'), {RELEASES: 'v1.0.0', _commit('v1.0.0'): A}, 1,
     'README.md pins <sha>, which is neither of the newest two releases (v1.0.0).'),
    (_readme(f'{A} # v1.0.1'), {RELEASES: 'v1.1.0\nv1.0.0', _commit('v1.1.0'): A}, 1,
     "README.md pins v1.1.0 but its comment reads 'v1.0.1'."),
    (_readme(f'{A} # v1.1.0', f'{B} # v1.1.0'), {}, 1,
     'README.md pins verify and publish to different commits or comments.'),
    (_readme('<sha> # v1.0.0', '<sha> # v1.0.1'), {}, 1,
     'README.md pins verify and publish to different commits or comments.'),
    (_readme().replace(
        'uses: Nitjsefnie-Actions/release-dispatch/publish@', 'uses: elsewhere/publish@'), {}, 1,
     "Expected exactly one 'uses: Nitjsefnie-Actions/release-dispatch/verify@' and one"),
    (_readme(f'{A} # v1.1.0').replace('/publish@', '/verify@'), {}, 1,
     "Expected exactly one 'uses: Nitjsefnie-Actions/release-dispatch/verify@' and one"),
    # A failed releases read is an error, never an empty release list.
    (_readme('<sha> # v1.0.0'), {RELEASES: None}, 1, f'gh refused: {RELEASES}'),
))
def test_the_readme_pin_step_admits_the_newest_two_releases_or_none_published(
        tmp_path, readme, answers, code, message):
    returncode, output = run_pin_step(tmp_path, readme, answers)
    assert (returncode, message in output) == (code, True), output
