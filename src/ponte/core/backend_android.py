"""Acesso a celulares Android pelo ADB (precisa da "Depuração USB" ligada no aparelho).

Os caminhos são os reais do aparelho (/storage/emulated/0/DCIM…), então o cartão SD
entra na galeria e o histórico de importação não confunde os dois.
"""

from __future__ import annotations

import logging
import re
import shlex
import stat as st
import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from ponte.core.adb import AdbClient, AdbError, AdbStat, AdbSync, AdbUnavailableError
from ponte.core.backend import (
    DEFAULT_CHUNK,
    BackendUnavailableError,
    DeviceDisconnectedError,
    DeviceError,
    DeviceLockedError,
    NotTrustedError,
    PassThroughError,
    PermissionDeniedError,
    RemoteFileNotFoundError,
)
from ponte.core.gallery import MEDIA_EXTENSIONS
from ponte.core.models import AppInfo, Connection, DeviceInfo, DeviceStatus, FileEntry
from ponte.core.paths import normalize_device_path, validate_name

log = logging.getLogger(__name__)

MSG_TRUST = "Desbloqueie o celular e toque em “Permitir” no aviso de depuração USB."
MSG_GONE = "O aparelho foi desconectado. Verifique o cabo e conecte de novo."
MSG_LOCKED = "O celular ainda não liberou os arquivos. Desbloqueie a tela e tente de novo em alguns segundos."
MSG_OLD = "O Ponte precisa do Android 8 ou mais novo."

# Pastas da galeria em cada volume (memória interna e cartão SD).
_WHATSAPP = (("com.whatsapp", "WhatsApp"), ("com.whatsapp.w4b", "WhatsApp Business"))
MEDIA_FOLDERS = ("DCIM", "Pictures", "Movies", *(
    f"Android/media/{package}/{app}/Media/{app} {kind}" for package, app in _WHATSAPP for kind in ("Images", "Video")))

# O Android não informa o nome dos apps pelo ADB; os demais aparecem pelo identificador.
APP_NAMES = {
    "com.whatsapp": "WhatsApp", "com.whatsapp.w4b": "WhatsApp Business", "org.telegram.messenger": "Telegram",
    "com.instagram.android": "Instagram", "com.facebook.katana": "Facebook", "org.videolan.vlc": "VLC",
    "com.spotify.music": "Spotify", "com.zhiliaoapp.musically": "TikTok",
}


def translate_error(exc: Exception) -> Exception:
    if isinstance(exc, (DeviceError, PassThroughError)):
        return exc
    text = str(exc).lower()
    if isinstance(exc, AdbUnavailableError):
        out: DeviceError = BackendUnavailableError(str(exc))
    elif "unauthorized" in text or "authorizing" in text:
        out = NotTrustedError(MSG_TRUST)
    elif "insufficient permissions" in text or "no permissions" in text:
        out = PermissionDeniedError("O Linux não liberou o acesso USB a este celular. Instale as regras do ADB "
                                    "(pacote android-sdk-platform-tools-common ou android-udev) e reconecte o cabo.")
    elif isinstance(exc, OSError) or "offline" in text or text == "closed" or (
            "device" in text and "not found" in text):
        out = DeviceDisconnectedError(MSG_GONE)
    elif "no such file" in text or "not a directory" in text:
        out = RemoteFileNotFoundError("Arquivo ou pasta não encontrado no aparelho.")
    elif "permission denied" in text or "not permitted" in text or "read-only" in text:
        out = PermissionDeniedError("O Android não permite esta operação neste local.")
    elif "no space left" in text:
        out = DeviceError("O celular está sem espaço livre.")
    else:
        out = DeviceError(f"Erro de comunicação com o aparelho: {exc}")
    out.origin = type(exc).__name__  # type: ignore[attr-defined] - ajuda no diagnóstico pelo log
    return out


@contextmanager
def _translated() -> Iterator[None]:
    try:
        yield
    except (DeviceError, PassThroughError):
        raise
    except Exception as exc:  # noqa: BLE001 - convertemos tudo em erro amigável
        raise translate_error(exc) from exc


def _run(client: AdbClient, serial: str, *args: str) -> str:
    """Executa um comando no aparelho com cada argumento escapado: um nome de arquivo nunca vira comando."""
    code, out, err = client.shell(serial, shlex.join(args))
    if code != 0:
        lines = (err.strip() or out.strip() or f"código {code}").splitlines()
        raise AdbError(" ".join(lines[:2]))  # o resto é a pilha do Java, inútil para quem lê a mensagem
    return out


