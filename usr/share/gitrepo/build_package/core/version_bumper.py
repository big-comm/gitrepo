#
# core/version_bumper.py - Semantic version bump from commit metadata
#
# Copyright (c) 2025, BigCommunity Team
# All rights reserved.
#

import dataclasses
import datetime
import os
import re
import stat
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass

from gitrepo.common import child_process as subprocess
from gitrepo.common.atomic_file import AtomicWriteError, atomic_write_text

from .git_utils import GitUtils
from .metainfo_release import with_release
from gitrepo.common.translation import _


@dataclass(frozen=True)
class FileChange:
    """The new content of one repository file."""

    file_path: str
    relative_path: str
    content: str


@dataclass(frozen=True)
class VersionBump:
    """A prepared APP_VERSION change, reviewable before anything is written.

    `metainfo` lists the AppStream files that gain the new version as their
    newest release, so software centers show the version the program reports.
    """

    file_path: str
    relative_path: str
    current_version: str
    new_version: str
    bump_level: str
    content: str
    commit_count: int = 0
    metainfo: tuple[FileChange, ...] = ()

    @property
    def relative_paths(self) -> list[str]:
        return [self.relative_path, *(change.relative_path for change in self.metainfo)]


def _extract_commit_metadata(commit_message: str, explicit_type=None):
    """Return (commit_type, breaking_change) parsed from *commit_message*."""
    commit_type = explicit_type if explicit_type not in (None, "custom") else None
    breaking_change = False
    message = (commit_message or "").strip()

    if message:
        first_line = message.splitlines()[0].strip()
        cleaned_header = re.sub(r"^[^\w]+", "", first_line)
        match = re.match(r"(?P<type>[a-zA-Z]+)(?:\([^\)]*\))?(?P<breaking>!?):", cleaned_header)
        if match:
            if not commit_type:
                commit_type = match.group("type").lower()
            if match.group("breaking"):
                breaking_change = True
        if not breaking_change and "BREAKING CHANGE" in message.upper():
            breaking_change = True

    return commit_type.lower() if commit_type else None, breaking_change


def _infer_bump_level(commit_type, breaking_change):
    """Return 'major', 'minor', 'patch', or None based on commit metadata."""
    if breaking_change:
        return "major"
    if not commit_type:
        return None
    commit_type = commit_type.lower()
    if commit_type == "feat":
        return "minor"
    patch_types = {"fix", "perf", "docs", "style", "refactor", "test", "build", "ci", "chore"}
    if commit_type in patch_types:
        return "patch"
    return None


def _bump_semver(current_version: str, bump_level: str) -> str:
    """Return the bumped semantic version string."""
    try:
        major, minor, patch = [int(p) for p in current_version.split(".")]
    except (ValueError, AttributeError):
        return current_version

    if bump_level == "major":
        major += 1
        minor = 0
        patch = 0
    elif bump_level == "minor":
        minor += 1
        patch = 0
    else:  # patch
        patch += 1

    return f"{major}.{minor}.{patch}"


APP_NAME_PATTERN = re.compile(r"APP_NAME\s*=\s*(?:_\(\s*)?[\"']([^\"']+)[\"']")
APP_VERSION_OWNER_PATTERN = re.compile(r"APP_VERSION_OWNER\s*=\s*[\"']([^\"']+)[\"']")


def _app_version_pattern():
    r"""Match an `APP_VERSION` assignment to a quoted semantic version.

    A declaration may carry a type between the name and the `=`, which is how
    every statically typed language writes one:

        APP_VERSION = "3.0.0"                       # Python, shell, JS
        pub const APP_VERSION: &str = "3.0.0";      # Rust
        var APP_VERSION string = "3.0.0"            # Go
        const APP_VERSION: string = "3.0.0";        # TypeScript

    The middle group cannot cross a newline, an `=` or a `;`, so it stays
    inside one declaration. Group 1 is reproduced verbatim when the bump is
    written, so whatever spelling the repository uses survives untouched.

    `\b` after the name keeps `APP_VERSION_OWNER` from matching.
    """
    return re.compile(r'(APP_VERSION\b[^=;\n]*=\s*)(["\'])(\d+\.\d+\.\d+)(["\'])')


