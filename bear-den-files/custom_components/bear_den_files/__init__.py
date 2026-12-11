"""Bear Den Cloud: a sidebar page to browse, upload (drag and drop), download, rename and delete files on the
bear_den_cloud share (/mnt/usb1/bear_den_cloud on the 8gigapi).

HA's container can't see the share, so the file work is done by the bear-den-files service on the Pi
(~/bear-den-files, 127.0.0.1:8773, shared token). This integration adds the page and forwards its calls there,
after HA's own login check: HA admins only. Delete moves to .bear-den-trash/<date>/ on the share.

configuration (packages/bear_den_files.yaml):
  bear_den_files:
    url: http://127.0.0.1:8773
    token: !secret bear_den_files_token
"""
from __future__ import annotations

import logging
from http import HTTPStatus
from pathlib import Path

import aiohttp
import voluptuous as vol
from aiohttp import web

from homeassistant.components import panel_custom
from homeassistant.components.http import HomeAssistantView, StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

_LOGGER = logging.getLogger(__name__)
DOMAIN = "bear_den_files"
STATIC = "/bear_den_files_static"
VERSION = "1.0.0"

CONFIG_SCHEMA = vol.Schema(
    {DOMAIN: vol.Schema({vol.Required("url"): cv.url, vol.Required("token"): cv.string})},
    extra=vol.ALLOW_EXTRA,
)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    conf = config.get(DOMAIN)
    if not conf:
        return True
    backend = conf["url"].rstrip("/")
    token = conf["token"]
    for view in (ListView, FileView, ActionView):
        hass.http.register_view(view(backend, token))
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STATIC, str(Path(__file__).parent / "www"), cache_headers=False)]
    )
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path="bear-den-cloud",
        webcomponent_name="bear-den-files-panel",
        sidebar_title="Bear Den Cloud",
        sidebar_icon="mdi:folder-network",
        module_url=f"{STATIC}/panel.js?v={VERSION}",
        require_admin=True,
    )
    return True


class _Base(HomeAssistantView):
    requires_auth = True

    def __init__(self, backend: str, token: str) -> None:
        self.backend = backend
        self.token = token

    def check(self, request: web.Request) -> web.Response | None:
        user = request.get("hass_user")
        if user is None or not user.is_admin:
            return self.json_message("admins only", HTTPStatus.FORBIDDEN)
        return None

    def params(self, request: web.Request, *names: str) -> dict[str, str]:
        return {n: request.query[n] for n in names if n in request.query}

    async def relay_json(self, resp: aiohttp.ClientResponse) -> web.Response:
        try:
            body = await resp.json(content_type=None)
        except ValueError:
            body = {"error": f"file service answered {resp.status}"}
        return self.json(body, resp.status)


class ListView(_Base):
    url = "/api/bear_den_files/list"
    name = "api:bear_den_files:list"

    async def get(self, request: web.Request) -> web.Response:
        if bad := self.check(request):
            return bad
        session = async_get_clientsession(request.app["hass"])
        try:
            async with session.get(f"{self.backend}/list", params=self.params(request, "path"),
                                   headers={"X-Token": self.token}, timeout=aiohttp.ClientTimeout(total=30)) as r:
                return await self.relay_json(r)
        except aiohttp.ClientError as e:
            return self.json_message(f"file service unreachable: {e}", HTTPStatus.BAD_GATEWAY)


class FileView(_Base):
    """GET streams a file down (signed path works, for plain links); PUT streams one up."""
    url = "/api/bear_den_files/file"
    name = "api:bear_den_files:file"

    async def get(self, request: web.Request) -> web.StreamResponse:
        if bad := self.check(request):
            return bad
        session = async_get_clientsession(request.app["hass"])
        try:
            r = await session.get(f"{self.backend}/file", params=self.params(request, "path"),
                                  headers={"X-Token": self.token},
                                  timeout=aiohttp.ClientTimeout(total=None, sock_read=120))
        except aiohttp.ClientError as e:
            return self.json_message(f"file service unreachable: {e}", HTTPStatus.BAD_GATEWAY)
        async with r:
            if r.status != 200:
                return await self.relay_json(r)
            out = web.StreamResponse(headers={
                "Content-Type": "application/octet-stream",
                "Content-Disposition": r.headers.get("Content-Disposition", "attachment"),
                "Cache-Control": "no-store",
            })
            if r.content_length is not None:
                out.content_length = r.content_length
            await out.prepare(request)
            async for chunk in r.content.iter_chunked(1 << 20):
                await out.write(chunk)
            await out.write_eof()
            return out

    async def put(self, request: web.Request) -> web.Response:
        if bad := self.check(request):
            return bad
        session = async_get_clientsession(request.app["hass"])
        headers = {"X-Token": self.token, "Content-Type": "application/octet-stream"}
        if request.content_length is not None:
            headers["Content-Length"] = str(request.content_length)

        async def body():
            async for chunk in request.content.iter_chunked(1 << 20):
                yield chunk

        try:
            async with session.put(f"{self.backend}/file", params=self.params(request, "path", "overwrite"),
                                   data=body(), headers=headers,
                                   timeout=aiohttp.ClientTimeout(total=None, sock_read=300)) as r:
                return await self.relay_json(r)
        except aiohttp.ClientError as e:
            return self.json_message(f"upload failed: {e}", HTTPStatus.BAD_GATEWAY)


class ActionView(_Base):
    url = "/api/bear_den_files/{action:(mkdir|delete|rename)}"
    name = "api:bear_den_files:action"

    async def post(self, request: web.Request, action: str) -> web.Response:
        if bad := self.check(request):
            return bad
        session = async_get_clientsession(request.app["hass"])
        try:
            async with session.post(f"{self.backend}/{action}", params=self.params(request, "path", "to"),
                                    headers={"X-Token": self.token}, timeout=aiohttp.ClientTimeout(total=60)) as r:
                return await self.relay_json(r)
        except aiohttp.ClientError as e:
            return self.json_message(f"file service unreachable: {e}", HTTPStatus.BAD_GATEWAY)
