"""The checks both sub-actions make before any read, and their shared failure surface."""
import re
import sys

from release_dispatch import ReleaseError

VERSION = r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)'


def default_branch(environ):
    """The default branch, refusing a dispatch on any other ref."""
    branch = environ['RELEASE_DISPATCH_DEFAULT_BRANCH']
    if not branch or environ['RELEASE_DISPATCH_REF'] != f'refs/heads/{branch}':
        raise ReleaseError(f'Release dispatch requires the {branch} branch.')
    return branch


def version_tuple(version):
    if not re.fullmatch(VERSION, version):
        raise ReleaseError(f'refusing version {version!r}: expected X.Y.Z')
    return tuple(int(part) for part in version.split('.'))


def commit_sha(sha):
    if not isinstance(sha, str) or not re.fullmatch('[0-9a-f]{40}', sha):
        raise ReleaseError(f'refusing release SHA {sha!r}: expected a 40-hex commit')
    return sha


def exit_status(command, environ, body):
    """Run `body()`, turning a refusal or bad data into exit 1 and one line on stderr."""
    try:
        body()
    except (ReleaseError, OSError, ValueError, KeyError, TypeError) as error:
        print(f"release dispatch: cannot {command} {environ.get('RELEASE_DISPATCH_REPOSITORY')} "
              f"version {environ.get('RELEASE_DISPATCH_VERSION')!r}: {error}", file=sys.stderr)
        return 1
    return 0
