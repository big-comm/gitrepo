import subprocess

import pytest
from pathlib import Path
from types import SimpleNamespace

from gitrepo.build_package.core import package_operations
from gitrepo.build_package.core.conflict_resolver import ConflictResolver
from gitrepo.build_package.core.git_utils import GitUtils


def run_git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args],
        cwd=repository,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def create_repository(tmp_path: Path, default_branch: str = "main") -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    repository = tmp_path / "work"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    repository.mkdir()
    run_git(repository, "init", "-b", default_branch)
    run_git(repository, "config", "user.name", "Package Test")
    run_git(repository, "config", "user.email", "package@example.invalid")
    (repository / "base.txt").write_text("base\n", encoding="utf-8")
    run_git(repository, "add", "base.txt")
    run_git(repository, "commit", "-m", "base")
    run_git(repository, "remote", "add", "origin", str(remote))
    run_git(repository, "push", "-u", "origin", default_branch)
    return repository, remote


def clone_main(remote: Path, destination: Path) -> Path:
    subprocess.run(
        ["git", "clone", "-b", "main", str(remote), str(destination)],
        check=True,
        capture_output=True,
    )
    run_git(destination, "config", "user.name", "Remote Package Test")
    run_git(destination, "config", "user.email", "remote-package@example.invalid")
    return destination


class Logger:
    def __init__(self):
        self.messages = []
        self.summaries = []

    def log(self, style, message):
        self.messages.append((style, message))

    def display_summary(self, title, data):
        self.summaries.append((title, data))


class Menu:
    def __init__(self, answer=True, choice=None):
        self.answer = answer
        self.choice = choice
        self.questions = []
        self.menus = []

    def confirm(self, question, default_yes=True):
        self.questions.append(question)
        assert default_yes is False
        return self.answer

    def show_menu(self, title, options, default_index=None):
        self.menus.append((title, options))
        if self.choice is None:
            return None
        return (self.choice, options[self.choice])


def build_package(menu=None):
    return SimpleNamespace(
        logger=Logger(),
        menu=menu or Menu(),
        dry_run_mode=False,
        github_user_name="tester",
        settings={"auto_version_bump": True},
        repo_path=None,
        _app_version_cache=None,
        _app_version_warning_shown=False,
    )


def test_repository_type_label_is_translated_only_for_display(monkeypatch):
    monkeypatch.setattr(package_operations, "_", lambda text: f"<{text}>")

    assert package_operations._branch_type_label("testing") == "<Testing>"
    assert package_operations._branch_type_label("stable") == "<Stable>"
    assert package_operations._branch_type_label("extra") == "<Extra>"
    assert package_operations._branch_type_label("custom") == "custom"


def test_stable_promotion_is_atomic_and_restores_source_branch(tmp_path, monkeypatch):
    repository, remote = create_repository(tmp_path)
    run_git(repository, "checkout", "-b", "dev-tester")
    (repository / "feature.txt").write_text("feature\n", encoding="utf-8")
    run_git(repository, "add", "feature.txt")
    run_git(repository, "commit", "-m", "feature")
    run_git(repository, "push", "-u", "origin", "dev-tester")

    peer = clone_main(remote, tmp_path / "peer")
    (peer / "main.txt").write_text("main update\n", encoding="utf-8")
    run_git(peer, "add", "main.txt")
    run_git(peer, "commit", "-m", "main update")
    run_git(peer, "push", "origin", "main")

    monkeypatch.chdir(repository)
    bp = build_package()
    assert package_operations._merge_to_main(bp, "dev-tester")

    remote_main = run_git(remote, "rev-parse", "refs/heads/main")
    remote_development = run_git(remote, "rev-parse", "refs/heads/dev-tester")
    assert remote_main == remote_development
    assert run_git(repository, "rev-parse", "refs/heads/main") == remote_main
    assert run_git(repository, "branch", "--show-current") == "dev-tester"
    assert (repository / "feature.txt").is_file()
    assert (repository / "main.txt").is_file()
    assert "--atomic" in bp.menu.questions[0]


def test_stable_promotion_preserves_local_only_main_without_publishing_it(tmp_path, monkeypatch):
    repository, remote = create_repository(tmp_path)
    run_git(repository, "checkout", "-b", "dev-tester")
    (repository / "feature.txt").write_text("feature\n", encoding="utf-8")
    run_git(repository, "add", "feature.txt")
    run_git(repository, "commit", "-m", "feature")
    run_git(repository, "push", "-u", "origin", "dev-tester")

    run_git(repository, "checkout", "main")
    (repository / "local-main.txt").write_text("unpublished\n", encoding="utf-8")
    run_git(repository, "add", "local-main.txt")
    run_git(repository, "commit", "-m", "local-only main")
    local_main = run_git(repository, "rev-parse", "HEAD")

    peer = clone_main(remote, tmp_path / "peer")
    (peer / "remote-main.txt").write_text("remote\n", encoding="utf-8")
    run_git(peer, "add", "remote-main.txt")
    run_git(peer, "commit", "-m", "remote main")
    run_git(peer, "push", "origin", "main")
    run_git(repository, "checkout", "dev-tester")

    monkeypatch.chdir(repository)
    bp = build_package()
    assert package_operations._merge_to_main(bp, "dev-tester")

    backups = run_git(
        repository,
        "branch",
        "--format=%(refname:short)",
        "--list",
        "backup/main-before-stable-*",
    ).splitlines()
    assert len(backups) == 1
    assert run_git(repository, "rev-parse", backups[0]) == local_main
    assert "local-main.txt" not in run_git(remote, "ls-tree", "-r", "--name-only", "refs/heads/main").splitlines()
    assert run_git(remote, "rev-parse", "refs/heads/main") == run_git(remote, "rev-parse", "refs/heads/dev-tester")
    assert any(backups[0] in message for _style, message in bp.logger.messages)


