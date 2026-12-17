"""Validação de caminhos.

Dois perigos principais:
* nomes vindos do dispositivo podem conter `..`, `/`, caracteres proibidos no
  Windows ou nomes reservados (CON, NUL...). Gravar isso sem tratar permitiria
  escrever fora da pasta escolhida (path traversal) ou falhar no Windows;
* caminhos do dispositivo montados a partir de entrada do usuário precisam ser
  normalizados para não escapar da raiz.
"""

from __future__ import annotations

import posixpath
import re
from pathlib import Path

_WIN_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
MAX_NAME_BYTES = 240  # margem abaixo de 255 para sufixos como " (12)" e ".part"


class UnsafePathError(ValueError):
    """Caminho recusado por segurança."""


def normalize_device_path(path: str) -> str:
    """Normaliza um caminho absoluto do dispositivo, sem escapar da raiz."""
    if not isinstance(path, str) or "\x00" in path:
        raise UnsafePathError("caminho inválido")
    if not path.startswith("/"):
        path = "/" + path
    parts: list[str] = []
    for part in path.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                raise UnsafePathError(f"caminho escapa da raiz: {path!r}")
            parts.pop()
            continue
        parts.append(part)
    return "/" + "/".join(parts)


def validate_name(name: str) -> str:
    """Garante que `name` é um único componente de caminho."""
    if not name or name in (".", "..") or "/" in name or "\x00" in name:
        raise UnsafePathError(f"nome inválido: {name!r}")
    return name


def device_join(base: str, name: str) -> str:
    return normalize_device_path(posixpath.join(normalize_device_path(base), validate_name(name)))


def device_parent(path: str) -> str:
    return posixpath.dirname(normalize_device_path(path)) or "/"


def _truncate_utf8(text: str, limit: int) -> str:
    data = text.encode("utf-8")
    if len(data) <= limit:
        return text
    return data[:limit].decode("utf-8", errors="ignore")


def safe_local_name(name: str) -> str:
    """Converte um nome do dispositivo num nome válido no Windows e no Linux."""
    cleaned = _WIN_FORBIDDEN.sub("_", name).strip().rstrip(". ")
    if cleaned in ("", ".", ".."):
        cleaned = "_"
    # O Windows reserva o nome base mesmo com extensão: "CON.txt", "nul.tar.gz".
    if cleaned.split(".", 1)[0].strip().upper() in _WIN_RESERVED:
        cleaned = "_" + cleaned
    if len(cleaned.encode("utf-8")) > MAX_NAME_BYTES:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and stem and len(ext) <= 16:
            ext_part = "." + ext
            cleaned = _truncate_utf8(stem, MAX_NAME_BYTES - len(ext_part.encode("utf-8"))) + ext_part
        else:
            cleaned = _truncate_utf8(cleaned, MAX_NAME_BYTES)
    return cleaned


def safe_local_join(root: Path, *names: str) -> Path:
    """Junta nomes já sanitizados a `root`, garantindo que o resultado fica dentro dele."""
    root_resolved = root.resolve()
    target = root_resolved.joinpath(*(safe_local_name(n) for n in names))
    resolved = target.resolve()
    if resolved != root_resolved and root_resolved not in resolved.parents:
        raise UnsafePathError(f"destino fora da pasta escolhida: {target}")
    return target


def numbered_name(name: str, n: int) -> str:
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        return f"{name} ({n})"
    return f"{stem} ({n}).{ext}"


def unique_local_path(path: Path) -> Path:
    """Retorna `path` ou a primeira variação "nome (n).ext" que ainda não existe."""
    if not path.exists():
        return path
    for n in range(1, 10_000):
        candidate = path.with_name(numbered_name(path.name, n))
        if not candidate.exists():
            return candidate
    raise FileExistsError(f"não foi possível achar nome livre para {path}")
