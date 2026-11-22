"""pytest fixtures, loaded automatically once vigiora-addon-kit is installed.

fake_vigiora   a running FakeVigiora with two cameras, assigned to every add-on
addon_env      the environment variables that point an add-on at it (also applied with monkeypatch)
addon_client   a Client enrolled against it (service name "test-addon"), stopped at the end of the test
"""
from __future__ import annotations

import pytest

from ..client import Client, RetryPolicy
from .fake_server import FakeVigiora


@pytest.fixture
def fake_vigiora():
    with FakeVigiora(cameras=2) as fake:
        yield fake


@pytest.fixture
def addon_env(fake_vigiora, tmp_path, monkeypatch):
    env = fake_vigiora.env(data_dir=str(tmp_path / "data"))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return env


@pytest.fixture
def addon_client(addon_env):
    client = Client.from_env("test-addon", env=addon_env, retry=RetryPolicy(attempts=3, base_sec=0.01, cap_sec=0.05))
    client.ensure_enrolled()
    yield client
    client.stop()
