# CI, security and recovery

[Русская версия](CI_AND_SECURITY.md) · [Automation](AUTOMATION.en.md)

## Checks and evidence

CI runs offline unit tests on PRs to `main` and pushes to `main`. The required
check remains `Python unit tests`. Watcher and Prepare do not repeat unit tests.
Prepare must pass source identity and archive validation, rotation, pkgdev
Manifest generation, pkgcheck and comparison with the checked candidate.
Successful Prepare and artifact identity are verified by Publish. These checks
do not establish dependency resolution, source build, installation or runtime
compatibility. Those remain separate owner acceptance checks. A dry-run only
checks release identity and describes the plan; it is not a tested candidate.

## Permissions and publication conditions

Discover and Prepare have read-only repository permissions. The temporary
candidate workspace has no Git metadata or credentials. Package tools run directly
on the runner without the GitHub token in their environment; they do not have
container isolation. The distfile is checked again after validation. Publish has
`actions: read`, `contents: write` and `pull-requests: write`. Actions are pinned
by commit SHA, and checkout does not persist credentials. The built-in token is used through
`gh` and a temporary Git authentication environment, not written to Git config.

Publication accepts the exact repository, `refs/heads/main`, either of the two
release workflow refs on `main`, schedule/manual events and successful Prepare
only. The caller grants the local reusable workflow sufficient permissions;
its Prepare job reduces them. A dry-run never publishes. Both configured and
effective fetch/push URLs must identify the single target HTTPS repository;
with and without `.git` are equivalent. No foreign destinations or rewriting
to a different repository are accepted.

### Artifact admission

Publish verifies the upload ID, digest, run and original Prepare attempt with
GitHub's Actions API, and checks the raw ZIP hash and exact regular-file set.
It does not execute or extract the artifact. The deterministic rotation is
replayed from trusted base code, and Manifest and all four file hashes must
match evidence. The staged diff and file modes must match the package policy.

### Allowed writes

Only the deterministic candidate branch and a Draft PR against `main` may be
created. Before remote writes, verify the current `main` SHA, PR history and
candidate branch. A create-only lease prevents overwriting a concurrent branch.
Check the remote base and candidate head again before opening the PR. An existing
branch may be reused without modification only if its tree and sole parent match
the checked candidate. An existing matching open Draft PR is not duplicated.
No automatic merge, overwrite or deletion is permitted.

## Troubleshooting and recovery

- Discover failed: inspect the error and rerun Watcher.
- Prepare failed: resolve the source or Gentoo error and rerun Prepare or Update.
  No valid artifact means no Publish.
- Publish failed after successful Prepare: use GitHub's **Re-run failed jobs**
  or rerun the Publish job in the same run. Successful-job outputs are retained
  by GitHub; Publish verifies the original attempt, not the new attempt number.
  The artifact must still be available and `main` and the upstream tag unchanged.
- Branch created but PR failed: the retry verifies the remote commit tree and
  parent and can create the missing PR without another push. The log shows
  confirmed branch creation/reuse and the PR/branch readback on failure.
- Changed base or upstream tag: use a new Update run with the current base.
- Closed/conflicting PR, nonmatching branch, expired artifact or inconclusive
  readback: stop, inspect the remote state and resolve it manually. Never delete
  or overwrite an unknown branch. If abandoning a candidate, remove only a
  confirmed orphan you own, and consider its prior PR history.

