"""publish's pre-write refusals and its three ordered writes, replayed against named answers."""
import subprocess
from functools import partial

import pytest

from _gh_double import REPO, SHA, Gh, Pages
from release_dispatch import ReleaseError, publish

TAG_SHA = 'c' * 40
TAGS = f'repos/{REPO}/tags'
WRITES = (f'repos/{REPO}/git/tags', f'repos/{REPO}/git/refs', f'repos/{REPO}/releases')


def answers(tag_sha=TAG_SHA, fail_at=None):
    """The three write endpoints' answers, trimmed from GitHub's documented responses; the
    `fail_at`-th write (1-based) is refused as gh refuses a 422."""
    bodies = ({'sha': tag_sha, 'tag': 'v2.10.1', 'message': 'Release v2.10.1',
               'object': {'type': 'commit', 'sha': SHA}},
              {'ref': 'refs/tags/v2.10.1', 'object': {'type': 'tag', 'sha': tag_sha}},
              {'id': 1, 'tag_name': 'v2.10.1', 'draft': False})

    def answer(number, body):
        def respond(call):
            if number == fail_at:
                raise subprocess.CalledProcessError(1, ['gh', 'api', call.endpoint],
                                                    stderr='HTTP 422: Reference already exists')
            return body
        return respond

    return {endpoint: answer(number, body)
            for number, (endpoint, body) in enumerate(zip(WRITES, bodies), 1)}


def refuses(operation, message):
    with pytest.raises(ReleaseError) as raised:
        operation()
    assert message in str(raised.value)
    return str(raised.value)


def test_publish_creates_the_annotated_tag_then_its_ref_then_the_release():
    gh = Gh({TAGS: Pages([[{'name': 'v2.10.0'}], [{'name': 'v2.10.1-rc.1'}]])}, answers())
    publish.publish(gh, gh, REPO, '2.10.1', SHA)
    assert gh.argvs[1:] == [
        ['gh', 'api', f'repos/{REPO}/git/tags', '-X', 'POST', '-f', 'tag=v2.10.1',
         '-f', 'message=Release v2.10.1', '-f', f'object={SHA}', '-f', 'type=commit'],
        ['gh', 'api', f'repos/{REPO}/git/refs', '-X', 'POST', '-f', 'ref=refs/tags/v2.10.1',
         '-f', f'sha={TAG_SHA}'],
        ['gh', 'api', f'repos/{REPO}/releases', '-X', 'POST', '-f', 'tag_name=v2.10.1',
         '-F', 'generate_release_notes=true']]
    assert [(call.method, call.endpoint, call.fields) for call in gh.calls] == [
        ('GET', TAGS, {}),
        ('POST', WRITES[0], {'tag': 'v2.10.1', 'message': 'Release v2.10.1', 'object': SHA,
                             'type': 'commit'}),
        ('POST', WRITES[1], {'ref': 'refs/tags/v2.10.1', 'sha': TAG_SHA}),
        ('POST', WRITES[2], {'tag_name': 'v2.10.1', 'generate_release_notes': True})]
    assert gh.calls[0].listing


@pytest.mark.parametrize('version,sha,message', (
    ('v2.10.1', SHA, "refusing version 'v2.10.1': expected X.Y.Z"),
    ('2.10.1 ', SHA, "refusing version '2.10.1 ': expected X.Y.Z"),
    ('2.10.1', 'not-a-sha', "refusing release SHA 'not-a-sha': expected a 40-hex commit"),
    ('2.10.1', 'A' * 40, f"refusing release SHA '{'A' * 40}': expected a 40-hex commit"),
    ('2.10.1', '', "refusing release SHA '': expected a 40-hex commit"),
))
def test_a_bad_version_or_sha_refuses_with_no_read_and_no_write(version, sha, message):
    gh = Gh({TAGS: Pages([[]])}, answers())
    assert refuses(partial(publish.publish, gh, gh, REPO, version, sha), message) == message
    assert gh.calls == []


def test_an_existing_tag_on_a_later_page_refuses_before_any_write():
    gh = Gh({TAGS: Pages([[{'name': 'v2.10.0'}], [{'name': 'v2.10.1'}]])}, answers())
    assert refuses(partial(publish.publish, gh, gh, REPO, '2.10.1', SHA), 'already exists') == (
        'refusing release v2.10.1: tag already exists')
    assert gh.endpoints() == [TAGS]


@pytest.mark.parametrize('fail_at,attempt', ((1, 'annotated tag v2.10.1'),
                                              (2, 'tag ref v2.10.1'), (3, 'release v2.10.1')))
def test_a_failed_write_names_its_attempt_and_stops_the_later_writes(fail_at, attempt):
    gh = Gh({TAGS: Pages([[]])}, answers(fail_at=fail_at))
    assert refuses(partial(publish.publish, gh, gh, REPO, '2.10.1', SHA), attempt) == (
        f'cannot create {attempt}: HTTP 422: Reference already exists')
    assert gh.endpoints()[1:] == list(WRITES[:fail_at])


@pytest.mark.parametrize('answer', ('not JSON', ''))
def test_a_write_answering_malformed_json_names_its_attempt(answer):
    gh = Gh({TAGS: Pages([[]])}, answers())

    def write(argv):
        gh(argv)
        return answer

    refuses(partial(publish.publish, gh, write, REPO, '2.10.1', SHA),
            'cannot create annotated tag v2.10.1: ')
    assert gh.endpoints() == [TAGS, WRITES[0]]


@pytest.mark.parametrize('tag_sha', ('C' * 40, 'c' * 39, None))
def test_an_annotated_object_without_a_40_hex_sha_refuses_before_the_ref(tag_sha):
    gh = Gh({TAGS: Pages([[]])}, answers(tag_sha=tag_sha))
    refuses(partial(publish.publish, gh, gh, REPO, '2.10.1', SHA),
            f'refusing release SHA {tag_sha!r}: expected a 40-hex commit')
    assert gh.endpoints() == [TAGS, WRITES[0]]
