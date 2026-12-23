"""Dispositivo simulado, apoiado numa pasta local.

Usado pelos testes e pelo modo `--demo`, que permite ver e testar a interface
sem um iPhone conectado. Tem injeção de falhas para testar recuperação.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from collections.abc import Iterable, Iterator
from pathlib import Path

from ponte.core.backend import (
    DEFAULT_CHUNK,
    DeviceDisconnectedError,
    DeviceError,
    RemoteFileNotFoundError,
)
from ponte.core.backend_android import MEDIA_FOLDERS
from ponte.core.backend_ios import IOS_MEDIA_ROOTS
from ponte.core.models import AppInfo, Connection, DeviceInfo, DeviceStatus, FileEntry
from ponte.core.paths import normalize_device_path


class FolderSession:
    """Implementa `DeviceSession` sobre uma pasta local."""

    root_path = "/"
    media_roots = IOS_MEDIA_ROOTS

    def __init__(
        self,
        info: DeviceInfo,
        root: Path,
        root_label: str = "Fotos e vídeos",
        *,
        home_path: str = "/",
        fail_read_after: int | None = None,
        fail_write_after: int | None = None,
        corrupt_reads: bool = False,
        latency: float = 0.0,
    ) -> None:
        self.info = info
        self.root_label = root_label
        self.home_path = home_path
        self._root = root.resolve()
        self.fail_read_after = fail_read_after
        self.fail_write_after = fail_write_after
        self.corrupt_reads = corrupt_reads
        self.latency = latency
        self.closed = False

    # -- utilidades -----------------------------------------------------------
    def _local(self, path: str) -> Path:
        rel = normalize_device_path(path).lstrip("/")
        target = (self._root / rel) if rel else self._root
        resolved = target.resolve()
        if resolved != self._root and self._root not in resolved.parents:
            raise DeviceError("caminho fora do dispositivo")
        return target

    def _check_open(self) -> None:
        if self.closed:
            raise DeviceDisconnectedError("Sessão encerrada.")
        if self.latency:
            time.sleep(self.latency)

    def _entry(self, path: str, p: Path) -> FileEntry:
        st = p.stat()
        return FileEntry(
            name=p.name if path != "/" else "/",
            path=normalize_device_path(path),
            is_dir=p.is_dir(),
            size=0 if p.is_dir() else st.st_size,
            mtime=st.st_mtime,
            # No PC a "criação" é a hora em que o arquivo de teste foi gravado; simulamos o iPhone,
            # onde a criação é quando a foto entrou na galeria (aqui, a data ajustada em mtime).
            ctime=st.st_mtime,
        )

    # -- DeviceSession ---------------------------------------------------------
    def iter_listdir(self, path: str) -> Iterator[FileEntry]:
        self._check_open()
        base = self._local(path)
        if not base.is_dir():
            raise RemoteFileNotFoundError(f"Pasta não encontrada: {path}")
        norm = normalize_device_path(path)
        for child in base.iterdir():
            if child.is_symlink():
                continue
            if self.latency:
                time.sleep(self.latency)
            yield self._entry(norm.rstrip("/") + "/" + child.name, child)

    def listdir(self, path: str) -> list[FileEntry]:
        return list(self.iter_listdir(path))

    def read_head(self, path: str, size: int) -> bytes:
        self._check_open()
        p = self._local(path)
        if not p.is_file():
            raise RemoteFileNotFoundError(f"Arquivo não encontrado: {path}")
        with p.open("rb") as fh:
            return fh.read(size)

    def disk_usage(self) -> tuple[int, int] | None:
        usage = shutil.disk_usage(self._root)
        return usage.total, usage.free

    def stat(self, path: str) -> FileEntry:
        self._check_open()
        p = self._local(path)
        if not p.exists():
            raise RemoteFileNotFoundError(f"Não encontrado: {path}")
        return self._entry(path, p)

    def exists(self, path: str) -> bool:
        self._check_open()
        return self._local(path).exists()

    def read_chunks(self, path: str, chunk_size: int = DEFAULT_CHUNK) -> Iterator[bytes]:
        self._check_open()
        p = self._local(path)
        if not p.is_file():
            raise RemoteFileNotFoundError(f"Arquivo não encontrado: {path}")
        sent = 0
        with p.open("rb") as fh:
            while chunk := fh.read(chunk_size):
                if self.fail_read_after is not None and sent + len(chunk) > self.fail_read_after:
                    raise DeviceDisconnectedError("Dispositivo desconectado durante a leitura.")
                if self.corrupt_reads:
                    chunk = bytes([chunk[0] ^ 0xFF]) + chunk[1:]
                sent += len(chunk)
                yield chunk

    def write_chunks(self, path: str, chunks: Iterable[bytes]) -> int:
        self._check_open()
        p = self._local(path)
        if not p.parent.is_dir():
            raise RemoteFileNotFoundError(f"Pasta não encontrada: {path}")
        written = 0
        with p.open("wb") as fh:
            for chunk in chunks:
                if self.fail_write_after is not None and written + len(chunk) > self.fail_write_after:
                    raise DeviceDisconnectedError("Dispositivo desconectado durante a gravação.")
                fh.write(chunk)
                written += len(chunk)
        return written

    def mkdir(self, path: str) -> None:
        self._check_open()
        self._local(path).mkdir(parents=True, exist_ok=True)

    def remove(self, path: str) -> None:
        self._check_open()
        p = self._local(path)
        if p == self._root:
            raise DeviceError("Não é possível apagar a raiz.")
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
        else:
            raise RemoteFileNotFoundError(f"Não encontrado: {path}")

    def rename(self, src: str, dst: str) -> None:
        self._check_open()
        os.replace(self._local(src), self._local(dst))

    def close(self) -> None:
        self.closed = True


class FolderDeviceManager:
    """Gerencia dispositivos simulados: cada um é uma pasta com `media/` e `apps/<bundle>/`."""

    def __init__(self, devices: dict[str, tuple[DeviceInfo, Path]], apps: dict[str, list[AppInfo]] | None = None):
        self._devices = devices
        self._apps = apps or {}
        self.calls: dict[str, int] = {}
        self.backup_delay = 0.0

    def list_devices(self) -> list[DeviceInfo]:
        self.calls["list_devices"] = self.calls.get("list_devices", 0) + 1
        return [info for info, _ in self._devices.values()]

    def _get(self, udid: str) -> tuple[DeviceInfo, Path]:
        try:
            return self._devices[udid]
        except KeyError:
            raise DeviceDisconnectedError("Dispositivo não está mais conectado.") from None

    def open_media(self, udid: str) -> FolderSession:
        info, root = self._get(udid)
        media = root / "media"
        if info.platform == "android" and (media / "storage").is_dir():
            volumes = ("/storage/emulated/0", *(f"/storage/{p.name}" for p in sorted((media / "storage").iterdir())
                                                if p.name != "emulated"))
            session = FolderSession(info, media, "Armazenamento interno", home_path=f"{volumes[0]}/DCIM")
            session.root_path, session.cards = volumes[0], volumes[1:]
            session.media_roots = tuple(f"{v}/{folder}" for v in volumes for folder in MEDIA_FOLDERS)
            return session
        return FolderSession(info, media, home_path="/DCIM" if (media / "DCIM").is_dir() else "/")

    def open_app(self, udid: str, bundle_id: str, name: str | None = None) -> FolderSession:
        info, root = self._get(udid)
        app = next((a for a in self._apps.get(udid, []) if a.bundle_id == bundle_id), None)
        if app is None:
            raise DeviceError("App não encontrado ou sem compartilhamento de arquivos.")
        return FolderSession(info, root / "apps" / bundle_id, root_label=app.name, home_path="/Documents")

    def list_shared_apps(self, udid: str) -> list[AppInfo]:
        self._get(udid)
        self.calls["list_shared_apps"] = self.calls.get("list_shared_apps", 0) + 1
        return list(self._apps.get(udid, []))

    def app_names(self, udid: str) -> dict[str, str]:
        return {a.bundle_id: a.name for a in self._apps.get(udid, [])} | {"net.exemplo.chat": "Chat Exemplo"}

    def backup_files_app(self, udid: str, base_dir: Path, progress, cancel, everything: bool = False) -> Path:
        """Simula o backup: copia a pasta files_app/ do aparelho para o formato real de backup."""
        from ponte.core.backup_files import has_snapshot, is_files_only, set_files_only, snapshot_dir, write_fake_backup

        _, root = self._get(udid)
        source = root / "files_app"
        files: dict[str, bytes] = {}
        if source.is_dir():
            for p in source.rglob("*"):
                if p.is_file():
                    files[p.relative_to(source).as_posix()] = p.read_bytes()
        for step in range(0, 101, 20):
            if cancel is not None:
                cancel.check()
            progress(float(step))
            time.sleep(self.backup_delay)
        only = not everything and (is_files_only(base_dir, udid) or not has_snapshot(base_dir, udid))
        write_fake_backup(snapshot_dir(base_dir, udid), files, other_domains=None if only else {
            ("AppDomain-net.exemplo.chat", "Documents/Media/audio.m4a"): b"m4a" * 1000,
            ("AppDomain-net.exemplo.chat", "Documents/Media/foto.jpg"): b"\xff\xd8" + b"j" * 500,
            ("CameraRollDomain", "Media/DCIM/100APPLE/IMG_0001.JPG"): b"\xff\xd8" + b"c" * 500,
            ("KeychainDomain", "keychain-backup.plist"): b"nunca aparece",
        })
        set_files_only(base_dir, udid, only)
        self.calls["backup"] = self.calls.get("backup", 0) + 1
        return snapshot_dir(base_dir, udid)

    def device_status(self, udid: str) -> DeviceStatus:
        _, root = self._get(udid)
        usage = shutil.disk_usage(root)
        return DeviceStatus(usage.total, usage.free, 76, False)


def _demo_image(path: Path, seed: int) -> None:
    try:
        from PIL import Image, ImageDraw

        hue = (seed * 47) % 255
        img = Image.new("RGB", (480, 360), (hue, 120, 255 - hue))
        draw = ImageDraw.Draw(img)
        for i in range(6):
            r = 30 + i * 25
            draw.ellipse((240 - r, 180 - r, 240 + r, 180 + r), outline=(255, 255, 255))
        img.save(path, "JPEG", quality=80)
    except Exception:  # Pillow ausente: bytes quaisquer servem para a demonstração
        path.write_bytes(os.urandom(64 * 1024 + seed))


def create_demo_manager(base: Path | None = None) -> FolderDeviceManager:
    base = base or Path(tempfile.mkdtemp(prefix="ponte-demo-"))
    phone = DeviceInfo("DEMO-IPHONE-0001", "iPhone de Demonstração", "iPhone16,2", "18.2")
    ipad = DeviceInfo("DEMO-IPAD-0002", "iPad de Demonstração", "iPad14,3", "18.1", Connection.WIFI)

    for info, count in ((phone, 18), (ipad, 6)):
        root = base / info.udid
        album = root / "media" / "DCIM" / "100APPLE"
        album.mkdir(parents=True, exist_ok=True)
        now = time.time()
        for i in range(1, count + 1):
            img = album / f"IMG_{i:04d}.JPG"
            _demo_image(img, i)
            when = now - (count - i + 3) * 86400 * 7  # uma foto por semana, mais antigas primeiro
            os.utime(img, (when, when))
        movie = album / "IMG_0100.MOV"
        movie.write_bytes(os.urandom(2 * 1024 * 1024))
        os.utime(movie, (now - 10 * 86400, now - 10 * 86400))
        newer = root / "media" / "DCIM" / "101APPLE"
        newer.mkdir(exist_ok=True)
        # As mais recentes ficam em outra pasta, como no iPhone: a galeria precisa juntar tudo.
        for j, days in enumerate((1, 0), start=1):
            img = newer / f"IMG_{count + j:04d}.JPG"
            _demo_image(img, count + j)
            when = now - days * 86400 - 3600
            os.utime(img, (when, when))

    docs = base / phone.udid / "apps" / "com.example.notas" / "Documents"
    docs.mkdir(parents=True, exist_ok=True)
    (docs / "Relatório.txt").write_text("Exemplo de documento compartilhado.\n", encoding="utf-8")
    (docs / "Planilhas").mkdir(exist_ok=True)

    # Simula o Fotos do iCloud: originais baixados em PhotoData/CPLAssets e a Fototeca
    # dizendo que há mais itens do que os guardados no aparelho ("Otimizar armazenamento").
    cpl = base / phone.udid / "media" / "PhotoData" / "CPLAssets" / "group1"
    cpl.mkdir(parents=True, exist_ok=True)
    for k in range(2):
        img = cpl / f"0A1B2C3D-{k:04d}.JPG"
        _demo_image(img, 40 + k)
        when = time.time() - (30 + k) * 86400
        os.utime(img, (when, when))
    write_fake_photo_library(base / phone.udid / "media" / "PhotoData" / "Photos.sqlite", total=60, videos=4)

    files_app = base / phone.udid / "files_app"
    (files_app / "Downloads").mkdir(parents=True, exist_ok=True)
    (files_app / "Downloads" / "projeto.zip").write_bytes(b"PK\x03\x04" + os.urandom(200_000))
    (files_app / "Documentos").mkdir(exist_ok=True)
    (files_app / "Documentos" / "contrato.pdf").write_bytes(b"%PDF-1.7\n" + os.urandom(50_000))
    (files_app / "lista de compras.txt").write_text("arroz, feijão, café\n", encoding="utf-8")

    android = DeviceInfo("DEMO-ANDROID-0003", "Android de Demonstração", "Pixel 9", "16", platform="android")
    storage = base / android.udid / "media" / "storage"
    whatsapp = "emulated/0/Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images"
    for n, (folder, count) in enumerate((("emulated/0/DCIM/Camera", 9), (whatsapp, 3), ("4BA3-15F2/DCIM/Camera", 2))):
        (storage / folder).mkdir(parents=True, exist_ok=True)
        for i in range(count):
            img = storage / folder / f"IMG_2026{n}{i:03d}.jpg"
            _demo_image(img, 60 + n * 10 + i)
            when = time.time() - (i * 5 + n) * 86400
            os.utime(img, (when, when))
    (storage / "emulated/0/Download").mkdir(exist_ok=True)
    (storage / "emulated/0/Download/boleto.pdf").write_bytes(b"%PDF-1.7\n" + os.urandom(20_000))
    (base / android.udid / "apps" / "com.whatsapp" / "Documents").mkdir(parents=True, exist_ok=True)

    devices = {d.udid: (d, base / d.udid) for d in (phone, ipad, android)}
    apps = {phone.udid: [AppInfo("com.example.notas", "Notas Exemplo")],
            android.udid: [AppInfo("com.whatsapp", "WhatsApp")]}
    return FolderDeviceManager(devices, apps)


def write_fake_photo_library(path: Path, total: int, videos: int = 0) -> None:
    """Banco mínimo com a tabela ZASSET da Fototeca do iOS (só as colunas usadas)."""
    import sqlite3

    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE ZASSET (Z_PK INTEGER PRIMARY KEY, ZKIND INTEGER, ZTRASHEDSTATE INTEGER)")
    rows = [(i, 1 if i < videos else 0, 0) for i in range(total)] + [(total + 1, 0, 1)]  # 1 na lixeira
    db.executemany("INSERT INTO ZASSET VALUES (?,?,?)", rows)
    db.commit()
    db.close()