The GitHub runner's actual permissions, artifact handoff and failed-job retry
must be validated on the deployed implementation. They are not established by
local mocked GitHub/pkgcore tests alone. GitHub documents retained job outputs in
[Re-running workflows and jobs](https://docs.github.com/en/actions/how-tos/manage-workflow-runs/re-run-workflows-and-jobs).

## Owner acceptance

1. Check exact PR head, target `main`, parent and ebuild, Manifest and README diff.
   Review upstream release notes, provenance, signing status, packaging and dependencies.
2. Open the original Prepare attempt from the PR. Verify successful preparation,
   exact base and evidence. Confirm `Python unit tests` on the exact PR head.
   PRs created using `GITHUB_TOKEN` may require owner approval of the CI run;
   if CI is absent, do not bypass the required check.
3. On Gentoo, verify the candidate checkout and exact PR head. Use
   `doas emerge -pv gui-apps/noctalia` to preview resolver selection. Record
   version, overlay, head, profile, architecture, USE and installation method.
4. Install the exact candidate. Record source build separately from binary
   package installation. Test panel, notifications, network, audio and lock screen
   in a normal Niri session. Merge manually after applicable checks pass.

## Expected GitHub settings

These are the intended settings. The owner confirms effective settings
and inherited restrictions.

**Rulesets** under `Settings → Rules → Rulesets`.

```text
Ruleset: Protect main
Enforcement: Active
Target: Default branch
Bypass list: empty

Restrict deletions: ON
Restrict updates: OFF
Block force pushes: ON

Require pull request before merging: ON
Required approvals: 0
Require conversation resolution: ON

Require status checks: ON
Required check: Python unit tests
Require branches to be up to date: ON

Require signed commits: OFF for now
Require linear history: OFF
Merge queue: OFF
```

This personal repository sets the number of required approvals to zero in
the intended configuration. Protection comes from the PR, required CI and
the owner's manual decision. `Restrict updates`
with an empty bypass list can block ordinary PR merges.

**Actions** under `Settings → Actions → General`.

```text
Actions permissions:
Allow vovanbl411, and select non-vovanbl411, actions and reusable workflows

Allowed external actions:
actions/checkout@*
actions/upload-artifact@*
actions/download-artifact@*

Require actions to be pinned to a full-length commit SHA: ON
Default workflow permissions: Read repository contents and packages permissions
Allow GitHub Actions to create and approve pull requests: ON
Require approval for all external contributors: ON
Artifact and log retention: about 30 days
```

The allowlist and SHA pinning are separate controls. The workflow pins
Actions to full SHAs. [Dependabot](../.github/dependabot.yml) updates
only GitHub Actions, with review, CI and manual merge for its PRs.
Publication uses the built-in `GITHUB_TOKEN`. The repository keeps no
PATs or SSH private keys.

When verifying effective settings, check organization and repository
rulesets, legacy branch protection, extra checks, bypass and merge
rights, the allowlist, pinning, token permissions, retention, Draft PR
creation and the separate CI-run approval. On an authorized candidate,
confirm the required check appears on the head and merge is blocked
while it is missing or failing. Check Secret Scanning and Push Protection
in GitHub as well. Enabling them is recommended.

## Historical observations

- **Run `45663950280`.** In the [scheduled run](https://github.com/vovanbl411/noctalia-overlay/actions/runs/45663950280)
  at `cee4a4fb99cf08a39df1d8aa6613d8a8cf397b2c`, Prepare succeeded.
  The jobs API showed `SKIPPED` for Publish and for
  `Create sanitized overlay workspace`, `Prepare the release rotation`,
  `Generate Manifest and run pkgcheck`, `Create release handoff`,
  `Upload release handoff` and `Mark release handoff ready`. This evidence
  applies to that run and its skipped steps. It does not establish a
  full hosted candidate run on the reviewed implementation.
- **`main` protection on 2026-11-25 UTC.** The public [Protect main ruleset](https://github.com/vovanbl411/noctalia-overlay/rules/23505842)
  and [branch rules](https://api.github.com/repos/vovanbl411/noctalia-overlay/rules/branches/main)
  showed an active ruleset requiring a PR, resolved conversations, an
  up-to-date base and `Python unit tests` (integration `15368`). It
  blocked deletions and force pushes and required zero approvals. Bypass
  rights and legacy protection remained unconfirmed.
- **Notifications on one workstation.** Noctalia 5.2.1 served
  `org.freedesktop.Notifications`, including Thunderbird notifications.
  On 2026-10-07 the [Gentoo virtual/notification-daemon-0 ebuild](https://github.com/gentoo/gentoo/blob/master/virtual/notification-daemon/notification-daemon-0.ebuild)
  still did not list Noctalia. In that setup, `x11-libs/libnotify` with
  `PDEPEND="virtual/notification-daemon"` could select an X11 daemon
  with `gtk+[X]`, `cairo[X]` and `libXcursor`. The workstation kept
  `x11-libs/libnotify` in world explicitly. Gentoo's Thunderbird ebuild
  offered it through `optfeature "desktop notifications"` without a
  mandatory `RDEPEND`. There was no custom Thunderbird ebuild for it.
  [Original record](https://github.com/vovanbl411/noctalia-overlay/blob/14b374edae214d15876f27c60b246d48f193a57c/README.en.md#L91-L129)
