# release-dispatch

Two SHA-pinnable composite GitHub Actions that cut a `vX.Y.Z` tag and release
from a manually dispatched workflow, once the default branch's head has passed
its required checks:

- `Nitjsefnie-Actions/release-dispatch/verify` refuses a release unless the
  dispatch runs on the default branch, the checkout is that branch's current
  head, the version is a successor of the latest release tag, and every
  required check on that commit succeeded on a push run. It outputs the
  verified commit.
- `Nitjsefnie-Actions/release-dispatch/publish` creates the annotated tag on
  that commit, its ref, and a release with generated notes. It never replaces
  an existing tag.

Both run the runner's `python3` (standard library only) and `gh`.

## Install

Pin both sub-actions to one reviewed full commit SHA from this repository. The
`# vX.Y.Z` comment after the pin names the release carrying that SHA; the
version comment is documentation, never the pin itself, so do not substitute a
mutable branch or tag. This is the whole `.github/workflows/release-dispatch.yml`:

```yaml
name: release dispatch

on:
  workflow_dispatch:
    inputs:
      version:
        description: 'Version to release (for example, 1.0.0)'
        required: true
        type: string

permissions: {}

concurrency:
  group: release-dispatch
  cancel-in-progress: false

jobs:
  verify:
    runs-on: ubuntu-latest
    timeout-minutes: 330
    permissions:
      contents: read
      actions: read
      checks: read
    outputs:
      sha: ${{ steps.verify.outputs.sha }}
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          ref: ${{ github.event.repository.default_branch }}
          persist-credentials: false
      - id: verify
        uses: Nitjsefnie-Actions/release-dispatch/verify@98f10f6a1a720d4ac3f77d7c9b8da05c8b21235c # v1.0.3
        with:
          version: ${{ inputs.version }}

  publish:
    needs: verify
    runs-on: ubuntu-latest
    timeout-minutes: 10
    permissions:
      contents: write
    steps:
      - uses: Nitjsefnie-Actions/release-dispatch/publish@98f10f6a1a720d4ac3f77d7c9b8da05c8b21235c # v1.0.3
        with:
          version: ${{ inputs.version }}
          sha: ${{ needs.verify.outputs.sha }}
```

The job token is the only credential. Neither job is meant to be a required
context: the branch guard is inside the actions, so neither job has an `if:`.

## What verify checks

In this order, each failure refusing the release:

1. The dispatch ref is `refs/heads/<default branch>`, before any read.
2. `allow-first-release` is `'true'` or `'false'`, also before any read.
3. The default branch's head, read once before every other read, is a 40-hex
   commit and is the checked-out `HEAD` in `$GITHUB_WORKSPACE`. The workflow
   checks out the default branch; the action does not.
4. The version is exactly `X.Y.Z` (no `v`, pre-release, build suffix or leading
   zero) and is the patch, minor or major successor of the numerically highest
   `vX.Y.Z` tag. With no such tag, only `allow-first-release: 'true'` admits a
   release, and then only `1.0.0`.
5. The required contexts come from the one active ruleset named
   `require-ci-aggregate`. Contexts listed in `pull-request-only` are skipped,
   each named in the log; at least one other context must remain.
6. Each remaining context has a successful check run on that commit from a
   `push` workflow run by an actor other than `dependabot[bot]`. Of a re-run
   workflow run only its latest attempt counts, and any completed qualifying
   check in it that did not succeed refuses at once, except a job GitHub
   cancelled because no runner took it, as below. A context with no
   qualifying check after 600 seconds refuses once every such push run on that
   commit has completed, and the wait refuses at 18000 seconds, 5 hours. Between
   polls it sleeps 20 seconds, 60 after the first 2700, never past either bound.

A job that no runner takes is cancelled by GitHub: its record says `cancelled`
with no runner and no steps, in a workflow run that was not itself cancelled.
Such a check is waited for like a pending one. So is one more red check of the
same run when its job was created only after such a job had ended, as a verdict
job's is, and nothing else in the run is red; beside any other red job the
release is refused at once. Each poll's log line, and the refusal at the
deadline, name those jobs and the `gh run rerun` command that runs them again;
the action does not start them itself.

The wait is as long as the `verify` job lives: `timeout-minutes: 330` in the
block above lets it reach the 5 hours, and a smaller value ends it earlier.

Both actions try a read of the API three times when it gets a 5xx, a 429 or no
answer. A write is never retried.

GitHub evidence is a snapshot: the actions cannot lock the branch, the
rulesets or other tag writers. If a later publish write fails, the annotated
tag object or the tag ref can remain.

## Inputs and outputs

`verify`:

| Input | Default | Meaning |
| --- | --- | --- |
| `version` | required | The version to release, `X.Y.Z`. |
| `pull-request-only` | `gate` | Newline-separated required-context names no push run produces. |
| `allow-first-release` | `'false'` | `'true'` admits exactly `1.0.0` when no `vX.Y.Z` tag exists. Any other value fails. |
| `github-token` | `${{ github.token }}` | The token `gh` reads with. |

Output `sha`: the verified 40-hex commit, set only when every check passed.

`publish`:

| Input | Default | Meaning |
| --- | --- | --- |
| `version` | required | The version to release, `X.Y.Z`. |
| `sha` | required | The commit to tag: `verify`'s `sha` output. |
| `github-token` | `${{ github.token }}` | The token `gh` writes with. |

Any refusal fails the step with one line on stderr:
`release dispatch: cannot <verify|publish> <repository> version '<version>': <reason>`.

## CI timings

The coverage report uses the `ubuntu-latest-py3.15` cell. This label
also keys the run times in `.github/test-times.json`.

## CI choices that differ from the other repositories

`release-dispatch.yml` calls its actions as `./verify` and `./publish`, not
`$/`: each runs from its checkout, so `publish` is the code of the commit
`verify` cleared, where `$/` would run the dispatched ref's copy.

## License

Licensed under [MITNC-1.1](LICENSE) (MIT + No Capture). It gives the MIT permissions to everyone except the AI labs its section 2 excludes, and is source-available, not OSI open source. Versions published under MIT stay under [MIT](LICENSES/MIT.txt). Participation follows the [Code of Conduct](CODE_OF_CONDUCT.md).
