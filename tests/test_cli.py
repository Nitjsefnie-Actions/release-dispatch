"""The sub-actions' entry points: the branch guard, the env inputs, the step output and the
failure surface, each driven through `main` with a replayed gh."""
import subprocess
import sys
from pathlib import Path

import pytest

from _clock import Clock
from _gh_double import REPO, SHA, Gh, Pages, check_run, evidence, verify_reads, workflow_run
from release_dispatch import github, publish, verify

ROOT = Path(__file__).resolve().parents[1]
HEAD = subprocess.run(['git', 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True,
                      cwd=ROOT).stdout.strip()


def environ(tmp_path, **values):
    base = {'RELEASE_DISPATCH_REF': 'refs/heads/main', 'RELEASE_DISPATCH_DEFAULT_BRANCH': 'main',
            'RELEASE_DISPATCH_REPOSITORY': REPO, 'RELEASE_DISPATCH_VERSION': '2.10.1',
            'RELEASE_DISPATCH_PULL_REQUEST_ONLY': 'gate',
            'RELEASE_DISPATCH_ALLOW_FIRST_RELEASE': 'false', 'RELEASE_DISPATCH_SHA': SHA,
            'GITHUB_WORKSPACE': str(ROOT), 'GITHUB_OUTPUT': str(tmp_path / 'output')}
    base.update(values)
    return {key: value for key, value in base.items() if value is not None}


def run_verify(gh, env):
    clock = Clock()
    return verify.main(env, read=gh, clock=clock.now, sleep=clock.sleep)


def publish_gh(tags=()):
    tag_object = {'sha': 'c' * 40, 'tag': 'v2.10.1', 'object': {'type': 'commit', 'sha': SHA}}
    return Gh({f'repos/{REPO}/tags': Pages([[{'name': name} for name in tags]])},
              {f'repos/{REPO}/git/tags': tag_object,
               f'repos/{REPO}/git/refs': {'ref': 'refs/tags/v2.10.1'},
               f'repos/{REPO}/releases': {'id': 1}})


def surface(command, error, version='2.10.1'):
    return f'release dispatch: cannot {command} {REPO} version {version!r}: {error}\n'


@pytest.mark.parametrize('ref,default', (
    ('refs/heads/feature', 'main'), ('refs/heads/main-x', 'main'), ('refs/heads/mainx', 'main'),
    ('refs/heads/Main', 'main'), ('refs/tags/main', 'main'), ('refs/pull/1/merge', 'main'),
    ('main', 'main'), ('refs/heads/main/x', 'main'), ('', 'main'), ('refs/heads/main', 'trunk'),
    ('refs/heads/', ''),
))
def test_a_dispatch_off_the_default_branch_refuses_before_any_read(tmp_path, capsys, ref,
                                                                    default):
    env = environ(tmp_path, RELEASE_DISPATCH_REF=ref, RELEASE_DISPATCH_DEFAULT_BRANCH=default)
    for command, run in (('verify', lambda gh: run_verify(gh, env)),
                         ('publish', lambda gh: publish.main(env, read=gh, write=gh))):
        gh = Gh(verify_reads(HEAD))
        assert run(gh) == 1
        assert capsys.readouterr().err == surface(
            command, f'Release dispatch requires the {default} branch.')
        assert gh.calls == []
    assert not (tmp_path / 'output').exists()


def test_the_default_branch_is_the_one_the_event_names(tmp_path, capsys):
    env = environ(tmp_path, RELEASE_DISPATCH_REF='refs/heads/trunk',
                  RELEASE_DISPATCH_DEFAULT_BRANCH='trunk')
    gh = Gh(verify_reads(HEAD, branch='trunk'))
    assert run_verify(gh, env) == 0, capsys.readouterr().err
    assert gh.endpoints()[0] == f'repos/{REPO}/branches/trunk'
    gh = publish_gh()
    assert publish.main(env, read=gh, write=gh) == 0


@pytest.mark.parametrize('value', ('yes', 'True', 'TRUE', '1', '', ' true', 'false\n'))
def test_an_invalid_allow_first_release_fails_naming_the_input(tmp_path, capsys, value):
    gh = Gh(verify_reads(HEAD))
    assert run_verify(gh, environ(tmp_path, RELEASE_DISPATCH_ALLOW_FIRST_RELEASE=value)) == 1
    assert capsys.readouterr().err == surface(
        'verify', f"allow-first-release must be 'true' or 'false', not {value!r}")
    assert gh.calls == []


def test_allow_first_release_true_reaches_the_version_rule(tmp_path, capsys):
    env = environ(tmp_path, RELEASE_DISPATCH_VERSION='1.0.0')
    assert run_verify(Gh(verify_reads(HEAD, tags=())), env) == 1
    assert 'no vX.Y.Z tag exists' in capsys.readouterr().err
    env['RELEASE_DISPATCH_ALLOW_FIRST_RELEASE'] = 'true'
    assert run_verify(Gh(verify_reads(HEAD, tags=())), env) == 0


def test_the_pull_request_only_input_is_one_name_per_line(tmp_path, capsys):
    env = environ(tmp_path, RELEASE_DISPATCH_PULL_REQUEST_ONLY='gate\n  pr title \n\n')
    assert run_verify(Gh(verify_reads(HEAD, ('lint', 'gate', 'pr title'))), env) == 0
    assert [line for line in capsys.readouterr().out.splitlines() if 'skipping' in line] == [
        'skipping pull-request-only required context: gate',
        'skipping pull-request-only required context: pr title']


def test_verify_writes_the_output_only_after_every_check_passed(tmp_path, capsys):
    env = environ(tmp_path)
    assert run_verify(Gh(verify_reads(HEAD)), env) == 0
    output = tmp_path / 'output'
    assert output.read_text(encoding='utf-8') == f'sha={HEAD}\n'
    assert capsys.readouterr().out.splitlines()[-1] == f'verified release 2.10.1 on {HEAD}'
    written = output.read_bytes()
    # Refused at the last check: a completed qualifying failure in the wait.
    failing = verify_reads(HEAD)
    failed = check_run(sha=HEAD, conclusion='failure')
    failing.update(evidence([[workflow_run(sha=HEAD)]], [[failed]], HEAD))
    assert run_verify(Gh(failing), env) == 1
    assert capsys.readouterr().err == surface('verify',
                                              f'refusing release on {HEAD}: lint: failure')
    assert output.read_bytes() == written


@pytest.mark.parametrize('payload,error', (({}, "'commit'"), ({'commit': None}, None),
                                            ({'commit': {}}, "'sha'")))
def test_malformed_api_data_exits_1_through_the_failure_surface(tmp_path, capsys, payload,
                                                                error):
    reads = verify_reads(HEAD)
    reads[f'repos/{REPO}/branches/main'] = payload
    assert run_verify(Gh(reads), environ(tmp_path)) == 1
    err = capsys.readouterr().err
    assert err.startswith(f"release dispatch: cannot verify {REPO} version '2.10.1': ")
    assert error is None or err == surface('verify', error)
    assert not (tmp_path / 'output').exists()


def test_publish_exits_0_after_its_three_writes_and_1_through_the_surface(tmp_path, capsys):
    gh = publish_gh()
    assert publish.main(environ(tmp_path), read=gh, write=gh) == 0
    assert [call.method for call in gh.calls] == ['GET', 'POST', 'POST', 'POST']
    gh = publish_gh(tags=('v2.10.1',))
    assert publish.main(environ(tmp_path), read=gh, write=gh) == 1
    assert capsys.readouterr().err == surface('publish',
                                              'refusing release v2.10.1: tag already exists')
    gh = publish_gh()
    assert publish.main(environ(tmp_path, RELEASE_DISPATCH_SHA=None), read=gh, write=gh) == 1
    assert capsys.readouterr().err == surface('publish', "'RELEASE_DISPATCH_SHA'")
    assert gh.calls == []


def test_the_surface_shows_the_version_as_given(tmp_path, capsys):
    version = '2.10.1; echo bad'
    gh = publish_gh()
    assert publish.main(environ(tmp_path, RELEASE_DISPATCH_VERSION=version), read=gh,
                        write=gh) == 1
    assert capsys.readouterr().err == surface(
        'publish', f'refusing version {version!r}: expected X.Y.Z', version)


def test_the_gh_seam_returns_stdout_and_propagates_a_failed_exit():
    assert github.run([sys.executable, '-c', 'print("response")']) == 'response\n'
    with pytest.raises(subprocess.CalledProcessError) as raised:
        github.run([sys.executable, '-c', 'print("partial"); raise SystemExit(7)'])
    assert raised.value.returncode == 7
