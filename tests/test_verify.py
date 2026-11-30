"""verify's version rule, required contexts and head pinning, replayed against named answers."""
import subprocess
from functools import partial
from typing import AbstractSet
from pathlib import Path

import pytest

from _clock import Clock
from _gh_double import REPO, Gh, Pages, ruleset, verify_reads
from release_dispatch import ReleaseError, verify

ROOT = Path(__file__).resolve().parents[1]
ROOT_HEAD = subprocess.run(['git', 'rev-parse', 'HEAD'], check=True, capture_output=True,
                           text=True, cwd=ROOT).stdout.strip()
MALFORMED = ('v2.1.1', '2.1', '2.1.1.1', '2.1.1-rc.1', '2.1.1+build', '', ' 2.1.1', '2.1.1 ',
             '2.1.1\n', '02.1.1', '2.01.1', '2.1.01', '２.1.1', '2０.1.1', '2.1０.1', '2.1.1０',
             '-2.1.1', '2.1.1; echo bad', '$(echo 2.1.1)')
# Two multi-page histories whose decoys (pre-releases, non-ASCII digits, a lexically larger
# tag) would each move the latest release if counted.
HISTORIES = (
    ([[{'name': 'v2.9.0'}, {'name': 'v99.0.0-rc.1'}, {'name': 'v2０.1.0'}, {'name': 'v2.1０.0'}],
      [{'name': 'v2.10.0'}, {'name': 'not-a-release'}, {'name': '3.0.0'}],
      [{'name': 'v２.1.0'}, {'name': 'v2.１.0'}, {'name': 'v2.1.１'}, {'name': 'v02.11.0'}]],
     'v2.10.0', ('2.10.1', '2.11.0', '3.0.0'),
     ('7.4.7', '7.5.0', '8.0.0', '2.10.0', '2.9.1', '2.10.2', '2.11.1', '2.12.0', '3.0.1',
      '3.1.0', '4.0.0', '1.0.0')),
    ([[{'name': 'v7.4.6'}], [{'name': 'v7.4.5'}, {'name': 'v7.4.1０'}, {'name': 'v7.4.10-1'}]],
     'v7.4.6', ('7.4.7', '7.5.0', '8.0.0'),
     ('2.10.1', '2.11.0', '3.0.0', '7.4.6', '7.4.8', '7.5.1', '8.0.1', '9.0.0', '7.4.11')),
)


def refuses(operation, message):
    with pytest.raises(ReleaseError) as raised:
        operation()
    assert message in str(raised.value)
    return str(raised.value)


def tags(pages):
    return Gh({f'repos/{REPO}/tags': Pages(pages)})


@pytest.mark.parametrize('version', MALFORMED)
def test_a_malformed_version_refuses_before_the_tags_read(version):
    gh = tags([[{'name': 'v2.10.0'}]])
    message = refuses(partial(verify.validate_version, gh, REPO, version,
                              allow_first_release=True), f'refusing version {version!r}')
    assert message == f'refusing version {version!r}: expected X.Y.Z'
    assert gh.calls == []


@pytest.mark.parametrize('pages,latest,accepted,refused', HISTORIES)
def test_only_the_three_successors_of_the_numerically_latest_tag_release(pages, latest, accepted,
                                                                         refused):
    for version in refused:
        gh = tags(pages)
        assert refuses(partial(verify.validate_version, gh, REPO, version,
                               allow_first_release=True), 'successor') == (
            f'refusing release {version}: expected a successor of {latest}')
    for version in accepted:
        gh = tags(pages)
        verify.validate_version(gh, REPO, version, allow_first_release=False)
        assert [call.listing for call in gh.calls] == [True]


def test_a_tagless_history_refuses_unless_the_first_release_is_allowed_and_is_1_0_0():
    pages = [[{'name': 'v1.0.0-preview'}, {'name': 'release-1'}], []]
    for version in ('1.0.0', '0.1.0', '2.0.0'):
        refuses(partial(verify.validate_version, tags(pages), REPO, version,
                        allow_first_release=False),
                f'refusing release {version}: no vX.Y.Z tag exists')
    for version in ('0.1.0', '1.0.1', '1.1.0', '2.0.0', '0.0.0'):
        assert refuses(partial(verify.validate_version, tags(pages), REPO, version,
                               allow_first_release=True), 'first release') == (
            f'refusing release {version}: no vX.Y.Z tag exists, so the first release is 1.0.0')
    verify.validate_version(tags(pages), REPO, '1.0.0', allow_first_release=True)
    # Allowing a first release changes nothing once a tag exists.
    refuses(partial(verify.validate_version, tags([[{'name': 'v1.0.0'}]]), REPO, '1.0.0',
                    allow_first_release=True), 'successor of v1.0.0')


