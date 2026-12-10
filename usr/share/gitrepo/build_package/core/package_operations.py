#
# core/package_operations.py - Improved package generation operations
#
# Copyright (c) 2025, BigCommunity Team
# All rights reserved.
#

from datetime import datetime

from gitrepo.common import child_process as subprocess
from gitrepo.common.child_process import authorize_destructive_git
from .confirmation import StructuredConfirmation
from .git_status import display_path
from .git_utils import GitUtils
from .package_selection import PackageChoice, PackageSelection, main_package, ordered_directories, package_choices
from gitrepo.common.translation import _

from .commit_operations import commit_and_push
from .config import DESTINATION_NAMES, VALID_BRANCHES
from .github_api import GitHubAPI
from .token_store import TokenStore
from .repository_lock import journey
from .release_tag import tag_release
from .version_bumper import plan_release_bump, publish_version_bump


def _confirm_publication(bp, question: str) -> bool:
    """Ask before one step of the requested publication; --yes answered it already."""
    if getattr(bp, "assume_yes", False):
        bp.logger.log("cyan", question)
        return True
    return bp.menu.confirm(StructuredConfirmation(question), default_yes=False)


def _named_selection(packages: list[str], wanted: list[str]) -> PackageSelection:
    """The packages --package names, marked as the chooser would mark them."""
    main = main_package(packages, GitUtils.get_repo_name() or "")
    selection = PackageSelection([PackageChoice(directory) for directory in ordered_directories(packages, main)], main)
    for directory in wanted:
        selection.set_selected(directory, True)
    return selection


def _unknown_packages(bp, packages: list[str]) -> list[str]:
    return [directory for directory in getattr(bp, "package_choice", None) or [] if directory not in packages]


def _refuse_before_changes(bp) -> bool:
    """Refuse, before a branch is created, committed or pushed, a --package that does
    not exist and, with --yes, anything that would need an answer."""
    packages = GitUtils.list_package_directories()
    assume_yes = getattr(bp, "assume_yes", False)
    wanted = getattr(bp, "package_choice", None)
    selection = _named_selection(packages, wanted) if len(packages) > 1 and wanted else None
    if _unknown_packages(bp, packages):
        reason = _package_choice_error(bp, packages)
    elif selection and selection.needs_order_warning and not assume_yes:
        question = selection.order_warning_text() + "\n" + _("Build them all anyway?")
        if bp.menu.confirm(StructuredConfirmation(question), default_yes=False):
            return False
        bp.logger.log("yellow", _("Package build cancelled."))
        return True
    elif not assume_yes:
        return False
    elif GitUtils.has_changes():
        reason = _("The working tree has uncommitted changes: commit them before building with --yes.")
    elif len(packages) > 1 and not wanted:
        reason = _("This repository holds several packages: name them with --package to build with --yes.")
    elif selection and selection.needs_order_warning:
        reason = selection.order_warning_text()
    elif not bp.github_api.get_github_token_optional():
        reason = _("No GitHub token is saved: run bpkg once without --yes to set one up.")
    elif missing := _missing_tokens(bp):
        reason = _("No access token is saved for {0}; save one in Settings to publish there too.").format(
            ", ".join(missing)
        )
    else:
        directories = wanted if len(packages) > 1 else [""]
        # _package_name reports an unreadable PKGBUILD itself.
        if not all(_package_name(bp, directory) for directory in directories):
            return True
        if not GitUtils.has_changes():
            return False
        # makepkg --printsrcinfo sources the PKGBUILD, which may write files.
        reason = _(
            "Reading the PKGBUILD changed the working tree: commit or remove the changes before building with --yes."
        )
    bp.logger.log("red", reason)
    return True


def _package_choice_error(bp, packages: list[str]) -> str:
    if not packages:
        return _("This repository builds a single package: leave out --package.")
    return _("No package directory {0} here; the packages are: {1}").format(
        ", ".join(_unknown_packages(bp, packages)), ", ".join(packages)
    )


def _commit_pending_changes(bp, commit_message: str | None) -> bool:
    if not GitUtils.has_changes():
        return True
    if commit_message:
        bp.args.commit = commit_message
    return commit_and_push(bp)


