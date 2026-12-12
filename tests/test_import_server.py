"""Tests for backend.src.import_server (web import endpoint)."""

import asyncio
from pathlib import Path

from aiohttp.test_utils import TestClient, TestServer

from backend.src.admin_api import (
    RateLimiter,
    ensure_admin_token,
    ensure_import_token,
    register_admin_routes,
    rotate_import_token,
)
from backend.src.import_server import create_import_app

UUID = "a5a075d3-b3d5-4a03-b2e0-8a1f04b1cf75"
LINK = f"vless://{UUID}@a.example.com:443?security=tls"
LINK_2 = "trojan://pw@b.example.com:443"
STATIC_DIR = Path(__file__).resolve().parent.parent / "defaults" / "static"


class _FakeSettings:
    def __init__(self):
        self.data = {}
        self.commits = 0

    def getSetting(self, key, default=None):
        return self.data.get(key, default)

    def setSetting(self, key, value):
        self.data[key] = value

    def commit(self):
        self.commits += 1


def _post_import(settings, link, *, token=None, headers=None, raw_data=None):
    async def run():
        app = create_import_app(settings, STATIC_DIR)
        async with TestClient(TestServer(app)) as client:
            req_headers = dict(headers or {})
            if token is not None:
                req_headers["X-Import-Token"] = token
            elif "X-Import-Token" not in req_headers:
                req_headers["X-Import-Token"] = ensure_import_token(settings)
            if raw_data is not None:
                resp = await client.post("/import", data=raw_data, headers=req_headers)
            else:
                resp = await client.post(
                    "/import", json={"link": link}, headers=req_headers
                )
            return resp.status, await resp.json(), dict(resp.headers)

    return asyncio.run(run())


def test_first_import_returns_admin_url_fragment_and_rotates_token():
    settings = _FakeSettings()
    first_token = ensure_import_token(settings)
    assert first_token != ensure_admin_token(settings)

    status, data, headers = _post_import(settings, LINK, token=first_token)
    assert status == 200
    assert data["success"] is True
    # Bootstrap pairing uses fragment (#token=), never query string (?token=).
    assert data["adminUrl"] == f"/admin#token={ensure_admin_token(settings)}"
    assert headers.get("Cache-Control") == "no-store"

    # Successful import must immediately rotate importToken so the old QR
    # URL cannot be replayed.
    rotated_token = ensure_import_token(settings)
    assert rotated_token != first_token

    replay_status, replay_data, _ = _post_import(settings, LINK_2, token=first_token)
    assert replay_status == 401
    assert replay_data["success"] is False


def test_second_import_with_rotated_token_omits_admin_url():
    settings = _FakeSettings()
    status1, data1, _ = _post_import(settings, LINK)
    assert status1 == 200
    assert "adminUrl" in data1

    # Second import with the newly rotated token succeeds without adminUrl.
    status2, data2, _ = _post_import(settings, LINK_2)
    assert status2 == 200
    assert data2["success"] is True
    assert "adminUrl" not in data2


def test_rotate_import_token_invalidates_previous_token_dynamically():
    settings = _FakeSettings()
    old_token = ensure_import_token(settings)

    async def scenario():
        app = create_import_app(settings, STATIC_DIR)
        async with TestClient(TestServer(app)) as client:
            new_token = rotate_import_token(settings)
            assert new_token != old_token

            # App must read the live token dynamically, not freeze at startup.
            resp_old = await client.post(
                "/import", json={"link": LINK}, headers={"X-Import-Token": old_token}
            )
            assert resp_old.status == 401

            resp_new = await client.post(
                "/import", json={"link": LINK}, headers={"X-Import-Token": new_token}
            )
            assert resp_new.status == 200

    asyncio.run(scenario())


def test_invalid_link_gets_400_and_preserves_import_token():
    settings = _FakeSettings()
    token_before = ensure_import_token(settings)
    status, data, _ = _post_import(settings, "not-a-link", token=token_before)
    assert status == 400
    assert data["success"] is False
    assert "adminUrl" not in data
    # Failed validation must not rotate the token (user can fix typo & retry).
    assert ensure_import_token(settings) == token_before


def test_import_rejects_missing_wrong_and_admin_tokens():
    settings = _FakeSettings()
    admin_token = ensure_admin_token(settings)
    import_token = ensure_import_token(settings)

    async def scenario():
        app = create_import_app(settings, STATIC_DIR)
        register_admin_routes(
            app,
            settings=settings,
            static_dir=STATIC_DIR,
            handlers={
                "get_connection_status": _async_return({"status": "disconnected"}),
                "get_vless_config": _async_return({"config": None}),
            },
            token=admin_token,
        )
        async with TestClient(TestServer(app)) as client:
            # Missing token
            resp = await client.post("/import", json={"link": LINK})
            assert resp.status == 401
            # Wrong token
            resp = await client.post(
                "/import", json={"link": LINK}, headers={"X-Import-Token": "wrong"}
            )
            assert resp.status == 401
            # Admin token cannot be used on POST /import
            resp = await client.post(
                "/import",
                json={"link": LINK},
                headers={"X-Import-Token": admin_token},
            )
            assert resp.status == 401
            # Import token cannot be used on /api/v1/*
            resp = await client.get(
                "/api/v1/status", headers={"X-Admin-Token": import_token}
            )
            assert resp.status == 401

    asyncio.run(scenario())


