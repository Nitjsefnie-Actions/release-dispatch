"""publish: create the annotated tag, its ref and a release with generated notes.

A later write's failure can leave the annotated object or the tag behind; an existing tag is
never replaced.
"""
import os

from release_dispatch import ReleaseError, github, rules


def publish(read, write, repository, version, sha):
    rules.version_tuple(version)
    rules.commit_sha(sha)
    name = f'v{version}'
    if name in github.tag_names(read, repository):
        raise ReleaseError(f'refusing release {name}: tag already exists')
    tag = github.post(write, f'repos/{repository}/git/tags', [
        '-f', f'tag={name}', '-f', f'message=Release {name}', '-f', f'object={sha}',
        '-f', 'type=commit'], attempt=f'annotated tag {name}')
    github.post(write, f'repos/{repository}/git/refs', [
        '-f', f'ref=refs/tags/{name}', '-f', f'sha={rules.commit_sha(tag["sha"])}'],
        attempt=f'tag ref {name}')
    github.post(write, f'repos/{repository}/releases', [
        '-f', f'tag_name={name}', '-F', 'generate_release_notes=true'], attempt=f'release {name}')


def main(environ=None, *, read=github.run, write=github.run):
    environ = os.environ if environ is None else environ

    def body():
        rules.default_branch(environ)
        publish(read, write, environ['RELEASE_DISPATCH_REPOSITORY'],
                environ['RELEASE_DISPATCH_VERSION'], environ['RELEASE_DISPATCH_SHA'])

    return rules.exit_status('publish', environ, body)