def _commit_release_bump(bp) -> bool:
    """Give a published package a new APP_VERSION when commits landed after the last one.

    The same commit lists the version as the newest release of the repository's
    AppStream metainfo. Returns False only when an approved bump could not be
    written or committed.
    """
    if not bp.settings.get("auto_version_bump", True):
        return True
    plan = plan_release_bump(bp)
    if plan is None:
        return True
    question = _(
        "Bump the version for this package?\n"
        "Version: {0} → {1} ({2}) in {3}\n"
        "Commits since the last version change: {4}\n"
        'Command: git commit -m "chore: bump version to {1}" -- {5}'
    ).format(
        plan.current_version,
        plan.new_version,
        plan.bump_level,
        display_path(plan.relative_path),
        plan.commit_count,
        " ".join(display_path(path) for path in plan.relative_paths),
    )
    if plan.metainfo:
        question += "\n" + _("New release in: {0}").format(
            ", ".join(display_path(change.relative_path) for change in plan.metainfo)
        )
    if not bp.menu.confirm(StructuredConfirmation(question), default_yes=True):
        bp.logger.log("yellow", _("Version kept at {0}.").format(plan.current_version))
        return True
    if getattr(bp, "dry_run_mode", False):
        bp.logger.log("green", _("Dry run: the version would change to {0}.").format(plan.new_version))
        return True
    if not publish_version_bump(bp, plan):
        return False
    commit = subprocess.run_git(
        [
            "git",
            "commit",
            "-m",
            f"chore: bump version to {plan.new_version}",
            "--",
            plan.file_path,
            *(change.file_path for change in plan.metainfo),
        ],
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    )
    if commit.returncode != 0:
        bp.logger.log("red", _("The version bump could not be committed: {0}").format(commit.stderr.strip()))
        return False
    return True


def _prepare_working_branch(bp, branch_type: str, expected_testing_branch: str = "") -> str:
    if branch_type == "testing" and expected_testing_branch and getattr(bp, "dry_run_mode", False):
        # A dry run did not create the branch it resolved; asking again would repeat the question.
        return expected_testing_branch
    if branch_type == "testing":
        branch = _testing_branch_for_current(bp, expected_testing_branch)
        if not branch:
            return ""
        return branch if _publish_testing_branch(bp, branch) else ""
    current = GitUtils.get_current_branch()
    dry_run = getattr(bp, "dry_run_mode", False)
    # The default branch can have changed since this clone was made. An origin
    # that names none leaves the recorded one, which counts only while it exists.
    if not dry_run:
        GitUtils.refresh_default_branch()
    base = GitUtils.default_branch()
    if not base:
        bp.logger.log("red", _("Invalid target branch: {0}").format(_("unknown branch")))
        return ""
    if dry_run:
        return base
    if current == base:
        return base if _publish_main(bp, base) else ""
    if not _merge_to_main(bp, current, base):
        return ""
    return base


def _valid_development_branch(branch: str) -> bool:
    """Accept one syntactically valid development branch."""
    if not branch or not branch.startswith("dev-"):
        return False
    result = subprocess.run_git(
        ["git", "check-ref-format", "--branch", branch],
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    )
    return result.returncode == 0


def _testing_branch_for_current(bp, expected_branch: str = "") -> str:
    """Return the personal branch only when it is still the active branch."""
    branch = GitUtils.get_personal_branch(bp.github_user_name)
    if not _valid_development_branch(branch):
        bp.logger.log("red", _("Invalid target branch: {0}").format(branch or _("unknown branch")))
        return ""

    current = GitUtils.get_current_branch()
    if expected_branch and branch != expected_branch:
        bp.logger.log(
            "red",
            _(
                "The selected testing branch changed while preparing the package.\n"
                "Expected branch: {0}\n"
                "Selected branch: {1}"
            ).format(expected_branch, branch),
        )
        return ""
    if current != branch:
        # A personal branch that exists is a branch to switch to; one that has
        # never been created is not an error the user can act on by switching.
        if not _personal_branch_exists(branch) and _create_personal_branch(bp, current, branch):
            return branch
        bp.logger.log(
            "red",
            _(
                "Testing packages can only publish the active personal branch.\n"
                "Selected branch: {0}\n"
                "Current branch: {1}\n"
                "Switch to {0} before committing or starting the workflow."
            ).format(branch, current or _("unknown branch")),
        )
        return ""
    return branch


def _personal_branch_exists(branch: str) -> bool:
    """Report whether *branch* exists locally or on origin."""
    return GitUtils.ref_exists(f"refs/heads/{branch}") or GitUtils.ref_exists(f"refs/remotes/origin/{branch}")


