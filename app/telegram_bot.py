"""Telegram front end for the agent (long polling, plain HTTPS via `requests`; no extra dependency).

Security model
  * Only user ids in `allowed_user_ids` are served, and only in private chats. Anyone else gets their numeric id
    (so you can add yourself) and nothing else - the agent is never invoked for them.
  * Risky tools are denied by default over Telegram (config: telegram.tool_policy). Tools that need approval
    show Approve/Deny inline buttons; no answer within 120 s = deny.
  * Stale updates (> 5 min old, e.g. queued while the PC was off) are ignored so old commands never replay.
Groq-friendly: direct routes (weather, salary) cost no tokens, per-turn and per-user daily token budgets, small context window,
provider 429s are retried with Retry-After and reported politely.

Run headless:  python app/telegram_bot.py        (or enable it in Settings -> Telegram inside the desktop app)
"""
import json
import threading
import time
from collections import deque
from datetime import date

import requests

from paths import DATA_DIR
from providers import Cancelled

API = "https://api.telegram.org"
MAX_LEN = 4096
STALE_SECONDS = 300
CONFIRM_TIMEOUT = 120
USAGE_PATH = DATA_DIR / "telegram_usage.json"

# Denied over Telegram unless the user opts in via config telegram.tool_policy.
DEFAULT_TG_POLICY = {"organize_folder": "deny", "organize_pdfs": "deny", "write_file": "deny", "undo_last_organize": "deny",
                     "run_python": "deny", "index_documents": "deny", "read_file": "deny", "list_files": "deny",
                     "create_gmail_draft": "ask"}

# UI groups -> tool names (used by Settings -> Telegram)
TOOL_GROUPS = {
    "Read files (list/read)": ["list_files", "read_file"],
    "Write files": ["write_file"],
    "Organize folders": ["organize_folder", "organize_pdfs"],
    "Undo organize": ["undo_last_organize"],
    "Run Python (sandbox)": ["run_python"],
    "Index documents": ["index_documents"],
    "Gmail drafts": ["create_gmail_draft"],
}

HELP = ("Commands:\n/help - this message\n/clear - forget this conversation\n/status - model and token usage today\n"
        "/plan <goal> - plan, execute and verify a multi-step task\n/docs <question> - answer from your indexed documents (with citations)\n"
        "Or just ask: 'weather in Lisbon', 'net salary on 45k in Spain', 'triage my inbox'.")


class TelegramError(RuntimeError):
    pass


class TelegramClient:
    def __init__(self, token, session=None):
        self.token, self.session = token, session or requests.Session()

    def _clean(self, text):
        return str(text).replace(self.token, "[TOKEN]") if self.token else str(text)

    def call(self, method, timeout=15, **params):
        try:
            r = self.session.post(f"{API}/bot{self.token}/{method}", json=params, timeout=timeout)
            data = r.json()
        except (requests.RequestException, ValueError) as exc:        # exception text contains the URL, i.e. the token
            raise TelegramError(self._clean(f"{method} failed: {type(exc).__name__}: {exc}")) from None
        if not data.get("ok"):
            if data.get("error_code") == 429:
                time.sleep(min(float((data.get("parameters") or {}).get("retry_after", 1)), 30))
            raise TelegramError(self._clean(f"{method}: {data.get('description')}"))
        return data["result"]

    def get_updates(self, offset, timeout):
        try:
            r = self.session.post(f"{API}/bot{self.token}/getUpdates", json={"offset": offset, "timeout": timeout, "allowed_updates": ["message", "callback_query"]}, timeout=timeout + 10)
            data = r.json()
        except (requests.RequestException, ValueError) as exc:
            raise TelegramError(self._clean(f"getUpdates failed: {type(exc).__name__}: {exc}")) from None
        if not data.get("ok"):
            raise TelegramError(self._clean(f"getUpdates: {data.get('description')}"))
        return data["result"]


def chunk_message(text, limit=MAX_LEN):
    text = text or "(empty)"
    out = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        cut = cut if cut > limit // 2 else limit
        out.append(text[:cut]); text = text[cut:].lstrip("\n")
    return out + [text]


