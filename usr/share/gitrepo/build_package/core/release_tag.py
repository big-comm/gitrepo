#
# core/release_tag.py - The v<APP_VERSION> tag a published package leaves behind
#
# Copyright (c) 2025, BigCommunity Team
# All rights reserved.
#

from gitrepo.common import child_process as subprocess
from gitrepo.common.child_process import authorize_destructive_git
from gitrepo.common.translation import _

from .confirmation import StructuredConfirmation
from .version_bumper import app_version_at


def _git(*args: str):
    return subprocess.run_git(["git", *args], capture_output=True, text=True, check=False, intent="ordinary")


def tag_release(bp, base: str) -> bool:
    """Tag the published default branch with its version, once per version.

    Packagers outside BigLinux (Flathub, Fedora) build from a tag, and v<APP_VERSION>
    is the one that matches what the program and its metainfo report. A version
    already tagged on origin keeps its tag. Returns False when a tag the user
    approved could not be created or pushed.
    """
    commit = _git("rev-parse", "--verify", f"refs/remotes/origin/{base}^{{commit}}").stdout.strip()
    if not commit:
        bp.logger.log("red", _("origin/{0} could not be read, so no release tag was created.").format(base))
        return False
    version = app_version_at(bp, commit)
    if not version:
        return True
    tag = f"v{version}"
    remote = _git("ls-remote", "--tags", "origin", f"refs/tags/{tag}")
    if remote.returncode != 0:
        bp.logger.log(
            "red", _("origin did not answer whether it has the tag {0}: {1}").format(tag, remote.stderr.strip())
        )
        return False
    if remote.stdout.strip():
        bp.logger.log("cyan", _("Tag {0} already exists on origin.").format(tag))
        return True

    question = _(
        "Tag this release?\n"
        "Tag: {0}\n"
        "Commit: {1} (origin/{2})\n"
        'Commands: git tag -a {0} -m "Version {3}" {1} → git push origin refs/tags/{0}'
    ).format(tag, commit[:12], base, version)
    if getattr(bp, "assume_yes", False):
        bp.logger.log("cyan", question)
    elif not bp.menu.confirm(StructuredConfirmation(question), default_yes=True):
        bp.logger.log("yellow", _("Release tag skipped."))
        return True

    created = _git("tag", "-a", tag, "-m", f"Version {version}", commit)
    if created.returncode != 0:
        bp.logger.log("red", _("The tag {0} could not be created: {1}").format(tag, created.stderr.strip()))
        return False
    pushed = _git("push", "origin", f"refs/tags/{tag}")
    if pushed.returncode != 0:
        # Without the remote tag the local one only blocks the next attempt.
        with authorize_destructive_git():
            subprocess.run_git(["git", "tag", "-d", tag], capture_output=True, check=False, intent="destructive")
        bp.logger.log("red", _("The tag {0} could not be pushed: {1}").format(tag, pushed.stderr.strip()))
        return False
    bp.logger.log("green", _("Tag {0} published.").format(tag))
    return True
