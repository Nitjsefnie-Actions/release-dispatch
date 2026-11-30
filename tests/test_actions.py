"""Each sub-action's shipped step, run with a replayed gh on PATH, and the README install block
and self-release workflow read as YAML."""
import re
import subprocess

import yaml

from _action_harness import ROOT, load, run_action
from _gh_double import (REPO, SHA, Pages, check_run, evidence, verify_reads,
                        workflow_run)

HEAD = subprocess.run(['git', 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True,
                      cwd=ROOT).stdout.strip()
GITHUB = {'ref': 'refs/heads/main', 'event.repository.default_branch': 'main',
          'repository': REPO, 'token': 'job-token'}
TAG_OBJECT = {'sha': 'c' * 40, 'tag': 'v2.10.1', 'object': {'type': 'commit', 'sha': SHA}}


def passing(contexts=('lint', 'gate'), tags=('v2.10.0',)):
    """verify's reads with a passing push check for every context, so no run reaches a real
    wait whichever contexts it waits for."""
    reads = verify_reads(HEAD, contexts, tags)
    reads.update(evidence([[workflow_run(sha=HEAD)]],
                          [[check_run(name, sha=HEAD) for name in contexts]], HEAD))
    return reads


def stub(reads, writes=None):
    return {'reads': {endpoint: {'pages': list(value)} if isinstance(value, Pages)
                      else {'value': value} for endpoint, value in reads.items()},
            'writes': writes or {}}


def status():
    return subprocess.run(['git', 'status', '--porcelain'], check=True, capture_output=True,
                          text=True, cwd=ROOT).stdout


def endpoints(outcome):
    return [call['argv'][1] for call in outcome.gh]


def test_verify_runs_from_its_step_and_sets_the_verified_sha():
    before = status()
    outcome = run_action('verify', {'version': '2.10.1'}, GITHUB, stub(passing()), ROOT)
    assert (outcome.returncode, outcome.stderr, outcome.outputs) == (0, '', {'sha': HEAD})
    assert outcome.stdout.splitlines() == ['skipping pull-request-only required context: gate',
                                           f'verified release 2.10.1 on {HEAD}']
    assert endpoints(outcome)[0] == f'repos/{REPO}/branches/main' and len(outcome.gh) == 6
    assert {call['token'] for call in outcome.gh} == {'job-token'}
    assert status() == before


def test_verify_passes_each_input_through():
    reads = passing(('lint', 'gate', 'pr title'), tags=())
    outcome = run_action('verify', {'version': '1.0.0', 'pull-request-only': 'gate\npr title\n',
                                    'allow-first-release': 'true', 'github-token': 'given'},
                         GITHUB, stub(reads), ROOT)
    assert (outcome.returncode, outcome.outputs) == (0, {'sha': HEAD}), outcome.stderr
    assert [line for line in outcome.stdout.splitlines() if 'skipping' in line] == [
        'skipping pull-request-only required context: gate',
        'skipping pull-request-only required context: pr title']
    assert {call['token'] for call in outcome.gh} == {'given'}
    refused = run_action('verify', {'version': '1.0.0'}, GITHUB, stub(reads), ROOT)
    assert refused.returncode == 1 and 'no vX.Y.Z tag exists' in refused.stderr


def test_verify_refuses_an_invalid_allow_first_release_and_sets_no_sha():
    outcome = run_action('verify', {'version': '2.10.1', 'allow-first-release': 'yes'}, GITHUB,
                         stub(passing()), ROOT)
    assert (outcome.returncode, outcome.outputs, outcome.gh) == (1, {'sha': ''}, [])
    assert "allow-first-release must be 'true' or 'false', not 'yes'" in outcome.stderr


def test_each_action_refuses_a_dispatch_off_the_default_branch_before_any_read():
    github = {**GITHUB, 'ref': 'refs/heads/feature'}
    for action, inputs in (('verify', {'version': '2.10.1'}),
                           ('publish', {'version': '2.10.1', 'sha': SHA})):
        outcome = run_action(action, inputs, github, stub(passing()), ROOT)
        assert (outcome.returncode, outcome.gh) == (1, [])
        assert outcome.stderr == (f"release dispatch: cannot {action} {REPO} version '2.10.1': "
                                  'Release dispatch requires the main branch.\n')


def test_each_action_takes_the_default_branch_from_the_event():
    github = {**GITHUB, 'ref': 'refs/heads/trunk', 'event.repository.default_branch': 'trunk'}
    reads = passing()
    reads[f'repos/{REPO}/branches/trunk'] = reads.pop(f'repos/{REPO}/branches/main')
    outcome = run_action('verify', {'version': '2.10.1'}, github, stub(reads), ROOT)
    assert (outcome.returncode, outcome.outputs) == (0, {'sha': HEAD}), outcome.stderr
    assert endpoints(outcome)[0] == f'repos/{REPO}/branches/trunk'
    writes = {f'repos/{REPO}/git/tags': TAG_OBJECT, f'repos/{REPO}/git/refs': {},
              f'repos/{REPO}/releases': {}}
    outcome = run_action('publish', {'version': '2.10.1', 'sha': SHA}, github,
                         stub({f'repos/{REPO}/tags': Pages([[]])}, writes), ROOT)
    assert outcome.returncode == 0, outcome.stderr


def test_publish_runs_from_its_step_with_its_inputs():
    writes = {f'repos/{REPO}/git/tags': TAG_OBJECT, f'repos/{REPO}/git/refs': {},
              f'repos/{REPO}/releases': {}}
    outcome = run_action('publish', {'version': '2.10.1', 'sha': SHA, 'github-token': 'given'},
                         GITHUB, stub({f'repos/{REPO}/tags': Pages([[]])}, writes), ROOT)
    assert (outcome.returncode, outcome.stderr, outcome.outputs) == (0, '', {})
    assert endpoints(outcome) == [f'repos/{REPO}/tags', *writes]
    assert f'object={SHA}' in outcome.gh[1]['argv']
    assert {call['token'] for call in outcome.gh} == {'given'}


def install_block():
    blocks = re.findall(r'^```yaml\n(.*?)^```$', (ROOT / 'README.md').read_text(encoding='utf-8'),
                        re.MULTILINE | re.DOTALL)
    assert len(blocks) == 1
    return blocks[0], yaml.load(blocks[0], Loader=yaml.BaseLoader)


def test_the_readme_install_block_is_the_whole_consumer_workflow():
    text, workflow = install_block()
    assert set(workflow) == {'name', 'on', 'permissions', 'concurrency', 'jobs'}
    assert workflow['name'] == 'release dispatch'
    assert set(workflow['on']) == {'workflow_dispatch'}
    assert set(workflow['on']['workflow_dispatch']['inputs']) == {'version'}
    assert workflow['permissions'] == {}
    assert workflow['concurrency'] == {'group': 'release-dispatch', 'cancel-in-progress': 'false'}
    jobs = workflow['jobs']
    assert set(jobs) == {'verify', 'publish'}
    verify, publish = jobs['verify'], jobs['publish']
    assert set(verify) == {'runs-on', 'timeout-minutes', 'permissions', 'outputs', 'steps'}
    assert set(publish) == {'needs', 'runs-on', 'timeout-minutes', 'permissions', 'steps'}
    assert (verify['runs-on'], verify['timeout-minutes'], verify['permissions']) == (
        'ubuntu-latest', '50', {'contents': 'read', 'actions': 'read', 'checks': 'read'})
    assert (publish['runs-on'], publish['timeout-minutes'], publish['permissions']) == (
        'ubuntu-latest', '10', {'contents': 'write'})
    assert publish['needs'] == 'verify'
    assert verify['outputs'] == {'sha': '${{ steps.verify.outputs.sha }}'}
    checkout, step = verify['steps']
    assert checkout['uses'].split('@')[0] == 'actions/checkout' and set(checkout) == {'uses',
                                                                                      'with'}
    assert step['uses'].split('@')[0] == 'Nitjsefnie-Actions/release-dispatch/verify'
    assert (set(step), step['id'], step['with']) == ({'id', 'uses', 'with'}, 'verify',
                                                     {'version': '${{ inputs.version }}'})
    [step] = publish['steps']
    assert step['uses'].split('@')[0] == 'Nitjsefnie-Actions/release-dispatch/publish'
    assert (set(step), step['with']) == ({'uses', 'with'}, {
        'version': '${{ inputs.version }}', 'sha': '${{ needs.verify.outputs.sha }}'})
    assert 'secrets.' not in text


def test_the_self_release_workflow_is_the_install_block_on_its_own_code():
    _, block = install_block()
    workflow = load(ROOT / '.github/workflows/release-dispatch.yml')
    shape = {key: value for key, value in workflow.items() if key != 'jobs'}
    assert shape == {key: value for key, value in block.items() if key != 'jobs'}
    for name in ('verify', 'publish'):
        assert {key: value for key, value in workflow['jobs'][name].items() if key != 'steps'} == {
            key: value for key, value in block['jobs'][name].items() if key != 'steps'}
    verify_steps, publish_steps = workflow['jobs']['verify']['steps'], workflow['jobs']['publish'][
        'steps']
    assert [step['uses'].split('@')[0] for step in verify_steps] == ['actions/checkout',
                                                                     './verify']
    assert verify_steps[1] == {'id': 'verify', 'uses': './verify', 'with': {
        'version': '${{ inputs.version }}', 'allow-first-release': 'true'}}
    assert [step['uses'].split('@')[0] for step in publish_steps] == ['actions/checkout',
                                                                      './publish']
    assert publish_steps[1] == {'uses': './publish', 'with': block['jobs']['publish']['steps'][0][
        'with']}
