"""Tests for backend.src.admin_api (token auth + REST endpoints)."""

import asyncio
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from backend.src.admin_api import (
    RateLimiter,
    admin_bind_host,
    config_summary,
    ensure_admin_token,
    ensure_import_token,
    lan_access_enabled,
    register_admin_routes,
    rotate_import_token,
    save_lan_access,
)


TOKEN = "test-token-123"


class _Clock:
    """Manually-advanced clock for deterministic RateLimiter tests."""

    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t

    def advance(self, dt: float) -> None:
        self.t += dt


class _FakeSettings:
    def __init__(self, initial=None):
        self.data = dict(initial or {})
        self.commits = 0

    def getSetting(self, key, default=None):
        return self.data.get(key, default)

    def setSetting(self, key, value):
        self.data[key] = value

    def commit(self):
        self.commits += 1


def _make_handlers(overrides=None):
    calls = []

    def handler(name, result):
        async def _h(*args):
            calls.append((name, args))
            return dict(result)

        return _h

    handlers = {
        "get_connection_status": handler("status", {"status": "disconnected"}),
        "toggle_connection": handler("toggle_connection", {"success": True}),
        "get_vless_config": handler("get_config", {"config": None}),
        "import_config": handler("import", {"success": True}),
        "toggle_tun_mode": handler("tun", {"success": True}),
        "toggle_kill_switch": handler("killswitch", {"success": True}),
        "deactivate_kill_switch": handler("deactivate", {"success": True}),
        "get_profiles": handler(
            "get_profiles",
            {
                "success": True,
                "activeId": "p1",
                "profiles": [
                    {
                        "id": "p1",
                        "protocol": "trojan",
                        "address": "example.com",
                        "port": 443,
                        "password": "secret",
                        "latencyMs": 42,
                    }
                ],
            },
        ),
        "set_active_profile": handler("set_active_profile", {"success": True}),
        "remove_profile": handler("remove_profile", {"success": True}),
        "test_profiles_latency": handler(
            "test_profiles_latency", {"success": True, "results": {"p1": 42}}
        ),
        "refresh_subscription": handler(
            "refresh_subscription", {"success": True, "profileCount": 3}
        ),
        "rename_subscription": handler("rename_subscription", {"success": True}),
        "set_subscription_refresh_interval": handler(
            "set_subscription_refresh_interval",
            {"success": True, "refreshIntervalHours": 12},
        ),
        "get_traffic_stats": handler(
            "get_traffic_stats",
            {
                "success": True,
                "available": True,
                "uplink": 10,
                "downlink": 20,
                "uplinkSpeed": 1,
                "downlinkSpeed": 2,
            },
        ),
        "export_profiles": handler(
            "export_profiles",
            {
                "success": True,
                "count": 1,
                "links": [
                    {
                        "id": "p1",
                        "name": "example.com",
                        "protocol": "trojan",
                        "link": "trojan://secret@example.com:443?security=tls",
                    }
                ],
                "subscription": "dHJvamFuOi8v",
            },
        ),
        "check_updates": handler(
            "check_updates",
            {
                "success": True,
                "components": [
                    {
                        "name": "xray-decky",
                        "kind": "plugin",
                        "current": "1.0.1",
                        "latest": "v1.0.1",
                        "updateAvailable": False,
                    },
                    {
                        "name": "xray-core",
                        "kind": "core",
                        "current": "v26.3.27",
                        "latest": "v26.3.27",
                        "updateAvailable": False,
                    },
                ],
            },
        ),
    }
    handlers.update(overrides or {})
    return handlers, calls


def _run(coro):
    return asyncio.run(coro)


async def _client(settings=None, handlers=None, static_dir=None, rate_limiter=None):
    app = web.Application()
    register_admin_routes(
        app,
        settings=settings or _FakeSettings(),
        static_dir=static_dir or Path("/nonexistent"),
        handlers=handlers or _make_handlers()[0],
        token=TOKEN,
        rate_limiter=rate_limiter,
    )
    client = TestClient(TestServer(app))
    await client.start_server()
    return client


