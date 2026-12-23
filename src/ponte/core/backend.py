"""Contrato entre o núcleo e as implementações de acesso ao dispositivo.

Toda a lógica de transferência fala apenas com `DeviceSession`, o que permite
testar o motor com um dispositivo simulado e trocar a biblioteca USB sem mexer
na interface.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Protocol, runtime_checkable

from ponte.core.models import AppInfo, DeviceInfo, DeviceStatus, FileEntry

log = logging.getLogger(__name__)

DEFAULT_CHUNK = 1024 * 1024  # 1 MiB: bom equilíbrio entre vazão USB e memória


class PassThroughError(Exception):
    """Erros que atravessam os backends sem serem convertidos em DeviceError."""


class OperationCancelled(PassThroughError):
    """O usuário cancelou a operação."""


class LocalFileError(PassThroughError):
    """Falha ao ler/gravar no disco do computador (não no aparelho)."""


class DeviceError(Exception):
    """Erro com mensagem já pronta para mostrar ao usuário."""


class BackendUnavailableError(DeviceError):
    pass


class NotTrustedError(DeviceError):
    pass


class DeviceLockedError(DeviceError):
    pass


class DeviceDisconnectedError(DeviceError):
    pass


class RemoteFileNotFoundError(DeviceError):
    pass


class PermissionDeniedError(DeviceError):
    pass


@runtime_checkable
class DeviceSession(Protocol):
    """Sessão aberta com um dispositivo (fotos/DCIM ou documentos de um app)."""

    info: DeviceInfo
    root_label: str  # nome amigável: "Fotos e vídeos" ou o nome do app
    home_path: str  # pasta inicial sugerida ao abrir a sessão
    root_path: str  # pasta mais alta que a interface mostra
    media_roots: tuple[str, ...]  # pastas varridas pela galeria e pela importação de fotos

    def listdir(self, path: str) -> list[FileEntry]: ...

    def iter_listdir(self, path: str) -> Iterator[FileEntry]:
        """Entrega os itens aos poucos, para a interface mostrar pastas grandes sem esperar."""
        ...

    def read_head(self, path: str, size: int) -> bytes:
        """Lê só o começo do arquivo (miniaturas EXIF sem baixar a foto inteira)."""
        ...

    def disk_usage(self) -> tuple[int, int] | None:
        """(total, livre) em bytes, se o aparelho informar."""
        ...

    def stat(self, path: str) -> FileEntry: ...

    def exists(self, path: str) -> bool: ...

    def read_chunks(self, path: str, chunk_size: int = DEFAULT_CHUNK) -> Iterator[bytes]: ...

    def write_chunks(self, path: str, chunks: Iterable[bytes]) -> int: ...

    def mkdir(self, path: str) -> None: ...

    def remove(self, path: str) -> None: ...

    def rename(self, src: str, dst: str) -> None: ...

    def close(self) -> None: ...


@runtime_checkable
class DeviceManager(Protocol):
    def list_devices(self) -> list[DeviceInfo]: ...

    def open_media(self, udid: str) -> DeviceSession: ...

    def open_app(self, udid: str, bundle_id: str, name: str | None = None) -> DeviceSession: ...

    def list_shared_apps(self, udid: str) -> list[AppInfo]: ...

    def device_status(self, udid: str) -> DeviceStatus: ...

    def app_names(self, udid: str) -> dict[str, str]: ...

    def backup_files_app(self, udid: str, base_dir: Path, progress: Callable[[float], None],
                         cancel: object, everything: bool = False) -> Path:
        """Faz (ou atualiza) o backup local usado para ler "No meu iPhone". Retorna a pasta da cópia.

        Guarda só o app Arquivos, a menos que `everything` ou que já exista uma cópia completa.
        """
        ...


class CombinedDeviceManager:
    """Junta os gerenciadores de cada plataforma e encaminha cada aparelho para o seu.

    Se só um deles falhar (ex.: falta o componente da Apple), os aparelhos do outro continuam
    funcionando e os do que falhou ficam como estavam na última busca, para não piscar na tela.
    Se todos falharem, o erro sobe, como num gerenciador sozinho.
    """

    def __init__(self, managers: list[DeviceManager]) -> None:
        self._managers = managers
        self._last: list[list[DeviceInfo]] = [[] for _ in managers]
        self._errors: list[Exception | None] = [None] * len(managers)
        # Nunca esquece um aparelho já visto: o explorador do backup abre mesmo com ele desconectado.
        self._owner: dict[str, DeviceManager] = {}

    def list_devices(self) -> list[DeviceInfo]:
        def poll(i: int) -> None:
            try:
                self._last[i], error = self._managers[i].list_devices(), None
            except Exception as exc:  # noqa: BLE001 - a falha de uma plataforma não derruba a outra
                error = exc
            if type(error) is not type(self._errors[i]):  # só na mudança: a busca se repete a cada 2,5 s
                log.info("%s: %s", type(self._managers[i]).__name__, error or "respondendo de novo")
            self._errors[i] = error

        # Em paralelo: sem o serviço da Apple, o Windows leva 2 s para recusar a conexão.
        # shortcut: espera a busca mais lenta; dar um prazo a cada uma se um aparelho travado atrasar os outros.
        threads = [threading.Thread(target=poll, args=(i,), name="ponte-busca", daemon=True)
                   for i in range(len(self._managers))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if self._errors and all(self._errors):
            if len(self._errors) > 1 and all(isinstance(e, BackendUnavailableError) for e in self._errors):
                raise BackendUnavailableError(" ".join(self.problems))
            raise self._errors[0]
        for manager, devices in zip(self._managers, self._last):
            self._owner.update((d.udid, manager) for d in devices)
        return [d for devices in self._last for d in devices]

    @property
    def problems(self) -> list[str]:
        """Por que alguma plataforma não respondeu na última busca (explica uma lista vazia)."""
        return [str(e) for e in self._errors if e]

    @property
    def missing(self) -> dict[str, str]:
        """{plataforma: motivo} de quem está sem o componente do sistema na última busca."""
        return {m.platform: str(e) for m, e in zip(self._managers, self._errors)
                if isinstance(e, BackendUnavailableError)}

    def _of(self, udid: str) -> DeviceManager:
        try:
            return self._owner[udid]
        except KeyError:
            raise DeviceDisconnectedError("O aparelho não está conectado.") from None

    def open_media(self, udid: str) -> DeviceSession:
        return self._of(udid).open_media(udid)

    def open_app(self, udid: str, bundle_id: str, name: str | None = None) -> DeviceSession:
        return self._of(udid).open_app(udid, bundle_id, name)

    def list_shared_apps(self, udid: str) -> list[AppInfo]:
        return self._of(udid).list_shared_apps(udid)

    def device_status(self, udid: str) -> DeviceStatus:
        return self._of(udid).device_status(udid)

    def app_names(self, udid: str) -> dict[str, str]:
        return self._of(udid).app_names(udid)

    def backup_files_app(self, udid: str, base_dir: Path, progress: Callable[[float], None],
                         cancel: object, everything: bool = False) -> Path:
        return self._of(udid).backup_files_app(udid, base_dir, progress, cancel, everything)


def get_manager(demo: bool = False) -> DeviceManager:
    """Retorna o gerenciador real ou o de demonstração."""
    if demo:
        from ponte.core.backend_mock import create_demo_manager

        return create_demo_manager()
    from ponte.core.backend_android import AndroidDeviceManager
    from ponte.core.backend_ios import IOSDeviceManager

    return CombinedDeviceManager([IOSDeviceManager(), AndroidDeviceManager()])
