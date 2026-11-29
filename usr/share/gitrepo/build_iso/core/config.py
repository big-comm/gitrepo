#
# core/config.py - Configuration constants for Build ISO GUI
#

from gitrepo.build_iso.config import (
    APP_DISPLAY_NAME as APP_NAME,
    APP_ID,
    APP_VERSION,
    BRANCH_DESCRIPTIONS,
    BRANCH_DISPLAY_NAMES,
    BUILD_ENGINE_REPO,
    CONFIG_DIR,
    CONFIG_FILE,
    CONTAINER_IMAGE,
    DEFAULT_KERNEL,
    DEFAULT_MESA,
    DEFAULT_OUTPUT_DIR,
    DISTRO_DISPLAY_NAMES as VALID_DISTROS,
    HISTORY_FILE,
    ISO_PROFILES_REPOS,
    KERNEL_DISPLAY_NAMES as VALID_KERNELS,
    LOG_DIR_BASE,
    MESA_DISPLAY_NAMES as VALID_MESA,
    VALID_BRANCHES,
    edition_display_name,
    kernel_display_name,
    uses_secureboot,
)


__all__ = [
    "API_PROFILES",
    "APP_DESCRIPTION",
    "APP_ID",
    "APP_NAME",
    "APP_VERSION",
    "BRANCH_DESCRIPTIONS",
    "BRANCH_DISPLAY_NAMES",
    "edition_display_name",
    "kernel_display_name",
    "uses_secureboot",
    "BUILD_ENGINE_REPO",
    "CONFIG_DIR",
    "CONFIG_FILE",
    "CONTAINER_IMAGE",
    "DEFAULT_EDITION_BY_DISTRO",
    "DEFAULT_EDITIONS",
    "DEFAULT_KERNEL",
    "DEFAULT_MESA",
    "DEFAULT_OUTPUT_DIR",
    "EXCLUDED_EDITIONS",
    "HISTORY_FILE",
    "ISO_PROFILES_REPOS",
    "LOG_DIR_BASE",
    "VALID_BRANCHES",
    "VALID_DISTROS",
    "VALID_KERNELS",
    "VALID_MESA",
]


APP_DESCRIPTION = "Build BigCommunity and BigLinux ISO images"

# API URLs for fetching editions dynamically
API_PROFILES = {
    "bigcommunity": "https://api.github.com/repos/big-comm/iso-profiles/contents/bigcommunity",
    "biglinux": "https://api.github.com/repos/biglinux/iso-profiles/contents/biglinux",
}

# Default editions per distro (fallback if API unavailable)
DEFAULT_EDITIONS = {
    "bigcommunity": ["gnome", "kde", "xfce", "cinnamon", "cosmic", "deepin"],
    "biglinux": ["kde", "gnome", "xfce", "cinnamon"],
}
DEFAULT_EDITION_BY_DISTRO = {
    "bigcommunity": "gnome",
    "biglinux": "kde",
}

# Editions excluded from build selection (development/incomplete profiles)
EXCLUDED_EDITIONS = ["hyprland", "core", "minimal"]
