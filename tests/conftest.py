import pytest


@pytest.fixture(autouse=True, scope="session")
def isolated_git_config(tmp_path_factory):
    """Run every test's git with a fixture identity and no global or system config.

    The machine's global hooks (core.hooksPath), identity and signing belong to the
    person running the suite, not to the fixture repositories.
    """
    config = tmp_path_factory.mktemp("git") / "config"
    config.write_text("[user]\n\tname = GitRepo Tests\n\temail = tests@example.invalid\n", encoding="utf-8")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GIT_CONFIG_GLOBAL", str(config))
        patch.setenv("GIT_CONFIG_NOSYSTEM", "1")
        yield
