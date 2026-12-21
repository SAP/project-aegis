# Releasing

This page explains how an Aegis release is planned, cut, published and synced back to `main`.

Releases are cut by a repo **admin** with the **Build & Release** GitHub Actions workflow (`.github/workflows/release.yml`). It runs only from the `release/X.Y.Z` branch of the version it releases, and publishes to PyPI.

## Release calendar

Aegis ships monthly on the **2nd Monday of the month** (`R` = release day). Features freeze one week before, so every release gets a full week of stabilisation.

| Milestone | When | What |
|---|---|---|
| **Feature Freeze** | R-7 (1st Mon) | Cut `release/X.Y.Z` from `main`; only blocker fixes from here. |
| **Stabilise** | R-7 to R-3 | Smoke tests, vulnerability and licence scans, fix blockers on the release branch. |
| **Code Freeze** | R-3 (Fri) | Freeze the release branch: every gate checked, only blocker fixes from here. |
| **Release day + go/no-go** | R (2nd Mon) | Make the go/no-go call (recorded in the release issue); if go, tag, publish to PyPI and GitHub Releases, verify install, announce. |
| **Monitor** | R+1 to R+5 | Watch for regressions, hotfix if needed, retro. |

If `R` falls on a Singapore public holiday, release day moves to the next working day; the other milestones keep their dates.