def _locate_app_version_entry(bp):
    """Find the one APP_VERSION this repository owns, or nothing when unclear.

    A single APP_VERSION in the tree is unambiguous and needs no marker. Only
    when several exist does ownership matter, so a vendored dependency is never
    bumped in place of the repository's own version.
    """
    pattern = _app_version_pattern()
    repo_path = bp.repo_path or GitUtils.get_repo_root_path()
    candidates = list(_version_candidate_paths(repo_path))
    identifiers = _repository_identifiers(repo_path)

    found_entries = []
    matching_entries = []
    for file_path in candidates:
        if not _is_regular_version_candidate(file_path):
            if bp.logger:
                bp.logger.log(
                    "yellow",
                    _("Skipping the version bump: {0} is not a regular file inside the repository.").format(file_path),
                )
            continue
        found = _read_version_entry(file_path, pattern)
        if not found:
            continue
        _path, content, _match = found
        found_entries.append((file_path, found))
        owner = APP_VERSION_OWNER_PATTERN.search(content)
        app_name = APP_NAME_PATTERN.search(content)
        if owner:
            matches_repository = _normalize_identifier(owner.group(1)) in identifiers
        elif app_name:
            normalized_name = _normalize_identifier(app_name.group(1))
            matches_repository = any(
                normalized_name == identifier or (len(identifier) >= 5 and normalized_name.endswith(identifier))
                for identifier in identifiers
            )
        else:
            matches_repository = False
        if matches_repository:
            matching_entries.append((file_path, found))

    if len(matching_entries) == 1:
        file_path, found = matching_entries[0]
    elif not matching_entries and len(found_entries) == 1:
        file_path, found = found_entries[0]
    else:
        _report_ambiguous_version(bp, repo_path, found_entries, matching_entries)
        return None, None, None

    bp._app_version_cache = file_path
    return found


def _report_ambiguous_version(bp, repo_path, found_entries, matching_entries) -> None:
    """Say which APP_VERSION was read and why it was left alone."""
    if not bp.logger or getattr(bp, "_app_version_warning_shown", False):
        return
    if not found_entries:
        return

    paths = ", ".join(sorted(os.path.relpath(path, repo_path) for path, _found in found_entries))
    if matching_entries:
        message = _(
            "Several APP_VERSION constants claim this repository ({0}). "
            "Keep APP_VERSION_OWNER on only one of them to bump it automatically."
        ).format(paths)
    else:
        message = _(
            "Found APP_VERSION in more than one file ({0}), so none was bumped. "
            "Add APP_VERSION_OWNER next to the one this repository owns."
        ).format(paths)
    bp.logger.log("yellow", message)
    bp._app_version_warning_shown = True


