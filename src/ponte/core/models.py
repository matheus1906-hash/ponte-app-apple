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
    os_version: str = ""
    connection: Connection = Connection.USB
    trusted: bool = True
    platform: str = "ios"  # "ios" | "android"

    @property
    def os_label(self) -> str:
        """Ex.: "iOS 18.2" ou "Android 15"; vazio se o aparelho não informar."""
        system = "Android" if self.platform == "android" else "iOS"
        return f"{system} {self.os_version}" if self.os_version else ""

    @property
    def kind(self) -> str:
        if self.platform == "android":
            return "Android"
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
