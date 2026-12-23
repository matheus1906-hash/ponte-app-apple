"""Testa o backend real com um pymobiledevice3 falso (sync e async)."""

import sys
import types
from datetime import datetime, timezone

import pymobiledevice3.services.mobilebackup2 as real  # antes de fake_pmd3 trocar os módulos
import pytest

from ponte.core.backend import (
    BackendUnavailableError,
    DeviceDisconnectedError,
    DeviceError,
    DeviceLockedError,
    NotTrustedError,
    RemoteFileNotFoundError,
)
from ponte.core.transfer import TransferEngine, VerifyMode


# --- dublês de erros com os mesmos nomes da biblioteca ------------------------
class PairingError(Exception): ...
class PairingDialogResponsePendingError(PairingError): ...
class PasswordRequiredError(PairingError): ...  # como na pymobiledevice3: herda de PairingError
class ConnectionTerminatedError(Exception): ...
class AfcFileNotFoundError(Exception): ...
class ConnectionFailedToUsbmuxdError(Exception): ...


class FakeAfc:
    """Sistema de arquivos AFC em memória."""

    def __init__(self, files=None):
        self.files = dict(files or {})  # caminho -> bytes
        self.dirs = {"/", "/DCIM", "/DCIM/100APPLE", "/Documents"}
        self.handles = {}
        self.next = 1
        self.fail_reads = False

    def _parent_ok(self, p):
        return p.rsplit("/", 1)[0] or "/" in self.dirs

    def listdir(self, path):
        if path not in self.dirs:
            raise AfcFileNotFoundError(path)
        pre = path.rstrip("/") + "/"
        names = {k[len(pre):].split("/")[0] for k in [*self.files, *self.dirs] if k.startswith(pre) and k != path}
        return [".", "..", *sorted(n for n in names if n)]

    def stat(self, path):
        mtime = datetime(2024, 5, 1, tzinfo=timezone.utc)
        if path in self.dirs:
            return {"st_ifmt": "S_IFDIR", "st_size": 102, "st_mtime": mtime}
        if path in self.files:
            return {"st_ifmt": "S_IFREG", "st_size": len(self.files[path]), "st_mtime": mtime}
        raise AfcFileNotFoundError(path)

    def fopen(self, path, mode="r"):
        if mode == "r" and path not in self.files:
            raise AfcFileNotFoundError(path)
        h = self.next
        self.next += 1
        self.handles[h] = [path, 0, bytearray() if mode == "w" else None]
        return h

    def fread(self, h, size):
        if self.fail_reads:
            raise ConnectionTerminatedError()
        path, pos, _ = self.handles[h]
        data = self.files[path][pos:pos + size]
        self.handles[h][1] = pos + len(data)
        return data

    def fwrite(self, h, data):
        self.handles[h][2].extend(data)

    def fclose(self, h):
        path, _, buf = self.handles.pop(h)
        if buf is not None:
            self.files[path] = bytes(buf)

    def makedirs(self, path):
        parts = path.strip("/").split("/")
        for i in range(1, len(parts) + 1):
            self.dirs.add("/" + "/".join(parts[:i]))

    def rm(self, path):
        if self.files.pop(path, None) is None:
            self.dirs.discard(path)

    def rename(self, src, dst):
        self.files[dst] = self.files.pop(src)


class AsyncWrapper:
    """Expõe os métodos de FakeAfc como corrotinas (simula a API assíncrona)."""

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        fn = getattr(self.inner, name)

        async def coro(*a, **k):
            return fn(*a, **k)

        return coro


