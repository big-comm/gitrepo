#
# core/metainfo_release.py - The newest release in a repository's AppStream metainfo
#
# Copyright (c) 2025, BigCommunity Team
# All rights reserved.
#

import re


_RELEASES_OPEN = re.compile(r"^([ \t]*)<releases\b([^>/]*)>", re.MULTILINE)
_RELEASES_EMPTY = re.compile(r"^([ \t]*)<releases\b([^>/]*)/>", re.MULTILINE)
_COMPONENT_CLOSE = re.compile(r"^([ \t]*)</component>", re.MULTILINE)


def with_release(content: str, version: str, release_date: str) -> str | None:
    """Return *content* with *version* as its newest release, or None to leave it.

    The file is edited as text so its formatting, comments and translations stay
    byte for byte; a `<releases type="external">` list lives in another file.
    """
    if re.search(r"<release\b[^>]*\bversion=[\"']" + re.escape(version) + r"[\"']", content):
        return None
    entry = f'<release version="{version}" date="{release_date}"/>'
    opening = _RELEASES_OPEN.search(content)
    if opening:
        if "external" in opening.group(2):
            return None
        sibling = re.match(r"[ \t]*\n([ \t]*)<release\b", content[opening.end() :])
        indent = sibling.group(1) if sibling else opening.group(1) + "  "
        return f"{content[: opening.end()]}\n{indent}{entry}{content[opening.end() :]}"
    empty = _RELEASES_EMPTY.search(content)
    if empty and "external" in empty.group(2):
        return None
    if empty:
        indent = empty.group(1)
        block = f"{indent}<releases>\n{indent}  {entry}\n{indent}</releases>"
        return content[: empty.start()] + block + content[empty.end() :]
    closings = list(_COMPONENT_CLOSE.finditer(content))
    if not closings:
        return None
    closing = closings[-1]
    indent = closing.group(1) + "  "
    block = f"{indent}<releases>\n{indent}  {entry}\n{indent}</releases>\n"
    return content[: closing.start()] + block + content[closing.start() :]