class UsageTracker:
    def __init__(self, path=USAGE_PATH):
        self.path, self.lock = path, threading.Lock()

    def _load(self):
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return d if d.get("day") == str(date.today()) else {"day": str(date.today()), "users": {}}

    def used(self, uid):
        return self._load()["users"].get(str(uid), 0)

    def add(self, uid, tokens):
        with self.lock:
            d = self._load(); d["users"][str(uid)] = d["users"].get(str(uid), 0) + int(tokens)
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True); self.path.write_text(json.dumps(d), encoding="utf-8")
            except OSError:
                pass



class LiveMessage:
    """One Telegram message that is edited as the answer streams in (throttled to respect Telegram's edit limits)."""
    CURSOR = " ▌"

    def __init__(self, client, chat_id, interval=1.5, stream=True, clock=time.monotonic):
        self.client, self.chat_id, self.interval, self.stream, self.clock = client, chat_id, max(0.2, float(interval)), stream, clock
        self.mid, self.text, self.shown, self.last, self.lock = None, "", "", -1e9, threading.Lock()

    def _push(self, text, force=False):
        text = text if len(text) <= MAX_LEN else text[: MAX_LEN - 1] + "…"
        if text == self.shown: return
        now = self.clock()
        if not force and now - self.last < self.interval: return
        self.last = now
        try:
            if self.mid is None: self.mid = self.client.call("sendMessage", chat_id=self.chat_id, text=text)["message_id"]
            else: self.client.call("editMessageText", chat_id=self.chat_id, message_id=self.mid, text=text)
            self.shown = text
        except TelegramError as exc:
            if "not modified" in str(exc): self.shown = text

    def token(self, delta):
        if not self.stream: return
        with self.lock:
            self.text += delta
            self._push(self.text + self.CURSOR, force=self.mid is None)    # first token appears immediately

    def reset(self):
        with self.lock:
            self.text = ""; self._push("⚙ working…", force=True)

    def status(self, text):
        with self.lock:
            self.text = ""; self._push(text, force=True)

    def finish(self, final):
        with self.lock:
            parts = chunk_message(final)
            if self.mid is None:
                for p in parts: self.client.call("sendMessage", chat_id=self.chat_id, text=p)
                return
            self._push(parts[0], force=True)
            for p in parts[1:]: self.client.call("sendMessage", chat_id=self.chat_id, text=p)

    def discard(self):
        with self.lock:
            if self.mid is not None:
                try: self.client.call("deleteMessage", chat_id=self.chat_id, message_id=self.mid)
                except TelegramError: pass
                self.mid = None


QUICK = {"brief": "📋 Today's brief", "triage": "📬 Triage inbox", "weather": "🌤 Weather", "salary": "💶 Net salary", "status": "📊 Status", "clear": "🧹 Clear chat"}
KEYBOARD = {"keyboard": [[{"text": QUICK["brief"]}, {"text": QUICK["triage"]}], [{"text": QUICK["weather"]}, {"text": QUICK["salary"]}],
                         [{"text": QUICK["status"]}, {"text": QUICK["clear"]}]], "resize_keyboard": True, "is_persistent": True}


def parse_salary(text):
    """'Spain 45000' / 'uk 50k' / 'Germany 62,000' -> (country, gross) or None."""
    import re, tax_engine
    m = re.match(r"\s*([A-Za-z ]+?)\s+(\d[\d.,]*)\s*(k)?\s*$", text or "", re.I)
    if not m: return None
    country = {"uk": "United Kingdom", "gb": "United Kingdom", "britain": "United Kingdom"}.get(m.group(1).strip().lower(), m.group(1).strip().title())
    if country not in tax_engine.SUPPORTED: return None
    num = float(m.group(2).replace(",", ""))
    return country, num * (1000 if m.group(3) else 1)


