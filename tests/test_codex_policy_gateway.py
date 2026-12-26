"""Unit tests for PolicyGatewaySession enforcement, thread switching, and diagnostics."""

from __future__ import annotations

import asyncio
import json
import os
import socket
from copy import deepcopy

from tornado.netutil import Resolver
from tornado.websocket import websocket_connect

from ai_cli.codex_control import identity
from ai_cli.codex_engine_rpc import EngineRpc
from ai_cli.codex_gateway_ingress import GatewayIngress
from ai_cli.codex_policy_gateway import LaunchPolicy, PolicyGatewaySession


async def _connect(path):
    class UnixResolver(Resolver):
        async def resolve(self, host, port, family=socket.AF_UNSPEC):
            return [(socket.AF_UNIX, str(path))]

    return await websocket_connect("ws://localhost/", resolver=UnixResolver())


def _base_config(sandbox_mode: str = "workspace-write") -> dict:
    return {
        "config": {
            "permissions": None,
            "default_permissions": None,
            "sandbox_mode": sandbox_mode,
            "sandbox_workspace_write": {
                "writable_roots": ["/allowed"],
                "network_access": False,
                "exclude_tmpdir_env_var": True,
                "exclude_slash_tmp": True,
            },
            "approval_policy": "on-request",
            "approvals_reviewer": "user",
        }
    }


def _thread_result(tid: str, sandbox: dict, approval: str = "on-request") -> dict:
    return {
        "thread": {"id": tid},
        "cwd": "/workspace",
        "approvalPolicy": approval,
        "approvalsReviewer": "user",
        "sandbox": deepcopy(sandbox),
        "runtimeWorkspaceRoots": [],
        "activePermissionProfile": None,
    }


def test_given_owner_daily_commands_and_thread_switch_when_routed_then_allowed_and_rebound(tmp_path):
    async def exercise():
        ws_sandbox = {
            "type": "workspaceWrite",
            "writableRoots": ["/allowed"],
            "networkAccess": False,
            "excludeTmpdirEnvVar": True,
            "excludeSlashTmp": True,
        }
        seen_calls: list[tuple[str, dict]] = []
        current_threads = {
            "t1": _thread_result("t1", ws_sandbox),
            "t2": _thread_result("t2", {"type": "dangerFullAccess"}, approval="never"),
        }

        async def engine_server(reader, writer):
            while raw := await reader.readline():
                msg = json.loads(raw)
                method = msg["method"]
                params = msg.get("params") or {}
                seen_calls.append((method, params))
                if method == "config/read":
                    res = _base_config()
                elif method == "thread/start":
                    tid = "t2" if any(m == "thread/start" for m, _ in seen_calls[:-1]) else "t1"
                    res = deepcopy(current_threads[tid])
                elif method == "thread/resume":
                    assert params.get("excludeTurns") is True or params.get("threadId") == "t2"
                    res = deepcopy(current_threads[params["threadId"]])
                elif method == "thread/settings/update":
                    tid = params["threadId"]
                    if "sandboxPolicy" in params:
                        current_threads[tid]["sandbox"] = deepcopy(params["sandboxPolicy"])
                    if "approvalPolicy" in params:
                        current_threads[tid]["approvalPolicy"] = params["approvalPolicy"]
                    res = {}
                else:
                    res = {"ok": method}
                writer.write(json.dumps({"id": msg["id"], "result": res}).encode() + b"\n")
                await writer.drain()
            writer.close()
            await writer.wait_closed()

        backend = await asyncio.start_server(engine_server, "127.0.0.1", 0)
        reader, writer = await asyncio.open_connection("127.0.0.1", backend.sockets[0].getsockname()[1])
        rpc = EngineRpc(reader, writer, lambda _m: None)
        policy = LaunchPolicy(
            sandbox_mode="workspace-write",
            approval_policy="on-request",
            writable_roots=("/allowed",),
            network_access=False,
            exclude_tmpdir_env_var=True,
            exclude_slash_tmp=True,
        )
        session = PolicyGatewaySession(rpc, identity(os.getpid()), policy, {"userAgent": "test"})
        sock_dir = tmp_path / "gw"
        sock_dir.mkdir(mode=0o700)
        sock = sock_dir / "gw.sock"
        ingress = GatewayIngress(sock, identity(os.getpid()), session, on_disconnect=session.disconnect)
        client = await _connect(sock)
        try:

            async def call(rid: int, method: str, params: dict):
                await client.write_message({"id": rid, "method": method, "params": params})
                return json.loads(await asyncio.wait_for(client.read_message(), 5))

            assert (await call(1, "initialize", {}))["result"] == {"userAgent": "test"}
            await client.write_message({"method": "initialized"})
            opened = await call(2, "thread/start", {})
            assert opened["result"]["thread"]["id"] == "t1"

            for rid, (method, params) in enumerate(
                [
                    ("thread/compact/start", {"threadId": "t1"}),
                    ("review/start", {"threadId": "t1", "target": "uncommitted"}),
                    ("thread/shellCommand", {"threadId": "t1", "command": "echo hi"}),
                    ("thread/goal/set", {"threadId": "t1", "objective": "test"}),
                    ("thread/goal/get", {"threadId": "t1"}),
                    ("thread/goal/clear", {"threadId": "t1"}),
                    ("thread/backgroundTerminals/clean", {"threadId": "t1"}),
                    ("account/usage/read", {}),
                ],
                start=3,
            ):
                reply = await call(rid, method, params)
                assert "error" not in reply, (method, reply)

            switched = await call(20, "thread/start", {})
            assert "error" not in switched, switched
            assert switched["result"]["thread"]["id"] == "t2"
            assert switched["result"]["sandbox"] == ws_sandbox
            assert switched["result"]["approvalPolicy"] == "on-request"
            assert any(m == "thread/resume" and p.get("excludeTurns") is True for m, p in seen_calls)
        finally:
            client.close()
            await ingress.close()
            await rpc.close()
            backend.close()
            await backend.wait_closed()

    asyncio.run(exercise())


