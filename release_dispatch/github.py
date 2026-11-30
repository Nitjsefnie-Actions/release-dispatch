"""GitHub reads and writes through the runner's `gh api`."""
import json
import subprocess

from release_dispatch import ReleaseError


def run(argv):
    """The command's stdout; a non-zero exit raises CalledProcessError, never empty output."""
    return subprocess.run(argv, check=True, capture_output=True, text=True, timeout=60).stdout


def get(read, endpoint, *, listing=False):
    argv = ['gh', 'api', endpoint, '-H', 'Cache-Control: no-cache']
    if listing:
        argv += ['--paginate', '--slurp']
    try:
        return json.loads(read(argv))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise ReleaseError(f'cannot read {endpoint}: {error}') from error


def post(write, endpoint, fields, *, attempt):
    try:
        return json.loads(write(['gh', 'api', endpoint, '-X', 'POST', *fields]))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        detail = getattr(error, 'stderr', '') or str(error)
        raise ReleaseError(f'cannot create {attempt}: {detail}') from error


def tag_names(read, repository):
    return [tag['name'] for page in get(read, f'repos/{repository}/tags', listing=True)
            for tag in page]
