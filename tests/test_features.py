"""Novas funções da v1.1: miniaturas EXIF, importação, conversão e Wi‑Fi."""

import io
import json
import os
import struct
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from ponte.core.backend_mock import FolderSession
from ponte.core.convert import to_jpeg
from ponte.core.importer import PhotoImporter, date_folder
from ponte.core.thumbs import exif_thumbnail
from ponte.core.transfer import ConflictPolicy, TransferEngine
from ponte.core.wifi_share import ShareServer, lan_addresses

from conftest import INFO


# --- miniaturas EXIF -------------------------------------------------------------
def make_jpeg_with_exif(endian: str = "<", orientation: int = 6, thumb: bytes | None = None) -> bytes:
    thumb = thumb or (b"\xff\xd8" + b"THUMBDATA" * 20 + b"\xff\xd9")
    e = endian

    def ifd(entries, next_off):
        out = struct.pack(e + "H", len(entries))
        for tag, typ, val in entries:
            if typ == 3:
                out += struct.pack(e + "HHIHH", tag, 3, 1, val, 0)
            else:
                out += struct.pack(e + "HHII", tag, 4, 1, val)
        return out + struct.pack(e + "I", next_off)

    ifd0_off = 8
    ifd0_len = 2 + 12 * 1 + 4
    ifd1_off = ifd0_off + ifd0_len
    ifd1_len = 2 + 12 * 2 + 4
    thumb_off = ifd1_off + ifd1_len
    tiff = (b"II" if e == "<" else b"MM") + struct.pack(e + "HI", 42, ifd0_off)
    tiff += ifd([(0x0112, 3, orientation)], ifd1_off)
    tiff += ifd([(0x0201, 4, thumb_off), (0x0202, 4, len(thumb))], 0)
    tiff += thumb
    app1 = b"Exif\x00\x00" + tiff
    return b"\xff\xd8" + b"\xff\xe1" + struct.pack(">H", len(app1) + 2) + app1 + b"\xff\xdb" + b"\x00" * 50


@pytest.mark.parametrize("endian", ["<", ">"])
def test_exif_thumbnail_extracted(endian):
    data = make_jpeg_with_exif(endian, orientation=6)
    thumb, orientation = exif_thumbnail(data)
    assert thumb.startswith(b"\xff\xd8") and thumb.endswith(b"\xff\xd9")
    assert orientation == 6


@pytest.mark.parametrize("data", [b"", b"PNG...", b"\xff\xd8\xff\xe1\x00\x10Exif\x00\x00II*\x00",
                                  b"\xff\xd8" + os.urandom(500)])
def test_exif_thumbnail_tolerates_garbage(data):
    assert exif_thumbnail(data)[0] is None


def test_exif_thumbnail_rejects_out_of_bounds():
    good = make_jpeg_with_exif()
    truncated = good[:60]  # miniatura cortada
    assert exif_thumbnail(truncated)[0] is None


# --- importar fotos novas ---------------------------------------------------------
def test_import_only_new_and_by_date(device_root, tmp_path):
    album = device_root / "DCIM" / "100APPLE"
    os.utime(album / "IMG_0000.JPG", (1_700_000_000, 1_700_000_000))  # nov/2023
    (album / ".oculto.JPG").write_bytes(b"x")
    (album / "nota.txt").write_text("não é mídia")
    s = FolderSession(INFO, device_root)
    dest = tmp_path / "Fotos"

    imp = PhotoImporter(s, dest)
    plan = imp.plan()
    assert plan.found == 6 and plan.already_imported == 0
    result = TransferEngine(s, policy=ConflictPolicy.SKIP_IDENTICAL).run(plan.items)
    imp.record(plan, result)
    year, month = date_folder(1_700_000_000)
    assert (dest / year / month / "IMG_0000.JPG").is_file()
    assert month.endswith("Novembro")

    # segunda vez: nada novo, mesmo apagando os arquivos do PC
    for p in dest.rglob("*.JPG"):
        p.unlink()
    again = PhotoImporter(s, dest).plan()
    assert again.items == [] and again.already_imported == 6

    # foto nova no aparelho: só ela entra
    (album / "IMG_9999.JPG").write_bytes(b"nova")
    plan3 = PhotoImporter(s, dest).plan()
    assert [Path(i.dest).name for i in plan3.items] == ["IMG_9999.JPG"]