def test_stable_promotion_retries_an_atomic_remote_race(tmp_path, monkeypatch):
    repository, remote = create_repository(tmp_path)
    run_git(repository, "checkout", "-b", "dev-tester")
    (repository / "feature.txt").write_text("feature\n", encoding="utf-8")
    run_git(repository, "add", "feature.txt")
    run_git(repository, "commit", "-m", "feature")
    run_git(repository, "push", "-u", "origin", "dev-tester")
    peer = clone_main(remote, tmp_path / "peer")

    original_run = package_operations.subprocess._subprocess.run
    race_injected = False
    promotion = [
        "git",
        "push",
        "--atomic",
        "origin",
        "refs/heads/dev-tester:refs/heads/dev-tester",
        "refs/heads/dev-tester:refs/heads/main",
    ]

    def run_with_remote_race(command, *args, **kwargs):
        nonlocal race_injected
        if command == promotion and not race_injected:
            race_injected = True
            (peer / "race.txt").write_text("remote race\n", encoding="utf-8")
            original_run(["git", "add", "race.txt"], cwd=peer, check=True, capture_output=True)
            original_run(
                ["git", "commit", "-m", "concurrent main update"],
                cwd=peer,
                check=True,
                capture_output=True,
            )
            original_run(["git", "push", "origin", "main"], cwd=peer, check=True, capture_output=True)
        return original_run(command, *args, **kwargs)

    monkeypatch.setattr(package_operations.subprocess._subprocess, "run", run_with_remote_race)
    monkeypatch.setattr(package_operations, "_", lambda message: message)
    monkeypatch.chdir(repository)
    bp = build_package()
    assert package_operations._merge_to_main(bp, "dev-tester")

    assert race_injected
    assert (repository / "race.txt").read_text(encoding="utf-8") == "remote race\n"
    assert run_git(remote, "rev-parse", "refs/heads/main") == run_git(remote, "rev-parse", "refs/heads/dev-tester")
    assert any("retry" in message.lower() for _style, message in bp.logger.messages)


def create_conflicting_promotion(tmp_path: Path) -> tuple[Path, Path]:
    """Leave dev-tester and origin/main editing the same line."""
    repository, remote = create_repository(tmp_path)
    run_git(repository, "checkout", "-b", "dev-tester")
    (repository / "base.txt").write_text("local line\n", encoding="utf-8")
    run_git(repository, "commit", "-am", "local edit")
    run_git(repository, "push", "-u", "origin", "dev-tester")

    peer = clone_main(remote, tmp_path / "peer")
    (peer / "base.txt").write_text("remote line\n", encoding="utf-8")
    run_git(peer, "commit", "-am", "remote edit")
    run_git(peer, "push", "origin", "main")
    return repository, remote


def test_stable_conflict_offers_resolution_instead_of_only_reporting_it(tmp_path, monkeypatch):
    repository, remote = create_conflicting_promotion(tmp_path)

    monkeypatch.setattr(package_operations, "_", lambda message: message)
    monkeypatch.chdir(repository)
    bp = build_package()
    bp.conflict_resolver = ConflictResolver(bp.logger, bp.menu)

    assert package_operations._merge_to_main(bp, "dev-tester")

    questions = "\n".join(bp.menu.questions)
    assert "base.txt" in questions
    assert (repository / "base.txt").read_text(encoding="utf-8") == "local line\n"
    assert run_git(remote, "rev-parse", "refs/heads/main") == run_git(remote, "rev-parse", "refs/heads/dev-tester")
    assert run_git(repository, "branch", "--show-current") == "dev-tester"


def test_stable_conflict_reports_the_files_and_the_manual_commands(tmp_path, monkeypatch):
    repository, remote = create_conflicting_promotion(tmp_path)
    head_before = run_git(repository, "rev-parse", "HEAD")
    remote_main_before = run_git(remote, "rev-parse", "refs/heads/main")

    monkeypatch.setattr(package_operations, "_", lambda message: message)
    monkeypatch.chdir(repository)
    bp = build_package()

    assert package_operations._merge_to_main(bp, "dev-tester") is False

    message = "\n".join(message for _style, message in bp.logger.messages)
    assert "base.txt" in message
    assert "git checkout --ours -- base.txt" in message
    assert "git checkout --theirs -- base.txt" in message
    assert run_git(repository, "rev-parse", "HEAD") == head_before
    assert run_git(remote, "rev-parse", "refs/heads/main") == remote_main_before
    assert run_git(repository, "status", "--short") == ""
    assert run_git(repository, "branch", "--show-current") == "dev-tester"


