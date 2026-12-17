from pathlib import Path

import pytest
from conftest import symlink_or_skip

from ponte.core.paths import (
    MAX_NAME_BYTES,
    UnsafePathError,
    device_join,
    device_parent,
    normalize_device_path,
    numbered_name,
    safe_local_join,
    safe_local_name,
    unique_local_path,
)


@pytest.mark.parametrize("raw,expected", [
    ("/", "/"), ("", "/"), ("DCIM", "/DCIM"), ("/DCIM//100APPLE/", "/DCIM/100APPLE"),
    ("/DCIM/./a/../b", "/DCIM/b"),
])
def test_normalize(raw, expected):
    assert normalize_device_path(raw) == expected


@pytest.mark.parametrize("raw", ["/..", "/../etc", "/a/../../b", "/a\x00b"])
def test_normalize_rejects_escape(raw):
    with pytest.raises(UnsafePathError):
        normalize_device_path(raw)


@pytest.mark.parametrize("name", ["..", ".", "", "a/b", "x\x00"])
def test_device_join_rejects_bad_names(name):
    with pytest.raises(UnsafePathError):
        device_join("/DCIM", name)


def test_device_join_and_parent():
    assert device_join("/DCIM", "IMG.JPG") == "/DCIM/IMG.JPG"
    assert device_parent("/DCIM/IMG.JPG") == "/DCIM"
    assert device_parent("/DCIM") == "/"


@pytest.mark.parametrize("raw,expected", [
    ("foto.jpg", "foto.jpg"),
    ('a<b>c:d"e|f?g*h.txt', "a_b_c_d_e_f_g_h.txt"),
    ("CON", "_CON"), ("nul.tar.gz", "_nul.tar.gz"), ("com1.txt", "_com1.txt"),
    ("console.txt", "console.txt"),
    ("nome. ", "nome"), ("..", "_"), ("", "_"), ("a\\b", "a_b"), ("tab\there", "tab_here"),
    ("Relatório ção.pdf", "Relatório ção.pdf"),
])
def test_safe_local_name(raw, expected):
    assert safe_local_name(raw) == expected


def test_safe_local_name_truncates_keeping_extension():
    name = "á" * 300 + ".heic"
    out = safe_local_name(name)
    assert out.endswith(".heic")
    assert len(out.encode("utf-8")) <= MAX_NAME_BYTES


def test_safe_local_join_confines(tmp_path: Path):
    p = safe_local_join(tmp_path, "DCIM", "..", "x")
    assert tmp_path.resolve() in p.resolve().parents
    p2 = safe_local_join(tmp_path, "../../etc/passwd")
    assert p2.resolve().parent == tmp_path.resolve()


def test_safe_local_join_blocks_symlink_escape(tmp_path: Path):
    outside = tmp_path / "fora"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    symlink_or_skip(root / "link", outside, is_dir=True)
    with pytest.raises(UnsafePathError):
        safe_local_join(root, "link", "arquivo")


def test_numbered_and_unique(tmp_path: Path):
    assert numbered_name("a.jpg", 2) == "a (2).jpg"
    assert numbered_name("LEIAME", 1) == "LEIAME (1)"
    assert numbered_name(".bashrc", 1) == ".bashrc (1)"
    f = tmp_path / "a.jpg"
    assert unique_local_path(f) == f
    f.write_text("x")
    (tmp_path / "a (1).jpg").write_text("x")
    assert unique_local_path(f).name == "a (2).jpg"
