import importlib
import sys
from pathlib import Path

import pytest


SHARE_ROOT = Path(__file__).resolve().parents[2] / "usr" / "share"
sys.path.insert(0, str(SHARE_ROOT))


@pytest.fixture
def build_package_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(SHARE_ROOT))
    settings = importlib.import_module("gitrepo.build_package.core.settings")
    token_store = importlib.import_module("gitrepo.build_package.core.token_store")
    return settings, token_store


@pytest.fixture(autouse=True)
def lock_file_outside_the_checkout(request, monkeypatch, tmp_path):
    """Keep the lock out of the checkout: tests that stub git would answer its rev-parse."""
    if "repository_lock" in request.fixturenames:
        return
    monkeypatch.syspath_prepend(str(SHARE_ROOT))
    repository_lock = importlib.import_module("gitrepo.build_package.core.repository_lock")
    monkeypatch.setattr(repository_lock, "_lock_path", lambda: str(tmp_path / repository_lock.LOCK_FILE_NAME))