def test_translation_catalog_conflicts_are_decided_once(tmp_path, monkeypatch):
    repository, remote = create_repository(tmp_path)
    for name in ("locale/app.pot", "locale/en.po"):
        path = repository / name
        path.parent.mkdir(exist_ok=True)
        path.write_text('msgid "base"\n', encoding="utf-8")
    run_git(repository, "add", "locale")
    run_git(repository, "commit", "-m", "catalogs")
    run_git(repository, "push", "origin", "main")

    run_git(repository, "checkout", "-b", "dev-tester")
    (repository / "locale/app.pot").write_text('msgid "local"\n', encoding="utf-8")
    (repository / "locale/en.po").write_text('msgid "local"\n', encoding="utf-8")
    run_git(repository, "commit", "-am", "local catalogs")
    run_git(repository, "push", "-u", "origin", "dev-tester")

    peer = clone_main(remote, tmp_path / "peer")
    (peer / "locale/app.pot").write_text('msgid "translated"\n', encoding="utf-8")
    (peer / "locale/en.po").write_text('msgid "translated"\n', encoding="utf-8")
    run_git(peer, "commit", "-am", "translate 26-08-06_15:00")
    run_git(peer, "push", "origin", "main")

    monkeypatch.setattr(package_operations, "_", lambda message: message)
    monkeypatch.chdir(repository)
    # Option 0 keeps the local catalogs for every conflicted file at once.
    bp = build_package(menu=Menu(choice=0))
    bp.conflict_resolver = ConflictResolver(bp.logger, bp.menu)

    assert package_operations._merge_to_main(bp, "dev-tester")

    assert len(bp.menu.menus) == 1
    title, options = bp.menu.menus[0]
    assert "locale/app.pot" in title and "locale/en.po" in title
    assert len(options) == 3
    assert (repository / "locale/en.po").read_text(encoding="utf-8") == 'msgid "local"\n'
    assert run_git(remote, "rev-parse", "refs/heads/main") == run_git(remote, "rev-parse", "refs/heads/dev-tester")


def test_translation_catalog_conflicts_can_take_the_remote_version(tmp_path, monkeypatch):
    repository, remote = create_repository(tmp_path)
    (repository / "locale").mkdir()
    (repository / "locale/en.po").write_text('msgid "base"\n', encoding="utf-8")
    run_git(repository, "add", "locale")
    run_git(repository, "commit", "-m", "catalog")
    run_git(repository, "push", "origin", "main")

    run_git(repository, "checkout", "-b", "dev-tester")
    (repository / "locale/en.po").write_text('msgid "local"\n', encoding="utf-8")
    run_git(repository, "commit", "-am", "local catalog")
    run_git(repository, "push", "-u", "origin", "dev-tester")

    peer = clone_main(remote, tmp_path / "peer")
    (peer / "locale/en.po").write_text('msgid "translated"\n', encoding="utf-8")
    run_git(peer, "commit", "-am", "translate 26-08-06_15:00")
    run_git(peer, "push", "origin", "main")

    monkeypatch.setattr(package_operations, "_", lambda message: message)
    monkeypatch.chdir(repository)
    bp = build_package(menu=Menu(choice=1))
    bp.conflict_resolver = ConflictResolver(bp.logger, bp.menu)

    assert package_operations._merge_to_main(bp, "dev-tester")
    assert (repository / "locale/en.po").read_text(encoding="utf-8") == 'msgid "translated"\n'


def test_source_conflicts_are_never_grouped_as_translations(tmp_path, monkeypatch):
    repository, _remote = create_conflicting_promotion(tmp_path)

    monkeypatch.setattr(package_operations, "_", lambda message: message)
    monkeypatch.chdir(repository)
    bp = build_package(menu=Menu(choice=0))
    bp.conflict_resolver = ConflictResolver(bp.logger, bp.menu)

    assert package_operations._merge_to_main(bp, "dev-tester")

    assert bp.menu.menus == []