LISTED = {'id': 7, 'name': 'require-ci-aggregate', 'enforcement': 'active'}


def rulesets(rows, detail):
    return Gh({f'repos/{REPO}/rulesets': Pages([[{'id': 4, 'name': 'protect-main',
                                                  'enforcement': 'active'}], rows]),
               f'repos/{REPO}/rulesets/7': detail})


def test_required_contexts_come_from_the_named_ruleset_on_a_later_page():
    gh = rulesets([LISTED], ruleset(('a-new-context', 'test (ubuntu-latest, 3.14, 1/2)')))
    assert verify.required_contexts(gh, REPO) == {'a-new-context',
                                                  'test (ubuntu-latest, 3.14, 1/2)'}
    assert [(call.endpoint, call.listing) for call in gh.calls] == [
        (f'repos/{REPO}/rulesets', True), (f'repos/{REPO}/rulesets/7', False)]


@pytest.mark.parametrize('rows,detail,message', (
    ([], ruleset(), 'cannot read one active require-ci-aggregate ruleset'),
    ([LISTED, {**LISTED, 'id': 8}], ruleset(), 'cannot read one active require-ci-aggregate '
                                               'ruleset'),
    ([{**LISTED, 'enforcement': 'evaluate'}], ruleset(), 'cannot read one active '
                                                         'require-ci-aggregate ruleset'),
    ([{**LISTED, 'name': 'require-ci-aggregate-old'}], ruleset(),
     'cannot read one active require-ci-aggregate ruleset'),
    ([LISTED], ruleset(enforcement='disabled'), 'require-ci-aggregate is not active'),
    ([LISTED], ruleset(()), 'require-ci-aggregate has no usable required contexts'),
    ([LISTED], {**ruleset(), 'rules': []}, 'require-ci-aggregate has no usable required contexts'),
    ([LISTED], {**ruleset(), 'rules': [{'type': 'deletion'}]},
     'require-ci-aggregate has no usable required contexts'),
    ([LISTED], ruleset(('lint', '')), 'require-ci-aggregate has no usable required contexts'),
    ([LISTED], ruleset(('lint', ' ')), 'require-ci-aggregate has no usable required contexts'),
))
def test_each_unusable_ruleset_refuses_with_its_own_message(rows, detail, message):
    assert refuses(partial(verify.required_contexts, rulesets(rows, detail), REPO),
                   message) == message


def test_rules_other_than_required_status_checks_add_no_context():
    detail = {**ruleset(('lint',)), 'rules': [{'type': 'deletion'}, *ruleset(('lint',))['rules']]}
    assert verify.required_contexts(rulesets([LISTED], detail), REPO) == {'lint'}


def run_verify(gh, version='2.10.1', *, branch='main',
               pull_request_only: AbstractSet[str] = frozenset({'gate'}),
               allow_first_release=False, workspace=None, clock=None):
    clock = clock or Clock()
    return verify.verify(gh, REPO, branch, version, pull_request_only=pull_request_only,
                         allow_first_release=allow_first_release,
                         workspace=workspace or str(ROOT), clock=clock.now, sleep=clock.sleep)


def test_verify_pins_the_branch_in_its_first_and_only_branch_read_and_returns_that_sha():
    gh = Gh(verify_reads(ROOT_HEAD))
    assert run_verify(gh) == ROOT_HEAD
    assert gh.endpoints()[0] == f'repos/{REPO}/branches/main'
    assert [endpoint for endpoint in gh.endpoints() if '/branches/' in endpoint] == [
        f'repos/{REPO}/branches/main']
    assert gh.endpoints() == [f'repos/{REPO}/branches/main', f'repos/{REPO}/tags',
                              f'repos/{REPO}/rulesets', f'repos/{REPO}/rulesets/7',
                              f'repos/{REPO}/actions/runs?head_sha={ROOT_HEAD}',
                              f'repos/{REPO}/commits/{ROOT_HEAD}/check-runs?filter=all']


def test_verify_reads_the_default_branch_it_is_given():
    gh = Gh(verify_reads(ROOT_HEAD, branch='trunk'))
    assert run_verify(gh, branch='trunk') == ROOT_HEAD
    assert gh.endpoints()[0] == f'repos/{REPO}/branches/trunk'


