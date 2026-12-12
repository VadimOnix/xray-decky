"""Tests for backend.src.importer (shared import flow + subscriptions)."""

import asyncio
import base64
from unittest.mock import patch

from backend.src import importer
from backend.src.config_parser import parse_subscription_content
from backend.src.profile_store import ProfileStore


UUID = "a5a075d3-b3d5-4a03-b2e0-8a1f04b1cf75"
LINK_A = f"vless://{UUID}@a.example.com:443?security=tls"
LINK_B = "trojan://pw@b.example.com:443"


class _FakeSettings:
    def __init__(self):
        self.data = {}

    def getSetting(self, key, default=None):
        return self.data.get(key, default)

    def setSetting(self, key, value):
        self.data[key] = value

    def commit(self):
        pass


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def _store() -> ProfileStore:
    return ProfileStore(_FakeSettings())


def _run(coro):
    return asyncio.run(coro)


def _patched_fetch(body, userinfo=None, captured=None):
    async def fake_fetch(
        url, timeout=importer.FETCH_TIMEOUT, hwid=None, allow_interface_bypass=True
    ):
        if captured is not None:
            captured.append(
                {
                    "url": url,
                    "timeout": timeout,
                    "hwid": hwid,
                    "allow_interface_bypass": allow_interface_bypass,
                }
            )
        return importer.SubscriptionResponse(body, userinfo)

    return patch.object(importer, "fetch_subscription", fake_fetch)


# --- parse_subscription_content ---


def test_content_base64_and_plaintext():
    payload = f"{LINK_A}\n{LINK_B}\n"
    assert len(parse_subscription_content(_b64(payload))) == 2
    assert len(parse_subscription_content(payload)) == 2
    assert parse_subscription_content("no links here") == []
    assert parse_subscription_content("") == []


# --- import_link ---


def test_import_single_link_appends():
    store = _store()
    result = _run(importer.import_link(store, LINK_A))
    assert result["success"] is True
    assert result["profileCount"] == 1

    result = _run(importer.import_link(store, LINK_B))
    assert result["profileCount"] == 2
    # Newest import becomes active.
    assert store.get_active()["protocol"] == "trojan"


def test_import_subscription_url_stores_all_and_meta():
    store = _store()
    with _patched_fetch(f"{LINK_A}\n{LINK_B}\n"):
        result = _run(importer.import_link(store, "https://sub.example.com/s"))
    assert result["success"] is True
    assert result["profileCount"] == 2
    subscription = store.get_subscription()
    assert subscription["url"] == "https://sub.example.com/s"
    assert subscription["nodeCount"] == 2
    assert subscription["name"] == "sub.example.com"  # derived from the URL host


def test_parse_subscription_userinfo():
    info = importer.parse_subscription_userinfo(
        "upload=100; download=200; total=1000; expire=1719705600"
    )
    assert info == {
        "upload": 100,
        "download": 200,
        "total": 1000,
        "expire": 1719705600,
    }
    # Partial / messy input keeps what it can.
    assert importer.parse_subscription_userinfo("total=500; junk; download=x") == {
        "total": 500
    }
    assert importer.parse_subscription_userinfo("") is None
    assert importer.parse_subscription_userinfo(None) is None
    assert importer.parse_subscription_userinfo("nothing-here") is None


def test_import_subscription_stores_userinfo():
    store = _store()
    userinfo = {"upload": 1, "download": 2, "total": 1000, "expire": 1719705600}
    with _patched_fetch(f"{LINK_A}\n{LINK_B}\n", userinfo=userinfo):
        result = _run(importer.import_link(store, "https://sub.example.com/s"))
    assert result["success"] is True
    assert store.get_subscription()["userinfo"] == userinfo


# --- fetch_subscription fallback chain ---


def _failing_aiohttp(calls):
    async def fake(_url, _timeout, proxy=None, hwid=None):
        calls.append(proxy)
        raise OSError("stalled")

    return fake


def _no_bypass():
    """No TUN default route in place, so no tunnel-bypass attempt is offered."""

    async def fake():
        return None

    return patch.object(importer, "_tunnel_bypass_interface", fake)


def _bypass_via(interface):
    async def fake():
        return interface

    return patch.object(importer, "_tunnel_bypass_interface", fake)


def test_fetch_falls_back_to_proxy_then_curl():
    aiohttp_calls, curl_calls = [], []

    async def fake_curl(_url, _timeout, interface=None, hwid=None):
        curl_calls.append(interface)
        return importer.SubscriptionResponse(LINK_A, None)

    with _no_bypass():
        with patch.object(
            importer, "_fetch_via_aiohttp", _failing_aiohttp(aiohttp_calls)
        ):
            with patch.object(importer, "_fetch_via_curl", fake_curl):
                response = _run(
                    importer.fetch_subscription("https://sub.example.com/s")
                )

    assert response.body == LINK_A
    # Direct first, then through the local proxy, then curl.
    assert aiohttp_calls == [None, importer._LOCAL_HTTP_PROXY]
    assert curl_calls == [None]


