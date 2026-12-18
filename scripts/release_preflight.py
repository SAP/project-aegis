#!/usr/bin/env python3
"""Make the release decisions for the Build & Release workflow (``.github/workflows/release.yml``).

The workflow runs two subcommands:

1. ``plan`` (``preflight`` job): check that this commit may be released as the
   version in ``pyproject.toml`` from this branch, decide ``latest``, and write the
   notes.
2. ``download`` (``release`` job): download the version's files from PyPI for the
   GitHub Release. PyPI never replaces a file, so its files are the release.

The decisions are pure functions, tested in ``tests/scripts/test_release_preflight.py``.
The workflow handles the tag and the draft release itself, with ``gh`` commands.

PyPI is read through the JSON Simple API (PEP 691), which lists each file's URL,
SHA-256 and yanked status. Results go to ``$GITHUB_OUTPUT`` as ``key=value`` lines
(stdout when unset); a failed check prints an ``::error::`` annotation and exits 1.

Standard library only (Python 3.11+), so the workflow runs it without installing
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
import urllib.parse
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
    """A release precondition that is not met. The message tells the operator how to fix it."""


@dataclass(frozen=True, order=True)
class Version:
    """A release version: ``X.Y.Z``, or a prerelease ``X.Y.Z{a|b|rc}N``.

    Deliberately narrower than PEP 440, for two reasons:

    1. These are the only forms RELEASING.md uses, so anything else (``1.2``,
       ``1.2.0-rc1``, ``1.2.0.post1``, ``1.2.0+local``, ``01.2.0``) is a mistake,
       rejected rather than normalised.
    2. ``str()`` gives the canonical form PyPI uses, which is also the tag name.

    Fields compare in order, so sorting matches PEP 440 (``a < b < rc < final``).

    Attributes:
        major: The X in ``X.Y.Z``.
        minor: The Y in ``X.Y.Z``.
        patch: The Z in ``X.Y.Z``.
        pre_rank: The index of the prerelease label in ``PRERELEASE_LABELS``, or
            ``FINAL`` for a final release.
        pre_number: The N of a prerelease, or 0 for a final release.

    Example:
        >>> str(Version.from_string("2.0.0rc1"))
        '2.0.0rc1'
    """

    major: int
    minor: int
    patch: int
    pre_rank: int = FINAL
    pre_number: int = 0

    @classmethod
    def from_string(cls, text: str) -> Version | None:
        """Parse a release version.

        Returns ``None`` instead of raising, so ``dist_version`` can skip file
        names without a release version. Use ``require_version`` when the text
        must be a version.

        Args:
            text: The text to parse, e.g. ``"1.2.0"``.

        Returns:
            The parsed version, or ``None`` if ``text`` is not a release version.
        """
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
    """One file that PyPI lists for the package.

    Attributes:
        filename: The file name, e.g. ``sap_aegis-1.2.0-py3-none-any.whl``.
        version: The version encoded in the file name.
        sha256: The SHA-256 digest PyPI lists for the file.
        yanked: Whether the file is yanked.
        url: Where to download the file.
    """

    filename: str
    version: Version
    sha256: str
    yanked: bool
    url: str


@dataclass(frozen=True)
class ReleasePlan:
    """What the later jobs need to know about the release being cut.

    Attributes:
        package: The project name from ``pyproject.toml``, e.g. ``sap-aegis``.
        version: The version being released.
        prerelease: Whether the version is a prerelease.
        latest: Whether the release becomes ``latest`` on GitHub and in the docs.
        rerun: Whether the tag already points at this commit, meaning an earlier run
            got at least as far as the ``stage`` job.
        notes: The release notes, taken from ``CHANGELOG.md``.
    """

    package: str
    version: Version
    prerelease: bool
    latest: bool
    rerun: bool
    notes: str

    @property
    def tag(self) -> str:
        return f"v{self.version}"

    def outputs(self) -> dict[str, str]:
        """Return the step outputs, as strings that GitHub Actions expressions can compare."""
        return {
            "package": self.package,
            "version": str(self.version),
            "tag": self.tag,
            "prerelease": _flag(self.prerelease),
            "latest": _flag(self.latest),
        }


# --- Decisions (pure) -------------------------------------------------------


def require_version(text: str) -> Version:
    """Parse a release version that must be valid.

    Args:
        text: The text to parse, e.g. ``"1.2.0"``.

    Returns:
        The parsed version.

    Raises:
        ReleaseError: ``text`` is not a release version. The message lists the
            accepted forms.
    """
    version = Version.from_string(text)
    if version is None:
        raise ReleaseError(
            f"{text!r} is not a release version. Use X.Y.Z, or X.Y.ZaN / X.Y.ZbN / X.Y.ZrcN "
            "for a prerelease, without leading zeros."
        )
    return version


def check_branch(ref: str, version: Version, *, dry_run: bool) -> None:
    """Check that a real release runs on the branch named after its version.

    The version comes from ``pyproject.toml``, and every release has its own
    ``release/X.Y.Z`` branch. Requiring the exact name catches two mistakes:

    1. A dispatch on the wrong branch, which would release whatever version it holds.
    2. A prepare-release PR that was not merged: ``release/1.2.0`` still says
       ``1.1.0``, which does not match its name.

    A dry run may run anywhere, so a prepare-release branch can be checked first.

    Args:
        ref: The full git ref the workflow runs on (``github.ref``), e.g.
            ``refs/heads/release/1.2.0``.
        version: The version in ``pyproject.toml``.
        dry_run: Whether this is a dry run.

    Raises:
        ReleaseError: A real release runs on any ref other than ``release/<version>``.
    """
    if dry_run or ref == f"refs/heads/release/{version}":
        return
    raise ReleaseError(
        f"pyproject.toml says {version}, so this release must run on release/{version}, "
        f"not on {ref.removeprefix('refs/heads/')}. Select the right branch in 'Run workflow', "
        "or merge this branch's prepare-release PR first."
    )


def check_existing_release(*, tag: str, tag_commit: str | None, head_sha: str, on_pypi: bool) -> bool:
    """Check that the tag and PyPI are consistent with releasing ``head_sha``.

    Args:
        tag: The release tag, e.g. ``v1.2.0``.
        tag_commit: The commit the tag points to, or ``None`` if the tag does not exist.
        head_sha: The commit being released.
        on_pypi: Whether PyPI has any file for the version.

    Returns:
        ``True`` when the tag already points at ``head_sha``. That is a rerun of a
        release that got at least as far as the ``stage`` job, and it is allowed.

    Raises:
        ReleaseError: The tag points at another commit, so the version was already
            cut; or PyPI has the version but the tag does not exist, so someone
            published it outside this workflow.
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
    """Return the version encoded in a wheel or sdist file name.

    Wheels are named ``name-version(-build)?-python-abi-platform.whl`` and sdists
    ``name-version.tar.gz``. Both write ``-`` in the name as ``_``, so the version is
    the second ``-``-separated field of a wheel and the last of an sdist.

    Args:
        filename: The file name, without a directory.

    Returns:
        The version, or ``None`` for any other file or a name without a release version.
    """
    if filename.endswith(".whl"):
        parts = filename.removesuffix(".whl").split("-")
        text = parts[1] if len(parts) in (5, 6) else ""
    elif filename.endswith(".tar.gz"):
        _, _, text = filename.removesuffix(".tar.gz").rpartition("-")
    else:
        return None
    return Version.from_string(text)