@pytest.fixture(params=["sync", "async"])
def fake_pmd3(request, monkeypatch):
    is_async = request.param == "async"
    afc = FakeAfc({"/DCIM/100APPLE/IMG_0001.HEIC": b"h" * 300_000, "/Documents/a.txt": b"doc"})
    state = {"trust": True, "locked": False, "flaky": 0, "devices": [("UDID-1", "USB"), ("UDID-1", "Network")]}

    class Mux:
        def __init__(self, serial, ct):
            self.serial, self.connection_type = serial, ct

    class Lockdown:
        all_values = {"DeviceName": "iPhone do Teste", "ProductType": "iPhone15,3", "ProductVersion": "18.1"}

    def list_devices():
        return [Mux(*d) for d in state["devices"]]

    def create_using_usbmux(serial=None, autopair=True):
        if state["flaky"]:
            state["flaky"] -= 1
            raise ConnectionTerminatedError()
        if state["locked"]:
            raise PasswordRequiredError()
        if not state["trust"]:
            raise PairingDialogResponsePendingError()
        return Lockdown()

    def AfcService(lockdown=None):
        return AsyncWrapper(afc) if is_async else afc

    class HouseArrestService:
        @staticmethod
        def create(lockdown, bundle_id, documents_only=False):
            return AsyncWrapper(afc) if is_async else afc

    class InstallationProxyService:
        def __init__(self, lockdown=None):
            pass

        def get_apps(self, application_type="Any", calculate_sizes=False):
            return {
                "com.b.docs": {"UIFileSharingEnabled": True, "CFBundleDisplayName": "Docs"},
                "com.a.nope": {"CFBundleDisplayName": "Sem compartilhamento"},
            }

    def maybe_async(fn):
        if not is_async:
            return fn

        async def coro(*a, **k):
            return fn(*a, **k)

        return coro

    mods = {
        "pymobiledevice3": types.ModuleType("pymobiledevice3"),
        "pymobiledevice3.usbmux": types.SimpleNamespace(list_devices=maybe_async(list_devices)),
        "pymobiledevice3.lockdown": types.SimpleNamespace(create_using_usbmux=maybe_async(create_using_usbmux)),
        "pymobiledevice3.services": types.ModuleType("pymobiledevice3.services"),
        "pymobiledevice3.services.afc": types.SimpleNamespace(AfcService=AfcService),
        "pymobiledevice3.services.house_arrest": types.SimpleNamespace(HouseArrestService=HouseArrestService),
        "pymobiledevice3.services.installation_proxy": types.SimpleNamespace(
            InstallationProxyService=InstallationProxyService),
    }
    mods["pymobiledevice3"].usbmux = mods["pymobiledevice3.usbmux"]
    for name, mod in mods.items():
        monkeypatch.setitem(sys.modules, name, mod)
    from ponte.core.backend_ios import IOSDeviceManager

    return IOSDeviceManager(), afc, state


def test_list_devices_dedups_and_prefers_usb(fake_pmd3):
    manager, _, _ = fake_pmd3
    devices = manager.list_devices()
    assert len(devices) == 1
    d = devices[0]
    assert (d.name, d.os_version, d.connection.value, d.trusted) == ("iPhone do Teste", "18.1", "USB", True)


def test_untrusted_device_is_listed_and_open_raises(fake_pmd3):
    manager, _, state = fake_pmd3
    state["trust"] = False
    assert manager.list_devices()[0].trusted is False
    with pytest.raises(NotTrustedError, match="Confiar"):
        manager.open_media("UDID-1")


def test_locked_device(fake_pmd3):
    manager, _, state = fake_pmd3
    state["locked"] = True
    with pytest.raises(DeviceLockedError):
        manager.open_media("UDID-1")


def test_browse_and_download(fake_pmd3, tmp_path):
    manager, afc, _ = fake_pmd3
    s = manager.open_media("UDID-1")
    assert s.home_path == "/DCIM"
    entries = s.listdir("/DCIM/100APPLE")
    assert [e.name for e in entries] == ["IMG_0001.HEIC"]
    assert entries[0].size == 300_000 and entries[0].mtime == datetime(2024, 5, 1, tzinfo=timezone.utc).timestamp()
    engine = TransferEngine(s, chunk_size=64 * 1024, verify=VerifyMode.HASH)
    result = engine.run(engine.plan_download([s.stat("/DCIM")], tmp_path))
    assert result.ok
    assert (tmp_path / "DCIM/100APPLE/IMG_0001.HEIC").read_bytes() == afc.files["/DCIM/100APPLE/IMG_0001.HEIC"]


