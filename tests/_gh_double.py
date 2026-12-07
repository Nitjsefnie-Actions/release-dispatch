"""A replayed `gh api` for tests: it answers only the endpoints a test names, records each call
as the operation gh would perform, and fails on any argv it does not model.

The response fixtures carry the field names of GitHub's real answers (branch, tags, rulesets,
workflow runs and check runs), trimmed to the fields the action reads."""
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, NamedTuple, Optional

REPO = 'owner/repo'
SHA = 'a' * 40
NO_CACHE = 'Cache-Control: no-cache'
VALUED = {'-H': 'header', '--header': 'header', '-X': 'method', '--method': 'method',
          '-f': 'raw', '--raw-field': 'raw', '-F': 'typed', '--field': 'typed'}


class Call(NamedTuple):
    method: str
    endpoint: str
    headers: tuple
    fields: Dict[str, Any]
    listing: bool


class Pages(list):
    """A list endpoint's pages: --paginate --slurp answers all of them, a plain read the first."""


def _typed(text: str) -> Any:
    # gh -F turns these literals into JSON types; anything else stays a string.
    if text in ('true', 'false', 'null'):
        return json.loads(text)
    return int(text) if text.isdigit() else text


def parse(argv: List[str]) -> Call:
    """The request a `gh api` argv makes, accepting each documented spelling of a flag."""
    if list(argv[:2]) != ['gh', 'api']:
        raise AssertionError(f'unmodelled command {argv}')
    method, endpoint, headers, fields, switches = None, None, [], {}, set()
    words = iter(argv[2:])
    for word in words:
        flag, equals, inline = word.partition('=') if word.startswith('--') else (word, '', '')
        if flag in VALUED:
            value = inline if equals else next(words, None)
            if value is None:
                raise AssertionError(f'{flag} has no value in {argv}')
            kind = VALUED[flag]
            if kind == 'header':
                headers.append(value)
            elif kind == 'method':
                method = value.upper()
            else:
                key, separator, text = value.partition('=')
                if not separator:
                    raise AssertionError(f'field {value!r} has no = in {argv}')
                fields[key] = text if kind == 'raw' else _typed(text)
        elif word in ('--paginate', '--slurp') and not equals:
            switches.add(word)
        elif word.startswith('-') or endpoint is not None:
            raise AssertionError(f'unmodelled gh argument {word!r} in {argv}')
        else:
            endpoint = word
    # --paginate alone prints one JSON document per page, which no caller here parses.
    if endpoint is None or switches not in (set(), {'--paginate', '--slurp'}):
        raise AssertionError(f'unmodelled gh call {argv}')
    # gh's default method: POST once a field is given, else GET.
    method = method or ('POST' if fields else 'GET')
    return Call(method, endpoint, tuple(headers), fields, bool(switches))


Answer = Any
Writer = Callable[[Call], Answer]


class Gh:
    """Replay `reads` (endpoint -> body, Pages or a callable giving one) and `writes` (endpoint ->
    body or a callable of the Call, which may raise as a refused write does)."""

    def __init__(self, reads: Optional[Dict[str, Any]] = None,
                 writes: Optional[Dict[str, Any]] = None) -> None:
        self.reads = reads or {}
        self.writes = writes or {}
        self.calls: List[Call] = []
        self.argvs: List[List[str]] = []

    def endpoints(self) -> List[str]:
        return [call.endpoint for call in self.calls]

    def __call__(self, argv: List[str]) -> str:
        call = parse(argv)
        self.calls.append(call)
        self.argvs.append(list(argv))
        if call.method == 'GET' and not call.fields:
            return json.dumps(self._read(call))
        if call.method == 'POST' and not call.listing and call.endpoint in self.writes:
            answer = self.writes[call.endpoint]
            return json.dumps(answer(call) if callable(answer) else answer)
        raise AssertionError(f'unmodelled gh call {argv}')

    def _read(self, call: Call) -> Any:
        if call.endpoint not in self.reads:
            raise AssertionError(f'unmodelled read {call.endpoint}')
        if NO_CACHE not in call.headers:
            raise AssertionError(f'read {call.endpoint} without {NO_CACHE}')
        value = self.reads[call.endpoint]
        value = value() if callable(value) else value
        if isinstance(value, Pages):
            return list(value) if call.listing else value[0]
        if call.listing:
            raise AssertionError(f'{call.endpoint} is not a list endpoint')
        return value


def stub(spec_path: str, log_path: str) -> None:
    """Entry point of the executable `gh` stub: replay the JSON spec, log each argv and GH_TOKEN,
    and exit 1 naming an unmodelled call."""
    spec = json.loads(Path(spec_path).read_text(encoding='utf-8'))
    reads = {endpoint: Pages(entry['pages']) if 'pages' in entry else entry['value']
             for endpoint, entry in spec['reads'].items()}
    gh = Gh(reads, spec['writes'])
    with open(log_path, 'a', encoding='utf-8') as log:
        log.write(json.dumps({'argv': sys.argv[1:], 'token': os.environ.get('GH_TOKEN')}) + '\n')
    try:
        sys.stdout.write(gh(['gh', *sys.argv[1:]]))
    except AssertionError as error:
        with open(log_path, 'a', encoding='utf-8') as log:
            log.write(json.dumps({'unmodelled': str(error)}) + '\n')
        sys.exit(f'gh stub: {error}')


def ruleset(contexts=('lint', 'gate'), *, ruleset_id=7, enforcement='active') -> Dict[str, Any]:
    return {'id': ruleset_id, 'name': 'require-ci-aggregate', 'enforcement': enforcement,
            'rules': [{'type': 'required_status_checks', 'parameters': {
                'required_status_checks': [{'context': name, 'integration_id': 15368}
                                           for name in contexts]}}]}


def workflow_run(suite=1, event='push', actor='someone', sha=SHA, conclusion='failure',
                 status='completed'):
    return {'check_suite_id': suite, 'event': event, 'actor': {'login': actor}, 'head_sha': sha,
            'status': status, 'conclusion': conclusion if status == 'completed' else None}


def check_run(name='lint', suite=1, conclusion: Optional[str] = 'success',
              status='completed', sha=SHA) -> Dict[str, Any]:
    return {'name': name, 'check_suite': {'id': suite}, 'conclusion': conclusion,
            'status': status, 'head_sha': sha}


def evidence(runs, checks, sha=SHA) -> Dict[str, Any]:
    """The two poll reads for `sha`, each given as its pages."""
    return {f'repos/{REPO}/actions/runs?head_sha={sha}': Pages(
                {'total_count': len(page), 'workflow_runs': page} for page in runs),
            f'repos/{REPO}/commits/{sha}/check-runs?filter=all': Pages(
                {'total_count': len(page), 'check_runs': page} for page in checks)}


def verify_reads(sha, contexts=('lint', 'gate'), tags=('v2.10.0',), branch='main'):
    """Every read a passing `verify` of 2.10.1 makes, the check `lint` succeeding on `sha`."""
    reads = evidence([[workflow_run(sha=sha)]], [[check_run(sha=sha)]], sha)
    reads.update({
        f'repos/{REPO}/branches/{branch}': {'name': branch, 'commit': {'sha': sha}},
        f'repos/{REPO}/tags': Pages([[{'name': tag} for tag in tags]]),
        f'repos/{REPO}/rulesets': Pages([[{'id': 7, 'name': 'require-ci-aggregate',
                                           'enforcement': 'active', 'target': 'branch'}]]),
        f'repos/{REPO}/rulesets/7': ruleset(contexts)})
    return reads
