import os

from app import proxy


def test_clean_proxy_adds_scheme():
    assert proxy._clean_proxy("127.0.0.1:3067") == "http://127.0.0.1:3067"
    assert proxy._clean_proxy("http://127.0.0.1:3067") == (
        "http://127.0.0.1:3067"
    )
    assert proxy._clean_proxy("") == ""


def test_proxy_endpoint_parses_host_and_port():
    assert proxy.proxy_endpoint("http://127.0.0.1:3067") == (
        "127.0.0.1",
        3067,
    )
    assert proxy.proxy_endpoint("socks5://10.0.0.1:1080") == (
        "10.0.0.1",
        1080,
    )
    assert proxy.proxy_endpoint("http://example.com") == (
        "example.com",
        80,
    )


def test_refresh_dead_proxy_enables_bypass(monkeypatch):
    monkeypatch.setattr(
        proxy,
        "proxy_endpoint",
        lambda value=None: ("127.0.0.1", 9),
    )
    monkeypatch.setattr(
        proxy,
        "_tcp_alive",
        lambda endpoint, timeout=0: False,
    )
    monkeypatch.setattr(proxy, "_BYPASS", False)
    monkeypatch.setattr(
        proxy,
        "_ORIGINAL_NO_PROXY",
        {"NO_PROXY": "localhost", "no_proxy": "localhost"},
    )
    monkeypatch.setenv("NO_PROXY", "localhost")

    assert proxy.refresh() is False
    assert proxy.is_bypassing() is True
    assert os.environ["NO_PROXY"] == "*"
    assert os.environ["no_proxy"] == "*"

    proxy._set_bypass(False)
    assert os.environ["NO_PROXY"] == "localhost"


def test_refresh_alive_proxy_restores_bypass(monkeypatch):
    monkeypatch.setattr(proxy, "_set_proxy_env", lambda *a, **k: None)
    monkeypatch.setattr(
        proxy,
        "proxy_endpoint",
        lambda value=None: ("127.0.0.1", 3067),
    )
    monkeypatch.setattr(
        proxy,
        "_tcp_alive",
        lambda endpoint, timeout=0: True,
    )
    monkeypatch.setattr(proxy, "_BYPASS", True)
    monkeypatch.setattr(
        proxy,
        "_ORIGINAL_NO_PROXY",
        {"NO_PROXY": "localhost", "no_proxy": "localhost"},
    )
    monkeypatch.setenv("NO_PROXY", "*")

    assert proxy.refresh() is True
    assert proxy.is_bypassing() is False
    assert os.environ["NO_PROXY"] == "localhost"
