"""Miniaturas rápidas: extrai a prévia JPEG que a câmera embute no EXIF.

Uma foto JPEG do iPhone tem ~3 MB, mas a miniatura EXIF tem ~10–30 KB e fica
nos primeiros kilobytes do arquivo. Ler só o começo deixa a grade de fotos
dezenas de vezes mais rápida e quase não ocupa o cabo.
"""

from __future__ import annotations

import struct

HEAD_BYTES = 128 * 1024  # o segmento APP1 (EXIF) tem no máximo 64 KB


def exif_thumbnail(head: bytes) -> tuple[bytes | None, int]:
    """Retorna (jpeg_da_miniatura | None, orientação EXIF 1–8)."""
    try:
        if not head.startswith(b"\xff\xd8"):
            return None, 1
        i = 2
        while i + 4 <= len(head):
            if head[i] != 0xFF:
                return None, 1
            marker = head[i + 1]
            if marker == 0xFF:  # bytes de preenchimento
                i += 1
                continue
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                i += 2
                continue
            if marker in (0xDA, 0xD9):  # início da imagem: não há mais metadados
                break
            seg_len = int.from_bytes(head[i + 2:i + 4], "big")
            segment = head[i + 4:i + 2 + seg_len]
            if marker == 0xE1 and segment.startswith(b"Exif\x00\x00"):
                return _parse_tiff(segment[6:])
            i += 2 + seg_len
    except (struct.error, IndexError, ValueError):
        pass
    return None, 1


def _parse_tiff(t: bytes) -> tuple[bytes | None, int]:
    if len(t) < 8:
        return None, 1
    if t[:2] == b"II":
        endian = "<"
    elif t[:2] == b"MM":
        endian = ">"
    else:
        return None, 1

    def u16(off: int) -> int:
        return struct.unpack_from(endian + "H", t, off)[0]

    def u32(off: int) -> int:
        return struct.unpack_from(endian + "I", t, off)[0]

    def read_ifd(off: int) -> tuple[dict[int, int], int]:
        count = u16(off)
        if count > 512:  # arquivo corrompido ou malicioso
            raise ValueError("IFD grande demais")
        tags: dict[int, int] = {}
        for k in range(count):
            e = off + 2 + 12 * k
            tag, typ = u16(e), u16(e + 2)
            tags[tag] = u16(e + 8) if typ == 3 else u32(e + 8)
        return tags, u32(off + 2 + 12 * count)

    ifd0, ifd1_off = read_ifd(u32(4))
    orientation = ifd0.get(0x0112, 1)
    if not 1 <= orientation <= 8:
        orientation = 1
    if ifd1_off and ifd1_off < len(t):
        ifd1, _ = read_ifd(ifd1_off)
        off, length = ifd1.get(0x0201), ifd1.get(0x0202)
        if off and length and off + length <= len(t):
            thumb = t[off:off + length]
            if thumb.startswith(b"\xff\xd8"):
                return thumb, orientation
    return None, orientation


# Rotação (graus, espelhar) para cada orientação EXIF.
ORIENTATION_TRANSFORM = {
    1: (0, False), 2: (0, True), 3: (180, False), 4: (180, True),
    5: (90, True), 6: (90, False), 7: (270, True), 8: (270, False),
}
