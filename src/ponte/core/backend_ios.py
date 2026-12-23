"""Acesso real a iPhone/iPad via pymobiledevice3 (protocolo AFC sobre usbmux).

* Windows: o usbmux é o serviço "Apple Mobile Device", instalado com o app
  Apple Devices (Microsoft Store) ou com o iTunes.
* Linux: o daemon `usbmuxd` (pacote da distribuição).

O AFC continua funcionando no iOS 17+ pelo lockdown comum; o túnel RSD novo só
é necessário para serviços de desenvolvedor, que o Ponte não usa.

O código é defensivo quanto à versão da biblioteca: aceita APIs síncronas e
assíncronas (as chamadas assíncronas rodam num loop dedicado) e traduz erros
pelo nome da classe, que é estável entre versões.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import inspect
import logging
import sys
import threading
from collections.abc import Callable, Iterable, Iterator
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any, TypeVar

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
from ponte.core.models import AppInfo, Connection, DeviceInfo, DeviceStatus, FileEntry
from ponte.core.paths import normalize_device_path

T = TypeVar("T")
log = logging.getLogger(__name__)

# ----------------------------------------------------------------------------
# Tradução de erros
# ----------------------------------------------------------------------------
_TRUST = {
    "PairingDialogResponsePendingError", "NotPairedError", "InvalidHostIDError",
    "UserDeniedPairingError", "PairingError", "NotTrustedError", "FatalPairingError",
}
# Na pymobiledevice3, PasswordRequiredError herda de PairingError: por isso o
# "bloqueado" é testado ANTES do "confiar" (na v1.0 a ordem invertida mostrava
# "toque em Confiar" com o aparelho apenas bloqueado).
_LOCKED = {"PasswordRequiredError", "DeviceLockedError"}
_GONE = {
    "ConnectionFailedError", "ConnectionTerminatedError", "MuxException", "NoDeviceConnectedError",
    "DeviceNotFoundError", "BrokenPipeError", "ConnectionResetError", "ConnectionAbortedError",
    "IncompleteReadError", "ConnectionFailedToUsbmuxdError", "MuxVersionError", "TimeoutError",
    "InvalidConnectionError",
}
_NOT_FOUND = {"AfcFileNotFoundError", "FileNotFoundError"}
# Ordem de prioridade: o primeiro grupo que casar vence.
_RULES = ((_LOCKED, "locked"), (_NOT_FOUND, "missing"), (_GONE, "gone"), (_TRUST, "trust"))

# DCIM: o rolo da câmera. CPLAssets: originais que o Fotos do iCloud já baixou para o aparelho
# (ex.: fotos tiradas em outro aparelho). Os dois guardam arquivos completos.
IOS_MEDIA_ROOTS = ("/DCIM", "/PhotoData/CPLAssets")

MSG_TRUST = "Desbloqueie o aparelho e toque em “Confiar” para liberar este computador."
MSG_LOCKED = "O aparelho está bloqueado. Desbloqueie a tela para continuar."
MSG_GONE = "O aparelho foi desconectado. Verifique o cabo e conecte de novo."


def classify(exc: BaseException) -> str | None:
    own = type(exc).__name__
    for names, kind in _RULES:  # primeiro o nome exato da classe...
        if own in names:
            return kind
    mro = {cls.__name__ for cls in type(exc).__mro__}
    for names, kind in _RULES:  # ...depois as classes-mãe, na mesma prioridade
        if mro & names:
            return kind
    return None


def translate_error(exc: BaseException) -> Exception:
    if isinstance(exc, (DeviceError, PassThroughError)):
        return exc
    kind = classify(exc)
    if kind == "locked":
        out: DeviceError = DeviceLockedError(MSG_LOCKED)
    elif kind == "missing":
        out = RemoteFileNotFoundError("Arquivo ou pasta não encontrado no aparelho.")
    elif kind == "gone" or isinstance(exc, (ConnectionError, EOFError)):
        out = DeviceDisconnectedError(MSG_GONE)
    elif kind == "trust":
        out = NotTrustedError(MSG_TRUST)
    else:
        status = str(getattr(exc, "status", "")).upper()
        if "PERM" in status or isinstance(exc, PermissionError):
            out = PermissionDeniedError("O iOS não permite esta operação neste local.")
        elif "OBJECT_EXISTS" in status:
            out = DeviceError("Já existe um item com esse nome.")
        else:
            out = DeviceError(f"Erro de comunicação com o aparelho: {exc}")
    out.origin = type(exc).__name__  # type: ignore[attr-defined] - ajuda no diagnóstico pelo log
    return out


def _translated(fn: Callable[..., T]) -> Callable[..., T]:
    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> T:
        try:
            return fn(*args, **kwargs)
        except (DeviceError, PassThroughError):
            raise
        except Exception as exc:  # noqa: BLE001 - convertemos tudo em erro amigável
            raise translate_error(exc) from exc

    return wrapper


# ----------------------------------------------------------------------------
# Ponte sync/async
# ----------------------------------------------------------------------------
class _AsyncRunner:
    """Loop asyncio próprio numa thread, para versões assíncronas da biblioteca."""

    _instance: _AsyncRunner | None = None
    _lock = threading.Lock()

    def __init__(self) -> None:
        self.loop = asyncio.new_event_loop()
        t = threading.Thread(target=self.loop.run_forever, name="ponte-async", daemon=True)
        t.start()

    @classmethod
    def get(cls) -> _AsyncRunner:
        with cls._lock:
            if cls._instance is None:
                cls._instance = _AsyncRunner()
            return cls._instance

    def run(self, coro: Any, timeout: float | None = 120, cancel: Any = None) -> Any:
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        if cancel is None:
            try:
                return future.result(timeout)
            except concurrent.futures.TimeoutError:
                future.cancel()  # senão a chamada abandonada continuaria viva no loop
                raise
        while True:  # sem limite de tempo, mas o cancelamento vale mesmo se o aparelho parar de responder
            try:
                return future.result(0.25)
            except concurrent.futures.TimeoutError:
                if cancel.cancelled:
                    future.cancel()
                    cancel.check()


def resolve(value: Any) -> Any:
    """Se `value` for aguardável, executa no loop dedicado e devolve o resultado."""
    if inspect.isawaitable(value):
        return _AsyncRunner.get().run(value)
    return value


def call(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    return resolve(fn(*args, **kwargs))


# ----------------------------------------------------------------------------
# Conversões
# ----------------------------------------------------------------------------
def _to_epoch(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.timestamp()
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number > 1e17:  # nanossegundos
        return number / 1e9
    if number > 1e14:  # microssegundos
        return number / 1e6
    return number


def stat_to_entry(path: str, st: dict[str, Any]) -> FileEntry:
    path = normalize_device_path(path)
    kind = str(st.get("st_ifmt", "S_IFREG"))
    is_dir = kind.endswith("S_IFDIR")
    return FileEntry(
        name=path.rsplit("/", 1)[-1] or "/",
        path=path,
        is_dir=is_dir,
        size=0 if is_dir else int(st.get("st_size", 0) or 0),
        mtime=_to_epoch(st.get("st_mtime")),
        ctime=_to_epoch(st.get("st_birthtime")),
    )


def _values(lockdown: Any) -> dict[str, Any]:
    for attr in ("all_values", "short_info"):
        try:
            data = resolve(getattr(lockdown, attr))
            if isinstance(data, dict) and data:
                return data
        except Exception:  # noqa: BLE001
            continue
    try:
        data = call(lockdown.get_value)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


# ----------------------------------------------------------------------------
# Sessão AFC
# ----------------------------------------------------------------------------
class AfcSession:
    root_path = "/"
    media_roots = IOS_MEDIA_ROOTS

    def __init__(self, info: DeviceInfo, afc: Any, root_label: str, home_path: str = "/") -> None:
        self.info = info
        self.root_label = root_label
        self.home_path = home_path
        self._afc = afc
        # Uma conexão AFC processa uma requisição por vez.
        self._lock = threading.RLock()

    def _do(self, method: str, *args: Any, **kwargs: Any) -> Any:
        with self._lock:
            return call(getattr(self._afc, method), *args, **kwargs)

    @_translated
    def stat(self, path: str) -> FileEntry:
        path = normalize_device_path(path)
        return stat_to_entry(path, self._do("stat", path))

    @_translated
    def exists(self, path: str) -> bool:
        try:
            self.stat(path)
            return True
        except RemoteFileNotFoundError:
            return False

    def iter_listdir(self, path: str) -> Iterator[FileEntry]:
        path = normalize_device_path(path)
        try:
            names = self._do("listdir", path)
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        base = path.rstrip("/")
        for name in names:
            if name in (".", "..") or "/" in name or "\x00" in name:
                continue
            child = f"{base}/{name}"
            try:
                st = self._do("stat", child)
            except Exception as exc:  # noqa: BLE001
                err = translate_error(exc)
                if isinstance(err, RemoteFileNotFoundError):
                    continue  # item sumiu entre o listdir e o stat
                raise err from exc
            if str(st.get("st_ifmt", "")).endswith("S_IFLNK"):
                continue  # links simbólicos podem formar ciclos
            yield stat_to_entry(child, st)

    def listdir(self, path: str) -> list[FileEntry]:
        return list(self.iter_listdir(path))

    @_translated
    def read_head(self, path: str, size: int) -> bytes:
        path = normalize_device_path(path)
        handle = self._do("fopen", path, "r")
        try:
            return bytes(self._do("fread", handle, size) or b"")
        finally:
            try:
                self._do("fclose", handle)
            except Exception:  # noqa: BLE001
                pass

    def disk_usage(self) -> tuple[int, int] | None:
        try:
            info = self._do("get_device_info")
            return int(info["FSTotalBytes"]), int(info["FSFreeBytes"])
        except Exception:  # noqa: BLE001 - informação opcional
            return None

    def read_chunks(self, path: str, chunk_size: int = DEFAULT_CHUNK) -> Iterator[bytes]:
        path = normalize_device_path(path)
        try:
            handle = self._do("fopen", path, "r")
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        try:
            while True:
                try:
                    data = self._do("fread", handle, chunk_size)
                except Exception as exc:  # noqa: BLE001
                    raise translate_error(exc) from exc
                if not data:
                    break
                yield bytes(data)
        finally:
            try:
                self._do("fclose", handle)
            except Exception:  # noqa: BLE001 - conexão já pode ter caído
                pass

    @_translated
    def write_chunks(self, path: str, chunks: Iterable[bytes]) -> int:
        path = normalize_device_path(path)
        handle = self._do("fopen", path, "w")
        written = 0
        try:
            for chunk in chunks:
                if chunk:
                    self._do("fwrite", handle, chunk)
                    written += len(chunk)
        finally:
            try:
                self._do("fclose", handle)
            except Exception:  # noqa: BLE001
                pass
        return written

    @_translated
    def mkdir(self, path: str) -> None:
        self._do("makedirs", normalize_device_path(path))

    @_translated
    def remove(self, path: str) -> None:
        path = normalize_device_path(path)
        if path == "/":
            raise DeviceError("Não é possível apagar a raiz.")
        entry = self.stat(path)
        if entry.is_dir:
            for child in self.listdir(path):
                self.remove(child.path)
        self._do("rm", path)

    @_translated
    def rename(self, src: str, dst: str) -> None:
        self._do("rename", normalize_device_path(src), normalize_device_path(dst))

    def close(self) -> None:
        with self._lock:
            for name in ("close", "aclose"):
                fn = getattr(self._afc, name, None)
                if fn:
                    try:
                        call(fn)
                    except Exception:  # noqa: BLE001
                        pass
                    break


# ----------------------------------------------------------------------------
# Gerenciador
# ----------------------------------------------------------------------------
class IOSDeviceManager:
    platform = "ios"

    """Detecta aparelhos e abre sessões.

    Regras para a interface não "piscar":
    * um aparelho presente no usbmux NUNCA some da lista por causa de um erro
      momentâneo de lockdown: mantém-se a última informação conhecida;
    * o lockdown fica em cache e só é refeito quando um serviço falha.
    """

    def __init__(self) -> None:
        try:
            from pymobiledevice3 import usbmux  # noqa: F401
            from pymobiledevice3.lockdown import create_using_usbmux  # noqa: F401
        except ImportError as exc:
            raise BackendUnavailableError(
                "Biblioteca pymobiledevice3 não encontrada. Instale com: pip install pymobiledevice3"
            ) from exc
        self._lockdowns: dict[str, Any] = {}
        self._known: dict[str, DeviceInfo] = {}
        self._lock = threading.Lock()

    # -- conexão --------------------------------------------------------------
    @staticmethod
    def _mux_devices() -> list[Any]:
        from pymobiledevice3 import usbmux

        try:
            return list(call(usbmux.list_devices))
        except Exception as exc:  # noqa: BLE001
            names = {c.__name__ for c in type(exc).__mro__}
            if names & {"ConnectionFailedToUsbmuxdError", "ConnectionRefusedError", "FileNotFoundError"}:
                if sys.platform == "win32":
                    msg = ("O serviço “Apple Mobile Device” não respondeu (porta 27015). Ele vem com o "
                           "Apple Devices ou o iTunes e às vezes fica parado até o app ser aberto.")
                else:
                    msg = "O daemon usbmuxd não está rodando. Instale e inicie: sudo systemctl start usbmuxd"
                raise BackendUnavailableError(msg) from exc
            raise translate_error(exc) from exc

    def _lockdown(self, udid: str, autopair: bool) -> Any:
        from pymobiledevice3.lockdown import create_using_usbmux

        with self._lock:
            cached = self._lockdowns.get(udid)
        if cached is not None:
            return cached
        try:
            ld = call(create_using_usbmux, serial=udid, autopair=autopair)
        except Exception as exc:  # noqa: BLE001
            raise translate_error(exc) from exc
        with self._lock:
            self._lockdowns[udid] = ld
        return ld

    def _forget(self, udid: str) -> None:
        with self._lock:
            ld = self._lockdowns.pop(udid, None)
        if ld is not None:
            fn = getattr(ld, "close", None)
            if fn:
                try:
                    call(fn)
                except Exception:  # noqa: BLE001
                    pass

    def _info(self, udid: str, ld: Any, connection: Connection) -> DeviceInfo:
        v = _values(ld)
        return DeviceInfo(
            udid=udid,
            name=str(v.get("DeviceName") or "iPhone"),
            model=str(v.get("ProductType") or ""),
            os_version=str(v.get("ProductVersion") or ""),
            connection=connection,
            trusted=True,
        )

    def _with_lockdown(self, udid: str, action: Callable[[Any], T]) -> T:
        """Executa `action(lockdown)`; se falhar por sessão vencida, refaz o lockdown uma vez."""
        try:
            return action(self._lockdown(udid, autopair=True))
        except (DeviceLockedError, RemoteFileNotFoundError, PassThroughError):
            raise
        except Exception as first:  # noqa: BLE001
            log.info("Serviço falhou (%s: %s); refazendo a conexão de controle",
                     type(first).__name__, getattr(first, "origin", ""))
            self._forget(udid)
            try:
                return action(self._lockdown(udid, autopair=True))
            except Exception as exc:  # noqa: BLE001
                raise translate_error(exc) from exc

    # -- DeviceManager -------------------------------------------------------
    def list_devices(self) -> list[DeviceInfo]:
        seen: dict[str, Connection] = {}
        for dev in self._mux_devices():
            udid = str(getattr(dev, "serial", "") or "")
            if not udid:
                continue
            conn = Connection.USB if str(getattr(dev, "connection_type", "USB")).upper() == "USB" else Connection.WIFI
            if seen.get(udid) != Connection.USB:  # USB tem prioridade sobre Wi-Fi
                seen[udid] = conn
        for gone in set(self._lockdowns) - set(seen):
            self._forget(gone)
        for gone in set(self._known) - set(seen):
            self._known.pop(gone, None)

        result: list[DeviceInfo] = []
        for udid, conn in seen.items():
            try:
                info = self._info(udid, self._lockdown(udid, autopair=False), conn)
            except NotTrustedError:
                info = DeviceInfo(udid, "Aparelho aguardando confiança", connection=conn, trusted=False)
            except DeviceError as exc:
                # Erro momentâneo (bloqueado, lockdown ocupado...): mantém o que já sabíamos.
                log.debug("Lockdown de %s indisponível agora: %s", udid[:8], exc)
                info = self._known.get(udid) or DeviceInfo(udid, "iPhone", connection=conn, trusted=True)
            self._known[udid] = info
            result.append(info)
        return result

    @_translated
    def open_media(self, udid: str) -> AfcSession:
        from pymobiledevice3.services.afc import AfcService

        afc = self._with_lockdown(udid, lambda ld: call(AfcService, lockdown=ld))
        ld = self._lockdown(udid, autopair=True)
        session = AfcSession(self._info(udid, ld, Connection.USB), afc, "Fotos e vídeos")
        try:
            if session.stat("/DCIM").is_dir:
                session.home_path = "/DCIM"
        except DeviceError:
            pass
        return session

    @_translated
    def open_app(self, udid: str, bundle_id: str, name: str | None = None) -> AfcSession:
        from pymobiledevice3.services.house_arrest import HouseArrestService

        afc = self._with_lockdown(
            udid, lambda ld: call(HouseArrestService.create, ld, bundle_id, documents_only=True))
        ld = self._lockdown(udid, autopair=True)
        return AfcSession(self._info(udid, ld, Connection.USB), afc, name or bundle_id, home_path="/Documents")

    @_translated
    def list_shared_apps(self, udid: str) -> list[AppInfo]:
        from pymobiledevice3.services.installation_proxy import InstallationProxyService

        def fetch(ld: Any) -> dict:
            proxy = call(InstallationProxyService, lockdown=ld)
            try:
                return call(proxy.get_apps, application_type="User", calculate_sizes=False) or {}
            except TypeError:
                return call(proxy.get_apps) or {}

        apps = self._with_lockdown(udid, fetch)
        result = []
        for bundle_id, data in apps.items():
            if data.get("UIFileSharingEnabled"):
                name = data.get("CFBundleDisplayName") or data.get("CFBundleName") or bundle_id
                in_files = data.get("LSSupportsOpeningDocumentsInPlace") or data.get("UISupportsDocumentBrowser")
                result.append(AppInfo(bundle_id, str(name), bool(in_files)))
        return sorted(result, key=lambda a: a.name.casefold())

    def app_names(self, udid: str) -> dict[str, str]:
        """bundle id -> nome do app (para o explorador completo). Nunca lança erro."""
        from pymobiledevice3.services.installation_proxy import InstallationProxyService

        def fetch(ld: Any) -> dict:
            proxy = call(InstallationProxyService, lockdown=ld)
            try:
                return call(proxy.get_apps, application_type="Any", calculate_sizes=False) or {}
            except TypeError:
                return call(proxy.get_apps) or {}

        try:
            apps = self._with_lockdown(udid, fetch)
        except Exception as exc:  # noqa: BLE001
            log.info("Nomes dos apps indisponíveis: %s", exc)
            return {}
        return {str(b): str(d.get("CFBundleDisplayName") or d.get("CFBundleName") or b) for b, d in apps.items()}

    def device_status(self, udid: str) -> DeviceStatus:
        """Bateria e espaço livre; nunca lança erro (informação apenas decorativa)."""
        battery = charging = total = free = None
        try:
            ld = self._lockdown(udid, autopair=False)
            data = call(ld.get_value, domain="com.apple.mobile.battery") or {}
            if "BatteryCurrentCapacity" in data:
                battery = int(data["BatteryCurrentCapacity"])
            if "BatteryIsCharging" in data:
                charging = bool(data["BatteryIsCharging"])
        except Exception:  # noqa: BLE001
            pass
        try:
            ld = self._lockdown(udid, autopair=False)
            disk = call(ld.get_value, domain="com.apple.disk_usage") or {}
            total = int(disk.get("TotalDataCapacity") or disk.get("TotalDiskCapacity") or 0) or None
            free = int(disk.get("TotalDataAvailable") or disk.get("AmountDataAvailable") or 0) or None
        except Exception:  # noqa: BLE001
            pass
        return DeviceStatus(total, free, battery, charging)

    # -- "No meu iPhone" via backup ----------------------------------------------
    def backup_files_app(self, udid: str, base_dir: Path, progress: Callable[[float], None],
                         cancel: Any, everything: bool = False) -> Path:
        """Backup oficial (com.apple.mobilebackup2). Incremental quando já existe uma cópia.

        O iPhone sempre envia tudo; sem `everything`, só o app Arquivos é gravado no disco.
        """
        from pymobiledevice3.services.mobilebackup2 import BackupSelectionRule, Mobilebackup2Service

        from ponte.core.backup_files import (
            LOCAL_STORAGE_DOMAIN,
            ROOT_PREFIX,
            delete_snapshot,
            files_app_missing,
            has_snapshot,
            is_files_only,
            set_files_only,
            snapshot_dir,
        )

        base_dir = Path(base_dir)
        base_dir.mkdir(parents=True, exist_ok=True)
        full = not has_snapshot(base_dir, udid)
        only = not everything and (full or is_files_only(base_dir, udid))
        if everything and is_files_only(base_dir, udid):
            full = True  # faltam os outros arquivos: um incremental não os traria
        if only:
            set_files_only(base_dir, udid, True)  # antes: uma cópia interrompida não pode parecer completa

        def on_progress(value: Any) -> None:
            if cancel is not None:
                cancel.check()  # lança OperationCancelled: a biblioteca interrompe o backup
            try:
                progress(max(0.0, min(100.0, float(value))))
            except (TypeError, ValueError):
                pass

        service = None
        try:
            ld = self._lockdown(udid, autopair=True)
            service = call(Mobilebackup2Service, lockdown=ld)
            wanted = {"full": full, "backup_directory": str(base_dir), "progress_callback": on_progress}
            if only:
                rule = BackupSelectionRule(LOCAL_STORAGE_DOMAIN, ROOT_PREFIX, recursive=True)
                wanted["filter_callback"] = Mobilebackup2Service.selection_filter_callback([rule])
            try:
                params = inspect.signature(service.backup).parameters
                kwargs = {k: v for k, v in wanted.items() if k in params}
            except (TypeError, ValueError):
                kwargs = wanted
            log.info("Backup %s (%s) iniciado em %s", "completo" if full else "incremental",
                     "só o app Arquivos" if only else "tudo", base_dir)
            result = service.backup(**kwargs)
            if inspect.isawaitable(result):
                # um backup completo leva muito mais que os 120 s das outras chamadas
                _AsyncRunner.get().run(result, timeout=None, cancel=cancel)
        except PassThroughError:
            self._forget(udid)
            raise
        except Exception as exc:  # noqa: BLE001
            self._forget(udid)  # a conexão pode ter ficado inconsistente
            raise translate_error(exc) from exc
        finally:
            closer = getattr(service, "close", None)
            if closer:
                try:
                    call(closer)
                except Exception:  # noqa: BLE001
                    pass
        if not only:
            set_files_only(base_dir, udid, False)
        elif files_app_missing(snapshot_dir(base_dir, udid)):
            delete_snapshot(base_dir, udid)  # só tem o índice: não serve para nada
            raise DeviceError("O Ponte não conseguiu separar os arquivos do app Arquivos neste iPhone. "
                              "Abra o “Explorador completo”, que guarda a cópia inteira.")
        return snapshot_dir(base_dir, udid)
