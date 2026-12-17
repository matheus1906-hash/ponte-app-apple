"""Contrato entre o núcleo e as implementações de acesso ao dispositivo.

Toda a lógica de transferência fala apenas com `DeviceSession`, o que permite
testar o motor com um dispositivo simulado e trocar a biblioteca USB sem mexer
na interface.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Protocol, runtime_checkable

from ponte.core.models import AppInfo, DeviceInfo, DeviceStatus, FileEntry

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

    def backup_will_encrypt(self, udid: str) -> bool: ...

    def app_names(self, udid: str) -> dict[str, str]: ...

    def backup_files_app(self, udid: str, base_dir: Path, progress: Callable[[float], None],
                         cancel: object) -> Path:
        """Faz (ou atualiza) o backup local usado para ler "No meu iPhone". Retorna a pasta da cópia."""
        ...


def get_manager(demo: bool = False) -> DeviceManager:
    """Retorna o gerenciador real ou o de demonstração."""
    if demo:
        from ponte.core.backend_mock import create_demo_manager

        return create_demo_manager()
    from ponte.core.backend_ios import IOSDeviceManager

    return IOSDeviceManager()