def parse_index(files: Iterable[Mapping[str, Any]], *, base_url: str = "") -> list[DistFile]:
    """Turn the ``files`` list of a PEP 691 project page into ``DistFile`` records.

    Args:
        files: The ``files`` list of the project page.
        base_url: The URL of the project page. PEP 691 allows a file URL to be
            relative to it, so each URL is resolved against it.

    Returns:
        One record per wheel or sdist. Files whose name carries no release version,
        or that have no SHA-256, are skipped. In PEP 691, ``yanked`` is ``false`` or
        a reason string, so any truthy value counts as yanked.
    """
    parsed = []
    for entry in files:
        version = dist_version(entry["filename"])
        sha256 = entry.get("hashes", {}).get("sha256")
        if version is None or not sha256:
            continue
        url = urllib.parse.urljoin(base_url, entry["url"])
        parsed.append(DistFile(entry["filename"], version, sha256, bool(entry.get("yanked", False)), url))
    return parsed


def published_stable_versions(index: Iterable[DistFile]) -> set[Version]:
    """Return the versions that count as released: stable, with at least one file that is not yanked."""
    return {f.version for f in index if not f.yanked and not f.version.is_prerelease}


def is_latest(version: Version, published: Iterable[Version]) -> bool:
    """Decide whether ``version`` becomes ``latest``.

    Decided from the releases on PyPI, never from tags, because a tag can exist for
    a release abandoned before PyPI. ``>=`` keeps the version's own PyPI entry, on a
    rerun, from counting against it.

    Args:
        version: The version being released.
        published: The published stable versions, from ``published_stable_versions``.

    Returns:
        ``True`` when ``version`` is stable and at least as new as every published
        stable release. A backport patch on an older line is therefore not latest.
    """
    if version.is_prerelease:
        return False
    return all(version >= other for other in published)


