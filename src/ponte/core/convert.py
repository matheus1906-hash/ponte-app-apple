"""Conversão opcional de fotos HEIC (padrão do iPhone) para JPG."""

from __future__ import annotations

import logging
import os
import threading
import uuid
from pathlib import Path

from ponte.core.paths import unique_local_path

log = logging.getLogger(__name__)
_registered = False
_lock = threading.Lock()

HEIC_EXTENSIONS = {".heic", ".heif"}


def heic_supported() -> bool:
    """True se o pillow-heif estiver instalado (ele registra o leitor HEIC no Pillow)."""
    global _registered
    with _lock:
        if _registered:
            return True
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
            _registered = True
        except Exception:  # noqa: BLE001 - recurso opcional
            return False
    return True


def to_jpeg(path: Path, quality: int = 92, keep_original: bool = False) -> Path:
    """Converte qualquer imagem que o Pillow abra para JPG, preservando EXIF, perfil de cor e data.

    A gravação é atômica (temporário + rename). O original só é apagado depois
    que o JPG foi gravado com sucesso.
    """
    from PIL import Image

    path = Path(path)
    target = unique_local_path(path.with_suffix(".jpg"))
    tmp = target.with_name(f".ponte-{uuid.uuid4().hex[:10]}.part")
    try:
        with Image.open(path) as im:
            exif = im.getexif()
            # O leitor HEIC já aplica a rotação nos pixels: zera a tag para não girar duas vezes.
            if 0x0112 in exif:
                exif[0x0112] = 1
            params = {"quality": quality, "optimize": False, "exif": exif.tobytes()}
            icc = im.info.get("icc_profile")
            if icc:
                params["icc_profile"] = icc
            im.convert("RGB").save(tmp, "JPEG", **params)
        st = path.stat()
        os.replace(tmp, target)
        os.utime(target, (st.st_atime, st.st_mtime))
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    if not keep_original:
        try:
            path.unlink()
        except OSError:
            log.warning("Não foi possível apagar o original %s", path)
    return target


def heic_postprocess(path: Path) -> Path:
    """Gancho para o motor de transferência: converte só arquivos HEIC/HEIF."""
    if path.suffix.lower() in HEIC_EXTENSIONS and heic_supported():
        return to_jpeg(path)
    return path
