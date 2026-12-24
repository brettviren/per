import pytest


@pytest.fixture(autouse=True)
def nothing_real(tmp_path_factory, monkeypatch):
    """Keep every test away from this account's own tools, state and config."""
    root = tmp_path_factory.mktemp("account")
    for var in ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
                "UV_TOOL_DIR", "MISE_CONFIG_DIR", "MISE_DATA_DIR", "MISE_STATE_DIR", "CARGO_HOME"):
        monkeypatch.setenv(var, str(root / var.lower()))
    for var in ("HOSTS_CONFIG", "PER_HOST", "TELI_HOST", "PER_ASKED_WITH"):
        monkeypatch.delenv(var, raising=False)
