"""Run the local Codex policy gateway mediating a private stdio app-server.

The launcher spawns this process as the trampoline's direct child so the gateway's Unix
socket authenticates the exec'd TUI as the kernel-proved owner while observers (such as a
notification publisher) connect with restricted read/wake privileges. Both fresh threads
and resumed threads are pinned to the launcher's selected sandbox and approval policy.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import signal
import sys
import tomllib
from collections.abc import Sequence
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .codex_control import live
from .codex_engine_rpc import EngineRpc
from .codex_gateway_dispatch import _OWNER_READS, BoundGatewayDispatcher
from .codex_gateway_ingress import GatewayIngress, GatewaySocket
from .codex_gateway_policy import GatewayPolicy
from .codex_policy_fence import PolicyFence, Readback
from .codex_policy_readback import capture_policy_readback


@dataclass(frozen=True)
class LaunchPolicy:
    """Policy overrides extracted from the launcher's app-server ``-c`` arguments."""

    sandbox_mode: str | None = None
    approval_policy: str | None = None
    writable_roots: tuple[str, ...] | None = None
    network_access: bool | None = None
    exclude_tmpdir_env_var: bool | None = None
    exclude_slash_tmp: bool | None = None


def _parse_toml_value(raw: str) -> Any:
    try:
        return tomllib.loads(f"v = {raw}")["v"]
    except ValueError:
        return raw


def parse_launch_policy(engine_cmd: Sequence[str]) -> LaunchPolicy:
    """Extract sandbox and approval overrides from ``-c`` flags before ``app-server``."""
    sandbox_mode: str | None = None
    approval_policy: str | None = None
    writable_roots: tuple[str, ...] | None = None
    network_access: bool | None = None
    exclude_tmpdir_env_var: bool | None = None
    exclude_slash_tmp: bool | None = None

    idx = 0
    total = len(engine_cmd)
    while idx < total:
        token = engine_cmd[idx]
        if token == "app-server":
            break
        assignment: str | None = None
        if token in {"-c", "--config"} and idx + 1 < total:
            assignment = engine_cmd[idx + 1]
            idx += 2
        elif token.startswith("--config="):
            assignment = token.split("=", 1)[1]
            idx += 1
        else:
            idx += 1
            continue
        key, sep, raw_value = assignment.partition("=")
        if not sep:
            continue
        name = key.strip()
        value = _parse_toml_value(raw_value.strip())
        if name == "sandbox_mode" and isinstance(value, str):
            sandbox_mode = value
        elif name == "approval_policy" and isinstance(value, str):
            approval_policy = value
        elif name == "sandbox_workspace_write.writable_roots" and isinstance(value, list):
            if all(isinstance(item, str) for item in value):
                writable_roots = tuple(value)
        elif name == "sandbox_workspace_write.network_access" and isinstance(value, bool):
            network_access = value
        elif name == "sandbox_workspace_write.exclude_tmpdir_env_var" and isinstance(value, bool):
            exclude_tmpdir_env_var = value
        elif name == "sandbox_workspace_write.exclude_slash_tmp" and isinstance(value, bool):
            exclude_slash_tmp = value

    return LaunchPolicy(
        sandbox_mode=sandbox_mode,
        approval_policy=approval_policy,
        writable_roots=writable_roots,
        network_access=network_access,
        exclude_tmpdir_env_var=exclude_tmpdir_env_var,
        exclude_slash_tmp=exclude_slash_tmp,
    )


def desired_sandbox_policy(policy: LaunchPolicy, config_result: dict[str, Any]) -> dict[str, Any] | None:
    """Build the JSON-RPC ``sandboxPolicy`` dict implied by ``policy`` and server config."""
    if policy.sandbox_mode == "danger-full-access":
        return {"type": "dangerFullAccess"}
    if policy.sandbox_mode == "read-only":
        return {"type": "readOnly", "networkAccess": False}
    if policy.sandbox_mode == "workspace-write":
        cfg = config_result.get("config") if isinstance(config_result, dict) else None
        sww = cfg.get("sandbox_workspace_write") if isinstance(cfg, dict) else None
        sww = sww if isinstance(sww, dict) else {}
        roots = (
            list(policy.writable_roots) if policy.writable_roots is not None else list(sww.get("writable_roots") or [])
        )
        net = policy.network_access if policy.network_access is not None else bool(sww.get("network_access", False))
        ex_tmp = (
            policy.exclude_tmpdir_env_var
            if policy.exclude_tmpdir_env_var is not None
            else bool(sww.get("exclude_tmpdir_env_var", False))
        )
        ex_slash = (
            policy.exclude_slash_tmp
            if policy.exclude_slash_tmp is not None
            else bool(sww.get("exclude_slash_tmp", False))
        )
        return {
            "type": "workspaceWrite",
            "writableRoots": roots,
            "networkAccess": net,
            "excludeTmpdirEnvVar": ex_tmp,
            "excludeSlashTmp": ex_slash,
        }
    return None


