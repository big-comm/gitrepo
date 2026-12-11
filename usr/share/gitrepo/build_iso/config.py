#
# config.py - Configuration file for build_iso.py
#
# Copyright (c) 2025, BigCommunity Team
# All rights reserved.
#

import os
import re

# Import translation function
from gitrepo.common.translation import _

# Repository settings
APP_ID = "org.bigcommunity.buildiso"
DEFAULT_ORGANIZATION = "talesam"  # Default organization
VALID_ORGANIZATIONS = [
    # "big-comm",                              # Former communitybig
    "talesam",
    "bigbruno",
]

# Valid distros with display names
VALID_DISTROS = [
    "bigcommunity",  # Actual distro name
    "biglinux",
]

# Display names for distros (for UI)
DISTRO_DISPLAY_NAMES = {"bigcommunity": "BigCommunity", "biglinux": "BigLinux"}

# Branch settings
VALID_BRANCHES = ["stable", "testing", "unstable"]
BRANCH_DISPLAY_NAMES = {
    "stable": _("Stable"),
    "testing": _("Testing"),
    "unstable": _("Unstable"),
}
BRANCH_DESCRIPTIONS = {
    "stable": _("Tested packages. Recommended for images you will hand to other people."),
    "testing": _("Packages waiting for validation. Useful to preview the next stable set."),
    "unstable": _("Newest packages, closest to upstream. Expect breakage."),
}

# Desktop editions keep their proper product spelling in the interface.
EDITION_DISPLAY_NAMES = {
    "kde": "KDE Plasma",
    "gnome": "GNOME",
    "xfce": "Xfce",
    "cinnamon": "Cinnamon",
    "cosmic": "COSMIC",
    "deepin": "Deepin",
    "lxqt": "LXQt",
    "mate": "MATE",
    "budgie": "Budgie",
    "i3": "i3",
    "hyprland": "Hyprland",
}


def edition_display_name(edition: str) -> str:
    """Return the product spelling of an edition directory name."""
    return EDITION_DISPLAY_NAMES.get(edition.lower(), edition.capitalize())


# Kernel options, the default first
VALID_KERNELS = ["big-lts", "big", "lts", "latest", "oldlts"]
KERNEL_DISPLAY_NAMES = {
    "big-lts": _("Big LTS (Recommended)"),
    "big": _("Big"),
    "lts": _("Manjaro LTS"),
    "latest": _("Manjaro Latest"),
    "oldlts": _("Manjaro Old LTS"),
}
DEFAULT_KERNEL = VALID_KERNELS[0]
# One series of the Big kernel, named after its package: big73 is linux-big73.
BIG_SERIES = re.compile(r"big[0-9]{2,}")


def kernel_display_name(kernel: str, current_big: str = "") -> str:
    """Return the name of a kernel selector, a Big series included.

    current_big is the series big resolves to, when it is known.
    """
    if kernel == "big" and current_big:
        return _("Big {0}").format(_big_series_version(current_big))
    if kernel in KERNEL_DISPLAY_NAMES:
        return KERNEL_DISPLAY_NAMES[kernel]
    if BIG_SERIES.fullmatch(kernel):
        return _("Big {0}").format(_big_series_version(kernel))
    return kernel


def uses_secureboot(kernel: str, requested: bool) -> bool:
    """Whether a build boots through the signed BigLinux loader, which starts only a Big kernel."""
    return requested and kernel.startswith("big")


def _big_series_version(series: str) -> str:
    # The package squashes the version: big73 is 7.3, as long as the major is one digit.
    return f"{series[3]}.{series[4:]}"


# Video drivers (the engine's MESA), the default first. mesa-big is in the
# BigLinux repositories, which both distributions build with.
VALID_MESA = ["big", "manjaro"]
MESA_DISPLAY_NAMES = {
    "big": _("mesa-big (Recommended)"),
    "manjaro": _("Manjaro mesa"),
}
DEFAULT_MESA = VALID_MESA[0]

# Log directory
LOG_DIR_BASE = os.path.join(
    os.environ.get("XDG_STATE_HOME", os.path.expanduser("~/.local/state")), "gitrepo", "build-iso"
)

# ISO Profiles repositories
ISO_PROFILES = ["https://github.com/big-comm/iso-profiles", "https://github.com/biglinux/iso-profiles"]
ISO_PROFILES_REPOS = {
    "bigcommunity": "https://github.com/big-comm/iso-profiles",
    "biglinux": "https://github.com/biglinux/iso-profiles",
}

# Default ISO profiles by organization
DEFAULT_ISO_PROFILES = {
    "big-comm": "https://github.com/big-comm/iso-profiles",
    "biglinux": "https://github.com/biglinux/iso-profiles",
    "talesam": "https://github.com/big-comm/iso-profiles",  # talesam uses big-comm profiles
}

