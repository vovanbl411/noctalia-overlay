# How a Noctalia release becomes a Draft PR

[Русская версия](AUTOMATION.md) · [CI, security and recovery](CI_AND_SECURITY.en.md)

## Workflows

| Workflow | Trigger | Responsibility |
| --- | --- | --- |
| [`ci.yml`](../.github/workflows/ci.yml) | Push to `main`, PR targeting `main` | Offline automation unit tests. |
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
| [`release_handoff.py`](../scripts/release_handoff.py) | Small shared helpers for Git, Manifest, hashes and artifact admission. |
| [`publish_release.py`](../scripts/publish_release.py) | Verify the successful Prepare and replay its candidate, then use Git and `gh` to publish. |

## Discover and prepare

Watcher reads GitHub's latest stable release, validates the tag format and resolves
it to a full commit SHA (and the annotated tag object's SHA, if applicable).
It compares the version with the accepted overlay and checks for existing PRs.
Prepare verifies the exact tag again, compares `VERSION` at the resolved commit,
and compares `PACKAGING.md`, `meson.build` and `meson_options.txt` by Git blob SHA
against the currently packaged tag. GitHub's tag verification status is recorded;
this is not an independent local OpenPGP signature verification. Lightweight tags
and consistently reported unverified annotated tags remain permitted.

Prepare uses `git archive` to copy the clean base without `.git`. In that temporary
workspace it copies the current ebuild to the new version, removes the oldest
stable ebuild and updates both README version tables. The current ebuild remains
unchanged as the fallback. The canonical archive from the ebuild's `SRC_URI` is
downloaded over HTTPS and checked for gzip/tar integrity and the embedded commit ID.
Its size, BLAKE2B and SHA512 are recorded. On Ubuntu 26.04, Prepare uses a
Python venv with pkgcore, pkgdev and pkgcheck. `pmaint sync --import-masters .`
synchronizes the parent repositories, and `pkgdev manifest` generates Manifest
using the verified distfile; `pkgcheck scan --exit` must pass. Manifest is checked
against those bytes and the original fallback entry. No other workspace file may
change during validation. The distfile is checked again after the tools run. A
failure prevents artifact upload and publication.

## Handoff and publication

The artifact contains exactly two files: `Manifest` and `release.json`.
The latter records the base SHA, run and original Prepare attempt, release identity,
source evidence and SHA256 hashes of the four changed files. There is no executable
payload. The other files are deterministically regenerated in Publish from the
trusted checkout, not transferred as executable or editable package content.

GitHub Actions passes the upload ID and SHA256 digest to Publish. Publish verifies
that the original Prepare completed successfully and that the artifact belongs to
that run, attempt and base. It reads the ZIP without extracting paths, verifies
its digest and exact regular-file set, checks the upstream tag, regenerates the
rotation, checks Manifest and compares the resulting hashes. Only the two README
modifications, Manifest modification, new ebuild and old ebuild removal are staged.

Publish checks `origin`, current remote `main`, existing branches and PRs. It
creates a missing branch with a create-only lease and opens a Draft PR using
`gh pr create --draft`. An existing candidate branch is reusable only when its
commit has exactly the verified tree and base parent. A matching existing open
Draft PR is reported rather than duplicated. Closed or conflicting PRs and
unknown remote state stop publication. The owner merges manually.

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
