import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "app"))
import organizer_journal as oj, plugins

def test_undo_roundtrip(tmp_path):
    (tmp_path / "a.pdf").write_text("A"); (tmp_path / "PDFs").mkdir()
    j = tmp_path / "j.jsonl"
    (tmp_path / "a.pdf").rename(tmp_path / "PDFs" / "a.pdf")
    oj.record([{"from": str(tmp_path / "a.pdf"), "to": str(tmp_path / "PDFs" / "a.pdf")}], tmp_path, j)
    r = oj.undo_last(j)
    assert r["ok"] and r["restored"] == 1 and (tmp_path / "a.pdf").read_text() == "A" and not (tmp_path / "PDFs").exists()
    assert oj.undo_last(j)["ok"] is False

def test_undo_skips_occupied_origin(tmp_path):
    (tmp_path / "X").mkdir(); (tmp_path / "X" / "f.txt").write_text("1"); (tmp_path / "f.txt").write_text("new")
    j = tmp_path / "j.jsonl"; oj.record([{"from": str(tmp_path / "f.txt"), "to": str(tmp_path / "X" / "f.txt")}], tmp_path, j)
    r = oj.undo_last(j)
    assert not r["ok"] and r["skipped"][0]["reason"].startswith("original") and (tmp_path / "f.txt").read_text() == "new"

def test_plugin_loading():
    errs = plugins.load_plugins(pathlib.Path(__file__).resolve().parent.parent / "plugins")
    assert errs == [] and plugins.is_plugin_tool("plugin__convert_units")
    assert plugins.run("plugin__convert_units", {"value": 100, "unit": "c"})["result"] == 212
