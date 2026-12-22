"""Locais da barra lateral: o que dá para abrir em cada aparelho."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Place:
    kind: str  # "gallery" | "media" | "media_root" | "volume" | "app" | "files" | "backup_all"
    bundle: str | None = None  # app ou, em "volume", o caminho do cartão SD
    name: str = "Galeria"


GALLERY = Place("gallery", None, "Galeria")
DCIM = Place("media", None, "Pastas da câmera")
FILES_APP = Place("files", None, "No meu iPhone")
MEDIA_ROOT = Place("media_root", None, "Toda a mídia")
STORAGE = Place("media_root", None, "Armazenamento interno")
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
ANDROID_PLACES = (
    (GALLERY, "image", "Fotos e vídeos da câmera, do WhatsApp e do cartão SD, do mais recente ao mais antigo"),
    (DCIM, "folder", "As pastas da câmera (DCIM)"),
    (STORAGE, "folder", "Todos os arquivos do celular: Download, Documentos, Música…"),
)


def places_for(platform: str, cards: tuple[str, ...] = ()) -> tuple[tuple[Place, str, str], ...]:
    if platform != "android":
        return IOS_PLACES
    sd = ((Place("volume", path, "Cartão SD" if len(cards) == 1 else f"Cartão SD {i}"), "folder",
           "Todos os arquivos do cartão de memória") for i, path in enumerate(cards, 1))
    return (*ANDROID_PLACES, *sd)


# Como conectar: plataforma -> (aba, explicação, passos)
GUIDES = {
    "ios": ("iPhone ou iPad",
            "Use o cabo USB. Fotos, vídeos e arquivos de apps aparecem aqui como numa pasta comum.",
            ["Conecte o cabo ao computador", "Desbloqueie a tela do aparelho",
             "Se aparecer o aviso, toque em “Confiar” e digite o código"]),
    "android": ("Android",
                "Na primeira vez, o Android pede para ligar a “Depuração USB”. Depois de usar, você pode desligá-la. "
                "Prefere não mexer nisso? Use o Wi‑Fi.",
                ["Em Configurações › Sobre o telefone, toque 7 vezes\nem “Número da versão”",
                 "Em Configurações › Sistema › Opções do desenvolvedor,\nligue “Depuração USB”",
                 "Conecte o cabo, desbloqueie a tela e toque em “Permitir”"]),
}