@pytest.mark.parametrize("set_head", [True, False])
def test_stable_promotion_goes_to_a_master_default_branch(tmp_path, monkeypatch, set_head):
    """A repository whose default branch is master is published through master,
    whether or not the clone knows origin/HEAD, and gets no main branch."""
    repository, remote = create_repository(tmp_path, "master")
    if set_head:
        run_git(repository, "remote", "set-head", "origin", "master")
    run_git(repository, "checkout", "-b", "dev-tester")
    (repository / "feature.txt").write_text("feature\n", encoding="utf-8")
    run_git(repository, "add", "feature.txt")
    run_git(repository, "commit", "-m", "feature")
    run_git(repository, "push", "-u", "origin", "dev-tester")

    monkeypatch.chdir(repository)
    bp = build_package()
    assert package_operations._merge_to_main(bp, "dev-tester")

    assert run_git(remote, "rev-parse", "refs/heads/master") == run_git(remote, "rev-parse", "refs/heads/dev-tester")
    assert run_git(remote, "for-each-ref", "--format=%(refname)", "refs/heads/main") == ""
    assert "refs/heads/dev-tester:refs/heads/master" in str(bp.menu.questions[0])
    assert run_git(repository, "branch", "--show-current") == "dev-tester"


def test_stable_follows_a_default_branch_changed_after_cloning(tmp_path, monkeypatch):
    """A clone made while origin's default was master publishes to main once
    origin's default moved there, though its origin/HEAD still says master."""
    repository, remote = create_repository(tmp_path, "master")
    run_git(repository, "remote", "set-head", "origin", "master")
    run_git(remote, "branch", "main", "master")
    run_git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
    master_before = run_git(remote, "rev-parse", "refs/heads/master")
    run_git(repository, "checkout", "-b", "dev-tester")
    (repository / "feature.txt").write_text("feature\n", encoding="utf-8")
    run_git(repository, "add", "feature.txt")
    run_git(repository, "commit", "-m", "feature")
    run_git(repository, "push", "-u", "origin", "dev-tester")

    monkeypatch.chdir(repository)
    bp = build_package()
    assert package_operations._prepare_working_branch(bp, "stable") == "main"

    assert run_git(remote, "rev-parse", "refs/heads/main") == run_git(remote, "rev-parse", "refs/heads/dev-tester")
    assert run_git(remote, "rev-parse", "refs/heads/master") == master_before


def test_stable_follows_a_default_branch_renamed_after_cloning(tmp_path, monkeypatch):
    """A clone made before origin renamed master to main publishes to main and
    never brings master back."""
    repository, remote = create_repository(tmp_path, "master")
    run_git(repository, "remote", "set-head", "origin", "master")
    run_git(repository, "checkout", "-b", "dev-tester")
    (repository / "feature.txt").write_text("feature\n", encoding="utf-8")
    run_git(repository, "add", "feature.txt")
    run_git(repository, "commit", "-m", "feature")
    run_git(repository, "push", "-u", "origin", "dev-tester")
    run_git(remote, "branch", "-m", "master", "main")
    run_git(remote, "symbolic-ref", "HEAD", "refs/heads/main")

    monkeypatch.chdir(repository)
    bp = build_package()
    assert package_operations._prepare_working_branch(bp, "stable") == "main"

    assert run_git(remote, "rev-parse", "refs/heads/main") == run_git(remote, "rev-parse", "refs/heads/dev-tester")
    assert run_git(remote, "for-each-ref", "--format=%(refname)", "refs/heads/master") == ""


