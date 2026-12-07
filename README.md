# Local AI Workspace

A small Windows desktop assistant (Nova) for everyday shortcuts: weather, translation, salary/tax, calendar, prices, email, quick research. It is not a replacement for Claude or ChatGPT and not a coding assistant. It can use local Ollama models or a Groq API key supplied by the user.

## Features
- **Active model selector:** choose Ollama (`llama3.2:3b`, `qwen3.5:2b`) or Groq BYOK. Ollama is optional; the app can start without it.
- **Weather:** worldwide city/place lookup using Open-Meteo geocoding and forecast APIs directly. No LLM, API key, or Ollama/Groq request is used.
- **Translator:** MyMemory keyless online endpoint first, with installed Argos Translate models as offline fallback. Click Translate or press Enter; Shift+Enter inserts a newline. Public free services can rate-limit or change availability.
- **File organizer:** choose any folder and organize its contents recursively into format folders. The selected folder and the Organize action are separate sidebar entries. Preview and confirmation are required; files are not deleted or overwritten.
- **European salary estimator:** rough annual-gross-to-net estimates for selected countries, with salary categories and local currency labels. It is not a full tax engine.
- **MCP settings:** visual server list with enable/disable, command, arguments, environment fields, add/remove, and JSON validation.
- **Gmail:** search/read messages and create drafts. The app does not expose a send-email action.
- **Clear Chat:** signals cancellation, closes the active HTTP response, invalidates the run, and prevents stale answers from appearing after clearing.

## Run
**Packaged (recommended on Windows):** run `build_exe.bat` once. It builds `dist\Nova\Nova.exe` and adds a **Nova** shortcut to your Desktop and Start menu; from then on just double-click it. Keep the whole `dist\Nova` folder together. Everything is inside: the UI, the agent, the MCP verifier server, the tray icon. `config.json`, `mcp_servers.json`, `plugins/` and `data/` appear next to the exe on first run (or in `%LOCALAPPDATA%\\Nova` if that folder is read-only) and are never overwritten. Put `credentials.json` there for Gmail. CI also builds the exe on every push (artifact `Nova-windows`).
**From source:** `START.bat` (creates a venv, installs requirements, starts Nova) or `python app/webapp.py`. `--browser` uses your default browser instead of the native window (also the automatic fallback), `--no-tray` disables the tray icon.
The UI is HTML/CSS/JS in `app/web`, served over a local-only bridge (127.0.0.1, random per-run token, Host and Origin checks): translucent frosted panels, animated aurora background, streaming markdown replies, tool-call chips, slash-command menu, modal approvals and every settings/insight panel. Native window = pywebview (WebView2 on Windows).

## Setup
1. Install Python 3.10+ for Windows.
2. Double-click `START.bat` (or build the exe, see Run). It creates a virtual environment and installs requirements.
3. If you want local inference, install Ollama and pull `llama3.2:3b` or `qwen3.5:2b`. This is optional if you use Groq.
4. For Groq, open Settings → Model, paste your API key, save, then pick Groq in the top bar and click Apply.
5. For Gmail, configure the provided OAuth desktop credentials and follow `GMAIL_SETUP.md`.

## Groq key gateway (primary + backup)
Settings -> Model has two Groq key slots. When the primary key hits its rate or daily limit (HTTP 429) or is rejected (401/402/403), that key is paused (Retry-After, or an hour for daily quotas) and the backup key from your other account is tried immediately in the same request; later requests skip the paused key until it recovers. Chat, Telegram and Plan mode share the pool. Use keys from two different accounts (the same key twice is refused). Keys live in the OS credential store (or `.env`), are never shown again, and are masked if they ever appear in a reply.

## Groq BYOK privacy
Groq uses the OpenAI-compatible API endpoint. Your key is stored in the local `.env` file and is excluded from the project archive by `.gitignore`. Prompts sent through Groq leave your device and are processed by Groq. Keep `.env`, `credentials.json`, and `data/gmail_token.json` private.

## Translation
The online-first provider is MyMemory's public endpoint and may enforce usage/rate limits. Text is sent to the provider when the online request succeeds. If online translation fails, the app checks installed Argos language pairs. Install a pair from Settings → Translation while online; subsequent use can be offline. See `TRANSLATION_SETUP.md`.

