"""Drop-in plugins: plugins/<name>/plugin.json + tools.py (TOOLS schemas list, run(name, args) -> dict)."""
import importlib.util
import json
from pathlib import Path

from paths import ROOT
PLUGIN_DIR = ROOT / "plugins"
_loaded = {}   # tool name -> (module, schema)


def load_plugins(directory=PLUGIN_DIR):
    _loaded.clear()
    errors = []
    for manifest in sorted(Path(directory).glob("*/plugin.json")):
        try:
            meta = json.loads(manifest.read_text(encoding="utf-8"))
            if not meta.get("enabled", True):
                continue
            spec = importlib.util.spec_from_file_location(f"plugin_{manifest.parent.name}", manifest.parent / "tools.py")
            mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
            for schema in mod.TOOLS:
                name = "plugin__" + schema["function"]["name"]
                _loaded[name] = (mod, {**schema, "function": {**schema["function"], "name": name}})
        except Exception as exc:
            errors.append(f"{manifest.parent.name}: {exc}")
    return errors


def schemas():
    return [s for _, s in _loaded.values()]


def is_plugin_tool(name):
    return name in _loaded


def run(name, args):
    mod, _ = _loaded[name]
    return mod.run(name[len("plugin__"):], args)
