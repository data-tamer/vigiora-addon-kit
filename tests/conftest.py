import pytest

from vigiora_addon import Client, RetryPolicy

FAST = RetryPolicy(attempts=3, base_sec=0.01, cap_sec=0.05)


@pytest.fixture
def make_client(fake_vigiora, tmp_path):
    """Builds clients for the fake server, each with its own data folder unless one is given."""
    made = []

    def make(service_name="test-addon", *, data_dir=None, **env):
        e = fake_vigiora.env(data_dir=str(data_dir or tmp_path / f"data{len(made)}"), service_name=service_name)
        e.update(env)
        c = Client.from_env(service_name, env=e, retry=FAST)
        made.append(c)
        return c

    yield make
    for c in made:
        c.stop()


@pytest.fixture(autouse=True)
def _no_real_docker(monkeypatch):
    """The tests never ask the machine's Docker anything: without this fixture's fake, Docker counts as absent."""
    import vigiora_addon.baseimages as b

    monkeypatch.setattr(b.shutil, "which", lambda name: None)