def test_fetch_proxy_success_skips_curl():
    async def fake_aiohttp(_url, _timeout, proxy=None, hwid=None):
        if proxy is None:
            raise OSError("stalled")
        return importer.SubscriptionResponse(LINK_A, None)

    async def fake_curl(_url, _timeout, interface=None, hwid=None):
        raise AssertionError("curl must not run when the proxy path succeeds")

    with _no_bypass():
        with patch.object(importer, "_fetch_via_aiohttp", fake_aiohttp):
            with patch.object(importer, "_fetch_via_curl", fake_curl):
                response = _run(
                    importer.fetch_subscription("https://sub.example.com/s")
                )

    assert response.body == LINK_A


def test_fetch_all_attempts_failing_returns_none():
    async def fake_curl(_url, _timeout, interface=None, hwid=None):
        return importer.SubscriptionResponse(None, None)

    with _no_bypass():
        with patch.object(importer, "_fetch_via_aiohttp", _failing_aiohttp([])):
            with patch.object(importer, "_fetch_via_curl", fake_curl):
                response = _run(
                    importer.fetch_subscription("https://sub.example.com/s")
                )

    assert response.body is None


# --- tunnel bypass (TUN mode hijacks the default route) ---


def test_fetch_bypasses_tunnel_via_physical_interface():
    order, curl_calls = [], []

    async def fake_aiohttp(_url, _timeout, proxy=None, hwid=None):
        order.append(f"aiohttp:{proxy}")
        raise OSError("Network is unreachable")

    async def fake_curl(_url, _timeout, interface=None, hwid=None):
        order.append(f"curl:{interface}")
        curl_calls.append(interface)
        if interface == "wlan0":
            return importer.SubscriptionResponse(LINK_A, None)
        return importer.SubscriptionResponse(None, None)

    with _bypass_via("wlan0"):
        with patch.object(importer, "_fetch_via_aiohttp", fake_aiohttp):
            with patch.object(importer, "_fetch_via_curl", fake_curl):
                response = _run(
                    importer.fetch_subscription("https://sub.example.com/s")
                )

    assert response.body == LINK_A
    assert curl_calls == ["wlan0"]
    assert order == ["aiohttp:None", "curl:wlan0"]


def test_fetch_still_tries_tunnel_when_bypass_fails():
    async def fake_aiohttp(_url, _timeout, proxy=None, hwid=None):
        if proxy is None:
            raise OSError("blocked")
        return importer.SubscriptionResponse(LINK_B, None)

    async def fake_curl(_url, _timeout, interface=None, hwid=None):
        return importer.SubscriptionResponse(None, None)

    with _bypass_via("wlan0"):
        with patch.object(importer, "_fetch_via_aiohttp", fake_aiohttp):
            with patch.object(importer, "_fetch_via_curl", fake_curl):
                response = _run(
                    importer.fetch_subscription("https://sub.example.com/s")
                )

    assert response.body == LINK_B


def test_fetch_skips_bypass_attempt_when_no_tun_route():
    curl_calls = []

    async def fake_curl(_url, _timeout, interface=None, hwid=None):
        curl_calls.append(interface)
        return importer.SubscriptionResponse(None, None)

    with _no_bypass():
        with patch.object(importer, "_fetch_via_aiohttp", _failing_aiohttp([])):
            with patch.object(importer, "_fetch_via_curl", fake_curl):
                _run(importer.fetch_subscription("https://sub.example.com/s"))

    assert curl_calls == [None]


def test_bypass_detection_failure_does_not_break_fetch():
    async def exploding_bypass():
        raise OSError("ip: command not found")

    async def fake_aiohttp(_url, _timeout, proxy=None, hwid=None):
        return importer.SubscriptionResponse(LINK_A, None)

    with patch.object(importer, "_tunnel_bypass_interface", exploding_bypass):
        with patch.object(importer, "_fetch_via_aiohttp", fake_aiohttp):
            response = _run(importer.fetch_subscription("https://sub.example.com/s"))

    assert response.body == LINK_A


def test_curl_binds_to_interface_when_given():
    """The bypass relies on curl's --interface (SO_BINDTODEVICE on Linux)."""
    argv, _, _, _ = _run(_captured_curl_call(interface="wlan0"))
    assert "--interface" in argv
    assert argv[argv.index("--interface") + 1] == "wlan0"


