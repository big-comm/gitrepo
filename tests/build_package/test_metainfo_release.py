"""A published version becomes the newest release of the AppStream metainfo."""

import pytest

from gitrepo.build_package.core.metainfo_release import with_release

LISTED = """<component>
  <id>org.example.widgets</id>
  <releases>
    <release version="1.2.3" date="2026-01-02"/>
  </releases>
</component>
"""


# Expected text written by hand from the AppStream releases format: the new
# entry goes first, indented like its siblings.
@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (
            LISTED,
            LISTED.replace(
                '    <release version="1.2.3"',
                '    <release version="1.3.0" date="2026-12-09"/>\n    <release version="1.2.3"',
            ),
        ),
        (
            "<component>\n\t<releases>\n\t\t<release version='1.2.3'/>\n\t</releases>\n</component>\n",
            "<component>\n\t<releases>\n\t\t<release version=\"1.3.0\" date=\"2026-12-09\"/>"
            "\n\t\t<release version='1.2.3'/>\n\t</releases>\n</component>\n",
        ),
        (
            "<component>\n  <id>x</id>\n</component>\n",
            '<component>\n  <id>x</id>\n  <releases>\n    <release version="1.3.0" date="2026-12-09"/>\n'
            "  </releases>\n</component>\n",
        ),
        (
            "<component>\n  <releases/>\n</component>\n",
            '<component>\n  <releases>\n    <release version="1.3.0" date="2026-12-09"/>\n  </releases>\n</component>\n',
        ),
    ],
)
def test_release_added_first(content, expected):
    assert with_release(content, "1.3.0", "2026-12-09") == expected


@pytest.mark.parametrize(
    "content",
    [
        LISTED.replace("1.2.3", "1.3.0"),
        '<component>\n  <releases type="external"/>\n</component>\n',
        '<component>\n  <releases type="external">\n  </releases>\n</component>\n',
        "<not-appstream/>\n",
    ],
)
def test_file_left_alone(content):
    assert with_release(content, "1.3.0", "2026-12-09") is None
