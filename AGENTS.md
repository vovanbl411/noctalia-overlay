# Repository Guidelines

## Sources of truth and scope

- `main` is the accepted package state. Read ebuilds, `Manifest`, `metadata/`
  and `profiles/` for packaging facts. Check the [release workflow](.github/workflows/release-watcher.yml)
  and [release update](.github/workflows/release-update.yml) for automation behavior.
  Unit tests live in `tests/` and run in CI only.
- Follow [Gentoo Overlay Standard v0.6](https://github.com/vovanbl411/gentoo-overlay-standard/blob/6873ecfe3765c95a1d258d8f0f32f8048b2b50b2/STANDARD.md).
  Its [README](https://github.com/vovanbl411/gentoo-overlay-standard/blob/6873ecfe3765c95a1d258d8f0f32f8048b2b50b2/README.md) designates [Noctalia at `f70ee0614902`](https://github.com/vovanbl411/noctalia-overlay/tree/f70ee0614902ae309454f21aa82da08701e1a3fc)
  as the release automation reference. Later revisions require separate owner approval.
- Keep exactly two stable `noctalia-X.Y.Z.ebuild` files in
  `gui-apps/noctalia/`, with `EAPI=8` and `~amd64`. Do not add `9999`.
  In an ordinary release update, copy the current ebuild to the new version,
  keep the previous current ebuild as fallback, retire the old fallback,
  regenerate the Manifest and update both generated README blocks.
- The manually maintained `virtual/notification-daemon` stays outside this
  rotation. Preserve its upstream EAPI, KEYWORDS and provider semantics.
  It has no `SRC_URI` and needs no Manifest with `thin-manifests = true`.
- Get explicit owner approval for changes outside routine rotation, including
  the virtual, packaging policy (sources, dependencies, USE, keywords and
  retention), automation, required checks and GitHub settings.

## Automation modules

- [overlay_policy.py](scripts/overlay_policy.py) reads state and verifies packaging policy.
- [watch_release.py](scripts/watch_release.py) discovers releases with read-only `gh api`.
- [prepare_release.py](scripts/prepare_release.py) verifies sources, rotates files and runs pkgcore validation.
- [release_handoff.py](scripts/release_handoff.py) handles Git, Manifest integrity and artifact admission.
- [publish_release.py](scripts/publish_release.py) applies the verified candidate patch and publishes with Git and `gh`.

Prefer existing `gh`, Git and Gentoo commands over custom implementations.
Keep scripts local, simple and testable; workflows orchestrate them. Do not
repeat unit tests in Watcher or Prepare. In ebuilds, use tabs in functions and keep
dependency blocks and metadata readable.

## Verification and acceptance

- After automation changes, run `python3 -m unittest discover -s tests`
  offline from the repository root with Python 3 and Git on `PATH`. Add
  focused `test_<behavior>` methods for changed behavior.
- For ebuild or Manifest changes, regenerate or refresh the candidate Manifest
  from the downloaded upstream archive, run `pkgcheck scan` and
  preview resolution with `doas emerge -pv gui-apps/noctalia`. For virtual
  changes, use `pkgcheck scan` and `emerge -pv virtual/notification-daemon`.
  That validation stops at the install plan.
- Keep tokens and local Portage configuration out of Git. Discover uses
  the built-in read token. Only trusted Publish writes to GitHub. It may create an absent candidate ref and a Draft PR against `main`. A retry
  can reuse an existing exact candidate branch without changing it. Conflicts
  stop publication. The owner handles unresolved recovery and merge.
- Follow the [owner acceptance checklist](docs/CI_AND_SECURITY.en.md#owner-acceptance)
  for evidence on the exact PR head, the required CI check, resolver and installed
  Niri session checks. Use the [automation walkthrough](docs/AUTOMATION.en.md)
  to trace the workflow and the [user guide](README.en.md) for overlay use.
- Use short `<type>: <summary>` commit subjects and keep changes narrow.
  PR descriptions identify the package version or automation behavior,
  link relevant upstream work and record checks. Include screenshots for
  visual changes where useful.
