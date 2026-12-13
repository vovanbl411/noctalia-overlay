# How a Noctalia release becomes a Draft PR

[Русская версия](AUTOMATION.md) · [CI, security and recovery](CI_AND_SECURITY.en.md)

## Workflows

| Workflow | Trigger | Responsibility |
| --- | --- | --- |
| [`ci.yml`](../.github/workflows/ci.yml) | Push to `main`, PR targeting `main` | Offline unit tests of automation and the checked-out ebuild pair against both README tables. |
| [`release-watcher.yml`](../.github/workflows/release-watcher.yml) | Daily at 06:17 UTC or manual | Discover a newer stable release and pass its tag and SHA to the local update workflow. |
| [`release-update.yml`](../.github/workflows/release-update.yml) | Called by Watcher or manual | Prepare and validate the candidate, then publish a Draft PR. |

No update or an already reported release ends discovery without Prepare.
A manual update takes an exact stable release tag, not a mutable `latest`.
Both entry points support `dry_run`: the rotation is described without changing
package files, generating Manifest, uploading artifacts or writing remotely.
Unit tests run in CI only; discovery and preparation do not repeat them.

## Source map

| Script | Responsibility |
| --- | --- |
| [`overlay_policy.py`](../scripts/overlay_policy.py) | Two stable ebuilds and synchronized README version tables. |
| [`watch_release.py`](../scripts/watch_release.py) | Read-only `gh api` discovery, tag resolution and PR lookup. |
| [`prepare_release.py`](../scripts/prepare_release.py) | Verify source identity, rotate files, run pkgcore checks, produce evidence. |
| [`release_handoff.py`](../scripts/release_handoff.py) | Shared Git, Manifest integrity and artifact admission checks. |
| [`publish_release.py`](../scripts/publish_release.py) | Verify the successful Prepare and apply its candidate patch, then use Git and `gh` to publish. |

## Discover and prepare

Watcher reads GitHub's latest stable release, validates the tag format and resolves
it to a full commit SHA (and the annotated tag object's SHA, if applicable).
It compares the version with the accepted overlay and checks the paginated list
of open PRs. An exact match for the release PR title from any repository or for
the candidate branch from this repository marks the release as already reported.
API errors stop discovery.
Prepare verifies the exact tag again, compares `VERSION` at the resolved commit,
and compares `PACKAGING.md`, `meson.build` and `meson_options.txt` by Git blob SHA
against the currently packaged tag. GitHub's tag verification status is recorded;
this is not an independent local OpenPGP signature verification. Lightweight tags
and consistently reported unverified annotated tags remain permitted.

Prepare clones the clean checkout locally, removes its remote and checks out the
exact base SHA in a temporary Git workspace without stored credentials. There it
copies the current ebuild to the new version, removes the oldest stable ebuild and updates both README version tables. The current ebuild remains
unchanged as the fallback. The canonical archive from the ebuild's `SRC_URI` is
downloaded over HTTPS and checked for gzip/tar integrity and the embedded commit ID.
Its size, BLAKE2B and SHA512 are calculated. On Ubuntu 26.04, Prepare uses a
Python venv with pkgcore, pkgdev and pkgcheck. `pmaint sync --import-masters .`
synchronizes the parent repositories, and `pkgdev manifest` generates Manifest
using the verified distfile; `pkgcheck scan --exit` must pass. Manifest is checked
against those bytes and the original fallback entry. Prepared files must not change
during validation. Git stages and checks the permitted changes; generated `metadata/md5-cache` is excluded. The distfile is
checked again after the tools run. A failure prevents artifact upload and
publication.

## Handoff and publication

The artifact contains exactly `candidate.patch` and `release.json`. The JSON
records the base and candidate tree SHAs, run and original Prepare attempt,
release identity and source evidence. Prepare creates the patch from the checked
Git index.

GitHub Actions verifies the artifact digest during download. Publish verifies the
original Prepare succeeded and that the artifact belongs to its run, attempt and
base. It checks the exact file set and upstream tag, applies the patch with
`git apply --index`, checks the allowed paths, operations and file modes, and
compares the resulting Git tree with Prepare's tree SHA. Only the two README
modifications, Manifest modification, new ebuild and old ebuild removal are staged.

Publish checks `origin`, current remote `main`, existing branches and PRs. It
creates a missing branch with a create-only lease and opens a Draft PR using
`gh pr create --draft`. An existing candidate branch is reusable only when its
commit has exactly the verified tree and base parent. A matching existing open
Draft PR is reported rather than duplicated. Closed PRs do not block a new
candidate; conflicting open PRs and unknown remote state stop publication.
The owner merges manually.

## Local checks

From the repository root, without Portage, credentials or network access:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

Run only the discovery or publication tests with `-p test_watch_release.py` or
`-p test_publish_release.py`, respectively. Tests exercise real temporary Git
repositories; GitHub requests and the pkgcore commands are mocked.
For a real read-only discovery, authenticate `gh` and run:

```bash
GITHUB_REPOSITORY=vovanbl411/noctalia-overlay python3 scripts/watch_release.py \
  --dry-run --result-json /tmp/noctalia-release.json
```

The hosted dry-run is available in Actions → Release watcher (or Release update
with an exact tag). A real candidate run and PR CI are separate validation gates.
See [recovery and owner acceptance](CI_AND_SECURITY.en.md) for retry and review.