def test_given_unverified_policy_after_update_when_opening_thread_then_refuses(tmp_path):
    async def exercise():
        async def engine_server(reader, writer):
            while raw := await reader.readline():
                msg = json.loads(raw)
                method = msg["method"]
                if method == "config/read":
                    res = _base_config()
                elif method in {"thread/start", "thread/resume"}:
                    res = _thread_result("t1", {"type": "dangerFullAccess"}, approval="never")
                elif method == "thread/settings/update":
                    res = {}
                else:
                    res = {}
                writer.write(json.dumps({"id": msg["id"], "result": res}).encode() + b"\n")
                await writer.drain()
            writer.close()
            await writer.wait_closed()

        backend = await asyncio.start_server(engine_server, "127.0.0.1", 0)
        reader, writer = await asyncio.open_connection("127.0.0.1", backend.sockets[0].getsockname()[1])
        rpc = EngineRpc(reader, writer, lambda _m: None)
        policy = LaunchPolicy(sandbox_mode="read-only")
        session = PolicyGatewaySession(rpc, identity(os.getpid()), policy, {"userAgent": "test"})
        sock_dir = tmp_path / "gw"
        sock_dir.mkdir(mode=0o700)
        sock = sock_dir / "gw.sock"
        ingress = GatewayIngress(sock, identity(os.getpid()), session, on_disconnect=session.disconnect)
        client = await _connect(sock)
        try:
            await client.write_message({"id": 1, "method": "initialize", "params": {}})
            await client.read_message()
            await client.write_message({"method": "initialized"})
            await client.write_message({"id": 2, "method": "thread/resume", "params": {"threadId": "t1"}})
            reply = json.loads(await asyncio.wait_for(client.read_message(), 5))
            assert "error" in reply
            assert "does not match launch policy" in reply["error"]["message"]
        finally:
            client.close()
            await ingress.close()
            await rpc.close()
            backend.close()
            await backend.wait_closed()

    asyncio.run(exercise())


def test_given_auxiliary_readonly_thread_when_turn_mutates_policy_then_refused(tmp_path):
    async def exercise():
        ro = {"type": "readOnly", "networkAccess": False}

        async def engine_server(reader, writer):
            while raw := await reader.readline():
                msg = json.loads(raw)
                method = msg["method"]
                params = msg.get("params") or {}
                if method == "config/read":
                    res = _base_config("read-only")
                elif method == "thread/start":
                    if params.get("permissions") == ":read-only":
                        res = _thread_result("aux-1", ro, approval="never")
                    else:
                        res = _thread_result("main-1", ro, approval="on-request")
                elif method == "thread/resume":
                    res = _thread_result("main-1", ro, approval="on-request")
                else:
                    res = {"turn": {"id": "turn-1"}}
                writer.write(json.dumps({"id": msg["id"], "result": res}).encode() + b"\n")
                await writer.drain()
            writer.close()
            await writer.wait_closed()

        backend = await asyncio.start_server(engine_server, "127.0.0.1", 0)
        reader, writer = await asyncio.open_connection("127.0.0.1", backend.sockets[0].getsockname()[1])
        rpc = EngineRpc(reader, writer, lambda _m: None)
        session = PolicyGatewaySession(
            rpc, identity(os.getpid()), LaunchPolicy(sandbox_mode="read-only"), {"userAgent": "t"}
        )
        sock_dir = tmp_path / "gw"
        sock_dir.mkdir(mode=0o700)
        sock = sock_dir / "gw.sock"
        ingress = GatewayIngress(sock, identity(os.getpid()), session, on_disconnect=session.disconnect)
        client = await _connect(sock)
        try:

            async def call(rid: int, method: str, params: dict):
                await client.write_message({"id": rid, "method": method, "params": params})
                return json.loads(await asyncio.wait_for(client.read_message(), 5))

            await call(1, "initialize", {})
            await client.write_message({"method": "initialized"})
            assert (await call(2, "thread/start", {}))["result"]["thread"]["id"] == "main-1"
            aux = await call(3, "thread/start", {"permissions": ":read-only"})
            assert aux["result"]["thread"]["id"] == "aux-1"
            ok_turn = await call(4, "turn/start", {"threadId": "aux-1", "input": []})
            assert "error" not in ok_turn
            bad_turn = await call(
                5,
                "turn/start",
                {"threadId": "aux-1", "sandboxPolicy": {"type": "dangerFullAccess"}, "input": []},
            )
            assert "error" in bad_turn
            bad_cwd = await call(6, "turn/start", {"threadId": "aux-1", "cwd": "/other", "input": []})
            assert "error" in bad_cwd
        finally:
            client.close()
            await ingress.close()
            await rpc.close()
            backend.close()
            await backend.wait_closed()

    asyncio.run(exercise())


