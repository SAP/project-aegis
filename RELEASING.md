# Releasing

Releases are cut by a repo **admin** via the **Build & Release** GitHub Actions workflow (`.github/workflows/release.yml`). It runs only from a `release/*` branch and publishes to PyPI.

## Release calendar

Aegis ships monthly on the **2nd Monday of the month** (`R` = release day). Features freeze one week before, so every release gets a full week of stabilisation.

| Milestone | When | What |
|---|---|---|
| **Feature Freeze** | R-7 (1st Mon) | Cut `release/X.Y.Z` from `main`; only blocker fixes from here. |
| **Stabilise** | R-7 to R-3 | Smoke tests, vulnerability and licence scans, fix blockers on the release branch. |
| **Code Freeze** | R-3 (Fri) | Freeze the release branch — every gate checked, only blocker fixes from here. |
| **Release day + go/no-go** | R (2nd Mon) | Make the go/no-go call (recorded in the release issue); if go, tag, publish to PyPI and GitHub Releases, verify install, announce. |
| **Monitor** | R+1 to R+5 | Watch for regressions, hotfix if needed, retro. |

If `R` falls on a Singapore public holiday, release day moves to the next working day; the other milestones keep their dates.

Each release is tracked in a public issue (labelled `release`, opened from the **Release tracking / go-no-go** template and linked to the version's Milestone): the stabilisation checklist lives there and the go/no-go call is recorded as a comment. Exception: an embargoed security blocker is logged as "pending security fix" without details until it ships.

### Slipping a release

Sometimes a release has to move to the next cycle — a no-go at the gate, or a deliberate scope call. When that happens:

- The release manager and PM make the call (at go/no-go, or earlier once it's clear the scope won't land) and announce the new target: the next cycle's 2nd Monday.
- If `release/X.Y.Z` was already cut, keep it — continue only blocker fixes and ship it on the new date. Don't re-cut unless the scope materially changed.
- Leave the `CHANGELOG.md` entries under `## [Unreleased]`; only move them into a dated `## [X.Y.Z]` section on the day you actually cut, so the date reflects the real release.
- The version number doesn't change because the date did — a slipped MINOR ships as the same MINOR.

## Versioning and branching policy

Aegis follows [Semantic Versioning](https://semver.org/) (`MAJOR.MINOR.PATCH`); a normal monthly release bumps **MINOR**.

| Change | Bump | Example |
|---|---|---|
| Monthly release with new features | MINOR | `1.1.0` → `1.2.0` |
| Monthly release with fixes only | PATCH | `1.2.0` → `1.2.1` |
| Hotfix or security fix between releases | PATCH | `1.2.1` → `1.2.2` |
| Breaking change to the validator API or public interfaces | MAJOR | `1.x` → `2.0.0` |

- **Branches:** `main` is always the next release. Every release, patch releases included, gets its own branch named after the exact version it ships, `release/X.Y.Z` (e.g. `release/1.2.0`).
  - **Monthly release:** at Feature Freeze the release manager cuts `release/X.Y.0` from `main`. After the cut, new features keep merging to `main` for the next cycle; only release-blocking fixes go to the release branch — merged to `main` first, then cherry-picked.
  - **Hotfix or backport:** cut `release/X.Y.(Z+1)` from the tag of the release it fixes (e.g. `git switch -c release/1.2.1 v1.2.0`), not from `main`, so it carries nothing but the fix. The fix still lands on `main` first and is cherry-picked. For a fix to **v1.0.0 or v1.1.0**, first [backport the release workflow](#hotfixes-for-v100-and-v110).
- **Tags:** `vX.Y.Z` for releases.
- **Breaking changes:** must be deprecated (with a warning and a migration note) for at least one MINOR release before removal.
- **Supported versions:** the latest MINOR release. Security fixes are backported to the previous MINOR when the PM and Tech Lead agree it is needed.

## Cutting a release

A release has three parts. Only the middle one is automated:

1. **Prepare** (human, through a PR): set the version and date the changelog on the release branch.
2. **Release** (the workflow): check, build, tag, publish to PyPI, publish the GitHub Release, deploy docs.
3. **Sync back** (human, through a PR): bring the release branch back into `main`.

The workflow never commits or pushes to a branch; the only thing it adds to the repository is the `vX.Y.Z` tag. Every change to a branch goes through a pull request, so it is reviewed and passes the required checks. Going through a PR does **not** sign anything for you, though: see [Signed commits](#signed-commits).

### Signed commits

`main` and the release branches accept only commits GitHub shows as **Verified**, and `main` accepts only merge commits. The merge commit GitHub creates when you press the merge button is signed by GitHub, but **every commit inside the PR lands on the branch too**, and GitHub does not sign those. Each one must already be signed when it is pushed, or the PR cannot be merged.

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

The commands below also pass `-S` explicitly, so they sign even without step 3: `git commit -S`, `git merge -S`, `git cherry-pick -S -x`, `git rebase -S`. Rewriting commits (rebase, amend, cherry-pick) creates new commits, which need signing again.

Before merging any release PR, open its **Commits** tab and check that **every** commit shows **Verified**, including merge and conflict-resolution commits. That tab is what the branch rule checks. Locally, `git log --format='%h %G? %s' <base>..HEAD` shows `G` for a good signature (`N` means unsigned), provided git can verify your key.

### 1. Prepare the release

On release day, after the go call, on the release branch:

```bash
git fetch origin
git switch -c chore/prepare-X.Y.Z origin/release/X.Y.Z
uv version X.Y.Z        # sets pyproject.toml and updates uv.lock
```

Then edit `CHANGELOG.md`: move the `## [Unreleased]` entries into a new dated section `## [X.Y.Z] - YYYY-MM-DD`, and leave a fresh empty `## [Unreleased]` on top. The body of that section becomes the GitHub Release notes, so write it for users.

```bash
git commit -S -am "chore(release): prepare X.Y.Z"
git push -u origin chore/prepare-X.Y.Z
```

Open a PR into `release/X.Y.Z` and merge it once the checks pass and every commit shows Verified. Use [Conventional Commits](https://www.conventionalcommits.org/) titles for every commit on the PR, including edits made in the GitHub web editor (whose default title, e.g. `Update CHANGELOG.md`, fails the commit-message check).

Optional but recommended: before merging, do a [dry run](#dry-run) on the `chore/prepare-X.Y.Z` branch.

### 2. Run the workflow

**Actions → Build & Release → Run workflow**, then:

- **Branch:** `release/X.Y.Z` (a real release must run from a `release/*` branch).
- **Version:** `X.Y.Z`. It must equal the version in `pyproject.toml` on that branch; this guards against releasing the wrong branch or forgetting the prepare PR.
- **Dry run:** leave unchecked.

The jobs run in order of how reversible they are, so anything that can fail on permissions or repository rules fails before the one step that cannot be undone:

| Job | What it does | Can it be undone? |
|---|---|---|
| `preflight` | Admin check; [`release_preflight.py plan`](scripts/release_preflight.py) (version matches and is `X.Y.Z`, or `X.Y.ZaN`/`bN`/`rcN` for a prerelease; tag and PyPI state are consistent, changelog section present); builds the sdist and wheel; checks them by SHA-256 against any files PyPI already has for the version; `twine check`; installs the wheel in a clean venv and imports it | Read-only, nothing to undo |
| `stage` | Checks the files by SHA-256 against PyPI as it is right now; creates the `vX.Y.Z` tag on the dispatched commit and a **draft** GitHub Release with the files and notes attached | Yes: delete the draft and the tag |
| `publish` | Checks the files by SHA-256 against PyPI as it is right now (a retried job skips `preflight`); signs build provenance; uploads to PyPI (`pypi:sap-aegis` environment) | **No.** A version on PyPI is permanent; even a deleted version's number can never be reused |
| `release` | Waits until `pip install sap-aegis==X.Y.Z` works; re-attaches this run's files to the draft (they are exactly PyPI's); checks the draft's assets are exactly the files on PyPI; decides `latest`; publishes the draft | Safe to rerun |
| `docs` | Decides `latest`; deploys the versioned docs with `mike` | Safe to rerun |

The workflow releases exactly the commit it was dispatched on. If someone merges into the release branch during the run, that change is simply not part of this release.

**Same bytes everywhere.** Once PyPI holds a file, that file is the release. So every set of files is compared by SHA-256 with PyPI: the fresh build in `preflight`, the same files again in `stage` and `publish` against PyPI as it is at that moment, and the GitHub Release assets in `release` before the draft becomes public.

The repeated checks matter for retries. "Re-run failed jobs" skips a successful `preflight`, and another run may have uploaded part of the version since:

- The check in `stage` stops a retried run from replacing the draft assets of a run that has already uploaded.
- The check in `publish` stops `skip-existing` from keeping one run's wheel and adding another run's sdist, which would leave PyPI holding files from two builds.
- A draft can still be overwritten before anything is uploaded. So the run whose files reach PyPI puts them back on the draft in its `release` job, and only while it is still a draft.

**`latest`** is decided from the releases actually on PyPI (stable and not yanked), by the `release` and `docs` jobs, right before they use it. A backport patch therefore doesn't take the `latest` alias or GitHub's latest badge from a newer release. Retrying a job later can't move `latest` back past a release that shipped in the meantime, or promote a release that has been yanked since. A tag that was never published can't affect it either.

### 3. Sync the release back to `main`

After the release, `main` still has the old version and the changelog entries under `## [Unreleased]`. Bring the release branch back with a sync branch, so conflicts are resolved there and not on the protected branches:

```bash
git fetch origin
git switch -c chore/sync-X.Y.Z origin/release/X.Y.Z
git merge -S origin/main
# On conflicts (usually only CHANGELOG.md): resolve, `git add`, then finish with
# `git commit -S`. `git merge --continue` would not pass -S.
git log --format='%h %G? %s' origin/main..HEAD   # every line should show G
git push -u origin chore/sync-X.Y.Z
```

Resolve a `CHANGELOG.md` conflict by keeping `main`'s new `## [Unreleased]` entries above the released `## [X.Y.Z]` section. Open a PR titled `chore(release): sync X.Y.Z to main` into `main` and merge it with **Create a merge commit**. This keeps the `vX.Y.Z` tag in `main`'s history, so `git describe` on `main` sees the release.

When syncing a **backport** (e.g. 1.1.1 while `main` is already past 1.2.0), the version in `pyproject.toml` and `uv.lock` conflicts too. Keep `main`'s version; `main` only gains the backport's changelog section, placed in version order.

The merge works only if **every** commit the PR brings to `main` is signed: your sync merge commit, the prepare-PR commits, the GitHub merge commits on the release branch, and the cherry-picked fixes. Check the PR's **Commits** tab before merging. A cherry-pick made without `-S` (and without `commit.gpgsign`) is unsigned, and blocks the sync until it is replaced. This merge-based sync only works when every commit the release branch adds is verified. For branches cut from `v1.1.0`, which carry an unsigned commit, see [Syncing a v1.1.x hotfix](#syncing-a-v11x-hotfix-back-to-main).

Fixes cherry-picked to the release branch are already on `main`, so they normally merge cleanly.

### Dry run

Run the workflow with **Dry run** checked to run `preflight` alone: every check, the build and the smoke test. Nothing is tagged or published, and the PyPI environment is never entered. The run summary shows the release plan (version, tag, prerelease, and whether it would be `latest` if published now) and the exact release notes, and the built files are attached to the run as the `release` artifact.

A dry run is allowed on any branch, so you can check a `chore/prepare-X.Y.Z` branch before merging it. It still needs the admin role.

### Recovering from a failed run

Prefer **Re-run failed jobs**: finished jobs are not repeated and later jobs reuse the files `preflight` built. Every job is idempotent: an existing tag on the same commit, an existing draft release, or files already on PyPI (`skip-existing`) all count as done.

If re-running isn't possible, for example after the run's artifacts have expired (90 days by default), **dispatch again** on the same branch and version. `preflight` sees the tag on the same commit, treats the run as a rerun, rebuilds, and checks the rebuild byte for byte against whatever PyPI already has. If anything differs, it stops before touching the tag, the draft or PyPI. The usual cause is a newer `hatchling`, which writes its own version into the wheel. In that case, ask a maintainer to download PyPI's own files and attach them to the release by hand.

| Failed job | State | What to do |
|---|---|---|
| `preflight` | Nothing changed | Fix the cause (the error says what), then dispatch again |
| `stage` | Maybe a tag and/or a draft release | Fix the cause and re-run failed jobs, or abandon (below) |
| `publish`, before the upload | Tag and draft exist; nothing on PyPI | Fix the cause (e.g. the PyPI trusted publisher) and re-run failed jobs, or abandon |
| `release` or `docs` | **Published on PyPI** | Re-run failed jobs. Never abandon: the version is permanent |

**Abandoning a release** is only possible while the version is not on PyPI: delete the draft release and the `vX.Y.Z` tag (`git push origin :refs/tags/vX.Y.Z`), fix the branch through a PR, and dispatch again. If a broken version did reach PyPI, yank it on PyPI and release `X.Y.(Z+1)`.

If a tag ruleset restricts deleting `v*` tags (**Settings → Rules → Rulesets**, target *Tag*), the tag can't be deleted, so an abandoned version can't be reused even though it never reached PyPI. Delete the draft release, prepare `X.Y.(Z+1)` on a new `release/X.Y.(Z+1)` branch instead, and note the skipped version in the release issue. Tagging before publishing is still the right order: with protected tags, a stray tag only costs a version number, while a release on PyPI without its tag is the failure the v1.0.0 run hit.

`preflight` refuses to release when the `vX.Y.Z` tag points to a different commit (a released version cannot be re-cut), or when PyPI already has the version without a tag (it was published outside the workflow).

### Hotfixes for v1.0.0 and v1.1.0

GitHub runs the workflow file **from the branch you dispatch on**, not from `main`. The `v1.0.0` and `v1.1.0` tags carry the old workflow, which commits an unsigned version bump and publishes before pushing. A `release/1.1.1` branch cut from `v1.1.0` would run that old workflow. Merging the new one into `main` doesn't change this.

So before preparing a hotfix on such a branch, backport the release tooling through a signed PR:

```bash
git fetch origin
git switch -c release/1.1.1 v1.1.0
git push -u origin release/1.1.1
git switch -c ci/backport-release-tooling-1.1.1
git restore --source origin/main -- .github/workflows/release.yml scripts/release_preflight.py tests/scripts
```

Nothing else needs to change; the script uses only the standard library. Then:

```bash
git add -A && git commit -S -m "ci(release): backport the release workflow to 1.1.1"
git push -u origin ci/backport-release-tooling-1.1.1
```

Open a PR into `release/1.1.1` and merge it. Then prepare and release as usual.

**Check before releasing:** in **Run workflow** with `release/1.1.1` selected, the form must show a **Dry run** checkbox and no **Version bump** option. If you see **Version bump**, the branch still has the old workflow; don't run it. Do a dry run on the prepare branch first.

Tags from the next release on carry the new workflow, so this is only needed for v1.0.0 and v1.1.0.

#### Syncing a v1.1.x hotfix back to `main`

A branch cut from `v1.1.0` contains that release's unsigned version-bump commit (`863bd95`), which is not on `main`. Step 3's merge would bring it into `main`, so the sync is blocked no matter how carefully the later commits are signed. Instead, create the sync branch from `main` and bring over only what `main` lacks, as new signed commits. Normally that's just the changelog section: the fix already landed on `main` first, the backported release tooling came from `main`, and `main` keeps its own version.

```bash
git fetch origin
git switch -c chore/sync-1.1.1 origin/main
git show origin/release/1.1.1:CHANGELOG.md   # copy its "## [1.1.1]" section into CHANGELOG.md
git commit -S -am "chore(release): sync 1.1.1 to main"
git push -u origin chore/sync-1.1.1
```

Open a PR into `main` and merge it. The `v1.1.1` tag stays on the release branch, outside `main`'s history, as `v1.1.0` already does. This doesn't affect the release or its provenance. Branches cut from `v1.0.0` don't need this, because that tag's commits are already on `main`.

## Verifying release provenance

Every release carries signed build provenance, so anyone can confirm a wheel or sdist was built by this repo's release workflow and not swapped or tampered with. Two attestations are produced for the same `dist/*` files:

- **GitHub attestation** — the `Attest build provenance` step in `.github/workflows/release.yml` signs the artifacts via Sigstore and records the attestation in this repo's attestation store.
- **PyPI attestation (PEP 740)** — `gh-action-pypi-publish` emits one to PyPI for the same files.

Verify a downloaded artifact against the GitHub attestation:

```bash
gh attestation verify sap_aegis-X.Y.Z-py3-none-any.whl \
  --repo SAP/project-aegis \
  --signer-workflow SAP/project-aegis/.github/workflows/release.yml
```

`--repo` alone only asserts that *some* workflow in this repository signed the artifact; any other workflow that gained `attestations: write` could satisfy it. `--signer-workflow` requires the signature to come from `release.yml` specifically — the workflow gated by the admin-role and `pypi:sap-aegis` environment checks — so an artifact signed by any other path fails verification.

To pin to the exact release branch as well, add `--source-ref refs/heads/release/X.Y.Z` (the release branch the workflow ran on). It is optional because the branch differs per release and `--signer-workflow` already establishes provenance.

Verification matches the file's hash, so the same command works whether the file came from the GitHub Release or from PyPI.

The attestation records the commit the workflow was dispatched on, which is also the commit the `vX.Y.Z` tag points to: the workflow builds, tags and attests that one commit and makes no commits of its own.

**Releases up to and including v1.1.0** were made by an earlier workflow that created a version-bump commit during the run. For those, the attested commit is the **parent** of the tagged commit. This is expected and not a sign of tampering.