## Weather
The Weather tool uses Open-Meteo geocoding and forecast endpoints directly. It accepts a worldwide location query and does not invoke an LLM. The no-key public API is for non-commercial use; commercial use requires an appropriate Open-Meteo subscription. The UI credits Open-Meteo.

## Salary estimator
Spain, Germany, the United Kingdom and Ireland use a bracket engine (`app/tax_engine.py`, tax year 2025, single employee, no dependants). Other countries fall back to a rough flat-rate guess, labelled as such. Verify the tables against official sources before relying on them.

## Agent platform features
- **Provider abstraction** (`providers.py`): Ollama, Groq, optional fallback chain (`fallback_provider` in config), retry with backoff, token/cost accounting.
- **Router** (`router.py`): weather and salary questions bypass the LLM entirely; others pick a `small`/`large` model tier.
- **Safety** (`policy.py`): per-tool allow/ask/deny (`tool_policy` in config.json), JSON-schema argument validation with model self-repair, prompt-injection guard on untrusted tool output, audit log (`data/audit.jsonl`).
- **Observability** (`tracing.py`): span tree per turn (model calls, tools) with latency/tokens, secrets and e-mail addresses redacted; **Agent traces** viewer in the sidebar.
- **Replay** (`replay.py`): `python app/replay.py <trace_id> --provider groq` re-runs a recorded turn on another model using recorded tool results and diffs the outcome.
- **Evals** (`evals/`): `python evals/run_evals.py --provider groq --model <id>` writes `evals/results.md`; `--mock` is the CI gate.
- **MCP**: client runtime (stdio servers from `mcp_servers.json`, tools prefixed `mcp__server__tool`) and an MCP **server** (`app/mcp_server.py`) exposing the tax engine and weather to other clients.
- **Document Q&A** (`rag.py`): index a folder (pdf/txt/md/code) into SQLite; hybrid BM25 + embeddings search; `/docs <question>` answers with verified `[file#chunk]` citations. Set `"embedding_model": "nomic-embed-text"` in config.json for semantic search.
- **Plan-execute-critic** (`orchestrator.py`): `/plan <goal>` plans steps, runs each with tools, has a critic verify and retry, then synthesises.
- **Gmail triage** (`triage.py`): urgent / action / fyi / newsletter / suspicious with summaries; injection-aware; "triage my inbox".
- **`run_python` sandbox** (`sandbox.py`): restricted subprocess for calculations (asks first; defence in depth, not a security boundary).
- **Packaging**: `build_exe.bat` + `local_workspace.spec` (PyInstaller one-folder `Nova.exe`; the Linux build of the same spec was smoke-tested: serves the UI, bootstraps config, launches the bundled verifier server; the Windows build and native window are untested). `run_python` is unavailable in the exe (it needs a Python interpreter).
- **Streaming chat UI**: tokens appear as they are generated, a live tool timeline (`▶ tool …` / `✓ tool · 120 ms`), a token/cost meter (turn and session), and a **Stop** button that keeps the partial answer. Works with Groq and Ollama; fallback restarts are handled without duplicated text.
- **Telegram bot** (`telegram_bot.py`): chat with the agent from your phone. Configure it in **Settings → Telegram** (test token, detect your user id, per-tool deny/ask/allow, token limits, start/stop, activity log). Settings → Telegram (token from @BotFather, your numeric user id), or run headless: `python app/telegram_bot.py`. Only allow-listed users in private chats are served; risky tools are denied by default; approvals are Approve/Deny buttons; old queued messages are ignored; the token is redacted from errors. Replies **stream into one edited message** (throttled; toggle in Settings), a persistent **quick-action keyboard** (📋 brief · 📬 triage · 🌤 weather · 💶 net salary · 📊 status · 🧹 clear; `/menu`, `/hide`) costs no tokens for weather/salary/brief, and **proactive messages** (Settings → Proactive) send a daily morning brief and alerts for new urgent/suspicious email with quiet hours and an hourly cap, using no model tokens by default. Works with Groq or Ollama, whichever is active, with per-turn and per-user daily token limits (`telegram` section of config.json) and a 429-friendly error message. `/clear /status /cancel /plan /docs` supported. Uses long polling, so no public URL is needed (your PC must be on).
- **VerifierMCP integration** ([Arashomranpour/Verifier_MCP](https://github.com/Arashomranpour/Verifier_MCP)): enabled by default as the `verifier` MCP server (`{python} -m verifier_mcp.server`, installed from `requirements.txt`). Six check tools (SymPy math, sandboxed code, SQL, JSON Schema, units, regex) are exposed as `mcp__verifier__*`; when connected, the system prompt tells the model to *verify before asserting*. The pure checkers are auto-approved (`autoApprove` in `mcp_servers.json`); `run_code` still asks. MCP results that are JSON are passed to the model as data, not re-escaped strings (saves tokens). Works on mcp 1.x and 2.x clients.
- **Plugins**: drop `plugins/<name>/{plugin.json,tools.py}`; see `plugins/units`. Plugin tools require confirmation.
- **Organizer undo**: every organize run is journaled; *Undo last organize* restores files.
- **Context management**: old tool output is truncated, then older turns are summarised when the context budget is exceeded.
- Groq key is stored in Windows Credential Manager via `keyring` when available (falls back to `.env`).

See `docs/ARCHITECTURE.md`. Tests: `python -m pytest tests`.

## Calendar (Gregorian + Persian)
Nav -> Calendar opens a month view you can flip between Gregorian and Persian (Jalali), add/delete events, and repeat them daily/weekly/monthly/yearly. Repeats can follow the Persian calendar (a birthday on 15 Mehr recurs on 15 Mehr). Chat tools: `calendar_today`, `calendar_convert`, `calendar_add_event`, `calendar_list_events`, `calendar_delete_event`; `/today` answers with both dates at zero tokens, and the Telegram morning brief starts with today's date in both calendars plus your events. Conversion uses the 33-year arithmetic rule (valid for 1178-1633 AP; tested against known dates). Fixed Persian solar holidays are included; lunar (Hijri) holidays are not.

## Web research
`/research <question>` (or the `research_web` tool): plans queries, searches, reads pages (private/localhost addresses and redirects to them are refused), keeps the most relevant passages, drops passages that look like prompt injection, writes an answer with `[S1]` citations and verifies every citation against the sources actually read.

## Tray icon
With `pystray` + `Pillow` installed, a tray icon offers Show/Hide, today's date in both calendars, Open calendar and Quit. Closing the window minimises to the tray (config `tray.close_to_tray`; `tray.enabled` turns it off).

## Code quality
`ruff check .` runs in CI (pyflakes, bugbear, pyupgrade, simplify). The old Tk UI was removed; the front end is the web UI in `app/web` plus `webui_api.py` / `webui_server.py`. Ruff found that `write_file` and `search_news` were referenced but never defined in `main.py`; both are now implemented and tested.

## Guardrails
Settings -> Guardrails (also in the nav: Guardrail log / test console). Input checks (prompt injection, secrets, optional PII, custom regex) with off/warn/redact/block per category; privacy mode replaces emails, phones, IBANs, cards, IDs and SSNs with placeholders before anything goes to Groq and restores them in the reply; output secret redaction; tool guards (no system folders or drive roots, no executable file creation, recipient cap, no secrets in tool arguments). Rule-based, zero tokens, evaluated in CI (`evals/run_guardrail_eval.py`). Not a complete DLP product.

## MCP
Enabled servers in `mcp_servers.json` are launched when the app starts (and on Save in Settings → MCP). Keep servers disabled unless you know what their commands and permissions do. Tools that are not marked read-only ask for confirmation.

## Safety
File organization previews moves and requires confirmation. Name collisions receive unique filenames. No delete operation is exposed.

## Live prices (Markets > Live prices)
USD, EUR, RUB, Iran toman (free-market), Tether and gold, as live numbers (no charts), in toman/USD/EUR/RUB. All APIs are free and need **no key**:
CoinGecko + Kraken (USDT, gold via PAXG), open.er-api.com + cbr-xml-daily + Frankfurter (USD/EUR/RUB), Nobitex + Wallex (USDT/TMN toman rate).
Each value shows its source and age; if one source is down the next is used. Fiat rates update about daily; toman is an exchange rate, not a bank rate.
To use another toman API, add `"rates": {"custom_toman": {"url": "...", "path": "data.price", "unit": "toman"}}` to config.json.
