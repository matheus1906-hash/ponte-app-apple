import hashlib
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from ponte.core.backend import DeviceDisconnectedError, DeviceError
from ponte.core.backend_mock import FolderSession
from ponte.core.transfer import (
    TEMP_PREFIX,
    CancelToken,
    ConflictPolicy,
    TransferEngine,
    VerifyMode,
    cleanup_stale_temp,
    format_eta,
    format_size,
    prefetch,
)

from conftest import INFO, symlink_or_skip


def digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): digest(p) for p in sorted(root.rglob("*")) if p.is_file()}


def no_temp_left(*roots: Path) -> bool:
    return not any(p.name.startswith(TEMP_PREFIX) for r in roots for p in r.rglob("*"))


# --- download ------------------------------------------------------------------
@pytest.mark.parametrize("verify", list(VerifyMode))
def test_download_folder_identical(session, device_root, tmp_path, verify):
    out = tmp_path / "out"
    engine = TransferEngine(session, verify=verify, chunk_size=64 * 1024)
    items = engine.plan_download([session.stat("/DCIM")], out)
    result = engine.run(items)
    assert result.ok and len(result.copied) == 6
    assert tree(out / "DCIM") == tree(device_root / "DCIM")
    assert (out / "DCIM" / "Vazia").is_dir()  # pastas vazias preservadas
    assert no_temp_left(out)


def test_download_preserves_mtime(session, device_root, tmp_path):
    src = device_root / "DCIM" / "100APPLE" / "IMG_0000.JPG"
    os.utime(src, (1_600_000_000, 1_600_000_000))
    engine = TransferEngine(session)
    engine.run(engine.plan_download([session.stat("/DCIM/100APPLE/IMG_0000.JPG")], tmp_path))
    assert int((tmp_path / "IMG_0000.JPG").stat().st_mtime) == 1_600_000_000


def test_conflict_policies_download(session, tmp_path):
    entry = session.stat("/DCIM/100APPLE/IMG_0001.JPG")
    target = tmp_path / "IMG_0001.JPG"

    def run(policy):
        engine = TransferEngine(session, policy=policy)
        return engine.run(engine.plan_download([entry], tmp_path))

    assert run(ConflictPolicy.RENAME).copied
    assert run(ConflictPolicy.SKIP_IDENTICAL).skipped  # mesmo tamanho: pula
    r = run(ConflictPolicy.RENAME)
    assert Path(r.copied[0]).name == "IMG_0001 (1).JPG"
    target.write_bytes(b"diferente")
    assert run(ConflictPolicy.SKIP).skipped
    assert target.read_bytes() == b"diferente"
    run(ConflictPolicy.OVERWRITE)
    assert target.stat().st_size == entry.size


def test_disconnect_mid_file_leaves_no_partial(device_root, tmp_path):
    s = FolderSession(INFO, device_root, fail_read_after=1024 * 1024)
    engine = TransferEngine(s, chunk_size=256 * 1024)
    items = engine.plan_download([s.stat("/DCIM/100APPLE")], tmp_path)
    result = engine.run(items)
    assert not result.ok
    assert any("VID_0001.MOV" in src for src, _ in result.failed)
    assert not (tmp_path / "100APPLE" / "VID_0001.MOV").exists()
    assert no_temp_left(tmp_path)


def test_hash_verification_detects_corruption(device_root, tmp_path):
    # Leitura 1 (cópia) e releitura do disco são comparadas: simulamos bits
    # trocados alterando o arquivo temporário antes da verificação.
    s = FolderSession(INFO, device_root)
    engine = TransferEngine(s, verify=VerifyMode.HASH)
    import ponte.core.transfer as t

    original = t._hash_local
    t._hash_local = lambda path, chunk: "0" * 64
    try:
        result = engine.run(engine.plan_download([s.stat("/DCIM/100APPLE/IMG_0002.JPG")], tmp_path))
    finally:
        t._hash_local = original
    assert result.failed and "SHA-256" in result.failed[0][1]
    assert not (tmp_path / "IMG_0002.JPG").exists()
    assert no_temp_left(tmp_path)