def _policy_matches(result: dict[str, Any], desired_sp: dict[str, Any] | None, desired_ap: str | None) -> bool:
    if desired_sp is not None and result.get("sandbox") != desired_sp:
        return False
    return not (desired_ap is not None and result.get("approvalPolicy") != desired_ap)


def _is_auxiliary_readonly_start(params: dict[str, Any]) -> bool:
    return params.get("permissions") == ":read-only"


def gateway_command(socket_path: str, owner: dict[str, Any], engine_cmd: Sequence[str]) -> list[str]:
    """Build the subprocess argv that launches this gateway around ``engine_cmd``."""
    return [
        sys.executable,
        "-m",
        "ai_cli.codex_policy_gateway",
        "--socket",
        socket_path,
        "--owner-json",
        json.dumps(owner, separators=(",", ":")),
        "--",
        *engine_cmd,
    ]


class PolicyGatewaySession:
    """Coordinate startup, policy binding, and bound dispatch for one Codex session."""

    def __init__(
        self,
        engine: EngineRpc,
        owner: dict[str, Any],
        policy: LaunchPolicy,
        initialize_result: dict[str, Any],
    ) -> None:
        self._engine = engine
        self._owner = owner
        self._policy = policy
        self._initialize_result = deepcopy(initialize_result)
        self._clients: dict[GatewaySocket, bool] = {}
        self._owner_conn: GatewaySocket | None = None
        self._dispatcher: BoundGatewayDispatcher | None = None
        self._thread_id: str | None = None
        self._thread_cwd: str | None = None
        self._last_readback: dict[str, Any] | None = None
        self._aux_readonly_threads: set[str] = set()
        self._bind_lock = asyncio.Lock()
        self._outbound: set[asyncio.Task[None]] = set()

    def disconnect(self, connection: GatewaySocket) -> None:
        self._clients.pop(connection, None)
        if connection is self._owner_conn:
            self._owner_conn = None
        if self._dispatcher is not None:
            self._dispatcher.disconnect(connection)

    def on_engine_message(self, message: dict[str, Any]) -> None:
        if (
            message.get("method") == "thread/settings/updated"
            and self._thread_id is not None
            and isinstance(message.get("params"), dict)
            and message["params"].get("threadId") == self._thread_id
            and isinstance(self._last_readback, dict)
        ):
            state = message["params"].get("threadSettings")
            if isinstance(state, dict):
                updated = deepcopy(self._last_readback)
                if "cwd" in state:
                    updated["cwd"] = state["cwd"]
                if "approvalPolicy" in state:
                    updated["approvalPolicy"] = state["approvalPolicy"]
                if "approvalsReviewer" in state:
                    updated["approvalsReviewer"] = state["approvalsReviewer"]
                if "sandboxPolicy" in state:
                    updated["sandbox"] = state["sandboxPolicy"]
                if "activePermissionProfile" in state:
                    updated["activePermissionProfile"] = state["activePermissionProfile"]
                self._last_readback = updated

        if self._dispatcher is not None:
            self._dispatcher.on_engine_message(message)
            return

        targets = (self._owner_conn,) if message.get("id") is not None and self._owner_conn else tuple(self._clients)

        async def send(connection: GatewaySocket) -> None:
            try:
                await connection.write_message(message)
            except Exception:
                connection.close()

        for connection in targets:
            if connection is None:
                continue
            task = asyncio.create_task(send(connection))
            self._outbound.add(task)
            task.add_done_callback(self._outbound.discard)

    async def _reply(self, connection: GatewaySocket, request_id: int | str, reply: dict[str, Any]) -> None:
        response = dict(reply)
        response["id"] = request_id
        await connection.write_message(response)

    async def _deny(self, connection: GatewaySocket, request_id: int | str) -> None:
        await self._reply(connection, request_id, {"error": {"code": -32001, "message": "gateway request denied"}})

    async def _read_config(self, cwd: str | None) -> dict[str, Any]:
        params: dict[str, Any] = {"cwd": cwd} if cwd else {}
        reply = await self._engine.request("config/read", params)
        result = reply.get("result")
        if "error" in reply or not isinstance(result, dict):
            raise RuntimeError("config/read failed")
        return result

    async def _readback(self) -> Readback:
        assert self._thread_id is not None
        resume = await self._engine.request("thread/resume", {"threadId": self._thread_id})
        if "error" not in resume and isinstance(resume.get("result"), dict):
            self._last_readback = deepcopy(resume["result"])
        last = self._last_readback
        if last is None:
            raise RuntimeError("thread policy readback unavailable")
        response = deepcopy(last)
        config = await self._read_config(response.get("cwd") or self._thread_cwd)
        return response, config, {}

    async def _enforce_and_bind(self, result: dict[str, Any]) -> dict[str, Any]:
        thread = result.get("thread")
        if not isinstance(thread, dict) or not isinstance(thread.get("id"), str) or not thread["id"]:
            raise RuntimeError("engine did not return a thread id")
        thread_id = thread["id"]
        cwd = result.get("cwd") if isinstance(result.get("cwd"), str) else None
        config = await self._read_config(cwd)
        desired_sp = desired_sandbox_policy(self._policy, config)
        desired_ap = self._policy.approval_policy

        effective = deepcopy(result)
        if not _policy_matches(effective, desired_sp, desired_ap):
            update_params: dict[str, Any] = {"threadId": thread_id}
            if desired_sp is not None:
                update_params["sandboxPolicy"] = desired_sp
            if desired_ap is not None:
                update_params["approvalPolicy"] = desired_ap
            upd = await self._engine.request("thread/settings/update", update_params)
            if "error" in upd:
                raise RuntimeError(f"thread/settings/update failed: {upd['error']}")
            reread = await self._engine.request("thread/resume", {"threadId": thread_id})
            if "error" not in reread and isinstance(reread.get("result"), dict):
                effective = deepcopy(reread["result"])
            else:
                if desired_sp is not None:
                    effective["sandbox"] = desired_sp
                if desired_ap is not None:
                    effective["approvalPolicy"] = desired_ap
                effective["activePermissionProfile"] = None

        self._thread_id = thread_id
        self._thread_cwd = effective.get("cwd") if isinstance(effective.get("cwd"), str) else cwd
        self._last_readback = deepcopy(effective)
        readback = capture_policy_readback(effective, config, {})
        fence = PolicyFence(readback, lambda: live(self._owner))
        gateway_policy = GatewayPolicy(self._engine, fence, self._readback)
        dispatcher = BoundGatewayDispatcher(self._engine, gateway_policy, thread_id, self._initialize_result)
        dispatcher._clients.update(self._clients)
        dispatcher._owner = self._owner_conn
        self._dispatcher = dispatcher
        return effective

    async def _handle_primary_open(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        forwarded = deepcopy(params)
        if self._policy.sandbox_mode is not None:
            forwarded["sandbox"] = self._policy.sandbox_mode
            if method == "thread/start":
                forwarded["permissions"] = None
        if self._policy.approval_policy is not None:
            forwarded["approvalPolicy"] = self._policy.approval_policy
        reply = await self._engine.request(method, forwarded)
        if "error" in reply or not isinstance(reply.get("result"), dict):
            return reply
        effective = await self._enforce_and_bind(reply["result"])
        return {"result": effective}

    async def __call__(self, owner: bool, message: dict[str, Any], connection: GatewaySocket) -> None:
        method = message.get("method")
        request_id = message.get("id")

        if self._dispatcher is not None:
            raw_params = message.get("params")
            params = {} if raw_params is None else raw_params
            if owner and isinstance(params, dict) and request_id is not None:
                if method == "thread/start" and _is_auxiliary_readonly_start(params):
                    reply = await self._engine.request(method, params)
                    result = reply.get("result")
                    if isinstance(result, dict) and isinstance(result.get("thread"), dict):
                        tid = result["thread"].get("id")
                        if isinstance(tid, str) and tid:
                            self._aux_readonly_threads.add(tid)
                    await self._reply(connection, request_id, reply)
                    return
                if method == "turn/start" and params.get("threadId") in self._aux_readonly_threads:
                    reply = await self._engine.request(method, params)
                    await self._reply(connection, request_id, reply)
                    return
            await self._dispatcher(owner, message, connection)
            return

        if request_id is not None and type(request_id) not in (int, str):
            connection.close(code=1008, reason="invalid request id")
            return
        if method == "initialize" and request_id is not None:
            if connection in self._clients or (owner and self._owner_conn is not None):
                await self._deny(connection, request_id)
                return
            self._clients[connection] = owner
            if owner:
                self._owner_conn = connection
            await self._reply(connection, request_id, {"result": deepcopy(self._initialize_result)})
            return
        if connection not in self._clients or self._clients[connection] is not owner:
            connection.close(code=1008, reason="client is not initialized")
            return
        if method == "initialized" and request_id is None:
            return
        if request_id is None or not isinstance(method, str):
            connection.close(code=1008, reason="invalid request")
            return
        raw_params = message.get("params")
        params = {} if raw_params is None else raw_params
        if not isinstance(params, dict):
            await self._deny(connection, request_id)
            return

        if owner and method in {"thread/start", "thread/resume"}:
            async with self._bind_lock:
                if self._dispatcher is not None:
                    await self._deny(connection, request_id)
                    return
                try:
                    reply = await self._handle_primary_open(method, params)
                except Exception:
                    await self._deny(connection, request_id)
                    return
            await self._reply(connection, request_id, reply)
            return

        if owner and (method in _OWNER_READS or method in {"thread/read", "thread/turns/list", "thread/items/list"}):
            reply = await self._engine.request(method, params)
            await self._reply(connection, request_id, reply)
            return

        if not owner and (
            method == "thread/loaded/list"
            or (method == "account/read" and set(params) == {"refreshToken"} and params["refreshToken"] is False)
        ):
            reply = await self._engine.request(method, params)
            await self._reply(connection, request_id, reply)
            return

        await self._deny(connection, request_id)


async def run_gateway(socket_path: Path, owner: dict[str, Any], engine_cmd: Sequence[str]) -> int:
    """Spawn the private stdio app-server and serve the policy gateway until stopped."""
    policy = parse_launch_policy(engine_cmd)
    proc = await asyncio.create_subprocess_exec(
        *engine_cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        limit=64 * 1024 * 1024,
    )
    assert proc.stdin is not None
    assert proc.stdout is not None
    session_holder: list[PolicyGatewaySession] = []

    def on_engine_message(message: dict[str, Any]) -> None:
        if session_holder:
            session_holder[0].on_engine_message(message)

    engine = EngineRpc(proc.stdout, proc.stdin, on_engine_message)
    ingress: GatewayIngress | None = None
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    try:
        init_reply = await engine.request(
            "initialize",
            {
                "clientInfo": {"name": "flok-codex-gateway", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        init_result = init_reply.get("result")
        if "error" in init_reply or not isinstance(init_result, dict):
            return 1
        await engine.send({"method": "initialized"})
        session = PolicyGatewaySession(engine, owner, policy, init_result)
        session_holder.append(session)
        ingress = GatewayIngress(socket_path, owner, session, on_disconnect=session.disconnect)

        async def watch_owner() -> None:
            while live(owner):
                await asyncio.sleep(1.0)
            stop.set()

        proc_wait = asyncio.create_task(proc.wait())
        stop_wait = asyncio.create_task(stop.wait())
        owner_wait = asyncio.create_task(watch_owner())
        done, pending = await asyncio.wait({proc_wait, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
        owner_wait.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await owner_wait
        for task in pending:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        return 0 if stop_wait in done else (proc.returncode or 1)
    finally:
        if ingress is not None:
            await ingress.close()
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        await engine.close()


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Codex policy gateway.")
    parser.add_argument("--socket", required=True)
    parser.add_argument("--owner-json", required=True)
    parser.add_argument("engine", nargs=argparse.REMAINDER)
    ns = parser.parse_args(argv)
    engine_cmd = list(ns.engine)
    if engine_cmd and engine_cmd[0] == "--":
        engine_cmd = engine_cmd[1:]
    if not engine_cmd:
        return 2
    owner = json.loads(ns.owner_json)
    return asyncio.run(run_gateway(Path(ns.socket), owner, engine_cmd))


if __name__ == "__main__":
    raise SystemExit(main())
