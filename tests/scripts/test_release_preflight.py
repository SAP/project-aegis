"""Tests for ``scripts/release_preflight.py``, the release workflow's decision logic.

The decision functions are tested directly. Each subcommand is also run end to end:
``plan`` against a real temporary git repository, and every subcommand against a
stubbed PyPI index, so no test touches the network.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "release_preflight.py"
_spec = importlib.util.spec_from_file_location("release_preflight", _SCRIPT)
assert _spec is not None and _spec.loader is not None
rp = importlib.util.module_from_spec(_spec)
sys.modules["release_preflight"] = rp  # dataclasses resolve annotations through sys.modules
_spec.loader.exec_module(rp)


def V(text: str):
    """Parse a version the test knows is valid."""
    version = rp.Version.from_string(text)
    assert version is not None, text
    return version


HEAD = "a" * 40
OTHER = "b" * 40
FILES_HOST = "https://files.example/"

CHANGELOG = """\
# Changelog

## [Unreleased]

- Work in progress.

## [1.1.0] - 2026-12-15

### Added

- `ScopeCheck` detection validator.

## [1.1.0rc1] - 2026-12-01

- Release candidate.

## [1.0.0] - 2026-10-27

First public release.

[1.0.0]: https://github.com/SAP/project-aegis/releases/tag/v1.0.0
"""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _entry(filename: str, data: bytes = b"", *, yanked: bool | str = False) -> dict:
    """Build one file entry as a PEP 691 project page lists it."""
    return {
        "filename": filename,
        "url": FILES_HOST + filename,
        "hashes": {"sha256": _sha(data or filename.encode())},
        "yanked": yanked,
    }


def _release(version: str, *, yanked: bool | str = False) -> list[dict]:
    return [
        _entry(f"sap_aegis-{version}-py3-none-any.whl", yanked=yanked),
        _entry(f"sap_aegis-{version}.tar.gz", yanked=yanked),
    ]


# --- require_version --------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "banana",
        "1.2",  # not X.Y.Z
        "1.2.0.0",
        "01.2.0",  # leading zero
        "1.2.0rc01",
        "1.2.0-rc1",  # PEP 440 would normalise these, and the tag name would then differ
        "1.2.0.rc1",
        "1.2.0RC1",
        "1.2.0.post1",  # forms this project does not release
        "1.2.0.dev1",
        "1.2.0+build1",  # PyPI rejects local versions
        "v1.2.0",  # the tag name, not the version
    ],
)
def test_require_version_rejects_anything_but_release_versions(text):
    with pytest.raises(rp.ReleaseError, match="is not a release version"):
        rp.require_version(text)


# --- Version ----------------------------------------------------------------


@pytest.mark.parametrize("text", ["0.1.0", "1.2.0", "10.20.30", "2.0.0a1", "2.0.0b2", "2.0.0rc10"])
def test_version_round_trips_to_the_same_string(text):
    assert str(V(text)) == text


def test_version_order_matches_pep_440():
    ordered = ["1.9.0", "1.10.0", "2.0.0a1", "2.0.0a2", "2.0.0b1", "2.0.0rc1", "2.0.0rc2", "2.0.0", "2.0.1"]
    assert sorted(ordered, key=V) == ordered
    assert [str(v) for v in sorted(V(t) for t in reversed(ordered))] == ordered


def test_version_prerelease_flag():
    assert V("2.0.0rc1").is_prerelease is True
    assert V("2.0.0").is_prerelease is False


# --- check_branch -----------------------------------------------------------


def test_release_on_its_own_branch_is_allowed():
    rp.check_branch("refs/heads/release/1.2.0", V("1.2.0"), dry_run=False)


@pytest.mark.parametrize(
    "ref",
    [
        "refs/heads/main",
        "refs/heads/release/1.1.0",  # a release branch, but for another version
        "refs/heads/release/1.2",
        "refs/tags/v1.2.0",
    ],
)
def test_release_on_any_other_ref_is_rejected(ref):
    with pytest.raises(rp.ReleaseError, match="pyproject.toml says 1.2.0, so this release must run on release/1.2.0"):
        rp.check_branch(ref, V("1.2.0"), dry_run=False)


def test_dry_run_is_allowed_on_any_branch():
    rp.check_branch("refs/heads/chore/prepare-1.2.0", V("1.2.0"), dry_run=True)


# --- check_existing_release -------------------------------------------------


def test_fresh_release_is_not_a_rerun():
    assert rp.check_existing_release(tag="v1.2.0", tag_commit=None, head_sha=HEAD, on_pypi=False) is False


@pytest.mark.parametrize("on_pypi", [False, True])
def test_tag_on_this_commit_is_a_rerun(on_pypi):
    # Covers a run that failed after tagging, both before and after the PyPI upload.
    assert rp.check_existing_release(tag="v1.2.0", tag_commit=HEAD, head_sha=HEAD, on_pypi=on_pypi) is True


def test_tag_on_another_commit_is_rejected():
    with pytest.raises(rp.ReleaseError, match="cannot be re-cut"):
        rp.check_existing_release(tag="v1.2.0", tag_commit=OTHER, head_sha=HEAD, on_pypi=True)


def test_pypi_release_without_tag_is_rejected():
    with pytest.raises(rp.ReleaseError, match="published outside this workflow"):
        rp.check_existing_release(tag="v1.2.0", tag_commit=None, head_sha=HEAD, on_pypi=True)


# --- index parsing ----------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("sap_aegis-1.1.0-py3-none-any.whl", V("1.1.0")),
        ("sap_aegis-1.1.0.tar.gz", V("1.1.0")),
        ("sap_aegis-2.0.0rc1.tar.gz", V("2.0.0rc1")),
        ("sap_aegis-1.1.0-1-py3-none-any.whl", V("1.1.0")),  # with a build tag
        ("sap_aegis-1.1.0.zip", None),  # legacy format, not produced by this project
        ("sap_aegis-1.1.0.post1.tar.gz", None),  # not a release version
        ("not a dist.whl", None),
        ("nodash.tar.gz", None),
    ],
)
def test_dist_version(filename, expected):
    assert rp.dist_version(filename) == expected


def test_parse_index_reads_versions_digests_yanked_and_urls():
    files = [
        *_release("1.0.0", yanked="broken metadata"),  # PEP 691: a reason string means yanked
        {**_entry("sap_aegis-1.1.0.tar.gz"), "url": "../../files/sap_aegis-1.1.0.tar.gz"},  # relative URL
        {"filename": "sap_aegis-1.2.0.tar.gz", "hashes": {}},  # no sha256: skipped
        _entry("README.txt"),  # not a distribution: skipped
    ]
    index = rp.parse_index(files, base_url="https://pypi.org/simple/sap-aegis/")
    assert [(f.filename, f.version, f.yanked, f.url) for f in index] == [
        ("sap_aegis-1.0.0-py3-none-any.whl", V("1.0.0"), True, FILES_HOST + "sap_aegis-1.0.0-py3-none-any.whl"),
        ("sap_aegis-1.0.0.tar.gz", V("1.0.0"), True, FILES_HOST + "sap_aegis-1.0.0.tar.gz"),
        ("sap_aegis-1.1.0.tar.gz", V("1.1.0"), False, "https://pypi.org/files/sap_aegis-1.1.0.tar.gz"),
    ]


def test_published_stable_versions_skips_yanked_and_prereleases():
    index = rp.parse_index([*_release("1.0.0"), *_release("1.1.0", yanked=True), *_release("2.0.0rc1")])
    assert rp.published_stable_versions(index) == {V("1.0.0")}


# --- is_latest --------------------------------------------------------------

PUBLISHED = {V("1.0.0"), V("1.1.0")}


@pytest.mark.parametrize(
    ("version", "published", "expected"),
    [
        ("1.2.0", PUBLISHED, True),  # newer than every published release
        ("1.1.0", PUBLISHED, True),  # its own entry on PyPI does not count against it
        ("1.0.1", PUBLISHED, False),  # backport patch on an older line
        ("2.0.0rc1", PUBLISHED, False),  # prereleases never become latest
        ("1.0.0", set(), True),  # first release
    ],
)
def test_is_latest(version, published, expected):
    assert rp.is_latest(V(version), published) is expected


def test_tag_that_was_never_published_does_not_block_latest():
    # v1.3.0 was tagged, then abandoned before the upload, so PyPI never had it.
    # The index is the only input, so the stray tag cannot affect 1.2.1.
    index = rp.parse_index([*_release("1.2.0"), *_release("1.2.1")])
    assert rp.is_latest(V("1.2.1"), rp.published_stable_versions(index)) is True


def test_yanked_newer_release_does_not_block_latest():
    index = rp.parse_index([*_release("1.2.0"), *_release("1.3.0", yanked=True)])
    assert rp.is_latest(V("1.2.1"), rp.published_stable_versions(index)) is True


# --- extract_notes ----------------------------------------------------------


def test_extract_notes_returns_only_the_section_body():
    assert rp.extract_notes(CHANGELOG, "1.1.0") == "### Added\n\n- `ScopeCheck` detection validator.\n"


def test_extract_notes_does_not_match_a_longer_version():
    # "## [1.1.0]" must not pick up "## [1.1.0rc1]", and vice versa.
    assert rp.extract_notes(CHANGELOG, "1.1.0rc1") == "- Release candidate.\n"


def test_extract_notes_treats_dots_literally():
    with pytest.raises(rp.ReleaseError, match="No '## \\[1x1x0\\]' section"):
        rp.extract_notes(CHANGELOG, "1x1x0")


def test_extract_notes_runs_to_end_of_file_for_last_section():
    assert rp.extract_notes(CHANGELOG, "1.0.0").startswith("First public release.")


def test_extract_notes_rejects_missing_section():
    with pytest.raises(rp.ReleaseError, match="Add it in the prepare-release PR"):
        rp.extract_notes(CHANGELOG, "9.9.9")


def test_extract_notes_rejects_empty_section():
    with pytest.raises(rp.ReleaseError, match="is empty"):
        rp.extract_notes("## [1.2.0] - 2027-01-11\n\n\n## [1.1.0]\n\n- x\n", "1.2.0")


# --- plan_release -----------------------------------------------------------


def _plan_release(version: str, index_files: list[dict]):
    """Plan a fresh release of ``version`` from its own branch, against the given PyPI files."""
    return rp.plan_release(
        package="sap-aegis",
        version=V(version),
        changelog=CHANGELOG,
        tag_commit=None,
        head_sha=HEAD,
        index=rp.parse_index(index_files),
        ref=f"refs/heads/release/{version}",
        dry_run=False,
    )


def test_plan_release_outputs():
    assert _plan_release("1.1.0", _release("1.0.0")).outputs() == {
        "package": "sap-aegis",
        "version": "1.1.0",
        "tag": "v1.1.0",
        "prerelease": "false",
        "latest": "true",
    }


@pytest.mark.parametrize(
    ("version", "published", "expected"),
    [
        ("1.1.0", ["1.0.0"], True),  # the next release
        ("1.0.0", [], True),  # the first release
        ("1.0.0", ["1.1.0"], False),  # a backport onto an older line, released after 1.1.0
        ("1.1.0rc1", ["1.0.0"], False),  # a prerelease
    ],
)
def test_plan_release_decides_latest_from_pypi(version, published, expected):
    index_files = [entry for v in published for entry in _release(v)]
    assert _plan_release(version, index_files).latest is expected


# --- fetch_index_files / fetch_file -----------------------------------------


def _http_error(code):
    return urllib.error.HTTPError("https://pypi.org", code, "status", {}, io.BytesIO())  # type: ignore[arg-type]


def test_fetch_index_files_requests_pep_691_json(monkeypatch):
    seen = {}

    def urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["accept"] = request.get_header("Accept")
        return io.BytesIO(json.dumps({"files": _release("1.1.0")}).encode())

    monkeypatch.setattr(rp.urllib.request, "urlopen", urlopen)
    assert len(rp.fetch_index_files("sap-aegis")) == 2
    assert seen == {"url": "https://pypi.org/simple/sap-aegis/", "accept": "application/vnd.pypi.simple.v1+json"}


def test_fetch_index_files_empty_for_unknown_project(monkeypatch):
    def urlopen(request, timeout):
        raise _http_error(404)

    monkeypatch.setattr(rp.urllib.request, "urlopen", urlopen)
    assert rp.fetch_index_files("sap-aegis") == []


def test_fetch_index_files_raises_on_other_status(monkeypatch):
    def urlopen(request, timeout):
        raise _http_error(503)

    monkeypatch.setattr(rp.urllib.request, "urlopen", urlopen)
    with pytest.raises(rp.ReleaseError, match="HTTP 503"):
        rp.fetch_index_files("sap-aegis")


def test_fetch_index_files_raises_when_unreachable(monkeypatch):
    def urlopen(request, timeout):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(rp.urllib.request, "urlopen", urlopen)
    with pytest.raises(rp.ReleaseError, match="Could not reach PyPI"):
        rp.fetch_index_files("sap-aegis")


def test_fetch_file_raises_on_404(monkeypatch):
    # The index has just listed the file, so a 404 is an error, not "nothing there".
    def urlopen(url, timeout):
        raise _http_error(404)

    monkeypatch.setattr(rp.urllib.request, "urlopen", urlopen)
    with pytest.raises(rp.ReleaseError, match="HTTP 404"):
        rp.fetch_file(FILES_HOST + "sap_aegis-1.2.0-py3-none-any.whl")


# --- subcommands, end to end ------------------------------------------------


def _git(repo: Path, *args: str) -> str:
    # Signing is disabled explicitly so the test does not depend on the developer's git config.
    cmd = [
        "git",
        *("-c", "user.name=t", "-c", "user.email=t@example.com"),
        *("-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false"),
    ]
    result = subprocess.run([*cmd, *args], cwd=repo, capture_output=True, text=True, check=True)
    return result.stdout.strip()


@pytest.fixture
def pypi(monkeypatch):
    """Stub the PyPI index. Tests append PEP 691 file entries to the returned list."""
    files: list[dict] = [*_release("1.0.0")]
    monkeypatch.setattr(rp, "fetch_index_files", lambda package: files)
    return files


@pytest.fixture
def repo(tmp_path, monkeypatch, pypi):
    """Create a repository whose HEAD is a prepared 1.1.0 release, with v1.0.0 tagged before it."""
    _git(tmp_path, "init", "-q")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "sap-aegis"\nversion = "1.0.0"\n')
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "release 1.0.0")
    _git(tmp_path, "tag", "-a", "v1.0.0", "-m", "v1.0.0")  # annotated, to cover resolving it to its commit
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "sap-aegis"\nversion = "1.1.0"\n')
    _git(tmp_path, "commit", "-q", "-am", "chore(release): prepare 1.1.0")

    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github_output"))
    return tmp_path


def _plan(repo: Path, *, ref: str = "refs/heads/release/1.1.0", dry_run: bool = False) -> int:
    head = _git(repo, "rev-parse", "HEAD")
    argv = ["--repo", str(repo), "plan", "--head-sha", head, "--ref", ref]
    argv += ["--notes-out", str(repo / "notes")]
    if dry_run:
        argv.append("--dry-run")
    return rp.main(argv)


def _outputs(repo: Path) -> dict[str, str]:
    lines = (repo / "github_output").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def test_plan_writes_outputs_notes_and_summary(repo, monkeypatch):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(repo / "summary.md"))

    assert _plan(repo) == 0

    assert _outputs(repo) == {
        "package": "sap-aegis",
        "version": "1.1.0",
        "tag": "v1.1.0",
        "prerelease": "false",
        "latest": "true",
    }
    assert (repo / "notes").read_text() == rp.extract_notes(CHANGELOG, "1.1.0")
    summary = (repo / "summary.md").read_text()
    assert "Release plan for v1.1.0" in summary
    assert "| latest | `true` |" in summary


def test_plan_rejects_a_release_on_the_wrong_branch(repo, capsys):
    assert _plan(repo, ref="refs/heads/main") == 1
    assert "::error::pyproject.toml says 1.1.0, so this release must run on release/1.1.0, not on main" in (
        capsys.readouterr().out
    )
    assert not (repo / "github_output").exists()


def test_plan_allows_a_dry_run_on_any_branch(repo):
    assert _plan(repo, ref="refs/heads/chore/prepare-1.1.0", dry_run=True) == 0


def test_plan_detects_rerun_on_tagged_head(repo, pypi, capsys):
    _git(repo, "tag", "v1.1.0")
    pypi.extend(_release("1.1.0"))  # the earlier run already uploaded

    assert _plan(repo) == 0
    assert "::notice::v1.1.0 already points at" in capsys.readouterr().out
    assert _outputs(repo)["latest"] == "true"  # its own entry on PyPI does not count against it


def test_plan_rejects_tag_on_another_commit(repo, capsys):
    _git(repo, "tag", "v1.1.0", "HEAD~1")

    assert _plan(repo) == 1
    assert "::error::v1.1.0 already exists" in capsys.readouterr().out
    assert not (repo / "github_output").exists()


def test_plan_rejects_version_on_pypi_without_tag(repo, pypi, capsys):
    pypi.extend(_release("1.1.0"))

    assert _plan(repo) == 1
    assert "published outside this workflow" in capsys.readouterr().out


def test_plan_rejects_a_branch_whose_prepare_pr_was_not_merged(repo, capsys):
    # release/1.2.0 still says 1.1.0 in pyproject.toml, so its name does not match.
    assert _plan(repo, ref="refs/heads/release/1.2.0") == 1
    out = capsys.readouterr().out
    assert "pyproject.toml says 1.1.0, so this release must run on release/1.1.0, not on release/1.2.0" in out
    assert "merge this branch's prepare-release PR first" in out


WHEEL_110 = "sap_aegis-1.1.0-py3-none-any.whl"
SDIST_110 = "sap_aegis-1.1.0.tar.gz"


@pytest.fixture
def pypi_files(monkeypatch, pypi):
    """Publish a 1.1.0 wheel and sdist on the stubbed PyPI, and serve their bytes."""
    contents = {FILES_HOST + WHEEL_110: b"pypi wheel", FILES_HOST + SDIST_110: b"pypi sdist"}
    pypi.extend([_entry(WHEEL_110, b"pypi wheel"), _entry(SDIST_110, b"pypi sdist")])
    monkeypatch.setattr(rp, "fetch_file", lambda url: contents[url])
    return contents


def _download(repo: Path, dest: Path) -> int:
    return rp.main(["--repo", str(repo), "download", "--version", "1.1.0", "--dest", str(dest)])


def test_download_writes_the_files_pypi_has(repo, pypi_files, tmp_path):
    dest = tmp_path / "assets"
    assert _download(repo, dest) == 0
    assert {p.name: p.read_bytes() for p in dest.iterdir()} == {WHEEL_110: b"pypi wheel", SDIST_110: b"pypi sdist"}


def test_download_rejects_a_file_that_does_not_match_its_digest(repo, pypi_files, tmp_path, capsys):
    pypi_files[FILES_HOST + SDIST_110] = b"tampered"
    assert _download(repo, tmp_path / "assets") == 1
    assert f"{SDIST_110} downloaded from PyPI does not match" in capsys.readouterr().out


def test_download_rejects_a_version_pypi_does_not_have(repo, tmp_path, capsys):
    assert _download(repo, tmp_path / "assets") == 1
    assert "PyPI has no files for 1.1.0 yet" in capsys.readouterr().out


def test_download_waits_until_pypi_lists_both_the_wheel_and_the_sdist(repo, pypi, monkeypatch, tmp_path, capsys):
    # A stale index page lists only the wheel. Attaching it alone and publishing
    # would leave the release without its sdist for good, so the job must fail and
    # be re-run instead. Once both are listed, both are downloaded.
    contents = {FILES_HOST + WHEEL_110: b"pypi wheel", FILES_HOST + SDIST_110: b"pypi sdist"}
    monkeypatch.setattr(rp, "fetch_file", lambda url: contents[url])
    dest = tmp_path / "assets"

    pypi.append(_entry(WHEEL_110, b"pypi wheel"))
    assert _download(repo, dest) == 1
    assert f"PyPI lists only {WHEEL_110} for 1.1.0 so far" in capsys.readouterr().out
    assert not dest.exists()

    pypi.append(_entry(SDIST_110, b"pypi sdist"))
    assert _download(repo, dest) == 0
    assert sorted(p.name for p in dest.iterdir()) == [WHEEL_110, SDIST_110]