def test_default_branch_skips_a_deleted_recorded_head(tmp_path, monkeypatch):
    """An origin/HEAD naming a branch origin no longer has is not trusted."""
    repository, _remote = create_repository(tmp_path, "master")
    run_git(repository, "push", "origin", "master:main")
    run_git(repository, "fetch", "origin")
    run_git(repository, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/gone")
    monkeypatch.chdir(repository)
    assert GitUtils.default_branch() == "main"


def test_alignment_failure_reports_that_remote_promotion_already_succeeded(monkeypatch):
    monkeypatch.setattr(package_operations, "_", lambda message: message)
    monkeypatch.setattr(GitUtils, "has_changes", staticmethod(lambda: False))
    monkeypatch.setattr(GitUtils, "ref_exists", staticmethod(lambda _ref: True))
    monkeypatch.setattr(GitUtils, "get_current_branch", staticmethod(lambda: "dev-tester"))
    monkeypatch.setattr(
        package_operations.subprocess,
        "run_git",
        lambda command, **_kwargs: subprocess.CompletedProcess(command, 0, stdout="", stderr=""),
    )
    monkeypatch.setattr(package_operations, "_create_main_backup_if_needed", lambda _bp, _base: "")
    monkeypatch.setattr(package_operations, "_sync_source_and_promote_main", lambda _bp, _branch, _base: True)

    def fail_alignment(_base):
        raise subprocess.CalledProcessError(1, ["git", "branch"], stderr="alignment failed")

    monkeypatch.setattr(package_operations, "_align_local_main", fail_alignment)
    bp = build_package()

    assert package_operations._merge_to_main(bp, "dev-tester") is False
    message = "\n".join(message for _style, message in bp.logger.messages)
    assert "dev-tester" in message
    assert "main" in message
    assert "published" in message
    assert "alignment failed" in message


def test_stable_from_main_publishes_local_commits_before_dispatch(tmp_path, monkeypatch):
    repository, remote = create_repository(tmp_path)
    (repository / "release.txt").write_text("release\n", encoding="utf-8")
    run_git(repository, "add", "release.txt")
    run_git(repository, "commit", "-m", "local release")
    local_head = run_git(repository, "rev-parse", "HEAD")
    dispatches = []

    class GitHubAPI:
        @staticmethod
        def ensure_github_token(_logger):
            return True

        @staticmethod
        def trigger_workflow(package, branch_type, branch, aur, tmate, logger, base=""):
            remote_head = run_git(remote, "rev-parse", "refs/heads/main")
            dispatches.append((package, branch_type, branch, aur, tmate, logger, base, remote_head))
            return True

    monkeypatch.chdir(repository)
    monkeypatch.setattr(GitUtils, "get_package_name", staticmethod(lambda: "demo"))
    bp = build_package()
    bp.is_git_repo = True
    bp.github_api = GitHubAPI()
    bp.organization = "example"
    bp.args = SimpleNamespace(commit=None)
    assert package_operations.commit_and_generate_package(bp, "stable")

    assert dispatches[0][1:3] == ("stable", "")
    assert dispatches[0][-2:] == ("main", local_head)
    assert len(bp.menu.questions) == 2
    assert "--atomic" not in bp.menu.questions[0]
    assert "refs/heads/main:refs/heads/main" in bp.menu.questions[0]


def test_stable_uses_package_name_after_main_sync(tmp_path, monkeypatch):
    repository, remote = create_repository(tmp_path)
    (repository / "PKGBUILD").write_text("pkgname=old-demo\n", encoding="utf-8")
    run_git(repository, "add", "PKGBUILD")
    run_git(repository, "commit", "-m", "old package name")
    run_git(repository, "push", "origin", "main")
    run_git(repository, "checkout", "-b", "dev-tester")
    run_git(repository, "push", "-u", "origin", "dev-tester")

    peer = clone_main(remote, tmp_path / "peer")
    (peer / "PKGBUILD").write_text("pkgname=new-demo\n", encoding="utf-8")
    run_git(peer, "commit", "-am", "new package name")
    run_git(peer, "push", "origin", "main")
    package_names = []
    dispatches = []

    def read_package_name():
        package_name = (repository / "PKGBUILD").read_text(encoding="utf-8").split("=", 1)[1].strip()
        package_names.append(package_name)
        return package_name

    class GitHubAPI:
        @staticmethod
        def ensure_github_token(_logger):
            return True

        @staticmethod
        def trigger_workflow(package, branch_type, branch, aur, tmate, logger, base=""):
            dispatches.append((package, branch_type, branch, aur, tmate, logger, base))
            return True

    monkeypatch.chdir(repository)
    monkeypatch.setattr(GitUtils, "get_package_name", staticmethod(read_package_name))
    bp = build_package()
    bp.is_git_repo = True
    bp.github_api = GitHubAPI()
    bp.organization = "example"
    bp.args = SimpleNamespace(commit=None)

    assert package_operations.commit_and_generate_package(bp, "stable")

    assert package_names == ["old-demo", "new-demo"]
    assert dispatches[0][:3] == ("new-demo", "stable", "")
    assert dispatches[0][-1] == "main"
    assert (repository / "PKGBUILD").read_text(encoding="utf-8") == "pkgname=new-demo\n"


def test_testing_publishes_selected_personal_branch_before_dispatch(tmp_path, monkeypatch):
    repository, remote = create_repository(tmp_path)
    run_git(repository, "checkout", "-b", "dev-selected")
    (repository / "testing.txt").write_text("testing\n", encoding="utf-8")
    run_git(repository, "add", "testing.txt")
    run_git(repository, "commit", "-m", "testing")
    selected_head = run_git(repository, "rev-parse", "HEAD")
    run_git(repository, "config", "--local", "gitrepo.personalBranch", "dev-selected")

    dispatches = []

    class GitHubAPI:
        @staticmethod
        def ensure_github_token(_logger):
            return True

        @staticmethod
        def trigger_workflow(package, branch_type, branch, aur, tmate, logger):
            remote_head = run_git(remote, "rev-parse", "refs/heads/dev-selected")
            dispatches.append((package, branch_type, branch, aur, tmate, logger, remote_head))
            return True

    monkeypatch.chdir(repository)
    monkeypatch.setattr(GitUtils, "get_package_name", staticmethod(lambda: "demo"))
    bp = build_package()
    bp.is_git_repo = True
    bp.github_api = GitHubAPI()
    bp.organization = "example"
    bp.args = SimpleNamespace(commit=None)

    assert package_operations.commit_and_generate_package(bp, "testing")

    assert dispatches[0][1:3] == ("testing", "dev-selected")
    assert dispatches[0][-1] == selected_head
    assert len(bp.menu.questions) == 2
    assert "git push -u origin refs/heads/dev-selected:refs/heads/dev-selected" in bp.menu.questions[0]


def test_testing_branch_mismatch_stops_before_commit_or_dispatch(tmp_path, monkeypatch):
    repository, _remote = create_repository(tmp_path)
    run_git(repository, "branch", "dev-selected")
    run_git(repository, "checkout", "-b", "feature-work")
    run_git(repository, "config", "--local", "gitrepo.personalBranch", "dev-selected")
    (repository / "pending.txt").write_text("must stay pending\n", encoding="utf-8")
    head_before = run_git(repository, "rev-parse", "HEAD")
    commit_calls = []

    class GitHubAPI:
        @staticmethod
        def ensure_github_token(_logger):
            return True

        @staticmethod
        def trigger_workflow(*_args):
            raise AssertionError("a mismatched branch must not be dispatched")

    def commit_and_push(_bp):
        commit_calls.append(True)
        return True

    monkeypatch.chdir(repository)
    monkeypatch.setattr(package_operations, "commit_and_push", commit_and_push)
    monkeypatch.setattr(
        GitUtils,
        "get_package_name",
        staticmethod(lambda: (_ for _ in ()).throw(AssertionError("package lookup must happen after preflight"))),
    )
    bp = build_package()
    bp.is_git_repo = True
    bp.github_api = GitHubAPI()
    bp.organization = "example"
    bp.args = SimpleNamespace(commit=None)

    assert package_operations.commit_and_generate_package(bp, "testing", "feat: pending") is False

    assert commit_calls == []
    assert run_git(repository, "rev-parse", "HEAD") == head_before
    assert run_git(repository, "status", "--short") == "?? pending.txt"
    message = "\n".join(message for _style, message in bp.logger.messages)
    assert "dev-selected" in message
    assert "feature-work" in message
    assert not bp.menu.questions


def test_testing_revalidates_the_selected_branch_after_commit_step(tmp_path, monkeypatch):
    repository, _remote = create_repository(tmp_path)
    run_git(repository, "checkout", "-b", "dev-selected")
    run_git(repository, "config", "--local", "gitrepo.personalBranch", "dev-selected")
    commit_calls = []

    class GitHubAPI:
        @staticmethod
        def ensure_github_token(_logger):
            return True

        @staticmethod
        def trigger_workflow(*_args):
            raise AssertionError("a changed target must not be dispatched")

    def change_target_during_commit(_bp, _message):
        commit_calls.append(True)
        run_git(repository, "config", "--local", "gitrepo.personalBranch", "dev-other")
        return True

    monkeypatch.chdir(repository)
    monkeypatch.setattr(package_operations, "_commit_pending_changes", change_target_during_commit)
    monkeypatch.setattr(GitUtils, "get_package_name", staticmethod(lambda: "demo"))
    bp = build_package()
    bp.is_git_repo = True
    bp.github_api = GitHubAPI()
    bp.organization = "example"
    bp.args = SimpleNamespace(commit=None)

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert commit_calls == [True]
    assert not bp.menu.questions
    message = "\n".join(message for _style, message in bp.logger.messages)
    assert "dev-selected" in message
    assert "dev-other" in message


def test_testing_refuses_to_dispatch_a_missing_personal_branch(tmp_path, monkeypatch):
    """Declining to create the branch must leave the dispatch unsent."""
    repository, _remote = create_repository(tmp_path)
    run_git(repository, "config", "--local", "gitrepo.personalBranch", "dev-missing")

    class GitHubAPI:
        @staticmethod
        def ensure_github_token(_logger):
            return True

        @staticmethod
        def trigger_workflow(*_args):
            raise AssertionError("a missing branch must not be dispatched")

    monkeypatch.chdir(repository)
    monkeypatch.setattr(GitUtils, "get_package_name", staticmethod(lambda: "demo"))
    bp = build_package(Menu(answer=False))
    bp.is_git_repo = True
    bp.github_api = GitHubAPI()
    bp.organization = "example"
    bp.args = SimpleNamespace(commit=None)

    assert package_operations.commit_and_generate_package(bp, "testing") is False
    # The offer is made, and refusing it changes nothing in the repository.
    assert any("dev-missing" in str(question) for question in bp.menu.questions)
    assert GitUtils.get_current_branch() == "main"
    assert not GitUtils.ref_exists("refs/heads/dev-missing")
    assert any("dev-missing" in message for _style, message in bp.logger.messages)


def test_testing_offers_to_create_the_missing_personal_branch(tmp_path, monkeypatch):
    """A branch that was never created is not something switching can fix."""
    repository, remote = create_repository(tmp_path)
    run_git(repository, "config", "--local", "gitrepo.personalBranch", "dev-fresh")
    dispatched = []

    class GitHubAPI:
        @staticmethod
        def ensure_github_token(_logger):
            return True

        @staticmethod
        def trigger_workflow(*args, **extra):
            dispatched.append(args)
            return True

    monkeypatch.chdir(repository)
    monkeypatch.setattr(GitUtils, "get_package_name", staticmethod(lambda: "demo"))
    bp = build_package()
    bp.is_git_repo = True
    bp.github_api = GitHubAPI()
    bp.organization = "example"
    bp.args = SimpleNamespace(commit=None)

    assert package_operations.commit_and_generate_package(bp, "testing") is True

    # Created, checked out, and published: the workflow resolves the build from
    # origin by branch name, so an unpushed branch would build nothing.
    assert GitUtils.get_current_branch() == "dev-fresh"
    assert GitUtils.ref_exists("refs/heads/dev-fresh")
    assert run_git(remote, "rev-parse", "refs/heads/dev-fresh").strip()
    assert dispatched


def test_testing_does_not_offer_to_create_an_existing_branch(tmp_path, monkeypatch):
    """An existing branch is a branch to switch to, not one to create."""
    repository, _remote = create_repository(tmp_path)
    run_git(repository, "branch", "dev-existing")
    run_git(repository, "config", "--local", "gitrepo.personalBranch", "dev-existing")

    class GitHubAPI:
        @staticmethod
        def ensure_github_token(_logger):
            return True

        @staticmethod
        def trigger_workflow(*_args):
            raise AssertionError("the inactive branch must not be dispatched")

    monkeypatch.chdir(repository)
    monkeypatch.setattr(GitUtils, "get_package_name", staticmethod(lambda: "demo"))
    bp = build_package()
    bp.is_git_repo = True
    bp.github_api = GitHubAPI()
    bp.organization = "example"
    bp.args = SimpleNamespace(commit=None)

    assert package_operations.commit_and_generate_package(bp, "testing") is False
    assert not bp.menu.questions
    assert GitUtils.get_current_branch() == "main"


def _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=True):
    repository, remote = create_repository(tmp_path)
    if branch_exists:
        run_git(repository, "checkout", "-b", "dev-selected")
    run_git(repository, "config", "--local", "gitrepo.personalBranch", "dev-selected")

    class GitHubAPI:
        @staticmethod
        def ensure_github_token(_logger):
            return True

        @staticmethod
        def get_github_token_optional():
            return "token"

        @staticmethod
        def trigger_workflow(*args, **extra):
            dispatched.append(args)
            return True

    monkeypatch.chdir(repository)
    monkeypatch.setattr(GitUtils, "get_package_name", staticmethod(lambda *_directory: "demo"))
    bp = build_package(Menu(answer=False))
    bp.is_git_repo = True
    bp.github_api = GitHubAPI()
    bp.organization = "example"
    bp.args = SimpleNamespace(commit=None)
    bp.assume_yes = True
    bp.package_choice = None
    return repository, remote, bp