def test_ensure_admin_token_generates_and_persists():
    settings = _FakeSettings()
    token = ensure_admin_token(settings)
    assert token and len(token) >= 16
    assert settings.commits == 1
    # Second call returns the same token without regenerating.
    assert ensure_admin_token(settings) == token
    assert settings.commits == 1


def test_lan_access_defaults_on_and_binds_lan():
    settings = _FakeSettings()
    # Historical default: LAN allowed (QR pairing from a phone).
    assert lan_access_enabled(settings) is True
    assert admin_bind_host(settings) == "0.0.0.0"

    save_lan_access(settings, False)
    assert lan_access_enabled(settings) is False
    assert admin_bind_host(settings) == "127.0.0.1"

    save_lan_access(settings, True)
    assert admin_bind_host(settings) == "0.0.0.0"

    # The token in the same settings blob survives the toggling.
    settings2 = _FakeSettings()
    token = ensure_admin_token(settings2)
    save_lan_access(settings2, False)
    assert ensure_admin_token(settings2) == token
    assert lan_access_enabled(settings2) is False


def test_lan_access_malformed_settings_fall_back_to_default():
    assert lan_access_enabled(_FakeSettings({"adminPanel": "garbage"})) is True
    assert lan_access_enabled(_FakeSettings({"adminPanel": {"allowLan": "no"}})) is True
    assert admin_bind_host(_FakeSettings({"adminPanel": None})) == "0.0.0.0"
    # save_lan_access rebuilds a malformed blob instead of crashing.
    settings = _FakeSettings({"adminPanel": "garbage"})
    save_lan_access(settings, False)
    assert lan_access_enabled(settings) is False


def test_config_summary_redacts_credentials():
    summary = config_summary(
        {
            "protocol": "trojan",
            "password": "secret",
            "uuid": "abc",
            "address": "example.com",
            "port": 443,
            "network": "ws",
            "security": "tls",
            "sourceUrl": "trojan://secret@example.com:443",
            "transport": {"path": "/x"},
        }
    )
    assert summary == {
        "protocol": "trojan",
        "address": "example.com",
        "port": 443,
        "network": "ws",
        "security": "tls",
    }
    assert config_summary(None) is None