# API URLs for repositories
API_PROFILES = {
    "https://github.com/big-comm/iso-profiles": "https://api.github.com/repos/big-comm/iso-profiles/contents/",
    "https://github.com/biglinux/iso-profiles": "https://api.github.com/repos/biglinux/iso-profiles/contents/",
}

# =======================================================================================
# DEFAULT CONFIGURATIONS FOR AUTOMATIC MODE
# =======================================================================================
# To add a new organization, simply add an entry here following the same format
# as the existing ones. No need to modify the main code!
#
# NOTE: Build directories and editions are now fetched dynamically from the
# iso-profiles repository API, so no need for hardcoded lists anymore!
# =======================================================================================

ORG_DEFAULT_CONFIGS = {
    "big-comm": {
        "distroname": "bigcommunity",
        "iso_profiles_repo": "https://github.com/big-comm/iso-profiles",
        "branches": {"manjaro": "stable", "community": "stable", "biglinux": "stable"},
        "kernel": DEFAULT_KERNEL,
        "build_dir": "bigcommunity",
        "edition": "xfce",
    },
    "biglinux": {
        "distroname": "biglinux",
        "iso_profiles_repo": "https://github.com/biglinux/iso-profiles",
        "branches": {"manjaro": "stable", "community": "", "biglinux": "stable"},
        "kernel": DEFAULT_KERNEL,
        "build_dir": "biglinux",
        "edition": "kde",
    },
    "talesam": {
        "distroname": "bigcommunity",  # talesam builds BigCommunity
        "iso_profiles_repo": "https://github.com/big-comm/iso-profiles",
        "branches": {"manjaro": "stable", "community": "stable", "biglinux": "stable"},
        "kernel": DEFAULT_KERNEL,
        "build_dir": "bigcommunity",
        "edition": "gnome",
    },
    "bigbruno": {
        # The distroname names the profile directory inside iso_profiles_repo,
        # so biglinux profiles mean a biglinux build.
        "distroname": "biglinux",
        "iso_profiles_repo": "https://github.com/biglinux/iso-profiles",
        "branches": {"manjaro": "stable", "community": "", "biglinux": "stable"},
        "kernel": DEFAULT_KERNEL,
        "build_dir": "biglinux",
        "edition": "kde",
    },
    # =======================================================================================
    # EXAMPLE: To add a new organization, uncomment and configure:
    # =======================================================================================
    # "your-organization": {
    #     "distroname": "bigcommunity",  # or "biglinux" or your own distro
    #     "iso_profiles_repo": "https://github.com/your-organization/iso-profiles",
    #     "branches": {
    #         "manjaro": "stable",     # stable, testing, unstable
    #         "community": "stable",   # stable, testing, unstable (leave "" if not used)
    #         "biglinux": "stable"     # stable, testing, unstable (leave "" if not used)
    #     },
    #     "kernel": "big",             # big, lts, latest, oldlts
    #     "build_dir": "bigcommunity", # directory name in iso-profiles (will be validated via API)
    #     "edition": "xfce"            # xfce, kde, gnome, etc. (will be validated via API)
    # }
}

# Script version
APP_VERSION = "3.8.1"
APP_NAME = _("BUILD ISO")
APP_DISPLAY_NAME = _("Build ISO")
APP_DESC = _(
    "Wrapper for ISO building using GitHub Actions. Streamlines the process of creating custom Linux distribution ISO images through automation."
)

# =============================================================================
# LOCAL BUILD SETTINGS
# =============================================================================

BUILD_MODE_REMOTE = "remote"
BUILD_MODE_LOCAL = "local"

DEFAULT_OUTPUT_DIR = os.path.expanduser("~/ISO")
XDG_CONFIG_HOME = os.environ.get("XDG_CONFIG_HOME", os.path.expanduser("~/.config"))
CONFIG_DIR = os.path.join(XDG_CONFIG_HOME, "gitrepo")
CONFIG_FILE = os.path.join(CONFIG_DIR, "build-iso.json")
HISTORY_FILE = os.path.join(CONFIG_DIR, "build-iso-history.json")
LEGACY_CLI_CONFIG_FILE = os.path.expanduser("~/.config/build-iso/config.json")
LEGACY_GUI_CONFIG_FILE = os.path.expanduser("~/.config/build-iso-gui/settings.json")

# Compatibility aliases for callers that still name the old CLI store.
LOCAL_CONFIG_DIR = os.path.dirname(LEGACY_CLI_CONFIG_FILE)
LOCAL_CONFIG_FILE = os.path.join(LOCAL_CONFIG_DIR, "config.json")

# Container settings (following edition.yml)
CONTAINER_IMAGE = "talesam/community-build:latest"
# The ISO build engine lives inside BigLinux's iso-profiles (build-iso/), next
# to the profiles it interprets. It is the same code the GitLab pipeline and
# the GitHub workflow run. Distributions with their own profiles repository
# still build through this engine (PROFILES_ROOT override, see its header).
BUILD_ENGINE_REPO = "https://github.com/biglinux/iso-profiles"
