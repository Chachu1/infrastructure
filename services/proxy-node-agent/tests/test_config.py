from __future__ import annotations

import pytest

from config import Settings


def base_env(**overrides: str) -> dict[str, str]:
    env = {
        "PROXY_NODE_ID": "proxy-a",
        "PROXY_NODE_WG_IP": "10.10.0.11",
        "PROXY_NODE_TAGS": "site-a",
    }
    env.update(overrides)
    return env


def test_from_env_defaults_and_proxy_url() -> None:
    settings = Settings.from_env(base_env())
    assert settings.node_id == "proxy-a"
    assert settings.wg_ip == "10.10.0.11"
    assert settings.orchestrator_url == "http://10.0.0.80:8080"
    assert settings.proxy_url == "socks5://10.10.0.11:1080"
    assert settings.tags == ("site-a",)
    assert settings.max_slots == 1
    assert settings.weight == 1.0
    assert settings.socks_host == "10.10.0.11"


def test_from_env_tags_are_trimmed_and_deduplicated() -> None:
    settings = Settings.from_env(
        base_env(PROXY_NODE_TAGS=" site-a, ,site-b,site-a ")
    )
    assert settings.tags == ("site-a", "site-b")


def test_from_env_country_declares_canonical_tag_and_preserves_tags() -> None:
    settings = Settings.from_env(
        base_env(PROXY_NODE_COUNTRY="ae", PROXY_NODE_TAGS="site-a,residential")
    )
    assert settings.tags == ("site-a", "residential", "country:AE")

    canonical = Settings.from_env(
        base_env(PROXY_NODE_COUNTRY="AE", PROXY_NODE_TAGS="site-a,country:ae")
    )
    assert canonical.tags == ("site-a", "country:AE")


def test_from_env_invalid_country_rejected() -> None:
    with pytest.raises(ValueError, match="PROXY_NODE_COUNTRY"):
        Settings.from_env(base_env(PROXY_NODE_COUNTRY="UAE"))
    with pytest.raises(ValueError, match="ISO 3166"):
        Settings.from_env(base_env(PROXY_NODE_TAGS="site-a,country:UAE"))


def test_from_env_validation_errors() -> None:
    with pytest.raises(ValueError, match="PROXY_NODE_ID is required"):
        Settings.from_env({"PROXY_NODE_WG_IP": "10.10.0.11"})
    with pytest.raises(ValueError, match="valid IPv4"):
        Settings.from_env(base_env(PROXY_NODE_WG_IP="not-an-ip"))
    with pytest.raises(ValueError, match="valid IPv4"):
        Settings.from_env(base_env(PROXY_NODE_WG_IP="2001:db8::1"))
    with pytest.raises(ValueError, match="PROXY_NODE_MAX_SLOTS"):
        Settings.from_env(base_env(PROXY_NODE_MAX_SLOTS="0"))
    with pytest.raises(ValueError, match="PROXY_NODE_WEIGHT"):
        Settings.from_env(base_env(PROXY_NODE_WEIGHT="0"))
    with pytest.raises(ValueError, match="PROXY_NODE_ORCHESTRATOR_URL"):
        Settings.from_env(base_env(PROXY_NODE_ORCHESTRATOR_URL="ftp://bad"))
    with pytest.raises(ValueError, match="PROXY_NODE_RETRY_MAX_S"):
        Settings.from_env(
            base_env(PROXY_NODE_RETRY_MIN_S="10", PROXY_NODE_RETRY_MAX_S="5")
        )
