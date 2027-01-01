"""verify's bounded wait, on a fake clock that only sleeping advances."""
import inspect
import subprocess
from functools import partial
from types import SimpleNamespace
from typing import AbstractSet, List
from unittest import mock

import pytest

from _clock import Clock
from _gh_double import REPO, SHA, Gh, Pages, check_run, evidence, parse, workflow_run
from _refusal import refuses
from release_dispatch import ReleaseError, github, verify

NON_SUCCESS = ('failure', 'cancelled', 'skipped', 'neutral', 'timed_out', 'action_required',
               'stale', 'startup_failure', None)
RUNS = f'repos/{REPO}/actions/runs?head_sha={SHA}'
CHECKS = f'repos/{REPO}/commits/{SHA}/check-runs?filter=all'
JOBS = f'repos/{REPO}/actions/runs/101/jobs?filter=latest'
ATTEMPT = f'repos/{REPO}/actions/runs/101/attempts/1/jobs?per_page=100'


def wait(gh, clock=None, required: AbstractSet[str] = frozenset({'lint'}), **bounds):
    clock = clock or Clock()
    verify.wait(gh, REPO, SHA, set(required), clock=clock.now, sleep=clock.sleep, **bounds)
    return clock


def poll(runs, checks):
    return Gh({**evidence(runs(), []), RUNS: lambda: evidence(runs(), [])[RUNS],
               CHECKS: lambda: evidence([], checks())[CHECKS]})


def test_the_bounds_are_the_released_constants_and_the_time_source_is_always_given():
    assert (verify.TIMEOUT, verify.GRACE, verify.INTERVAL) == (18000, 600, 20)
    # main is the one place the real clock and sleep are chosen (pinned in test_cli).
    for function in (verify.wait, verify.verify):
        parameters = inspect.signature(function).parameters
        assert (parameters['clock'].default, parameters['sleep'].default) == (
            inspect.Parameter.empty, inspect.Parameter.empty)
    assert set(inspect.signature(verify.main).parameters) == {'environ', 'read'}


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
    (workflow_run(), check_run('informational', conclusion='failure')),
))
def test_a_non_qualifying_failure_does_not_fail_a_push_success(run, check):
    # The push suite (its workflow run failed) is on a later page, as GitHub may order it.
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


def rerun(checks, latest):
    # Suite 1's run is on attempt 2 and its latest jobs come over two pages; suite 2's is on 1.
    return {**evidence([[workflow_run(attempt=2), workflow_run(suite=2)]], [checks]),
            JOBS: Pages([{'jobs': [{'id': i} for i in latest[:1]]},
                         {'jobs': [{'id': i} for i in latest[1:]]}])}


@pytest.mark.parametrize('checks,latest,refusal', (
    *(([check_run(conclusion=conclusion), check_run(check_id=2)], (2,), None)
      for conclusion in NON_SUCCESS),
    # A job sharing the context's name still counts in the latest attempt, as does another suite.
    ([check_run(conclusion='cancelled'), check_run(check_id=2, conclusion='failure'),
      check_run(check_id=3)], (2, 3), 'failure'),
    ([check_run(conclusion='cancelled'), check_run(check_id=2),
      check_run(suite=2, check_id=3, conclusion='failure')], (2,), 'failure')))
def test_a_re_run_is_judged_by_its_latest_attempt_alone(checks, latest, refusal):
    gh, clock = Gh(rerun(checks, latest)), Clock()
    assert (outcome(gh, clock), clock.sleeps) == (
        refusal and f'refusing release on {SHA}: lint: {refusal}', [])
    assert [(call.endpoint, call.listing) for call in gh.calls[:3]] == [
        (RUNS, True), (JOBS, True), (CHECKS, True)]


