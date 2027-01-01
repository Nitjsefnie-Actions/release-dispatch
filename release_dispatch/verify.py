"""Pin the branch head and await its push checks; GitHub evidence is a snapshot, not a lock."""
import os
import re
import subprocess
import time

from release_dispatch import ReleaseError, github, rules

TIMEOUT, GRACE, INTERVAL = 18000, 600, 20
# After the first 2700 s a poll a minute keeps the wait inside the job token's 1000 reads an hour.
SLOW_AFTER, SLOW_INTERVAL = 2700, 60
RULESET = 'require-ci-aggregate'


def validate_version(read, repository, version, *, allow_first_release):
    proposed = rules.version_tuple(version)
    versions = [rules.version_tuple(tag[1:]) for tag in github.tag_names(read, repository)
                if re.fullmatch('v' + rules.VERSION, tag)]
    if not versions:
        if not allow_first_release:
            raise ReleaseError(f'refusing release {version}: no vX.Y.Z tag exists')
        if proposed != (1, 0, 0):
            raise ReleaseError(f'refusing release {version}: no vX.Y.Z tag exists, '
                               'so the first release is 1.0.0')
        return
    major, minor, patch = max(versions)
    if proposed not in ((major, minor, patch + 1), (major, minor + 1, 0), (major + 1, 0, 0)):
        raise ReleaseError(f'refusing release {version}: expected a successor of '
                           f'v{major}.{minor}.{patch}')


def required_contexts(read, repository):
    pages = github.get(read, f'repos/{repository}/rulesets', listing=True)
    matching = [entry for page in pages for entry in page if entry['name'] == RULESET]
    if len(matching) != 1 or matching[0]['enforcement'] != 'active':
        raise ReleaseError(f'cannot read one active {RULESET} ruleset')
    ruleset = github.get(read, f'repos/{repository}/rulesets/{matching[0]["id"]}')
    if ruleset['enforcement'] != 'active':
        raise ReleaseError(f'{RULESET} is not active')
    contexts = {check['context'] for rule in ruleset['rules']
                if rule['type'] == 'required_status_checks'
                for check in rule['parameters']['required_status_checks']}
    if not contexts or any(not isinstance(name, str) or not name.strip() for name in contexts):
        raise ReleaseError(f'{RULESET} has no usable required contexts')
    return contexts


def latest_attempt(read, repository, run):
    """A re-run's latest-attempt check run ids, which supersede its earlier attempts; None on 1."""
    if run['run_attempt'] == 1:
        return None
    # An Actions job id is its check run id.
    pages = github.get(read, f'repos/{repository}/actions/runs/{run["id"]}/jobs?filter=latest',
                       listing=True)
    return {job['id'] for page in pages for job in page['jobs']}


def unserved(read, repository, run):
    """(the check ids that no runner taking a job of this attempt explains, those jobs' names).

    GitHub cancels a job no runner took: no runner, no step. A cancelled run leaves the same
    record, so its own conclusion tells the two apart. One more red job is explained when it came
    into being only after such a job ended, as a verdict job does; any other red explains itself.
    """
    if run['conclusion'] == 'cancelled':
        return set(), []
    pages = github.get(read, f'repos/{repository}/actions/runs/{run["id"]}/attempts/'
                       f'{run["run_attempt"]}/jobs?per_page=100', listing=True)
    red = [job for page in pages for job in page['jobs'] if job['status'] == 'completed'
           and job['conclusion'] not in ('success', 'skipped')]
    idle = [job for job in red if job['conclusion'] == 'cancelled'
            and not (job['runner_id'] or job['runner_name'] or job['steps'])]
    others = [job for job in red if job not in idle]
    # A re-run stamps the jobs it carries over with a new created_at, never a new started_at.
    if not idle or len(others) > 1 or any(
            min(job['created_at'], job['started_at']) < min(each['completed_at'] for each in idle)
            for job in others):
        return set(), []
    return {job['id'] for job in red}, sorted(job['name'] for job in idle)


