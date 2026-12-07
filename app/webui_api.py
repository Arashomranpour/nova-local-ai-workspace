"""UI-agnostic backend for the glass web UI: chat runs, event bus, confirmations, settings, calendar, insights.
Every public method takes/returns JSON-able data, so it is served over the local HTTP bridge (webui_server) and unit-tested directly."""
import json
import threading
import time
from datetime import date

import calendar_tools as cal
import guardrails
import main as h


class EventBus:
    def __init__(self, keep=3000):
        self.items, self.cv, self.n, self.keep = [], threading.Condition(), 0, keep

    def emit(self, type_, **data):
        with self.cv:
            self.n += 1; self.items.append({"id": self.n, "type": type_, **data})
            if len(self.items) > self.keep: del self.items[: len(self.items) - self.keep]
            self.cv.notify_all()

    def wait(self, after, timeout=15):
        with self.cv:
            if not any(e["id"] > after for e in self.items[-1:]): self.cv.wait(timeout)
            return [e for e in self.items if e["id"] > after]


class Api:
    def __init__(self, harness=h, agent_factory=None):
        self.h = harness; self.agent_factory = agent_factory or (lambda: harness.build_agent())
        self.bus = EventBus(); self.run_id = 0; self.busy = False; self.cancel = None; self.holder = {}
        self.messages = [{"role": "system", "content": harness.SYSTEM}]
        self.confirms, self._cid, self.window = {}, 0, None
        self.tokens = {"session": 0, "cost": 0.0}
        harness.CONFIRM_CALLBACK = self._confirm

    # ------------------------------------------------------------ chat
    def send(self, text):
        text = (text or "").strip()
        if not text: return {"ok": False, "error": "Empty message."}
        if self.busy: return {"ok": False, "error": "Already working on a reply."}
        self.run_id += 1; rid = self.run_id; self.cancel = threading.Event(); self.holder = {}; self.busy = True
        self.bus.emit("user", rid=rid, text=text); self.bus.emit("busy", value=True)
        threading.Thread(target=self._worker, args=(text, rid, self.cancel, self.holder), daemon=True).start()
        return {"ok": True, "rid": rid}

    def _worker(self, text, rid, cancel, holder):
        def on_event(kind, info):
            if rid != self.run_id: return
            if kind == "token": self.bus.emit("token", rid=rid, text=info)
            elif kind == "stream_reset": self.bus.emit("stream_reset", rid=rid)
            elif kind == "tool_start": self.bus.emit("tool_start", rid=rid, tool=info)
            elif kind == "tool_end": self.bus.emit("tool_end", rid=rid, **json.loads(info))
            elif kind == "usage": self.bus.emit("usage", rid=rid, **json.loads(info))
            elif kind in ("plan", "guard"): self.bus.emit("note", rid=rid, kind=kind, text=info)
        try:
            res = self.agent_factory().run([m for m in self.messages if m.get("role") != "system"], text, cancel, holder, on_event=on_event)
            if cancel.is_set() or rid != self.run_id: return
            for n in res.notes: self.bus.emit("note", rid=rid, kind="note", text=n)
            tokens = res.prompt_tokens + res.completion_tokens
            self.tokens["session"] += tokens; self.tokens["cost"] += res.cost_usd
            self.bus.emit("assistant", rid=rid, text=res.reply, route=res.route, model_calls=res.model_calls, tokens=tokens, cost=res.cost_usd, trace=res.trace_id)
            if not (res.messages[-1].get("role") == "assistant" and res.messages[-1].get("content") == res.reply): res.messages.append({"role": "assistant", "content": res.reply})
            self.messages = res.messages
        except Exception as exc:
            if not cancel.is_set() and rid == self.run_id: self.bus.emit("error", rid=rid, text=str(exc))
        finally:
            if rid == self.run_id: self.busy = False; self.bus.emit("busy", value=False)

    def _abort(self):
        if self.cancel is not None: self.cancel.set()
        resp = self.holder.get("response") if self.holder else None
        if resp is not None:
            try: resp.close()
            except Exception: pass
        self.run_id += 1; self.busy = False
        for c in list(self.confirms.values()): c["ok"] = False; c["ev"].set()

    def stop(self):
        if not self.busy: return {"ok": True}
        self._abort(); self.bus.emit("stopped"); self.bus.emit("busy", value=False); return {"ok": True}

    def clear(self):
        self._abort(); self.messages = [{"role": "system", "content": self.h.SYSTEM}]; self.tokens = {"session": 0, "cost": 0.0}
        self.bus.emit("cleared"); self.bus.emit("busy", value=False); return {"ok": True}

    # ------------------------------------------------------------ confirmations (modal in the UI)
    def _confirm(self, prompt):
        self._cid += 1; cid = self._cid; c = {"ev": threading.Event(), "ok": False}; self.confirms[cid] = c
        self.bus.emit("confirm", cid=cid, prompt=prompt)
        c["ev"].wait(300); self.confirms.pop(cid, None); return c["ok"]

    def confirm_reply(self, cid, approved):
        c = self.confirms.get(int(cid))
        if not c: return {"ok": False, "error": "No such confirmation."}
        c["ok"] = bool(approved); c["ev"].set(); return {"ok": True}

    # ------------------------------------------------------------ state / model
    def state(self):
        d = cal.describe(date.today())
        try: models = self.h.get_ollama_models(); err = ""
        except Exception as exc: models, err = [], str(exc)
        try: gm = self.h.gmail_status()
        except Exception as exc: gm = {"connected": False, "error": str(exc)}
        return {"provider": self.h.ACTIVE_PROVIDER, "ollama_model": self.h.MODEL, "groq_model": self.h.GROQ_MODEL, "groq_key": bool(self.h.groq_keys()), "groq_keys": self.h.groq_keys_status(), "groq_backup_enabled": bool(self.h.CONFIG.get("groq_backup_enabled", True)),
                "ollama_models": models, "ollama_error": err, "gmail": gm, "busy": self.busy, "today": d, "tokens": self.tokens,
                "guard": guardrails.merged(self.h.CONFIG.get("guardrails", {}))["enabled"], "telegram_running": self.h.telegram_running(),
                "mcp": self.h.MCP.status(), "last_event": self.bus.n, "workspace": str(self.h.WORKSPACE)}

    def set_model(self, provider, model):
        try:
            if provider == "ollama":
                if model not in self.h.get_ollama_models(): return {"ok": False, "error": f"{model} is not installed in Ollama."}
                self.h.set_model(model)
            else:
                self.h.set_groq_model(model)
                if not self.h.groq_keys(): return {"ok": False, "error": "Add your Groq API key in Settings > Model first."}
            self.h.set_provider(provider); return {"ok": True}
        except Exception as exc: return {"ok": False, "error": str(exc)}

    def save_groq(self, key="", model="", backup_key="", backup_enabled=None):
        try:
            if key and key.strip(): self.h.set_groq_key(key, "primary")
            if backup_key and backup_key.strip(): self.h.set_groq_key(backup_key, "backup")
            if model and model.strip(): self.h.set_groq_model(model)
            if backup_enabled is not None: self.h.set_groq_backup_enabled(backup_enabled)
            return {"ok": True, "keys": self.h.groq_keys_status()}
        except Exception as exc: return {"ok": False, "error": str(exc)}

    def groq_remove_key(self, slot):
        return self._try(self.h.set_groq_key, "", slot)

    def groq_test_key(self, slot): return self.h.test_groq_key(slot)

    def groq_reset_cooldowns(self):
        from providers import KeyHealth
        KeyHealth.clear(); return {"ok": True, "keys": self.h.groq_keys_status()}

    # ------------------------------------------------------------ settings
    def settings(self):
        import proactive
        import telegram_bot
        tg = self.h.CONFIG.get("telegram", {})
        return {"guardrails": guardrails.merged(self.h.CONFIG.get("guardrails", {})), "guard_actions": list(guardrails.ACTIONS),
                "proactive": proactive.merged(self.h.CONFIG.get("proactive", {})),
                "telegram": {"token_saved": bool(self.h.os.getenv("TELEGRAM_BOT_TOKEN")), "allowed_ids": ", ".join(str(i) for i in tg.get("allowed_user_ids", [])), "enabled": bool(tg.get("enabled", False)),
                             "daily_token_limit": tg.get("daily_token_limit", 60000), "turn_token_budget": tg.get("turn_token_budget", 8000), "context_tokens": tg.get("context_tokens", 3000),
                             "stream_replies": tg.get("stream_replies", True), "quick_buttons": tg.get("quick_buttons", True),
                             "policy": {label: {**telegram_bot.DEFAULT_TG_POLICY, **tg.get("tool_policy", {})}.get(tools[0], "deny") for label, tools in telegram_bot.TOOL_GROUPS.items()}, "running": self.h.telegram_running()},
                "mcp": self.h.load_mcp_config(), "tray": self.h.CONFIG.get("tray", {"enabled": True, "close_to_tray": True})}

    def _try(self, fn, *a):
        try:
            r = fn(*a); return r if isinstance(r, dict) and "ok" in r else {"ok": True}
        except Exception as exc: return {"ok": False, "error": str(exc)}

    def guard_save(self, cfg): return self._try(self.h.save_guardrail_settings, cfg)
    def guard_check(self, text): return self._try(lambda: {"ok": True, **self.h.guard_check_text(text or "")})

    def guard_log(self):
        try: rows = [json.loads(line) for line in guardrails.EVENTS_PATH.read_text(encoding="utf-8").splitlines()[-300:]]
        except OSError: rows = []
        return {"ok": True, "events": rows[::-1]}

    def proactive_save(self, cfg): return self._try(self.h.save_proactive_settings, cfg)
    def proactive_status(self): return {"ok": True, **self.h.proactive_status()}
    def proactive_test(self, kind): return self.h.proactive_test(kind)

    def telegram_save(self, f, action=None):
        import telegram_bot
        try:
            policy = {t: v for label, tools in telegram_bot.TOOL_GROUPS.items() for t in tools for v in [f["policy"].get(label, "deny")]}
            self.h.save_telegram_settings(f.get("token", ""), f.get("allowed_ids", ""), bool(f.get("enabled")), int(f.get("daily_token_limit") or 0), int(f.get("turn_token_budget") or 0),
                                          int(f.get("context_tokens") or 0), policy, bool(f.get("stream_replies", True)), bool(f.get("quick_buttons", True)))
            if action == "start": self.h.start_telegram()
            elif action == "stop": self.h.stop_telegram()
            return {"ok": True, "running": self.h.telegram_running()}
        except Exception as exc: return {"ok": False, "error": str(exc)}

    def telegram_test(self, token=""): return self.h.telegram_test(token or None)
    def telegram_detect(self, token=""): return self.h.telegram_detect_ids(token or None)
    def telegram_activity(self): return {"ok": True, "events": list(self.h.telegram_activity())[-40:][::-1], "running": self.h.telegram_running()}

    def mcp_save(self, config):
        try:
            self.h.save_mcp_config(config); r = self.h.start_mcp(); return {"ok": True, "servers": r.get("servers", r)}
        except Exception as exc: return {"ok": False, "error": str(exc)}

    def mcp_status(self):
        out = []
        schemas = self.h.MCP.tool_schemas()
        for name, info in self.h.MCP.status().items():
            tools = [{"name": t["function"]["name"].split("__", 2)[2], "auto": bool(self.h.MCP.is_read_only(t["function"]["name"]))} for t in schemas if t["function"]["name"].startswith(f"mcp__{name}__")]
            out.append({"name": name, **info, "tool_list": tools})
        return {"ok": True, "servers": out}

    # ------------------------------------------------------------ insights
    def traces(self, limit=60):
        import tracing
        rows = []
        for tid, spans in reversed(list(tracing.load_traces().items())[-limit:]):
            s = tracing.summarize(spans); rows.append({"id": tid, "when": time.strftime("%m-%d %H:%M:%S", time.localtime(s["start"])), **{k: s[k] for k in ("route", "duration_ms", "model_calls", "tool_calls", "tokens", "errors", "input")}})
        return {"ok": True, "traces": rows}

    def trace_detail(self, tid):
        import tracing
        spans = tracing.load_traces().get(tid, [])
        return {"ok": bool(spans), "spans": [{"name": s["name"], "ms": s.get("duration_ms", 0), "attrs": {k: str(v)[:200] for k, v in s["attrs"].items() if k in ("tool", "provider", "model", "route", "prompt_tokens", "completion_tokens", "ok", "error", "policy")}, "parent": s["parent_id"], "id": s["span_id"]} for s in spans]}

    def usage(self):
        import tracing
        days = {}
        for spans in tracing.load_traces().values():
            s = tracing.summarize(spans); r = days.setdefault(time.strftime("%Y-%m-%d", time.localtime(s["start"])), {"turns": 0, "tokens": 0, "tools": 0, "errors": 0})
            r["turns"] += 1; r["tokens"] += s["tokens"]; r["tools"] += s["tool_calls"]; r["errors"] += s["errors"]
        return {"ok": True, "days": [{"day": d, **days[d]} for d in sorted(days, reverse=True)[:60]]}

    # ------------------------------------------------------------ live prices
    def prices(self, base="toman", refresh=False):
        import rates
        svc = rates.service(lambda: h.CONFIG.get("rates", {}))
        try:
            svc.refresh(force=bool(refresh))
            return svc.snapshot(base)
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------ calendar
    def cal_month(self, calendar="gregorian", year=None, month=None, selected=None):
        today = date.today()
        if year is None or month is None:
            year, month = (cal.to_persian(today)[:2] if calendar == "persian" else (today.year, today.month))
        title, head, weeks = cal.month_grid(int(year), int(month), calendar)
        flat = [d for w in weeks for _, d in w if d]
        marks = {}
        for e in cal.events_between(flat[0], flat[-1]): marks.setdefault(e["date"], []).append({"title": e["title"], "holiday": not e["id"]})
        cells = [[None if d is None else {"label": lbl, "iso": d.isoformat(), "other": (cal.describe(d)["persian"][8:].lstrip("0") if calendar == "gregorian" else str(d.day)), "today": d == today, "marks": marks.get(d.isoformat(), [])} for lbl, d in w] for w in weeks]
        return {"ok": True, "title": title, "head": head, "weeks": cells, "year": int(year), "month": int(month), "calendar": calendar}

    def cal_day(self, iso):
        d = date.fromisoformat(iso)
        return {"ok": True, "info": cal.describe(d), "events": cal.events_between(d, d)}

    def cal_add(self, title, day, time_="", calendar="gregorian", repeat="none", notes=""): return cal.add_event(title, day, time_, calendar, repeat, notes)
    def cal_delete(self, event_id): return cal.delete_event(event_id)
    def cal_convert(self, day, from_calendar="gregorian"): return cal.convert(day, from_calendar)

    # ------------------------------------------------------------ actions
    def pick_folder(self):
        w = self.window
        if w is None: return {"ok": False, "error": "No native window: type the folder path instead."}
        try:
            import webview
            r = w.create_file_dialog(webview.FOLDER_DIALOG)
            return {"ok": bool(r), "path": r[0] if r else ""}
        except Exception as exc: return {"ok": False, "error": str(exc)}

    def organize(self, directory):
        if self.busy: return {"ok": False, "error": "Busy."}
        self.busy = True; self.bus.emit("busy", value=True); rid = self.run_id
        def work():
            try: self.bus.emit("tool_result", title="Organize folder", result=self.h.organize_folder(directory))
            except Exception as exc: self.bus.emit("error", rid=rid, text=str(exc))
            finally: self.busy = False; self.bus.emit("busy", value=False)
        threading.Thread(target=work, daemon=True).start(); return {"ok": True}

    def undo_organize(self): return {"ok": True, "result": self.h.undo_last_organize()}

    def gmail_connect(self):
        from gmail_service import connect_gmail
        threading.Thread(target=lambda: self.bus.emit("tool_result", title="Gmail", result=connect_gmail()), daemon=True).start(); return {"ok": True}
