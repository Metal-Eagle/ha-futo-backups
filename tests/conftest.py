"""A stand-in for FUTO: its web API in Python, and a real restic server for the storage.

Needs `restic` and `rest-server` on PATH.
"""

import asyncio
import shutil
import socket
import sys
from pathlib import Path

from aiohttp import web
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


class FakeFuto:
    def __init__(self, port):
        self.port, self.repos, self.status, self.poll = port, [], 200, []
        self.tokens, self.sessions = {}, set()
        self.reports, self.report_status = [], 204

    async def handle(self, request):
        if self.status != 200:
            return web.json_response({"message": "no"}, status=self.status)
        path, body = request.path, await request.json() if request.can_read_body else {}
        if path == "/auth/oidc/device/authorize":
            return web.json_response({
                "deviceCode": "dev", "userCode": "ABCD-EFGH", "verificationUri": "https://futo/device",
                "verificationUriComplete": "https://futo/device?user_code=ABCD-EFGH", "expiresIn": 5, "interval": 0.05,
            }, status=201)
        if path == "/auth/oidc/device/token":
            status = self.poll.pop(0) if self.poll else "SUCCESS"
            if status == "SUCCESS":
                self.sessions.add("sess1")
                return web.json_response({"status": status, "accessToken": "sess1", "userId": "u"})
            return web.json_response({"status": status, "reason": "ACCESS_DENIED"})
        session = request.cookies.get("yucca-access-token")
        bearer = request.headers.get("Authorization", "").removeprefix("Bearer ")
        if session not in self.sessions and bearer not in self.tokens.values():
            return web.json_response({}, status=401)
        if path == "/auth/logout":
            self.sessions.discard(session)
            return web.Response(status=302, headers={"Location": "https://accounts.futo.cloud/logout"})
        if path.startswith("/api-tokens"):
            if not session:
                return web.json_response({}, status=403)
            if request.method == "DELETE":
                del self.tokens[path.split("/")[-1]]
                return web.Response(status=204)
            assert body == {"name": "Home Assistant", "scopes": ["repositories:write", "metrics:write"], "expiresAt": None}
            self.made = getattr(self, "made", 0) + 1
            self.tokens[f"id{self.made}"] = f"fbt_{self.made}"
            return web.json_response({"token": {"id": f"id{self.made}"}, "secret": f"fbt_{self.made}"}, status=201)
        if path.startswith("/metrics/submit/"):
            _, _, _, repo, _, step = path.split("/")
            self.reports.append((repo, step, body.get("status")))
            assert step == "start" or type(body["durationMs"]) is int
            return web.Response(status=self.report_status)
        if request.method == "GET":
            return web.json_response({"repositories": self.repos})
        if request.path.endswith("/restic"):
            repo = request.path.split("/")[-2]
            url = f"rest:http://restic:secretjwt@127.0.0.1:{self.port}/{repo}"
            return web.json_response({"url": url}, status=201)
        repo = {"id": f"repo{len(self.repos)}-0000", "name": body["name"], "metrics": {"sizeBytes": 0}, "schedule": None}
        self.repos.append(repo)
        return web.json_response({"repository": repo}, status=201)


@pytest.fixture
async def futo(enable_custom_integrations, tmp_path, monkeypatch, socket_enabled):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = await asyncio.create_subprocess_exec(
        shutil.which("rest-server"), "--no-auth", "--path", str(tmp_path / "store"),
        "--listen", f"127.0.0.1:{port}",
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    fake = FakeFuto(port)
    fake.store = tmp_path / "store"
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", fake.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    api = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    monkeypatch.setattr("custom_components.futo_backup.api.API_URL", api)

    async def binary(hass):
        return shutil.which("restic")

    monkeypatch.setattr("custom_components.futo_backup.async_get_restic", binary)
    for _ in range(50):
        try:
            _, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.close()
            break
        except OSError:
            await asyncio.sleep(0.05)
    yield fake
    await runner.cleanup()
    server.kill()
    await server.wait()