@pytest.mark.parametrize('conclusion', ('success', 'failure'))
def test_a_latest_attempt_still_running_is_waited_on_beside_an_earlier_success(conclusion):
    clock = Clock()
    gh = poll(lambda: [[workflow_run(attempt=2, status='in_progress')]], lambda: [[
        check_run(), check_run(check_id=2, conclusion=conclusion) if clock.elapsed() >= 40
        else check_run(check_id=2, conclusion=None, status='in_progress')]])
    gh.reads[JOBS] = Pages([{'jobs': [{'id': 2}]}])
    assert (outcome(gh, clock), clock.sleeps) == (
        None if conclusion == 'success' else f'refusing release on {SHA}: lint: failure', [20] * 2)


DEADLINE = f'release on {SHA} reached the 18000s deadline; unsatisfied: '


def naps(polls):
    return [20] * min(polls, 135) + [60] * (polls - 135)


def outcome(gh, clock, **bounds):
    try:
        wait(gh, clock, **bounds)
    except ReleaseError as error:
        return str(error)
    return None


@pytest.mark.parametrize('flips,conclusion,refusal,polls', (
    (17940, 'success', None, 389), (18000, 'success', DEADLINE + '[]', 390),
    (18000, 'failure', f'refusing release on {SHA}: lint: failure', 390)))
def test_a_pending_check_waits_for_its_conclusion_until_the_deadline(flips, conclusion, refusal,
                                                                     polls):
    clock = Clock()
    gh = poll(lambda: [[workflow_run()]], lambda: [[check_run(conclusion=conclusion) if (
        clock.elapsed() >= flips) else check_run(conclusion=None, status='in_progress')]])
    assert (outcome(gh, clock), clock.sleeps) == (refusal, naps(polls))


def test_a_check_registering_during_the_grace_is_then_waited_on_to_the_deadline():
    clock = Clock()
    gh = poll(lambda: [[workflow_run()]], lambda: [[
        check_run(conclusion=None, status='queued')] if clock.elapsed() >= 20 else []])
    refuses(partial(wait, gh, clock), 'deadline')
    assert clock.sleeps == naps(390)


@pytest.mark.parametrize('status,completes,registers,refusal,polls', (
    ('completed', 0, 600, None, 30),
    *((status, 700, 700, None, 35)
      for status in ('requested', 'queued', 'pending', 'waiting', 'in_progress')),
    ('in_progress', 700, 2701, f"release on {SHA}: no qualifying check within the 600s "
                               "registration grace: ['lint']", 35),
    ('queued', 18001, 18001, DEADLINE + "['lint']", 390)))
def test_a_push_run_still_running_holds_the_grace(status, completes, registers, refusal, polls):
    clock = Clock()
    gh = poll(lambda: [[workflow_run(suite=2), workflow_run(
        status=status if clock.elapsed() < completes else 'completed')]],
        lambda: [[check_run()] if clock.elapsed() >= registers else []])
    assert (outcome(gh, clock), clock.sleeps) == (refusal, naps(polls))


def job(check_id, name, conclusion, created, started, completed, runner=0):
    return {'id': check_id, 'name': name, 'status': 'completed', 'conclusion': conclusion,
            'created_at': created, 'started_at': started, 'completed_at': completed,
            'runner_id': runner, 'runner_name': 'hosted' * bool(runner), 'steps': [{}] * runner}


# As GitHub recorded them: no runner took IDLE, and VERDICT, which needs it, turned red. LATE
# failed on a runner it got after IDLE ended; CARRIED failed before, in a re-run's new record.
IDLE = job(1, 'test', 'cancelled', '17:29:43', '17:29:43', '17:48:20')
VERDICT = job(2, 'aggregate', 'failure', '17:48:29', '17:48:31', '17:48:35', 5)
LATE = job(3, 'lint', 'failure', '17:29:43', '17:48:31', '17:49:00', 5)
CARRIED = job(3, 'lint', 'failure', '17:50:00', '17:30:00', '17:31:00', 5)