def test_curl_omits_interface_flag_by_default():
    argv, _, _, _ = _run(_captured_curl_call(interface=None))
    assert "--interface" not in argv


def test_curl_pins_the_system_ca_bundle():
    """
    Without --cacert, curl uses whatever the sandbox's CA variables point at.
    """
    with patch.object(importer, "system_ca_bundle", lambda: "/etc/ssl/ca.pem"):
        argv, _, _, _ = _run(_captured_curl_call(interface=None))
    assert argv[argv.index("--cacert") + 1] == "/etc/ssl/ca.pem"


def test_curl_omits_cacert_when_no_bundle_is_found():
    with patch.object(importer, "system_ca_bundle", lambda: None):
        argv, _, _, _ = _run(_captured_curl_call(interface=None))
    assert "--cacert" not in argv


def test_curl_runs_with_a_scrubbed_environment():
    """
    Under the sandbox's LD_LIBRARY_PATH curl loads the bundle's older
    libssl.so.3 and dies before opening a socket.
    """
    dirty = {"PATH": "/usr/bin", "LD_LIBRARY_PATH": "/tmp/_MEIabc"}
    with patch.dict("os.environ", dirty, clear=True):
        _, kwargs, _, _ = _run(_captured_curl_call(interface=None))
    env = kwargs.get("env")
    assert env is not None, "curl must not inherit the sandbox environment"
    assert "LD_LIBRARY_PATH" not in env
    assert env["PATH"] == "/usr/bin"


class _FakeStdin:
    def __init__(self):
        self.buf = bytearray()
        self.closed = False

    def write(self, data: bytes):
        self.buf.extend(data)

    async def drain(self):
        pass

    def close(self):
        self.closed = True


async def _captured_curl_call(
    interface, url="https://sub.example.com/s", chunks=None, returncode=0
):
    """Run _fetch_via_curl against a stubbed subprocess; return (argv, kwargs, proc, response)."""
    seen = []
    seen_kwargs = {}
    default_chunks = [b"HTTP/1.1 200 OK\r\n\r\n" + LINK_A.encode()]

    class _Proc:
        def __init__(self):
            self.returncode = None
            self._final_rc = returncode
            self.stdin = _FakeStdin()
            self.stdout = _ChunkedStream(default_chunks if chunks is None else chunks)
            self.killed = False
            self.waited = False

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            self.waited = True
            if self.returncode is None:
                self.returncode = self._final_rc
            return self.returncode

    proc = _Proc()

    async def fake_exec(*args, **kwargs):
        seen.extend(args)
        seen_kwargs.update(kwargs)
        return proc

    with patch("shutil.which", lambda _name: "/usr/bin/curl"):
        with patch("asyncio.create_subprocess_exec", fake_exec):
            response = await importer._fetch_via_curl(
                url, 8.0, interface=interface
            )
    return list(seen), dict(seen_kwargs), proc, response


def test_curl_passes_url_via_stdin_config_and_locks_protocols():
    secret_url = 'https://sub.example.com/s?token="abc"\\def'
    argv, kwargs, proc, response = _run(
        _captured_curl_call(interface=None, url=secret_url)
    )
    assert response.body == LINK_A
    # Subscription URL / token must never appear in argv (/proc/<pid>/cmdline).
    assert all("sub.example.com" not in a and "abc" not in a for a in argv)
    assert "--config" in argv and argv[argv.index("--config") + 1] == "-"
    assert "--proto" in argv and argv[argv.index("--proto") + 1] == "=http,https"
    assert "--proto-redir" in argv and argv[argv.index("--proto-redir") + 1] == "=http,https"
    # Redirects are followed manually in Python so x-hwid is never leaked cross-origin.
    assert "-L" not in argv
    assert "--max-redirs" not in argv
    assert kwargs.get("stdin") == importer.asyncio.subprocess.PIPE
    assert proc.stdin.closed is True
    assert bytes(proc.stdin.buf) == b'url = "https://sub.example.com/s?token=\\"abc\\"\\\\def"\n'


def test_curl_rejects_control_characters_in_url():
    for bad_url in (
        "https://sub.example.com/s\noutput = /tmp/pwn",
        "https://sub.example.com/s\r\n",
        "https://sub.example.com/s\x00",
    ):
        with patch("asyncio.create_subprocess_exec") as exec_mock:
            res = _run(importer._fetch_via_curl(bad_url, 8.0))
        assert res == importer.SubscriptionResponse(None, None)
        exec_mock.assert_not_called()


