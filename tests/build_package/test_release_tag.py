"""A published package leaves origin a v<APP_VERSION> tag, once per version."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from gitrepo.build_package.core import package_operations, release_tag
from gitrepo.build_package.core.release_tag import tag_release

from .git_fixtures import Logger, create_repository_with_remote, run_git


@pytest.fixture
def published(tmp_path, monkeypatch):
    repository, remote = create_repository_with_remote(tmp_path)
    (repository / "widgets.py").write_text('APP_VERSION = "1.3.0"\n', encoding="utf-8")
    run_git(repository, "add", "widgets.py")
    run_git(repository, "commit", "-m", "chore: bump version to 1.3.0")
    run_git(repository, "push", "origin", "main")
    monkeypatch.chdir(repository)
    return repository, remote


def _context(repository: Path, confirm: bool = True) -> SimpleNamespace:
    questions = []

    def answer(question, default_yes=True):
        questions.append(str(question))
        return confirm

    return SimpleNamespace(
        repo_path=str(repository),
        _app_version_cache=None,
        _app_version_warning_shown=False,
        logger=Logger(),
        menu=SimpleNamespace(confirm=answer, questions=questions),
    )


def _remote_tag(remote: Path, tag: str) -> str:
    return run_git(remote, "for-each-ref", "--format=%(*objectname)", f"refs/tags/{tag}").stdout.strip()


def test_tag_points_at_published_main(published):
    repository, remote = published
    context = _context(repository)

    assert tag_release(context, "main") is True

    assert _remote_tag(remote, "v1.3.0") == run_git(repository, "rev-parse", "origin/main").stdout.strip()
    assert "v1.3.0" in context.menu.questions[0]


def test_uncommitted_bump_not_tagged(published):
    """The tag names the version the published commit reports, not the working tree."""
    repository, remote = published
    (repository / "widgets.py").write_text('APP_VERSION = "1.4.0"\n', encoding="utf-8")

    assert tag_release(_context(repository), "main") is True

    assert _remote_tag(remote, "v1.3.0") != ""
    assert _remote_tag(remote, "v1.4.0") == ""


def test_existing_tag_kept(published):
    repository, remote = published
    assert tag_release(_context(repository), "main") is True
    run_git(repository, "commit", "--allow-empty", "-m", "fix: later")
    run_git(repository, "push", "origin", "main")
    tagged = _remote_tag(remote, "v1.3.0")
    context = _context(repository)

    assert tag_release(context, "main") is True

    assert context.menu.questions == []
    assert _remote_tag(remote, "v1.3.0") == tagged


def test_declined_tag_not_created(published):
    repository, remote = published

    assert tag_release(_context(repository, confirm=False), "main") is True

    assert _remote_tag(remote, "v1.3.0") == ""
    assert run_git(repository, "tag", "--list").stdout == ""


def test_rejected_push_leaves_no_local_tag(published, monkeypatch):
    repository, _remote = published
    real_git = release_tag._git

    def git(*args):
        if args[0] == "push":
            return subprocess.CompletedProcess(args, 1, "", "remote rejected")
        return real_git(*args)

    monkeypatch.setattr(release_tag, "_git", git)
    context = _context(repository)

    assert tag_release(context, "main") is False

    assert run_git(repository, "tag", "--list").stdout == ""
    assert any(style == "red" for style, _message in context.logger.messages)


@pytest.mark.parametrize(
    ("branch_type", "started", "tagged"),
    [("testing", True, []), ("stable", True, ["main"]), ("extra", True, ["main"]), ("stable", False, [])],
)
def test_published_build_tags_default_branch(monkeypatch, branch_type, started, tagged):
    calls = []
    branch = "dev-tester" if branch_type == "testing" else "main"
    monkeypatch.setattr(package_operations, "_refuse_before_changes", lambda _bp: False)
    monkeypatch.setattr(package_operations, "_testing_branch_for_current", lambda _bp, _expected="": "dev-tester")
    monkeypatch.setattr(package_operations, "_missing_tokens", lambda _bp: [])
    monkeypatch.setattr(package_operations, "_commit_pending_changes", lambda _bp, _message: True)
    monkeypatch.setattr(package_operations, "_commit_release_bump", lambda _bp: True)
    monkeypatch.setattr(package_operations, "_choose_package_directories", lambda _bp: [""])
    monkeypatch.setattr(package_operations, "_package_name", lambda _bp, _directory: "widgets")
    monkeypatch.setattr(package_operations, "_prepare_working_branch", lambda _bp, _type, _expected: branch)
    monkeypatch.setattr(package_operations, "_show_package_summary", lambda *_args: None)
    monkeypatch.setattr(package_operations, "_confirm_publication", lambda _bp, _question: True)
    monkeypatch.setattr(package_operations, "_trigger_package_workflow", lambda *_args: started)
    monkeypatch.setattr(package_operations, "tag_release", lambda _bp, base: calls.append(base) or True)
    bp = SimpleNamespace(
        is_git_repo=True,
        logger=Logger(),
        github_api=SimpleNamespace(ensure_github_token=lambda _logger: True),
        branch_types=lambda: ("testing", "stable", "extra"),
        dry_run_mode=False,
        organization="big-comm",
    )

    assert package_operations.commit_and_generate_package(bp, branch_type) is started

    assert calls == tagged
