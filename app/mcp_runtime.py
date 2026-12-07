"""Minimal MCP client runtime: launch stdio servers, discover tools, execute calls, trace.

Sync API for the Tk app; all MCP I/O runs on one background asyncio loop.
Each server lives in a single task (required by anyio cancel scopes) and
serves tool calls from an asyncio.Queue.
"""
import asyncio
import json
import os
import shutil
import sys
import threading
import time

PREFIX = "mcp__"
SEP = "__"
from paths import DATA_DIR
TRACE_PATH = DATA_DIR / "mcp_trace.jsonl"
MAX_RESULT_CHARS = 20000


def _trace(event: dict):
    try:
        TRACE_PATH.parent.mkdir(exist_ok=True)
        event = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **event}
        with TRACE_PATH.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in name)


class _Server:
    def __init__(self, name, cfg):
        self.name, self.cfg = name, cfg
        self.auto_approve = set(cfg.get("autoApprove") or [])   # tools that never need a confirmation prompt
        self.status = "starting"  # starting | ready | error | stopped
        self.error = ""
        self.tools = []  # raw MCP Tool objects
        self.queue = None
        self.task = None
        self.ready = None  # asyncio.Event

    async def run(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        cmd = self.cfg.get("command", "")
        resolved = sys.executable if cmd == "{python}" else (shutil.which(cmd) or cmd)   # {python}: this app's interpreter (venv-safe)
        env = {**os.environ, **{k: str(v) for k, v in (self.cfg.get("env") or {}).items()}}
        params = StdioServerParameters(command=resolved, args=[str(a) for a in self.cfg.get("args", [])], env=env)
        try:
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await asyncio.wait_for(session.initialize(), 60)
                    self.tools = list((await session.list_tools()).tools)
                    self.status = "ready"
                    _trace({"event": "server_ready", "server": self.name, "tools": [t.name for t in self.tools]})
                    self.ready.set()
                    while True:
                        item = await self.queue.get()
                        if item is None:
                            break
                        tool, args, fut, timeout = item
                        try:
                            res = await asyncio.wait_for(session.call_tool(tool, arguments=args), timeout)
                            if not fut.done():
                                fut.set_result(res)
                        except Exception as exc:  # timeout or transport error
                            if not fut.done():
                                fut.set_exception(exc)
        except BaseException as exc:
            if self.status != "stopped":
                self.status, self.error = "error", f"{type(exc).__name__}: {exc}"
                _trace({"event": "server_error", "server": self.name, "error": self.error})
        finally:
            if self.status != "error":
                self.status = "stopped"
            self.ready.set()


class McpRuntime:
    def __init__(self):
        self._loop = None
        self._thread = None
        self._servers = {}

    # -- lifecycle ---------------------------------------------------------
    def _ensure_loop(self):
        if self._loop:
            return
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True, name="mcp-loop")
        self._thread.start()

    def _submit(self, coro):
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    def start(self, config: dict, wait: float = 60):
        """Start every enabled server in config['mcpServers'] (restarts if already running)."""
        self.stop()
        try:
            import mcp  # noqa: F401
        except ImportError:
            _trace({"event": "error", "error": "mcp package not installed"})
            return {"ok": False, "error": "Install the MCP SDK: pip install mcp"}
        self._ensure_loop()
        servers = {n: c for n, c in (config.get("mcpServers") or {}).items() if c.get("enabled") and c.get("command")}

        async def launch():
            for name, cfg in servers.items():
                s = _Server(_safe(name), cfg)
                s.queue, s.ready = asyncio.Queue(), asyncio.Event()
                s.task = asyncio.ensure_future(s.run())
                self._servers[s.name] = s
            await asyncio.gather(*(asyncio.wait_for(s.ready.wait(), wait) for s in self._servers.values()), return_exceptions=True)

        self._submit(launch()).result(wait + 5)
        return {"ok": True, "servers": self.status()}

    def stop(self):
        if not self._loop or not self._servers:
            self._servers = {}
            return

        async def shutdown():
            for s in self._servers.values():
                s.status = "stopped"
                if s.queue:
                    s.queue.put_nowait(None)
            await asyncio.gather(*(asyncio.wait_for(s.task, 5) for s in self._servers.values() if s.task), return_exceptions=True)

        try:
            self._submit(shutdown()).result(15)
        finally:
            self._servers = {}

    def status(self):
        return {n: {"status": s.status, "error": s.error, "tools": len(s.tools)} for n, s in self._servers.items()}

    # -- tools -------------------------------------------------------------
    def tool_schemas(self):
        """OpenAI/Ollama function-calling schemas, names prefixed mcp__<server>__<tool>."""
        out = []
        for s in self._servers.values():
            if s.status != "ready":
                continue
            for t in s.tools:
                schema = getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {"type": "object", "properties": {}}
                out.append({"type": "function", "function": {
                    "name": f"{PREFIX}{s.name}{SEP}{_safe(t.name)}"[:64],
                    "description": f"[MCP:{s.name}] {t.description or t.name}"[:1000],
                    "parameters": schema}})
        return out

    def _resolve(self, full_name):
        for s in self._servers.values():
            for t in s.tools:
                if f"{PREFIX}{s.name}{SEP}{_safe(t.name)}"[:64] == full_name:
                    return s, t
        return None, None

    def is_mcp_tool(self, name):
        return isinstance(name, str) and name.startswith(PREFIX)

    def is_read_only(self, name):
        s, t = self._resolve(name)
        if t is not None and t.name in s.auto_approve:
            return True
        ann = getattr(t, "annotations", None) if t else None
        if not ann:
            return False
        return bool(getattr(ann, "read_only_hint", None) or getattr(ann, "readOnlyHint", None))

    def call(self, full_name, args, timeout=60):
        s, t = self._resolve(full_name)
        if not s:
            return {"ok": False, "error": f"Unknown MCP tool: {full_name}"}
        if s.status != "ready":
            return {"ok": False, "error": f"MCP server '{s.name}' is {s.status}: {s.error}"}
        t0 = time.time()
        fut = asyncio.run_coroutine_threadsafe(self._enqueue(s, t.name, args or {}, timeout), self._loop)
        try:
            res = fut.result(timeout + 5)
            is_err = bool(getattr(res, "is_error", getattr(res, "isError", False)))
            parts = []
            for block in getattr(res, "content", []) or []:
                parts.append(getattr(block, "text", None) or f"[{getattr(block, 'type', 'content')} omitted]")
            text = "\n".join(parts)[:MAX_RESULT_CHARS]
            try:                        # many servers return JSON as text: pass it on as data, not as a re-escaped string
                parsed = json.loads(text) if text[:1] in "{[" else text
            except ValueError:
                parsed = text
            out = {"ok": not is_err, "result": parsed}
        except Exception as exc:
            out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        _trace({"event": "tool_call", "tool": full_name, "args": args, "ok": out["ok"],
                "latency_ms": int((time.time() - t0) * 1000), "result_preview": str(out.get("result") or out.get("error"))[:300]})
        return out

    async def _enqueue(self, server, tool, args, timeout):
        fut = asyncio.get_running_loop().create_future()
        await server.queue.put((tool, args, fut, timeout))
        return await fut


RUNTIME = McpRuntime()