def test_import_manifest_corrupted_is_ignored(device_root, tmp_path):
    s = FolderSession(INFO, device_root)
    imp = PhotoImporter(s, tmp_path)
    imp.manifest_path.write_text("{lixo", encoding="utf-8")
    assert PhotoImporter(s, tmp_path).plan().found == 6


def test_import_without_dcim(tmp_path):
    root = tmp_path / "vazio"
    root.mkdir()
    assert PhotoImporter(FolderSession(INFO, root), tmp_path / "d").plan().found == 0


# --- conversão ----------------------------------------------------------------------
def test_to_jpeg_converts_and_keeps_date(tmp_path):
    from PIL import Image

    src = tmp_path / "foto.png"
    Image.new("RGB", (40, 30), (200, 10, 10)).save(src)
    os.utime(src, (1_650_000_000, 1_650_000_000))
    out = to_jpeg(src)
    assert out.name == "foto.jpg" and not src.exists()
    assert int(out.stat().st_mtime) == 1_650_000_000
    with Image.open(out) as im:
        assert im.format == "JPEG" and im.size == (40, 30)
    assert not list(tmp_path.glob(".ponte-*"))


def test_postprocess_failure_keeps_original(session, tmp_path):
    def boom(path):
        raise RuntimeError("conversor quebrado")

    engine = TransferEngine(session, postprocess=boom)
    result = engine.run(engine.plan_download([session.stat("/DCIM/100APPLE/IMG_0001.JPG")], tmp_path))
    assert result.ok and (tmp_path / "IMG_0001.JPG").exists()


# --- Wi‑Fi ----------------------------------------------------------------------------
@pytest.fixture
def server(tmp_path):
    events = []
    srv = ShareServer(tmp_path / "inbox", on_event=lambda k, d: events.append((k, d)),
                      ports=(0,), bind="127.0.0.1")
    srv.start()
    srv.events = events
    yield srv
    srv.stop()


def req(url, method="GET", data=None):
    r = urllib.request.Request(url, data=data, method=method)
    return urllib.request.urlopen(r, timeout=5)


def test_wifi_page_requires_token(server):
    base = f"http://127.0.0.1:{server.port}"
    with req(server.url("127.0.0.1")) as r:
        page = r.read().decode()
    assert "Enviar para o computador" in page and r.headers["Cache-Control"] == "no-store"
    for bad in ("/", "/errado/", f"/{server.token[:-1]}x/api/files"):
        with pytest.raises(urllib.error.HTTPError) as e:
            req(base + bad)
        assert e.value.code == 404


def test_wifi_upload_is_sanitized_and_atomic(server, tmp_path):
    url = server.url("127.0.0.1") + "upload?name=" + urllib.parse.quote("../../segredo:arquivo?.zip")
    with req(url, "PUT", b"PK\x03\x04" + b"z" * 1000) as r:
        info = json.loads(r.read())
    saved = tmp_path / "inbox" / info["name"]
    assert saved.read_bytes().startswith(b"PK") and saved.parent == tmp_path / "inbox"
    assert ".." not in info["name"] and ":" not in info["name"]
    # mesmo nome de novo: não sobrescreve
    with req(url, "PUT", b"segundo") as r:
        second = json.loads(r.read())["name"]
    assert second != info["name"]
    assert any(k == "received" for k, _ in server.events)
    assert not list((tmp_path / "inbox").glob(".ponte-*"))


def test_wifi_has_no_size_limit_only_disk_space(tmp_path, monkeypatch):
    import ponte.core.wifi_share as ws

    srv = ShareServer(tmp_path / "inbox", ports=(0,), bind="127.0.0.1")  # sem max_upload
    assert srv.max_upload is None
    srv.start()
    try:
        big = b"x" * 3_000_000
        with req(srv.url("127.0.0.1") + "upload?name=grande.bin", "PUT", big) as r:
            assert json.loads(r.read())["size"] == len(big)

        # disco "cheio": recusa com 507 antes de gravar qualquer coisa
        class Usage:
            free = 1000

        monkeypatch.setattr(ws.shutil, "disk_usage", lambda p: Usage)
        with pytest.raises((urllib.error.HTTPError, urllib.error.URLError)) as e:
            req(srv.url("127.0.0.1") + "upload?name=nao.bin", "PUT", b"y" * 5000)
        if isinstance(e.value, urllib.error.HTTPError):
            assert e.value.code == 507
        assert not (tmp_path / "inbox" / "nao.bin").exists()
    finally:
        srv.stop()


