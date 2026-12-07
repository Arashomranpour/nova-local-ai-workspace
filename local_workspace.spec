# PyInstaller one-folder build:  pyinstaller --noconfirm local_workspace.spec      (run on Windows; build_exe.bat does everything)
# Output: dist\Nova\Nova.exe. Defaults (config.json, mcp_servers.json, plugins) are bundled and copied next to the exe on first run.
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

hidden = (collect_submodules("mcp", filter=lambda n: not n.startswith("mcp.cli")) + collect_submodules("verifier_mcp") + collect_submodules("googleapiclient") + collect_submodules("google_auth_oauthlib")
          + collect_submodules("webview", filter=lambda n: "platforms" not in n) + ["webview.platforms.edgechromium", "webview.platforms.winforms", "pystray", "pystray._base", "pystray._win32", "keyring.backends.Windows", "PIL.Image", "PIL.ImageDraw", "ddgs", "pypdf", "langdetect"]
          + ["agent", "calendar_tools", "guardrails", "orchestrator", "plugins", "policy", "proactive", "providers", "rag", "replay", "research", "router", "sandbox",
             "telegram_bot", "tax_engine", "testing", "tracing", "triage", "weather", "mcp_runtime", "organizer_journal", "gmail_service", "webui_api", "webui_server", "tray"])
datas = collect_data_files("googleapiclient") + [("app/web", "web"), ("config.json", "."), ("mcp_servers.json", "."), ("plugins", "plugins"), ("evals", "evals"), ("assets/nova.png", "assets")]
a = Analysis(["app/webapp.py"], pathex=["app"], hiddenimports=hidden, datas=datas, excludes=["tkinter", "pytest"])
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Nova", console=False, icon="assets/nova.ico")
coll = COLLECT(exe, a.binaries, a.datas, name="Nova")
