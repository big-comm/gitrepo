# The build itself lives in iso-profiles/build-iso/build-iso.sh -- the same
# engine the GitLab pipeline and the GitHub workflow run, tested in that
# repository. What gitrepo owns is the contract: clone the right checkouts and
# hand the engine the right environment.

import subprocess
import unittest.mock as mock
from pathlib import Path

import pytest

import gitrepo.build_iso.core.iso_builder as iso_builder_module
from gitrepo.build_iso.core.iso_builder import BUILD_ENGINE_REPO, ISOBuilder


def _builder(tmp_path: Path, **extra) -> ISOBuilder:
    config = {"container_engine": "docker", "output_dir": str(tmp_path)}
    config.update(extra)
    return ISOBuilder(config)


def _env(builder: ISOBuilder) -> dict[str, str]:
    """The -e assignments _run_container passes to the engine."""
    argv = []
    builder_env = {}
    # The env pairs are built inline in _run_container, so read them off the
    # command it would launch rather than starting a container.
    process = mock.Mock()
    process.stdout = mock.Mock()
    process.stdout.read = mock.Mock(return_value=b"")
    process.wait = mock.Mock()
    process.returncode = 0
    with mock.patch.object(
        iso_builder_module.subprocess, "Popen", side_effect=lambda a, **k: argv.append(a) or process
    ):
        assert builder._run_container() is True
    cmd = argv[0]
    for i, item in enumerate(cmd):
        if item == "-e" and "=" in cmd[i + 1]:
            key, value = cmd[i + 1].split("=", 1)
            builder_env[key] = value
    return builder_env


def test_the_engine_checkout_is_cloned_and_recorded(tmp_path):
    script = _builder(tmp_path)._build_setup_script()

    assert 'git clone --depth 1 "$ENGINE_REPO"' in script
    assert "GITREPO-MANIFEST iso-profiles" in script
    assert "bash /root/gitrepo-build/iso-profiles/build-iso/build-iso.sh" in script
    # Exactly one ISO must come out, or the build failed.
    assert "-name '*.iso' | wc -l" in script


def test_biglinux_builds_from_the_engine_checkout_itself(tmp_path):
    builder = _builder(
        tmp_path,
        distroname="biglinux",
        iso_profiles_repo="https://github.com/biglinux/iso-profiles",
    )

    assert builder._uses_separate_profiles() is False
    assert "PROFILES_ROOT" not in _env(builder)
    # One clone only: the engine checkout is the profiles checkout.
    assert builder._build_setup_script().count("git clone") == 1


def test_bigcommunity_brings_its_own_profiles_checkout(tmp_path):
    builder = _builder(
        tmp_path,
        distroname="bigcommunity",
        iso_profiles_repo="https://github.com/big-comm/iso-profiles",
        branches={"manjaro": "stable", "community": "testing", "biglinux": "stable"},
    )

    assert builder._uses_separate_profiles() is True
    script = builder._build_setup_script()
    assert 'git clone --depth 1 "$ISO_PROFILES_REPO"' in script
    assert "GITREPO-MANIFEST profiles" in script

    env = _env(builder)
    assert env["PROFILES_ROOT"] == "/root/gitrepo-build/profiles"
    assert env["DISTRONAME"] == "bigcommunity"
    assert env["BIGCOMMUNITY_BRANCH"] == "testing"


def test_local_profiles_are_copied_not_edited_in_place(tmp_path):
    profiles = tmp_path / "my-profiles"
    profiles.mkdir()
    builder = _builder(
        tmp_path,
        iso_profiles_source="local",
        iso_profiles_local_path=str(profiles),
    )

    script = builder._build_setup_script()
    # The mount is read-only and the engine edits profiles in place, so the
    # script must copy before building.
    assert "cp -a /root/gitrepo-input/iso-profiles /root/gitrepo-build/profiles" in script
    assert _env(builder)["PROFILES_ROOT"] == "/root/gitrepo-build/profiles"


