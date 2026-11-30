"""Run a composite action's shipped `run:` steps as the runner does: bash from the workspace,
`${{ inputs.* }}`, `${{ github.* }}` and step outputs rendered into each step's `env:`, a
PATH holding only python3, git and a replayed `gh`, and a `json` module that fails on import
both on PYTHONPATH and beside the step's script, so a step must run Python isolated (-I): -E
ignores PYTHONPATH but still searches the script's directory. The action's directory and the
package are copies under a scratch root, so the plant never touches the checkout.

The steps run only on the POSIX runners the actions are installed on (ubuntu-latest), so
Windows skips. It models only the shapes this repository's action files use and raises
AssertionError on anything else."""
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, NamedTuple

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
TESTS = Path(__file__).resolve().parent
EXPRESSION = re.compile(r'\$\{\{ (inputs|github|steps)\.([A-Za-z0-9_.-]+) \}\}')


class Outcome(NamedTuple):
    returncode: int
    stdout: str
    stderr: str
    outputs: Dict[str, str]
    gh: List[Dict[str, Any]]


def load(path: Path) -> Any:
    # BaseLoader keeps every scalar a string, as the runner reads them (no `on:` -> True).
    return yaml.load(path.read_text(encoding='utf-8'), Loader=yaml.BaseLoader)


def render(value: str, context: Dict[str, Dict[str, str]]) -> str:
    def fill(found: 're.Match[str]') -> str:
        scope, name = found.groups()
        if name not in context.get(scope, {}):
            raise AssertionError(f'expression {found[0]!r} has no value in this run')
        return context[scope][name]

    if '${{' in EXPRESSION.sub('', value):
        raise AssertionError(f'unmodelled expression in {value!r}')
    return EXPRESSION.sub(fill, value)


def _outputs(path: Path) -> Dict[str, str]:
    written = {}
    for line in path.read_text(encoding='utf-8').splitlines():
        key, separator, value = line.partition('=')
        if not separator:
            raise AssertionError(f'unmodelled GITHUB_OUTPUT line {line!r}')
        written[key] = value
    return written


def _tools(bin_dir: Path, spec: Dict[str, Any], log: Path) -> None:
    (bin_dir / 'python3').write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n',
                                     encoding='utf-8')
    spec_path = bin_dir.parent / 'gh-spec.json'
    spec_path.write_text(json.dumps(spec), encoding='utf-8')
    (bin_dir / 'gh').write_text(
        f'#!{sys.executable} -I\nimport sys\nsys.path.insert(0, {str(TESTS)!r})\n'
        f'from _gh_double import stub\nstub({str(spec_path)!r}, {str(log)!r})\n',
        encoding='utf-8')
    for name in ('python3', 'gh'):
        (bin_dir / name).chmod(0o755)
    (bin_dir / 'git').symlink_to(str(shutil.which('git')))
    shadow = bin_dir.parent / 'shadow'
    shadow.mkdir()
    (shadow / 'json.py').write_text("raise ImportError('PYTHONPATH reached the step')\n",
                                    encoding='utf-8')


def run_action(action: str, inputs: Dict[str, str], github: Dict[str, str],
               gh: Dict[str, Any], workspace: Path) -> Outcome:
    """Run `<action>/action.yml` with `inputs` (the rest take their defaults), the `github`
    context values its expressions name, and `gh` the stub's {'reads': ..., 'writes': ...}."""
    if sys.platform == 'win32':
        pytest.skip('the actions run on ubuntu-latest; Windows has no POSIX python3 or gh stub')
    spec = load(ROOT / action / 'action.yml')
    if spec['runs']['using'] != 'composite':
        raise AssertionError(f'{action} is not a composite action')
    declared = spec['inputs']
    if set(inputs) - set(declared):
        raise AssertionError(f'{action} declares no input {sorted(set(inputs) - set(declared))}')
    values = {name: inputs[name] if name in inputs else render(item.get('default', ''),
                                                               {'github': github})
              for name, item in declared.items()}
    context: Dict[str, Dict[str, str]] = {'inputs': values, 'github': github, 'steps': {}}
    stdout = stderr = ''
    returncode = 0
    with tempfile.TemporaryDirectory() as scratch:
        bin_dir, log = Path(scratch, 'bin'), Path(scratch, 'gh.log')
        bin_dir.mkdir()
        log.write_text('', encoding='utf-8')
        action_path = Path(scratch, 'actions', action)
        for name, target in ((action, action_path),
                             ('release_dispatch', action_path.parent / 'release_dispatch')):
            shutil.copytree(ROOT / name, target, ignore=shutil.ignore_patterns('__pycache__'))
        (action_path / 'json.py').write_text(
            "raise ImportError('the script directory reached the step')\n", encoding='utf-8')
        _tools(bin_dir, {'reads': {}, 'writes': {}, **gh}, log)
        for number, step in enumerate(spec['runs']['steps']):
            if set(step) - {'id', 'name', 'shell', 'env', 'run'} or step.get('shell') != 'bash':
                raise AssertionError(f'unmodelled step {step!r}')
            output = Path(scratch, f'output-{number}')
            output.write_text('', encoding='utf-8')
            env = {'PATH': str(bin_dir), 'HOME': scratch, 'GITHUB_OUTPUT': str(output),
                   'PYTHONPATH': str(Path(scratch, 'shadow')),
                   'GITHUB_ACTION_PATH': str(action_path), 'GITHUB_WORKSPACE': str(workspace)}
            env.update({key: render(value, context) for key, value in step.get('env', {}).items()})
            bash = [shutil.which('bash'), '--noprofile', '--norc', '-eo', 'pipefail', '-c']
            done = subprocess.run(bash + [step['run']], cwd=workspace, env=env, timeout=30,
                                  capture_output=True, text=True, check=False)
            stdout, stderr, returncode = (stdout + done.stdout, stderr + done.stderr,
                                          done.returncode)
            if 'id' in step:
                context['steps'].update({f'{step["id"]}.outputs.{key}': value
                                         for key, value in _outputs(output).items()})
            if returncode:
                break
        calls = [json.loads(line) for line in log.read_text(encoding='utf-8').splitlines()]
    unmodelled = [call['unmodelled'] for call in calls if 'unmodelled' in call]
    if unmodelled:
        raise AssertionError(f'the action made unmodelled gh calls: {unmodelled}')
    # A declared output its step never wrote reads '' on GitHub.
    outputs = {name: EXPRESSION.sub(lambda found: context['steps'].get(found[2], ''),
                                    item['value'])
               for name, item in spec.get('outputs', {}).items()}
    return Outcome(returncode, stdout, stderr, outputs, calls)