def test_curl_aborts_and_reaps_oversized_chunked_stream():
    huge_chunks = [b"HTTP/1.1 200 OK\r\n\r\n"] + [b"x" * 256 * 1024] * 12
    _, _, proc, response = _run(_captured_curl_call(interface=None, chunks=huge_chunks))
    assert response == importer.SubscriptionResponse(None, None)
    assert proc.killed is True
    assert proc.waited is True
    # Stopped early instead of draining the whole stream.
    assert proc.stdout._chunks


def test_curl_kills_and_waits_on_timeout():
    class _SlowStdout:
        async def read(self, _n):
            await asyncio.sleep(10)
            return b""

    class _SlowProc:
        def __init__(self):
            self.returncode = None
            self.stdin = _FakeStdin()
            self.stdout = _SlowStdout()
            self.killed = False
            self.waited = False

        def kill(self):
            self.killed = True
            self.returncode = -9

        async def wait(self):
            self.waited = True
            return self.returncode

    proc = _SlowProc()

    async def fake_exec(*_args, **_kwargs):
        return proc

    with patch("shutil.which", lambda _name: "/usr/bin/curl"):
        with patch("asyncio.create_subprocess_exec", fake_exec):
            # timeout=-4.95 -> timeout+5 == 0.05s for fast deterministic test
            res = _run(importer._fetch_via_curl("https://sub.example.com/s", -4.95))

    assert res == importer.SubscriptionResponse(None, None)
    assert proc.killed is True
    assert proc.waited is True


# --- capped body reads ---


class _ChunkedStream:
    """
    Stand-in for aiohttp's StreamReader: read(n) hands back at most one
    buffered chunk, so it returns fewer than n bytes even when more are coming.
    """

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.requested = []

    async def read(self, n):
        self.requested.append(n)
        if not self._chunks:
            return b""
        chunk = self._chunks.pop(0)
        if len(chunk) > n:
            self._chunks.insert(0, chunk[n:])
            chunk = chunk[:n]
        return chunk


def test_read_capped_joins_short_reads():
    stream = _ChunkedStream([b"vless://a", b"\ntrojan://b", b"\n"])
    body = _run(importer._read_capped(stream, 1024))
    assert body == b"vless://a\ntrojan://b\n"


def test_read_capped_accepts_body_exactly_at_the_limit():
    stream = _ChunkedStream([b"x" * 5, b"x" * 5])
    assert _run(importer._read_capped(stream, 10)) == b"x" * 10


def test_read_capped_stops_one_byte_past_the_limit():
    stream = _ChunkedStream([b"x" * 8, b"y" * 8, b"z" * 8])
    body = _run(importer._read_capped(stream, 10))
    # One byte past the cap: enough for the caller to reject an oversized body,
    # without draining a hostile server's stream.
    assert len(body) == 11
    assert stream._chunks  # stopped early rather than reading to EOF


def test_fetch_rejects_non_http_schemes():
    response = _run(importer.fetch_subscription("ftp://sub.example.com/s"))
    assert response == importer.SubscriptionResponse(None, None)


def test_split_curl_output_redirect_chain():
    raw = (
        b"HTTP/1.1 301 Moved Permanently\r\n"
        b"Location: https://sub.example.com/final\r\n"
        b"\r\n"
        b"HTTP/2 200\r\n"
        b"Content-Type: text/plain; charset=utf-8\r\n"
        b"Subscription-Userinfo: upload=1; download=2; total=3; expire=4\r\n"
        b"\r\n"
        b"body-bytes"
    )
    status, headers, body = importer._split_curl_output(raw)
    assert status == 200
    assert headers["subscription-userinfo"] == "upload=1; download=2; total=3; expire=4"
    assert body == b"body-bytes"


def test_split_curl_output_plain_body_without_headers():
    status, headers, body = importer._split_curl_output(b"just-a-body")
    assert status is None
    assert headers == {}
    assert body == b"just-a-body"


def test_import_subscription_preserves_manual_profile():
    store = _store()
    # A manually added single server.
    _run(importer.import_link(store, LINK_A))
    manual_count = len(store.list_profiles())
    assert manual_count == 1

    # Importing a subscription must not wipe the manual server.
    with _patched_fetch("trojan://pw@s1.example.com:443\ntrojan://pw@s2.example.com:443\n"):
        result = _run(importer.import_link(store, "https://sub.example.com/s"))
    assert result["success"] is True
    addresses = {p["address"] for p in store.list_profiles()}
    # The manual server survives alongside the two new subscription servers.
    assert addresses == {"a.example.com", "s1.example.com", "s2.example.com"}


def test_import_subscription_url_fetch_failure():
    store = _store()
    with _patched_fetch(None):
        result = _run(importer.import_link(store, "https://sub.example.com/s"))
    assert result["success"] is False
    assert "fetch" in result["error"].lower()
    assert store.list_profiles() == []