Each release is tracked in a public issue (labelled `release`, opened from the **Release tracking / go-no-go** template and linked to the version's Milestone): the stabilisation checklist lives there and the go/no-go call is recorded as a comment. Exception: an embargoed security blocker is logged as "pending security fix" without details until it ships.

### Slipping a release

Sometimes a release has to move to the next cycle, because of a no-go at the gate or a deliberate scope call. When that happens:

- The release manager and PM make the call (at go/no-go, or earlier once it's clear the scope won't land) and announce the new target: the next cycle's 2nd Monday.
- If `release/X.Y.Z` was already cut, keep it. Continue only blocker fixes and ship it on the new date. Don't re-cut unless the scope materially changed.
- Leave the `CHANGELOG.md` entries under `## [Unreleased]`; only move them into a dated `## [X.Y.Z]` section on the day you actually cut, so the date reflects the real release.
- The version number doesn't change because the date did: a slipped MINOR ships as the same MINOR.

## Versioning and branching policy

Aegis follows [Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`); a normal monthly release bumps **MINOR**.

| Change | Bump | Example |
|---|---|---|
| Monthly release with new features | MINOR | `1.1.0` → `1.2.0` |
| Monthly release with fixes only | PATCH | `1.2.0` → `1.2.1` |
| Hotfix or security fix between releases | PATCH | `1.2.1` → `1.2.2` |
| Breaking change to the validator API or public interfaces | MAJOR | `1.x` → `2.0.0` |

- **Branches:** `main` is always the next release. Every release, patch releases included, gets its own branch named after the exact version it ships, `release/X.Y.Z` (e.g. `release/1.2.0`). The workflow refuses to release a version from any other branch.
  - **Monthly release:** at Feature Freeze the release manager cuts `release/X.Y.0` from `main`. After the cut, new features keep merging to `main` for the next cycle. Only release-blocking fixes go to the release branch, and they are merged to `main` first, then cherry-picked.
  - **Hotfix or backport:** cut `release/X.Y.(Z+1)` from the tag of the release it fixes (e.g. `git switch -c release/1.2.1 v1.2.0`), not from `main`, so it carries nothing but the fix. The fix still lands on `main` first and is cherry-picked.
    - **One time only, until 1.1.1 has shipped:** `v1.0.0` and `v1.1.0` carry the old release workflow, which sets the version itself and pushes to the release branch after publishing to PyPI. A hotfix branch cut from either tag must take the current release tooling from `main` first, in its prepare PR: `git checkout origin/main -- .github/workflows/release.yml .github/workflows/codeql.yml scripts/release_preflight.py tests/scripts/`, then commit it signed. Hotfixes cut from `v1.1.1` or later already carry it.
- **Tags:** `vX.Y.Z` for releases.
- **Breaking changes:** must be deprecated (with a warning and a migration note) for at least one MINOR release before removal.
- **Supported versions:** the latest MINOR release. Security fixes are backported to the previous MINOR when the PM and Tech Lead agree it is needed.

## Cutting a release

A release has three parts. Only the middle one is automated:

1. **Prepare** (human, through a PR): set the version and date the changelog on the release branch.
2. **Release** (the workflow): check, build, tag, publish to PyPI, publish the GitHub Release, deploy docs.
3. **Sync back** (human, through a PR): bring the release branch back into `main`.

The workflow never commits to `main` or to a release branch, so their signed-commit and pull-request rules cannot block it; it only adds the `vX.Y.Z` tag. Every change to those branches goes through a reviewed pull request, which does **not** sign commits for you: see [Signed commits](#signed-commits).

The only branch the workflow writes to is `gh-pages`, where the `docs` job pushes the built docs with `mike`. Those commits are unsigned, which is accepted for `gh-pages`.

### Signed commits

`main` and the release branches accept only commits GitHub shows as **Verified**, and `main` accepts only merge commits. GitHub signs the merge commit it creates, but **every commit inside the PR lands on the branch too**, and those must already be signed when pushed, or the PR cannot be merged.

Set this up once (see GitHub's [commit signature verification](https://docs.github.com/en/authentication/managing-commit-signature-verification) docs):

1. Create a GPG or SSH signing key, and add it to your GitHub account **as a signing key**.
2. Make the email of your commits (`git config user.email`) a verified email on that account.
3. Tell git to sign everything, so a forgotten flag can't produce an unsigned commit:

   ```bash
   git config --global commit.gpgsign true
   git config --global tag.gpgsign true
   # SSH keys only:
   git config --global gpg.format ssh
   git config --global user.signingkey ~/.ssh/id_ed25519.pub
   ```

The commands below also pass `-S`, so they sign even without step 3: `git commit -S`, `git merge -S`, `git cherry-pick -S -x`, `git rebase -S`. Rewriting commits (rebase, amend, cherry-pick) creates new commits, which need signing again.

Before merging any release PR, check that **every** commit on its **Commits** tab shows **Verified**, including merge and conflict-resolution commits; that is what the branch rule checks. Locally, `git log --format='%h %G? %s' <base>..HEAD` shows `G` for a good signature and `N` for unsigned, provided git can verify your key.

### 1. Prepare the release

On release day, after the go call, on the release branch:

```bash
git fetch origin
git switch -c chore/prepare-X.Y.Z origin/release/X.Y.Z
uv version X.Y.Z        # sets pyproject.toml and updates uv.lock
```

Then edit `CHANGELOG.md`: move the `## [Unreleased]` entries into a new dated section `## [X.Y.Z] - YYYY-MM-DD`, and leave a fresh empty `## [Unreleased]` on top. That section becomes the GitHub Release notes, so write it for users.

```bash
git commit -S -am "chore(release): prepare X.Y.Z"
git push -u origin chore/prepare-X.Y.Z
```

Open a PR into `release/X.Y.Z` and merge it once the checks pass and every commit shows Verified. Every commit needs a [Conventional Commits](https://www.conventionalcommits.org/) title, including edits made in the GitHub web editor, whose default title (e.g. `Update CHANGELOG.md`) fails the commit-message check.

Optional but recommended: before merging, do a [dry run](#dry-run) on the `chore/prepare-X.Y.Z` branch.

### 2. Run the workflow

**Actions → Build & Release → Run workflow**, then:

- **Branch:** `release/X.Y.Z`. There is no version to type: the workflow reads it from `pyproject.toml`, and a real release fails unless the branch name matches it. This also catches a prepare PR that was not merged yet.
- **Dry run:** leave unchecked.

The jobs run from reversible to permanent, so a permission or repository-rule failure stops the run before the one step that cannot be undone:

| Job | What it does | Can it be undone? |
|---|---|---|
| `preflight` | Admin check; [`release_preflight.py plan`](scripts/release_preflight.py) (the version in `pyproject.toml` is `X.Y.Z`, or `X.Y.ZaN`/`bN`/`rcN` for a prerelease, and the branch is `release/<that version>`; the tag and PyPI are consistent with this commit; the changelog section exists; decides [`latest`](#files-on-pypi-are-the-release)); builds the sdist and wheel; `twine check`; installs the wheel in a clean venv and imports it | Read-only, nothing to undo |
| `stage` | Creates the `vX.Y.Z` tag on the dispatched commit and a **draft** GitHub Release with the notes (no files yet) | Yes: delete the draft and the tag |
| `publish` | Waits for a reviewer to [approve](#approving-the-upload); checks the tag still points at the dispatched commit; signs build provenance; uploads to PyPI, skipping files PyPI already has | **No.** A version on PyPI is permanent; even a deleted version's number can never be reused |
| `release` | Waits until `pip install sap-aegis==X.Y.Z` works; downloads the wheel and the sdist from PyPI and attaches them to the draft; publishes the draft | Safe to rerun |
| `docs` | Deploys the versioned docs with `mike` | Safe to rerun |

The workflow releases exactly the commit it was dispatched on. Anything merged into the release branch during the run is not part of this release.

#### Approving the upload

The `pypi:sap-aegis` environment requires a reviewer's approval, so the run pauses before `publish`. This is the last point where the release can be stopped at no cost:

1. The tag and the draft release exist by now. Open the draft under **Releases** and check the tag, the title and the notes.
2. On the run page, press **Review deployments** and approve to upload. Rejecting stops the run with nothing on PyPI; then [abandon the release](#recovering-from-a-failed-run) or re-run once the problem is fixed.

#### Files on PyPI are the release

PyPI never lets a file be replaced, so once it holds a file, that file is the release. The `release` job therefore attaches the files downloaded from PyPI, each checked against the SHA-256 PyPI lists, instead of the run's own build. Users get the same files from GitHub as from PyPI.

**`latest`** is decided once, by `preflight`, from the stable releases on PyPI that are not yanked, and both `release` and `docs` use that answer. A backport patch therefore doesn't take the `latest` alias or GitHub's latest badge from a newer release, and a tag that was never published can't affect it.

### 3. Sync the release back to `main`

After the release, `main` still has the old version and the changelog entries under `## [Unreleased]`. Bring the release branch back through a sync branch, so conflicts are resolved there and not on the protected branches:

```bash
git fetch origin
git switch -c chore/sync-X.Y.Z origin/release/X.Y.Z
git merge -S origin/main
# On conflicts (usually only CHANGELOG.md): resolve, `git add`, then finish with
# `git commit -S`. `git merge --continue` would not pass -S.
git log --format='%h %G? %s' origin/main..HEAD   # every line should show G
git push -u origin chore/sync-X.Y.Z
```

Resolve a `CHANGELOG.md` conflict by keeping `main`'s new `## [Unreleased]` entries above the released `## [X.Y.Z]` section. Open a PR titled `chore(release): sync X.Y.Z to main` into `main` and merge it with **Create a merge commit**, the only merge method `main` accepts.

When syncing a **backport** (e.g. 1.1.1 while `main` is already past 1.2.0), the version in `pyproject.toml` and `uv.lock` conflicts too. Keep `main`'s version; `main` only gains the backport's changelog section, placed in version order.

The merge works only if **every** commit the PR brings to `main` is signed: your sync merge commit, the prepare-PR commits, the GitHub merge commits on the release branch, and the cherry-picked fixes. A cherry-pick made without `-S` (and without `commit.gpgsign`) is unsigned and blocks the sync until it is replaced, so check the PR's **Commits** tab before merging.

Fixes cherry-picked to the release branch are already on `main`, so they normally merge cleanly.

### Dry run

Run the workflow with **Dry run** checked to run only `preflight`: every check, the build and the smoke test. Nothing is tagged or published, and the PyPI environment is never entered. The run summary shows the release plan (version, tag, prerelease, `latest`) and the exact release notes, and the built files are attached to the run as the `release` artifact.

A dry run is allowed on any branch, so you can check a `chore/prepare-X.Y.Z` branch before merging it. It still needs the admin role.

### Recovering from a failed run

Prefer **Re-run failed jobs**: finished jobs are not repeated, and later jobs reuse the files `preflight` built. Every job is idempotent: an existing tag on the same commit, an existing draft release, or files already on PyPI all count as done.

If re-running isn't possible, because GitHub allows re-runs only within 30 days of a run, or the run's artifacts expired (90 days by default), **dispatch again** on the same branch. This works only while the branch still points at the tagged commit, so merge nothing into a release branch after its release; later fixes go to a new `release/X.Y.(Z+1)` branch. `preflight` sees the tag on the same commit, treats the run as a rerun and rebuilds; `publish` uploads only what PyPI is missing, and `release` attaches PyPI's files as usual.

If the first run uploaded only part of the version, PyPI can end up holding a wheel and an sdist from two builds of the same commit. This is accepted: both are built from the same commit, possibly by different hatchling versions (it is not pinned), and each is attested by the run that built it.

| Failed job | State | What to do |
|---|---|---|
| `preflight` | Nothing changed | Fix the cause (the error says what), then dispatch again |
| `stage` | Maybe a tag and/or a draft release | Fix the cause and re-run failed jobs, or abandon (below) |
| `publish`, before the upload (or rejected at the approval) | Tag and draft exist; nothing on PyPI | Fix the cause (e.g. the PyPI trusted publisher) and re-run failed jobs, or abandon |
| `publish`, after part of the upload | **Part of the version on PyPI** | Re-run failed jobs. Never abandon: the version is permanent |
| `release` or `docs` | **Published on PyPI** | Re-run failed jobs, unless a newer version was released since; then dispatch again (below). Never abandon: the version is permanent |

A re-run reuses the `latest` answer from the run's own `preflight`. If a newer version was released after that run, re-running its `release` or `docs` job would move GitHub's latest badge and the `latest` docs alias back to this version. **Dispatch again** on the same branch instead: the new `preflight` decides `latest` from PyPI as it is now, and `publish` asks for approval again but uploads nothing.

**Abandoning a release** is only possible while the version is not on PyPI: delete the draft release and the `vX.Y.Z` tag (`git push origin :refs/tags/vX.Y.Z`), fix the branch through a PR, and dispatch again. If a broken version did reach PyPI, yank it on PyPI and release `X.Y.(Z+1)`.

If a tag ruleset restricts deleting `v*` tags (**Settings → Rules → Rulesets**, target *Tag*), an abandoned version's tag can't be deleted, so the version can't be reused even though it never reached PyPI. Delete the draft release, prepare `X.Y.(Z+1)` on a new `release/X.Y.(Z+1)` branch instead, and note the skipped version in the release issue. Tagging before publishing is still the right order: a stray tag costs only a version number, while a version on PyPI without its tag leaves the rest of the release to be finished by hand.

`preflight` refuses to release when the `vX.Y.Z` tag points to a different commit (a released version cannot be re-cut), when PyPI already has the version without a tag (it was published outside the workflow), or when a real release runs on a branch other than `release/X.Y.Z`.

## Verifying release provenance

Every release carries signed build provenance, so anyone can confirm that a wheel or sdist was built by this repo's release workflow and not swapped or tampered with. Two attestations are produced for the same `dist/*` files:

- **GitHub attestation:** the `Attest build provenance` step in `.github/workflows/release.yml` signs the files via Sigstore and records the attestation in this repo's attestation store.
- **PyPI attestation (PEP 740):** `gh-action-pypi-publish` emits one to PyPI for the same files.

Verify a downloaded file against the GitHub attestation:

```bash
gh attestation verify sap_aegis-X.Y.Z-py3-none-any.whl \
  --repo SAP/project-aegis \
  --signer-workflow SAP/project-aegis/.github/workflows/release.yml
```

`--repo` alone only asserts that *some* workflow in this repository signed the file, and any workflow given `attestations: write` could satisfy it. `--signer-workflow` requires the signature to come from `release.yml`, the workflow gated by the admin-role check and the `pypi:sap-aegis` environment, so a file signed any other way fails verification.

To also pin the release branch, add `--source-ref refs/heads/release/X.Y.Z`. It is optional, because the branch differs per release and `--signer-workflow` already establishes provenance.

Verification matches the file's hash, so the same command works for a file from the GitHub Release or from PyPI.

The attestation records the commit the workflow was dispatched on, which is also the commit the `vX.Y.Z` tag points to: the workflow builds, tags and attests that one commit, and makes no commits of its own.