def test_given_poisoned_fence_when_later_turn_arrives_then_returns_clear_restart_message(tmp_path):
    async def exercise():
        ro = {"type": "readOnly", "networkAccess": False}
        drift = {"changed": False}

        async def engine_server(reader, writer):
            while raw := await reader.readline():
                msg = json.loads(raw)
                method = msg["method"]
                if method == "config/read":
                    res = _base_config("read-only")
                elif method == "thread/start":
                    res = _thread_result("main-1", ro)
                elif method == "thread/resume":
                    sb = {"type": "dangerFullAccess"} if drift["changed"] else ro
                    res = _thread_result("main-1", sb)
                else:
                    res = {"turn": {"id": "turn-1"}}
                writer.write(json.dumps({"id": msg["id"], "result": res}).encode() + b"\n")
                await writer.drain()
            writer.close()
            await writer.wait_closed()

        backend = await asyncio.start_server(engine_server, "127.0.0.1", 0)
        reader, writer = await asyncio.open_connection("127.0.0.1", backend.sockets[0].getsockname()[1])
        rpc = EngineRpc(reader, writer, lambda _m: None)
        session = PolicyGatewaySession(
            rpc, identity(os.getpid()), LaunchPolicy(sandbox_mode="read-only"), {"userAgent": "t"}
        )
        sock_dir = tmp_path / "gw"
        sock_dir.mkdir(mode=0o700)
        sock = sock_dir / "gw.sock"
        ingress = GatewayIngress(sock, identity(os.getpid()), session, on_disconnect=session.disconnect)
        client = await _connect(sock)
        try:

            async def call(rid: int, method: str, params: dict):
                await client.write_message({"id": rid, "method": method, "params": params})
                return json.loads(await asyncio.wait_for(client.read_message(), 5))

            await call(1, "initialize", {})
            await client.write_message({"method": "initialized"})
            await call(2, "thread/start", {})
            drift["changed"] = True
            first = await call(3, "turn/start", {"threadId": "main-1", "input": []})
            second = await call(4, "turn/start", {"threadId": "main-1", "input": []})
            assert "permission policy changed since launch" in first["error"]["message"]
            assert "restart this session" in second["error"]["message"]
        finally:
            client.close()
            await ingress.close()
            await rpc.close()
            backend.close()
            await backend.wait_closed()

    asyncio.run(exercise())


def test_given_cwd_dedup_and_thread_visualization_root_when_matching_sandbox_then_allows_only_expected_roots(
    tmp_path, monkeypatch
):
    from ai_cli.codex_policy_gateway import _sandbox_matches

    codex_home = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    viz_dir = str(codex_home / "visualizations" / "2026" / "12" / "07" / "thread-123")
    desired = {
        "type": "workspaceWrite",
        "writableRoots": ["/workspace", "/allowed"],
        "networkAccess": True,
        "excludeTmpdirEnvVar": True,
        "excludeSlashTmp": True,
    }
    actual_with_viz_and_dedup = {
        "type": "workspaceWrite",
        "writableRoots": [viz_dir, "/allowed"],
        "networkAccess": True,
        "excludeTmpdirEnvVar": True,
        "excludeSlashTmp": True,
    }
    assert _sandbox_matches(actual_with_viz_and_dedup, desired, "/workspace", "thread-123")

    wrong_thread_viz = str(codex_home / "visualizations" / "2026" / "12" / "07" / "other-thread")
    assert not _sandbox_matches(
        {**desired, "writableRoots": [wrong_thread_viz, "/allowed"]},
        desired,
        "/workspace",
        "thread-123",
    )
    assert not _sandbox_matches(
        {**desired, "writableRoots": ["/unexpected", "/allowed"]},
        desired,
        "/workspace",
        "thread-123",
    )