def test_wifi_download_shared(server, tmp_path):
    f = tmp_path / "relatório final.pdf"
    f.write_bytes(b"%PDF-1.7 conteudo")
    fid = server.share(f)
    with req(server.url("127.0.0.1") + "api/files") as r:
        listing = json.loads(r.read())
    assert listing == [{"id": fid, "name": "relatório final.pdf", "size": f.stat().st_size}]
    with req(server.url("127.0.0.1") + f"f/{fid}") as r:
        assert r.read() == f.read_bytes()
        assert "UTF-8''relat%C3%B3rio" in r.headers["Content-Disposition"]
    server.unshare(fid)
    with pytest.raises(urllib.error.HTTPError):
        req(server.url("127.0.0.1") + f"f/{fid}")


def test_lan_addresses_returns_something():
    ips = lan_addresses()
    assert ips and all(ip.count(".") == 3 for ip in ips)


def test_wifi_locks_to_first_device(server):
    url = server.url("127.0.0.1") + "api/files"
    with req(url) as r:
        assert r.status == 200
    assert server.client_ip == "127.0.0.1"
    assert ("client", {"ip": "127.0.0.1"}) in server.events
    server.client_ip = "10.9.9.9"  # outro aparelho já é o dono da sessão
    with pytest.raises(urllib.error.HTTPError) as e:
        req(url)
    assert e.value.code == 403 and any(k == "blocked" for k, _ in server.events)
    server.allow_new_client()
    with req(url) as r:
        assert r.status == 200


def test_wifi_simultaneous_uploads_keep_both_files(server, tmp_path, monkeypatch):
    """Dois envios com o mesmo nome ao mesmo tempo: nenhum pode sobrescrever o outro."""
    import ponte.core.wifi_share as ws

    original = ws.unique_local_path

    def slow(path):  # aumenta a janela entre escolher o nome e gravar
        found = original(path)
        time.sleep(0.2)
        return found

    monkeypatch.setattr(ws, "unique_local_path", slow)
    url = server.url("127.0.0.1") + "upload?name=foto.jpg"
    bodies = [b"primeira", b"segunda", b"terceira"]
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda b: req(url, "PUT", b).read(), bodies))
    assert sorted(p.read_bytes() for p in (tmp_path / "inbox").iterdir()) == sorted(bodies)


def test_wifi_admits_only_one_of_two_simultaneous_devices(tmp_path):
    class SlowRead(ShareServer):
        """Pausa logo depois de ler client_ip, para as duas threads chegarem juntas."""

        @property
        def client_ip(self):
            value = self.__dict__.get("ip")
            time.sleep(0.1)
            return value

        @client_ip.setter
        def client_ip(self, value):
            self.__dict__["ip"] = value

    srv = SlowRead(tmp_path)
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(srv.admit, ["10.0.0.1", "10.0.0.2"])) == [False, True]


def test_wifi_keeps_token_when_restarted(tmp_path):
    a = ShareServer(tmp_path, ports=(0,), bind="127.0.0.1")
    b = ShareServer(tmp_path, ports=(0,), bind="127.0.0.1", token=a.token)
    assert a.token == b.token and len(a.token) >= 20


def test_wifi_write_failure_answers_with_error(server, tmp_path, monkeypatch):
    import ponte.core.wifi_share as ws

    def disk_error(*_args):
        raise OSError("disco com defeito")

    events = []
    server.on_event = lambda kind, data: events.append(kind)
    monkeypatch.setattr(ws.os, "replace", disk_error)
    with pytest.raises(urllib.error.HTTPError) as err:
        req(server.url("127.0.0.1") + "upload?name=foto.jpg", "PUT", b"dados")
    assert err.value.code == 500
    assert "failed" in events and list((tmp_path / "inbox").iterdir()) == []