def test_import_subscription_url_without_links():
    store = _store()
    with _patched_fetch("<html>not a subscription</html>"):
        result = _run(importer.import_link(store, "https://sub.example.com/s"))
    assert result["success"] is False


def test_import_pasted_base64_subscription():
    store = _store()
    result = _run(importer.import_link(store, _b64(f"{LINK_A}\n{LINK_B}")))
    assert result["success"] is True
    assert result["profileCount"] == 2
    # Pasted content is not a refreshable subscription.
    assert store.get_subscription() is None


def test_import_invalid_link():
    store = _store()
    result = _run(importer.import_link(store, "naive+https://x@h:443"))
    assert result["success"] is False
    result = _run(importer.import_link(store, "   "))
    assert result["success"] is False


def test_import_hysteria2_stores_singbox_profile():
    store = _store()
    result = _run(importer.import_link(store, "hysteria2://pw@h2.example.com:443"))
    assert result["success"] is True
    assert store.get_active()["core"] == "sing-box"


def test_import_socks_stores_xray_profile():
    store = _store()
    result = _run(importer.import_link(store, "socks://user:pw@192.168.1.5:1080#Phone"))
    assert result["success"] is True
    active = store.get_active()
    assert active["protocol"] == "socks"
    assert active["core"] == "xray"
    assert active["configType"] == "single"


# --- refresh_subscription ---


def test_refresh_replaces_list_and_preserves_active():
    store = _store()
    with _patched_fetch(f"{LINK_A}\n{LINK_B}\n"):
        _run(importer.import_link(store, "https://sub.example.com/s"))

    # Make the second server active, then refresh with reversed order.
    second = next(
        p for p in store.list_profiles() if p["protocol"] == "trojan"
    )
    store.set_active(second["id"])

    with _patched_fetch(f"{LINK_B}\n{LINK_A}\n"):
        result = _run(importer.refresh_subscription(store))
    assert result["success"] is True
    # Active server survived the refresh (matched by protocol/address/port).
    active = store.get_active()
    assert active["protocol"] == "trojan"
    assert active["address"] == "b.example.com"


def test_refresh_without_subscription():
    store = _store()
    result = _run(importer.refresh_subscription(store))
    assert result["success"] is False


# --- core_rejection_reason filtering on bulk imports ---


BAD_VLESS = f"vless://{UUID}@bad.example.com:443?type=tcp&security=none#Bad"


def test_subscription_url_filters_incompatible_and_fails_if_all_rejected():
    store = _store()
    with _patched_fetch(f"{BAD_VLESS}\n{LINK_A}\n"):
        res = _run(importer.import_link(store, "https://sub.example.com/s"))
    assert res["success"] is True
    assert res["profileCount"] == 1
    assert res["skippedCount"] == 1
    assert [p["address"] for p in store.list_profiles()] == ["a.example.com"]

    store2 = _store()
    with _patched_fetch(f"{BAD_VLESS}\n"):
        res2 = _run(importer.import_link(store2, "https://sub.example.com/s"))
    assert res2["success"] is False
    assert "VLESS" in res2["error"]
    assert store2.list_profiles() == []


def test_base64_and_singbox_imports_filter_incompatible_nodes():
    import json

    # Mixed base64 subscription
    store = _store()
    res = _run(importer.import_link(store, _b64(f"{BAD_VLESS}\n{LINK_B}")))
    assert res["success"] is True
    assert res["profileCount"] == 1
    assert res["skippedCount"] == 1

    # All-bad base64 subscription
    store_bad = _store()
    res_bad = _run(importer.import_link(store_bad, _b64(BAD_VLESS)))
    assert res_bad["success"] is False
    assert "VLESS" in res_bad["error"]

    # Mixed sing-box JSON config
    sb_mixed = {
        "outbounds": [
            {
                "type": "vless",
                "tag": "bad",
                "server": "bad.example.com",
                "server_port": 443,
                "uuid": UUID,
            },
            {
                "type": "trojan",
                "tag": "good",
                "server": "good.example.com",
                "server_port": 443,
                "password": "pw",
                "tls": {"enabled": True},
            },
        ]
    }
    store_sb = _store()
    res_sb = _run(importer.import_link(store_sb, json.dumps(sb_mixed)))
    assert res_sb["success"] is True
    assert res_sb["profileCount"] == 1
    assert res_sb["skippedCount"] == 1

    # All-bad sing-box JSON config
    sb_bad = {"outbounds": [sb_mixed["outbounds"][0]]}
    store_sb_bad = _store()
    res_sb_bad = _run(importer.import_link(store_sb_bad, json.dumps(sb_bad)))
    assert res_sb_bad["success"] is False
    assert "VLESS" in res_sb_bad["error"]


