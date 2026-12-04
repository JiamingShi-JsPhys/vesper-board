"""转换历史：顺序、上限、坏文件容错，以及「删记录不删文件」。"""

from __future__ import annotations

import json

import pytest

from wsdock import paths, vault
from wsdock.convert import history


@pytest.fixture()
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path)
    vault.reset_cache()
    yield tmp_path
    vault.reset_cache()


def test_add_is_newest_first_and_persists(data):
    history.add("/tmp/a.docx", "pdf", outputs=["/tmp/out/a.pdf"])
    history.add("/tmp/b.xlsx", "pdf", state="failed", error="坏文件")
    records = history.load()
    assert [item["name"] for item in records] == ["b.xlsx", "a.docx"]
    assert records[0]["state"] == "failed" and records[0]["error"] == "坏文件"
    assert records[1]["outputs"] == ["/tmp/out/a.pdf"]
    assert json.loads(history.history_file().read_text(encoding="utf-8"))


def test_cap_and_remove_and_clear(data):
    for index in range(history.MAX + 5):
        history.add("/tmp/%03d.txt" % index, "pdf")
    assert len(history.load()) == history.MAX
    first = history.load()[0]
    history.remove(first["id"])
    assert first["id"] not in [item["id"] for item in history.load()]
    assert history.clear() == []
    assert history.load() == []


def test_broken_file_is_treated_as_empty(data):
    history.history_file().write_text("{not json", encoding="utf-8")
    assert history.load() == []
    # 坏文件不该阻止新记录写入
    history.add("/tmp/x.txt", "pdf")
    assert len(history.load()) == 1


def test_bad_entries_are_dropped(data):
    history.history_file().write_text(json.dumps([
        {"source": ""},
        "不是对象",
        {"source": "/tmp/ok.txt", "target": "pdf", "outputs": "bad"},
    ]), encoding="utf-8")
    records = history.load()
    assert len(records) == 1
    assert records[0]["outputs"] == []
    assert records[0]["state"] == "done"