def test_the_engine_env_contract_is_complete(tmp_path):
    env = _env(
        _builder(
            tmp_path,
            distroname="biglinux",
            edition="kde",
            kernel="lts",
            branches={"manjaro": "testing", "biglinux": "testing", "community": ""},
        )
    )

    assert env["ENGINE_REPO"] == BUILD_ENGINE_REPO
    assert env["EDITION"] == "kde"
    assert env["KERNEL"] == "lts"
    assert env["MANJARO_BRANCH"] == "testing"
    assert env["BIGLINUX_BRANCH"] == "testing"
    # An empty community branch must not reach the engine, which validates it.
    assert env["BIGCOMMUNITY_BRANCH"] == "stable"
    assert env["WORK_PATH"] == "/root/gitrepo-build/output"
    assert "BUILD_MIRROR" not in env


def test_the_engine_owns_the_default_mirror(tmp_path):
    # Leaving this unset lets the checked-out iso-profiles engine choose its
    # own default, keeping local, CI and GUI builds in sync.
    assert "BUILD_MIRROR" not in _env(_builder(tmp_path))


def test_a_configured_mirror_overrides_the_default(tmp_path):
    builder = _builder(tmp_path, build_mirror="https://linorg.usp.br/manjaro")

    assert _env(builder)["BUILD_MIRROR"] == "https://linorg.usp.br/manjaro"


def test_a_trailing_slash_never_reaches_the_engine(tmp_path):
    # manjaro-tools appends `/$branch/$repo/$arch` to this value, so a slash the
    # user typed becomes `manjaro//stable/core/...`. Behind a CDN that empty path
    # segment is cached as a URL of its own, serving a package database weeks
    # older than the packages it names -- a 404 an hour into the build.
    builder = _builder(tmp_path, build_mirror="https://linorg.usp.br/manjaro/")

    assert _env(builder)["BUILD_MIRROR"] == "https://linorg.usp.br/manjaro"


@pytest.mark.parametrize(
    "mirror",
    [
        "https://example.org/m; rm -rf /",
        "https://example.org/$(id)",
        "https://example.org/`id`",
        "https://example.org/m'\nbuild_mirror=evil",
        "ftp://example.org/manjaro",
        "not-a-url",
    ],
)
def test_an_unsafe_mirror_is_refused(tmp_path, mirror):
    # The mirror becomes an environment value the engine writes into
    # manjaro-tools.conf, which the build sources; shell syntax must never
    # get that far.
    with pytest.raises(ValueError):
        _builder(tmp_path, build_mirror=mirror)._build_setup_script()


def test_no_generator_logic_is_duplicated_from_the_engine(tmp_path):
    # The seds, patches and repository setup all live in the engine now; a
    # copy here would be the drift the migration removed.
    script = _builder(tmp_path)._build_setup_script()
    source = Path(iso_builder_module.__file__).read_text(encoding="utf-8")

    assert "talesam/build-iso" not in source
    for marker in ("pacman-key", "mknod", "sed -i", "buildiso -"):
        assert marker not in script, f"engine responsibility leaked into the setup script: {marker}"


def test_community_testing_reaches_the_engine_for_biglinux(tmp_path):
    builder = _builder(
        tmp_path,
        distroname="biglinux",
        iso_profiles_repo="https://github.com/biglinux/iso-profiles",
        community_testing=True,
    )

    assert _env(builder)["COMMUNITY_TESTING"] == "true"
    # An engine that predates the option would ignore it and build without the
    # repository, so the cloned engine is checked before the build starts.
    script = builder._build_setup_script()
    assert "grep -q COMMUNITY_TESTING /root/gitrepo-build/iso-profiles/build-iso/build-iso.sh" in script
    assert script.index("grep -q COMMUNITY_TESTING") < script.index("bash /root/gitrepo-build/iso-profiles/build-iso")


def test_community_testing_is_off_by_default(tmp_path):
    builder = _builder(tmp_path, distroname="biglinux", iso_profiles_repo="https://github.com/biglinux/iso-profiles")

    assert _env(builder)["COMMUNITY_TESTING"] == "false"
    assert "grep -q COMMUNITY_TESTING" not in builder._build_setup_script()


def test_community_testing_is_never_sent_for_bigcommunity(tmp_path):
    # The engine rejects it there: bigcommunity has its own community channel.
    builder = _builder(
        tmp_path,
        distroname="bigcommunity",
        iso_profiles_repo="https://github.com/big-comm/iso-profiles",
        community_testing=True,
    )

    assert _env(builder)["COMMUNITY_TESTING"] == "false"