# --- MAX_PROFILES capacity enforcement ---


def test_import_enforces_max_profiles_cap():
    from backend.src.profile_store import MAX_PROFILES

    store = _store()
    for i in range(MAX_PROFILES - 1):
        store.add(
            {
                "protocol": "vless",
                "address": f"m{i}.example.com",
                "port": 443,
                "configType": "single",
                "isValid": True,
            },
            make_active=False,
        )

    # Bulk subscription truncates to remaining capacity (1 slot left).
    with _patched_fetch(f"{LINK_A}\n{LINK_B}\n"):
        res_sub = _run(importer.import_link(store, "https://sub.example.com/s"))
    assert res_sub["success"] is True
    assert res_sub["profileCount"] == 1
    assert len(store.list_profiles()) == MAX_PROFILES

    # Single link at full capacity returns clean failure.
    res_full = _run(importer.import_link(store, LINK_B))
    assert res_full["success"] is False
    assert "limit" in res_full["error"].lower()

    # Fill all MAX_PROFILES with manual entries -> subscription fails cleanly.
    store2 = _store()
    for i in range(MAX_PROFILES):
        store2.add(
            {
                "protocol": "vless",
                "address": f"m{i}.example.com",
                "port": 443,
                "configType": "single",
                "isValid": True,
            },
            make_active=False,
        )
    with _patched_fetch(f"{LINK_A}\n"):
        res_sub_full = _run(importer.import_link(store2, "https://sub.example.com/s"))
    assert res_sub_full["success"] is False
    assert "limit" in res_sub_full["error"].lower()


# --- Safe pseudonymous x-hwid (Issue #93) & allow_interface_bypass ---


def test_hwid_generation_persistence_toggle_and_regenerate(monkeypatch, tmp_path):
    monkeypatch.setenv("DECKY_USER_HOME", str(tmp_path / "empty-home"))
    settings = _FakeSettings()

    cfg1 = importer.ensure_hwid_settings(settings)
    assert cfg1["enabled"] is True
    assert importer._HWID_RE.fullmatch(cfg1["hwid"])
    assert importer.get_active_hwid(settings) == cfg1["hwid"]

    # Stable across repeated reads
    assert importer.ensure_hwid_settings(settings) == cfg1

    # Opt-out disables active header without losing stored id
    off = importer.set_hwid_enabled(settings, False)
    assert off == {"enabled": False, "hwid": cfg1["hwid"]}
    assert importer.get_active_hwid(settings) is None

    # Re-enable restores header
    on = importer.set_hwid_enabled(settings, True)
    assert on == {"enabled": True, "hwid": cfg1["hwid"]}
    assert importer.get_active_hwid(settings) == cfg1["hwid"]

    # Regenerate produces a distinct 32-hex value
    regen = importer.regenerate_hwid(settings)
    assert regen["enabled"] is True
    assert importer._HWID_RE.fullmatch(regen["hwid"])
    assert regen["hwid"] != cfg1["hwid"]


def test_hwid_migrates_once_from_decky_user_home_and_rejects_unsafe_files(
    monkeypatch, tmp_path
):
    from pathlib import Path

    # Simulate plugin running as root (Path.home() -> /root) while Deck user's
    # workaround file lives under DECKY_USER_HOME/.config/xray-decky/hwid (#53).
    root_home = tmp_path / "root"
    root_home.mkdir()
    deck_home = tmp_path / "deck"
    hwid_file = deck_home / ".config" / "xray-decky" / "hwid"
    hwid_file.parent.mkdir(parents=True)
    legacy_id = "0123456789abcdef0123456789abcdef"
    hwid_file.write_text(f"{legacy_id}\n", encoding="utf-8")

    monkeypatch.setenv("DECKY_USER_HOME", str(deck_home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: root_home))

    settings = _FakeSettings()
    cfg = importer.ensure_hwid_settings(settings)
    assert cfg == {"enabled": True, "hwid": legacy_id}

    # Regenerate MUST NOT re-import the legacy file on subsequent reads.
    regen = importer.regenerate_hwid(settings)
    assert regen["hwid"] != legacy_id
    assert importer.ensure_hwid_settings(settings)["hwid"] == regen["hwid"]

    # Symlink must be rejected!
    sym_home = tmp_path / "sym-deck"
    sym_file = sym_home / ".config" / "xray-decky" / "hwid"
    sym_file.parent.mkdir(parents=True)
    sym_file.symlink_to(hwid_file)
    monkeypatch.setenv("DECKY_USER_HOME", str(sym_home))
    cfg_sym = importer.ensure_hwid_settings(_FakeSettings())
    assert cfg_sym["hwid"] != legacy_id

    # Oversized (> 64 bytes) or malformed file must be rejected!
    big_home = tmp_path / "big-deck"
    big_file = big_home / ".config" / "xray-decky" / "hwid"
    big_file.parent.mkdir(parents=True)
    big_file.write_text(legacy_id + (" " * 40), encoding="utf-8")
    monkeypatch.setenv("DECKY_USER_HOME", str(big_home))
    cfg_big = importer.ensure_hwid_settings(_FakeSettings())
    assert cfg_big["hwid"] != legacy_id

    bad_home = tmp_path / "bad-deck"
    bad_file = bad_home / ".config" / "xray-decky" / "hwid"
    bad_file.parent.mkdir(parents=True)
    bad_file.write_text("NOT-A-VALID-HWID", encoding="utf-8")
    monkeypatch.setenv("DECKY_USER_HOME", str(bad_home))
    cfg_bad = importer.ensure_hwid_settings(_FakeSettings())
    assert importer._HWID_RE.fullmatch(cfg_bad["hwid"])


