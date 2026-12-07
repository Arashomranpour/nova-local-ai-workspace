# Architecture & decision log

```
 Tk UI ──► Agent.run() ──► Router ──direct──► Weather API / Tax engine           (0 LLM calls)
              │               └─llm(tier)──► Provider (Ollama | Groq | Fallback chain)
              │                                   │ retries/backoff, SSE/NDJSON parsing, usage
              ├─ Policy (allow/ask/deny) + arg validation/repair + injection guard
              ├─ ToolBox ──► built-ins · plugins/ · MCP client (stdio) ──► external MCP servers
              └─ Tracer (spans → data/traces.jsonl, redacted) ──► trace viewer · replay · evals
 mcp_server.py: the same deterministic tools exposed as an MCP *server*
```

## Decisions (ADR-style)
1. **Route before the model.** Weather and salary questions match deterministic patterns and bypass the LLM: zero tokens, zero hallucination risk. Everything else goes to a `small` or `large` tier (config: `large_model`).
2. **Provider interface returns a `Completion`** (message + tokens + latency + attempts + notes) so tracing, budgets and cost are provider-independent. Retries only happen before streaming starts, so a half-streamed answer is never duplicated.
3. **Tool output is data.** Outputs of untrusted tools (email, news, file contents, every MCP tool) are fenced in `<untrusted_tool_output>`, scanned for injection phrases, and a hit *taints* the turn: any later side-effect tool call must be confirmed and the prompt says why. Heuristics are not a complete defence; the confirmation gate is the real control.
4. **Invalid tool calls are returned to the model**, with the schema, so it can repair them (instead of crashing or silently dropping).
5. **Parallel only when safe.** Read-only (`allow`) calls run in a thread pool; anything needing a human prompt runs sequentially.
6. **Replay serves recorded tool results**, so a trace can be re-run against a different model with no side effects and diffed (tool sequence + answer). Results are truncated at 2,000 chars in traces.
7. **Evals have two modes.** `--mock` is a CI regression gate for the harness/guardrails only; live mode (`--provider`) measures real models.

8. **Retrieval is hybrid and verifiable.** BM25 + optional Ollama embeddings (`embedding_model` in config), fused with reciprocal-rank fusion, near-duplicate chunks dropped (MMR-style). Answers must cite `[file#chunk]`; citations are checked against what was retrieved and the model gets one repair attempt. Without embeddings it degrades to BM25 (recall miss example in `run_rag_eval.py`: "transports" vs a doc that never uses that word).
9. **Plan-execute-critic is opt-in (`/plan <goal>`).** It costs several model calls, so it is never auto-selected. Planner/critic output is parsed leniently and falls back to a single step; the critic can force one retry per step; unverified steps are labelled in the final answer.
10. **`run_python` is defence in depth, not a security boundary.** Isolated interpreter (`-I`), scrubbed environment, temp working dir, timeout, POSIX rlimits, and an audit hook blocking sockets, subprocesses, ctypes and file access outside the temp dir. It always asks for confirmation. Python audit hooks are known to be bypassable by a determined attacker; use a container/VM for real isolation. Unavailable in the packaged exe.
11. **Triage safety override.** Heuristics run first; an LLM may refine the category but can never downgrade a heuristic `suspicious` (injection/phishing) result.

