"""iPhone e Android juntos: a falha de uma plataforma nunca pode derrubar a outra."""

import threading
from pathlib import Path

import pytest

from ponte.core.backend import (
    BackendUnavailableError,
    CombinedDeviceManager,
    DeviceDisconnectedError,
    DeviceManager,
)
from ponte.core.backend_mock import FolderDeviceManager
from ponte.core.gallery import GallerySession
from ponte.core.importer import PhotoImporter
from ponte.core.models import AppInfo, DeviceInfo

IPHONE = DeviceInfo("IPHONE", "iPhone Teste", "iPhone15,2", "18.1")
ANDROID = DeviceInfo("ANDROID", "Android Teste", "Pixel 9", "16", platform="android")


def fake(info: DeviceInfo, root: Path) -> FolderDeviceManager:
    (root / "media" / "DCIM").mkdir(parents=True)
    (root / "media" / "DCIM" / f"{info.udid}.JPG").write_bytes(b"x")
    return FolderDeviceManager({info.udid: (info, root)}, {info.udid: [AppInfo("app", f"App {info.udid}")]})


@pytest.fixture
def pair(tmp_path):
    ios, android = fake(IPHONE, tmp_path / "i"), fake(ANDROID, tmp_path / "a")
    return CombinedDeviceManager([ios, android]), ios, android


def break_down(manager, message="serviço parado"):
    def fail():
        raise BackendUnavailableError(message)

    manager.list_devices = fail


def test_lists_both_and_routes_each_device_to_its_manager(pair):
    manager, *_ = pair
    assert isinstance(manager, DeviceManager)
    assert manager.list_devices() == [IPHONE, ANDROID]
    for info in (IPHONE, ANDROID):
        assert [e.name for e in manager.open_media(info.udid).listdir("/DCIM")] == [f"{info.udid}.JPG"]
        assert manager.list_shared_apps(info.udid)[0].name == f"App {info.udid}"
        assert manager.device_status(info.udid).battery == 76


def test_one_platform_failing_keeps_the_other_and_its_own_last_devices(pair):
    manager, ios, _ = pair
    manager.list_devices()
    break_down(ios)
    assert manager.list_devices() == [IPHONE, ANDROID]  # o iPhone aberto não some por uma falha momentânea
    del ios.list_devices
    ios._devices.clear()
    assert manager.list_devices() == [ANDROID]  # voltou a responder: agora sim, foi desconectado


def test_missing_backend_from_the_start_does_not_block_the_other(pair):
    manager, ios, _ = pair
    break_down(ios)
    assert manager.list_devices() == [ANDROID]


def test_error_goes_up_when_every_platform_fails(pair):
    manager, ios, android = pair
    break_down(ios, "sem Apple")
    break_down(android, "sem ADB")
    with pytest.raises(BackendUnavailableError, match="sem Apple"):
        manager.list_devices()


def test_platforms_are_polled_in_parallel(pair):
    manager, ios, android = pair
    together = threading.Barrier(2, timeout=5)  # só abre se as duas buscas estiverem rodando ao mesmo tempo
    for m, info in ((ios, IPHONE), (android, ANDROID)):
        m.list_devices = lambda info=info: together.wait() is not None and [info]
    assert manager.list_devices() == [IPHONE, ANDROID]


def test_unknown_device_is_a_friendly_error_but_a_seen_one_is_not_forgotten(pair):
    manager, ios, _ = pair
    with pytest.raises(DeviceDisconnectedError):
        manager.open_media("NUNCA-VISTO")
    manager.list_devices()
    ios._devices.clear()
    manager.list_devices()
    assert "app" in manager.app_names("IPHONE")  # o explorador do backup abre com o iPhone já desconectado


def test_gallery_and_import_use_the_folders_the_session_declares(tmp_path):
    session = fake(ANDROID, tmp_path / "a").open_media("ANDROID")
    session.mkdir("/storage/emulated/0/Pictures")
    session.write_chunks("/storage/emulated/0/Pictures/a.jpg", [b"a"])
    session.media_roots = ("/storage/emulated/0/Pictures", "/storage/emulated/0/Movies")  # Movies não existe
    assert [e.name for e in GallerySession(session).listdir("/")] == ["a.jpg"]
    assert [e.name for e in PhotoImporter(session, tmp_path / "out").scan()] == ["a.jpg"]


def test_labels_per_platform():
    assert (IPHONE.kind, IPHONE.os_label) == ("iPhone", "iOS 18.1")
    assert (ANDROID.kind, ANDROID.os_label) == ("Android", "Android 16")
    assert DeviceInfo("X", "Sem versão").os_label == ""