def test_status_requires_token():
    async def scenario():
        client = await _client()
        try:
            resp = await client.get("/api/v1/status")
            assert resp.status == 401
            resp = await client.get(
                "/api/v1/status", headers={"X-Admin-Token": "wrong"}
            )
            assert resp.status == 401
            resp = await client.get(
                "/api/v1/status", headers={"X-Admin-Token": TOKEN}
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["success"] is True
            assert data["connection"]["status"] == "disconnected"
        finally:
            await client.close()

    _run(scenario())


def test_status_rejects_query_token_and_reports_prefs_via_header():
    settings = _FakeSettings(
        {
            "tunMode": {"enabled": True, "hasPrivileges": False},
            "killSwitch": {"enabled": True, "isActive": True},
        }
    )

    async def scenario():
        client = await _client(settings=settings)
        try:
            # Query-string ?token= is no longer accepted on /api/v1/*.
            resp_qs = await client.get("/api/v1/status", params={"token": TOKEN})
            assert resp_qs.status == 401

            resp = await client.get(
                "/api/v1/status", headers={"X-Admin-Token": TOKEN}
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["tun"] == {"enabled": True, "hasPrivileges": False}
            assert data["killSwitch"] == {
                "enabled": True,
                "isActive": True,
                "armed": False,
            }
        finally:
            await client.close()

    _run(scenario())


def test_connection_toggle_calls_handler():
    handlers, calls = _make_handlers()

    async def scenario():
        client = await _client(handlers=handlers)
        try:
            resp = await client.post(
                "/api/v1/connection",
                json={"enable": True},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 200
            assert ("toggle_connection", (True,)) in calls

            # Invalid bodies rejected before reaching the handler.
            resp = await client.post(
                "/api/v1/connection",
                json={"enable": "yes"},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 400
            resp = await client.post(
                "/api/v1/connection",
                data=b"not json",
                headers={
                    "Content-Type": "application/json",
                    "X-Admin-Token": TOKEN,
                },
            )
            assert resp.status == 400
        finally:
            await client.close()

    _run(scenario())


def test_mutating_endpoints_require_token():
    handlers, calls = _make_handlers()

    async def scenario():
        client = await _client(handlers=handlers)
        try:
            for path, body in (
                ("/api/v1/connection", {"enable": True}),
                ("/api/v1/tun", {"enabled": True}),
                ("/api/v1/killswitch", {"enabled": True}),
                ("/api/v1/killswitch/deactivate", None),
                ("/api/v1/import", {"link": "vless://x"}),
            ):
                resp = await client.post(path, json=body)
                assert resp.status == 401, path
            assert calls == []
        finally:
            await client.close()

    _run(scenario())


def test_handler_failure_maps_to_error_status():
    async def failing(*_args):
        return {"success": False, "error": "boom"}

    handlers, _ = _make_handlers({"toggle_connection": failing})

    async def scenario():
        client = await _client(handlers=handlers)
        try:
            resp = await client.post(
                "/api/v1/connection",
                json={"enable": True},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 502
            data = await resp.json()
            assert data["error"] == "boom"
        finally:
            await client.close()

    _run(scenario())


def test_import_endpoint_validates_and_calls_handler():
    handlers, calls = _make_handlers()

    async def scenario():
        client = await _client(handlers=handlers)
        try:
            resp = await client.post(
                "/api/v1/import",
                json={"link": "  vless://x  "},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 200
            assert ("import", ("vless://x",)) in calls

            resp = await client.post(
                "/api/v1/import",
                json={"link": ""},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 400
        finally:
            await client.close()

    _run(scenario())


def test_profiles_endpoint_redacts_credentials():
    async def scenario():
        client = await _client()
        try:
            resp = await client.get(
                "/api/v1/profiles", headers={"X-Admin-Token": TOKEN}
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["activeId"] == "p1"
            profile = data["profiles"][0]
            assert profile["id"] == "p1"
            assert profile["latencyMs"] == 42
            assert "password" not in profile
        finally:
            await client.close()

    _run(scenario())


def test_profile_activate_remove_and_ping():
    handlers, calls = _make_handlers()

    async def scenario():
        client = await _client(handlers=handlers)
        try:
            resp = await client.post(
                "/api/v1/profiles/activate",
                json={"id": "p2"},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 200
            assert ("set_active_profile", ("p2",)) in calls

            resp = await client.post(
                "/api/v1/profiles/remove",
                json={"id": "p1"},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 200
            assert ("remove_profile", ("p1",)) in calls

            # Missing/invalid id rejected before the handler runs.
            resp = await client.post(
                "/api/v1/profiles/activate",
                json={"id": 5},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 400

            resp = await client.post(
                "/api/v1/profiles/ping", headers={"X-Admin-Token": TOKEN}
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["results"] == {"p1": 42}

            resp = await client.post(
                "/api/v1/subscription/refresh", headers={"X-Admin-Token": TOKEN}
            )
            assert resp.status == 200
            assert ("refresh_subscription", ()) in calls

            resp = await client.get(
                "/api/v1/stats", headers={"X-Admin-Token": TOKEN}
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["downlinkSpeed"] == 2
            resp = await client.get("/api/v1/stats")
            assert resp.status == 401

            # All profile endpoints require the token.
            for path in (
                "/api/v1/profiles/activate",
                "/api/v1/profiles/remove",
                "/api/v1/profiles/ping",
                "/api/v1/subscription/refresh",
            ):
                resp = await client.post(path, json={"id": "x"})
                assert resp.status == 401, path
            resp = await client.get("/api/v1/profiles")
            assert resp.status == 401
        finally:
            await client.close()

    _run(scenario())


def test_subscription_rename_endpoint():
    handlers, calls = _make_handlers()

    async def scenario():
        client = await _client(handlers=handlers)
        try:
            resp = await client.post(
                "/api/v1/subscription/rename",
                json={"name": "  Work VPN  "},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 200
            assert ("rename_subscription", ("Work VPN",)) in calls

            # Blank name rejected before the handler.
            resp = await client.post(
                "/api/v1/subscription/rename",
                json={"name": "   "},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 400

            # Token required.
            resp = await client.post(
                "/api/v1/subscription/rename", json={"name": "x"}
            )
            assert resp.status == 401
        finally:
            await client.close()

    _run(scenario())


def test_subscription_interval_endpoint():
    handlers, calls = _make_handlers()

    async def scenario():
        client = await _client(handlers=handlers)
        try:
            resp = await client.post(
                "/api/v1/subscription/interval",
                json={"hours": 12},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 200
            assert ("set_subscription_refresh_interval", (12,)) in calls

            # 0 disables — still a valid value.
            resp = await client.post(
                "/api/v1/subscription/interval",
                json={"hours": 0},
                headers={"X-Admin-Token": TOKEN},
            )
            assert resp.status == 200

            # Negative / non-int / bool rejected before the handler.
            for bad in (-1, "12", 1.5, True):
                resp = await client.post(
                    "/api/v1/subscription/interval",
                    json={"hours": bad},
                    headers={"X-Admin-Token": TOKEN},
                )
                assert resp.status == 400, bad

            # Token required.
            resp = await client.post(
                "/api/v1/subscription/interval", json={"hours": 6}
            )
            assert resp.status == 401
        finally:
            await client.close()

    _run(scenario())


def test_updates_endpoint():
    async def scenario():
        client = await _client()
        try:
            resp = await client.get("/api/v1/updates", headers={"X-Admin-Token": TOKEN})
            assert resp.status == 200
            data = await resp.json()
            assert data["components"][0]["name"] == "xray-decky"
            assert data["components"][0]["updateAvailable"] is False
            # Token required.
            resp = await client.get("/api/v1/updates")
            assert resp.status == 401
        finally:
            await client.close()

    _run(scenario())


def test_export_endpoint_returns_links_and_requires_token():
    async def scenario():
        client = await _client()
        try:
            resp = await client.get(
                "/api/v1/export", headers={"X-Admin-Token": TOKEN}
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["count"] == 1
            assert data["links"][0]["protocol"] == "trojan"
            # Export deliberately carries the full share link (the credential).
            assert data["links"][0]["link"].startswith("trojan://")
            assert data["subscription"]
            # Token required.
            resp = await client.get("/api/v1/export")
            assert resp.status == 401
        finally:
            await client.close()

    _run(scenario())


def test_rate_limiter_locks_out_and_expires():
    clock = _Clock()
    rl = RateLimiter(max_failures=3, window=60, block=30, clock=clock)
    key = "1.2.3.4"
    assert not rl.is_blocked(key)
    rl.record_failure(key)
    rl.record_failure(key)
    assert not rl.is_blocked(key)  # two failures, still under the limit
    rl.record_failure(key)  # third failure trips the lockout
    assert rl.is_blocked(key)
    assert rl.retry_after(key) >= 1
    clock.advance(30)  # cooldown elapses
    assert not rl.is_blocked(key)
    assert rl.retry_after(key) == 0


def test_rate_limiter_window_slides():
    clock = _Clock()
    rl = RateLimiter(max_failures=3, window=10, block=30, clock=clock)
    key = "k"
    rl.record_failure(key)
    clock.advance(4)
    rl.record_failure(key)
    clock.advance(8)  # the first failure is now older than the window
    rl.record_failure(key)  # only two failures fall inside the window
    assert not rl.is_blocked(key)


def test_rate_limiter_success_resets():
    clock = _Clock()
    rl = RateLimiter(max_failures=3, window=60, block=60, clock=clock)
    key = "k"
    rl.record_failure(key)
    rl.record_failure(key)
    rl.record_success(key)  # a valid token wipes the history
    rl.record_failure(key)
    rl.record_failure(key)
    assert not rl.is_blocked(key)


def test_rate_limiter_evicts_stale_clients_past_the_cap():
    clock = _Clock()
    rl = RateLimiter(max_failures=3, window=10, block=30, clock=clock, max_clients=4)
    # Each distinct source address that fails once is tracked forever otherwise:
    # nothing brings it back to hit the success or lockout-expiry paths.
    for i in range(4):
        rl.record_failure(f"10.0.0.{i}")
    clock.advance(11)  # every window above has now elapsed
    rl.record_failure("10.0.1.1")
    assert rl.tracked_clients() <= 4


def test_rate_limiter_eviction_never_forgives_a_blocked_client():
    clock = _Clock()
    rl = RateLimiter(max_failures=2, window=10, block=600, clock=clock, max_clients=2)
    rl.record_failure("attacker")
    rl.record_failure("attacker")
    assert rl.is_blocked("attacker")
    # Flooding with fresh keys must not evict the lockout — that would hand the
    # attacker a free reset.
    for i in range(50):
        rl.record_failure(f"noise-{i}")
    assert rl.is_blocked("attacker")
    assert rl.tracked_clients() <= 3


def test_rate_limiter_eviction_keeps_live_failure_streaks():
    clock = _Clock()
    rl = RateLimiter(max_failures=5, window=600, block=600, clock=clock, max_clients=2)
    rl.record_failure("victim")
    rl.record_failure("victim")
    for i in range(20):
        rl.record_failure(f"noise-{i}")
    # "victim" is inside its window, so its two failures still count: three more
    # must trip the lockout.
    rl.record_failure("victim")
    rl.record_failure("victim")
    assert not rl.is_blocked("victim")
    rl.record_failure("victim")
    assert rl.is_blocked("victim")


def test_auth_rate_limited_after_repeated_failures():
    rl = RateLimiter(max_failures=3, window=60, block=60)

    async def scenario():
        client = await _client(rate_limiter=rl)
        try:
            for _ in range(3):
                resp = await client.get(
                    "/api/v1/status", headers={"X-Admin-Token": "wrong"}
                )
                assert resp.status == 401
            # Locked out now — even the correct token is refused with 429.
            resp = await client.get(
                "/api/v1/status", headers={"X-Admin-Token": TOKEN}
            )
            assert resp.status == 429
            assert int(resp.headers.get("Retry-After", "0")) >= 1
        finally:
            await client.close()

    _run(scenario())


def test_auth_success_avoids_lockout():
    rl = RateLimiter(max_failures=3, window=60, block=60)

    async def scenario():
        client = await _client(rate_limiter=rl)
        try:
            # Interleaved successes keep the failure counter from saturating.
            for _ in range(5):
                bad = await client.get(
                    "/api/v1/status", headers={"X-Admin-Token": "wrong"}
                )
                assert bad.status == 401
                ok = await client.get(
                    "/api/v1/status", headers={"X-Admin-Token": TOKEN}
                )
                assert ok.status == 200
        finally:
            await client.close()

    _run(scenario())


def test_admin_page_served_without_token(tmp_path: Path):
    (tmp_path / "admin.html").write_text("<html>admin</html>")

    async def scenario():
        client = await _client(static_dir=tmp_path)
        try:
            resp = await client.get("/admin")
            assert resp.status == 200
            text = await resp.text()
            assert "admin" in text
        finally:
            await client.close()

    _run(scenario())


def test_ensure_and_rotate_import_token_distinct_and_malformed_safe():
    settings = _FakeSettings({"adminPanel": "corrupt"})
    admin_tok = ensure_admin_token(settings)
    imp_tok = ensure_import_token(settings)
    assert imp_tok and len(imp_tok) >= 16
    assert imp_tok != admin_tok
    # Idempotent on repeated calls.
    assert ensure_import_token(settings) == imp_tok

    rotated = rotate_import_token(settings)
    assert rotated != imp_tok
    assert rotated != admin_tok
    assert ensure_import_token(settings) == rotated
    # Admin token stayed untouched.
    assert ensure_admin_token(settings) == admin_tok


def test_pre_auth_csrf_and_non_json_do_not_burn_rate_limit():
    rl = RateLimiter(max_failures=2, window=60, block=60)

    async def scenario():
        client = await _client(rate_limiter=rl)
        try:
            # Cross-site GET and POST return 403 without penalizing the IP.
            for _ in range(5):
                r_get = await client.get(
                    "/api/v1/status",
                    headers={"Sec-Fetch-Site": "cross-site"},
                )
                assert r_get.status == 403
                r_post = await client.post(
                    "/api/v1/connection",
                    json={"enable": True},
                    headers={"Sec-Fetch-Site": "cross-site"},
                )
                assert r_post.status == 403

            # Non-JSON POST returns 415 without penalizing the IP.
            for _ in range(5):
                r_form = await client.post(
                    "/api/v1/connection", data={"enable": "true"}
                )
                assert r_form.status == 415

            # Valid client is still allowed immediately.
            ok = await client.get(
                "/api/v1/status", headers={"X-Admin-Token": TOKEN}
            )
            assert ok.status == 200
        finally:
            await client.close()

    _run(scenario())


def test_bodyless_posts_allow_empty_content_type_and_reject_form():
    handlers, _ = _make_handlers()

    async def scenario():
        client = await _client(handlers=handlers)
        try:
            for path in (
                "/api/v1/killswitch/deactivate",
                "/api/v1/profiles/ping",
                "/api/v1/subscription/refresh",
            ):
                # No body and no Content-Type -> allowed.
                ok = await client.post(path, headers={"X-Admin-Token": TOKEN})
                assert ok.status == 200, path

                # Explicit form Content-Type -> 415 (both with body and empty).
                bad = await client.post(
                    path,
                    data={"x": "1"},
                    headers={"X-Admin-Token": TOKEN},
                )
                assert bad.status == 415, path
                bad_empty = await client.post(
                    path,
                    headers={
                        "Content-Type": "application/x-www-form-urlencoded",
                        "X-Admin-Token": TOKEN,
                    },
                )
                assert bad_empty.status == 415, path
        finally:
            await client.close()

    _run(scenario())


def test_subscription_rename_rejects_over_128_chars():
    handlers, calls = _make_handlers()

    async def scenario():
        client = await _client(handlers=handlers)
        try:
            too_long = await client.post(
                "/api/v1/subscription/rename",
                json={"name": "X" * 129},
                headers={"X-Admin-Token": TOKEN},
            )
            assert too_long.status == 400
            assert calls == []

            exact = await client.post(
                "/api/v1/subscription/rename",
                json={"name": "X" * 128},
                headers={"X-Admin-Token": TOKEN},
            )
            assert exact.status == 200
            assert ("rename_subscription", ("X" * 128,)) in calls
        finally:
            await client.close()

    _run(scenario())


def test_admin_security_headers_and_cache_control(tmp_path: Path):
    (tmp_path / "admin.html").write_text("<html>admin</html>")

    async def scenario():
        client = await _client(static_dir=tmp_path)
        try:
            for path, headers in (
                ("/admin", {}),
                ("/api/v1/status", {"X-Admin-Token": TOKEN}),
                ("/api/v1/status", {}),  # 401
            ):
                resp = await client.get(path, headers=headers)
                csp = resp.headers.get("Content-Security-Policy", "")
                assert "frame-ancestors 'none'" in csp
                assert "script-src 'self'" in csp
                assert resp.headers.get("X-Frame-Options") == "DENY"
                assert resp.headers.get("X-Content-Type-Options") == "nosniff"
                assert resp.headers.get("Referrer-Policy") == "no-referrer"
                assert resp.headers.get("Cache-Control") == "no-store"

            # 404 HTTPException also carries security headers.
            not_found = await client.get("/no-such-route")
            assert not_found.status == 404
            assert not_found.headers.get("X-Frame-Options") == "DENY"
            assert not_found.headers.get("X-Content-Type-Options") == "nosniff"
        finally:
            await client.close()

    _run(scenario())


def test_status_exposes_hwid_and_kill_switch_armed_and_hwid_endpoints_validate_auth_csrf_and_body(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("DECKY_USER_HOME", str(tmp_path / "empty"))
    settings = _FakeSettings()
    handlers, calls = _make_handlers(
        {
            "get_kill_switch_status": _make_handlers()[0]["get_connection_status"],
        }
    )

    async def ks_status():
        return {"enabled": True, "isActive": False, "armed": True}

    handlers["get_kill_switch_status"] = ks_status

    async def scenario():
        client = await _client(settings=settings, handlers=handlers)
        try:
            # GET /api/v1/status exposes hwid and killSwitch.armed
            st = await client.get("/api/v1/status", headers={"X-Admin-Token": TOKEN})
            assert st.status == 200
            data = await st.json()
            assert data["killSwitch"] == {
                "enabled": True,
                "isActive": False,
                "armed": True,
            }
            assert data["hwid"]["enabled"] is True
            initial_hwid = data["hwid"]["hwid"]
            assert len(initial_hwid) == 32

            # POST /api/v1/hwid requires auth, JSON Content-Type, same-origin, and bool enabled
            unauth = await client.post("/api/v1/hwid", json={"enabled": False})
            assert unauth.status == 401
            csrf = await client.post(
                "/api/v1/hwid",
                json={"enabled": False},
                headers={"X-Admin-Token": TOKEN, "Sec-Fetch-Site": "cross-site"},
            )
            assert csrf.status == 403
            bad_ct = await client.post(
                "/api/v1/hwid",
                data={"enabled": "false"},
                headers={"X-Admin-Token": TOKEN},
            )
            assert bad_ct.status == 415
            bad_body = await client.post(
                "/api/v1/hwid",
                json={"enabled": "yes"},
                headers={"X-Admin-Token": TOKEN},
            )
            assert bad_body.status == 400

            toggled = await client.post(
                "/api/v1/hwid",
                json={"enabled": False},
                headers={"X-Admin-Token": TOKEN},
            )
            assert toggled.status == 200
            toggled_json = await toggled.json()
            assert toggled_json["success"] is True
            assert toggled_json["enabled"] is False
            assert toggled_json["hwid"] == initial_hwid

            # POST /api/v1/hwid/regenerate accepts empty body, rejects form Content-Type, rotates hwid
            bad_regen_ct = await client.post(
                "/api/v1/hwid/regenerate",
                data={"x": "1"},
                headers={"X-Admin-Token": TOKEN},
            )
            assert bad_regen_ct.status == 415

            regen = await client.post(
                "/api/v1/hwid/regenerate",
                headers={"X-Admin-Token": TOKEN},
            )
            assert regen.status == 200
            regen_json = await regen.json()
            assert regen_json["success"] is True
            assert len(regen_json["hwid"]) == 32
            assert regen_json["hwid"] != initial_hwid
        finally:
            await client.close()

    _run(scenario())