def test_yes_publishes_and_dispatches_without_asking(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched)

    assert package_operations.commit_and_generate_package(bp, "testing") is True

    assert bp.menu.questions == []
    assert run_git(remote, "rev-parse", "refs/heads/dev-selected") == run_git(repository, "rev-parse", "HEAD")
    assert len(dispatched) == 1


def test_yes_refuses_uncommitted_changes(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched)
    (repository / "draft.txt").write_text("draft\n", encoding="utf-8")

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert bp.menu.questions == []
    assert dispatched == []
    assert run_git(remote, "branch", "--list", "dev-selected") == ""


def test_yes_refuses_an_unknown_package_before_creating_the_branch(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    bp.package_choice = ["missing"]

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert dispatched == []
    assert bp.menu.questions == []
    assert not GitUtils.ref_exists("refs/heads/dev-selected")
    assert run_git(remote, "branch", "--list", "dev-selected") == ""


def test_yes_refuses_without_a_saved_token(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched)
    bp.github_api.get_github_token_optional = lambda: ""

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert dispatched == []
    assert bp.menu.questions == []
    assert run_git(remote, "branch", "--list", "dev-selected") == ""


def test_yes_creates_and_publishes_a_missing_personal_branch(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)

    assert package_operations.commit_and_generate_package(bp, "testing") is True

    assert bp.menu.questions == []
    assert GitUtils.get_current_branch() == "dev-selected"
    assert run_git(remote, "rev-parse", "refs/heads/dev-selected") == run_git(repository, "rev-parse", "HEAD")
    assert len(dispatched) == 1


def test_yes_refuses_several_packages_without_package(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    for directory in ("linux-big", "linux-big-lts"):
        (repository / directory).mkdir()
        (repository / directory / "PKGBUILD").write_text(f"pkgname={directory}\n", encoding="utf-8")
    run_git(repository, "add", ".")
    run_git(repository, "commit", "-m", "packages")
    bp.menu.choose_packages = lambda _selection: pytest.fail("--yes must not open the chooser")

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert dispatched == []
    assert bp.menu.questions == []
    assert run_git(remote, "branch", "--list", "dev-selected") == ""


def test_yes_refuses_a_missing_token_for_another_destination(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    monkeypatch.setattr(package_operations, "_missing_tokens", lambda _bp: ["big-comm"])

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert dispatched == []
    assert bp.menu.questions == []
    assert run_git(remote, "branch", "--list", "dev-selected") == ""


def test_yes_refuses_a_personal_branch_without_a_name(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    run_git(repository, "config", "--local", "--unset", "gitrepo.personalBranch")
    monkeypatch.setattr(GitUtils, "get_github_username", staticmethod(lambda: None))
    bp.github_user_name = None

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert dispatched == []
    assert not GitUtils.ref_exists("refs/heads/dev-unknown")
    assert run_git(remote, "branch", "--list", "dev-unknown") == ""


def test_yes_refuses_a_personal_branch_origin_has_but_this_checkout_lacks(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    run_git(repository, "push", "-q", "origin", "HEAD:refs/heads/dev-selected")
    run_git(repository, "update-ref", "-d", "refs/remotes/origin/dev-selected")

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert dispatched == []
    assert not GitUtils.ref_exists("refs/heads/dev-selected")


def test_dry_run_of_a_missing_personal_branch_succeeds_and_changes_nothing(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    bp.dry_run_mode = True
    before = run_git(repository, "for-each-ref")

    assert package_operations.commit_and_generate_package(bp, "testing") is True

    assert run_git(repository, "for-each-ref") == before
    assert run_git(remote, "branch", "--list", "dev-selected") == ""
    assert dispatched == []


def test_yes_refuses_the_main_package_named_with_the_ones_built_against_it(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    for directory in ("linux-big", "linux-big-lts"):
        (repository / directory).mkdir()
        (repository / directory / "PKGBUILD").write_text(f"pkgname={directory}\n", encoding="utf-8")
    run_git(repository, "add", ".")
    run_git(repository, "commit", "-m", "packages")
    bp.package_choice = ["linux-big-lts", "linux-big"]

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert dispatched == []
    assert run_git(remote, "branch", "--list", "dev-selected") == ""


def test_yes_refuses_a_pkgbuild_that_writes_files_when_read(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched)

    def name_that_writes(*_directory):
        (repository / "generated.txt").write_text("written by the PKGBUILD\n", encoding="utf-8")
        return "demo"

    monkeypatch.setattr(GitUtils, "get_package_name", staticmethod(name_that_writes))
    monkeypatch.setattr(package_operations, "commit_and_push", lambda _bp: True)

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert bp.menu.questions == []
    assert dispatched == []
    assert run_git(remote, "branch", "--list", "dev-selected") == ""


def test_interactive_dry_run_asks_to_create_the_branch_once(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    bp.assume_yes = False
    bp.dry_run_mode = True
    bp.menu = Menu(answer=True)

    assert package_operations.commit_and_generate_package(bp, "testing") is True

    assert sum("dev-selected" in str(question) for question in bp.menu.questions) == 1
    assert not GitUtils.ref_exists("refs/heads/dev-selected")


def test_the_build_order_is_asked_before_the_branch_is_created(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    for directory in ("linux-big", "linux-big-lts"):
        (repository / directory).mkdir()
        (repository / directory / "PKGBUILD").write_text(f"pkgname={directory}\n", encoding="utf-8")
    run_git(repository, "add", ".")
    run_git(repository, "commit", "-m", "packages")
    bp.assume_yes = False
    bp.package_choice = ["linux-big", "linux-big-lts"]

    class DeclineTheBuildOrder(Menu):
        def confirm(self, question, default_yes=True):
            super().confirm(question, default_yes)
            return "linux-big" not in str(question)

    bp.menu = DeclineTheBuildOrder()

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert len(bp.menu.questions) == 1
    assert not GitUtils.ref_exists("refs/heads/dev-selected")
    assert run_git(remote, "branch", "--list", "dev-selected") == ""


def test_yes_refuses_a_personal_branch_when_origin_does_not_answer(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched, branch_exists=False)
    monkeypatch.setattr(GitUtils, "remote_branch_exists", staticmethod(lambda _branch: None))

    assert package_operations.commit_and_generate_package(bp, "testing") is False

    assert dispatched == []
    assert not GitUtils.ref_exists("refs/heads/dev-selected")


def test_origin_answering_a_longer_ref_does_not_have_the_branch(monkeypatch):
    def ls_remote(command, **_kwargs):
        return subprocess.CompletedProcess(
            command, 0, stdout="abc123\trefs/heads/other/refs/heads/dev-selected\n", stderr=""
        )

    monkeypatch.setattr(package_operations.subprocess._subprocess, "run", ls_remote)

    assert GitUtils.remote_branch_exists("refs/heads/dev-selected".removeprefix("refs/heads/")) is False


def test_a_named_package_dropped_by_the_commit_is_refused(tmp_path, monkeypatch):
    dispatched = []
    repository, remote, bp = _testing_repository(tmp_path, monkeypatch, dispatched)
    for directory in ("big-audio-player", "big-video-player"):
        (repository / directory).mkdir()
        (repository / directory / "PKGBUILD").write_text(f"pkgname={directory}\n", encoding="utf-8")
    bp.assume_yes = False
    bp.package_choice = ["big-video-player"]
    assert package_operations._refuse_before_changes(bp) is False
    (repository / "big-video-player" / "PKGBUILD").unlink()

    assert package_operations._choose_package_directories(bp) is None