@pytest.mark.parametrize('ended,jobs,waits', (
    ('failure', [IDLE], True), ('failure', [IDLE, VERDICT], True), (None, [IDLE], True),
    ('cancelled', [IDLE], False), ('failure', [{**IDLE, 'runner_id': 9}], False),
    ('failure', [VERDICT], False), ('failure', [IDLE, LATE], False),
    ('failure', [IDLE, CARRIED], False), ('failure', [IDLE, VERDICT, LATE], False)))
def test_a_job_no_runner_took_is_pending_beside_no_real_failure(ended, jobs, waits):
    clock = Clock()
    gh = poll(lambda: [[workflow_run(conclusion=ended, attempt=1 + (clock.elapsed() >= 40))]],
              lambda: [[check_run(each['name'], check_id=each['id'], conclusion=(
                  each['conclusion'] if clock.elapsed() < 40 else 'success')) for each in jobs]])
    gh.reads[ATTEMPT] = gh.reads[JOBS] = Pages([{'jobs': jobs}])
    refusal = outcome(gh, clock, required={each['name'] for each in jobs})
    assert (refusal is None, clock.sleeps) == (waits, [20] * 2 * waits), refusal


def test_the_deadline_names_the_command_that_runs_an_unserved_job_again():
    # Another run's success under the same name does not stand in for it.
    gh = Gh(evidence([[workflow_run(), workflow_run(suite=2)]], [[
        check_run('test', conclusion='cancelled'), check_run('test', suite=2, check_id=9)]]))
    gh.reads[ATTEMPT] = Pages([{'jobs': [IDLE]}])
    assert outcome(gh, Clock(), required={'test'}) == (
        DEADLINE + "['test']; no runner took ['test'], run again with: gh run rerun 101 --failed "
        f'--repo {REPO}')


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


@pytest.mark.parametrize('endpoint', (RUNS, JOBS, CHECKS))
def test_a_failed_read_refuses_without_another_poll(endpoint):
    gh, clock = Gh(rerun([check_run(conclusion=None, status='queued')], (1,))), Clock()
    refuses(partial(wait, lambda argv: '' if parse(argv).endpoint == endpoint else gh(argv),
                    clock), f'cannot read {endpoint}: ')
    assert clock.sleeps == []


def failed(stderr):
    return subprocess.CalledProcessError(1, ['gh'], stderr=stderr)


@pytest.mark.parametrize('answers,refusal', (
    ([failed('gh: Server Error (HTTP 502)\n'), failed('gh: slow down (HTTP 429)\n'), '{}'], None),
    ([failed('error connecting to api.github.com\n'), subprocess.TimeoutExpired('gh', 60), '{}'],
     None),
    ([failed('gh: HTTP 500\n')] * 3, 'gh: HTTP 500'),
    ([failed('gh: HTTP 503\n'), failed('gh: Not Found (HTTP 404)\n')], 'gh: Not Found (HTTP 404)'),
    ([OSError('no gh')], 'no gh'), (['not JSON'], 'Expecting value')))
def test_only_a_5xx_a_429_or_no_answer_is_read_again_and_at_most_twice(monkeypatch, answers,
                                                                       refusal):
    sleeps: List[int] = []
    monkeypatch.setattr(github, 'time', SimpleNamespace(sleep=sleeps.append))
    read = partial(github.get, mock.Mock(side_effect=answers), 'x')
    if refusal is None:
        assert read() == {}
    else:
        refuses(read, f'cannot read x: {refusal}')
    assert sleeps == [5, 10][:len(answers) - 1]


@pytest.mark.parametrize('actor', ('dependabot', 'dependabot-preview[bot]', 'renovate[bot]',
                                   'Dependabot[bot]'))
def test_only_the_exact_dependabot_actor_is_excluded(actor):
    gh = Gh(evidence([[workflow_run(actor=actor)]], [[check_run()]]))
    assert wait(gh).sleeps == []
