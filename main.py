import asyncio
import re
import shlex
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register
from astrbot.core.utils.session_waiter import SessionController, session_waiter


@register("dell_ipmi_fan_control", "OpenAI", "通过自然语言控制戴尔 PowerEdge 12 代服务器 iDRAC/IPMI 风扇转速", "1.1.0")
class DellIPMIFanControlPlugin(Star):
    def __init__(self, context: Context):
        super().__init__(context)
        self.plugin_dir = Path(__file__).resolve().parent
        self.default_tool_path = self.plugin_dir / "dell_fans_controller_v1.0.0" / "Dell" / "SysMgt" / "bmc" / "ipmitool.exe"

    def _get_plugin_config(self) -> dict:
        return self.context.get_config().get("dell_ipmi_fan_control", {})

    def _get_servers(self) -> list[dict]:
        config = self._get_plugin_config()
        servers = config.get("servers", [])
        if not isinstance(servers, list):
            return []
        valid_servers = []
        for server in servers:
            if not isinstance(server, dict):
                continue
            item = {
                "name": str(server.get("name", "")).strip(),
                "alias": str(server.get("alias", "")).strip(),
                "model": str(server.get("model", "")).strip(),
                "service_tag": str(server.get("service_tag", "")).strip().upper(),
                "ip": str(server.get("ip", "")).strip(),
                "user": str(server.get("user", "root")).strip(),
                "password": str(server.get("password", "")).strip(),
                "tool_path": str(server.get("tool_path", "")).strip(),
            }
            if item["ip"] and item["user"] and item["password"]:
                valid_servers.append(item)
        return valid_servers

    def _resolve_tool_path(self, server: dict) -> Path:
        tool_path = server.get("tool_path") or str(self.default_tool_path)
        return Path(tool_path).expanduser().resolve()

    def _server_display(self, server: dict) -> str:
        model = server.get("model") or "未知型号"
        service_tag = server.get("service_tag") or "未知ST"
        return f"Poweredge {model} (ST: {service_tag})"

    def _find_action(self, text: str) -> tuple[str | None, int | None]:
        normalized = text.lower().strip()
        percent_match = re.search(r"(\d{1,3})\s*%?", normalized)

        if any(keyword in normalized for keyword in ["状态", "查询", "看看", "查看", "多少转", "风扇信息"]):
            return "status", None
        if any(keyword in normalized for keyword in ["自动", "恢复自动", "auto"]):
            return "auto", None
        if any(keyword in normalized for keyword in ["手动", "manual"]):
            return "manual", None
        if any(keyword in normalized for keyword in ["设置", "调到", "调成", "改成", "改到", "设为", "设成", "转速", "风扇"]):
            if percent_match:
                percent = int(percent_match.group(1))
                return "set", percent
        return None, None

    def _find_matching_servers(self, text: str) -> list[dict]:
        normalized = text.lower()
        tag_match = re.search(r"(?:st|service\s*tag|tag)[为是:\s-]*([a-z0-9]{5,16})", normalized, re.IGNORECASE)
        exact_tag = tag_match.group(1).upper() if tag_match else None

        matches = []
        for server in self._get_servers():
            keywords = {
                server.get("name", "").lower(),
                server.get("alias", "").lower(),
                server.get("model", "").lower(),
                server.get("service_tag", "").lower(),
            }
            keywords = {keyword for keyword in keywords if keyword}
            if exact_tag and exact_tag == server.get("service_tag", ""):
                matches.append(server)
                continue
            if any(keyword in normalized for keyword in keywords):
                matches.append(server)
        return matches

    async def _run_ipmi_raw(self, server: dict, *raw_args: str) -> str:
        tool_path = self._resolve_tool_path(server)
        if not tool_path.exists():
            raise FileNotFoundError(f"未找到 ipmitool.exe: {tool_path}")

        password = server["password"]
        command = [
            str(tool_path),
            "-I",
            "lanplus",
            "-H",
            server["ip"],
            "-U",
            server["user"],
            "-P",
            password,
            "raw",
            *raw_args,
        ]
        masked_command = [arg if arg != password else "***" for arg in command]
        logger.info(f"执行 IPMI 命令: {shlex.join(masked_command)}")
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(tool_path.parent),
        )
        stdout, stderr = await process.communicate()
        out_text = stdout.decode("utf-8", errors="ignore").strip()
        err_text = stderr.decode("utf-8", errors="ignore").strip()
        if process.returncode != 0:
            raise RuntimeError(err_text or out_text or f"ipmitool 执行失败，退出码: {process.returncode}")
        return out_text or err_text or "OK"

    async def _run_ipmi_command(self, server: dict, *args: str) -> str:
        tool_path = self._resolve_tool_path(server)
        if not tool_path.exists():
            raise FileNotFoundError(f"未找到 ipmitool.exe: {tool_path}")

        password = server["password"]
        command = [
            str(tool_path),
            "-I",
            "lanplus",
            "-H",
            server["ip"],
            "-U",
            server["user"],
            "-P",
            password,
            *args,
        ]
        masked_command = [arg if arg != password else "***" for arg in command]
        logger.info(f"执行 IPMI 命令: {shlex.join(masked_command)}")
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(tool_path.parent),
        )
        stdout, stderr = await process.communicate()
        out_text = stdout.decode("utf-8", errors="ignore").strip()
        err_text = stderr.decode("utf-8", errors="ignore").strip()
        if process.returncode != 0:
            raise RuntimeError(err_text or out_text or f"ipmitool 执行失败，退出码: {process.returncode}")
        return out_text or err_text or "OK"

    async def _set_manual_mode(self, server: dict) -> str:
        return await self._run_ipmi_raw(server, "0x30", "0x30", "0x01", "0x00")

    async def _set_auto_mode(self, server: dict) -> str:
        return await self._run_ipmi_raw(server, "0x30", "0x30", "0x01", "0x01")

    async def _set_fan_speed(self, server: dict, percent: int) -> str:
        if percent < 0 or percent > 100:
            raise ValueError("风扇转速百分比必须在 0 到 100 之间。")
        hex_speed = f"0x{percent:02x}"
        return await self._run_ipmi_raw(server, "0x30", "0x30", "0x02", "0xff", hex_speed)

    async def _get_fan_status(self, server: dict) -> str:
        return await self._run_ipmi_command(server, "sdr", "type", "Fan")

    def _action_text(self, action: str, percent: int | None = None) -> str:
        if action == "auto":
            return "恢复为自动风扇控制"
        if action == "manual":
            return "设为手动风扇控制"
        if action == "status":
            return "查询风扇状态"
        if action == "set" and percent is not None:
            return f"设定风扇转速为 {percent}%"
        return action

    async def _execute_action(self, server: dict, action: str, percent: int | None = None) -> str:
        if action == "auto":
            resp = await self._set_auto_mode(server)
            return f"{self._server_display(server)} 已恢复自动风扇控制。\n返回: {resp}"
        if action == "manual":
            resp = await self._set_manual_mode(server)
            return f"{self._server_display(server)} 已切换到手动风扇控制。\n返回: {resp}"
        if action == "status":
            status = await self._get_fan_status(server)
            return f"{self._server_display(server)} 当前风扇状态:\n{status}"
        if action == "set":
            if percent is None:
                raise ValueError("缺少风扇百分比。")
            await self._set_manual_mode(server)
            resp = await self._set_fan_speed(server, percent)
            return f"{self._server_display(server)} 已设置风扇转速为 {percent}%。\n返回: {resp}"
        raise ValueError("不支持的操作。")

    async def _confirm_and_execute(self, event: AstrMessageEvent, server: dict, action: str, percent: int | None = None):
        action_text = self._action_text(action, percent)
        confirm_text = f"请确认将ST为{server['service_tag']}的Poweredge {server['model']} {action_text}"
        yield event.plain_result(confirm_text + "\n回复“确认”继续，回复“取消”终止。")

        @session_waiter(timeout=60, record_history_chains=False)
        async def confirmation_waiter(controller: SessionController, next_event: AstrMessageEvent):
            reply = next_event.message_str.strip()
            if reply in {"取消", "算了", "不用了", "停止"}:
                await next_event.send(next_event.plain_result("已取消本次风扇操作。"))
                controller.stop()
                return
            if reply != "确认":
                await next_event.send(next_event.plain_result("未识别。请回复“确认”或“取消”。"))
                controller.keep(timeout=60, reset_timeout=True)
                return
            try:
                result = await self._execute_action(server, action, percent)
                await next_event.send(next_event.plain_result(result))
            except Exception as exc:
                logger.exception("执行风扇操作失败")
                await next_event.send(next_event.plain_result(f"执行失败: {exc}"))
            finally:
                controller.stop()

        try:
            await confirmation_waiter(event)
        except TimeoutError:
            yield event.plain_result("确认超时，已取消本次风扇操作。")
        finally:
            event.stop_event()

    async def _ask_user_to_choose_server(self, event: AstrMessageEvent, servers: list[dict], action: str, percent: int | None = None):
        lines = ["检测到多台匹配服务器，请回复序号选择目标服务器："]
        for index, server in enumerate(servers, start=1):
            alias = f"，别名 {server['alias']}" if server.get("alias") else ""
            lines.append(f"{index}. {self._server_display(server)}{alias}")
        lines.append("回复“取消”可终止。")
        yield event.plain_result("\n".join(lines))

        @session_waiter(timeout=60, record_history_chains=False)
        async def choose_waiter(controller: SessionController, next_event: AstrMessageEvent):
            reply = next_event.message_str.strip()
            if reply in {"取消", "算了", "不用了", "停止"}:
                await next_event.send(next_event.plain_result("已取消本次风扇操作。"))
                controller.stop()
                return
            if not reply.isdigit():
                await next_event.send(next_event.plain_result("请输入有效序号，或回复“取消”。"))
                controller.keep(timeout=60, reset_timeout=True)
                return
            selected_index = int(reply) - 1
            if selected_index < 0 or selected_index >= len(servers):
                await next_event.send(next_event.plain_result("序号超出范围，请重新输入。"))
                controller.keep(timeout=60, reset_timeout=True)
                return
            controller.stop()
            server = servers[selected_index]
            async for message in self._confirm_and_execute(next_event, server, action, percent):
                await next_event.send(message)

        try:
            await choose_waiter(event)
        except TimeoutError:
            yield event.plain_result("选择超时，已取消本次风扇操作。")
        finally:
            event.stop_event()

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def handle_natural_fan_control(self, event: AstrMessageEvent):
        text = event.message_str.strip()
        if not text:
            return
        if text.startswith("/"):
            return
        if not any(keyword in text.lower() for keyword in ["风扇", "fan", "idrac", "ipmi", "poweredge", "服务器", "st", "service tag", "tag"]):
            return

        servers = self._get_servers()
        if not servers:
            yield event.plain_result("请先在插件配置中填写 servers 列表后再使用自然语言风扇控制。")
            event.stop_event()
            return

        action, percent = self._find_action(text)
        if action is None:
            if any(keyword in text for keyword in ["帮助", "怎么用", "说明"]):
                yield event.plain_result(
                    "你可以直接这样说：\n"
                    "- 把 R720 的风扇调到 25\n"
                    "- 查询 ST 为 ABCDEFGH 的风扇状态\n"
                    "- 把 ABCDEFGH 恢复自动风扇\n"
                    "- 将 r730-a 设为手动风扇控制"
                )
                event.stop_event()
            return

        if action == "set" and percent is not None and (percent < 0 or percent > 100):
            yield event.plain_result("风扇转速百分比必须在 0 到 100 之间。")
            event.stop_event()
            return

        matches = self._find_matching_servers(text)
        if not matches:
            lines = ["没有识别到目标服务器。当前可用服务器："]
            for server in servers:
                alias = f"，别名 {server['alias']}" if server.get("alias") else ""
                lines.append(f"- {self._server_display(server)}{alias}")
            yield event.plain_result("\n".join(lines))
            event.stop_event()
            return

        if len(matches) == 1:
            async for message in self._confirm_and_execute(event, matches[0], action, percent):
                yield message
            return

        async for message in self._ask_user_to_choose_server(event, matches, action, percent):
            yield message