class AdbSession:
    def __init__(self, info: DeviceInfo, client: AdbClient, volumes: tuple[str, ...], ls_v2: bool, *,
                 root_label: str, root_path: str, media_roots: tuple[str, ...] = ()) -> None:
        self.info = info
        self.root_label = root_label
        self.root_path = self.home_path = root_path
        self.media_roots = media_roots
        self._client = client
        self._volumes = volumes
        self.cards = volumes[1:]  # cartões SD: viram locais na barra lateral
        self._ls_v2 = ls_v2
        self._lock = threading.RLock()
        self._sync: AdbSync | None = None  # conexão das consultas; cada cópia usa a sua

    def _ask(self, fn: Callable[[AdbSync], object]):
        with self._lock, _translated():
            try:
                if self._sync is None:
                    self._sync = AdbSync(self._client, self.info.udid)
                return fn(self._sync)
            except Exception:
                self.close()  # a resposta pode ter ficado pela metade: a próxima consulta abre outra
                raise

    @staticmethod
    def _entry(path: str, s: AdbStat) -> FileEntry:
        is_dir = st.S_ISDIR(s.mode)
        return FileEntry(path.rsplit("/", 1)[-1] or "/", path, is_dir, 0 if is_dir else s.size, float(s.mtime))

    def stat(self, path: str) -> FileEntry:
        path = normalize_device_path(path)
        found = self._ask(lambda sync: sync.stat(path))
        if found.error in (1, 13):  # EPERM, EACCES
            raise PermissionDeniedError("O Android não permite esta operação neste local.")
        if found.error:
            raise RemoteFileNotFoundError("Arquivo ou pasta não encontrado no aparelho.")
        return self._entry(path, found)

    def exists(self, path: str) -> bool:
        try:
            self.stat(path)
            return True
        except RemoteFileNotFoundError:
            return False

    def iter_listdir(self, path: str) -> Iterator[FileEntry]:
        path = normalize_device_path(path)
        if not self.stat(path).is_dir:  # o ADB devolve "vazia" para uma pasta que não existe
            raise RemoteFileNotFoundError("Pasta não encontrada no aparelho.")
        base = path.rstrip("/")
        # links simbólicos podem formar ciclos; sockets e afins não são arquivos
        items = [i for i in self._ask(lambda sync: sync.listdir(path, self._ls_v2))
                 if i.name not in (".", "..") and (st.S_ISREG(i.mode) or st.S_ISDIR(i.mode))]
        if not self._ls_v2:  # a listagem antiga informa o tamanho em 32 bits
            items = self._ask(lambda sync: list(sync.stats([f"{base}/{i.name}" for i in items])))
        for item in items:
            if not item.error:  # com erro: sumiu entre a listagem e a consulta
                yield self._entry(f"{base}/{item.name}", item)

    def listdir(self, path: str) -> list[FileEntry]:
        return list(self.iter_listdir(path))

    def disk_usage(self) -> tuple[int, int] | None:
        try:
            return _disk_usage(_run(self._client, self.info.udid, "df", "-k", self._volumes[0]))
        except Exception:  # noqa: BLE001 - informação opcional
            return None

    def read_chunks(self, path: str, chunk_size: int = DEFAULT_CHUNK) -> Iterator[bytes]:
        path = normalize_device_path(path)
        with _translated(), AdbSync(self._client, self.info.udid) as sync:
            pending = bytearray()
            for data in sync.recv(path):
                pending += data
                if len(pending) >= chunk_size:
                    yield bytes(pending)
                    pending.clear()
            if pending:
                yield bytes(pending)

    def read_head(self, path: str, size: int) -> bytes:
        chunks = self.read_chunks(path, size)
        try:
            return next(chunks, b"")[:size]
        finally:
            chunks.close()  # type: ignore[attr-defined] - é um gerador

    def sha256(self, path: str) -> str:
        """Hash calculado no próprio aparelho, sem trazer o arquivo."""
        with _translated():
            # nomes com "\\" ou quebra de linha: o comando põe uma barra antes do hash
            out = _run(self._client, self.info.udid, "sha256sum", normalize_device_path(path))
        return out.lstrip("\\")[:64]

    def write_chunks(self, path: str, chunks: Iterable[bytes]) -> int:
        path = self._writable(path)
        with _translated(), AdbSync(self._client, self.info.udid) as sync:
            return sync.send(path, chunks)

    def _writable(self, path: str) -> str:
        """Só mexe em itens dentro da memória interna ou do cartão SD, nunca neles próprios."""
        path = normalize_device_path(path)
        if path.startswith("/sdcard/"):  # o atalho que as pessoas digitam
            path = self._volumes[0] + path[len("/sdcard"):]
        if not any(path.startswith(f"{volume}/") for volume in self._volumes):
            raise PermissionDeniedError("O Android não permite esta operação neste local.")
        return path

    def _change(self, *args: str) -> None:
        with _translated():
            _run(self._client, self.info.udid, *args)

    def mkdir(self, path: str) -> None:
        path = normalize_device_path(path)
        if path not in self._volumes:
            self._change("mkdir", "-p", self._writable(path))

    def remove(self, path: str) -> None:
        path = self._writable(path)
        self.stat(path)  # "rm -f" não reclama de um item que não existe
        self._change("rm", "-rf", path)

    def rename(self, src: str, dst: str) -> None:
        src, dst = self._writable(src), self._writable(dst)
        if self.exists(dst) and self.stat(dst).is_dir:
            raise DeviceError("Já existe uma pasta com esse nome.")  # o "mv" colocaria o item dentro dela
        self._change("mv", "-f", src, dst)
        self._announce(dst)

    def _announce(self, path: str) -> None:
        """Faz a foto aparecer na galeria do celular; do Android 11 em diante o sistema percebe sozinho.

        O motor sempre termina um envio com rename(), então isto cobre também os arquivos enviados.
        """
        # shortcut: ao renomear uma pasta, as fotos dela só reaparecem na galeria do Android 8 a 10
        # depois de reiniciar; anunciar cada uma se alguém sentir falta.
        if self._ls_v2 or path.rsplit(".", 1)[-1].lower() not in MEDIA_EXTENSIONS:
            return
        try:
            _run(self._client, self.info.udid, "am", "broadcast", "-a", "android.intent.action.MEDIA_SCANNER_SCAN_FILE",
                 "-d", "file://" + quote(path))
        except (AdbError, OSError) as exc:
            log.warning("O celular não foi avisado da foto nova: %s", exc)  # a cópia em si deu certo

    def close(self) -> None:
        with self._lock:
            sync, self._sync = self._sync, None
        if sync is not None:
            sync.close()


