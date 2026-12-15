from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gsuid_core.logger import logger

if TYPE_CHECKING:
    from starlette.requests import Request
else:
    try:
        from starlette.requests import Request
    except ImportError:  # pragma: no cover

        class Request:
            async def json(self) -> Any:
                return {}

from .bindings import CGMBindingStore
from .client import CGMClientError, CloudGameManagerClient
from .schedules import CGMGameScheduleStore
from ..cloudgameuid_config.cg_config import (
    cgconfig,
    get_cgm_access_token,
    get_cgm_public_url,
    get_cgm_request_timeout,
    get_cgm_server_url,
)
from ..utils.resource.RESOURCE_PATH import OKWW_BINDINGS_PATH

ScheduleChangedCallback = Callable[[str], None]


class CGMAdminController:
    """Framework-agnostic admin backend logic for the GsCore Hub embedded console page."""

    def __init__(
        self,
        *,
        schedules: CGMGameScheduleStore,
        bindings: CGMBindingStore,
        client_factory: Callable[[], CloudGameManagerClient],
        on_schedule_changed: ScheduleChangedCallback | None = None,
    ) -> None:
        self.schedules = schedules
        self.bindings = bindings
        self.client_factory = client_factory
        self.on_schedule_changed = on_schedule_changed

    def get_connection_info(self) -> dict[str, Any]:
        return {
            "server_url": get_cgm_server_url(),
            "has_access_token": bool(get_cgm_access_token()),
            "public_url": get_cgm_public_url(),
            "request_timeout": get_cgm_request_timeout(),
        }

    def update_connection(self, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        if "server_url" in payload and payload["server_url"] is not None:
            url = str(payload["server_url"]).strip().rstrip("/")
            if url and not url.startswith(("http://", "https://")):
                return False, "CloudGameManager 服务端地址必须以 http:// 或 https:// 开头", self.get_connection_info()
            cgconfig.set_config("CGMServerUrl", url)

        if "access_token" in payload and payload["access_token"] is not None:
            tok = str(payload["access_token"]).strip()
            # Only overwrite when non-empty, or explicit clear_token=True
            if tok or payload.get("clear_token") is True:
                cgconfig.set_config("CGMAccessToken", tok)

        if "public_url" in payload and payload["public_url"] is not None:
            pub = str(payload["public_url"]).strip().rstrip("/")
            if pub and not pub.startswith(("http://", "https://")):
                return False, "对外反代地址必须以 https://（或 http://）开头", self.get_connection_info()
            cgconfig.set_config("CGMPublicUrl", pub)

        return True, "连接配置已保存", self.get_connection_info()

    async def test_connection(self) -> tuple[bool, str, dict[str, Any]]:
        try:
            client = self.client_factory()
            health = await client.health()
            auth = await client.check_auth()
            return (
                True,
                f"连接成功（CloudGameManager v{health.get('version', 'unknown')}）",
                {"connected": True, "health": health, "auth": auth},
            )
        except CGMClientError as exc:
            return False, exc.message, {"connected": False}

    async def get_overview(self) -> dict[str, Any]:
        conn = self.get_connection_info()
        binding_stats = self.bindings.summary_stats()
        catalog: list[dict[str, Any]] = []
        queue_snap: dict[str, Any] = {}
        connected = False
        error_msg = ""
        manager_version = ""

        if conn["server_url"]:
            try:
                client = self.client_factory()
                health = await client.health()
                manager_version = str(health.get("version") or "")
                catalog = await client.list_catalog()
                queue_snap = await client.get_queue_snapshot(history_limit=5)
                connected = True
            except CGMClientError as exc:
                error_msg = exc.message

        extra_ids = [
            str((item.get("spec") or {}).get("id") or "")
            for item in catalog
            if isinstance(item.get("spec"), dict)
        ]
        schedules = [s.to_dict() for s in self.schedules.list_all(extra_ids)]
        return {
            "connection": conn,
            "connected": connected,
            "manager_version": manager_version,
            "error": error_msg,
            "catalog": catalog,
            "schedules": schedules,
            "queue": queue_snap,
            "binding_stats": binding_stats,
            "has_legacy_okww_bindings": OKWW_BINDINGS_PATH.is_file(),
        }

    async def list_catalog(self) -> tuple[bool, str, list[dict[str, Any]]]:
        try:
            client = self.client_factory()
            items = await client.list_catalog()
            return True, "ok", items
        except CGMClientError as exc:
            return False, exc.message, []

    async def game_action(
        self,
        game_id: str,
        action: str,
        body: dict[str, Any] | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        gid = game_id.strip().lower()
        opts = dict(body or {})
        try:
            client = self.client_factory()
            if action == "install":
                data = await client.install_game(gid, opts)
                return True, f"已创建 {gid} 安装任务", data
            if action == "update":
                data = await client.update_game(gid, opts)
                return True, f"已创建 {gid} 更新任务", data
            if action == "uninstall":
                keep_data = bool(opts.get("keep_data", True))
                data = await client.uninstall_game(gid, keep_data=keep_data)
                return True, f"已创建 {gid} 卸载任务", data
            if action == "start":
                data = await client.start_game(gid)
                return True, f"{gid} 已启动", data
            if action == "stop":
                data = await client.stop_game(gid)
                return True, f"{gid} 已停止", data
            if action == "restart":
                data = await client.restart_game(gid)
                return True, f"{gid} 已重启", data
            return False, f"不支持的操作: {action}", {}
        except CGMClientError as exc:
            return False, exc.message, {}

    async def get_job_status(self, job_id: str, *, include_logs: bool = True) -> tuple[bool, str, dict[str, Any]]:
        try:
            client = self.client_factory()
            job = await client.get_job(job_id)
            logs = await client.get_job_logs(job_id, limit=200) if include_logs else []
            return True, "ok", {"job": job, "logs": logs}
        except CGMClientError as exc:
            return False, exc.message, {}

    def list_schedules(self) -> list[dict[str, Any]]:
        return [s.to_dict() for s in self.schedules.list_all()]

    def update_schedule(self, game_id: str, payload: dict[str, Any]) -> tuple[bool, str, dict[str, Any]]:
        try:
            updated = self.schedules.update(game_id, payload)
        except ValueError as exc:
            return False, str(exc), {}
        if self.on_schedule_changed is not None:
            try:
                self.on_schedule_changed(updated.game_id)
            except Exception as exc:
                logger.warning(f"[CloudGameManager] 热更新定时任务失败({updated.game_id}): {exc}")
        return True, f"已保存 {updated.display_name} 的每日调度与超时配置并即时生效", updated.to_dict()

    def migrate_legacy_okww(self, legacy_path: Path | None = None) -> tuple[bool, str, dict[str, int]]:
        target = legacy_path or OKWW_BINDINGS_PATH
        result = self.bindings.migrate_from_legacy_okww(target)
        msg = f"迁移完成：新导入 {result['imported']} 个账号，跳过已存在 {result['skipped']} 个账号。"
        return True, msg, result


_ADMIN_ROUTES_REGISTERED = False


def register_cgm_admin_page_and_api(controller: CGMAdminController) -> bool:
    """Register the GsCore Hub embedded admin page and admin-only PluginAPI endpoints."""
    global _ADMIN_ROUTES_REGISTERED

    try:
        from fastapi import Depends
        from gsuid_core.webconsole.plugin_page import (
            PluginAPI,
            api_fail,
            api_ok,
            register_plugin_page,
        )
        from gsuid_core.webconsole.web_api import require_admin
    except Exception as exc:
        logger.debug(f"[CloudGameManager] 未检测到 gsuid_core webconsole 插件页支持，跳过注册: {exc}")
        return False

    # Always re-register the plugin page (idempotent/overwrite-safe for GsCore hot-reload)
    static_dir = Path(__file__).resolve().parents[1] / "web" / "admin"
    if static_dir.is_dir() and (static_dir / "index.html").is_file():
        register_plugin_page(
            title="云游戏管理控制台",
            static_dir=static_dir,
            page_id="console",
            plugin="CloudGameUID",
            description="连接 CloudGameManager 安装云游戏、配置各游戏每日执行时间与任务超时",
            confirm_message="即将打开 CloudGameUID 管理控制台页面。",
            title_i18n={
                "zh-CN": "云游戏管理控制台",
                "en-US": "CloudGame Console",
                "ja-JP": "クラウドゲーム管理",
            },
            description_i18n={
                "zh-CN": "连接 CloudGameManager 安装云游戏、配置各游戏每日执行时间与任务超时",
                "en-US": "Install cloud games from CloudGameManager catalog and edit per-game schedules & timeouts",
                "ja-JP": "CloudGameManager からのゲーム導入および日次スケジュール・タイムアウト設定",
            },
            confirm_message_i18n={
                "zh-CN": "即将打开 CloudGameUID 管理控制台页面。",
                "en-US": "Open the CloudGameUID management console page.",
                "ja-JP": "CloudGameUID 管理コンソールページを開きます。",
            },
            icon="gamepad-2",
        )

    if _ADMIN_ROUTES_REGISTERED:
        return True

    api = PluginAPI(plugin="CloudGameUID", prefix="/api/cloudgameuid", auth=True)
    admin_dep = Depends(require_admin)

    async def _read_dict(request: Request) -> dict[str, Any]:
        try:
            raw = await request.json()
            return raw if isinstance(raw, dict) else {}
        except Exception:
            return {}

    @api.get("/admin/overview")
    async def _admin_overview(_admin: Any = admin_dep) -> dict[str, Any]:
        return api_ok(await controller.get_overview())

    @api.put("/admin/connection")
    async def _admin_update_connection(
        request: Request,
        _admin: Any = admin_dep,
    ) -> dict[str, Any]:
        body = await _read_dict(request)
        ok, msg, data = controller.update_connection(body)
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.post("/admin/connection/test")
    async def _admin_test_connection(_admin: Any = admin_dep) -> dict[str, Any]:
        ok, msg, data = await controller.test_connection()
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.get("/admin/catalog")
    async def _admin_catalog(_admin: Any = admin_dep) -> dict[str, Any]:
        ok, msg, data = await controller.list_catalog()
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.post("/admin/games/{game_id}/install")
    async def _admin_install_game(
        game_id: str,
        request: Request,
        _admin: Any = admin_dep,
    ) -> dict[str, Any]:
        body = await _read_dict(request)
        ok, msg, data = await controller.game_action(game_id, "install", body)
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.post("/admin/games/{game_id}/update")
    async def _admin_update_game(
        game_id: str,
        request: Request,
        _admin: Any = admin_dep,
    ) -> dict[str, Any]:
        body = await _read_dict(request)
        ok, msg, data = await controller.game_action(game_id, "update", body)
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.post("/admin/games/{game_id}/start")
    async def _admin_start_game(
        game_id: str,
        _admin: Any = admin_dep,
    ) -> dict[str, Any]:
        ok, msg, data = await controller.game_action(game_id, "start")
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.post("/admin/games/{game_id}/stop")
    async def _admin_stop_game(
        game_id: str,
        _admin: Any = admin_dep,
    ) -> dict[str, Any]:
        ok, msg, data = await controller.game_action(game_id, "stop")
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.post("/admin/games/{game_id}/restart")
    async def _admin_restart_game(
        game_id: str,
        _admin: Any = admin_dep,
    ) -> dict[str, Any]:
        ok, msg, data = await controller.game_action(game_id, "restart")
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.delete("/admin/games/{game_id}")
    async def _admin_uninstall_game(
        game_id: str,
        keep_data: bool = True,
        _admin: Any = admin_dep,
    ) -> dict[str, Any]:
        ok, msg, data = await controller.game_action(game_id, "uninstall", {"keep_data": keep_data})
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.get("/admin/jobs/{job_id}")
    async def _admin_job_status(
        job_id: str,
        _admin: Any = admin_dep,
    ) -> dict[str, Any]:
        ok, msg, data = await controller.get_job_status(job_id, include_logs=True)
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.get("/admin/schedules")
    async def _admin_list_schedules(_admin: Any = admin_dep) -> dict[str, Any]:
        return api_ok(controller.list_schedules())

    @api.put("/admin/schedules/{game_id}")
    async def _admin_update_schedule(
        game_id: str,
        request: Request,
        _admin: Any = admin_dep,
    ) -> dict[str, Any]:
        body = await _read_dict(request)
        ok, msg, data = controller.update_schedule(game_id, body)
        return api_ok(data, msg) if ok else api_fail(msg)

    @api.post("/admin/migrate-legacy-okww")
    async def _admin_migrate_legacy(_admin: Any = admin_dep) -> dict[str, Any]:
        ok, msg, data = controller.migrate_legacy_okww()
        return api_ok(data, msg) if ok else api_fail(msg)

    _ADMIN_ROUTES_REGISTERED = True
    return True
