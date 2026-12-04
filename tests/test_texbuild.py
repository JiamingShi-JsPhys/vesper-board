"""LaTeX 编译服务：仓库名、入口发现与缺引擎时的错误。"""

from __future__ import annotations

import pytest

from wsdock.hub import texbuild


def test_repo_name_accepts_only_owner_and_name():
    assert texbuild.repo_name("westlake-drawer/FAA-notes") == \
        "westlake-drawer/FAA-notes"
    for bad in ("https://github.com/a/b", "a/b/c", "../x/y", "a/..",
                "a/b?x", "a/b c", "", "a"):
        assert texbuild.repo_name(bad) == ""


def test_safe_pdf_name_keeps_a_usable_stem():
    assert texbuild.safe_pdf_name("part-1") == "part-1.pdf"
    assert texbuild.safe_pdf_name('a/b:c*?"<>|') == "a_b_c______.pdf"
    assert texbuild.safe_pdf_name("   ") == "notes.pdf"
    assert texbuild.safe_pdf_name("con") == "_con.pdf"


def test_find_entries_only_returns_documentclass(tmp_path):
    (tmp_path / "main.tex").write_text(
        "\\documentclass{article}\n\\begin{document}x\\end{document}\n",
        encoding="utf-8")
    (tmp_path / "chapter.tex").write_text("\\section{x}\n", encoding="utf-8")
    (tmp_path / "commented.tex").write_text(
        "% \\documentclass{article}\n", encoding="utf-8")
    entries = texbuild.find_entries(tmp_path)
    assert [path.name for path in entries] == ["main.tex"]


def test_build_requires_xelatex(tmp_path, monkeypatch):
    monkeypatch.setattr(texbuild.shutil, "which", lambda _name: None)
    with pytest.raises(texbuild.TexBuildError) as error:
        texbuild.build("owner/repo", tmp_path)
    assert "xelatex" in str(error.value)
