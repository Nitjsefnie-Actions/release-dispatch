"""verify's bounded wait for push evidence, on a fake clock that only sleeping advances."""
import inspect
import subprocess
from functools import partial
from typing import AbstractSet

import pytest

from _clock import Clock
from _gh_double import REPO, SHA, Gh, check_run, evidence, parse, workflow_run
from release_dispatch import ReleaseError, verify

NON_SUCCESS = ('failure', 'cancelled', 'skipped', 'neutral', 'timed_out', 'action_required',
               'stale', 'startup_failure', None)
RUNS = f'repos/{REPO}/actions/runs?head_sha={SHA}'
CHECKS = f'repos/{REPO}/commits/{SHA}/check-runs?filter=all'


def wait(gh, clock=None, required: AbstractSet[str] = frozenset({'lint'}), **bounds):
    clock = clock or Clock()
    verify.wait(gh, REPO, SHA, set(required), clock=clock.now, sleep=clock.sleep, **bounds)
    return clock


def refuses(operation, message):
    with pytest.raises(ReleaseError) as raised:
        operation()
    assert message in str(raised.value)
    return str(raised.value)


def poll(runs, checks):
    """A double answering each poll from `runs()` and `checks()`, the pages at that moment."""
    return Gh({RUNS: lambda: evidence(runs(), [])[RUNS],
               CHECKS: lambda: evidence([], checks())[CHECKS]})


def test_the_bounds_are_the_released_constants_and_the_time_source_is_always_given():
    assert (verify.TIMEOUT, verify.GRACE, verify.INTERVAL) == (2700, 600, 20)
    # main is the one place the real clock and sleep are chosen (pinned in test_cli).
    for function in (verify.wait, verify.verify):
        parameters = inspect.signature(function).parameters
        assert (parameters['clock'].default, parameters['sleep'].default) == (
            inspect.Parameter.empty, inspect.Parameter.empty)
    assert set(inspect.signature(verify.main).parameters) == {'environ', 'read'}


def test_each_poll_reads_runs_then_check_runs_paginated_without_cache():
    gh = Gh(evidence([[workflow_run()]], [[check_run()]]))
    assert wait(gh).sleeps == []
    assert [(call.endpoint, call.listing) for call in gh.calls] == [(RUNS, True), (CHECKS, True)]


def test_a_push_check_success_counts_even_when_its_workflow_run_failed():
    gh = Gh(evidence([[workflow_run(conclusion='failure')]], [[check_run()]]))
    assert wait(gh).sleeps == []


@pytest.mark.parametrize('run,check', (  # a run that does not qualify cannot hold the grace
    (None, check_run()),
    (workflow_run(event='schedule', status='in_progress'), check_run()),
    (workflow_run(event='workflow_run', status='queued'), check_run()),
    (workflow_run(event='workflow_dispatch', status='in_progress'), check_run()),
    (workflow_run(event='pull_request', status='in_progress'), check_run()),
    (workflow_run(event='pull_request_target', status='in_progress'), check_run()),
    (workflow_run(event='issue_comment', status='in_progress'), check_run()),
    (workflow_run(actor='dependabot[bot]', status='in_progress'), check_run()),
    (workflow_run(sha='b' * 40, status='in_progress'), check_run()),
    (workflow_run(suite=2), check_run()),
    (workflow_run(), check_run(sha='b' * 40)),
    (workflow_run(), check_run(name='lint (extra)')),
))
def test_evidence_from_another_event_actor_sha_or_suite_never_satisfies(run, check):
    gh = Gh(evidence([[run] if run else []], [[check]]))
    clock = Clock()
    assert refuses(partial(wait, gh, clock), 'registration grace') == (
        f"release on {SHA}: no qualifying check within the 600s registration grace: ['lint']")
    assert clock.sleeps == [20] * 30


@pytest.mark.parametrize('run,check', (
    (workflow_run(event='schedule'), check_run(conclusion='failure')),
    (workflow_run(actor='dependabot[bot]'), check_run(conclusion='failure')),
    (workflow_run(sha='b' * 40), check_run(conclusion='failure')),
    (workflow_run(), check_run(conclusion='failure', sha='b' * 40)),
    (workflow_run(suite=3), check_run(conclusion='failure')),
))
def test_a_non_qualifying_failure_does_not_fail_a_push_success(run, check):
    # The push suite is on a later page than the decoy, as GitHub may order them.
    gh = Gh(evidence([[run], [workflow_run(suite=2)]], [[check], [check_run(suite=2)]]))
    assert wait(gh).sleeps == []


@pytest.mark.parametrize('conclusion', NON_SUCCESS)
def test_each_completed_non_success_refuses_at_once_beside_a_success(conclusion):
    gh = Gh(evidence([[workflow_run(conclusion='success')]],
                     [[check_run()], [check_run(conclusion=conclusion)]]))
    clock = Clock()
    assert refuses(partial(wait, gh, clock), 'refusing') == (
        f'refusing release on {SHA}: lint: {conclusion}')
    assert clock.sleeps == []


def test_every_required_context_must_register():
    gh = Gh(evidence([[workflow_run()]], [[check_run()]]))
    refuses(partial(wait, gh, required={'lint', 'types'}), "registration grace: ['types']")


