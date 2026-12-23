"""Acesso ao app Arquivos ("No meu iPhone") pelo cabo, via backup local.

A Apple não libera essa área por nenhum serviço de cabo (AFC/house_arrest).
Mas ela faz parte do backup do aparelho: o app Arquivos guarda tudo no grupo
de apps ``group.com.apple.FileProvider.LocalStorage``, pasta
``File Provider Storage``. O caminho é:

1. pedir ao iPhone um backup (serviço oficial com.apple.mobilebackup2);
2. ler o índice do backup (``Manifest.db``, SQLite) e reconstruir as pastas;
3. servir os arquivos como uma sessão somente leitura, que a interface navega
   e baixa igual às outras.

Formato do backup (v3.x): ``<pasta>/<udid>/Manifest.db`` com a tabela
``Files(fileID, domain, relativePath, flags, file)``; o conteúdo de cada
arquivo fica em ``<udid>/<fileID[:2]>/<fileID>``. ``flags``: 1 arquivo,
2 pasta, 4 link. ``file`` é um plist NSKeyedArchiver (MBFile) com tamanho e datas.
Backups criptografados são lidos com a senha do backup (biblioteca
``iphone_backup_decrypt``); a senha só é usada localmente e não é guardada.
"""

from __future__ import annotations

import io
import logging
import plistlib
import shutil
import sqlite3
import tempfile
import uuid
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from ponte.core.backend import (
    DEFAULT_CHUNK,
    DeviceError,
    PermissionDeniedError,
    RemoteFileNotFoundError,
)
from ponte.core.models import DeviceInfo, FileEntry
from ponte.core.paths import normalize_device_path

log = logging.getLogger(__name__)

LOCAL_STORAGE_DOMAIN = "AppDomainGroup-group.com.apple.FileProvider.LocalStorage"
FILES_FOLDER = "No meu iPhone (app Arquivos)"
SYSTEM_DOMAINS = {
    "CameraRollDomain": "Rolo da câmera", "MediaDomain": "Mídia (gravações, toques, anexos)",
    "HomeDomain": "Dados do sistema e de apps da Apple", "HealthDomain": "Saúde",
    "DatabaseDomain": "Bancos de dados do sistema", "TonesDomain": "Toques", "KeyboardDomain": "Teclado",
    "WirelessDomain": "Rede sem fio", "ManagedPreferencesDomain": "Preferências gerenciadas",
    "SystemPreferencesDomain": "Preferências do sistema", "RootDomain": "Raiz", "BooksDomain": "Livros",
    "InstallDomain": "Instalação",
}
HIDDEN_DOMAINS = {"KeychainDomain"}  # senhas: nunca exibidas
ROOT_PREFIX = "File Provider Storage"
READ_ONLY_MSG = "Os arquivos de “No meu iPhone” são uma cópia (backup): aqui dá para ver e baixar, não alterar."


class BackupPasswordError(DeviceError):
    pass


class BackupMissingError(DeviceError):
    pass


# ----------------------------------------------------------------------------
# Informações da cópia
# ----------------------------------------------------------------------------
def snapshot_dir(base: Path, udid: str) -> Path:
    return Path(base) / udid


def has_snapshot(base: Path, udid: str) -> bool:
    return (snapshot_dir(base, udid) / "Manifest.db").is_file()


def _files_only_mark(base: Path, udid: str) -> Path:
    return Path(base) / f"{udid}.so-app-arquivos"  # fora da pasta da cópia, que é do iPhone


def is_files_only(base: Path, udid: str) -> bool:
    """A cópia guarda só o app Arquivos: serve para "No meu iPhone", não para o Explorador completo."""
    return _files_only_mark(base, udid).is_file()


def set_files_only(base: Path, udid: str, value: bool) -> None:
    mark = _files_only_mark(base, udid)
    if value:
        mark.touch()
    else:
        mark.unlink(missing_ok=True)