class TelegramBot:
    def __init__(self, client, agent_factory, allowed_ids, usage=None, daily_token_limit=0, history_messages=16, min_interval=1.0, status_fn=None,
                 stream=True, stream_interval=1.5, quick_buttons=True, default_location="", brief_fn=None, scheduler=None):
        """agent_factory(toolbox_wrapper) -> Agent. allowed_ids: iterable of ints."""
        self.client, self.agent_factory = client, agent_factory
        self.allowed = {int(i) for i in allowed_ids}
        self.usage, self.limit, self.hist_n, self.min_interval = usage or UsageTracker(), int(daily_token_limit), history_messages, min_interval
        self.status_fn = status_fn or (lambda: "")
        self.stream, self.stream_interval, self.quick_buttons, self.default_location = stream, stream_interval, quick_buttons, default_location
        self.brief_fn, self.scheduler, self.awaiting = brief_fn, scheduler, {}
        self.history, self.busy, self.last_msg, self.pending, self.cancels = {}, set(), {}, {}, {}
        self.seen = deque(maxlen=500); self.log = deque(maxlen=100); self.lock = threading.Lock(); self.stop_event = threading.Event(); self.threads = []

    def note(self, kind, uid, detail=""):
        self.log.append({"t": time.strftime("%H:%M:%S"), "kind": kind, "user": uid, "detail": detail[:120]})

    # ---- plumbing ---------------------------------------------------------
    def send(self, chat_id, text, **kw):
        last = None
        for part in chunk_message(text):
            last = self.client.call("sendMessage", chat_id=chat_id, text=part, **kw)
        return last

    def send_to_all(self, text):
        for uid in self.allowed:
            try: self.send(uid, text)
            except TelegramError as exc: self.note("error", uid, str(exc))

    def run(self):
        if self.scheduler and not getattr(self, "_sched_thread", None):
            self._sched_thread = threading.Thread(target=self.scheduler.run, daemon=True, name="proactive"); self._sched_thread.start()
        offset = None
        while not self.stop_event.is_set():
            try:
                for u in self.client.get_updates(offset, 25):
                    offset = u["update_id"] + 1
                    self.handle_update(u)
            except TelegramError as exc:
                print("[telegram]", exc)
                self.stop_event.wait(5)

    def stop(self):
        self.stop_event.set()
        if self.scheduler: self.scheduler.stop()
        for ev in list(self.cancels.values()): ev.set()

    def wait_idle(self, timeout=10):
        for t in list(self.threads): t.join(timeout)

    # ---- updates ----------------------------------------------------------
    def handle_update(self, u):
        if u.get("update_id") in self.seen:
            return
        self.seen.append(u.get("update_id"))
        if "callback_query" in u:
            return self._callback(u["callback_query"])
        m = u.get("message")
        if not m or not m.get("text"):
            return
        chat, user = m["chat"], m.get("from", {})
        if chat.get("type") != "private":
            return                                              # never answer in groups/channels
        if time.time() - m.get("date", time.time()) > STALE_SECONDS:
            return
        uid = user.get("id")
        if uid not in self.allowed:
            self.note("blocked", uid, (user.get("first_name") or "") + " " + (user.get("username") or ""))
            self.send(chat["id"], f"Not authorised. Your Telegram user id is {uid}. Add it to telegram.allowed_user_ids in config.json to use this bot.")
            return
        text = m["text"].strip()
        cmd = text.lower().split("@")[0]
        kb = {"reply_markup": KEYBOARD} if self.quick_buttons else {}
        if cmd in ("/start", "/help", "/menu"):
            self.awaiting.pop(chat["id"], None)
            return self.send(chat["id"], "Local AI Workspace bot.\n\n" + HELP, **kb)
        if cmd == "/hide":
            return self.send(chat["id"], "Buttons hidden. /menu brings them back.", reply_markup={"remove_keyboard": True})
        if cmd == "/clear" or text == QUICK["clear"]:
            self.history.pop(chat["id"], None); self.awaiting.pop(chat["id"], None); return self.send(chat["id"], "Conversation cleared.")
        if cmd == "/status" or text == QUICK["status"]:
            return self.send(chat["id"], f"{self.status_fn()}\nTokens used today: {self.usage.used(uid)}" + (f" / {self.limit}" if self.limit else " (no limit)"))
        if cmd == "/cancel":
            ev = self.cancels.get(chat["id"])
            if ev: ev.set()
            return self.send(chat["id"], "Cancelling…" if ev else "Nothing to cancel.")
        # ---- quick actions (cost no tokens unless they fall through to the model) ----
        if text == QUICK["brief"]:
            if not self.brief_fn: return self.send(chat["id"], "Morning brief is not available.")
            def brief(cid=chat["id"]):
                try: self.send(cid, self.brief_fn())
                except Exception as exc: self.send(cid, "Brief failed: " + self.client._clean(str(exc))[:300])
            th = threading.Thread(target=brief, daemon=True); self.threads.append(th); return th.start()     # don't block polling on network calls
        if text == QUICK["triage"]: text = "triage my inbox"
        elif text == QUICK["weather"]:
            loc = self.default_location() if callable(self.default_location) else self.default_location
            if loc: text = f"weather in {loc}"
            else:
                self.awaiting[chat["id"]] = "weather"; return self.send(chat["id"], "Which city?")
        elif text == QUICK["salary"]:
            self.awaiting[chat["id"]] = "salary"
            return self.send(chat["id"], "Send: <country> <gross per year>, e.g. 'Spain 45000' or 'UK 50k'. Countries: Spain, Germany, United Kingdom, Ireland.")
        elif self.awaiting.get(chat["id"]) == "weather": text = f"weather in {text}"; self.awaiting.pop(chat["id"])
        elif self.awaiting.get(chat["id"]) == "salary":
            self.awaiting.pop(chat["id"]); parsed = parse_salary(text)
            if not parsed: return self.send(chat["id"], "Couldn't read that. Try 'Spain 45000'.")
            text = f"net salary on {parsed[1]:.0f} in {parsed[0]}"
        now = time.time()
        if now - self.last_msg.get(uid, 0) < self.min_interval:
            return self.send(chat["id"], "Slow down a little.")
        self.last_msg[uid] = now
        import router as _router
        if self.limit and self.usage.used(uid) >= self.limit and _router.route(text).kind != "direct":
            return self.send(chat["id"], f"Daily token limit reached ({self.limit}). It resets tomorrow. Weather, salary and the brief use no tokens and still work.")
        self.note("message", uid, text[:40])
        with self.lock:
            if chat["id"] in self.busy:
                return self.send(chat["id"], "Still working on your previous message. Send /cancel to stop it.")
            self.busy.add(chat["id"])
        t = threading.Thread(target=self._work, args=(chat["id"], uid, text), daemon=True); self.threads.append(t); t.start()

    # ---- agent turn -------------------------------------------------------
    def _work(self, chat_id, uid, text):
        cancel = threading.Event(); self.cancels[chat_id] = cancel
        live = LiveMessage(self.client, chat_id, self.stream_interval, self.stream)
        try:
            try: self.client.call("sendChatAction", chat_id=chat_id, action="typing")
            except TelegramError: pass
            agent = self.agent_factory(_ConfirmingToolBox(self, chat_id))
            def on_event(kind, info):
                try:
                    if kind == "token": live.token(info)
                    elif kind == "stream_reset": live.reset() if live.mid else None
                    elif kind == "tool_start": live.status(f"⚙ running {info}…")
                    elif kind == "plan": live.status(f"📋 {info}"[:300])
                except TelegramError: pass
            res = agent.run(list(self.history.get(chat_id, [])), text, cancel, {}, on_event)
            self.usage.add(uid, res.prompt_tokens + res.completion_tokens)
            self.history[chat_id] = [m for m in res.messages if m.get("role") != "system"][-self.hist_n:]
            while self.history[chat_id] and self.history[chat_id][0].get("role") == "tool": self.history[chat_id].pop(0)   # no orphan tool result first
            live.finish(res.reply)
        except Cancelled:
            if live.mid and live.text: live.finish(live.text + "\n…[stopped]")
            else: live.discard(); self.send(chat_id, "Cancelled.")
        except Exception as exc:
            self.note("error", uid, str(exc))
            msg = str(exc)
            if "429" in msg or "rate" in msg.lower():
                msg = "The model provider is rate-limiting requests (Groq free tier limits are per minute/day). Try again shortly."
            live.discard()
            try: self.send(chat_id, "Error: " + self.client._clean(msg)[:500])
            except TelegramError: pass
        finally:
            self.cancels.pop(chat_id, None)
            with self.lock: self.busy.discard(chat_id)

    # ---- confirmations ----------------------------------------------------
    def ask_confirmation(self, chat_id, prompt):
        token = f"{chat_id}:{int(time.time()*1000) % 10**9}"
        ev, box = threading.Event(), {"ok": False}
        self.pending[token] = (ev, box, chat_id)
        kb = {"inline_keyboard": [[{"text": "✅ Approve", "callback_data": f"ok|{token}"}, {"text": "❌ Deny", "callback_data": f"no|{token}"}]]}
        try:
            self.client.call("sendMessage", chat_id=chat_id, text=("Approval needed:\n" + prompt)[:MAX_LEN], reply_markup=kb)
            ev.wait(CONFIRM_TIMEOUT)
        finally:
            self.pending.pop(token, None)
        return box["ok"]

    def _callback(self, cq):
        data = cq.get("data", "")
        action, _, token = data.partition("|")
        entry = self.pending.get(token)
        uid = (cq.get("from") or {}).get("id")
        try: self.client.call("answerCallbackQuery", callback_query_id=cq["id"])
        except TelegramError: pass
        if not entry or uid not in self.allowed or entry[2] != (cq.get("message") or {}).get("chat", {}).get("id"):
            return
        ev, box, _ = entry
        box["ok"] = action == "ok"; ev.set(); self.note("approved" if box["ok"] else "denied", uid)
        try: self.client.call("editMessageReplyMarkup", chat_id=entry[2], message_id=cq["message"]["message_id"], reply_markup={"inline_keyboard": []})
        except TelegramError: pass


