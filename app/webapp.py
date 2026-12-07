"""Nova: the app entry point.   python app/webapp.py   (or the Nova.exe built by build_exe.bat)
Opens the glass UI in a native window (pywebview; WebView2 on Windows). `--browser` uses your default browser instead;
that is also the automatic fallback if the native window cannot start. Other flags: --no-tray, --port N."""
import argparse
import os
import sys
import threading
import webbrowser

import main as harness
import tray
from webui_api import Api
from webui_server import UiServer


def _say(msg):
    if sys.stdout: print(msg, flush=True)       # windowed exes have no stdout


def run(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--browser", action="store_true"); ap.add_argument("--no-tray", action="store_true"); ap.add_argument("--port", type=int, default=0)
    a = ap.parse_args(argv)
    api = Api(); server = UiServer(api, a.port).start()

    def startup():
        harness.start_mcp()
        if harness.CONFIG.get("telegram", {}).get("enabled") and os.getenv("TELEGRAM_BOT_TOKEN"):
            try: harness.start_telegram()
            except Exception as exc: api.bus.emit("error", rid=0, text=f"Telegram failed to start: {exc}")
    threading.Thread(target=startup, daemon=True).start()

    shown = False
    if not a.browser:
        try:
            import webview
            win = webview.create_window("Nova - Local AI Workspace", server.url, width=1360, height=880, min_size=(980, 640), background_color="#070b16")
            api.window = win; t = None
            if not a.no_tray and harness.CONFIG.get("tray", {}).get("enabled", True) and tray.available():
                t = tray.WebTray(win, lambda: harness.CONFIG.get("tray", {}).get("close_to_tray", True))
                if t.start(): win.events.closing += t.on_closing
            webview.start()
            if t: t.stop()
            shown = True
        except Exception as exc:
            _say(f"Native window unavailable ({type(exc).__name__}: {exc}); opening your browser instead.")
    if not shown:
        webbrowser.open(server.url); _say(f"Nova is running at {server.url}  (Ctrl+C to quit)")
        try: threading.Event().wait()
        except KeyboardInterrupt: pass
    harness.stop_telegram(); harness.MCP.stop(); server.stop()


def _run_module_mode():
    """`Nova.exe -m package.module ...` behaves like `python -m`: lets the packaged app launch bundled MCP servers (e.g. verifier_mcp)."""
    import runpy
    mod = sys.argv[2]; sys.argv = [mod] + sys.argv[3:]
    runpy.run_module(mod, run_name="__main__", alter_sys=True)


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "-m":
        _run_module_mode(); sys.exit(0)
    sys.exit(run())
