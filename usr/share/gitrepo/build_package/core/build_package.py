#
# build_package.py - Main class for package management

import argparse
import shutil
from datetime import datetime

from gitrepo.common import child_process as subprocess
from rich.console import Console
from rich.prompt import Prompt

from gitrepo.common.version_display import print_version_panel

from .config import (
    APP_DESC,
    APP_NAME,
    APP_VERSION,
    DEFAULT_ORGANIZATION,
    DESTINATION_BRANCHES,
    VALID_BRANCHES,
    VALID_ORGANIZATIONS,
)
from .conflict_resolver import ConflictResolver
from .git_utils import GitUtils
from .github_api import GitHubAPI
from .settings import Settings
from .destination import resolve_also, resolve_destination
from .settings_menu import SettingsMenu
from gitrepo.common.translation import _


class BuildPackage:
    """Main class for package management"""

    def __init__(self, logger=None, menu_system=None, args=None):
        # Parsing process arguments here would let an argument the desktop
        # passed to the GUI abort the window during construction. The CLI owns
        # argv; every other caller gets the documented defaults.
        self.args = args if args is not None else parse_arguments([])
        self.logger = logger
        self.menu = menu_system
        self.organization = self.args.organization or DEFAULT_ORGANIZATION
        self.repo_workflow = f"{self.organization}/build-package"
        self.console = Console()  # Add console object for colorful prompts
        self.last_commit_type = None
        self._app_version_cache = None
        self._app_version_warning_shown = False

        # Check if it's a Git repository
        self.is_git_repo = GitUtils.is_git_repo()

        # Setup logger if provided
        if self.logger:
            self.logger.setup_log_file(GitUtils.get_repo_name)
            self.logger.draw_app_header()

        # Initialize settings and intelligent systems
        self.settings = Settings()
        # --organization wins; otherwise this repository's destination (see destination.py).
        self._organization_from_command_line = bool(self.args.organization)
        if not self.args.organization:
            self.organization = resolve_destination(self.settings)
            self.repo_workflow = f"{self.organization}/build-package"
            self.args.organization = self.organization
        # Extra organizations that publish the same build; --organization means just that one.
        self.also_publish = (
            [] if self._organization_from_command_line else resolve_also(self.settings, self.organization)
        )
        self.conflict_resolver = None  # Initialize after menu is ready
        self.settings_menu = None

        # Apply --dry-run if provided
        if self.args.dry_run:
            self.dry_run_mode = True
            if self.logger:
                self.logger.log("yellow", _("🔍 DRY-RUN MODE: No operations will be executed"))
        else:
            self.dry_run_mode = False
        self.assume_yes = self.args.yes
        # Shell completion adds a trailing slash to a directory name.
        self.package_choice = [directory.rstrip("/") for directory in self.args.packages or []] or None

        # Configure environment
        self.setup_environment()

        # Initialize conflict resolver with menu system
        if self.menu:
            conflict_strategy = self.settings.get("conflict_strategy", "interactive")
            self.conflict_resolver = ConflictResolver(self.logger, self.menu, conflict_strategy)
            self.settings_menu = SettingsMenu(self.settings, self.logger, self.menu)

    def setup_environment(self):
        """Configures the execution environment"""
        # Try to get GitHub token (optional - not required for basic Git operations)
        # Basic Git operations (commit, push, pull, branches) work without a token.
        # The token is only needed for GitHub API operations (package generation,
        # PR creation, workflow triggers).
        # Credential lookup is deferred until an API operation. GUI callers
        # perform that lookup in a worker so libsecret never blocks GTK startup.
        self.github_api = GitHubAPI(None, self.organization)

        # Additional settings
        self._github_user_name = ""
        self.repo_name = GitUtils.get_repo_name()
        self.repo_path = GitUtils.get_repo_root_path()
        self.tmate_option = self.args.tmate

        # Check dependencies
        self.check_dependencies()

    def reload_repository(self) -> None:
        """Re-read what belongs to the current directory after the window moved to another repository."""
        self.is_git_repo = GitUtils.is_git_repo()
        self.repo_name = GitUtils.get_repo_name()
        self.repo_path = GitUtils.get_repo_root_path()
        self.last_commit_type = None
        self.last_operation_details = {}
        self._app_version_cache = None
        self._app_version_warning_shown = False
        if self.logger and hasattr(self.logger, "setup_log_file"):
            self.logger.setup_log_file(GitUtils.get_repo_name)
        if not self._organization_from_command_line:
            self.set_organization(resolve_destination(self.settings))
            self.args.organization = self.organization
            self.also_publish = resolve_also(self.settings, self.organization)

    def set_organization(self, organization: str) -> bool:
        """Change where the next build runs and publishes (big-comm or biglinux).

        The token is looked up per organization, so the API client and the
        cached account name are reset with it."""
        if organization not in VALID_ORGANIZATIONS:
            return False
        if organization != self.organization:
            self.organization = organization
            self.repo_workflow = f"{organization}/build-package"
            self.github_api = GitHubAPI(None, organization)
            self._github_user_name = ""
        return True

    def publish_targets(self) -> list[str]:
        """Organizations that build and publish, the principal first."""
        return [self.organization, *(org for org in getattr(self, "also_publish", []) if org != self.organization)]

    def set_publish_targets(self, targets: list[str]) -> bool:
        """Make *targets[0]* the principal destination and publish to the rest too."""
        targets = list(dict.fromkeys(targets))
        if not targets or not self.set_organization(targets[0]):
            return False
        self.also_publish = [org for org in targets[1:] if org in VALID_ORGANIZATIONS]
        return True

    def branch_types(self) -> tuple:
        """Repositories every chosen destination publishes to."""
        everywhere = VALID_BRANCHES
        for organization in self.publish_targets():
            allowed = DESTINATION_BRANCHES.get(organization, everywhere)
            everywhere = tuple(kind for kind in everywhere if kind in allowed)
        return everywhere

    @property
    def github_user_name(self) -> str:
        """Resolve the GitHub account on first use, never during startup.

        Resolution can reach the credential store and the network, and the GUI
        keeps both off the GTK main loop at startup (see the token comment in
        __init__). Every reader asks for this from a journey, not from boot.
        """
        if not self._github_user_name:
            self._github_user_name = GitUtils.get_github_username(self.organization)
        return self._github_user_name

    @github_user_name.setter
    def github_user_name(self, value: str) -> None:
        self._github_user_name = value or ""

    def check_dependencies(self):
        """Checks if all dependencies are installed"""
        dependencies = ["git"]

        for dep in dependencies:
            if shutil.which(dep) is None:
                self.logger.die(
                    "red", _("Dependency '{0}' not found. Please install it before continuing.").format(dep)
                )

    def get_commit_types(self):
        """Returns available commit types with emojis and descriptions"""
        return [
            ("✨", "feat", _("A new feature")),
            ("🐛", "fix", _("A bug fix")),
            ("📚", "docs", _("Documentation only changes")),
            ("💎", "style", _("Changes that do not affect the meaning of the code")),
            ("🔨", "refactor", _("A code change that neither fixes a bug nor adds a feature")),
            ("🚀", "perf", _("A code change that improves performance")),
            ("🚨", "test", _("Adding missing tests or correcting existing tests")),
            ("📦", "build", _("Changes that affect the build system or external dependencies")),
            ("👷", "ci", _("Changes to CI configuration files and scripts")),
            ("🔧", "chore", _("Other changes that don't modify src or test files")),
            ("📝", "custom", _("Custom commit message (free text)")),
        ]

    def show_commit_type_menu(self):
        """Shows interactive menu for commit type selection"""
        commit_types = self.get_commit_types()

        # Create menu options
        options = []
        for emoji, commit_type, description in commit_types:
            options.append(f"{emoji} {commit_type}: {description}")

        # Show menu
        result = self.menu.show_menu(_("Select commit type"), options)

        if result is None:
            return None, None

        choice_index = result[0]
        emoji, commit_type, description = commit_types[choice_index]

        return emoji, commit_type

    def get_commit_message_with_type(self):
        """Gets commit message with type selection"""
        # Step 1: Select commit type
        emoji, commit_type = self.show_commit_type_menu()

        if emoji is None or commit_type is None:
            self.last_commit_type = None
            return None

        # Step 2: Get commit description
        if commit_type == "custom":
            # For custom, allow free text
            self.console.print("", style="cyan")
            self.console.print(_("Enter your custom commit message:"), style="cyan")
            print("\033[1;36m> \033[0m", end="")
            description = input()

            if not description:
                self.last_commit_type = None
                return None

            self.last_commit_type = None
            return description
        else:
            # For conventional commits, get description
            self.console.print("", style="cyan")
            self.console.print(_("{0} {1}: Enter description").format(emoji, commit_type), style="cyan")
            print(f"\033[1;36m{emoji} {commit_type}: \033[0m", end="")
            description = input()

            if not description:
                self.last_commit_type = None
                return None

            self.last_commit_type = commit_type
            return f"{emoji} {commit_type}: {description}"

    def custom_commit_prompt(self):
        """Gets commit message from user with type selection"""
        return self.get_commit_message_with_type()

    def apply_auto_version_bump(self, commit_message, explicit_type=None):
        """Automatically bumps APP_VERSION based on commit metadata."""
        from .version_bumper import apply_auto_version_bump as _bump

        return _bump(self, commit_message, explicit_type)

    def build_aur_package(self) -> bool:
        """Triggers workflow to build an AUR package"""
        # Ensure GitHub token is available (required for triggering workflows)
        if not self.github_api.ensure_github_token(self.logger):
            self.logger.log("red", _("✗ Cannot build AUR package without a GitHub token."))
            return False

        aur_package_name = self.args.aur
        if not aur_package_name:
            self.logger.log("purple", _("Enter the AUR package name (ex: showtime): type EXIT to exit"))
            while True:
                aur_package_name = Prompt.ask("> ")
                aur_package_name = aur_package_name.replace("aur-", "").replace("aur/", "")

                if aur_package_name.upper() == "EXIT":
                    self.logger.log("yellow", _("Exiting script. No action was performed."))
                    return False
                elif not aur_package_name:
                    self.logger.log("red", _("Error: No package name was entered."))
                    continue
                break

        # Summary of choices for AUR
        self.show_aur_summary(aur_package_name)

        # Detect if running in GUI mode (confirmation already done by GTK dialog)
        is_gui_mode = hasattr(self.menu, "__class__") and "GTK" in self.menu.__class__.__name__

        # In CLI mode, ask for confirmation; in GUI mode, skip (already confirmed)
        if not is_gui_mode:
            if not self.menu.confirm(_("Do you want to proceed with building the PACKAGE?")):
                self.logger.log("red", _("Package build cancelled."))
                return False

        self.logger.log("cyan", _("Starting AUR package build..."))

        # AUR builds don't need local branches - they just trigger the GitHub workflow
        # The aur-build workflow clones the AUR package directly from aur.archlinux.org

        # Trigger workflow (no branch needed for AUR)
        return self.github_api.trigger_workflow(aur_package_name, "aur", "", True, self.tmate_option, self.logger)

    def show_aur_summary(self, aur_package_name: str):
        """Shows a summary of choices for AUR package build using Rich"""
        aur_url = f"https://aur.archlinux.org/{aur_package_name}.git"
        timestamp = datetime.now().strftime("%y.%m.%d-%H%M")

        data = [
            (_("Organization"), self.organization),
            (_("Repo Workflow"), self.repo_workflow),
            (_("User Name"), self.github_user_name),
            (_("Package AUR Name"), aur_package_name),
            (_("Branch_type"), f"aur-{timestamp}"),
            (_("New Branch"), f"aur-{timestamp}"),
            (_("Url"), aur_url),
            (_("TMATE Debug"), str(self.tmate_option)),
        ]

        self.logger.display_summary(_("AUR - Summary of Choices"), data)

    def _main_menu_entries(self):
        entries = []
        if self.is_git_repo:
            entries.extend(
                [
                    (_("Download updates"), "pull"),
                    (_("Publish changes"), "commit"),
                    (_("Commit locally (no push)"), "commit_only"),
                    (_("Manage branches"), "branches"),
                ]
            )
            if self.settings.get("package_features_enabled", False):
                entries.append((_("Build package"), "package"))
        if self.settings.get("aur_features_enabled", False):
            entries.append((_("Build from the AUR"), "aur"))
        entries.append((_("Settings"), "settings"))
        if self.is_git_repo:
            entries.append((_("Repository maintenance"), "advanced"))
        entries.append((_("Exit"), "exit"))
        return entries

    def _menu_pull(self):
        from .pull_operations import pull_latest

        pull_latest(self)
        return False

    def _menu_commit(self):
        from .commit_operations import commit_and_push

        commit_and_push(self)
        return True

    def _menu_commit_only(self):
        """Record the work locally and leave publishing for a later run."""
        from .commit_operations import commit_and_push

        commit_and_push(self, push=False)
        return True

    def _choose_publish_targets(self) -> bool:
        """Ask which organizations publish: the principal alone, the other alone, or both."""
        from .destination import describe_targets, remember_targets

        if self._organization_from_command_line:
            return True
        principal = self.organization
        other = next((org for org in VALID_ORGANIZATIONS if org != principal), "")
        choices = [[principal], [other], [principal, other]] if other else [[principal]]
        labels = [describe_targets(choice) for choice in choices] + [_("Back")]
        current = self.publish_targets()
        default = next((index for index, choice in enumerate(choices) if choice == current), 0)
        result = self.menu.show_menu(_("Where to publish"), labels, default_index=default)
        if result is None or result[0] == len(choices):
            return False
        targets = choices[result[0]]
        if self.set_publish_targets(targets):
            remember_targets(self.settings, targets)
        return True

    def _menu_package(self):
        if not self._choose_publish_targets():
            return False
        branch_options = [*self.branch_types(), _("Back")]
        branch_result = self.menu.show_menu(_("Select repository"), branch_options)
        if branch_result is None or branch_options[branch_result[0]] == _("Back"):
            return False
        debug_result = self.menu.show_menu(_("Enable TMATE debug session?"), [_("No"), _("Yes")])
        if debug_result is None:
            return False
        message = self.custom_commit_prompt() if GitUtils.has_changes() else None
        if GitUtils.has_changes() and not message:
            self.logger.log("red", _("Commit message cannot be empty."))
            return False
        from .package_operations import commit_and_generate_package

        commit_and_generate_package(self, branch_options[branch_result[0]], message, debug_result[0] == 1)
        return True

    def _menu_aur(self):
        debug_result = self.menu.show_menu(_("Enable TMATE debug session?"), [_("No"), _("Yes")])
        if debug_result is None:
            return False
        self.tmate_option = debug_result[0] == 1
        self.args.aur = None
        self.build_aur_package()
        return True

    def _menu_branches(self):
        from .branch_menu import branch_menu

        branch_menu(self)
        return False

    def _menu_settings(self):
        if self.settings_menu:
            self.settings_menu.show()
        return False

    def _menu_advanced(self):
        self.advanced_menu()
        return False

    def _menu_exit(self):
        self.logger.log("yellow", _("Exiting script. No action was performed."))
        return True

    def main_menu(self):
        """Display the capability-aware menu and dispatch one semantic action."""
        handlers = {
            "pull": self._menu_pull,
            "commit": self._menu_commit,
            "commit_only": self._menu_commit_only,
            "package": self._menu_package,
            "aur": self._menu_aur,
            "branches": self._menu_branches,
            "settings": self._menu_settings,
            "advanced": self._menu_advanced,
            "exit": self._menu_exit,
        }
        while True:
            entries = self._main_menu_entries()
            result = self.menu.show_menu(_("Main Menu"), [label for label, _action in entries])
            if result is None:
                return
            action = entries[result[0]][1]
            if handlers[action]():
                return

    def advanced_menu(self):
        """Displays advanced options menu"""
        options = [
            _("Delete branches (except main and latest)"),
            _("Delete failed Action jobs"),
            _("Delete successful Action jobs"),
            _("Delete all tags"),
            _("Merge branch to main"),
            _("Revert commit"),
            _("Back"),
        ]

        while True:
            result = self.menu.show_menu(_("Advanced Menu"), options)
            if result is None or result[0] == 6:  # None ou "Back"
                return

            choice = result[0]

            if choice == 0:  # Delete branches
                GitUtils.cleanup_old_branches(self.logger, self.menu)

            elif choice == 1:  # Delete failed Action jobs
                if self.github_api.ensure_github_token(self.logger):
                    self.github_api.clean_action_jobs("failure", self.logger, self.menu)

            elif choice == 2:  # Delete successful Action jobs
                if self.github_api.ensure_github_token(self.logger):
                    self.github_api.clean_action_jobs("success", self.logger, self.menu)

            elif choice == 3:  # Delete tags
                if self.github_api.ensure_github_token(self.logger):
                    self.github_api.clean_all_tags(self.logger, self.menu)

            elif choice == 4:  # Merge branch to main
                self.merge_branch_menu()

            elif choice == 5:  # Revert commit
                self.revert_commit_menu()

    def merge_branch_menu(self):
        """Displays menu for merging branches to main"""
        if not self.is_git_repo:
            self.logger.log("red", _("This operation is only available in git repositories."))
            return

        # Fetch the latest list of branches first
        subprocess.run_git(["git", "fetch", "--all", "--prune"], check=True, intent="ordinary")

        # Get available branches
        try:
            # Get all branches
            result = subprocess.run_git(
                ["git", "branch", "-r"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                check=True,
                intent="ordinary",
            )

            branches = []
            for line in result.stdout.strip().split("\n"):
                branch = line.strip().replace("origin/", "")
                # Filter only testing and stable branches
                if branch.startswith(("dev-")) and branch != "HEAD":
                    branches.append(branch)

            if not branches:
                self.logger.log("yellow", _("No dev branches found to merge."))
                return

            # Sort branches by date (newest first)
            branches.sort(reverse=True)

            # Add a Back option
            branches.append(_("Back"))

            # Show branch selection menu
            branch_result = self.menu.show_menu(_("Select branch to merge to main"), branches)
            if branch_result is None or branches[branch_result[0]] == _("Back"):
                return

            selected_branch = branches[branch_result[0]]

            # Ask if should auto-merge
            merge_options = [_("Create PR (manual approval)"), _("Create PR and auto-merge")]
            merge_result = self.menu.show_menu(_("Select merge option"), merge_options)
            if merge_result is None:
                return

            auto_merge = merge_result[0] == 1  # True if "Create PR and auto-merge" is selected
            GitUtils.refresh_default_branch()
            target_branch = GitUtils.default_branch()
            if not target_branch:
                self.logger.log("red", _("Invalid target branch: {0}").format(_("unknown branch")))
                return

            # Show summary
            data = [
                (_("Source Branch"), selected_branch),
                (_("Target Branch"), target_branch),
                (_("Auto-merge"), _("Yes") if auto_merge else _("No")),
            ]

            self.logger.display_summary(_("Merge Summary"), data)

            # Confirm action
            if not self.menu.confirm(_("Do you want to proceed with creating the pull request?")):
                self.logger.log("yellow", _("Operation cancelled by user."))
                return

            # Create pull request
            if not self.github_api.ensure_github_token(self.logger):
                return
            from .branch_handler import ensure_pull_request_branches

            if not ensure_pull_request_branches(self, selected_branch, target_branch):
                return
            pr_info = self.github_api.create_pull_request(selected_branch, target_branch, auto_merge, self.logger)

            if pr_info and auto_merge and not pr_info.get("auto_merged"):
                self.logger.log("yellow", _("The pull request is open but was not merged; the reason is above."))
            elif pr_info:
                self.logger.log("green", _("Pull request operation completed."))
                if pr_info.get("auto_merged"):
                    from .main_sync import sync_with_main

                    # The merge happened on GitHub; bring this computer's copies along.
                    sync_with_main(self)

        except (subprocess.SubprocessError, ValueError) as error:
            self.logger.log("red", _("Could not prepare the merge request: {0}").format(error))

    def revert_commit_menu(self):
        """Display menu for reverting / resetting commits."""
        from .revert_operations import revert_commit_menu as _revert

        _revert(self)

    def run(self) -> bool:
        """Run the operation the arguments name, or the menu; False when a
        scripted operation did not complete, for the exit status."""
        commit_only = getattr(self.args, "no_push", False)
        if (self.args.commit or commit_only) and not self.args.build:
            from .commit_operations import commit_and_push

            return commit_and_push(self, push=not commit_only)
        if self.args.build:
            from .package_operations import commit_and_generate_package

            return commit_and_generate_package(self, self.args.build, self.args.commit, self.args.tmate)
        if self.args.aur:
            return self.build_aur_package()
        self.main_menu()
        return True


def parse_arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse command-line arguments with standard, scriptable help."""
    parser = argparse.ArgumentParser(
        description=f"{APP_NAME} v{APP_VERSION} - {APP_DESC}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    parser.add_argument(
        "-o",
        "--org",
        "--organization",
        dest="organization",
        help=_("Configure GitHub organization (default: the destination saved in settings, else big-comm)"),
        choices=VALID_ORGANIZATIONS,
        default=None,
    )

    parser.add_argument("-b", "--build", help=_("Commit/push and generate package"), choices=VALID_BRANCHES)

    parser.add_argument("-c", "--commit", help=_("Just commit/push with the specified message"))

    parser.add_argument(
        "--no-push",
        "--commit-only",
        dest="no_push",
        action="store_true",
        help=_("Commit locally without pushing; publish it later"),
    )

    parser.add_argument("-F", "--commit-file", help=_("Read commit message from file (multi-line support)"))

    parser.add_argument("-a", "--aur", help=_("Build AUR package"))

    parser.add_argument("-n", "--nocolor", action="store_true", help=_("Suppress color printing"))

    parser.add_argument("-V", "--version", action="store_true", help=_("Print application version"))

    parser.add_argument("-t", "--tmate", action="store_true", help=_("Enable tmate for debugging"))

    parser.add_argument("--dry-run", action="store_true", help=_("Simulate operations without executing"))

    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help=_("With --build testing: publish the branch and start the workflow without asking"),
    )

    parser.add_argument(
        "-p",
        "--package",
        dest="packages",
        action="append",
        metavar="DIR",
        help=_("With --build: the package directory to build where a repository holds several (repeatable)"),
    )

    args = parser.parse_args(argv)
    if (args.yes or args.packages) and not args.build:
        parser.error(_("--yes and --package apply only to --build."))
    # Other repositories merge into main, which can conflict or rewrite it:
    # those steps keep their questions.
    if args.yes and args.build != "testing":
        parser.error(_("--yes builds only testing packages."))
    if args.yes and (args.commit or args.commit_file):
        parser.error(_("--yes builds committed work: commit first and leave out --commit."))
    # A package build resolves its source from origin by branch name, so a
    # commit that never reaches the remote would build the previous state.
    if args.no_push and args.build:
        parser.error(_("--no-push cannot be combined with --build: the package build needs the pushed branch."))
    return args


def print_version() -> None:
    """Print the localized application version and license notice."""
    print_version_panel(
        Console(),
        app_name=APP_NAME,
        app_version=APP_VERSION,
        app_description=APP_DESC,
    )