def test_big_defaults_reach_engine(tmp_path):
    builder = _builder(tmp_path, distroname="biglinux", iso_profiles_repo="https://github.com/biglinux/iso-profiles")

    env = _env(builder)
    assert env["KERNEL"] == "big-lts"
    assert env["MESA"] == "big"
    # An engine that predates MESA would keep Manjaro's mesa without a word.
    script = builder._build_setup_script()
    assert "grep -q swap_mesa /root/gitrepo-build/iso-profiles/build-iso/build-iso.sh" in script
    assert script.index("grep -q swap_mesa") < script.index("bash /root/gitrepo-build/iso-profiles/build-iso")


def test_manjaro_mesa_needs_no_engine_check(tmp_path):
    builder = _builder(tmp_path, mesa="manjaro")

    assert _env(builder)["MESA"] == "manjaro"
    assert "grep -q swap_mesa" not in builder._build_setup_script()


def _secureboot_guard(builder: ISOBuilder) -> str:
    return next(line for line in builder._build_setup_script().splitlines() if "Secure Boot" in line)


@pytest.mark.parametrize("kernel", ["big", "big73"])
def test_secureboot_reaches_engine(tmp_path, kernel):
    builder = _builder(tmp_path, kernel=kernel, secureboot=True)

    assert _env(builder)["SECUREBOOT"] == "true"
    script = builder._build_setup_script()
    assert script.index(_secureboot_guard(builder)) < script.index("bash /root/gitrepo-build/iso-profiles/build-iso")


@pytest.mark.parametrize(
    "engine,supported",
    [
        # The option: read_inputs gives it this default.
        ('SECUREBOOT="${SECUREBOOT:-false}"\nSECUREBOOT_LIVE=/usr/share/big-secureboot-live\n', True),
        # The engine that installed the signed loader on every build, before the option.
        ("SECUREBOOT_LIVE=/usr/share/big-secureboot-live\ninstall_secureboot_loader\n", False),
    ],
)
def test_secureboot_guard_detects_engine(tmp_path, engine, supported):
    # An engine without the option would build the unsigned loader, or the signed one, without a word.
    checkout = tmp_path / "engine"
    (checkout / "build-iso").mkdir(parents=True)
    (checkout / "build-iso" / "build-iso.sh").write_text(engine, encoding="utf-8")
    guard = _secureboot_guard(_builder(tmp_path, kernel="big", secureboot=True))
    guard = guard.replace("/root/gitrepo-build/iso-profiles", str(checkout))

    proc = subprocess.run(["bash", "-c", guard], check=False, capture_output=True, text=True)

    assert (proc.returncode == 0) is supported, proc.stderr


@pytest.mark.parametrize("kernel,requested", [("big", False), ("lts", True)])
def test_secureboot_off_unless_big_kernel(tmp_path, kernel, requested):
    # The engine refuses SECUREBOOT with any kernel but a Big one.
    builder = _builder(tmp_path, kernel=kernel, secureboot=requested)

    assert _env(builder)["SECUREBOOT"] == "false"
    assert "Secure Boot" not in builder._build_setup_script()


@pytest.mark.parametrize(
    "engine,supported",
    [
        ('    case "$KERNEL" in\n        big-lts)\n            KERNEL_META=linux-big-lts\n', True),
        ('    case "$KERNEL" in\n        big)\n', False),
    ],
)
def test_big_lts_guard_detects_engine(tmp_path, engine, supported):
    checkout = tmp_path / "engine"
    (checkout / "build-iso").mkdir(parents=True)
    (checkout / "build-iso" / "build-iso.sh").write_text(engine, encoding="utf-8")
    script = _builder(tmp_path, kernel="big-lts", secureboot=False)._build_setup_script()
    guard = next(line for line in script.splitlines() if "Big LTS" in line)
    guard = guard.replace("/root/gitrepo-build/iso-profiles", str(checkout))

    proc = subprocess.run(["bash", "-c", guard], check=False, capture_output=True, text=True)

    assert (proc.returncode == 0) is supported, proc.stderr