def test_upload_and_remove(fake_pmd3, tmp_path):
    manager, afc, _ = fake_pmd3
    s = manager.open_media("UDID-1")
    f = tmp_path / "nota.txt"
    f.write_bytes(b"x" * 5000)
    engine = TransferEngine(s, verify=VerifyMode.HASH)
    assert engine.run(engine.plan_upload([f], "/DCIM")).ok
    assert afc.files["/DCIM/nota.txt"] == f.read_bytes()
    assert not any(".ponte-" in k for k in afc.files)
    s.remove("/DCIM/nota.txt")
    assert not s.exists("/DCIM/nota.txt")


def test_errors_are_translated(fake_pmd3, tmp_path):
    manager, afc, _ = fake_pmd3
    s = manager.open_media("UDID-1")
    with pytest.raises(RemoteFileNotFoundError):
        s.stat("/nao/existe")
    afc.fail_reads = True
    with pytest.raises(DeviceDisconnectedError):
        list(s.read_chunks("/DCIM/100APPLE/IMG_0001.HEIC"))


def test_shared_apps_and_app_session(fake_pmd3):
    manager, _, _ = fake_pmd3
    apps = manager.list_shared_apps("UDID-1")
    assert [a.bundle_id for a in apps] == ["com.b.docs"]
    s = manager.open_app("UDID-1", "com.b.docs", "Docs")
    assert s.root_label == "Docs" and s.home_path == "/Documents"
    assert [e.name for e in s.listdir("/Documents")] == ["a.txt"]


def test_missing_library(monkeypatch):
    monkeypatch.setitem(sys.modules, "pymobiledevice3", None)
    from ponte.core.backend_ios import IOSDeviceManager

    with pytest.raises(BackendUnavailableError):
        IOSDeviceManager()


def test_missing_usbmux_service(fake_pmd3, monkeypatch):
    manager, _, _ = fake_pmd3

    def boom():
        raise ConnectionFailedToUsbmuxdError()

    monkeypatch.setattr(sys.modules["pymobiledevice3.usbmux"], "list_devices", boom)
    with pytest.raises(BackendUnavailableError, match="Apple|usbmuxd"):
        manager.list_devices()


def test_locked_is_not_reported_as_trust(fake_pmd3):
    """Regressão da v1.0: aparelho bloqueado aparecia como "toque em Confiar"."""
    from ponte.core.backend_ios import translate_error

    assert isinstance(translate_error(PasswordRequiredError()), DeviceLockedError)
    assert isinstance(translate_error(PairingDialogResponsePendingError()), NotTrustedError)


def test_device_does_not_vanish_on_transient_error(fake_pmd3):
    manager, _, state = fake_pmd3
    first = manager.list_devices()
    manager._forget("UDID-1")  # força refazer o lockdown...
    state["flaky"] = 1  # ...que falha uma vez
    second = manager.list_devices()
    assert second == first  # continua na lista com o nome conhecido