def test_hwid_migration_falls_back_to_decky_user_pwd_entry(monkeypatch, tmp_path):
    from pathlib import Path
    from types import SimpleNamespace
    import pwd

    deck_home = tmp_path / "deck-pwd"
    hwid_file = deck_home / ".config" / "xray-decky" / "hwid"
    hwid_file.parent.mkdir(parents=True)
    legacy_id = "fedcba9876543210fedcba9876543210"
    hwid_file.write_text(legacy_id, encoding="utf-8")

    monkeypatch.delenv("DECKY_USER_HOME", raising=False)
    monkeypatch.setenv("DECKY_USER", "deck")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "root"))
    monkeypatch.setattr(
        pwd, "getpwnam", lambda user: SimpleNamespace(pw_dir=str(deck_home))
    )

    cfg = importer.ensure_hwid_settings(_FakeSettings())
    assert cfg["hwid"] == legacy_id


def test_should_send_hwid_enforces_https_and_same_origin():
    hwid = "a" * 32
    https_origin = importer._url_origin("https://sub.example.com/path")
    http_origin = importer._url_origin("http://sub.example.com/path")

    # HTTPS same origin (including explicit :443) -> True
    assert importer._should_send_hwid("https://sub.example.com/next", https_origin, hwid) is True
    assert importer._should_send_hwid("https://sub.example.com:443/next", https_origin, hwid) is True
    # Plaintext HTTP initial -> False
    assert importer._should_send_hwid("http://sub.example.com/path", http_origin, hwid) is False
    # Cross-origin host -> False
    assert importer._should_send_hwid("https://other.example.net/next", https_origin, hwid) is False
    # Different port -> False
    assert importer._should_send_hwid("https://sub.example.com:8443/next", https_origin, hwid) is False
    # HTTPS -> HTTP downgrade -> False
    assert importer._should_send_hwid("http://sub.example.com/next", https_origin, hwid) is False
    # Invalid HWID -> False
    assert importer._should_send_hwid("https://sub.example.com/next", https_origin, "bad") is False


def test_aiohttp_manual_redirects_preserve_same_origin_hwid_and_strip_cross_origin_and_http():
    hwid = "0123456789abcdef0123456789abcdef"

    class _FakeResp:
        def __init__(self, status, headers=None, body=b""):
            self.status = status
            self.headers = headers or {}
            self.charset = "utf-8"
            self.content = _ChunkedStream([body] if body else [])

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    def _run_scenario(start_url: str, responses):
        seen_requests = []

        class _Session:
            def __init__(self, **_kw):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def get(self, url, headers=None, proxy=None, allow_redirects=True):
                seen_requests.append(
                    {
                        "url": url,
                        "headers": dict(headers or {}),
                        "allow_redirects": allow_redirects,
                    }
                )
                return responses.pop(0)

        with patch("aiohttp.ClientSession", _Session):
            res = _run(importer._fetch_via_aiohttp(start_url, 8.0, hwid=hwid))
        return seen_requests, res

    reqs, res = _run_scenario(
        "https://sub.example.com/a",
        [
            _FakeResp(302, {"Location": "/b"}),
            _FakeResp(302, {"Location": "https://cdn.other.com/c"}),
            _FakeResp(200, {}, LINK_A.encode()),
        ],
    )
    assert res.body == LINK_A
    assert all(r["allow_redirects"] is False for r in reqs)
    assert reqs[0]["headers"].get("x-hwid") == hwid
    assert reqs[1]["headers"].get("x-hwid") == hwid
    assert "x-hwid" not in reqs[2]["headers"]

    # 2) HTTPS -> HTTP downgrade strips x-hwid.
    reqs_down, res_down = _run_scenario(
        "https://sub.example.com/a",
        [
            _FakeResp(301, {"Location": "http://sub.example.com/plain"}),
            _FakeResp(200, {}, LINK_A.encode()),
        ],
    )
    assert res_down.body == LINK_A
    assert reqs_down[0]["headers"].get("x-hwid") == hwid
    assert "x-hwid" not in reqs_down[1]["headers"]

    # 3) Plain HTTP initial URL never sends x-hwid.
    reqs_http, res_http = _run_scenario(
        "http://sub.example.com/a",
        [_FakeResp(200, {}, LINK_A.encode())],
    )
    assert res_http.body == LINK_A
    assert "x-hwid" not in reqs_http[0]["headers"]


