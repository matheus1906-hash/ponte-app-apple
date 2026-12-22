"""Locais da barra lateral: o que dá para abrir em cada aparelho."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Place:
    kind: str  # "gallery" | "media" | "app" | "files"
    bundle: str | None = None
    name: str = "Galeria"


GALLERY = Place("gallery", None, "Galeria")
DCIM = Place("media", None, "Pastas da câmera")
FILES_APP = Place("files", None, "No meu iPhone")
MEDIA_ROOT = Place("media_root", None, "Toda a mídia")
EXPLORER = Place("backup_all", None, "Explorador completo")
BACKUP_PLACES = ("files", "backup_all")

# (local, ícone, dica)
IOS_PLACES = (
    (GALLERY, "image", "Todas as fotos e vídeos juntos, do mais recente ao mais antigo"),
    (DCIM, "folder", "As pastas do rolo da câmera como o iPhone guarda (100APPLE, 101APPLE…)"),
    (MEDIA_ROOT, "folder", "Toda a área de mídia que o iPhone libera pelo cabo (DCIM, Downloads, "
                           "gravações, livros, PhotoData…)"),
    (FILES_APP, "doc", "Arquivos de “No meu iPhone” no app Arquivos (zip, PDF…), lidos pelo backup"),
    (EXPLORER, "archive", "Tudo o que o iOS deixa sair pelo cabo: app Arquivos, dados de cada app "
                          "(ex.: mídias do WhatsApp), grupos de apps e sistema — via backup"),
)
