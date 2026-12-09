"""A package build bumps APP_VERSION for commits that never passed gitrepo's commit flow."""

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from gitrepo.build_package.core import package_operations, version_bumper

from .git_fixtures import Logger, run_git


def _repository(tmp_path: Path, version: str = "1.2.3") -> Path:
    repository = tmp_path / "widgets"
    repository.mkdir()
    run_git(repository, "init", "-b", "main")
    run_git(repository, "config", "user.name", "Bump Test")
    run_git(repository, "config", "user.email", "bump@example.invalid")
    (repository / "PKGBUILD").write_text("pkgname=widgets\n", encoding="utf-8")
    (repository / "widgets.py").write_text(f'APP_VERSION = "{version}"\n', encoding="utf-8")
    run_git(repository, "add", ".")
    run_git(repository, "commit", "-m", "feat: first release")
    return repository


def _commit(repository: Path, message: str) -> None:
    with (repository / "notes.txt").open("a", encoding="utf-8") as notes:
        notes.write(message + "\n")
    run_git(repository, "add", "notes.txt")
    run_git(repository, "commit", "-m", message)


def _context(repository: Path, confirm: bool = True, **overrides) -> SimpleNamespace:
    context = SimpleNamespace(
        repo_path=str(repository),
        _app_version_cache=None,
        _app_version_warning_shown=False,
        logger=Logger(),
        settings={"auto_version_bump": True},
        menu=SimpleNamespace(questions=[]),
    )

    def answer(question, default_yes=True):
        context.menu.questions.append(str(question))
        return confirm

    context.menu.confirm = answer
    for name, value in overrides.items():
        setattr(context, name, value)
    return context


def _version(repository: Path) -> str:
    return (repository / "widgets.py").read_text(encoding="utf-8")


def test_no_new_commits_no_bump(tmp_path):
    repository = _repository(tmp_path)

    assert version_bumper.plan_release_bump(_context(repository)) is None


# Expected versions follow Semantic Versioning 2.0.0: a feature resets the patch,
# a breaking change resets minor and patch; untyped commits count as fixes.
@pytest.mark.parametrize(
    ("messages", "level", "version"),
    [
        (["Fix the scroll routing", "fix: keep the socket short"], "patch", "1.2.4"),
        (["Fix the scroll routing", "feat(tabs): restore tabs after a crash"], "minor", "1.3.0"),
        (["fix!: drop the old settings format", "feat: add a thing"], "major", "2.0.0"),
        (["Refactor the parser\n\nBREAKING CHANGE: the CLI flags changed"], "major", "2.0.0"),
    ],
)
def test_highest_commit_type_decides(tmp_path, messages, level, version):
    repository = _repository(tmp_path)
    for message in messages:
        _commit(repository, message)

    plan = version_bumper.plan_release_bump(_context(repository))

    assert (plan.bump_level, plan.new_version, plan.commit_count) == (level, version, len(messages))


def test_merge_commits_are_ignored(tmp_path):
    repository = _repository(tmp_path)
    run_git(repository, "checkout", "-b", "dev-someone")
    _commit(repository, "Fix a typo")
    run_git(repository, "checkout", "main")
    run_git(repository, "merge", "--no-ff", "-m", "feat: merge pull request", "dev-someone")

    plan = version_bumper.plan_release_bump(_context(repository))

    assert (plan.bump_level, plan.commit_count) == ("patch", 1)


def test_committed_bump_is_final(tmp_path, monkeypatch):
    """A stable build after the testing build of the same commits keeps the version."""
    repository = _repository(tmp_path)
    _commit(repository, "feat: add a thing")
    monkeypatch.chdir(repository)
    assert package_operations._commit_release_bump(_context(repository)) is True

    assert version_bumper.plan_release_bump(_context(repository)) is None


def test_approved_bump_commits_alone(tmp_path, monkeypatch):
    repository = _repository(tmp_path)
    _commit(repository, "feat: add a thing")
    (repository / "draft.txt").write_text("not part of the bump\n", encoding="utf-8")
    monkeypatch.chdir(repository)
    context = _context(repository)

    assert package_operations._commit_release_bump(context) is True

    assert 'APP_VERSION = "1.3.0"' in _version(repository)
    assert run_git(repository, "log", "-1", "--format=%s").stdout.strip() == "chore: bump version to 1.3.0"
    assert run_git(repository, "show", "--name-only", "--format=", "HEAD").stdout.split() == ["widgets.py"]
    assert "1.2.3 → 1.3.0" in context.menu.questions[0]