def _disk_usage(df: str) -> tuple[int, int] | None:
    m = re.search(r"\s(\d+)\s+\d+\s+(\d+)\s+\d+%", df)
    return (int(m[1]) * 1024, int(m[2]) * 1024) if m else None


class AndroidDeviceManager:
    platform = "android"

    def __init__(self, client: AdbClient | None = None) -> None:
        self._client = client or AdbClient()
        self._known: dict[str, DeviceInfo] = {}

    def list_devices(self) -> list[DeviceInfo]:
        with _translated():
            self._client.ensure_server()
            devices = self._client.devices()
        ready = {d.serial for d in devices if d.state == "device"}
        self._known = {serial: info for serial, info in self._known.items() if serial in ready}
        result = []
        for d in devices:
            conn = Connection.WIFI if ":" in d.serial or "._adb-tls" in d.serial else Connection.USB
            if d.state in ("unauthorized", "authorizing"):
                result.append(DeviceInfo(d.serial, "Celular aguardando autorização", connection=conn, trusted=False,
                                         platform="android"))
            elif d.state in ("device", "no permissions"):
                result.append(self._known.get(d.serial) or self._describe(d.serial, d.model, conn, d.state))
        return result

    def _describe(self, serial: str, model: str, conn: Connection, state: str) -> DeviceInfo:
        info = DeviceInfo(serial, model or "Android", model, connection=conn, platform="android")
        if state != "device":
            return info
        try:
            _, out, _ = self._client.shell(serial, "getprop ro.build.version.release; getprop ro.product.model; "
                                                   "settings get global device_name")
        except (AdbError, OSError) as exc:
            log.debug("Dados de %s indisponíveis agora: %s", serial[:8], exc)
            return info
        version, model, name = (*(line.strip() for line in out.splitlines()), "", "", "")[:3]
        if not name or name == "null" or " " in name and "exception" in name.lower():
            name = model or info.name
        info = DeviceInfo(serial, name, model, version, conn, platform="android")
        if version:
            self._known[serial] = info
        return info

    def _open(self, udid: str) -> tuple[DeviceInfo, tuple[str, ...], bool]:
        """(aparelho, volumes com a memória interna primeiro, listagem nova disponível)."""
        features = self._client.features(udid)
        if not {"shell_v2", "stat_v2"} <= features:
            raise DeviceError(MSG_OLD)
        info = self._known.get(udid) or DeviceInfo(udid, "Android", platform="android")
        code, out, _ = self._client.shell(udid, "am get-started-user-state 0; realpath /sdcard && ls /storage")
        lines = out.splitlines()
        root = next((i for i, line in enumerate(lines) if line.startswith("/")), None)
        # logo depois de ligar, o armazenamento ainda não existe mesmo num celular sem senha
        if code != 0 or root is None or "RUNNING_LOCKED" in lines:
            raise DeviceLockedError(MSG_LOCKED)
        cards = tuple(f"/storage/{name}" for name in lines[root + 1:] if name not in ("emulated", "self"))
        return info, (lines[root], *cards), "ls_v2" in features

    def open_media(self, udid: str) -> AdbSession:
        with _translated():
            info, volumes, ls_v2 = self._open(udid)
        session = AdbSession(info, self._client, volumes, ls_v2, root_label="Armazenamento interno",
                             root_path=volumes[0],
                             media_roots=tuple(f"{v}/{folder}" for v in volumes for folder in MEDIA_FOLDERS))
        if session.exists(f"{volumes[0]}/DCIM"):
            session.home_path = f"{volumes[0]}/DCIM"
        return session

    def open_app(self, udid: str, bundle_id: str, name: str | None = None) -> AdbSession:
        validate_name(bundle_id)
        with _translated():
            info, volumes, ls_v2 = self._open(udid)
        label = name or APP_NAMES.get(bundle_id, bundle_id)
        for kind in ("media", "data"):
            session = AdbSession(info, self._client, volumes, ls_v2, root_label=label,
                                 root_path=f"{volumes[0]}/Android/{kind}/{bundle_id}")
            if session.exists(session.root_path):
                return session
            session.close()
        raise RemoteFileNotFoundError("Este app não tem pasta de arquivos acessível.")

    def list_shared_apps(self, udid: str) -> list[AppInfo]:
        """Apps instalados pelo usuário com pasta em Android/media ou, se o aparelho deixar, Android/data."""
        with _translated():
            # Sem --user, o pm consulta todos os usuários e falha se houver uma Pasta Segura (Samsung) ou similar.
            out = _run(self._client, udid, "pm", "list", "packages", "-3", "--user", "0")
            installed = set(out.replace("package:", "").split())
        session = self.open_media(udid)
        try:
            found = set()
            for kind in ("media", "data"):
                try:
                    found |= {e.name for e in session.iter_listdir(f"{session.root_path}/Android/{kind}") if e.is_dir}
                except (RemoteFileNotFoundError, PermissionDeniedError):
                    continue
        finally:
            session.close()
        apps = [AppInfo(p, APP_NAMES.get(p, p)) for p in found & installed]
        return sorted(apps, key=lambda a: (a.bundle_id not in APP_NAMES, a.name.casefold()))

    def device_status(self, udid: str) -> DeviceStatus:
        """Bateria e espaço livre; nunca lança erro (informação apenas decorativa)."""
        try:
            _, out, _ = self._client.shell(udid, "dumpsys battery; df -k /sdcard/")
        except (AdbError, OSError):
            return DeviceStatus()
        level, status = re.search(r"^\s*level: (\d+)", out, re.M), re.search(r"^\s*status: (\d+)", out, re.M)
        total, free = _disk_usage(out) or (None, None)
        return DeviceStatus(total, free, int(level[1]) if level else None,
                            status[1] in "25" if status else None)  # 2 = carregando, 5 = completa

    def app_names(self, udid: str) -> dict[str, str]:
        return {}

    def backup_files_app(self, udid: str, base_dir: Path, progress: Callable[[float], None],
                         cancel: object, everything: bool = False) -> Path:
        raise DeviceError("O Android não precisa de cópia: os arquivos já aparecem no Armazenamento interno.")
