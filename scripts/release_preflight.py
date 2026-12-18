#!/usr/bin/env python3
"""Release checks for the Build & Release workflow (``.github/workflows/release.yml``).

Every decision the workflow makes about a release is made here, as a pure function
with unit tests, so the workflow itself only moves files around. Three subcommands,
each run by the job that needs the answer at that moment:

``plan`` (preflight job, before anything is built)
    Is this commit in a state that may be released as the requested version?

    1. The requested version equals ``[project].version`` in ``pyproject.toml`` (the
       prepare-release PR was merged on this branch) and is a release version:
       ``X.Y.Z``, or ``X.Y.Z{a|b|rc}N`` for a prerelease (see ``Version``).
    2. The tag and PyPI agree with this commit. A tag on a different commit means the
       version was already cut; files on PyPI without a tag mean someone published
       outside the workflow. A tag on *this* commit is a rerun and is allowed.
    3. ``CHANGELOG.md`` has a non-empty ``## [<version>]`` section; its body becomes
       the GitHub Release notes.

``verify-dist`` (preflight after the build; publish job right before uploading;
release job before going public)
    Do these files match what PyPI already has for the version, byte for byte?
    PyPI is permanent, so once it holds a file, that file is the release. After a
    partial upload or a fresh dispatch, a rebuild must reproduce it exactly, or the
    GitHub Release would ship different bytes under the same name. With
    ``--complete`` the sets must also be equal (nothing missing on either side).

``latest`` (release and docs jobs, right before they use it)
    Should this version be marked latest? Decided from the releases actually on PyPI
    at that moment (stable, not yanked), never from tags: a tag can exist for a
    release that was abandoned before publishing, and a retried job can run after a
    newer release has shipped. Computing it at use time keeps ``latest`` from moving
    backwards, and a version that has been yanked since is never promoted again.

PyPI is read through the JSON form of the Simple API (PEP 691), which lists every
file with its SHA-256 and yanked status. Results go to ``$GITHUB_OUTPUT`` as
``key=value`` lines (stdout when unset); errors are ``::error::`` annotations and a
non-zero exit.

Standard library only (Python 3.11+), so the workflow can run it without installing
anything.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.request
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SIMPLE_INDEX_URL = "https://pypi.org/simple/{package}/"
SIMPLE_JSON = "application/vnd.pypi.simple.v1+json"
CHANGELOG_SECTION_PREFIX = "## ["

# X.Y.Z with an optional aN / bN / rcN prerelease suffix; no leading zeros.
VERSION_PATTERN = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:(a|b|rc)(0|[1-9]\d*))?")
PRERELEASE_LABELS = ("a", "b", "rc")
FINAL = len(PRERELEASE_LABELS)  # a final release sorts after all of its prereleases


class ReleaseError(Exception):
    """A release precondition is not met. The message tells the operator how to fix it."""


@dataclass(frozen=True, order=True)
class Version:
    """A release version: ``X.Y.Z``, or a prerelease ``X.Y.Z{a|b|rc}N``.

    Deliberately narrower than PEP 440. These are the only forms RELEASING.md uses
    (SemVer, plus PyPI-style prereleases), so anything else (``1.2``, ``1.2.0-rc1``,
    ``1.2.0.post1``, ``1.2.0+local``, ``01.2.0``) is rejected, not normalised. Within
    this subset the order matches PEP 440 (fields compare in order, so
    ``a < b < rc < final``), and ``str()`` is the canonical form PyPI uses, which is
    also the tag name.
    """

    major: int
    minor: int
    patch: int
    pre_rank: int = FINAL
    pre_number: int = 0

    @classmethod
    def from_string(cls, text: str) -> Version | None:
        """Parse ``text``, or return ``None`` if it is not a release version."""
        match = VERSION_PATTERN.fullmatch(text)
        if match is None:
            return None
        major, minor, patch, label, number = match.groups()
        if label is None:
            return cls(int(major), int(minor), int(patch))
        return cls(int(major), int(minor), int(patch), PRERELEASE_LABELS.index(label), int(number))

    @property
    def is_prerelease(self) -> bool:
        return self.pre_rank != FINAL

    def __str__(self) -> str:
        text = f"{self.major}.{self.minor}.{self.patch}"
        if self.is_prerelease:
            text += f"{PRERELEASE_LABELS[self.pre_rank]}{self.pre_number}"
        return text


@dataclass(frozen=True)
class DistFile:
    """One file listed on the package index."""

    filename: str
    version: Version
    sha256: str
    yanked: bool


@dataclass(frozen=True)
class ReleasePlan:
    """What later jobs need to know about the release being cut."""

    package: str
    version: Version
    prerelease: bool
    rerun: bool
    notes: str

    @property
    def tag(self) -> str:
        return f"v{self.version}"

    def outputs(self) -> dict[str, str]:
        """Step outputs, as strings GitHub Actions expressions can compare."""
        return {
            "package": self.package,
            "version": str(self.version),
            "tag": self.tag,
            "prerelease": _flag(self.prerelease),
            "rerun": _flag(self.rerun),
        }


# --- Decisions (pure) -------------------------------------------------------


def parse_version(requested: str, project_version: str) -> Version:
    """Return the release version, after checking it is the one the operator asked for.

    ``requested`` is what the operator typed when dispatching the workflow; a leading
    ``v`` is tolerated. ``project_version`` is ``[project].version`` from pyproject.toml.
    """
    requested = requested.strip().removeprefix("v")
    if requested != project_version:
        raise ReleaseError(
            f"Requested {requested}, but pyproject.toml says {project_version}. "
            "Merge the prepare-release PR first, or dispatch on the right branch."
        )
    return require_version(project_version)


def require_version(text: str) -> Version:
    """Parse a release version, or explain which forms are accepted."""
    version = Version.from_string(text)
    if version is None:
        raise ReleaseError(
            f"{text!r} is not a release version. Use X.Y.Z, or X.Y.ZaN / X.Y.ZbN / X.Y.ZrcN "
            "for a prerelease, without leading zeros."
        )
    return version


def check_existing_release(*, tag: str, tag_commit: str | None, head_sha: str, on_pypi: bool) -> bool:
    """Check the tag and PyPI are consistent with releasing ``head_sha``.

    Returns ``True`` when this is a rerun of a release already tagged on ``head_sha``.
    Whether a rerun's files match PyPI is checked separately, after the build
    (``compare_dist``).
    """
    if tag_commit is not None and tag_commit != head_sha:
        raise ReleaseError(
            f"{tag} already exists on {tag_commit}, not on {head_sha}. "
            "A released version cannot be re-cut; prepare a new version instead."
        )
    if tag_commit is None and on_pypi:
        raise ReleaseError(
            f"PyPI already has {tag.removeprefix('v')} but {tag} does not exist. "
            "It was published outside this workflow; investigate before releasing."
        )
    return tag_commit is not None


def dist_version(filename: str) -> Version | None:
    """The version encoded in a wheel or sdist filename, or ``None`` for anything else.

    Wheels are ``name-version(-build)?-python-abi-platform.whl`` and sdists are
    ``name-version.tar.gz``. The name part never contains ``-``, because both
    formats write it with ``_``.
    """
    if filename.endswith(".whl"):
        parts = filename.removesuffix(".whl").split("-")
        text = parts[1] if len(parts) in (5, 6) else ""
    elif filename.endswith(".tar.gz"):
        _, _, text = filename.removesuffix(".tar.gz").rpartition("-")
    else:
        return None
    return Version.from_string(text)


def parse_index(files: Iterable[Mapping[str, Any]]) -> list[DistFile]:
    """Turn the ``files`` list of a PEP 691 project page into ``DistFile`` records.

    Files whose name does not encode a version, or that carry no SHA-256, are skipped.
    ``yanked`` is ``false`` or a reason string (truthy) in PEP 691.
    """
    parsed = []
    for entry in files:
        version = dist_version(entry["filename"])
        sha256 = entry.get("hashes", {}).get("sha256")
        if version is None or not sha256:
            continue
        parsed.append(DistFile(entry["filename"], version, sha256, bool(entry.get("yanked", False))))
    return parsed


def files_for_version(index: Iterable[DistFile], version: Version) -> dict[str, str]:
    """``{filename: sha256}`` of every file the index holds for ``version``, yanked or not."""
    return {f.filename: f.sha256 for f in index if f.version == version}


def published_stable_versions(index: Iterable[DistFile]) -> set[Version]:
    """Versions that count as released: stable, with at least one file that is not yanked."""
    return {f.version for f in index if not f.yanked and not f.version.is_prerelease}


def is_latest(version: Version, published: Iterable[Version]) -> bool:
    """Whether ``version`` is at least as new as every published stable release.

    ``>=`` so the version's own entry, once it is on PyPI, does not count against it.
    This is the hypothetical answer ("if it were published now"); before promoting a
    real release, ``should_promote`` also checks it has not been yanked.
    """
    if version.is_prerelease:
        return False
    return all(version >= other for other in published)


def is_yanked(index: Iterable[DistFile], version: Version) -> bool:
    """Whether PyPI has files for ``version`` and every one of them is yanked.

    A version with no files listed yet (just uploaded, index not refreshed) is not
    yanked: the run that uploaded it is the one asking.
    """
    files = [f for f in index if f.version == version]
    return bool(files) and all(f.yanked for f in files)


def should_promote(version: Version, index: Sequence[DistFile]) -> bool:
    """Whether to mark ``version`` latest now: newest published stable, and not yanked.

    The yank check matters for retries: a docs or release job re-run after
    maintainers yanked a defective release must not promote it again.
    """
    return not is_yanked(index, version) and is_latest(version, published_stable_versions(index))


def compare_dist(local: Mapping[str, str], remote: Mapping[str, str], *, complete: bool) -> None:
    """Check local files (``{filename: sha256}``) against the files on PyPI.

    Every file PyPI has must exist locally with the same digest. With ``complete``,
    every local file must also be on PyPI. All problems are reported at once.
    """
    problems = []
    for name, digest in sorted(remote.items()):
        if name not in local:
            problems.append(f"{name} is on PyPI but missing here")
        elif local[name] != digest:
            problems.append(f"{name} differs from PyPI (sha256 {local[name][:12]}… here, {digest[:12]}… on PyPI)")
    if complete:
        problems.extend(f"{name} is not on PyPI" for name in sorted(local.keys() - remote.keys()))
    if problems:
        raise ReleaseError("; ".join(problems))


def extract_notes(changelog: str, version: str) -> str:
    """Return the body of the ``## [<version>]`` section of a Keep a Changelog file.

    The body runs from the line after the heading up to the next ``## [`` heading
    (or the end of the file), with surrounding blank lines removed.
    """
    heading = f"{CHANGELOG_SECTION_PREFIX}{version}]"
    lines = changelog.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(heading)), None)
    if start is None:
        raise ReleaseError(f"No '{heading}' section in CHANGELOG.md. Add it in the prepare-release PR.")

    body = []
    for line in lines[start + 1 :]:
        if line.startswith(CHANGELOG_SECTION_PREFIX):
            break
        body.append(line)

    notes = "\n".join(body).strip()
    if not notes:
        raise ReleaseError(f"The '{heading}' section in CHANGELOG.md is empty.")
    return notes + "\n"


def plan_release(
    *,
    package: str,
    version: Version,
    changelog: str,
    tag_commit: str | None,
    head_sha: str,
    on_pypi: bool,
) -> ReleasePlan:
    """Combine the checks into a plan, given facts already gathered from git and PyPI."""
    rerun = check_existing_release(tag=f"v{version}", tag_commit=tag_commit, head_sha=head_sha, on_pypi=on_pypi)
    return ReleasePlan(
        package=package,
        version=version,
        prerelease=version.is_prerelease,
        rerun=rerun,
        notes=extract_notes(changelog, str(version)),
    )


# --- Outside world ----------------------------------------------------------


def read_project(pyproject: Path) -> tuple[str, str]:
    """Return ``(name, version)`` from the ``[project]`` table of pyproject.toml."""
    project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
    try:
        return project["name"], project["version"]
    except KeyError as exc:
        raise ReleaseError(f"{pyproject} has no static [project].{exc.args[0]}.") from exc


def git_tag_commit(repo: Path, tag: str) -> str | None:
    """The commit a tag points to (annotated tags are dereferenced), or ``None``."""
    result = subprocess.run(
        ["git", "rev-parse", "--quiet", "--verify", f"refs/tags/{tag}^{{commit}}"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def fetch_index_files(package: str, *, timeout: float = 15.0) -> list[dict[str, Any]]:
    """The ``files`` list of the package's PEP 691 page; empty if the project does not exist."""
    request = urllib.request.Request(
        SIMPLE_INDEX_URL.format(package=package),
        # max-age=0 asks the CDN for a fresh copy, so a just-finished upload is visible.
        headers={"Accept": SIMPLE_JSON, "Cache-Control": "max-age=0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response).get("files", [])
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return []
        raise ReleaseError(f"Unexpected HTTP {exc.code} from the PyPI index for {package}.") from exc
    except urllib.error.URLError as exc:
        raise ReleaseError(f"Could not reach PyPI to check {package}: {exc.reason}") from exc


def read_index(package: str) -> list[DistFile]:
    return parse_index(fetch_index_files(package))


def sha256_files(directory: Path) -> dict[str, str]:
    """``{filename: sha256}`` of the wheels and sdists directly inside ``directory``.

    Anything else is ignored, e.g. the ``.gitignore`` that ``uv build`` writes into its
    output directory.
    """
    if not directory.is_dir():
        raise ReleaseError(f"{directory} is not a directory.")
    return {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(directory.iterdir())
        if p.is_file() and dist_version(p.name) is not None
    }


def write_outputs(outputs: Mapping[str, str]) -> None:
    lines = "".join(f"{key}={value}\n" for key, value in outputs.items())
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as out:
            out.write(lines)
    else:
        sys.stdout.write(lines)


def write_summary(plan: ReleasePlan, *, latest_if_now: bool) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    rows = {**plan.outputs(), "latest if published now": _flag(latest_if_now)}
    table = "\n".join(f"| {key} | `{value}` |" for key, value in rows.items())
    with open(path, "a", encoding="utf-8") as out:
        out.write(f"## Release plan for {plan.tag}\n\n| Key | Value |\n|---|---|\n{table}\n\n")
        out.write(
            "`latest` is decided again from PyPI when the release is published, so it can differ "
            "if another release ships first.\n\n"
        )
        out.write(f"### Release notes\n\n{plan.notes}\n")


def _flag(value: bool) -> str:
    return "true" if value else "false"


# --- Subcommands ------------------------------------------------------------


def cmd_plan(args: argparse.Namespace) -> None:
    package, project_version = read_project(args.repo / "pyproject.toml")
    version = parse_version(args.requested, project_version)
    index = read_index(package)
    plan = plan_release(
        package=package,
        version=version,
        changelog=(args.repo / "CHANGELOG.md").read_text(encoding="utf-8"),
        tag_commit=git_tag_commit(args.repo, f"v{version}"),
        head_sha=args.head_sha,
        on_pypi=bool(files_for_version(index, version)),
    )
    if plan.rerun:
        print(f"::notice::{plan.tag} already points at {args.head_sha}; continuing as a rerun.")
    if args.notes_out:
        args.notes_out.write_text(plan.notes, encoding="utf-8")
    write_outputs(plan.outputs())
    write_summary(plan, latest_if_now=is_latest(version, published_stable_versions(index)))
    print(f"{plan.package} {plan.version}: prerelease={_flag(plan.prerelease)} rerun={_flag(plan.rerun)}")


def cmd_verify_dist(args: argparse.Namespace) -> None:
    package, _ = read_project(args.repo / "pyproject.toml")
    version = require_version(args.version)
    local = sha256_files(args.dist)
    remote = files_for_version(read_index(package), version)
    if args.complete and not remote:
        raise ReleaseError(f"PyPI has no files for {package} {version} yet.")
    try:
        compare_dist(local, remote, complete=args.complete)
    except ReleaseError as exc:
        if args.complete:
            hint = "The GitHub Release and PyPI disagree; do not publish it until they match."
        else:
            hint = (
                "This build is not byte-identical to what PyPI already has (often a newer "
                "hatchling). Recover with 'Re-run failed jobs' on the original run, which "
                "reuses its files."
            )
        raise ReleaseError(f"{exc}. {hint}") from exc
    print(f"{len(local)} file(s) in {args.dist} match PyPI ({len(remote)} file(s) on PyPI).")


def cmd_latest(args: argparse.Namespace) -> None:
    package, _ = read_project(args.repo / "pyproject.toml")
    version = require_version(args.version)
    index = read_index(package)
    latest = should_promote(version, index)
    newest = max(published_stable_versions(index), default=None)
    yanked = " (yanked)" if is_yanked(index, version) else ""
    write_outputs({"latest": _flag(latest)})
    print(f"{package} {version}{yanked}: latest={_flag(latest)} (newest published stable: {newest})")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Release checks for the Build & Release workflow.")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="repository root (default: cwd)")
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="check release preconditions and write the plan")
    plan.add_argument("--requested", required=True, help="version typed when dispatching the workflow")
    plan.add_argument("--head-sha", required=True, help="commit being released (github.sha)")
    plan.add_argument("--notes-out", type=Path, help="write the release notes to this file")
    plan.set_defaults(func=cmd_plan)

    verify = sub.add_parser("verify-dist", help="check files against what PyPI has for the version")
    verify.add_argument("--version", required=True)
    verify.add_argument("--dist", type=Path, required=True, help="directory holding the files")
    verify.add_argument("--complete", action="store_true", help="also require PyPI to have every file")
    verify.set_defaults(func=cmd_verify_dist)

    latest = sub.add_parser("latest", help="decide from PyPI whether the version is latest")
    latest.add_argument("--version", required=True)
    latest.set_defaults(func=cmd_latest)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except ReleaseError as exc:
        print(f"::error::{exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
