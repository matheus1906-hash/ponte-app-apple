"""Backend Android de ponta a ponta contra um servidor ADB falso (socket real)."""

import os
import socket
import time

import pytest
from fake_adb import INTERNAL, FakePhone

from ponte.cli import main
from ponte.core.adb import AdbClient
from ponte.core.backend import (
    BackendUnavailableError,
    DeviceDisconnectedError,
    DeviceError,
    DeviceLockedError,
    DeviceSession,
    NotTrustedError,
    PermissionDeniedError,
    RemoteFileNotFoundError,
)
from ponte.core.backend_android import AndroidDeviceManager
from ponte.core.gallery import GallerySession
from ponte.core.importer import PhotoImporter
from ponte.core.transfer import CancelToken, ConflictPolicy, TransferEngine, VerifyMode

GB = 1024 ** 3


@pytest.fixture
def phone(tmp_path):
    fake = FakePhone(tmp_path / "phone")
    yield fake
    fake.close()


@pytest.fixture
def manager(phone):
    return AndroidDeviceManager(AdbClient(phone.port))


@pytest.fixture
def session(manager):
    s = manager.open_media("SERIAL1")
    yield s
    s.close()


def put(phone, path, data=b"x"):
    p = phone.local(f"{INTERNAL}/{path}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return p


# -- aparelhos ---------------------------------------------------------------
def test_device_is_described_once(phone, manager):
    [d] = manager.list_devices()
    assert (d.name, d.model, d.os_label, d.connection.value, d.kind) == (
        "Celular da Ana", "Pixel 9", "Android 16", "USB", "Android")
    phone.services.clear()
    manager.list_devices()
    assert phone.services == ["host:devices-l"]  # a busca a cada 2,5 s não repete consultas ao aparelho


def test_unauthorized_phone_is_listed_and_open_explains(phone, manager):
    phone.lines = ["SERIAL1 unauthorized usb:1-2 transport_id:1", "SERIAL2 offline transport_id:2"]
    phone.refuse = "device unauthorized.\nThis adb server's $ADB_VENDOR_KEYS is not set"
    [d] = manager.list_devices()
    assert (d.udid, d.trusted, d.platform) == ("SERIAL1", False, "android")
    with pytest.raises(NotTrustedError, match="Permitir"):
        manager.open_media("SERIAL1")


def test_linux_without_usb_rules(phone, manager):
    phone.lines = ["SERIAL1 no permissions (missing udev rules?); see [http://x] usb:1-2 transport_id:1"]
    phone.refuse = "insufficient permissions for device: missing udev rules?"
    assert len(manager.list_devices()) == 1
    with pytest.raises(PermissionDeniedError, match="regras"):
        manager.open_media("SERIAL1")


def test_new_phone_without_the_android_folder(phone, manager):
    for folder in ("Android/media/com.whatsapp", "Android/media", "Android/data", "Android"):
        phone.local(f"{INTERNAL}/{folder}").rmdir()  # visto num Android 9 recém-instalado
    assert manager.open_media("SERIAL1").home_path == f"{INTERNAL}/DCIM"
    assert manager.list_shared_apps("SERIAL1") == []


def test_locked_old_and_unplugged_phones(phone, manager):
    for state in ("locked", "starting"):  # com senha e logo depois de ligar
        setattr(phone, state, True)
        with pytest.raises(DeviceLockedError):
            manager.open_media("SERIAL1")
        setattr(phone, state, False)
    phone.features = ["cmd"]
    with pytest.raises(DeviceError, match="Android 8"):
        manager.open_media("SERIAL1")
    phone.features, phone.refuse = ["shell_v2", "stat_v2"], "device 'SERIAL1' not found"
    with pytest.raises(DeviceDisconnectedError):
        manager.open_media("SERIAL1")


def test_no_server_and_no_adb_is_a_friendly_error(monkeypatch):
    monkeypatch.setattr("ponte.core.adb.find_adb", lambda: None)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    client = AdbClient(port)
    with pytest.raises(BackendUnavailableError, match="não foi encontrado"):
        AndroidDeviceManager(client).list_devices()
    start = time.monotonic()
    with pytest.raises(BackendUnavailableError, match="não foi encontrado"):
        AndroidDeviceManager(client).list_devices()
    assert time.monotonic() - start < 0.5  # não paga de novo a espera da conexão recusada


def test_status(manager):
    st = manager.device_status("SERIAL1")
    assert (st.battery, st.charging, st.total_bytes, st.free_bytes) == (81, True, 1000 * 1024, 600 * 1024)


# -- arquivos ----------------------------------------------------------------
def test_roundtrip_with_hash(phone, session, tmp_path):
    assert isinstance(session, DeviceSession)
    data = os.urandom(3 * 1024 * 1024 + 17)
    names = ["vídeo, férias (1).mp4", "foto 😀.jpg", "vazio.txt"]
    for name, content in zip(names, (data, b"j" * 70_000, b"")):
        (tmp_path / name).write_bytes(content)
    engine = TransferEngine(session, verify=VerifyMode.HASH)
    up = engine.run(engine.plan_upload([tmp_path / n for n in names], f"{INTERNAL}/Download"))
    assert up.ok, up.failed
    assert session.read_head(f"{INTERNAL}/Download/{names[0]}", 1000) == data[:1000]
    down = engine.run(engine.plan_download(session.listdir(f"{INTERNAL}/Download"), tmp_path / "volta"))
    assert down.ok and (tmp_path / "volta" / names[0]).read_bytes() == data
    assert sorted(p.name for p in (tmp_path / "volta").iterdir()) == sorted(names)


def test_malicious_names_never_become_commands(phone, session):
    if os.name == "nt":
        name = "a'; rm -rf $(sdcard) & `x`.jpg"
    else:
        name = "a'; rm -rf $(sdcard) & `x` | \"y\".jpg"
    victim, target = put(phone, "DCIM/Camera/importante.jpg"), put(phone, f"Download/{name}")
    session.rename(f"{INTERNAL}/Download/{name}", f"{INTERNAL}/Download/{name}2")
    session.mkdir(f"{INTERNAL}/Download/{name}")
    session.remove(f"{INTERNAL}/Download/{name}2")
    assert target.is_dir() and victim.exists()
    session.remove(f"{INTERNAL}/Download/{name}")
    assert not target.exists() and victim.exists()


def test_rename_over_a_folder_does_not_move_into_it(phone, session):
    src = put(phone, "Download/a.txt")
    phone.local(f"{INTERNAL}/Download/pasta").mkdir()
    with pytest.raises(DeviceError, match="Já existe uma pasta"):
        session.rename(f"{INTERNAL}/Download/a.txt", f"{INTERNAL}/Download/pasta")
    assert src.exists()


@pytest.mark.parametrize("path", ["/", "/sdcard", "/sdcard/", "/storage", INTERNAL,
                                  f"{INTERNAL}/", "/storage/ABCD-1234", "/data/local/tmp/x"])
def test_volumes_and_system_are_never_touched(phone, path):
    phone.local("/storage/ABCD-1234").mkdir()
    session = AndroidDeviceManager(AdbClient(phone.port)).open_media("SERIAL1")
    phone.services.clear()
    for action in (lambda: session.remove(path), lambda: session.rename(path, f"{INTERNAL}/x"),
                   lambda: session.write_chunks(path, [b"x"])):
        with pytest.raises(PermissionDeniedError):
            action()
    assert phone.services == []


def test_missing_items(session):
    for action in (session.stat, session.listdir, session.remove, lambda p: list(session.read_chunks(p))):
        with pytest.raises(RemoteFileNotFoundError):
            action(f"{INTERNAL}/nao-existe")
    assert not session.exists(f"{INTERNAL}/nao-existe")


@pytest.mark.parametrize("features", [["shell_v2", "stat_v2", "ls_v2"], ["shell_v2", "stat_v2"]])
def test_sizes_above_4gb(phone, manager, features):
    phone.features = features  # sem ls_v2: Android 8 a 10
    put(phone, "DCIM/Camera/longo.mp4")
    phone.sizes["longo.mp4"] = 5 * GB + 3
    for i in range(150):  # mais que dois lotes de consultas
        put(phone, f"DCIM/Camera/{i}.jpg", b"x" * i)
    sizes = {e.name: e.size for e in manager.open_media("SERIAL1").listdir(f"{INTERNAL}/DCIM/Camera")}
    assert sizes == {"longo.mp4": 5 * GB + 3, **{f"{i}.jpg": i for i in range(150)}}


def test_cable_pulled_during_download_leaves_nothing(phone, session, tmp_path):
    put(phone, "DCIM/Camera/v.mp4", b"v" * 400_000)
    phone.drop_after = 100_000
    engine = TransferEngine(session)
    result = engine.run(engine.plan_download(session.listdir(f"{INTERNAL}/DCIM/Camera"), tmp_path / "out"))
    assert "desconectado" in result.failed[0][1] and list((tmp_path / "out").iterdir()) == []


def test_hash_catches_bytes_changed_on_the_way(phone, session, tmp_path):
    put(phone, "DCIM/Camera/v.mp4", b"v" * 400_000)
    phone.corrupt = True  # mesmo tamanho, conteúdo diferente
    engine = TransferEngine(session, verify=VerifyMode.HASH)
    items = engine.plan_download(session.listdir(f"{INTERNAL}/DCIM/Camera"), tmp_path / "out")
    assert "SHA-256" in engine.run(items).failed[0][1] and list((tmp_path / "out").iterdir()) == []
    phone.corrupt = False
    assert engine.run(items).ok


def test_cancel_and_full_phone_during_upload_leave_nothing(phone, session, tmp_path):
    big = tmp_path / "big.bin"
    big.write_bytes(b"b" * (6 * 1024 * 1024))
    cancel = CancelToken()
    engine = TransferEngine(session, progress_interval=0)
    items = engine.plan_upload([big], f"{INTERNAL}/Download")
    assert engine.run(items, lambda p: p.bytes_done and cancel.cancel(), cancel).cancelled
    phone.full_after = 100_000
    result = engine.run(items)
    assert result.failed, "o celular cheio precisa aparecer como falha"
    phone.full_after = None
    assert engine.run(items).ok  # a sessão continua servindo depois das duas falhas
    assert [p.name for p in phone.local(f"{INTERNAL}/Download").iterdir()] == ["big.bin"]


def test_overwrite_replaces_the_file(phone, session, tmp_path):
    old = put(phone, "Download/a.txt", b"antigo")
    (tmp_path / "a.txt").write_bytes(b"novo!")
    engine = TransferEngine(session, policy=ConflictPolicy.OVERWRITE)
    assert engine.run(engine.plan_upload([tmp_path / "a.txt"], f"{INTERNAL}/Download")).ok
    assert old.read_bytes() == b"novo!" and len(list(old.parent.iterdir())) == 1


# -- galeria, importação e apps ----------------------------------------------
def test_gallery_covers_sd_card_and_whatsapp_and_respects_nomedia(phone, manager, tmp_path):
    put(phone, "DCIM/Camera/a.jpg")
    put(phone, "DCIM/.thumbnails/t.jpg")
    put(phone, "Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images/w.jpg")
    put(phone, "Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images/Private/oculta.jpg")
    put(phone, "Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images/Private/.nomedia")
    card = phone.local("/storage/ABCD-1234/DCIM/Camera")
    card.mkdir(parents=True)
    (card / "a.jpg").write_bytes(b"sd")
    session = manager.open_media("SERIAL1")
    paths = {e.path for e in GallerySession(session).listdir("/")}
    assert {p.rsplit("/", 1)[1] for p in paths} == {"a.jpg", "w.jpg"} and len(paths) == 3

    importer = PhotoImporter(session, tmp_path / "fotos")
    plan = importer.plan()
    result = TransferEngine(session, policy=ConflictPolicy.SKIP_IDENTICAL).run(plan.items)
    importer.record(plan, result)
    assert len(plan.items) == 3 and result.ok
    assert PhotoImporter(session, tmp_path / "fotos").plan().items == []


@pytest.mark.parametrize("old", [True, False])
def test_uploaded_photo_is_announced_to_old_android(phone, manager, tmp_path, old):
    if old:
        phone.features.remove("ls_v2")
    for name in ("férias 1.jpg", "nota.txt"):
        (tmp_path / name).write_bytes(b"x")
    session = manager.open_media("SERIAL1")
    engine = TransferEngine(session)
    assert engine.run(engine.plan_upload([tmp_path / "férias 1.jpg", tmp_path / "nota.txt"], f"{INTERNAL}/DCIM")).ok
    assert phone.announced == ([f"file://{INTERNAL}/DCIM/férias 1.jpg"] if old else [])


def test_import_reports_a_forbidden_subfolder(phone, session, tmp_path, monkeypatch):
    put(phone, "DCIM/Camera/a.jpg")
    real = session.iter_listdir

    def listing(path):
        if path.endswith("/Camera"):
            raise PermissionDeniedError("proibido")
        return real(path)

    monkeypatch.setattr(session, "iter_listdir", listing)
    assert list(GallerySession(session).listdir("/")) == []
    with pytest.raises(PermissionDeniedError):
        PhotoImporter(session, tmp_path / "fotos").plan()


def test_app_folders(phone, manager):
    put(phone, "Android/data/com.exemplo.jogo/files/save.dat")
    put(phone, "Android/data/com.android.sistema/x")
    apps = manager.list_shared_apps("SERIAL1")
    assert [(a.bundle_id, a.name) for a in apps] == [
        ("com.whatsapp", "WhatsApp"), ("com.exemplo.jogo", "com.exemplo.jogo")]
    session = manager.open_app("SERIAL1", "com.exemplo.jogo")
    assert session.home_path == session.root_path == f"{INTERNAL}/Android/data/com.exemplo.jogo"
    assert [e.name for e in session.listdir(session.home_path)] == ["files"]
    with pytest.raises(RemoteFileNotFoundError):
        manager.open_app("SERIAL1", "nao.existe")


def test_cli(phone, manager, tmp_path, capsys):
    put(phone, "Download/nota.txt", b"oi")
    assert main(["devices"], manager=manager) == 0
    assert "Celular da Ana  Pixel 9  Android 16  USB" in capsys.readouterr().out
    assert main(["pull", "/sdcard/Download/nota.txt", str(tmp_path / "o"), "-q"], manager=manager) == 0
    assert (tmp_path / "o" / "nota.txt").read_bytes() == b"oi"
    assert main(["push", str(tmp_path / "o" / "nota.txt"), "/sdcard/Pictures", "-q"], manager=manager) == 0
    assert phone.local(f"{INTERNAL}/Pictures/nota.txt").exists()
