"""Gera as capturas de tela da documentação usando o modo de demonstração.

Uso: python -m ponte.tools.screenshots docs/img
Funciona sem monitor (QT_QPA_PLATFORM=offscreen), inclusive no GitHub Actions.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path


def main(out_dir: str = "docs/img") -> int:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    tmp = Path(tempfile.mkdtemp(prefix="ponte-shots-"))
    os.environ["PONTE_SETTINGS_INI"] = str(tmp / "settings.ini")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    from PySide6.QtWidgets import QApplication

    from ponte.core.backend_mock import FolderDeviceManager, create_demo_manager
    from ponte.gui import main_window
    from ponte.gui.main_window import MainWindow
    from ponte.gui.places import DCIM, EXPLORER, FILES_APP
    from ponte.gui.theme import apply_theme
    from ponte.gui.wifi_dialog import WifiDialog

    app = QApplication.instance() or QApplication(sys.argv[:1])
    apply_theme(app)
    main_window.FilesAppDialog.exec = lambda self: 1  # sem diálogo: faz a cópia direto

    def wait(cond, timeout: float = 15.0) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            app.processEvents()
            if cond():
                return True
            time.sleep(0.01)
        return False

    def settle(seconds: float = 0.8) -> None:
        wait(lambda: False, seconds)

    def shot(widget, name: str) -> None:
        settle()
        widget.grab().save(str(out / name))
        print("  ", out / name)

    # 1) sem aparelho
    win = MainWindow(lambda: FolderDeviceManager({}), demo=True)
    win.resize(1280, 800)
    win.show()
    wait(lambda: win.empty.title.text() == "Conecte seu celular")
    shot(win, "conectar.png")
    win._on_guide_tab(1)
    shot(win, "conectar-android.png")
    win.close()

    # 2) galeria com miniaturas
    manager = create_demo_manager(tmp / "devices")
    win = MainWindow(lambda: manager, demo=True)
    win.settings.backup_dir = str(tmp / "copias")
    win.resize(1280, 800)
    win.show()
    wait(lambda: win.session is not None and win.model.rowCount() > 10)
    win._request_visible_thumbs()
    wait(lambda: len(win.thumbs._cache) >= 10, 10)
    shot(win, "galeria.png")

    # 3) agrupado por mês + modo seleção
    win.group_combo.setCurrentIndex(win.group_combo.findData("month"))
    win.btn_select.setChecked(True)
    for r in (0, 1, 2):
        win.table.selectionModel().select(win.proxy.index(r, 0),
                                          win.table.selectionModel().SelectionFlag.Select)
    shot(win, "selecao-agrupado.png")
    win.table.clearSelection()
    win.btn_select.setChecked(False)
    win.group_combo.setCurrentIndex(0)

    # 4) lista detalhada das pastas da câmera
    win.open_place(DCIM)
    wait(lambda: win.place == DCIM and win.model.rowCount() > 0)
    win.navigate("/DCIM/100APPLE")
    wait(lambda: win.model.rowCount() > 10)
    win.set_view_mode("list", save=False)
    shot(win, "lista.png")
    win.set_view_mode("grid", save=False)

    # 5) app Arquivos e explorador completo (via backup)
    win.open_place(FILES_APP)
    wait(lambda: win.place == FILES_APP and win.model.rowCount() > 0, 20)
    shot(win, "no-meu-iphone.png")
    win.open_place(EXPLORER)
    wait(lambda: win.place == EXPLORER and win.model.rowCount() > 0, 20)
    win.set_view_mode("list", save=False)
    shot(win, "explorador.png")
    win.set_view_mode("grid", save=False)

    # 6) Android: galeria com câmera, WhatsApp e cartão SD
    win.select_device("DEMO-ANDROID-0003")
    wait(lambda: win.session is not None and win.session.info.platform == "android" and win.model.rowCount() > 5)
    win._request_visible_thumbs()
    wait(lambda: len(win.thumbs._cache) >= 10, 10)
    win.transfer_card.hide()
    shot(win, "android.png")
    win.close()

    # 7) Wi‑Fi com QR code
    dlg = WifiDialog(tmp / "inbox", bind="127.0.0.1")
    dlg.resize(900, 600)
    dlg.show()
    shot(dlg, "wifi.png")
    dlg.done(0)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:]))