def test_an_unrelated_failed_check_is_ignored():
    gh = Gh(evidence([[workflow_run()]], [[check_run(), check_run('informational',
                                                                  conclusion='failure')]]))
    assert wait(gh).sleeps == []


DEADLINE = f'release on {SHA} reached the 2700s deadline; unsatisfied: '


def outcome(gh, clock):
    """The refusal `wait` raises, or None once it returns."""
    try:
        wait(gh, clock)
    except ReleaseError as error:
        return str(error)
    return None


@pytest.mark.parametrize('flips,conclusion,refusal,polls', (
    (40, 'success', None, 2), (2680, 'success', None, 134), (2700, 'success', DEADLINE + '[]', 135),
    (2700, 'failure', f'refusing release on {SHA}: lint: failure', 135)))
def test_a_pending_check_waits_for_its_conclusion_until_the_deadline(flips, conclusion, refusal,
                                                                     polls):
    clock = Clock()
    gh = poll(lambda: [[workflow_run()]], lambda: [[check_run(conclusion=conclusion) if (
        clock.elapsed() >= flips) else check_run(conclusion=None, status='in_progress')]])
    assert (outcome(gh, clock), clock.sleeps) == (refusal, [20] * polls)


def test_a_check_registering_during_the_grace_is_then_waited_on_to_the_deadline():
    clock = Clock()
    gh = poll(lambda: [[workflow_run()]], lambda: [[
        check_run(conclusion=None, status='queued')] if clock.elapsed() >= 20 else []])
    refuses(partial(wait, gh, clock), 'deadline')
    assert clock.sleeps == [20] * 135


@pytest.mark.parametrize('status,completes,registers,refusal,polls', (
    ('completed', 0, 600, None, 30),
    *((status, 700, 700, None, 35)
      for status in ('requested', 'queued', 'pending', 'waiting', 'in_progress')),
    ('in_progress', 700, 2701, f"release on {SHA}: no qualifying check within the 600s "
                               "registration grace: ['lint']", 35),
    ('queued', 2701, 2701, DEADLINE + "['lint']", 135)))
def test_a_push_run_still_running_holds_the_grace(status, completes, registers, refusal, polls):
    clock = Clock()
    gh = poll(lambda: [[workflow_run(suite=2), workflow_run(
        status=status if clock.elapsed() < completes else 'completed')]],
        lambda: [[check_run()] if clock.elapsed() >= registers else []])
    assert (outcome(gh, clock), clock.sleeps) == (refusal, [20] * polls)


def test_the_grace_and_deadline_bounds_cut_the_last_sleep_short():
    for status, checks, message, sleeps in (
            ('completed', [], 'no qualifying check within the 35s registration grace', [20, 15]),
            ('completed', [check_run(status='queued', conclusion=None)],
             f"release on {SHA} reached the 65s deadline; unsatisfied: ['lint']",
             [20, 20, 20, 5]),
            ('queued', [], "65s deadline; unsatisfied: ['lint']", [20, 15, 20, 10])):
        clock = Clock()
        gh = Gh(evidence([[workflow_run(status=status)]], [checks]))
        refuses(partial(wait, gh, clock, timeout=65, grace=35), message)
        assert clock.sleeps == sleeps and clock.elapsed() == sum(sleeps)


def test_the_grace_counts_only_while_a_context_is_unregistered():
    clock = Clock()
    gh = Gh(evidence([[workflow_run()]], [[check_run('lint', status='queued', conclusion=None)]]))
    refuses(partial(wait, gh, clock, required={'lint', 'types'}, timeout=65, grace=35),
            "registration grace: ['types']")
    assert clock.sleeps == [20, 15]


def test_waiting_names_the_unsatisfied_contexts(capsys):
    clock = Clock()
    gh = poll(lambda: [[workflow_run()]], lambda: [[check_run('lint')] + (
        [check_run('types')] if clock.elapsed() >= 20 else [])])
    wait(gh, clock, required={'lint', 'types'})
    assert capsys.readouterr().out == f"waiting for release checks on {SHA}: ['types']\n"


@pytest.mark.parametrize('endpoint', (RUNS, CHECKS))
@pytest.mark.parametrize('fault', ('not JSON', '', OSError('network read refused'),
                                   subprocess.CalledProcessError(1, ['gh'], stderr='HTTP 502')))
def test_a_failed_read_or_malformed_json_refuses_without_sleeping(endpoint, fault):
    gh = Gh(evidence([[workflow_run()]], [[check_run(conclusion=None, status='queued')]]))

    def read(argv):
        if parse(argv).endpoint != endpoint:
            return gh(argv)
        if isinstance(fault, Exception):
            raise fault
        return fault

    clock = Clock()
    assert refuses(partial(wait, read, clock), 'cannot read').startswith(
        f'cannot read {endpoint}: ')
    assert clock.sleeps == []


@pytest.mark.parametrize('actor', ('dependabot', 'dependabot-preview[bot]', 'renovate[bot]',
                                   'Dependabot[bot]'))
def test_only_the_exact_dependabot_actor_is_excluded(actor):
    gh = Gh(evidence([[workflow_run(actor=actor)]], [[check_run()]]))
    assert wait(gh).sleeps == []
