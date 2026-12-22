"""App Arquivos ("No meu iPhone") via backup e Galeria unificada."""

import hashlib
import os
import time
from pathlib import Path

import pytest

from ponte.core.backend import OperationCancelled, PermissionDeniedError, RemoteFileNotFoundError
from ponte.core.backend_mock import FolderSession, create_demo_manager
from ponte.core.backup_files import (
    LOCAL_STORAGE_DOMAIN,
    BackupFilesSession,
    BackupMissingError,
    BackupPasswordError,
    has_snapshot,
    last_backup_time,
    parse_mbfile,
    write_fake_backup,
)
from ponte.core.gallery import GallerySession, build_groups, group_key
from ponte.core.models import FileEntry
from ponte.core.transfer import CancelToken, TransferEngine, VerifyMode

from conftest import INFO

FILES = {
    "projeto.zip": b"PK\x03\x04" + b"z" * 5000,
    "Downloads/foto.jpg": b"\xff\xd8" + b"j" * 300,
    "Downloads/Sub pasta/nota.txt": b"oi",
    "vazio.txt": b"",
}


@pytest.fixture
def snap(tmp_path):
    s = tmp_path / "backups" / INFO.udid
    write_fake_backup(s, FILES, extra_rows=[
        ("aa11", LOCAL_STORAGE_DOMAIN, "File Provider Storage/.Trash/apagado.txt", 1, None),
        ("bb22", "HomeDomain", "Library/Preferences/x.plist", 1, None),
        ("cc33", LOCAL_STORAGE_DOMAIN, "File Provider Storage/link", 4, None),
    ])
    return s


def test_tree_is_rebuilt_from_manifest(snap):
    s = BackupFilesSession(INFO, snap)
    root = sorted(e.name for e in s.listdir("/"))
    assert root == ["Downloads", "projeto.zip", "vazio.txt"]  # sem .Trash, sem link, sem outros domínios
    assert sorted(e.name for e in s.listdir("/Downloads")) == ["Sub pasta", "foto.jpg"]
    zip_entry = s.stat("/projeto.zip")
    assert zip_entry.size == len(FILES["projeto.zip"]) and not zip_entry.is_dir and zip_entry.ctime
    assert s.file_count == 4
    assert s.read_head("/Downloads/foto.jpg", 2) == b"\xff\xd8"
    with pytest.raises(RemoteFileNotFoundError):
        s.stat("/.Trash/apagado.txt")


def test_download_from_backup_is_byte_exact(snap, tmp_path):
    s = BackupFilesSession(INFO, snap)
    out = tmp_path / "out"
    engine = TransferEngine(s, verify=VerifyMode.HASH)
    result = engine.run(engine.plan_download(s.listdir("/"), out))
    assert result.ok and len(result.copied) == 4
    for rel, data in FILES.items():
        assert (out / rel).read_bytes() == data
    assert (out / "Downloads" / "Sub pasta" / "nota.txt").read_bytes() == b"oi"


def test_backup_session_is_read_only(snap):
    s = BackupFilesSession(INFO, snap)
    for action in (lambda: s.mkdir("/x"), lambda: s.remove("/projeto.zip"),
                   lambda: s.rename("/projeto.zip", "/y"), lambda: s.write_chunks("/z", [b"1"])):
        with pytest.raises(PermissionDeniedError):
            action()


def test_missing_and_encrypted_backups(tmp_path):
    with pytest.raises(BackupMissingError):
        BackupFilesSession(INFO, tmp_path / "nada")
    enc = tmp_path / "enc"
    write_fake_backup(enc, {"a.txt": b"x"}, encrypted=True)
    with pytest.raises(BackupPasswordError):
        BackupFilesSession(INFO, enc)  # sem senha


def test_mbfile_parser_tolerates_garbage():
    assert parse_mbfile(None) == (None, None, None)
    assert parse_mbfile(b"lixo") == (None, None, None)


def test_mock_backup_flow_and_cancel(tmp_path):
    manager = create_demo_manager(tmp_path / "dev")
    udid = manager.list_devices()[0].udid
    base = tmp_path / "backups"
    seen = []
    snap = manager.backup_files_app(udid, base, seen.append, CancelToken())
    assert has_snapshot(base, udid) and seen[-1] == 100.0 and last_backup_time(snap)
    s = BackupFilesSession(manager.list_devices()[0], snap)
    assert {e.name for e in s.listdir("/")} >= {"Downloads", "Documentos", "lista de compras.txt"}
    assert any(e.name == "projeto.zip" for e in s.listdir("/Downloads"))

    cancel = CancelToken()
    cancel.cancel()
    with pytest.raises(OperationCancelled):
        manager.backup_files_app(udid, tmp_path / "outro", lambda p: None, cancel)


# --- Galeria -------------------------------------------------------------------
def test_gallery_merges_all_dcim_folders(tmp_path):
    manager = create_demo_manager(tmp_path / "dev")
    media = manager.open_media(manager.list_devices()[0].udid)
    g = GallerySession(media)
    entries = g.listdir("/")
    assert all(not e.is_dir for e in entries)
    dcim = {e.path.split("/")[2] for e in entries if e.path.startswith("/DCIM/")}
    assert dcim == {"100APPLE", "101APPLE"}
    # originais que o iCloud já baixou também entram
    assert g.counts == {"/DCIM": 21, "/PhotoData/CPLAssets": 2}
    assert any(e.path.startswith("/PhotoData/CPLAssets/") for e in entries)
    newest = max(entries, key=lambda e: e.created or 0)
    assert newest.path.startswith("/DCIM/101APPLE/")  # a mais nova está na pasta mais nova
    assert g.read_head(newest.path, 2) == b"\xff\xd8"