def _create_personal_branch(bp, source_branch: str, branch: str) -> bool:
    """Offer to create the missing personal branch, and switch to it.

    Returns True only when the branch was created, pushed, and is now checked
    out, or when a dry run showed it would be: the testing dispatch resolves
    the build from origin by branch name, so a branch that failed to reach
    the remote must not continue as if it had.
    """
    if not source_branch:
        return False
    if getattr(bp, "assume_yes", False):
        if branch == "dev-unknown" and GitUtils.get_configured_personal_branch() != branch:
            bp.logger.log(
                "red",
                _(
                    "Your GitHub user name could not be found, so the personal branch has no name: "
                    "run bpkg once without --yes, or set it with git config gitrepo.personalBranch."
                ),
            )
            return False
        on_origin = GitUtils.remote_branch_exists(branch)
        if on_origin is None:
            bp.logger.log("red", _("origin did not answer whether it has {0}; nothing was created.").format(branch))
            return False
        if on_origin:
            bp.logger.log(
                "red",
                _(
                    "origin already has {0}, which this checkout has not fetched: synchronize before building with --yes."
                ).format(branch),
            )
            return False
    question = _(
        "Create the branch {0}?\n"
        "Testing packages publish your personal branch, which does not exist in this repository yet.\n"
        "Commands: git checkout -b {0} {1} → git push -u origin {0}"
    ).format(branch, source_branch)
    if not _confirm_publication(bp, question):
        bp.logger.log("yellow", _("Branch creation cancelled."))
        return False
    if getattr(bp, "dry_run_mode", False):
        return True

    from .branch_handler import create_branch_and_push

    if not create_branch_and_push(bp, source_branch, branch):
        return False
    if GitUtils.get_current_branch() != branch:
        bp.logger.log("red", _("The branch {0} was not checked out after creation.").format(branch))
        return False
    bp.logger.log("green", _("✓ Now working on {0}").format(branch))
    return True