12. **Telegram is a front end, not a second agent.** It builds the same `Agent` with a Telegram toolbox and a stricter policy overlay (`DEFAULT_TG_POLICY`), so routing, injection guard, tracing and budgets are shared. Confirmations use a thread-local override so even self-confirming tools (organizer, write_file) ask in the chat rather than on the desktop. Authorisation is by numeric user id (not username) and private chats only.
13. **Proactive messaging is deterministic by default.** The brief and alerts use the weather API and the heuristic triage, so they cost zero Groq tokens. An email is only marked seen once it was delivered or judged unimportant, so alerts held by quiet hours or the hourly cap are announced later; the first poll only seeds the seen-set to avoid a flood on enabling. Suspicious mail never has its snippet echoed. Settings apply live because the scheduler reads config each tick.
14. **Telegram streaming edits one message** (first token immediately, then at most one edit per `stream_interval`), finishing in place and overflowing into extra messages beyond 4096 chars. The daily token limit only blocks model turns; direct routes still work.
15. **Verifier before assertion.** VerifierMCP is consumed as a normal MCP server, so the app dogfoods its own client. `autoApprove` (per server in `mcp_servers.json`) lets known-pure tools skip the confirmation prompt while anything that executes code still asks. The agent sets the system prompt each turn (replacing stale ones in history), so the verification guidance appears only while the verifier is actually connected. `{python}` in a server command means the app's own interpreter, so it works inside the Windows venv without `uvx`.
16. **Guardrails are deterministic and sit at four choke points.** (a) input check before routing, (b) `GuardedProvider` wrapping every provider so PII leaving for a cloud model (Groq) becomes reversible placeholders (`[EMAIL_1]`) restored in replies, streams (`StreamRestorer` never emits half a placeholder) and tool arguments, (c) tool-call guard before policy (system paths, drive roots, executable write types, recipient cap, secrets in arguments), (d) output check on the final reply. Regex + checksums (Luhn, IBAN mod-97, DNI letter) instead of an LLM judge: zero tokens, zero latency, testable with a labeled precision/recall gate (`evals/run_guardrail_eval.py`). Audit events never contain matched values. Limits: pattern-based, English-centric injection phrases; streamed tokens already shown can precede an output redaction.
17. **Calendar math is deterministic and tool-backed.** The model never converts dates: Jalali<->Gregorian uses the 33-year arithmetic rule with a tested anchor (1 Farvardin 1404 = 2025-03-21), so the same answer comes back on Ollama, Groq or `/today` (zero tokens). Events are stored as Gregorian ISO dates plus a `calendar` tag, so recurrence can follow either calendar.
18. **Web research treats the web as hostile.** SSRF guard (scheme, credentials, resolved IP ranges, every redirect hop), size/type limits, injection-scanned passages, and citation verification with one repair attempt. Search and fetch are injectable, so the pipeline is tested offline.
19. **Tray is optional and thread-safe.** pystray callbacks only schedule work with `root.after`; the app works unchanged when pystray/Pillow are missing.
20. **The UI is a web page behind a local bridge, not a Tk skin (Tk was removed).** Tk cannot do blur/translucency, so the new front end is HTML/CSS/JS in a pywebview window. `webui_api.Api` holds all behaviour (chat runs, event bus, approvals, settings, calendar) with no UI imports, `webui_server` exposes it as JSON RPC + Server-Sent Events on 127.0.0.1 with a per-run token plus Host/Origin checks (DNS-rebinding and CSRF); the old Tk app was deleted. Approvals are modal events answered by `confirm_reply`; stopping a run denies pending approvals. Tested over real HTTP/SSE plus a headless-Chromium walkthrough.

## Not done / known limits
Voice (explicitly out of scope), cross-encoder reranking, `.exe` build is provided (`build_exe.bat`, `local_workspace.spec`) but has not been built or tested, injection scanning is regex-based, triage heuristics were tuned alongside a 12-email sample so its accuracy is a smoke test rather than a generalisation claim. Token prices are user-supplied (`prices` in config.json); local models cost 0.

21. **The exe is self-locating and self-bootstrapping.** `paths.py` picks the folder beside the exe (or `%LOCALAPPDATA%\\Nova` if read-only) and copies bundled defaults there once. `Nova.exe -m pkg.mod` behaves like `python -m`, so bundled MCP servers (verifier) launch from the frozen app, where `sys.executable` is the exe itself.

21. **Live prices**: key-less free APIs with ordered fallbacks, per-group TTL cache, sanity ranges, injectable fetcher for tests; sources/age shown in the UI.