def files_app_missing(snapshot: Path) -> bool:
    """O índice lista arquivos do app Arquivos, mas nenhum foi gravado (o filtro não os reconheceu)."""
    manifest = Path(snapshot) / "Manifest.db"
    if is_encrypted(snapshot) or not manifest.is_file():
        return False  # criptografado: o índice só abre com a senha
    with closing(sqlite3.connect(manifest.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        rows = db.execute("SELECT fileID, file FROM Files WHERE domain = ? AND flags = 1 AND relativePath LIKE ?",
                          (LOCAL_STORAGE_DOMAIN, ROOT_PREFIX + "/%")).fetchall()
    ids = [file_id for file_id, blob in rows if parse_mbfile(blob)[0]]
    return bool(ids) and not any((Path(snapshot) / i[:2] / i).is_file() for i in ids)


def is_encrypted(snapshot: Path) -> bool:
    try:
        with open(Path(snapshot) / "Manifest.plist", "rb") as fh:
            return bool(plistlib.load(fh).get("IsEncrypted", False))
    except (OSError, plistlib.InvalidFileException, ValueError):
        return False


def last_backup_time(snapshot: Path) -> float | None:
    for name, key in (("Status.plist", "Date"), ("Info.plist", "Last Backup Date")):
        try:
            with open(Path(snapshot) / name, "rb") as fh:
                value = plistlib.load(fh).get(key)
            if isinstance(value, datetime):
                return value.timestamp()
        except (OSError, plistlib.InvalidFileException, ValueError):
            continue
    try:
        return (Path(snapshot) / "Manifest.db").stat().st_mtime
    except OSError:
        return None


def list_snapshots(base: Path) -> list[Path]:
    """Cópias dentro de `base`, inclusive as interrompidas (que ainda não têm Manifest.db)."""
    try:
        return [d for d in Path(base).iterdir()
                if any((d / name).is_file() for name in ("Manifest.db", "Info.plist"))]
    except OSError:
        return []


def snapshot_size(snapshot: Path) -> int:
    total = 0
    for p in Path(snapshot).rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            continue
    return total


def delete_snapshot(base: Path, udid: str) -> None:
    shutil.rmtree(snapshot_dir(base, udid), ignore_errors=True)
    set_files_only(base, udid, False)


# ----------------------------------------------------------------------------
# Leitura do Manifest.db
# ----------------------------------------------------------------------------
def parse_mbfile(blob: bytes | None) -> tuple[int | None, float | None, float | None]:
    """(tamanho, modificação, criação) do registro MBFile; None quando ausente."""
    if not blob:
        return None, None, None
    try:
        pl = plistlib.loads(blob)
        objects = pl["$objects"]
        top = pl["$top"]["root"]
        root = objects[top.data if isinstance(top, plistlib.UID) else int(top)]
        size = root.get("Size")
        mtime = root.get("LastModified")
        birth = root.get("Birth")
        return (int(size) if size is not None else None,
                float(mtime) if mtime else None,
                float(birth) if birth else None)
    except Exception:  # noqa: BLE001 - registro corrompido: usa o que der
        return None, None, None


class _Decryptor:
    """Adaptador para backups criptografados (biblioteca iphone_backup_decrypt)."""

    def __init__(self, snapshot: Path, password: str) -> None:
        try:
            from iphone_backup_decrypt import EncryptedBackup
        except ImportError as exc:
            raise DeviceError("O backup deste aparelho é criptografado e falta o componente "
                              "iphone_backup_decrypt para lê-lo.") from exc
        try:
            self._backup = EncryptedBackup(backup_directory=str(snapshot), passphrase=password)
        except Exception as exc:  # noqa: BLE001
            raise DeviceError(f"Não consegui abrir o backup criptografado: {exc}") from exc
        try:
            self._backup.test_decryption()
        except Exception as exc:  # noqa: BLE001
            raise BackupPasswordError("Senha do backup incorreta.") from exc
        self._tmp = Path(tempfile.mkdtemp(prefix="ponte-backup-"))

    def manifest(self) -> Path:
        out = self._tmp / "Manifest.db"
        try:
            self._backup.save_manifest_file(str(out))
        except Exception as exc:  # noqa: BLE001
            raise DeviceError(f"Não consegui ler o índice do backup criptografado: {exc}") from exc
        return out

    def extract(self, relative_path: str, domain: str = LOCAL_STORAGE_DOMAIN) -> Path:
        out = self._tmp / f"{uuid.uuid4().hex}.bin"
        try:
            self._backup.extract_file(relative_path=relative_path, domain_like=domain,
                                      output_filename=str(out))
        except Exception as exc:  # noqa: BLE001
            raise DeviceError(f"Não consegui decifrar o arquivo: {exc}") from exc
        return out

    def close(self) -> None:
        shutil.rmtree(self._tmp, ignore_errors=True)


def _clean(name: str) -> str:
    return name.replace("/", "-").replace("\\", "-").strip() or "_"


def domain_folders(domain: str, app_names: dict[str, str] | None = None) -> tuple[str, ...] | None:
    """Em que pasta virtual do explorador completo um domínio do backup aparece (None = oculto)."""
    names = app_names or {}

    def label(ident: str) -> str:
        name = names.get(ident)
        return _clean(f"{name} ({ident})" if name else ident)

    if domain in HIDDEN_DOMAINS:
        return None
    if domain == LOCAL_STORAGE_DOMAIN:
        return (FILES_FOLDER,)
    for prefix, folder in (("AppDomainGroup-", "Grupos de apps (dados compartilhados)"),
                           ("AppDomainPlugin-", "Extensões de apps"), ("AppDomain-", "Apps")):
        if domain.startswith(prefix):
            return (folder, label(domain[len(prefix):]))
    if domain.startswith("SysContainerDomain-") or domain.startswith("SysSharedContainerDomain-"):
        return ("Sistema", "Contêineres", _clean(domain.split("-", 1)[1]))
    return ("Sistema", _clean(SYSTEM_DOMAINS.get(domain, domain)))


class BackupFilesSession:
    """Sessão somente leitura sobre o backup.

    scope="files": só "No meu iPhone" (o app Arquivos), com as pastas dele na raiz.
    scope="all": explorador completo de tudo o que o iOS coloca no backup — app
    Arquivos, dados de cada app (ex.: mídias do WhatsApp), grupos de apps e sistema.
    """

    read_only = True
    root_path = "/"
    media_roots = ()

    def __init__(self, info: DeviceInfo, snapshot: Path, password: str | None = None,
                 scope: str = "files", app_names: dict[str, str] | None = None) -> None:
        self.info = info
        self.scope = scope
        self.app_names = app_names or {}
        self.root_label = "No meu iPhone" if scope == "files" else "Explorador completo"
        self.home_path = "/"
        self.snapshot = Path(snapshot)
        self.backup_time = last_backup_time(self.snapshot)
        manifest = self.snapshot / "Manifest.db"
        if not manifest.is_file():
            raise BackupMissingError("Ainda não há cópia do app Arquivos deste aparelho.")
        self._decryptor: _Decryptor | None = None
        if is_encrypted(self.snapshot):
            if not password:
                raise BackupPasswordError("O backup é criptografado: informe a senha do backup.")
            self._decryptor = _Decryptor(self.snapshot, password)
            manifest = self._decryptor.manifest()
        self._entries: dict[str, FileEntry] = {}
        self._children: dict[str, list[str]] = {"/": []}
        self._file_ids: dict[str, str] = {}
        self._origin: dict[str, tuple[str, str]] = {}  # caminho -> (domínio, relativePath)
        self._load(manifest)

    # -- índice ---------------------------------------------------------------
    def _ensure_dir(self, path: str) -> None:
        if path in self._children:
            return
        parent = path.rsplit("/", 1)[0] or "/"
        self._ensure_dir(parent)
        self._children[path] = []
        self._children[parent].append(path)
        if path not in self._entries:
            self._entries[path] = FileEntry(path.rsplit("/", 1)[-1], path, True)

    def _load(self, manifest: Path) -> None:
        uri = manifest.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as db:  # aberto, o Windows não deixa atualizar a cópia
            if self.scope == "files":
                rows = db.execute("SELECT fileID, domain, relativePath, flags, file FROM Files WHERE domain = ?",
                                  (LOCAL_STORAGE_DOMAIN,)).fetchall()
            else:
                rows = db.execute("SELECT fileID, domain, relativePath, flags, file FROM Files").fetchall()
        for file_id, domain, rel, flags, blob in rows:
            parts = self._virtual_parts(domain or "", (rel or "").replace("\\", "/"))
            if not parts or flags not in (1, 2):
                continue  # links, itens especiais e domínios ocultos
            path = "/" + "/".join(parts)
            size, mtime, birth = parse_mbfile(blob)
            parent = path.rsplit("/", 1)[0] or "/"
            self._ensure_dir(parent)
            if flags == 2:
                self._entries[path] = FileEntry(parts[-1], path, True, 0, mtime, birth)
                self._ensure_dir(path)
            else:
                if size is None:
                    data = self._data_path(file_id)
                    size = data.stat().st_size if data.is_file() else 0
                self._entries[path] = FileEntry(parts[-1], path, False, size, mtime, birth)
                self._file_ids[path] = file_id
                self._origin[path] = (domain, rel)
                if path not in self._children[parent]:
                    self._children[parent].append(path)
        log.info("Backup (%s): %s arquivos", self.scope, len(self._file_ids))

    def _virtual_parts(self, domain: str, rel: str) -> list[str] | None:
        if domain == LOCAL_STORAGE_DOMAIN:
            if not rel.startswith(ROOT_PREFIX):
                return None
            sub = [p for p in rel[len(ROOT_PREFIX):].split("/") if p]
            if not sub or any(p.startswith(".") or p == ".." for p in sub):
                return None  # .Trash ("Apagados") e arquivos internos
            return sub if self.scope == "files" else [FILES_FOLDER, *sub]
        if self.scope == "files":
            return None
        folders = domain_folders(domain, self.app_names)
        if folders is None:
            return None
        sub = [p for p in rel.split("/") if p and p not in (".", "..")]
        return [*folders, *sub] if sub else None

    def _data_path(self, file_id: str) -> Path:
        return self.snapshot / file_id[:2] / file_id

    @property
    def file_count(self) -> int:
        return len(self._file_ids)

    # -- DeviceSession ------------------------------------------------------
    def iter_listdir(self, path: str) -> Iterator[FileEntry]:
        path = normalize_device_path(path)
        if path not in self._children:
            raise RemoteFileNotFoundError(f"Pasta não encontrada: {path}")
        for child in list(self._children[path]):
            yield self._entries[child]

    def listdir(self, path: str) -> list[FileEntry]:
        return list(self.iter_listdir(path))

    def stat(self, path: str) -> FileEntry:
        path = normalize_device_path(path)
        if path == "/":
            return FileEntry("/", "/", True)
        try:
            return self._entries[path]
        except KeyError:
            raise RemoteFileNotFoundError(f"Não encontrado: {path}") from None

    def exists(self, path: str) -> bool:
        path = normalize_device_path(path)
        return path == "/" or path in self._entries

    @contextmanager
    def _open(self, path: str) -> Iterator[BinaryIO]:
        path = normalize_device_path(path)
        file_id = self._file_ids.get(path)
        if file_id is None:
            raise RemoteFileNotFoundError(f"Arquivo não encontrado: {path}")
        if self._decryptor is not None:
            domain, rel = self._origin[path]
            plain = self._decryptor.extract(rel, domain)
            try:
                with open(plain, "rb") as fh:
                    yield fh
            finally:
                plain.unlink(missing_ok=True)  # a cópia decifrada não fica no disco depois de lida
            return
        data = self._data_path(file_id)
        if not data.is_file():
            if self._entries[path].size != 0:
                raise RemoteFileNotFoundError("O arquivo não veio no backup (talvez esteja só no iCloud).")
            yield io.BytesIO()  # arquivo vazio: o backup não guarda conteúdo
            return
        with open(data, "rb") as fh:
            yield fh

    def read_chunks(self, path: str, chunk_size: int = DEFAULT_CHUNK) -> Iterator[bytes]:
        with self._open(path) as fh:
            while chunk := fh.read(chunk_size):
                yield chunk

    def read_head(self, path: str, size: int) -> bytes:
        with self._open(path) as fh:
            return fh.read(size)

    def disk_usage(self) -> tuple[int, int] | None:
        return None

    def write_chunks(self, path: str, chunks: Iterable[bytes]) -> int:
        raise PermissionDeniedError(READ_ONLY_MSG)

    def mkdir(self, path: str) -> None:
        raise PermissionDeniedError(READ_ONLY_MSG)

    def remove(self, path: str) -> None:
        raise PermissionDeniedError(READ_ONLY_MSG)

    def rename(self, src: str, dst: str) -> None:
        raise PermissionDeniedError(READ_ONLY_MSG)

    def close(self) -> None:
        if self._decryptor is not None:
            self._decryptor.close()
            self._decryptor = None


def write_fake_backup(snapshot: Path, files: dict[str, bytes], encrypted: bool = False,
                      extra_rows: list[tuple] | None = None,
                      other_domains: dict[tuple[str, str], bytes] | None = None) -> None:
    """Cria um backup sintético no formato real (usado pelos testes e pelo modo demo)."""
    import hashlib
    import time

    snapshot = Path(snapshot)
    snapshot.mkdir(parents=True, exist_ok=True)
    with open(snapshot / "Manifest.plist", "wb") as fh:
        plistlib.dump({"IsEncrypted": encrypted, "Version": "10.0"}, fh)
    with open(snapshot / "Status.plist", "wb") as fh:
        plistlib.dump({"Date": datetime.now(), "SnapshotState": "finished"}, fh)
    db_path = snapshot / "Manifest.db"
    db_path.unlink(missing_ok=True)
    db = sqlite3.connect(db_path)
    db.execute("CREATE TABLE Files (fileID TEXT PRIMARY KEY, domain TEXT, relativePath TEXT, "
                "flags INTEGER, file BLOB)")

    def mbfile(size: int, mtime: int) -> bytes:
        return plistlib.dumps({
            "$version": 100000, "$archiver": "NSKeyedArchiver",
            "$top": {"root": plistlib.UID(1)},
            "$objects": ["$null", {"Size": size, "LastModified": mtime, "Birth": mtime - 60,
                                   "$class": plistlib.UID(2)},
                         {"$classname": "MBFile", "$classes": ["MBFile", "NSObject"]}],
        }, fmt=plistlib.FMT_BINARY)

    dirs = set()
    now = int(time.time())
    for rel, data in files.items():
        parts = rel.strip("/").split("/")
        for i in range(1, len(parts)):
            dirs.add("/".join(parts[:i]))
        full = f"{ROOT_PREFIX}/{rel.strip('/')}"
        fid = hashlib.sha1(f"{LOCAL_STORAGE_DOMAIN}-{full}".encode()).hexdigest()
        (snapshot / fid[:2]).mkdir(exist_ok=True)
        (snapshot / fid[:2] / fid).write_bytes(data)
        db.execute("INSERT INTO Files VALUES (?,?,?,?,?)", (fid, LOCAL_STORAGE_DOMAIN, full, 1,
                                                            mbfile(len(data), now)))
    for d in sorted(dirs):
        full = f"{ROOT_PREFIX}/{d}"
        fid = hashlib.sha1(f"{LOCAL_STORAGE_DOMAIN}-{full}".encode()).hexdigest()
        db.execute("INSERT INTO Files VALUES (?,?,?,?,?)", (fid, LOCAL_STORAGE_DOMAIN, full, 2, mbfile(0, now)))
    for (domain, rel), data in (other_domains or {}).items():
        fid = hashlib.sha1(f"{domain}-{rel}".encode()).hexdigest()
        (snapshot / fid[:2]).mkdir(exist_ok=True)
        (snapshot / fid[:2] / fid).write_bytes(data)
        db.execute("INSERT INTO Files VALUES (?,?,?,?,?)", (fid, domain, rel, 1, mbfile(len(data), now)))
    for row in extra_rows or []:
        db.execute("INSERT INTO Files VALUES (?,?,?,?,?)", row)
    db.commit()
    db.close()