def test_declined_bump_changes_nothing(tmp_path, monkeypatch):
    repository = _repository(tmp_path)
    _commit(repository, "feat: add a thing")
    head = run_git(repository, "rev-parse", "HEAD").stdout
    monkeypatch.chdir(repository)

    assert package_operations._commit_release_bump(_context(repository, confirm=False)) is True

    assert run_git(repository, "rev-parse", "HEAD").stdout == head
    assert 'APP_VERSION = "1.2.3"' in _version(repository)


def test_setting_disables_release_bump(tmp_path, monkeypatch):
    repository = _repository(tmp_path)
    _commit(repository, "feat: add a thing")
    monkeypatch.chdir(repository)
    context = _context(repository, settings={"auto_version_bump": False})

    assert package_operations._commit_release_bump(context) is True

    assert context.menu.questions == []
    assert 'APP_VERSION = "1.2.3"' in _version(repository)


METAINFO = """<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>org.example.widgets</id>
  <releases>
    <release version="1.2.3" date="2026-01-02"/>
  </releases>
</component>
"""


def _with_metainfo(repository: Path, content: str = METAINFO) -> Path:
    metainfo = repository / "usr" / "share" / "metainfo" / "org.example.widgets.metainfo.xml"
    metainfo.parent.mkdir(parents=True)
    metainfo.write_text(content, encoding="utf-8")
    run_git(repository, "add", ".")
    run_git(repository, "commit", "-m", "Add the metainfo")
    return metainfo


def test_bump_lists_release_in_metainfo(tmp_path, monkeypatch):
    repository = _repository(tmp_path)
    metainfo = _with_metainfo(repository)
    _commit(repository, "feat: add a thing")
    monkeypatch.chdir(repository)
    context = _context(repository)

    assert package_operations._commit_release_bump(context) is True

    today = date.today().isoformat()
    assert f'<release version="1.3.0" date="{today}"/>' in metainfo.read_text(encoding="utf-8")
    committed = run_git(repository, "show", "--name-only", "--format=", "HEAD").stdout.split()
    assert committed == ["usr/share/metainfo/org.example.widgets.metainfo.xml", "widgets.py"]
    assert "usr/share/metainfo/org.example.widgets.metainfo.xml" in context.menu.questions[0]


def test_unreadable_metainfo_still_bumps(tmp_path, monkeypatch):
    repository = _repository(tmp_path)
    metainfo = _with_metainfo(repository, "<component><releases>\n")
    _commit(repository, "fix: a thing")
    monkeypatch.chdir(repository)
    context = _context(repository)

    assert package_operations._commit_release_bump(context) is True

    assert 'APP_VERSION = "1.2.4"' in _version(repository)
    assert metainfo.read_text(encoding="utf-8") == "<component><releases>\n"
    assert any("org.example.widgets.metainfo.xml" in message for _style, message in context.logger.messages)


def test_failed_metainfo_write_restores_version(tmp_path, monkeypatch):
    repository = _repository(tmp_path)
    _with_metainfo(repository)
    _commit(repository, "feat: add a thing")
    head = run_git(repository, "rev-parse", "HEAD").stdout
    monkeypatch.chdir(repository)
    real_write = version_bumper.atomic_write_text

    def write(path, content, *, mode=0o600):
        if str(path).endswith(".metainfo.xml"):
            raise OSError("No space left on device")
        real_write(path, content, mode=mode)

    monkeypatch.setattr(version_bumper, "atomic_write_text", write)

    assert package_operations._commit_release_bump(_context(repository)) is False

    assert 'APP_VERSION = "1.2.3"' in _version(repository)
    assert run_git(repository, "rev-parse", "HEAD").stdout == head


@pytest.mark.parametrize(("branch_type", "bumps"), [("testing", False), ("stable", True), ("extra", True)])
def test_only_published_packages_bump(monkeypatch, branch_type, bumps):
    bumped = []

    def bump(_bp):
        bumped.append(True)
        return False  # stop the journey right after the bump decision

    monkeypatch.setattr(package_operations, "_refuse_before_changes", lambda _bp: False)
    monkeypatch.setattr(package_operations, "_testing_branch_for_current", lambda _bp, _expected="": "dev-tester")
    monkeypatch.setattr(package_operations, "_missing_tokens", lambda _bp: [])
    monkeypatch.setattr(package_operations, "_commit_pending_changes", lambda _bp, _message: True)
    monkeypatch.setattr(package_operations, "_commit_release_bump", bump)
    monkeypatch.setattr(package_operations, "_choose_package_directories", lambda _bp: None)
    bp = SimpleNamespace(
        is_git_repo=True,
        logger=Logger(),
        github_api=SimpleNamespace(ensure_github_token=lambda _logger: True),
        branch_types=lambda: ("testing", "stable", "extra"),
    )

    package_operations.commit_and_generate_package(bp, branch_type)

    assert bool(bumped) is bumps
