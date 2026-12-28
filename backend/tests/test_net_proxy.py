"""Tests for safe local loopback proxy discovery."""
from backend.app import net_proxy


def test_system_proxy_accepts_loopback_and_rejects_remote_or_local_targets(monkeypatch):
    monkeypatch.delenv('ACQUISITION_HTTP_PROXY', raising=False)
    monkeypatch.delenv('HTTPS_PROXY', raising=False)
    monkeypatch.delenv('https_proxy', raising=False)
    monkeypatch.delenv('HTTP_PROXY', raising=False)
    monkeypatch.delenv('http_proxy', raising=False)
    monkeypatch.setattr(net_proxy.sys, 'platform', 'darwin')
    monkeypatch.setattr(net_proxy.urllib.request, 'getproxies', lambda: {'https': 'http://127.0.0.1:1082'})

    # Overseas endpoints use auto-discovered macOS loopback proxy; CN CDNs & api.tikhub.dev stay direct.
    assert net_proxy.system_proxy_url('https://api.apikey.fan/v1', allow_in_pytest=True) == 'http://127.0.0.1:1082'
    assert net_proxy.system_proxy_url('https://api.tikhub.io/v1', allow_in_pytest=True) == 'http://127.0.0.1:1082'
    assert net_proxy.system_proxy_url('https://api.tikhub.dev/v1', allow_in_pytest=True) is None
    assert net_proxy.system_proxy_url('https://v5-dy-ov-experiment.zjcdn.com/a.mp4', allow_in_pytest=True) is None
    assert net_proxy.system_proxy_url('http://127.0.0.1:8787/api/health', allow_in_pytest=True) is None
    assert net_proxy.system_proxy_url('http://localhost:3199/mcp', allow_in_pytest=True) is None
    assert net_proxy.system_proxy_url('http://192.168.1.10/test', allow_in_pytest=True) is None
    # Disabled during pytest by default
    assert net_proxy.system_proxy_url('https://api.apikey.fan/v1') is None

    # Explicit ACQUISITION_HTTP_PROXY overrides CN-direct bypass while still protecting loopback/private targets
    monkeypatch.setenv('ACQUISITION_HTTP_PROXY', 'http://127.0.0.1:1082')
    assert net_proxy.system_proxy_url('https://api.tikhub.dev/v1', allow_in_pytest=True) == 'http://127.0.0.1:1082'
    assert net_proxy.system_proxy_url('http://127.0.0.1:8787/api/health', allow_in_pytest=True) is None

    # Never accepts remote/untrusted proxy hosts
    monkeypatch.setenv('ACQUISITION_HTTP_PROXY', 'http://evil.example.com:8080')
    monkeypatch.setattr(net_proxy.urllib.request, 'getproxies', lambda: {'https': 'http://10.0.0.5:8080'})
    assert net_proxy.system_proxy_url('https://api.apikey.fan/v1', allow_in_pytest=True) is None