class _ConfirmingToolBox:
    """Wraps a ToolBox: confirmations go to Telegram, and self-confirming tools (organizer, write_file) route there too."""
    def __init__(self, bot, chat_id, inner=None):
        self.bot, self.chat_id, self.inner = bot, chat_id, inner

    def bind(self, inner):
        self.inner = inner; return self

    def schemas(self): return self.inner.schemas()
    def confirm(self, prompt): return self.bot.ask_confirmation(self.chat_id, prompt)

    def execute(self, name, args):
        import main as harness
        prev = getattr(harness._tl, "cb", None)
        harness._tl.cb = self.confirm
        try:
            return self.inner.execute(name, args)
        finally:
            harness._tl.cb = prev


def build_bot(harness):
    """Create a bot from config/env using the harness module (main.py)."""
    import os
    cfg = harness.CONFIG.get("telegram", {})
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is not set. Add it in Settings -> Telegram or the environment.")
    ids = [int(i) for i in cfg.get("allowed_user_ids", [])] + [int(i) for i in os.getenv("TELEGRAM_ALLOWED_IDS", "").replace(" ", "").split(",") if i]

    def factory(tgbox):
        inner = harness.HarnessToolBox()
        return harness.build_agent(toolbox=tgbox.bind(inner), policy_rules={**DEFAULT_TG_POLICY, **cfg.get("tool_policy", {})},
                                   token_budget=int(cfg.get("turn_token_budget", 8000)), context_tokens=int(cfg.get("context_tokens", 3000)))
    client = TelegramClient(token)
    bot = TelegramBot(client, factory, ids, daily_token_limit=int(cfg.get("daily_token_limit", 60000)),
                      status_fn=lambda: f"Provider: {harness.ACTIVE_PROVIDER} · model: {harness.GROQ_MODEL if harness.ACTIVE_PROVIDER == 'groq' else harness.MODEL}",
                      stream=bool(cfg.get("stream_replies", True)), stream_interval=float(cfg.get("stream_interval", 1.5)),
                      quick_buttons=bool(cfg.get("quick_buttons", True)), default_location=lambda: (harness.CONFIG.get("proactive", {}).get("brief", {}) or {}).get("location", ""))
    import proactive
    sched = proactive.ProactiveScheduler(lambda: harness.CONFIG.get("proactive", {}), bot.send_to_all, harness.list_emails, harness.get_weather, bot.note,
                                         provider=harness.make_provider() if harness.CONFIG.get("proactive", {}).get("use_llm_triage") else None)
    bot.scheduler, bot.brief_fn = sched, sched.build_brief
    return bot


if __name__ == "__main__":
    import main as harness
    bot = build_bot(harness)
    if not bot.allowed:
        print("No allowed_user_ids configured: message the bot once to see your id, then add it to config.json -> telegram.allowed_user_ids.")
    harness.start_mcp()
    print("Telegram bot running. Ctrl+C to stop.")
    try: bot.run()
    except KeyboardInterrupt: bot.stop(); harness.MCP.stop()