def _publish_testing_branch(bp, branch: str) -> bool:
    """Publish the exact reviewed development ref before dispatch."""
    if not _valid_development_branch(branch):
        bp.logger.log("red", _("Invalid target branch: {0}").format(branch or _("unknown branch")))
        return False
    if not GitUtils.ref_exists(f"refs/heads/{branch}"):
        bp.logger.log("red", _("The testing branch does not exist locally: {0}").format(branch))
        return False
    if getattr(bp, "dry_run_mode", False):
        return True

    refspec = f"refs/heads/{branch}:refs/heads/{branch}"
    question = _(
        "Publish the testing branch before starting its package workflow?\nBranch: {0}\nCommand: git push -u origin {1}"
    ).format(branch, refspec)
    if not _confirm_publication(bp, question):
        bp.logger.log("yellow", _("Package build cancelled."))
        return False

    result = subprocess.run_git(
        ["git", "push", "-u", "origin", refspec],
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        if _push_was_rejected(result) and _explain_testing_rejection(bp, branch):
            bp.logger.log("dim", detail)
            return False
        bp.logger.log("red", _("Push failed: {0}").format(detail))
        return False
    bp.logger.log("green", _("✓ Successfully pushed '{0}' to remote!").format(branch))
    return True


def _explain_testing_rejection(bp, branch: str) -> bool:
    """Say why origin refused the testing branch and what fixes it; False when origin is not ahead.

    Usually another build or computer published commits on origin/BRANCH (a
    stable build merges main into it). With nothing new here, Synchronize
    brings them in; with commits on both sides, they have to be merged.
    """
    subprocess.run_git(
        ["git", "fetch", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}"],
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    )
    counts = subprocess.run_git(
        ["git", "rev-list", "--left-right", "--count", f"refs/heads/{branch}...refs/remotes/origin/{branch}"],
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    ).stdout.split()
    if len(counts) != 2 or not all(count.isdigit() for count in counts):
        return False
    only_here, only_on_origin = int(counts[0]), int(counts[1])
    if not only_on_origin:
        return False
    if not only_here:
        bp.logger.log(
            "red",
            _(
                "GitHub refused the push: origin/{0} has {1} commit(s) that your {0} does not have yet, "
                "published by another build or computer."
            ).format(branch, only_on_origin),
        )
        bp.logger.log(
            "yellow",
            _(
                "Go to Organize Branches and click Synchronize to bring them into {0}, then build the package again."
            ).format(branch),
        )
        return True
    bp.logger.log(
        "red",
        _(
            "GitHub refused the push: {0} and origin/{0} have different commits ({1} only here, {2} only on origin)."
        ).format(branch, only_here, only_on_origin),
    )
    bp.logger.log(
        "yellow",
        _("Use Download updates to merge origin/{0} into {0}, then build the package again.").format(branch),
    )
    return True


def _package_name(bp, package_directory="") -> str:
    package_name = GitUtils.get_package_name(package_directory) if package_directory else GitUtils.get_package_name()
    if not package_name:
        bp.logger.log("red", _("Could not read a package name with makepkg --printsrcinfo."))
        return ""
    return package_name


def _choose_package_directories(bp):
    """Return which packages to build: [""] for the usual one-PKGBUILD layout.

    A repository that keeps several packages side by side (a kernel and the
    modules built against it) is asked which ones, since building "the
    package" has no single answer there. None means the choice was cancelled.
    """
    packages = GitUtils.list_package_directories()
    wanted = getattr(bp, "package_choice", None)
    if wanted:
        # Checked again here: committing may have switched to a branch
        # without these directories.
        if _unknown_packages(bp, packages):
            bp.logger.log("red", _package_choice_error(bp, packages))
            return None
        # Kept even for the only package, so a branch without it never
        # resolves to its root PKGBUILD.
        return _named_selection(packages, wanted).selected_directories()
    if len(packages) <= 1:
        return [""]
    choices, main = package_choices(packages)
    directories = bp.menu.choose_packages(PackageSelection(choices, main))
    if not directories:
        bp.logger.log("yellow", _("Package build cancelled."))
        return None
    return directories


def _targets(bp) -> list[str]:
    return bp.publish_targets() if hasattr(bp, "publish_targets") else [bp.organization]


def _target_names(bp) -> str:
    from .destination import describe_targets

    return describe_targets(_targets(bp))


def _missing_tokens(bp) -> list[str]:
    """Extra destinations with no token to dispatch with; checked before anything changes."""
    return [org for org in _targets(bp)[1:] if not TokenStore.get_token(org)]


def _api_for(bp, organization):
    if organization == bp.organization:
        return bp.github_api
    return GitHubAPI(TokenStore.get_token(organization), organization)


def _trigger_package_workflow(bp, package_name, branch_type, working_branch, tmate_option, package_directory=""):
    """Dispatch the build to every chosen organization, the principal first."""
    # A stable build goes out from the default branch it was just published
    # through, the working branch here; a testing build from its own branch.
    stable = branch_type in ("stable", "priority", "extra")
    new_branch = "" if stable else working_branch
    arguments = (package_name, branch_type, new_branch, False, tmate_option, bp.logger)
    extra = {"package_directory": package_directory} if package_directory else {}
    if stable:
        extra["base"] = working_branch
    targets = _targets(bp)
    outcomes = []
    for organization in targets:
        if len(targets) > 1:
            bp.logger.log(
                "cyan",
                _("→ {0} (github.com/{1})").format(DESTINATION_NAMES.get(organization, organization), organization),
            )
        outcomes.append((organization, _api_for(bp, organization).trigger_workflow(*arguments, **extra)))
    if len(targets) > 1:
        for organization, started in outcomes:
            name = DESTINATION_NAMES.get(organization, organization)
            bp.logger.log(
                "green" if started else "red",
                _("{0}: build started").format(name) if started else _("{0}: build not started").format(name),
            )
    return all(started for _organization, started in outcomes)


def _branch_type_label(branch_type: str) -> str:
    """Translate a repository type for display without changing its API value."""
    return {
        "testing": _("Testing"),
        "stable": _("Stable"),
        "priority": _("Priority"),
        "extra": _("Extra"),
    }.get(branch_type, branch_type)


@journey("generating a package", False)
def commit_and_generate_package(build_package_instance, branch_type, commit_message=None, tmate_option=False):
    """Commit pending work, prepare the target branch, and trigger one reviewed build."""
    bp = build_package_instance
    if not bp.is_git_repo:
        bp.logger.log("red", _("This operation is only available in Git repositories."))
        return False
    allowed = bp.branch_types() if hasattr(bp, "branch_types") else VALID_BRANCHES
    if branch_type not in allowed:
        bp.logger.log(
            "red",
            _("{0} does not publish to the {1} repository.").format(_target_names(bp), branch_type),
        )
        return False
    if _refuse_before_changes(bp):
        return False
    testing_branch = ""
    if branch_type == "testing":
        testing_branch = _testing_branch_for_current(bp)
        if not testing_branch:
            return False
    if not bp.github_api.ensure_github_token(bp.logger):
        bp.logger.log("red", _("Configure a GitHub token before generating a package."))
        return False
    missing = _missing_tokens(bp)
    if missing:
        # Checked before committing: half a publication is worse than none.
        for organization in missing:
            bp.logger.log(
                "red",
                _("No access token is saved for {0}; save one in Settings to publish there too.").format(organization),
            )
        bp.logger.log("yellow", _("Nothing was committed, pushed or built."))
        return False
    if not _commit_pending_changes(bp, commit_message):
        return False
    # A testing package is told apart by its date; the version moves only when
    # a package is published, so it names what users actually received.
    if branch_type != "testing" and not _commit_release_bump(bp):
        return False

    package_directories = _choose_package_directories(bp)
    if package_directories is None:
        return False
    if not all(_package_name(bp, directory) for directory in package_directories):
        return False
    working_branch = _prepare_working_branch(bp, branch_type, testing_branch)
    if not working_branch:
        return False
    packages = [(directory, _package_name(bp, directory)) for directory in package_directories]
    if not all(package_name for _directory, package_name in packages):
        return False
    if len(packages) > 1:
        return _generate_several_packages(bp, packages, branch_type, working_branch, tmate_option)
    package_directory, package_name = packages[0]
    _show_package_summary(bp, package_name, branch_type, working_branch, tmate_option, package_directory)
    if getattr(bp, "dry_run_mode", False):
        bp.logger.log("green", _("Dry run completed; no workflow was triggered."))
        return True

    question = _("Trigger this GitHub Actions package build?\nPackage: {0}\nType: {1}\nBranch: {2}").format(
        package_name,
        _branch_type_label(branch_type),
        working_branch,
    )
    question += "\n" + _("Publish to: {0}").format(_target_names(bp))
    if package_directory:
        question += "\n" + _("Directory: {0}").format(f"{package_directory}/")
    if not _confirm_publication(bp, question):
        bp.logger.log("yellow", _("Package build cancelled."))
        return False
    success = _trigger_package_workflow(bp, package_name, branch_type, working_branch, tmate_option, package_directory)
    bp.logger.log("green" if success else "red", _("Package workflow started.") if success else _("Workflow failed."))
    return success and _tag_published_release(bp, branch_type, working_branch)


def _tag_published_release(bp, branch_type: str, working_branch: str) -> bool:
    """Every build but testing publishes the default branch, so it gets the version tag."""
    return branch_type == "testing" or tag_release(bp, working_branch)


def _generate_several_packages(bp, packages, branch_type, working_branch, tmate_option):
    """Trigger one build per chosen package, on the branch already prepared once.

    A failed dispatch is recorded and the rest still go out: the packages are
    independent builds, and stopping halfway would leave the user guessing
    which ones started.
    """
    names = ", ".join(package_name for _directory, package_name in packages)
    directories = [directory for directory, _package_name in packages]
    _show_package_summary(bp, names, branch_type, working_branch, tmate_option, directories)
    if getattr(bp, "dry_run_mode", False):
        bp.logger.log("green", _("Dry run completed; no workflow was triggered."))
        return True

    question = _("Trigger {0} GitHub Actions package builds?\nType: {1}\nBranch: {2}").format(
        len(packages),
        _branch_type_label(branch_type),
        working_branch,
    )
    question += "\n" + _("Publish to: {0}").format(_target_names(bp))
    question += "\n" + _("Packages:") + "".join(f"\n• {directory}/" for directory in directories)
    if not _confirm_publication(bp, question):
        bp.logger.log("yellow", _("Package build cancelled."))
        return False

    triggered, failed = [], []
    for index, (directory, package_name) in enumerate(packages, start=1):
        bp.logger.log("cyan", _("[{0}/{1}] Triggering the build of {2}/").format(index, len(packages), directory))
        success = _trigger_package_workflow(bp, package_name, branch_type, working_branch, tmate_option, directory)
        (triggered if success else failed).append(f"{directory}/")
        if not success:
            bp.logger.log("red", _("Workflow failed for {0}/; continuing with the next package.").format(directory))
    if triggered:
        bp.logger.log("green", _("Package workflows started: {0}").format(", ".join(triggered)))
    if failed:
        bp.logger.log("red", _("Package workflows that failed: {0}").format(", ".join(failed)))
    return not failed and _tag_published_release(bp, branch_type, working_branch)


def _conflicted_paths() -> list[str]:
    """Return the paths Git currently reports as unmerged."""
    result = subprocess.run_git(
        ["git", "diff", "--name-only", "--diff-filter=U"],
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    )
    if result.returncode != 0:
        return []
    return [path for path in result.stdout.splitlines() if path]


def _log_conflict_next_steps(bp, incoming_ref: str, conflicts: list[str]) -> None:
    """Say what was left untouched and how to finish the merge by hand."""
    bp.logger.log(
        "red",
        _("Merging {0} stopped because it requires conflict resolution. No history was rewritten.").format(
            incoming_ref
        ),
    )
    bp.logger.log("cyan", _("Finish the merge manually, then start the package build again:"))
    bp.logger.log("cyan", f"  git merge {incoming_ref} --no-edit")
    for path in conflicts:
        bp.logger.log("cyan", f"  git checkout --ours -- {display_path(path)}      # {_('keep the local version')}")
        bp.logger.log("cyan", f"  git checkout --theirs -- {display_path(path)}    # {_('keep the remote version')}")
    bp.logger.log("cyan", "  git add -A && git commit --no-edit")


def _complete_conflicted_merge(bp, incoming_ref: str, conflicts: list[str]) -> bool:
    """Offer a resolution for a stopped merge instead of only reporting it.

    The stable flow used to abort on the first conflict and print a single line,
    leaving the user without the local/remote choice the commit and pull flows
    already provide. The same reviewed resolver is used here.
    """
    current_branch = GitUtils.get_current_branch() or _("the current branch")
    bp.logger.log(
        "yellow",
        _("Merging {0} into {1} conflicts in {2} file(s):").format(incoming_ref, current_branch, len(conflicts)),
    )
    for path in conflicts:
        bp.logger.log("yellow", f"  • {display_path(path)}")

    resolver = getattr(bp, "conflict_resolver", None)
    if resolver is None:
        _abort_merge()
        _log_conflict_next_steps(bp, incoming_ref, conflicts)
        return False

    # A conflict made only of message catalogs is answered as one group: the
    # translation workflow rewrites them on every build, so reviewing them file
    # by file asks the user to arbitrate generated content.
    if resolver.resolve_translation_catalogs(incoming_ref):
        return _commit_resolved_merge(bp, incoming_ref, conflicts)

    # One announced decision resolves every file; declining falls back to the
    # per-file review, where each side stays selectable.
    resolved = resolver.resolve_keeping_current(
        current_branch, incoming_ref, recovery_hint="git diff HEAD^2 -- FILE"
    ) or resolver.resolve(current_branch, incoming_ref)
    if not resolved or resolver.has_conflicts():
        _abort_merge()
        _log_conflict_next_steps(bp, incoming_ref, conflicts)
        return False
    return _commit_resolved_merge(bp, incoming_ref, conflicts)


def _commit_resolved_merge(bp, incoming_ref: str, conflicts: list[str]) -> bool:
    """Complete a merge whose conflicts the user has just decided."""
    subprocess.run_git(["git", "add", "-A"], check=True, capture_output=True, intent="ordinary")
    commit = subprocess.run_git(
        ["git", "commit", "--no-edit"],
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    )
    if commit.returncode != 0:
        _abort_merge()
        bp.logger.log("red", _("Resolved files could not complete the merge: {0}").format(commit.stderr.strip()))
        _log_conflict_next_steps(bp, incoming_ref, conflicts)
        return False
    bp.logger.log("green", _("✓ Merged {0} after conflict resolution").format(incoming_ref))
    return True


def _merge_without_conflicts(bp, incoming_ref: str) -> bool:
    """Merge one ref, resolving conflicts with the user or restoring the tree."""
    result = subprocess.run_git(
        ["git", "merge", incoming_ref, "--no-edit"], capture_output=True, text=True, check=False, intent="ordinary"
    )
    if result.returncode == 0:
        return True

    conflicts = _conflicted_paths()
    if conflicts:
        return _complete_conflicted_merge(bp, incoming_ref, conflicts)

    # No conflicted path means Git refused the merge for another reason, and
    # that reason is the only useful thing to report.
    _abort_merge()
    detail = result.stderr.strip() or result.stdout.strip() or _("Unknown Git error")
    bp.logger.log("red", _("Merging {0} failed: {1}").format(incoming_ref, detail))
    return False


def _git_output(*args: str) -> str:
    """Return stripped output from a checked Git command."""
    return subprocess.run_git(
        ["git", *args],
        capture_output=True,
        text=True,
        check=True,
        intent="ordinary",
    ).stdout.strip()


def _abort_merge() -> None:
    """Abort an active merge without masking the original failure."""
    subprocess.run_git(["git", "merge", "--abort"], capture_output=True, check=False, intent="ordinary")


def _create_main_backup_if_needed(bp, base: str) -> str:
    """Preserve commits that exist only on the local default branch *base*."""
    if not GitUtils.ref_exists(f"refs/heads/{base}"):
        return ""

    revision_args = ["rev-list", "--count", f"refs/heads/{base}"]
    if GitUtils.ref_exists(f"refs/remotes/origin/{base}"):
        revision_args.extend(["--not", f"refs/remotes/origin/{base}"])
    if int(_git_output(*revision_args)) == 0:
        return ""

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    base_name = f"backup/{base}-before-stable-{timestamp}"
    backup_name = base_name
    suffix = 2
    while GitUtils.ref_exists(f"refs/heads/{backup_name}"):
        backup_name = f"{base_name}-{suffix}"
        suffix += 1

    subprocess.run_git(
        ["git", "branch", backup_name, f"refs/heads/{base}"],
        capture_output=True,
        text=True,
        check=True,
        intent="ordinary",
    )
    bp.logger.log("yellow", _("Created a recovery branch for local {1}: {0}").format(backup_name, base))
    return backup_name


def _push_was_rejected(result) -> bool:
    """Return whether the remote moved while an atomic push was attempted."""
    output = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
    return result.returncode != 0 and any(
        marker in output
        for marker in (
            "[rejected]",
            "fetch first",
            "non-fast-forward",
            "stale info",
        )
    )


def _raise_push_error(result) -> None:
    """Raise one checked-process error retaining Git diagnostics."""
    raise subprocess.CalledProcessError(
        result.returncode,
        result.args,
        output=result.stdout,
        stderr=result.stderr,
    )


def _sync_source_and_promote_main(bp, source_branch: str, base: str, attempts: int = 3) -> bool:
    """Synchronize source and atomically publish it as source and *base*."""
    source_ref = f"refs/heads/{source_branch}"
    source_remote_ref = f"refs/remotes/origin/{source_branch}"
    source_refspec = f"{source_ref}:{source_ref}"

    for attempt in range(1, attempts + 1):
        subprocess.run_git(
            ["git", "fetch", "origin", "--prune"],
            check=True,
            capture_output=True,
            intent="ordinary",
        )

        if GitUtils.ref_exists(source_remote_ref) and not _merge_without_conflicts(bp, source_remote_ref):
            return False
        if not GitUtils.ref_exists(f"refs/remotes/origin/{base}"):
            bp.logger.log("red", _("The origin/{0} branch is required for stable and extra packages.").format(base))
            return False
        if not _merge_without_conflicts(bp, f"refs/remotes/origin/{base}"):
            return False

        promotion = subprocess.run_git(
            [
                "git",
                "push",
                "--atomic",
                "origin",
                source_refspec,
                f"{source_ref}:refs/heads/{base}",
            ],
            capture_output=True,
            text=True,
            check=False,
            intent="ordinary",
        )
        if promotion.returncode == 0:
            return True
        if _push_was_rejected(promotion) and attempt < attempts:
            bp.logger.log("yellow", _("Remote refs changed during publication; retrying with their latest commits."))
            continue
        _raise_push_error(promotion)

    return False


def _sync_and_publish_main(bp, base: str, attempts: int = 3) -> bool:
    """Synchronize and publish *base* without constructing duplicate refspecs."""
    main_ref = f"refs/heads/{base}"
    main_remote_ref = f"refs/remotes/origin/{base}"
    for attempt in range(1, attempts + 1):
        subprocess.run_git(
            ["git", "fetch", "origin", "--prune"],
            check=True,
            capture_output=True,
            intent="ordinary",
        )
        if GitUtils.ref_exists(main_remote_ref) and not _merge_without_conflicts(bp, main_remote_ref):
            return False

        publication = subprocess.run_git(
            ["git", "push", "origin", f"{main_ref}:{main_ref}"],
            capture_output=True,
            text=True,
            check=False,
            intent="ordinary",
        )
        if publication.returncode == 0:
            return True
        if _push_was_rejected(publication) and attempt < attempts:
            bp.logger.log("yellow", _("Remote refs changed during publication; retrying with their latest commits."))
            continue
        _raise_push_error(publication)

    return False


def _publish_main(bp, base: str = "") -> bool:
    """Ensure the reviewed local default branch *base* is the one the workflow sees."""
    if GitUtils.has_changes():
        bp.logger.log("red", _("Commit or stash local changes before building a stable package."))
        return False
    base = base or GitUtils.default_branch()
    if not base or not GitUtils.ref_exists(f"refs/heads/{base}"):
        bp.logger.log("red", _("Invalid target branch: {0}").format(base or _("unknown branch")))
        return False

    question = _(
        "Synchronize and publish {0} before starting its package workflow?\n"
        "git fetch origin --prune\n"
        "git merge refs/remotes/origin/{0} --no-edit (when present)\n"
        "git push origin refs/heads/{0}:refs/heads/{0}"
    ).format(base)
    if not bp.menu.confirm(StructuredConfirmation(question), default_yes=False):
        return False

    try:
        return _sync_and_publish_main(bp, base)
    except subprocess.CalledProcessError as error:
        _abort_merge()
        detail = error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else error.stderr
        bp.logger.log("red", _("Error during merge: {0}").format((detail or str(error)).strip()))
        return False


def _align_local_main(base: str) -> None:
    """Align the local default branch with the successfully promoted remote one."""
    subprocess.run_git(
        ["git", "fetch", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}"],
        check=True,
        capture_output=True,
        intent="ordinary",
    )
    with authorize_destructive_git():
        subprocess.run_git(
            ["git", "branch", "-f", base, f"refs/remotes/origin/{base}"],
            check=True,
            capture_output=True,
            intent="destructive",
        )
    subprocess.run_git(
        ["git", "branch", f"--set-upstream-to=origin/{base}", base],
        check=True,
        capture_output=True,
        intent="ordinary",
    )


def _merge_to_main(bp, source_branch, base: str = ""):
    """Safely synchronize a development branch and promote it to the default branch *base*."""
    base = base or GitUtils.default_branch()
    if not base:
        bp.logger.log("red", _("Invalid target branch: {0}").format(_("unknown branch")))
        return False
    if source_branch == base:
        return _publish_main(bp, base)
    if GitUtils.has_changes():
        bp.logger.log("red", _("Commit or stash local changes before building a stable package."))
        return False

    source_ref = f"refs/heads/{source_branch}"
    if not GitUtils.ref_exists(source_ref):
        bp.logger.log("red", _("Invalid target branch: {0}").format(source_branch))
        return False

    question = _(
        "Publish {0} through {1}?\n"
        "git fetch origin --prune\n"
        "git checkout {0}\n"
        "git merge refs/remotes/origin/{0} --no-edit (when present)\n"
        "git merge refs/remotes/origin/{1} --no-edit\n"
        "git push --atomic origin refs/heads/{0}:refs/heads/{0} "
        "refs/heads/{0}:refs/heads/{1}\n"
        "Local-only {1} commits are preserved in backup/{1}-before-stable-*."
    ).format(source_branch, base)
    if not bp.menu.confirm(StructuredConfirmation(question), default_yes=False):
        return False

    original_branch = GitUtils.get_current_branch()
    success = False
    try:
        subprocess.run_git(["git", "fetch", "origin", "--prune"], check=True, capture_output=True, intent="ordinary")
        subprocess.run_git(["git", "checkout", source_branch], check=True, capture_output=True, intent="ordinary")
        _create_main_backup_if_needed(bp, base)
        if _sync_source_and_promote_main(bp, source_branch, base):
            try:
                _align_local_main(base)
                success = True
            except subprocess.CalledProcessError as error:
                detail = error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else error.stderr
                bp.logger.log(
                    "red",
                    _("Remote branches {0} and {2} were published, but local {2} could not be aligned: {1}").format(
                        source_branch, (detail or str(error)).strip(), base
                    ),
                )

    except subprocess.CalledProcessError as e:
        _abort_merge()
        detail = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else e.stderr
        bp.logger.log("red", _("Error during merge: {0}").format((detail or str(e)).strip()))
    finally:
        if not _restore_branch(bp, original_branch):
            success = False
    return success


def _restore_branch(bp, branch: str) -> bool:
    """Return to the branch the user started from, reporting any failure."""
    if not branch or GitUtils.get_current_branch() == branch:
        return True
    result = subprocess.run_git(
        ["git", "checkout", branch], capture_output=True, text=True, check=False, intent="ordinary"
    )
    if result.returncode != 0:
        bp.logger.log("yellow", _("Could not switch back to {0}: {1}").format(branch, result.stderr.strip()))
        return False
    return True


def _show_package_summary(bp, package_name, branch_type, working_branch, tmate_option, package_directory=""):
    """Helper: Show package build summary"""
    repo_name = GitUtils.get_repo_name()

    data = [
        (_("Organization"), ", ".join(_targets(bp))),
        (_("User Name"), bp.github_user_name),
        (_("Package Name"), package_name),
        (_("Repository Type"), _branch_type_label(branch_type)),
        (_("Working Branch"), working_branch),
    ]

    if package_directory:
        directories = [package_directory] if isinstance(package_directory, str) else package_directory
        label = _("Package Directory") if len(directories) == 1 else _("Package Directories")
        data.append((label, ", ".join(f"{directory}/" for directory in directories)))
    if repo_name:
        data.append((_("Repository"), repo_name))

    data.append((_("TMATE Debug"), "✓" if tmate_option else "✗"))

    bp.logger.display_summary(_("📦 Package Build Configuration"), data)