def test_import_pre_auth_csrf_and_content_type_do_not_burn_rate_limit():
    settings = _FakeSettings()
    token = ensure_import_token(settings)
    limiter = RateLimiter(max_failures=2, window=60, block=60)

    async def scenario():
        app = create_import_app(settings, STATIC_DIR, rate_limiter=limiter)
        async with TestClient(TestServer(app)) as client:
            # Cross-site probes return 403 and must NOT count toward lockout.
            for _ in range(5):
                resp = await client.post(
                    "/import",
                    json={"link": LINK},
                    headers={"Sec-Fetch-Site": "cross-site"},
                )
                assert resp.status == 403

            # Form-encoded / non-JSON probes return 415 and must NOT count.
            for _ in range(5):
                resp = await client.post("/import", data={"link": LINK})
                assert resp.status == 415

            # Missing Content-Type returns 415 without counting.
            resp = await client.post("/import", data=b'{"link":"x"}')
            assert resp.status == 415

            # Legitimate client with valid token is NOT locked out.
            resp = await client.post(
                "/import", json={"link": LINK}, headers={"X-Import-Token": token}
            )
            assert resp.status == 200

    asyncio.run(scenario())


def test_import_and_admin_share_rate_limiter():
    settings = _FakeSettings()
    admin_token = ensure_admin_token(settings)
    import_token = ensure_import_token(settings)
    limiter = RateLimiter(max_failures=2, window=60, block=60)

    async def scenario():
        app = create_import_app(settings, STATIC_DIR, rate_limiter=limiter)
        register_admin_routes(
            app,
            settings=settings,
            static_dir=STATIC_DIR,
            handlers={
                "get_connection_status": _async_return({"status": "disconnected"}),
                "get_vless_config": _async_return({"config": None}),
            },
            token=admin_token,
            rate_limiter=limiter,
        )
        async with TestClient(TestServer(app)) as client:
            # 2 failed attempts on /import lock out both /import and /api/v1/*
            for _ in range(2):
                resp = await client.post(
                    "/import",
                    json={"link": LINK},
                    headers={"X-Import-Token": "wrong"},
                )
                assert resp.status == 401

            resp_imp = await client.post(
                "/import",
                json={"link": LINK},
                headers={"X-Import-Token": import_token},
            )
            assert resp_imp.status == 429
            assert int(resp_imp.headers.get("Retry-After", "0")) >= 1

            resp_adm = await client.get(
                "/api/v1/status", headers={"X-Admin-Token": admin_token}
            )
            assert resp_adm.status == 429

    asyncio.run(scenario())


def test_import_non_dict_json_returns_400_and_oversized_returns_413():
    settings = _FakeSettings()
    token = ensure_import_token(settings)

    async def scenario():
        app = create_import_app(settings, STATIC_DIR)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/import",
                json=["not", "a", "dict"],
                headers={"X-Import-Token": token},
            )
            assert resp.status == 400
            data = await resp.json()
            assert data["success"] is False

            # Exceeds 2 MiB client_max_size -> 413 with security headers intact.
            huge = b'{"link":"' + (b"a" * (2 * 1024 * 1024 + 1024)) + b'"}'
            resp_big = await client.post(
                "/import",
                data=huge,
                headers={
                    "Content-Type": "application/json",
                    "X-Import-Token": token,
                },
            )
            assert resp_big.status == 413
            assert resp_big.headers.get("X-Frame-Options") == "DENY"
            assert resp_big.headers.get("X-Content-Type-Options") == "nosniff"
            assert resp_big.headers.get("Cache-Control") == "no-store"

    asyncio.run(scenario())


def test_import_security_headers_and_cache_control():
    settings = _FakeSettings()

    async def scenario():
        app = create_import_app(settings, STATIC_DIR)
        async with TestClient(TestServer(app)) as client:
            page = await client.get("/import")
            assert page.status == 200
            csp = page.headers.get("Content-Security-Policy", "")
            assert "default-src 'none'" in csp
            assert "script-src 'self'" in csp
            assert "manifest-src 'self'" in csp
            assert "frame-ancestors 'none'" in csp
            assert page.headers.get("X-Frame-Options") == "DENY"
            assert page.headers.get("X-Content-Type-Options") == "nosniff"
            assert page.headers.get("Referrer-Policy") == "no-referrer"
            assert page.headers.get("Cache-Control") == "no-store"

            css = await client.get("/import/static/import.css")
            assert css.status == 200
            assert css.headers.get("X-Frame-Options") == "DENY"
            assert css.headers.get("X-Content-Type-Options") == "nosniff"
            assert css.headers.get("Cache-Control") != "no-store"

    asyncio.run(scenario())


def _async_return(value):
    async def _fn(*_args):
        return value

    return _fn


def test_import_server_disables_interface_bypass_when_kill_switch_armed(monkeypatch):
    from backend.src import import_server

    settings = _FakeSettings()
    captured = {}

    async def fake_import_link(store, link, *, allow_interface_bypass=True):
        captured["allow_interface_bypass"] = allow_interface_bypass
        return {"success": True, "error": None, "config": {}, "profileCount": 1}

    monkeypatch.setattr(import_server, "import_link", fake_import_link)

    async def scenario():
        app = create_import_app(
            settings, STATIC_DIR, is_kill_switch_armed=lambda: True
        )
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/import",
                json={"link": LINK},
                headers={"X-Import-Token": ensure_import_token(settings)},
            )
            assert resp.status == 200
        assert captured["allow_interface_bypass"] is False

    asyncio.run(scenario())

