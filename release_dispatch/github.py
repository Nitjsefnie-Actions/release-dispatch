"""GitHub reads and writes through the runner's `gh api`."""
import json
import re
import subprocess
import time

from release_dispatch import ReleaseError

RETRY_DELAYS = (5, 10)
# gh prints `HTTP <status>` for every answer it got; without one no answer arrived.
REFUSED = re.compile(r'HTTP (?!5\d\d|429)\d{3}')


def run(argv):
    """The command's stdout; a non-zero exit raises CalledProcessError, never empty output."""
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=60).stdout


def get(read, endpoint, *, listing=False):
    argv = ['gh', 'api', endpoint, '-H', 'Cache-Control: no-cache']
    if listing:
        argv += ['--paginate', '--slurp']
    delays = iter(RETRY_DELAYS)
    while True:
        try:
            return json.loads(read(argv))
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            answered = isinstance(error, subprocess.CalledProcessError) and error.stderr
            detail = (answered or str(error)).strip()
            transient = isinstance(error, subprocess.SubprocessError) and (
                not REFUSED.search(detail))
            delay = next(delays, None) if transient else None
            if delay is None:
                raise ReleaseError(f'cannot read {endpoint}: {detail}') from error
        print(f'retrying the read of {endpoint} in {delay} s: {detail}', flush=True)
        time.sleep(delay)


def post(write, endpoint, fields, *, attempt):
    try:
        return json.loads(write(['gh', 'api', endpoint, '-X', 'POST', *fields]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        detail = getattr(error, 'stderr', '') or str(error)
        raise ReleaseError(f'cannot create {attempt}: {detail}') from error


def tag_names(read, repository):
    return [tag['name'] for page in get(read, f'repos/{repository}/tags', listing=True)
            for tag in page]