def test_cancel_stops_and_cleans(device_root, tmp_path):
    s = FolderSession(INFO, device_root, latency=0.0)
    engine = TransferEngine(s, chunk_size=16 * 1024, prefetch_depth=0, progress_interval=0)
    cancel = CancelToken()
    items = engine.plan_download([s.stat("/DCIM/100APPLE/VID_0001.MOV")], tmp_path)

    def on_progress(p):
        if p.bytes_done > 512 * 1024:
            cancel.cancel()

    result = engine.run(items, on_progress, cancel)
    assert result.cancelled and not result.copied
    assert not (tmp_path / "VID_0001.MOV").exists()
    assert no_temp_left(tmp_path)


def test_progress_is_monotonic_and_complete(session, tmp_path):
    seen = []
    engine = TransferEngine(session, chunk_size=32 * 1024, progress_interval=0)
    items = engine.plan_download([session.stat("/DCIM")], tmp_path)
    engine.run(items, seen.append)
    done = [p.bytes_done for p in seen]
    assert done == sorted(done)
    assert seen[-1].fraction == 1.0
    assert seen[-1].files_done == seen[-1].files_total == 6


@pytest.mark.skipif(sys.platform == "win32", reason="o Windows não deixa criar o arquivo de teste com ':'")
def test_downloaded_names_are_sanitized(tmp_path):
    root = tmp_path / "dev"
    (root / "pasta").mkdir(parents=True)
    (root / "pasta" / "a:b?.txt").write_text("oi")
    (root / "pasta" / "CON.txt").write_text("oi")
    s = FolderSession(INFO, root)
    out = tmp_path / "out"
    engine = TransferEngine(s)
    result = engine.run(engine.plan_download([s.stat("/pasta")], out))
    assert result.ok
    assert sorted(p.name for p in (out / "pasta").iterdir()) == ["_CON.txt", "a_b_.txt"]


# --- upload --------------------------------------------------------------------
@pytest.mark.parametrize("verify", list(VerifyMode))
def test_upload_folder(session, device_root, tmp_path, verify):
    src = tmp_path / "Enviar"
    (src / "sub").mkdir(parents=True)
    (src / "a.bin").write_bytes(os.urandom(700_000))
    (src / "sub" / "b.txt").write_text("olá")
    engine = TransferEngine(session, verify=verify, chunk_size=100_000)
    result = engine.run(engine.plan_upload([src], "/DCIM"))
    assert result.ok and len(result.copied) == 2
    assert tree(device_root / "DCIM" / "Enviar") == tree(src)
    assert no_temp_left(device_root)


def test_upload_skips_symlinks(session, device_root, tmp_path):
    src = tmp_path / "s"
    src.mkdir()
    (src / "real.txt").write_text("x")
    symlink_or_skip(src / "link.txt", src / "real.txt")
    engine = TransferEngine(session)
    engine.run(engine.plan_upload([src], "/"))
    assert sorted(p.name for p in (device_root / "s").iterdir()) == ["real.txt"]


def test_upload_conflict_rename_and_overwrite(session, device_root, tmp_path):
    f = tmp_path / "IMG_0001.JPG"
    f.write_bytes(b"novo conteudo")
    engine = TransferEngine(session, policy=ConflictPolicy.RENAME)
    r = engine.run(engine.plan_upload([f], "/DCIM/100APPLE"))
    assert r.copied == ["/DCIM/100APPLE/IMG_0001 (1).JPG"]
    engine = TransferEngine(session, policy=ConflictPolicy.OVERWRITE)
    engine.run(engine.plan_upload([f], "/DCIM/100APPLE"))
    assert (device_root / "DCIM/100APPLE/IMG_0001.JPG").read_bytes() == b"novo conteudo"