def test_groups_by_day_month_year():
    now = time.time()
    day = 86400
    entries = [FileEntry(f"f{i}.jpg", f"/f{i}.jpg", False, 1, now - d * day) for i, d in
               enumerate((0, 0, 1, 40, 400))]
    days = build_groups(entries, "day")
    assert days[0][1] == "Hoje" and days[0][2] == 2 and days[1][1] == "Ontem"
    months = build_groups(entries, "month")
    assert [k for k, _, _ in months] == sorted([k for k, _, _ in months], reverse=True)
    years = build_groups(entries, "year")
    assert sum(n for _, _, n in years) == 5
    assert group_key(None, "day") == ("0000", "Sem data")


def test_library_counts_reads_photos_db(tmp_path):
    from ponte.core.gallery import library_counts

    manager = create_demo_manager(tmp_path / "dev")
    media = manager.open_media(manager.list_devices()[0].udid)
    assert library_counts(media) == (60, 4)  # o item na lixeira não conta


def test_library_counts_missing_db(device_root):
    from ponte.core.gallery import library_counts

    assert library_counts(FolderSession(INFO, device_root)) is None


def test_gallery_skips_hidden_and_non_media(device_root):
    (device_root / "DCIM" / ".MISC" / "Incoming").mkdir(parents=True)
    (device_root / "DCIM" / ".MISC" / "Incoming" / "x.JPG").write_bytes(b"x")
    (device_root / "DCIM" / "100APPLE" / "info.plist").write_bytes(b"x")
    g = GallerySession(FolderSession(INFO, device_root))
    names = {e.name for e in g.listdir("/")}
    assert "x.JPG" not in names and "info.plist" not in names and len(names) == 6


def test_full_explorer_shows_every_app_and_hides_passwords(tmp_path):
    from ponte.core.backup_files import FILES_FOLDER

    snap = tmp_path / "full" / INFO.udid
    write_fake_backup(snap, {"projeto.zip": b"PK" + b"1" * 100}, other_domains={
        ("AppDomain-net.whatsapp.WhatsApp", "Documents/foto.jpg"): b"\xff\xd8wa",
        ("AppDomainGroup-group.net.whatsapp.WhatsApp.shared", "Message/Media/a.mp4"): b"video",
        ("AppDomainPlugin-com.x.share", "Library/p.plist"): b"p",
        ("CameraRollDomain", "Media/DCIM/100APPLE/IMG_1.HEIC"): b"heic",
        ("HomeDomain", "Library/SMS/sms.db"): b"sqlite",
        ("KeychainDomain", "keychain-backup.plist"): b"segredo",
        ("SysContainerDomain-com.apple.x", "Library/a.txt"): b"a",
    })
    s = BackupFilesSession(INFO, snap, scope="all", app_names={"net.whatsapp.WhatsApp": "WhatsApp"})
    top = sorted(e.name for e in s.listdir("/"))
    assert top == sorted(["Apps", "Grupos de apps (dados compartilhados)", "Extensões de apps",
                          "Sistema", FILES_FOLDER])
    assert [e.name for e in s.listdir("/Apps")] == ["WhatsApp (net.whatsapp.WhatsApp)"]
    wa = "/Apps/WhatsApp (net.whatsapp.WhatsApp)/Documents/foto.jpg"
    assert b"".join(s.read_chunks(wa)) == b"\xff\xd8wa"
    assert any(e.name == "projeto.zip" for e in s.listdir("/" + FILES_FOLDER))
    system = {e.name for e in s.listdir("/Sistema")}
    assert "Rolo da câmera" in system and "Dados do sistema e de apps da Apple" in system
    assert all("Keychain" not in e.name for e in s.listdir("/Sistema"))  # senhas nunca aparecem
    assert s.file_count == 7  # tudo menos o keychain


def test_files_scope_ignores_other_domains(tmp_path):
    snap = tmp_path / "s" / INFO.udid
    write_fake_backup(snap, {"a.txt": b"a"}, other_domains={("AppDomain-x.y", "Documents/b.txt"): b"b"})
    s = BackupFilesSession(INFO, snap)  # padrão: só o app Arquivos
    assert [e.name for e in s.listdir("/")] == ["a.txt"]


def test_decrypted_copies_are_deleted_after_reading(snap, tmp_path):
    """Backup criptografado: cada leitura decifra para um temporário, que não pode ficar no disco."""
    plain_dir = tmp_path / "decifrados"
    plain_dir.mkdir()

    class FakeDecryptor:
        def extract(self, rel, domain):
            out = plain_dir / f"{len(list(plain_dir.iterdir()))}.bin"
            out.write_bytes(FILES[rel.removeprefix("File Provider Storage/")])
            return out

        def close(self):
            pass

    s = BackupFilesSession(INFO, snap)
    s._decryptor = FakeDecryptor()
    assert b"".join(s.read_chunks("/projeto.zip")) == FILES["projeto.zip"]
    assert s.read_head("/Downloads/foto.jpg", 2) == b"\xff\xd8"
    stream = s.read_chunks("/projeto.zip", 1024)
    next(stream)
    stream.close()  # download cancelado no meio
    assert list(plain_dir.iterdir()) == []


def test_empty_file_missing_from_backup_reads_as_empty(snap):
    s = BackupFilesSession(INFO, snap)
    s._data_path(s._file_ids["/vazio.txt"]).unlink(missing_ok=True)  # o iPhone não guarda conteúdo de arquivo vazio
    assert list(s.read_chunks("/vazio.txt")) == [] and s.read_head("/vazio.txt", 10) == b""