def _normalize_identifier(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _repository_identifiers(repo_path) -> set[str]:
    """Return the names this repository answers to: directory and pkgname."""
    if not repo_path:
        return set()
    identifiers = {_normalize_identifier(os.path.basename(os.path.normpath(repo_path)))}
    for relative in ("PKGBUILD", os.path.join("pkgbuild", "PKGBUILD")):
        try:
            with open(os.path.join(repo_path, relative), "r", encoding="utf-8") as pkgbuild:
                content = pkgbuild.read()
        except (OSError, UnicodeDecodeError):
            continue
        match = re.search(r"^pkgname=([a-zA-Z0-9@._+-]+)$", content, re.MULTILINE)
        if match:
            identifiers.add(_normalize_identifier(match.group(1)))
    return identifiers


def _read_version_entry(file_path, pattern):
    if not _is_regular_version_candidate(file_path):
        return None
    try:
        with open(file_path, "r", encoding="utf-8") as source:
            content = source.read()
    except (OSError, UnicodeDecodeError):
        return None
    for match in pattern.finditer(content):
        prefix = content[content.rfind("\n", 0, match.start()) + 1 : match.start()]
        if prefix.strip().startswith(("#", "//", ";", "/*")):
            continue
        if prefix.rstrip().endswith(("'", '"')):
            continue
        return file_path, content, match
    return None


def _is_regular_version_candidate(file_path) -> bool:
    if not file_path:
        return False
    try:
        info = os.lstat(file_path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size <= 1_000_000


def _version_candidate_paths(repo_path):
    if not repo_path or not os.path.isdir(repo_path):
        return
    ignored = {".git", "__pycache__", "node_modules", "vendor", "venv", ".venv", "build", "dist"}
    extensions = {
        "",
        ".py",
        ".cfg",
        ".conf",
        ".ini",
        ".json",
        ".toml",
        ".yaml",
        ".yml",
        ".txt",
        ".sh",
        ".js",
        ".ts",
        ".rs",
        ".c",
        ".h",
        ".cpp",
        ".go",
        ".rb",
        ".java",
        ".kt",
        ".vala",
    }

    result = GitUtils.list_version_candidates(repo_path)
    if result is not None:
        for relative_path in result:
            if os.path.splitext(relative_path)[1].lower() in extensions:
                yield os.path.join(repo_path, relative_path)
        return

    for root, directories, files in os.walk(repo_path):
        directories[:] = sorted(directory for directory in directories if directory not in ignored)
        for filename in sorted(files):
            if os.path.splitext(filename)[1].lower() in extensions:
                yield os.path.join(root, filename)


def _writable_repository_file(file_path: str, repo_root: str) -> str:
    """Return the canonical path when it is a regular file inside *repo_root*.

    The candidate walk sees whatever the repository contains, so a symlink
    pointing outside the tree must never become the file that gets rewritten.
    """
    if not repo_root:
        return ""
    root = os.path.realpath(repo_root)
    resolved = os.path.realpath(file_path)
    if os.path.commonpath([root, resolved]) != root:
        return ""
    try:
        info = os.lstat(file_path)
    except OSError:
        return ""
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return ""
    return resolved


def _writable_version_entry(bp):
    """Return (resolved path, repo root, content, match) for the owned APP_VERSION, or None."""
    file_path, content, match = _locate_app_version_entry(bp)
    if not file_path or not match:
        if not bp._app_version_warning_shown and bp.logger:
            bp.logger.log("yellow", _("APP_VERSION constant not found. Skipping automatic version bump."))
            bp._app_version_warning_shown = True
        return None

    repo_root = bp.repo_path or GitUtils.get_repo_root_path()
    resolved = _writable_repository_file(file_path, repo_root)
    if not resolved:
        if bp.logger:
            bp.logger.log(
                "yellow",
                _("Skipping the version bump: {0} is not a regular file inside the repository.").format(file_path),
            )
        return None
    return resolved, repo_root, content, match


def _bump_entry(entry, bump_level: str, commit_count: int = 0) -> VersionBump | None:
    resolved, repo_root, content, match = entry
    current_version = match.group(3)
    new_version = _bump_semver(current_version, bump_level)
    if current_version == new_version:
        return None

    new_assignment = f"{match.group(1)}{match.group(2)}{new_version}{match.group(4)}"
    return VersionBump(
        file_path=resolved,
        relative_path=os.path.relpath(resolved, os.path.realpath(repo_root)),
        current_version=current_version,
        new_version=new_version,
        bump_level=bump_level,
        content=content[: match.start()] + new_assignment + content[match.end() :],
        commit_count=commit_count,
    )


# Matches a diff line that sets APP_VERSION to a literal, as `git log -G` (POSIX ERE) reads it.
_VERSION_CHANGE_PICKAXE = r"""APP_VERSION[^=;]*=[[:space:]]*["'][0-9]+\.[0-9]+\.[0-9]+["']"""
_BUMP_LEVEL_RANK = {"patch": 0, "minor": 1, "major": 2}


def _messages_since_version_change(repo_root: str, relative_path: str) -> list[str]:
    """Return the messages of non-merge commits made after APP_VERSION last changed."""
    last_change = subprocess.run_git(
        ["git", "log", "-1", "--format=%H", "-G", _VERSION_CHANGE_PICKAXE, "--", relative_path],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    )
    commit = last_change.stdout.strip()
    if last_change.returncode != 0 or not commit:
        return []
    since = subprocess.run_git(
        ["git", "log", "--no-merges", "--format=%B%x00", f"{commit}..HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
        intent="ordinary",
    )
    return [message.strip() for message in since.stdout.split("\0") if message.strip()]


def plan_release_bump(bp, today: datetime.date | None = None) -> VersionBump | None:
    """Prepare the bump a published package needs when commits landed after APP_VERSION last changed.

    The commit types since that change decide the level, wherever the commits
    came from (gitrepo, pull requests, other tools); an untyped commit counts as
    a patch.
    """
    entry = _writable_version_entry(bp)
    if not entry:
        return None
    resolved, repo_root = entry[0], entry[1]
    relative_path = os.path.relpath(resolved, os.path.realpath(repo_root))
    messages = _messages_since_version_change(repo_root, relative_path)
    if not messages:
        return None
    levels = [_infer_bump_level(*_extract_commit_metadata(message)) or "patch" for message in messages]
    bump_level = max(levels, key=_BUMP_LEVEL_RANK.__getitem__)
    plan = _bump_entry(entry, bump_level, commit_count=len(messages))
    if plan is None:
        return None
    release_date = (today or datetime.date.today()).isoformat()
    metainfo = _metainfo_changes(bp, repo_root, plan.new_version, release_date)
    return dataclasses.replace(plan, metainfo=metainfo)


def app_version_at(bp, commit: str) -> str | None:
    """The repository's own APP_VERSION as *commit* records it, or None when unclear.

    The working tree can hold a bump that was never committed; a tag must name
    what the commit it points at reports.
    """
    file_path, _content, _match = _locate_app_version_entry(bp)
    if not file_path:
        return None
    repo_root = os.path.realpath(bp.repo_path or GitUtils.get_repo_root_path())
    relative_path = os.path.relpath(os.path.realpath(file_path), repo_root)
    recorded = subprocess.run_git(
        ["git", "show", f"{commit}:{relative_path}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    )
    if recorded.returncode != 0:
        return None
    match = _app_version_pattern().search(recorded.stdout)
    return match.group(3) if match else None


_METAINFO_PATHSPECS = ("*.metainfo.xml", "*.appdata.xml", "*.metainfo.xml.in", "*.appdata.xml.in")


def _tracked_metainfo(repo_root: str) -> list[str]:
    result = subprocess.run_git(
        ["git", "ls-files", "-z", "--", *_METAINFO_PATHSPECS],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        intent="ordinary",
    )
    if result.returncode != 0:
        return []
    return sorted(path for path in result.stdout.split("\0") if path)


def _metainfo_changes(bp, repo_root: str, version: str, release_date: str) -> tuple[FileChange, ...]:
    changes = []
    for relative_path in _tracked_metainfo(repo_root):
        resolved = _writable_repository_file(os.path.join(repo_root, relative_path), repo_root)
        if not resolved:
            if bp.logger:
                bp.logger.log(
                    "yellow",
                    _("{0} was left without the new release: {1}").format(
                        relative_path, _("not a regular file inside the repository")
                    ),
                )
            continue
        try:
            with open(resolved, "r", encoding="utf-8") as source:
                content = source.read()
            ElementTree.fromstring(content)
        except (OSError, UnicodeDecodeError, ElementTree.ParseError) as error:
            if bp.logger:
                bp.logger.log(
                    "yellow",
                    _("{0} was left without the new release: {1}").format(relative_path, error),
                )
            continue
        updated = with_release(content, version, release_date)
        if updated is not None:
            changes.append(FileChange(resolved, relative_path, updated))
    return tuple(changes)


def publish_version_bump(bp, plan: VersionBump) -> bool:
    """Write every file of the prepared bump, or none of them.

    Each file is replaced atomically with its own permissions; a failure puts
    back the files already written, so no half-bumped tree is left to commit.
    """
    changes = [FileChange(plan.file_path, plan.relative_path, plan.content), *plan.metainfo]
    written = []
    for change in changes:
        try:
            with open(change.file_path, "r", encoding="utf-8") as source:
                original = source.read()
            mode = stat.S_IMODE(os.stat(change.file_path).st_mode)
            atomic_write_text(change.file_path, change.content, mode=mode)
        except (OSError, UnicodeDecodeError, AtomicWriteError) as exc:
            for done, content, done_mode in reversed(written):
                atomic_write_text(done.file_path, content, mode=done_mode)
            if bp.logger:
                bp.logger.log("red", _("Could not update {0}: {1}").format(change.relative_path, exc))
            return False
        written.append((change, original, mode))

    if bp.logger:
        bp.logger.log(
            "green",
            _("APP_VERSION bumped from {0} to {1} ({2} bump) in {3}").format(
                plan.current_version, plan.new_version, plan.bump_level, plan.relative_path
            ),
        )
        for change in plan.metainfo:
            bp.logger.log("green", _("Release {0} listed in {1}").format(plan.new_version, change.relative_path))
    return True