@pytest.mark.parametrize("falha_de_vez", [False, True])
def test_overwrite_never_loses_the_old_file(device_root, tmp_path, falha_de_vez):
    """Aparelho que não renomeia por cima: o arquivo antigo só some depois que o novo está no lugar."""

    class NoClobber(FolderSession):
        def rename(self, src, dst):
            if self.exists(dst) or (falha_de_vez and src.endswith(".part")):
                raise DeviceError("não foi possível renomear")
            super().rename(src, dst)

    f = tmp_path / "IMG_0001.JPG"
    f.write_bytes(b"novo conteudo")
    folder = device_root / "DCIM/100APPLE"
    names = sorted(p.name for p in folder.iterdir())
    old = (folder / f.name).read_bytes()
    engine = TransferEngine(NoClobber(INFO, device_root), policy=ConflictPolicy.OVERWRITE)
    result = engine.run(engine.plan_upload([f], "/DCIM/100APPLE"))
    assert bool(result.failed) is falha_de_vez
    assert (folder / f.name).read_bytes() == (old if falha_de_vez else b"novo conteudo")
    assert sorted(p.name for p in folder.iterdir()) == names  # sem .part nem .ponte-old


def test_upload_disconnect_cleans_remote_temp(device_root, tmp_path):
    f = tmp_path / "grande.bin"
    f.write_bytes(os.urandom(2_000_000))
    s = FolderSession(INFO, device_root, fail_write_after=500_000)
    engine = TransferEngine(s, chunk_size=100_000)
    result = engine.run(engine.plan_upload([f], "/DCIM"))
    assert result.failed
    assert not (device_root / "DCIM" / "grande.bin").exists()
    assert no_temp_left(device_root)


def test_upload_cancel(session, device_root, tmp_path):
    f = tmp_path / "g.bin"
    f.write_bytes(os.urandom(1_000_000))
    cancel = CancelToken()
    engine = TransferEngine(session, chunk_size=50_000, progress_interval=0)
    items = engine.plan_upload([f], "/DCIM")

    def on_progress(p):
        if p.bytes_done >= 200_000:
            cancel.cancel()

    result = engine.run(items, on_progress, cancel)
    assert result.cancelled
    assert not (device_root / "DCIM" / "g.bin").exists()
    assert no_temp_left(device_root)


# --- utilidades ----------------------------------------------------------------
def test_prefetch_passes_errors_and_order():
    assert list(prefetch(iter([b"a", b"b", b"c"]), 2)) == [b"a", b"b", b"c"]

    def bad():
        yield b"1"
        raise DeviceDisconnectedError("caiu")

    with pytest.raises(DeviceDisconnectedError):
        list(prefetch(bad()))


def test_prefetch_early_close_stops_producer():
    produced = []

    def gen():
        for i in range(1000):
            produced.append(i)
            yield b"x"

    it = prefetch(gen(), 2)
    next(it)
    it.close()
    time.sleep(0.1)
    count = len(produced)
    time.sleep(0.1)
    assert len(produced) == count < 1000
    assert threading.active_count() < 50


def test_prefetch_overlaps_io():
    def slow_source():
        for _ in range(5):
            time.sleep(0.05)
            yield b"x"

    start = time.monotonic()
    for _ in prefetch(slow_source(), 4):
        time.sleep(0.05)  # "gravação" lenta
    assert time.monotonic() - start < 0.45  # sequencial seria ~0.5 s


def test_cleanup_stale_temp(tmp_path):
    old = tmp_path / f"{TEMP_PREFIX}abc.part"
    old.write_bytes(b"x")
    os.utime(old, (0, 0))
    fresh = tmp_path / f"{TEMP_PREFIX}def.part"
    fresh.write_bytes(b"x")
    keep = tmp_path / "foto.jpg"
    keep.write_bytes(b"x")
    assert cleanup_stale_temp(tmp_path) == 1
    assert not old.exists() and fresh.exists() and keep.exists()


def test_formatters():
    assert format_size(500) == "500 B"
    assert format_size(1536) == "1,5 KB"
    assert format_size(3 * 1024**3) == "3,0 GB"
    assert format_eta(None) == "calculando…"
    assert format_eta(42) == "42 s"
    assert format_eta(125) == "2 min 05 s"
    assert format_eta(3700) == "1 h 01 min"