def test_service_retries_with_fresh_lockdown(fake_pmd3):
    manager, _, state = fake_pmd3
    manager.list_devices()
    calls = {"n": 0}
    afc_mod = sys.modules["pymobiledevice3.services.afc"]
    original = afc_mod.AfcService

    def flaky_service(lockdown=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ConnectionTerminatedError()
        return original(lockdown=lockdown)

    afc_mod.AfcService = flaky_service
    try:
        assert manager.open_media("UDID-1").home_path == "/DCIM"
    finally:
        afc_mod.AfcService = original
    assert calls["n"] == 2


def test_listing_is_progressive_and_head_reads(fake_pmd3):
    manager, afc, _ = fake_pmd3
    s = manager.open_media("UDID-1")
    it = s.iter_listdir("/DCIM")
    assert next(it).name == "100APPLE"
    assert s.read_head("/DCIM/100APPLE/IMG_0001.HEIC", 10) == b"h" * 10


def _fake_backup_service(monkeypatch, run):
    class Mobilebackup2Service:
        def __init__(self, lockdown=None):
            pass

        async def backup(self, full=True, backup_directory=".", progress_callback=None, filter_callback=None):
            calls.append((full, filter_callback))
            await run(progress_callback)

        selection_filter_callback = real.Mobilebackup2Service.selection_filter_callback

    calls = []
    monkeypatch.setitem(sys.modules, "pymobiledevice3.services.mobilebackup2",
                        types.SimpleNamespace(Mobilebackup2Service=Mobilebackup2Service,
                                              BackupSelectionRule=real.BackupSelectionRule))
    return calls


def test_async_backup_reports_progress(fake_pmd3, monkeypatch, tmp_path):
    from ponte.core.transfer import CancelToken

    async def backup(progress):
        for pct in (10, 60, 100):
            progress(pct)

    _fake_backup_service(monkeypatch, backup)
    manager, _, _ = fake_pmd3
    seen = []
    manager.backup_files_app("UDID-1", tmp_path, seen.append, CancelToken())
    assert seen == [10.0, 60.0, 100.0]


def test_backup_keeps_only_the_files_app_unless_asked(fake_pmd3, monkeypatch, tmp_path):
    from ponte.core.backup_files import is_files_only, snapshot_dir, write_fake_backup

    snap = snapshot_dir(tmp_path, "UDID-1")
    lose = []

    async def backup(_progress):
        write_fake_backup(snap, {"Downloads/a.pdf": b"pdf"})
        for f in lose:  # como se o filtro não reconhecesse nenhum arquivo
            for p in snap.glob(f):
                p.unlink()

    calls = _fake_backup_service(monkeypatch, backup)
    manager, _, _ = fake_pmd3

    def run(everything=False):
        manager.backup_files_app("UDID-1", tmp_path, lambda p: None, None, everything)
        return calls[-1]

    full, keep = run()
    group = "/var/mobile/Containers/Shared/AppGroup/0A1B"
    assert full and is_files_only(tmp_path, "UDID-1")
    assert keep(real.BackupFile(file_name="x", device_name=f"{group}/File Provider Storage/Downloads/a.pdf"))
    assert not keep(real.BackupFile(file_name="x", device_name="/var/mobile/Media/DCIM/100APPLE/IMG_1.HEIC"))
    assert run()[0] is False and is_files_only(tmp_path, "UDID-1")  # atualiza a mesma cópia

    full, keep = run(everything=True)  # falta o resto: refaz por inteiro, sem filtro
    assert full and keep is None and not is_files_only(tmp_path, "UDID-1")
    full, keep = run()  # já é completa: continua completa
    assert not full and keep is None and not is_files_only(tmp_path, "UDID-1")

    from ponte.core.backup_files import delete_snapshot

    delete_snapshot(tmp_path, "UDID-1")
    lose.append("??/*")
    with pytest.raises(DeviceError, match="separar"):
        run()
    assert not snap.exists() and not is_files_only(tmp_path, "UDID-1")


def test_stalled_async_backup_can_be_cancelled(fake_pmd3, monkeypatch, tmp_path):
    """O backup não tem limite de 120 s, então cancelar precisa funcionar mesmo sem progresso."""
    import asyncio
    import threading
    import time

    from ponte.core.backend import OperationCancelled
    from ponte.core.transfer import CancelToken

    async def backup(progress):
        await asyncio.sleep(30)  # aparelho parado: nenhum progresso chega

    _fake_backup_service(monkeypatch, backup)
    manager, _, _ = fake_pmd3
    cancel = CancelToken()
    threading.Timer(0.3, cancel.cancel).start()
    start = time.monotonic()
    with pytest.raises(OperationCancelled):
        manager.backup_files_app("UDID-1", tmp_path, lambda p: None, cancel)
    assert time.monotonic() - start < 5


def test_call_past_its_limit_does_not_stay_alive():
    """Um aparelho que não responde: a chamada desiste e não fica rodando em segundo plano."""
    import asyncio
    import concurrent.futures
    import threading

    from ponte.core.backend_ios import _AsyncRunner

    cancelled = threading.Event()

    async def hang():
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise

    with pytest.raises(concurrent.futures.TimeoutError):
        _AsyncRunner.get().run(hang(), timeout=0.2)
    assert cancelled.wait(5)
