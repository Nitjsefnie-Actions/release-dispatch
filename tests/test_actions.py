"""Each sub-action's shipped step, run with a replayed gh on PATH."""
import subprocess

from _action_harness import ROOT, run_action
from _gh_double import REPO, SHA, Pages, verify_reads

HEAD = subprocess.run(['git', 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True,
                      cwd=ROOT).stdout.strip()
GITHUB = {'ref': 'refs/heads/main', 'event.repository.default_branch': 'main',
          'repository': REPO, 'token': 'job-token'}
TAG_OBJECT = {'sha': 'c' * 40, 'tag': 'v2.10.1', 'object': {'type': 'commit', 'sha': SHA}}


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
    outcome = run_action('verify', {'version': '2.10.1'}, GITHUB, stub(verify_reads(HEAD)), ROOT)
    assert (outcome.returncode, outcome.stderr, outcome.outputs) == (0, '', {'sha': HEAD})
    assert outcome.stdout.splitlines() == ['skipping pull-request-only required context: gate',
                                           f'verified release 2.10.1 on {HEAD}']
    assert endpoints(outcome)[0] == f'repos/{REPO}/branches/main' and len(outcome.gh) == 6
    assert {call['token'] for call in outcome.gh} == {'job-token'}
    assert status() == before


def test_verify_passes_each_input_through():
    reads = verify_reads(HEAD, ('lint', 'gate', 'pr title'), tags=())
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
                         stub(verify_reads(HEAD)), ROOT)
    assert (outcome.returncode, outcome.outputs, outcome.gh) == (1, {'sha': ''}, [])
    assert "allow-first-release must be 'true' or 'false', not 'yes'" in outcome.stderr


def test_each_action_refuses_a_dispatch_off_the_default_branch_before_any_read():
    github = {**GITHUB, 'ref': 'refs/heads/feature'}
    for action, inputs in (('verify', {'version': '2.10.1'}),
                           ('publish', {'version': '2.10.1', 'sha': SHA})):
        outcome = run_action(action, inputs, github, stub(verify_reads(HEAD)), ROOT)
        assert (outcome.returncode, outcome.gh) == (1, [])
        assert outcome.stderr == (f"release dispatch: cannot {action} {REPO} version '2.10.1': "
                                  'Release dispatch requires the main branch.\n')


def test_publish_runs_from_its_step_with_its_inputs():
    writes = {f'repos/{REPO}/git/tags': TAG_OBJECT, f'repos/{REPO}/git/refs': {},
              f'repos/{REPO}/releases': {}}
    outcome = run_action('publish', {'version': '2.10.1', 'sha': SHA, 'github-token': 'given'},
                         GITHUB, stub({f'repos/{REPO}/tags': Pages([[]])}, writes), ROOT)
    assert (outcome.returncode, outcome.stderr, outcome.outputs) == (0, '', {})
    assert endpoints(outcome) == [f'repos/{REPO}/tags', *writes]
    assert f'object={SHA}' in outcome.gh[1]['argv']
    assert {call['token'] for call in outcome.gh} == {'given'}