@pytest.mark.parametrize('version', ('2.10.1', 'v2.10.1'))
def test_a_branch_that_moved_past_the_checkout_refuses_before_any_other_read(version):
    # A malformed version too: the head is pinned and matched before the version is read.
    moved = 'f' * 40
    gh = Gh(verify_reads(moved))
    assert refuses(partial(run_verify, gh, version), 'moved') == (
        f'refusing release {version}: main moved to {moved}, checkout is {ROOT_HEAD}; '
        're-dispatch on main')
    assert gh.endpoints() == [f'repos/{REPO}/branches/main']


@pytest.mark.parametrize('sha', (None, 'A' * 40, 'a' * 39, 'a' * 41, 'g' * 40, ROOT_HEAD[:7]))
def test_a_branch_sha_that_is_not_40_lowercase_hex_refuses(sha):
    reads = verify_reads(ROOT_HEAD)
    reads[f'repos/{REPO}/branches/main'] = {'commit': {'sha': sha}}
    gh = Gh(reads)
    assert refuses(partial(run_verify, gh), 'expected a 40-hex commit') == (
        f'refusing release SHA {sha!r}: expected a 40-hex commit')
    assert gh.endpoints() == [f'repos/{REPO}/branches/main']


def test_an_unresolvable_checkout_refuses(tmp_path, monkeypatch):
    monkeypatch.setenv('GIT_CEILING_DIRECTORIES', str(tmp_path.parent))
    gh = Gh(verify_reads(ROOT_HEAD))
    refuses(partial(run_verify, gh, workspace=str(tmp_path)),
            'cannot resolve checked-out HEAD for release 2.10.1: ')
    assert gh.endpoints() == [f'repos/{REPO}/branches/main']


def test_verify_checks_the_version_shape_after_the_head_and_before_the_tags_read():
    gh = Gh(verify_reads(ROOT_HEAD))
    refuses(partial(run_verify, gh, 'v2.10.1'), "refusing version 'v2.10.1'")
    assert gh.endpoints() == [f'repos/{REPO}/branches/main']


def test_verify_refuses_a_non_successor_before_reading_the_rulesets():
    gh = Gh(verify_reads(ROOT_HEAD))
    refuses(partial(run_verify, gh, '2.10.2'), 'expected a successor of v2.10.0')
    assert gh.endpoints() == [f'repos/{REPO}/branches/main', f'repos/{REPO}/tags']


def test_verify_passes_allow_first_release_to_the_version_rule():
    gh = Gh(verify_reads(ROOT_HEAD, tags=()))
    assert run_verify(gh, '1.0.0', allow_first_release=True) == ROOT_HEAD
    refuses(partial(run_verify, Gh(verify_reads(ROOT_HEAD, tags=())), '1.0.0'),
            'no vX.Y.Z tag exists')


def test_the_skip_message_names_only_required_pull_request_only_contexts(capsys):
    run_verify(Gh(verify_reads(ROOT_HEAD, ('lint', 'gate'))))
    assert capsys.readouterr().out.splitlines()[0] == (
        'skipping pull-request-only required context: gate')
    run_verify(Gh(verify_reads(ROOT_HEAD, ('lint',))))
    assert 'skipping' not in capsys.readouterr().out


def test_a_non_default_pull_request_only_list_skips_each_of_its_required_members(capsys):
    contexts = ('lint', 'gate', 'pr title', 'test (ubuntu-latest, 3.14, 1/2)')
    run_verify(Gh(verify_reads(ROOT_HEAD, contexts)),
               pull_request_only={'gate', 'pr title', 'test (ubuntu-latest, 3.14, 1/2)', 'absent'})
    out = capsys.readouterr().out.splitlines()
    assert [line for line in out if line.startswith('skipping')] == [
        'skipping pull-request-only required context: gate',
        'skipping pull-request-only required context: pr title',
        'skipping pull-request-only required context: test (ubuntu-latest, 3.14, 1/2)']
    # gate is no longer skipped, so the wait needs its push evidence too.
    clock = Clock()
    refuses(partial(run_verify, Gh(verify_reads(ROOT_HEAD, contexts)), clock=clock,
                    pull_request_only={'pr title', 'test (ubuntu-latest, 3.14, 1/2)'}),
            "registration grace: ['gate']")


def test_a_gate_only_ruleset_refuses_and_a_near_miss_name_is_still_waited_for():
    refuses(partial(run_verify, Gh(verify_reads(ROOT_HEAD, ('gate',)))),
            'require-ci-aggregate has no push-checked contexts')
    refuses(partial(run_verify, Gh(verify_reads(ROOT_HEAD, ('lint', 'gate', 'gate (extra)',
                                                            'Gate')))),
            "registration grace: ['Gate', 'gate (extra)']")