def extract_notes(changelog: str, version: str) -> str:
    """Return the body of the ``## [<version>]`` section of a Keep a Changelog file.

    The heading is matched as a literal prefix, including the closing ``]``, so
    ``## [1.1.0]`` never matches ``## [1.1.0rc1]``.

    Args:
        changelog: The contents of ``CHANGELOG.md``.
        version: The version whose section to return.

    Returns:
        The lines after the heading, up to the next ``## [`` heading or the end of the
        file, with surrounding blank lines removed and one trailing newline.

    Raises:
        ReleaseError: The section is missing or empty.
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
    index: Sequence[DistFile],
    ref: str,
    dry_run: bool,
) -> ReleasePlan:
    """Run every ``plan`` check on facts already gathered from git and PyPI.

    ``cmd_plan`` gathers the facts, which keeps this function pure and testable
    without a repository or a network.

    Args:
        package: The project name from ``pyproject.toml``.
        version: The version being released.
        changelog: The contents of ``CHANGELOG.md``.
        tag_commit: The commit the release tag points to, or ``None``.
        head_sha: The commit being released.
        index: Every file PyPI lists for the package.
        ref: The git ref the workflow runs on.
        dry_run: Whether this is a dry run.

    Returns:
        The release plan.

    Raises:
        ReleaseError: Any check fails. See ``check_branch``, ``check_existing_release``
            and ``extract_notes``.
    """
    check_branch(ref, version, dry_run=dry_run)
    on_pypi = any(f.version == version for f in index)
    rerun = check_existing_release(tag=f"v{version}", tag_commit=tag_commit, head_sha=head_sha, on_pypi=on_pypi)
    return ReleasePlan(
        package=package,
        version=version,
        prerelease=version.is_prerelease,
        latest=is_latest(version, published_stable_versions(index)),
        rerun=rerun,
        notes=extract_notes(changelog, str(version)),
    )


# --- Outside world ----------------------------------------------------------


def read_project(pyproject: Path) -> tuple[str, str]:
    """Return ``(name, version)`` from the ``[project]`` table of ``pyproject.toml``.

    Raises:
        ReleaseError: The table has no static ``name`` or ``version``.
    """
    project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
    try:
        return project["name"], project["version"]
    except KeyError as exc:
        raise ReleaseError(f"{pyproject} has no static [project].{exc.args[0]}.") from exc


def git_tag_commit(repo: Path, tag: str) -> str | None:
    """Return the commit a tag points to, or ``None`` if the tag does not exist.

    ``^{commit}`` resolves an annotated tag to its commit, and leaves a lightweight
    tag's commit as it is.
    """
    result = subprocess.run(
        ["git", "rev-parse", "--quiet", "--verify", f"refs/tags/{tag}^{{commit}}"],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def fetch_index_files(package: str, *, timeout: float = 15.0) -> list[dict[str, Any]]:
    """Return the ``files`` list of the package's PEP 691 project page.

    Raises:
        ReleaseError: PyPI answers with an error other than 404, or cannot be reached.
            A 404 means the project does not exist yet, so it returns an empty list.
    """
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
    """Return every file PyPI lists for the package."""
    return parse_index(fetch_index_files(package), base_url=SIMPLE_INDEX_URL.format(package=package))


def fetch_file(url: str, *, timeout: float = 60.0) -> bytes:
    """Download one file from PyPI.

    Raises:
        ReleaseError: The download fails. A 404 is an error here, because the index
            has just listed the file.
    """
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        raise ReleaseError(f"Unexpected HTTP {exc.code} downloading {url}.") from exc
    except urllib.error.URLError as exc:
        raise ReleaseError(f"Could not download {url}: {exc.reason}") from exc


def download_files(index: Iterable[DistFile], version: Version, dest: Path) -> list[str]:
    """Download every file PyPI holds for ``version`` into ``dest``.

    Each download is checked against the SHA-256 the index lists, so a corrupted
    file never reaches the GitHub Release. Every release has one wheel and one sdist
    (the ``preflight`` build checks this), and both are required here: a stale index
    page could list only one of them, and a published release never gets files
    attached again, so the missing one would never be added.

    Args:
        index: Every file PyPI lists for the package.
        version: The version whose files to download.
        dest: The directory to write the files to. It is created if needed.

    Returns:
        The names of the downloaded files, sorted.

    Raises:
        ReleaseError: PyPI does not list both a wheel and an sdist for the version yet,
            a download fails, or a downloaded file does not match its listed SHA-256.
    """
    files = [f for f in index if f.version == version]
    if not files:
        raise ReleaseError(f"PyPI has no files for {version} yet. Re-run this job in a few minutes.")
    names = sorted(f.filename for f in files)
    if not any(n.endswith(".whl") for n in names) or not any(n.endswith(".tar.gz") for n in names):
        raise ReleaseError(
            f"PyPI lists only {', '.join(names)} for {version} so far, but a release needs a wheel "
            "and an sdist. Re-run this job in a few minutes."
        )
    dest.mkdir(parents=True, exist_ok=True)
    for file in files:
        data = fetch_file(file.url)
        if hashlib.sha256(data).hexdigest() != file.sha256:
            raise ReleaseError(f"{file.filename} downloaded from PyPI does not match the SHA-256 PyPI lists.")
        (dest / file.filename).write_bytes(data)
    return names


def write_outputs(outputs: Mapping[str, str]) -> None:
    """Append ``key=value`` lines to ``$GITHUB_OUTPUT``, or print them when it is unset."""
    lines = "".join(f"{key}={value}\n" for key, value in outputs.items())
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as out:
            out.write(lines)
    else:
        sys.stdout.write(lines)


def write_summary(plan: ReleasePlan) -> None:
    """Write the release plan and notes to the run summary, when there is one."""
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    table = "\n".join(f"| {key} | `{value}` |" for key, value in plan.outputs().items())
    with open(path, "a", encoding="utf-8") as out:
        out.write(f"## Release plan for {plan.tag}\n\n| Key | Value |\n|---|---|\n{table}\n\n")
        out.write(f"### Release notes\n\n{plan.notes}\n")


def _flag(value: bool) -> str:
    return "true" if value else "false"


# --- Subcommands ------------------------------------------------------------


def cmd_plan(args: argparse.Namespace) -> None:
    package, project_version = read_project(args.repo / "pyproject.toml")
    version = require_version(project_version)
    plan = plan_release(
        package=package,
        version=version,
        changelog=(args.repo / "CHANGELOG.md").read_text(encoding="utf-8"),
        tag_commit=git_tag_commit(args.repo, f"v{version}"),
        head_sha=args.head_sha,
        index=read_index(package),
        ref=args.ref,
        dry_run=args.dry_run,
    )
    if plan.rerun:
        print(f"::notice::{plan.tag} already points at {args.head_sha}; continuing as a rerun.")
    if args.notes_out:
        args.notes_out.write_text(plan.notes, encoding="utf-8")
    write_outputs(plan.outputs())
    write_summary(plan)
    print(
        f"{plan.package} {plan.version}: prerelease={_flag(plan.prerelease)} "
        f"latest={_flag(plan.latest)} rerun={_flag(plan.rerun)}"
    )


def cmd_download(args: argparse.Namespace) -> None:
    package, _ = read_project(args.repo / "pyproject.toml")
    version = require_version(args.version)
    names = download_files(read_index(package), version, args.dest)
    print(f"Downloaded {', '.join(names)} from PyPI into {args.dest}.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Release checks for the Build & Release workflow.")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="repository root (default: cwd)")
    sub = parser.add_subparsers(dest="command", required=True)

    plan = sub.add_parser("plan", help="check release preconditions and write the plan")
    plan.add_argument("--head-sha", required=True, help="commit being released (github.sha)")
    plan.add_argument("--ref", required=True, help="git ref the workflow runs on (github.ref)")
    plan.add_argument("--dry-run", action="store_true", help="allow any branch; nothing will be published")
    plan.add_argument("--notes-out", type=Path, help="write the release notes to this file")
    plan.set_defaults(func=cmd_plan)

    download = sub.add_parser("download", help="download the files PyPI has for the version")
    download.add_argument("--version", required=True)
    download.add_argument("--dest", type=Path, required=True, help="directory to write the files to")
    download.set_defaults(func=cmd_download)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run one subcommand and return the exit status.

    Only ``ReleaseError`` becomes an ``::error::`` annotation and status 1. Any other
    exception is a bug or an unexpected PyPI response, so it fails with a traceback.
    """
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except ReleaseError as exc:
        print(f"::error::{exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
