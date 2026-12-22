"""Estruturas de dados imutáveis compartilhadas entre núcleo, CLI e interface."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Connection(str, Enum):
    USB = "USB"
    WIFI = "Wi-Fi"


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    udid: str
    name: str
    model: str = ""
    ios_version: str = ""
    connection: Connection = Connection.USB
    trusted: bool = True

    @property
    def kind(self) -> str:
        m = self.model.lower()
        if m.startswith("ipad"):
            return "iPad"
        if m.startswith("ipod"):
            return "iPod"
        return "iPhone"


@dataclass(frozen=True, slots=True)
class FileEntry:
    name: str
    path: str  # caminho POSIX absoluto dentro do dispositivo
    is_dir: bool
    size: int = 0
    mtime: float | None = None  # epoch em segundos (última modificação)
    ctime: float | None = None  # epoch em segundos (criação: para fotos, quando entrou na galeria)

    @property
    def created(self) -> float | None:
        """Data usada para ordenar fotos: criação, ou modificação se o aparelho não informar."""
        return self.ctime or self.mtime

    @property
    def extension(self) -> str:
        dot = self.name.rfind(".")
        return self.name[dot + 1 :].lower() if dot > 0 else ""


@dataclass(frozen=True, slots=True)
class AppInfo:
    bundle_id: str
    name: str
    in_files_app: bool = True  # a pasta aparece no app Arquivos, em "No meu iPhone"


@dataclass(frozen=True, slots=True)
class DeviceStatus:
    """Informações que mudam com o tempo; ficam fora de DeviceInfo para não redesenhar a lista."""

    total_bytes: int | None = None
    free_bytes: int | None = None
    battery: int | None = None  # porcentagem
    charging: bool | None = None
