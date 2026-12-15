from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
from typing import Any
import unittest
from urllib.parse import urlparse

from support import load_modules, stub_module


class _FakeTimeoutError(Exception):
    pass


class _FakeHTTPError(Exception):
    pass


class _FakeResponse:
    def __init__(self, status_code: int = 200, json_data: Any = None, content: bytes = b"", headers: dict[str, str] | None = None):
        self.status_code = status_code
        self._json_data = json_data
        self.headers = dict(headers or {})
        if json_data is not None and not content:
            self.content = json.dumps(json_data, ensure_ascii=False).encode("utf-8")
            self.headers.setdefault("content-type", "application/json")
        else:
            self.content = content

    def json(self) -> Any:
        if self._json_data is not None:
            return self._json_data
        return json.loads(self.content.decode("utf-8"))


class _FakeAsyncClient:
    def __init__(self, handler):
        self._handler = handler
        self.is_closed = False

    async def request(self, method: str, url: str, *, json=None, params=None, headers=None, timeout=None):
        _ = timeout
        parsed = urlparse(url)
        return self._handler(method, parsed.path, json, params or {}, headers or {})

    async def aclose(self) -> None:
        self.is_closed = True


def _httpx_stub():
    return stub_module(
        "httpx",
        AsyncClient=_FakeAsyncClient,
        TimeoutException=_FakeTimeoutError,
        HTTPError=_FakeHTTPError,
    )


class CGMClientAndSessionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        loaded = load_modules(
            [
                "CloudGameUID/utils/sender.py",
                "CloudGameUID/cloudgameuid_manager/schedules.py",
                "CloudGameUID/cloudgameuid_manager/bindings.py",
                "CloudGameUID/cloudgameuid_manager/client.py",
                "CloudGameUID/cloudgameuid_manager/pins.py",
                "CloudGameUID/cloudgameuid_manager/user_web.py",
                "CloudGameUID/cloudgameuid_manager/session.py",
            ],
            {"httpx": _httpx_stub()},
        )
        self.schedules_mod = loaded["CloudGameUID/cloudgameuid_manager/schedules.py"]
        self.bindings_mod = loaded["CloudGameUID/cloudgameuid_manager/bindings.py"]
        self.client_mod = loaded["CloudGameUID/cloudgameuid_manager/client.py"]
        self.user_web_mod = loaded["CloudGameUID/cloudgameuid_manager/user_web.py"]
        self.session_mod = loaded["CloudGameUID/cloudgameuid_manager/session.py"]

    async def test_client_auth_catalog_queue_and_qr_fallback(self) -> None:
        seen: list[tuple[str, str, str, dict]] = []

        def handler(method: str, path: str, body: Any, params: dict, headers: dict):
            _ = body
            seen.append((method, path, headers.get("Authorization", ""), dict(params)))
            if path == "/api/health":
                return _FakeResponse(200, {"success": True, "data": {"status": "ok", "version": "1.2.0"}})
            if path == "/api/manager/catalog":
                return _FakeResponse(200, {"success": True, "data": [{"spec": {"id": "okww"}, "installed": True}]})
            if path in ("/api/games/okef/api/cloudgame/login/qrcode/start", "/api/games/okef/api/cloudgame/login/qrcode/refresh"):
                return _FakeResponse(404, {"success": False, "message": "not found"})
            if path == "/api/games/okef/api/cloudgame/login/qrcode" and method == "GET":
                return _FakeResponse(200, {"success": True, "data": {"stage": "qr_ready", "refresh": params.get("refresh")}})
            if path == "/api/games/bgi/api/backend/logs":
                return _FakeResponse(200, {"success": True, "data": {"logs": [{"level": "INFO", "message": "bgi ok"}]}})
            if path == "/api/games/okww/api/cloudgame/start":
                return _FakeResponse(503, {"success": False, "code": "MAINTENANCE", "message": "停服维护"})
            return _FakeResponse(401, {"success": False, "message": "invalid token"})

        http_client = _FakeAsyncClient(handler)
        client = self.client_mod.CloudGameManagerClient(
            "http://127.0.0.1:15080",
            access_token="secret-tok",
            http_client=http_client,
        )
        health = await client.health()
        self.assertEqual(health["version"], "1.2.0")
        cat = await client.list_catalog()
        self.assertEqual(len(cat), 1)
        self.assertEqual(seen[1][2], "Bearer secret-tok")

        # QR start & refresh pass account_tag to POST backends (bgi/m7a) and fallback to GET for okef
        qr_bodies: list[tuple[str, Any]] = []
        orig_handler = handler

        def qr_handler(method: str, path: str, body: Any, params: dict, headers: dict):
            if path.startswith("/api/games/bgi/api/cloudgame/login/qrcode/"):
                qr_bodies.append((path, body))
                return _FakeResponse(200, {"success": True, "data": {"has_qrcode": True}})
            return orig_handler(method, path, body, params, headers)

        http_client._handler = qr_handler
        qr_bgi = await client.login_qrcode_start("bgi", account_tag="bgi_10001_main")
        self.assertTrue(qr_bgi["data"]["has_qrcode"])
        await client.login_qrcode_refresh("bgi", account_tag="bgi_10001_main")
        self.assertEqual(
            qr_bodies,
            [
                ("/api/games/bgi/api/cloudgame/login/qrcode/start", {"account_tag": "bgi_10001_main"}),
                ("/api/games/bgi/api/cloudgame/login/qrcode/refresh", {"account_tag": "bgi_10001_main"}),
            ],
        )

        # QR start & refresh fallback to GET /api/cloudgame/login/qrcode?refresh=false|true
        qr = await client.login_qrcode_start("okef", account_tag="okef_10001_main")
        self.assertEqual(qr["data"]["stage"], "qr_ready")
        self.assertEqual(qr["data"]["refresh"], "false")
        qr_ref = await client.login_qrcode_refresh("okef", account_tag="okef_10001_main")
        self.assertEqual(qr_ref["data"]["refresh"], "true")

        # BGI logs unwrap data["logs"]
        bgi_logs = await client.get_game_logs("bgi", limit=10)
        self.assertEqual(len(bgi_logs), 1)
        self.assertEqual(bgi_logs[0]["message"], "bgi ok")

        with self.assertRaises(self.client_mod.CGMMaintenanceError):
            await client.cloudgame_start("okww", account_tag="tag1")

        with self.assertRaises(self.client_mod.CGMAuthError):
            await client.check_auth()

        # Verify _SHARED_CGM_CLIENTS eviction closes evicted client
        closed_clients: list[str] = []

        class _TrackingClient:
            def __init__(self, timeout: float = 10.0) -> None:
                self.timeout = timeout
                self.is_closed = False

            async def aclose(self) -> None:
                self.is_closed = True
                closed_clients.append("closed")

        orig_cls = self.client_mod.httpx.AsyncClient
        self.client_mod.httpx.AsyncClient = _TrackingClient
        self.client_mod._SHARED_CGM_CLIENTS.clear()
        try:
            for idx in range(self.client_mod._MAX_SHARED_CLIENTS + 1):
                self.client_mod._get_shared_cgm_client(f"http://127.0.0.1:{16000 + idx}", 10.0)
            await asyncio.sleep(0.05)
            self.assertEqual(len(closed_clients), 1)
        finally:
            await self.client_mod.close_cgm_http_clients()
            self.client_mod.httpx.AsyncClient = orig_cls

    def test_exit_codes_distinguish_maintenance_20_from_login_required_21(self) -> None:
        is_login_req = self.session_mod._is_login_required_result
        # EXIT_MAINTENANCE = 20 must NOT invalidate session
        self.assertFalse(is_login_req({"error": "", "result": {"last_exit_code": 20, "last_result": "maintenance"}}))
        self.assertFalse(is_login_req({"error": "服务器维护中", "result": {"last_exit_code": 20}}))
        # EXIT_LOGIN_REQUIRED = 21 MUST invalidate session even without keyword text
        self.assertTrue(is_login_req({"error": "task failed", "result": {"last_exit_code": 21}}))
        self.assertTrue(is_login_req({"error": "", "result": {"last_result": "login_required"}}))
        # OK-NTE should not advertise broken wanmei or unsupported qrcode tab; m7a/okef/bgi support qrcode
        self.assertNotIn("wanmei", self.schedules_mod.DEFAULT_GAME_METADATA["oknte"]["login_modes"])
        self.assertNotIn("qrcode", self.schedules_mod.DEFAULT_GAME_METADATA["oknte"]["login_modes"])
        for qr_gid in ("m7a", "okef", "bgi"):
            self.assertIn("qrcode", self.schedules_mod.DEFAULT_GAME_METADATA[qr_gid]["login_modes"])

    async def test_group_login_direct_in_group_with_at_and_optional_confirm(self) -> None:
        task_state = {"status": "running"}
        completed_calls: list[dict] = []

        def handler(method: str, path: str, body: Any, params: dict, headers: dict):
            _ = params, headers
            if path == "/api/queue/tasks" and method == "POST":
                return _FakeResponse(
                    202,
                    {"success": True, "data": {"task": {"task_id": "t_login_1", "status": "running"}, "position": 1}},
                )
            if path == "/api/queue/tasks/t_login_1":
                return _FakeResponse(200, {"success": True, "data": {"task_id": "t_login_1", **task_state}})
            if path == "/api/queue/tasks/t_login_1/complete":
                completed_calls.append(dict(body or {}))
                task_state["status"] = "completed"
                return _FakeResponse(200, {"success": True, "data": {}})
            if path == "/api/games/okww/api/cloudgame/start":
                return _FakeResponse(200, {"success": True, "data": {"state": "need_login"}})
            if path == "/api/games/okww/api/cloudgame/login/status":
                return _FakeResponse(200, {"success": True, "data": {"logged_in": False, "stage": "need_login"}})
            if path == "/api/games/okww/api/cloudgame/login/open":
                return _FakeResponse(200, {"success": True, "data": {"logged_in": False}})
            return _FakeResponse(200, {"success": True, "data": {}})

        with tempfile.TemporaryDirectory() as tmp:
            bindings = self.bindings_mod.CGMBindingStore(Path(tmp) / "b.json")
            schedules = self.schedules_mod.CGMGameScheduleStore(Path(tmp) / "s.json")
            login_store = self.user_web_mod.UnifiedLoginSessionStore()
            mgr = self.session_mod.CGMSessionManager(
                bindings=bindings,
                schedules=schedules,
                login_store=login_store,
            )

            pushed: list = []

            async def send(payload):
                pushed.append(payload)

            client = self.client_mod.CloudGameManagerClient("http://127.0.0.1:15080", http_client=_FakeAsyncClient(handler))
            try:
                reply = await mgr.start_web_login(
                    client,
                    game_id="okww",
                    user_id="123456789",
                    requested_alias="鸣潮号",
                    send=send,
                    cmd_prefix="okww",
                    public_base_url="https://bot.example.com",
                    login_ttl=300.0,
                    is_group=True,
                    require_chat_confirm=True,
                    poll_interval=0.2,
                )
                # Sent directly in group chat with @mention segment (no DM attempt)
                self.assertIsInstance(reply, list)
                self.assertEqual(reply[0], {"type": "at", "data": "123456789"})
                self.assertIn("https://bot.example.com/api/cloudgameuid/u/login/", reply[1]["data"])
                self.assertIn("cg确认", reply[1]["data"])

                # Simulate browser completing login -> pending_chat_confirm with 4-digit code
                token = next(iter(login_store._sessions.keys()))
                code = login_store.mark_pending_chat_confirm(token)
                self.assertEqual(len(code), 4)
                self.assertIsNone(bindings.get_active_account("okww", "123456789"))

                wrong_msg = await mgr.confirm_group_login("123456789", "9999" if code != "9999" else "0000")
                self.assertIn("不正确", wrong_msg)

                ok_msg = await mgr.confirm_group_login("123456789", code)
                self.assertIn("二次确认通过", ok_msg)
                bound = bindings.get_active_account("okww", "123456789")
                assert bound is not None
                self.assertEqual(bound.alias, "鸣潮号")
                self.assertEqual(len(completed_calls), 1)
            finally:
                await mgr.shutdown()

    async def test_start_task_dispatches_per_user_task_config_overrides_and_pushes_result(self) -> None:
        submitted_bodies: list[dict] = []
        poll_count = {"n": 0}

        def handler(method: str, path: str, body: Any, params: dict, headers: dict):
            _ = params, headers
            if path == "/api/queue/tasks" and method == "POST":
                submitted_bodies.append(dict(body or {}))
                return _FakeResponse(
                    202,
                    {"success": True, "data": {"task": {"task_id": "t_run_1", "status": "queued"}, "position": 1}},
                )
            if path == "/api/queue/tasks/t_run_1":
                poll_count["n"] += 1
                if poll_count["n"] >= 1:
                    return _FakeResponse(
                        200,
                        {"success": True, "data": {"task_id": "t_run_1", "status": "completed", "result": {"ok": True}}},
                    )
            return _FakeResponse(200, {"success": True, "data": {}})

        with tempfile.TemporaryDirectory() as tmp:
            bindings = self.bindings_mod.CGMBindingStore(Path(tmp) / "b.json")
            schedules = self.schedules_mod.CGMGameScheduleStore(Path(tmp) / "s.json")
            schedules.update("okww", {"task_timeout_minutes": 42})
            bindings.bind_account("okww", "777888", "主号", "okww_777888_main", session_valid=True)
            bindings.update_task_profile(
                "okww",
                "777888",
                "主号",
                tasks=["DailyTask", "FarmEchoTask"],
                task_configs={"DailyTask": {"Use Stamina": False, "Exit After Task": False}},
            )

            mgr = self.session_mod.CGMSessionManager(bindings=bindings, schedules=schedules)
            pushed: list = []

            async def send(payload):
                pushed.append(payload)

            send.is_group = True  # type: ignore[attr-defined]
            client = self.client_mod.CloudGameManagerClient("http://127.0.0.1:15080", http_client=_FakeAsyncClient(handler))
            try:
                reply = await mgr.start_task(
                    client,
                    game_id="okww",
                    user_id="777888",
                    selector=None,
                    send=send,
                    cmd_prefix="okww",
                    poll_interval=0.05,
                )
                self.assertIn("已提交", reply)
                self.assertIn("个人专属配置", reply)
                self.assertEqual(len(submitted_bodies), 1)
                body = submitted_bodies[0]
                self.assertEqual(body["timeout_sec"], 42 * 60)
                self.assertEqual(body["payload"]["tasks"], ["DailyTask", "FarmEchoTask"])
                self.assertEqual(
                    body["payload"]["task_config_overrides"],
                    {"DailyTask": {"Use Stamina": False, "Exit After Task": True}},
                )

                for _ in range(50):
                    if pushed:
                        break
                    await asyncio.sleep(0.05)
                self.assertTrue(pushed)
                self.assertEqual(pushed[0][0], {"type": "at", "data": "777888"})
                self.assertIn("任务执行完成", pushed[0][1]["data"])
            finally:
                await mgr.shutdown()

    async def test_dual_queue_format_stop_cancel_and_clear_all(self) -> None:
        recorded_calls: list[tuple[str, str, Any]] = []
        dual_snap = {
            "current": {
                "task_id": "t_run_9",
                "game_id": "okww",
                "kind": "run_tasks",
                "status": "running",
                "account_tag": "okww_1111111_a",
                "requester": {"user_id": "1111111", "alias": "鸣潮大号"},
            },
            "waiting": [
                {
                    "task_id": "t_wait_1",
                    "game_id": "bgi",
                    "kind": "run_tasks",
                    "status": "queued",
                    "requester": {"user_id": "2222222", "alias": "原神号"},
                }
            ],
            "login_current": {
                "task_id": "t_login_9",
                "game_id": "m7a",
                "kind": "login_session",
                "status": "running",
                "requester": {"user_id": "3333333", "alias": "星铁号"},
            },
            "login_waiting": [
                {
                    "task_id": "t_login_w1",
                    "game_id": "okef",
                    "kind": "login_session",
                    "status": "queued",
                    "requester": {"user_id": "4444444", "alias": "终末地号"},
                }
            ],
        }
        legacy_snap = {
            "current": dual_snap["current"],
            "waiting": [],
        }
        mode = {"dual": True}

        def handler(method: str, path: str, body: Any, params: dict, headers: dict):
            _ = params, headers
            recorded_calls.append((method, path, body))
            if path == "/api/queue":
                return _FakeResponse(200, {"success": True, "data": dual_snap if mode["dual"] else legacy_snap})
            if path == "/api/queue/stop-current":
                return _FakeResponse(200, {"success": True, "data": {"stopped": True}})
            if path == "/api/queue/clear":
                return _FakeResponse(200, {"success": True, "data": {"cleared": 2}})
            if path.startswith("/api/queue/tasks/") and path.endswith("/cancel"):
                return _FakeResponse(200, {"success": True, "data": {"cancelled": True}})
            return _FakeResponse(200, {"success": True, "data": {}})

        with tempfile.TemporaryDirectory() as tmp:
            bindings = self.bindings_mod.CGMBindingStore(Path(tmp) / "b.json")
            schedules = self.schedules_mod.CGMGameScheduleStore(Path(tmp) / "s.json")
            mgr = self.session_mod.CGMSessionManager(bindings=bindings, schedules=schedules)
            client = self.client_mod.CloudGameManagerClient("http://127.0.0.1:15080", http_client=_FakeAsyncClient(handler))

            # Dual queue formatting shows BOTH 任务队列 and 登录队列 with QQ masking for non-owner
            text = await mgr.format_queue_text(client, viewer_user_id="3333333", is_owner=False)
            self.assertIn("任务队列", text)
            self.assertIn("登录队列", text)
            self.assertIn("t_run_9", text)
            self.assertIn("t_login_9", text)
            self.assertIn("t_login_w1", text)
            self.assertIn("3333333", text)
            self.assertNotIn("1111111", text)
            self.assertNotIn("4444444", text)

            # Backward compatibility when login_current / login_waiting are absent
            mode["dual"] = False
            legacy_text = await mgr.format_queue_text(client, viewer_user_id="1111111", is_owner=False)
            self.assertNotIn("登录队列", legacy_text)
            self.assertIn("t_run_9", legacy_text)

            # Stopping own active login sends pool="login"
            mode["dual"] = True
            stop_msg = await mgr.stop_current(client, user_id="3333333", user_pm=6)
            self.assertIn("登录会话", stop_msg)
            self.assertIn(("POST", "/api/queue/stop-current", {"pool": "login"}), recorded_calls)

            # Cancelling queued login works across login_waiting
            cancel_msg = await mgr.cancel_queued(client, user_id="4444444", user_pm=6)
            self.assertIn("#t_login_w1", cancel_msg)

            # Clear queue + stop_active sends pool="all" to both /clear and /stop-current
            clear_msg = await mgr.clear_queue(client, user_pm=1, stop_active=True)
            self.assertIn("任务与登录", clear_msg)
            self.assertIn(("POST", "/api/queue/clear", {"pool": "all"}), recorded_calls)
            self.assertIn(("POST", "/api/queue/stop-current", {"pool": "all"}), recorded_calls)


if __name__ == "__main__":
    unittest.main()
