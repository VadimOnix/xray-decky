"""
Import HTTP server for proxy share-link import via web form.

Serves GET /import (HTML form), GET /import/static/* (CSS/JS),
POST /import (validate and store the share link).
Contract: specs/002-vless-import-qr/contracts/import-http-api.md
"""

import json
import secrets
from pathlib import Path
from typing import Awaitable, Callable, Optional

from aiohttp import web

from .admin_api import (
    RateLimiter,
    check_pre_auth_request,
    ensure_admin_token,
    ensure_import_token,
    rotate_import_token,
    security_headers_middleware,
)
from .importer import import_link
from .profile_store import ProfileStore

# Match importer._MAX_BODY_BYTES so oversized POST payloads fail fast with 413.
CLIENT_MAX_SIZE = 2 * 1024 * 1024


def create_import_app(
    settings,
    static_dir: Path,
    on_vless_saved: Optional[Callable[[], Awaitable[None]]] = None,
    get_import_token: Optional[Callable[[], str]] = None,
    rate_limiter: Optional[RateLimiter] = None,
    is_kill_switch_armed: Optional[Callable[[], bool]] = None,
) -> web.Application:
    """Create aiohttp app for import page. static_dir: path to backend/static."""
    app = web.Application(
        client_max_size=CLIENT_MAX_SIZE,
        middlewares=[security_headers_middleware],
    )
    token_getter = (
        get_import_token
        if get_import_token is not None
        else (lambda: ensure_import_token(settings))
    )
    limiter = rate_limiter if rate_limiter is not None else RateLimiter()

    async def get_import_page(_request: web.Request) -> web.StreamResponse:
        """GET /import — serve import page HTML."""
        html_path = static_dir / "import.html"
        if not html_path.is_file():
            return web.Response(status=404, text="import.html not found")
        return web.FileResponse(html_path, headers={"Content-Type": "text/html"})

    async def post_import(request: web.Request) -> web.Response:
        """
        POST /import — accept a JSON share link with X-Import-Token auth,
        validate, store in SettingsManager, and rotate the import token.
        """
        pre_auth_err = check_pre_auth_request(request, require_json=True)
        if pre_auth_err is not None:
            return pre_auth_err

        key = request.remote or "unknown"
        if limiter.is_blocked(key):
            return web.json_response(
                {"success": False, "error": "Too many attempts — try again shortly"},
                status=429,
                headers={"Retry-After": str(limiter.retry_after(key))},
            )

        presented = request.headers.get("X-Import-Token", "")
        expected = token_getter()
        if not (presented and expected and secrets.compare_digest(presented, expected)):
            limiter.record_failure(key)
            return web.json_response(
                {"success": False, "error": "Invalid or missing import token"},
                status=401,
            )
        limiter.record_success(key)

        try:
            body = await request.json()
        except web.HTTPException:
            raise
        except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
            return web.json_response(
                {"success": False, "error": "Invalid JSON body"},
                status=400,
            )

        if not isinstance(body, dict):
            return web.json_response(
                {"success": False, "error": "Expected JSON object"},
                status=400,
            )

        link = body.get("link") or body.get("vless")
        if not link or not isinstance(link, str):
            return web.json_response(
                {"success": False, "error": "Missing or invalid link"},
                status=400,
            )

        link = link.strip()
        if not link:
            return web.json_response(
                {"success": False, "error": "Empty link"},
                status=400,
            )

        try:
            store = ProfileStore(settings)
            first_import = not store.list_profiles()
            armed = bool(is_kill_switch_armed()) if is_kill_switch_armed else False
            result = await import_link(
                store, link, allow_interface_bypass=not armed
            )
            if not result.get("success", False):
                return web.json_response(
                    {
                        "success": False,
                        "error": result.get("error") or "Invalid share link format",
                    },
                    status=400,
                )

            # Rotate immediately on success so the just-used setup QR cannot be
            # replayed to overwrite traffic or harvest adminUrl after a reset.
            rotate_import_token(settings)

            if on_vless_saved is not None:
                await on_vless_saved()

            payload = {"success": True, "message": "Saved"}
            if first_import:
                # Bootstrap pairing: the very first import happens on a fresh
                # install (typically the QR flow from a phone), so hand the
                # browser the admin panel URL with a #token= fragment.
                payload["adminUrl"] = f"/admin#token={ensure_admin_token(settings)}"
            return web.json_response(payload, status=200)
        except web.HTTPException:
            raise
        except Exception as e:
            return web.json_response(
                {"success": False, "error": str(e)},
                status=500,
            )

    app.router.add_get("/import", get_import_page)
    app.router.add_post("/import", post_import)
    app.router.add_routes([web.static("/import/static", str(static_dir))])

    return app