def test_curl_passes_hwid_via_stdin_only_and_strips_on_cross_origin_redirect(capsys):
    hwid = "abcdef0123456789abcdef0123456789"
    hop_records = []
    hop_outputs = [
        b"HTTP/1.1 302 Found\r\nLocation: /same\r\n\r\n",
        b"HTTP/1.1 302 Found\r\nLocation: https://other.example.net/final\r\n\r\n",
        b"HTTP/1.1 200 OK\r\n\r\n" + LINK_A.encode(),
    ]

    class _HopProc:
        def __init__(self, payload: bytes):
            self.returncode = None
            self.stdin = _FakeStdin()
            self.stdout = _ChunkedStream([payload])

        def kill(self):
            self.returncode = -9

        async def wait(self):
            if self.returncode is None:
                self.returncode = 0
            return self.returncode

    async def fake_exec(*args, **kwargs):
        proc = _HopProc(hop_outputs.pop(0))
        hop_records.append((list(args), proc))
        return proc

    with patch("shutil.which", lambda _n: "/usr/bin/curl"):
        with patch("asyncio.create_subprocess_exec", fake_exec):
            res = _run(
                importer._fetch_via_curl("https://sub.example.com/start", 8.0, hwid=hwid)
            )

    assert res.body == LINK_A
    assert len(hop_records) == 3
    # HWID must NEVER appear in argv or stdout/stderr logs!
    for argv, _ in hop_records:
        assert all(hwid not in a for a in argv)
        assert "-L" not in argv
    captured = capsys.readouterr()
    assert hwid not in captured.out and hwid not in captured.err

    # Hop 1 & 2 (same HTTPS origin) include stdin header; Hop 3 (cross-origin) omits it!
    assert f'header = "x-hwid: {hwid}"\n'.encode() in bytes(hop_records[0][1].stdin.buf)
    assert f'header = "x-hwid: {hwid}"\n'.encode() in bytes(hop_records[1][1].stdin.buf)
    assert b"x-hwid" not in bytes(hop_records[2][1].stdin.buf)


def test_fetch_and_import_respect_allow_interface_bypass_false_and_pass_active_hwid(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("DECKY_USER_HOME", str(tmp_path / "no-legacy"))

    # 1) fetch_subscription skips unmarked curl --interface when allow_interface_bypass=False
    curl_interfaces = []
    aio_calls = []

    async def fake_aio(_url, _timeout, proxy=None, hwid=None):
        aio_calls.append((proxy, hwid))
        if proxy is None:
            raise OSError("direct failed")
        return importer.SubscriptionResponse(LINK_A, None)

    async def fake_curl(_url, _timeout, interface=None, hwid=None):
        curl_interfaces.append(interface)
        return importer.SubscriptionResponse(None, None)

    with _bypass_via("wlan0"):
        with patch.object(importer, "_fetch_via_aiohttp", fake_aio):
            with patch.object(importer, "_fetch_via_curl", fake_curl):
                res = _run(
                    importer.fetch_subscription(
                        "https://sub.example.com/s",
                        hwid="a" * 32,
                        allow_interface_bypass=False,
                    )
                )
    assert res.body == LINK_A
    assert curl_interfaces == []
    assert aio_calls == [(None, "a" * 32), (importer._LOCAL_HTTP_PROXY, "a" * 32)]

    # 2) import_link forwards active HWID & allow_interface_bypass from store.settings
    store = _store()
    captured = []
    with _patched_fetch(LINK_A, captured=captured):
        res_imp = _run(
            importer.import_link(
                store, "https://sub.example.com/s", allow_interface_bypass=False
            )
        )
    assert res_imp["success"] is True
    assert captured[0]["hwid"] == importer.get_active_hwid(store.settings)
    assert captured[0]["allow_interface_bypass"] is False


