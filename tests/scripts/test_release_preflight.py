"""Tests for ``scripts/release_preflight.py``, the release workflow's decision logic.

The decision functions are tested directly. Each subcommand is also run end to end:
``plan`` against a real temporary git repository, and all of them against a stubbed
PyPI index, so no network is used.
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
    """One file as listed on a PEP 691 project page."""
    return {"filename": filename, "hashes": {"sha256": _sha(data or filename.encode())}, "yanked": yanked}


def _release(version: str, *, yanked: bool | str = False) -> list[dict]:
    return [
        _entry(f"sap_aegis-{version}-py3-none-any.whl", yanked=yanked),
        _entry(f"sap_aegis-{version}.tar.gz", yanked=yanked),
    ]


# --- parse_version ----------------------------------------------------------


@pytest.mark.parametrize("requested", ["1.2.0", "v1.2.0", " 1.2.0 "])
def test_parse_version_accepts_matching_request(requested):
    assert rp.parse_version(requested, "1.2.0") == V("1.2.0")


def test_parse_version_rejects_mismatch_with_pyproject():
    with pytest.raises(rp.ReleaseError, match="pyproject.toml says 1.1.0"):
        rp.parse_version("1.2.0", "1.1.0")


@pytest.mark.parametrize(
    "text",
    [
        "banana",
        "1.2",  # not X.Y.Z
        "1.2.0.0",
        "01.2.0",  # leading zero
        "1.2.0rc01",
        "1.2.0-rc1",  # PEP 440 would normalise these; the tag name would then differ
        "1.2.0.rc1",
        "1.2.0RC1",
        "1.2.0.post1",  # forms this project does not release
        "1.2.0.dev1",
        "1.2.0+build1",  # local versions cannot be uploaded to PyPI
        "v1.2.0",  # the tag, not the version (only the *requested* side may carry a "v")
    ],
)
def test_require_version_rejects_anything_but_release_versions(text):
    with pytest.raises(rp.ReleaseError, match="is not a release version"):
        rp.require_version(text)


def test_parse_version_rejects_pyproject_version_that_is_not_a_release_version():
    with pytest.raises(rp.ReleaseError, match="is not a release version"):
        rp.parse_version("1.2.0-rc1", "1.2.0-rc1")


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


def test_parse_index_reads_versions_digests_and_yanked():
    files = [
        *_release("1.0.0", yanked="broken metadata"),  # PEP 691: a reason string means yanked
        _entry("sap_aegis-1.1.0.tar.gz"),
        {"filename": "sap_aegis-1.2.0.tar.gz", "hashes": {}},  # no sha256: skipped
        _entry("README.txt"),  # not a distribution: skipped
    ]
    index = rp.parse_index(files)
    assert [(f.filename, f.version, f.yanked) for f in index] == [
        ("sap_aegis-1.0.0-py3-none-any.whl", V("1.0.0"), True),
        ("sap_aegis-1.0.0.tar.gz", V("1.0.0"), True),
        ("sap_aegis-1.1.0.tar.gz", V("1.1.0"), False),
    ]


def test_files_for_version_includes_yanked_files():
    index = rp.parse_index([*_release("1.0.0", yanked=True), *_release("1.1.0")])
    assert set(rp.files_for_version(index, V("1.0.0"))) == {
        "sap_aegis-1.0.0-py3-none-any.whl",
        "sap_aegis-1.0.0.tar.gz",
    }
    assert rp.files_for_version(index, V("9.9.9")) == {}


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


def test_delayed_retry_does_not_move_latest_backwards():
    # 1.2.0's release job failed; 1.3.0 shipped; then 1.2.0's job was retried.
    published = {V("1.1.0"), V("1.2.0"), V("1.3.0")}
    assert rp.is_latest(V("1.2.0"), published) is False


def test_tag_that_was_never_published_does_not_block_latest():
    # v1.3.0 was tagged, then abandoned before the upload, so PyPI never had it.
    # The index is the only input, so the stray tag cannot affect 1.2.1.
    index = rp.parse_index([*_release("1.2.0"), *_release("1.2.1")])
    assert rp.is_latest(V("1.2.1"), rp.published_stable_versions(index)) is True


def test_yanked_newer_release_does_not_block_latest():
    index = rp.parse_index([*_release("1.2.0"), *_release("1.3.0", yanked=True)])
    assert rp.is_latest(V("1.2.1"), rp.published_stable_versions(index)) is True


# --- is_yanked / should_promote --------------------------------------------


def test_is_yanked():
    index = rp.parse_index([*_release("1.1.0"), *_release("1.2.0", yanked="defective")])
    assert rp.is_yanked(index, V("1.2.0")) is True
    assert rp.is_yanked(index, V("1.1.0")) is False
    assert rp.is_yanked(index, V("1.3.0")) is False  # not listed (yet): not yanked


def test_should_promote_refuses_a_yanked_candidate():
    # A docs or release retry after maintainers yanked 1.2.0 must not promote it again,
    # even though it is newer than every other release.
    index = rp.parse_index([*_release("1.1.0"), *_release("1.2.0", yanked=True)])
    assert rp.is_latest(V("1.2.0"), rp.published_stable_versions(index)) is True  # hypothetical answer
    assert rp.should_promote(V("1.2.0"), index) is False


def test_should_promote_a_just_uploaded_version_the_index_does_not_list_yet():
    index = rp.parse_index(_release("1.1.0"))
    assert rp.should_promote(V("1.2.0"), index) is True


# --- compare_dist -----------------------------------------------------------

WHEEL = "sap_aegis-1.2.0-py3-none-any.whl"
SDIST = "sap_aegis-1.2.0.tar.gz"


def test_compare_dist_accepts_identical_files():
    files = {WHEEL: "1" * 64, SDIST: "2" * 64}
    rp.compare_dist(files, dict(files), complete=True)


def test_compare_dist_accepts_partial_upload_unless_complete():
    local = {WHEEL: "1" * 64, SDIST: "2" * 64}
    remote = {WHEEL: "1" * 64}  # the sdist upload never happened
    rp.compare_dist(local, remote, complete=False)
    with pytest.raises(rp.ReleaseError, match=f"{SDIST} is not on PyPI"):
        rp.compare_dist(local, remote, complete=True)


def test_compare_dist_accepts_nothing_on_pypi_yet():
    rp.compare_dist({WHEEL: "1" * 64}, {}, complete=False)


def test_compare_dist_rejects_different_bytes():
    with pytest.raises(rp.ReleaseError, match=f"{WHEEL} differs from PyPI"):
        rp.compare_dist({WHEEL: "1" * 64}, {WHEEL: "9" * 64}, complete=False)


def test_compare_dist_rejects_file_missing_locally():
    with pytest.raises(rp.ReleaseError, match=f"{SDIST} is on PyPI but missing here"):
        rp.compare_dist({WHEEL: "1" * 64}, {WHEEL: "1" * 64, SDIST: "2" * 64}, complete=False)


def test_compare_dist_reports_every_problem():
    with pytest.raises(rp.ReleaseError) as exc:
        rp.compare_dist({WHEEL: "1" * 64}, {WHEEL: "9" * 64, SDIST: "2" * 64}, complete=False)
    assert "differs" in str(exc.value) and "missing here" in str(exc.value)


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
    notes = rp.extract_notes(CHANGELOG, "1.0.0")
    assert notes.startswith("First public release.")
    assert notes.rstrip().endswith("releases/tag/v1.0.0")


def test_extract_notes_rejects_missing_section():
    with pytest.raises(rp.ReleaseError, match="Add it in the prepare-release PR"):
        rp.extract_notes(CHANGELOG, "9.9.9")


def test_extract_notes_rejects_empty_section():
    with pytest.raises(rp.ReleaseError, match="is empty"):
        rp.extract_notes("## [1.2.0] - 2027-01-11\n\n\n## [1.1.0]\n\n- x\n", "1.2.0")


# --- plan_release -----------------------------------------------------------


def test_plan_release_outputs():
    plan = rp.plan_release(
        package="sap-aegis",
        version=V("1.1.0"),
        changelog=CHANGELOG,
        tag_commit=None,
        head_sha=HEAD,
        on_pypi=False,
    )
    assert plan.outputs() == {
        "package": "sap-aegis",
        "version": "1.1.0",
        "tag": "v1.1.0",
        "prerelease": "false",
        "rerun": "false",
    }


# --- fetch_index_files ------------------------------------------------------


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
    """A stubbed PyPI index; tests append PEP 691 file entries to the returned list."""
    files: list[dict] = [*_release("1.0.0")]
    monkeypatch.setattr(rp, "fetch_index_files", lambda package: files)
    return files


@pytest.fixture
def repo(tmp_path, monkeypatch, pypi):
    """A repository whose HEAD is a prepared 1.1.0 release, with v1.0.0 tagged before it."""
    _git(tmp_path, "init", "-q")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "sap-aegis"\nversion = "1.0.0"\n')
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG)
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-q", "-m", "release 1.0.0")
    _git(tmp_path, "tag", "-a", "v1.0.0", "-m", "v1.0.0")  # annotated, like the historical tags
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "sap-aegis"\nversion = "1.1.0"\n')
    _git(tmp_path, "commit", "-q", "-am", "chore(release): prepare 1.1.0")

    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github_output"))
    return tmp_path


def _plan(repo: Path, requested: str) -> int:
    head = _git(repo, "rev-parse", "HEAD")
    return rp.main(
        ["--repo", str(repo), "plan", "--requested", requested, "--head-sha", head, "--notes-out", str(repo / "notes")]
    )


def _outputs(repo: Path) -> dict[str, str]:
    lines = (repo / "github_output").read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def test_plan_writes_outputs_notes_and_summary(repo, monkeypatch):
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(repo / "summary.md"))

    assert _plan(repo, "1.1.0") == 0

    assert _outputs(repo) == {
        "package": "sap-aegis",
        "version": "1.1.0",
        "tag": "v1.1.0",
        "prerelease": "false",
        "rerun": "false",
    }
    assert (repo / "notes").read_text() == rp.extract_notes(CHANGELOG, "1.1.0")
    summary = (repo / "summary.md").read_text()
    assert "Release plan for v1.1.0" in summary
    assert "| latest if published now | `true` |" in summary


def test_plan_detects_rerun_on_tagged_head(repo, pypi):
    _git(repo, "tag", "v1.1.0")
    pypi.extend(_release("1.1.0"))  # the earlier run already uploaded

    assert _plan(repo, "1.1.0") == 0
    assert _outputs(repo)["rerun"] == "true"


def test_plan_rejects_tag_on_another_commit(repo, capsys):
    _git(repo, "tag", "v1.1.0", "HEAD~1")

    assert _plan(repo, "1.1.0") == 1
    assert "::error::v1.1.0 already exists" in capsys.readouterr().out
    assert not (repo / "github_output").exists()


def test_plan_rejects_version_on_pypi_without_tag(repo, pypi, capsys):
    pypi.extend(_release("1.1.0"))

    assert _plan(repo, "1.1.0") == 1
    assert "published outside this workflow" in capsys.readouterr().out


def test_plan_rejects_version_not_in_pyproject(repo, capsys):
    assert _plan(repo, "1.2.0") == 1
    assert "::error::Requested 1.2.0, but pyproject.toml says 1.1.0" in capsys.readouterr().out


@pytest.fixture
def dist(repo):
    """A dist/ directory holding a 1.1.0 wheel and sdist."""
    directory = repo / "dist"
    directory.mkdir()
    (directory / "sap_aegis-1.1.0-py3-none-any.whl").write_bytes(b"wheel bytes")
    (directory / "sap_aegis-1.1.0.tar.gz").write_bytes(b"sdist bytes")
    return directory


def _verify(repo: Path, dist: Path, *extra: str) -> int:
    return rp.main(["--repo", str(repo), "verify-dist", "--version", "1.1.0", "--dist", str(dist), *extra])


def test_verify_dist_passes_before_anything_is_uploaded(repo, dist):
    assert _verify(repo, dist) == 0


def test_verify_dist_passes_for_byte_identical_rebuild(repo, dist, pypi):
    pypi.append(_entry("sap_aegis-1.1.0-py3-none-any.whl", b"wheel bytes"))  # partial upload
    assert _verify(repo, dist) == 0


def test_verify_dist_rejects_rebuild_that_differs_from_pypi(repo, dist, pypi, capsys):
    pypi.append(_entry("sap_aegis-1.1.0-py3-none-any.whl", b"bytes from an earlier build"))

    assert _verify(repo, dist) == 1
    out = capsys.readouterr().out
    assert "sap_aegis-1.1.0-py3-none-any.whl differs from PyPI" in out
    assert "Re-run failed jobs" in out


def test_verify_dist_complete_requires_every_file_on_pypi(repo, dist, pypi, capsys):
    pypi.append(_entry("sap_aegis-1.1.0-py3-none-any.whl", b"wheel bytes"))

    assert _verify(repo, dist, "--complete") == 1
    out = capsys.readouterr().out
    assert "sap_aegis-1.1.0.tar.gz is not on PyPI" in out
    assert "do not publish it" in out


def test_verify_dist_complete_passes_when_sets_match(repo, dist, pypi):
    pypi.append(_entry("sap_aegis-1.1.0-py3-none-any.whl", b"wheel bytes"))
    pypi.append(_entry("sap_aegis-1.1.0.tar.gz", b"sdist bytes"))
    assert _verify(repo, dist, "--complete") == 0


def test_verify_dist_complete_rejects_nothing_on_pypi(repo, dist, capsys):
    assert _verify(repo, dist, "--complete") == 1
    assert "PyPI has no files for sap-aegis 1.1.0 yet" in capsys.readouterr().out


def test_sha256_files_ignores_non_distribution_files(dist):
    (dist / ".gitignore").write_text("*\n")  # written by `uv build`
    (dist / "notes.txt").write_text("x")
    assert rp.sha256_files(dist) == {
        "sap_aegis-1.1.0-py3-none-any.whl": _sha(b"wheel bytes"),
        "sap_aegis-1.1.0.tar.gz": _sha(b"sdist bytes"),
    }


def test_verify_dist_blocks_a_retry_that_would_mix_two_builds(repo, dist, pypi, capsys):
    # Run A built dist/ and failed before uploading. A fresh run B rebuilt the same
    # commit with different bytes, uploaded only its wheel, and failed. Retrying A's
    # publish job (which skips A's preflight) must not add A's sdist next to B's wheel;
    # the publish job runs this check right before uploading.
    pypi.append(_entry("sap_aegis-1.1.0-py3-none-any.whl", b"run B wheel bytes"))

    assert _verify(repo, dist) == 1
    assert "sap_aegis-1.1.0-py3-none-any.whl differs from PyPI" in capsys.readouterr().out


# --- recovery across two runs -----------------------------------------------
#
# The workflow's job order can't run in pytest, so these replay each sequence through
# the checks the jobs run, with PyPI changing between steps:
#   stage    verify-dist             before creating or replacing draft assets
#   publish  verify-dist             right before uploading
#   release  verify-dist --complete  before re-attaching its files to the draft


def _build(repo: Path, run: str) -> Path:
    """dist/ of one run: same commit, but bytes that differ between runs."""
    directory = repo / f"dist-{run}"
    directory.mkdir()
    for name in ("sap_aegis-1.1.0-py3-none-any.whl", "sap_aegis-1.1.0.tar.gz"):
        (directory / name).write_bytes(f"{run} {name}".encode())
    return directory


def _upload(pypi: list, dist: Path, *names: str) -> None:
    pypi.extend(_entry(name, (dist / name).read_bytes()) for name in names)


def test_retried_stage_cannot_replace_the_draft_of_a_run_that_has_uploaded(repo, pypi):
    a, b = _build(repo, "A"), _build(repo, "B")
    # 1. A's stage fails. 2. B stages and uploads only its wheel.
    assert _verify(repo, b) == 0  # B's stage check
    _upload(pypi, b, "sap_aegis-1.1.0-py3-none-any.whl")
    # 3. Retrying A: its stage check stops it before it replaces B's draft assets.
    assert _verify(repo, a) == 1
    # 4. Retrying B: the upload check passes, B finishes, and B's files are exactly PyPI's.
    assert _verify(repo, b) == 0
    _upload(pypi, b, "sap_aegis-1.1.0.tar.gz")
    assert _verify(repo, b, "--complete") == 0


def test_run_that_uploads_repairs_a_draft_overwritten_before_any_upload(repo, pypi):
    a, b = _build(repo, "A"), _build(repo, "B")
    # B stages, then fails before uploading. Retrying A's stage still passes (nothing
    # on PyPI to compare with) and replaces the draft with A's files; A fails too.
    assert _verify(repo, b) == 0
    assert _verify(repo, a) == 0
    # Retrying B uploads B's files.
    assert _verify(repo, b) == 0
    _upload(pypi, b, "sap_aegis-1.1.0-py3-none-any.whl", "sap_aegis-1.1.0.tar.gz")
    # B's release job may re-attach B's files to the draft: they are exactly PyPI's.
    assert _verify(repo, b, "--complete") == 0
    # A's files never may: the draft can only ever be repaired toward PyPI.
    assert _verify(repo, a, "--complete") == 1


@pytest.mark.parametrize(
    ("published", "yanked", "version", "expected"),
    [
        (["1.1.0"], [], "1.1.0", "true"),  # just published, newest
        (["1.1.0", "1.2.0"], [], "1.1.0", "false"),  # delayed retry after 1.2.0 shipped
        ([], [], "1.1.0", "true"),  # index not updated yet: still newest
        (["1.1.0"], ["1.2.0"], "1.2.0", "false"),  # retry of a release that was yanked since
    ],
)
def test_latest_subcommand(repo, pypi, published, yanked, version, expected):
    pypi.clear()
    for v in published:
        pypi.extend(_release(v))
    for v in yanked:
        pypi.extend(_release(v, yanked=True))

    assert rp.main(["--repo", str(repo), "latest", "--version", version]) == 0
    assert _outputs(repo) == {"latest": expected}
