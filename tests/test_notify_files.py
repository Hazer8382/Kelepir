"""Attachment path helpers (robustness review 11): stored paths relative to the data folder or
absolute (also from another machine/OS), confinement to the app folders, portable storing."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from kelepir.notify.files import confine, resolve_stored_path, stored_path


def test_relative_paths_resolve_against_the_data_folder(tmp_path: Path) -> None:
    data = tmp_path / "data"
    assert resolve_stored_path("analiz/12/x/a.pdf", data) == data / "analiz" / "12" / "x" / "a.pdf"
    assert resolve_stored_path("analiz\\12\\x\\a.pdf", data) == data / "analiz" / "12" / "x" / "a.pdf"
    assert resolve_stored_path("  analiz/12/a.png ", data) == data / "analiz" / "12" / "a.png"


def test_absolute_paths_are_used_or_re_anchored(tmp_path: Path) -> None:
    data = tmp_path / "data"
    target = data / "analiz" / "12" / "20261129" / "foto.png"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"x")
    assert resolve_stored_path(str(target), data) == target
    foreign_windows = "C:\\Users\\eski\\kelepir-radar\\data\\analiz\\12\\20261129\\foto.png"
    foreign_posix = "/opt/kelepir/data/analiz/12/20261129/foto.png"
    for foreign in (foreign_windows, foreign_posix):
        resolved = resolve_stored_path(foreign, data)
        if Path(foreign).is_absolute() and Path(foreign).exists():  # pragma: no cover - not on test machines
            continue
        assert resolved == target, foreign
    missing = "C:\\Users\\eski\\data\\analiz\\99\\yok.png"
    assert not resolve_stored_path(missing, data).exists()


def test_confine_keeps_reads_inside_the_roots(tmp_path: Path) -> None:
    data, outside = tmp_path / "data", tmp_path / "outside.txt"
    inside = data / "analiz" / "1.txt"
    inside.parent.mkdir(parents=True)
    inside.write_text("ok", encoding="utf-8")
    outside.write_text("no", encoding="utf-8")
    assert confine(inside, [data]) == inside.resolve()
    assert confine(outside, [data]) is None
    assert confine(data / "analiz" / "yok.txt", [data]) is None
    assert confine(data / "analiz", [data]) is None  # folders are not files
    assert confine(resolve_stored_path("../outside.txt", data), [data]) is None


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks need extra rights on Windows")
def test_confine_rejects_symlinks_leaving_the_roots(tmp_path: Path) -> None:  # pragma: no cover - Linux only
    data = tmp_path / "data"
    data.mkdir()
    secret = tmp_path / "secrets.yaml"
    secret.write_text("x", encoding="utf-8")
    link = data / "link.yaml"
    os.symlink(secret, link)
    assert confine(link, [data]) is None


def test_stored_path_is_portable(tmp_path: Path) -> None:
    data = tmp_path / "data"
    inside = data / "analiz" / "12" / "a.pdf"
    assert stored_path(inside, data) == "analiz/12/a.pdf"
    other = tmp_path / "elsewhere" / "b.pdf"
    assert stored_path(other, data) == str(other)
    assert resolve_stored_path(stored_path(inside, data), data) == inside