def wait(read, repository, sha, required, *, clock, sleep, timeout=TIMEOUT, grace=GRACE,
         interval=INTERVAL):
    started = clock()
    while True:
        pages = github.get(read, f'repos/{repository}/actions/runs?head_sha={sha}', listing=True)
        runs = [run for page in pages for run in page['workflow_runs']
                if run['head_sha'] == sha and run['event'] == 'push'
                and run['actor']['login'] != 'dependabot[bot]']
        suites = {run['check_suite_id']: run for run in runs}
        latest = {run['check_suite_id']: latest_attempt(read, repository, run) for run in runs}
        # A run still going can yet create a missing context's check, so it holds the grace.
        running = any(run['status'] != 'completed' for run in runs)
        pages = github.get(read, f'repos/{repository}/commits/{sha}/check-runs?filter=all',
                           listing=True)
        checks = [check for page in pages for check in page['check_runs']
                  if check['name'] in required and check['head_sha'] == sha
                  and check['check_suite']['id'] in latest
                  and (latest[check['check_suite']['id']] is None
                       or check['id'] in latest[check['check_suite']['id']])]
        passed, held, idle = set(), set(), {}
        for check in checks:
            if check['status'] == 'completed':
                suite = check['check_suite']['id']
                if check['conclusion'] == 'success':
                    passed.add(check['name'])
                    continue
                if suite not in idle:
                    idle[suite] = unserved(read, repository, suites[suite])
                if check['id'] not in idle[suite][0]:
                    raise ReleaseError(f'refusing release on {sha}: '
                                       f'{check["name"]}: {check["conclusion"]}')
                held.add(check['name'])
        passed -= held
        rerun = ''.join(f'; no runner took {names}, run again with: gh run rerun '
                        f'{suites[suite]["id"]} --failed --repo {repository}'
                        for suite, (_, names) in idle.items())
        elapsed = clock() - started
        if elapsed >= timeout:
            raise ReleaseError(f'release on {sha} reached the {timeout:g}s deadline; '
                               f'unsatisfied: {sorted(required - passed)}{rerun}')
        if required <= passed:
            return
        missing = required - {check['name'] for check in checks}
        if missing and elapsed >= grace and not running:
            raise ReleaseError(f'release on {sha}: no qualifying check within the '
                               f'{grace:g}s registration grace: {sorted(missing)}')
        print(f'waiting for release checks on {sha}: {sorted(required - passed)}{rerun}',
              flush=True)
        bound = min(timeout, grace) if missing and elapsed < grace else timeout
        sleep(min(interval if elapsed < SLOW_AFTER else SLOW_INTERVAL, bound - elapsed))


def checkout_head(workspace, version):
    try:
        return subprocess.run(['git', 'rev-parse', 'HEAD'], check=True, capture_output=True,
                              text=True, timeout=60, cwd=workspace).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        raise ReleaseError(f'cannot resolve checked-out HEAD for release {version}: '
                           f'{error}') from error


def verify(read, repository, branch, version, *, pull_request_only, allow_first_release,
           workspace, clock, sleep):
    sha = rules.commit_sha(github.get(read, f'repos/{repository}/branches/{branch}')
                           ['commit']['sha'])
    head = checkout_head(workspace, version)
    if head != sha:
        raise ReleaseError(f'refusing release {version}: {branch} moved to {sha}, checkout is '
                           f'{head}; re-dispatch on {branch}')
    validate_version(read, repository, version, allow_first_release=allow_first_release)
    required = required_contexts(read, repository)
    for name in sorted(required & pull_request_only):
        print(f'skipping pull-request-only required context: {name}', flush=True)
    if not required - pull_request_only:
        raise ReleaseError(f'{RULESET} has no push-checked contexts')
    wait(read, repository, sha, required - pull_request_only, clock=clock, sleep=sleep)
    return sha


def _allow_first_release(value):
    if value not in ('true', 'false'):
        raise ReleaseError(f"allow-first-release must be 'true' or 'false', not {value!r}")
    return value == 'true'


def main(environ=None, *, read=github.run):
    environ = os.environ if environ is None else environ

    def body():
        branch = rules.default_branch(environ)
        allow_first_release = _allow_first_release(environ['RELEASE_DISPATCH_ALLOW_FIRST_RELEASE'])
        pull_request_only = {line.strip() for line in
                             environ['RELEASE_DISPATCH_PULL_REQUEST_ONLY'].splitlines()} - {''}
        version = environ['RELEASE_DISPATCH_VERSION']
        sha = verify(read, environ['RELEASE_DISPATCH_REPOSITORY'], branch, version,
                     pull_request_only=pull_request_only, allow_first_release=allow_first_release,
                     workspace=environ['GITHUB_WORKSPACE'], clock=time.monotonic,
                     sleep=time.sleep)
        if output := environ.get('GITHUB_OUTPUT'):
            with open(output, 'a', encoding='utf-8') as handle:
                handle.write(f'sha={sha}\n')
        print(f'verified release {version} on {sha}')

    return rules.exit_status('verify', environ, body)
