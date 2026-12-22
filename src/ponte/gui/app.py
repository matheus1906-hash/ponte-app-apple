"""Inicialização da interface gráfica."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from ponte import __app_name__, __version__


def _rotate(source: str, dest: str) -> None:
    """Com duas janelas abertas o Windows não deixa trocar o arquivo: segue no mesmo, sem perder linhas."""
    try:
        os.replace(source, dest)
    except OSError:
        pass


def _setup_logging(debug: bool) -> None:
    from PySide6.QtCore import QStandardPaths

    log_dir = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
                   or Path.home() / ".ponte")
    # No .exe sem console, sys.stderr é None: só registra no terminal se ele existir.
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)] if sys.stderr else []
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(log_dir / "ponte.log", maxBytes=MAX_LOG, backupCount=2, encoding="utf-8")
        handler.rotator = _rotate
        handlers.append(handler)
    except OSError:
        pass
    logging.basicConfig(level=logging.DEBUG if debug else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)
    global LOG_FILE
    LOG_FILE = log_dir / "ponte.log"


LOG_FILE: Path | None = None
MAX_LOG = 2_000_000  # bytes


_fault_file = None


def _install_diagnostics(app) -> None:
    """Registra quedas nativas (faulthandler) e travamentos da janela (vigia).

    Na v1.1 o programa fechou algumas vezes sem deixar rastro no log; com isto,
    qualquer queda ou congelamento grava a pilha de todas as threads em
    ponte-falhas.log, na mesma pasta do ponte.log.
    """
    import faulthandler
    import threading
    import time

    from PySide6.QtCore import QTimer

    global _fault_file
    if LOG_FILE is None:
        return
    try:
        fault_path = LOG_FILE.with_name("ponte-falhas.log")
        # o faulthandler escreve direto no arquivo, sem rotação: recomeça ao abrir se passou do limite
        mode = "w" if fault_path.exists() and fault_path.stat().st_size > MAX_LOG else "a"
        _fault_file = open(fault_path, mode, encoding="utf-8")  # noqa: SIM115
        _fault_file.write(f"\n=== Ponte {__version__} iniciado {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        _fault_file.flush()
        faulthandler.enable(_fault_file, all_threads=True)
    except OSError:
        return

    beat = {"t": time.monotonic(), "reported": False}
    heart = QTimer(app)
    heart.setInterval(500)
    heart.timeout.connect(lambda: beat.update(t=time.monotonic(), reported=False))
    heart.start()
    app._ponte_heart = heart  # mantém referência

    def watch() -> None:
        while True:
            time.sleep(2)
            late = time.monotonic() - beat["t"]
            if late > 8 and not beat["reported"]:
                beat["reported"] = True
                logging.getLogger("ponte").warning("A janela ficou %.0f s sem responder; pilhas em ponte-falhas.log",
                                                   late)
                try:
                    _fault_file.write(f"\n--- janela sem responder há {late:.0f} s ---\n")
                    faulthandler.dump_traceback(_fault_file, all_threads=True)
                    _fault_file.flush()
                except (OSError, ValueError):
                    return

    threading.Thread(target=watch, name="ponte-vigia", daemon=True).start()


def _install_crash_handler() -> None:
    """Erros inesperados viram uma janela com detalhes, em vez de o programa sumir."""
    import traceback

    def hook(exc_type, exc, tb) -> None:
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        logging.getLogger("ponte").critical("Erro inesperado:\n%s", text)
        try:
            from PySide6.QtWidgets import QApplication, QMessageBox

            if QApplication.instance():
                box = QMessageBox(QMessageBox.Icon.Critical, "Ponte — erro inesperado",
                                  "O Ponte encontrou um erro. Os detalhes foram salvos em:\n"
                                  f"{LOG_FILE}")
                box.setDetailedText(text)
                box.exec()
        except Exception:  # noqa: BLE001
            pass

    sys.excepthook = hook


def run(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ponte", description="Interface gráfica do Ponte")
    parser.add_argument("--demo", action="store_true", help="usa aparelhos simulados")
    parser.add_argument("--debug", action="store_true", help="log detalhado")
    args, qt_args = parser.parse_known_args(argv or [])

    try:
        from PySide6.QtWidgets import QApplication
    except ImportError:
        print("PySide6 não está instalado. Rode: pip install -r requirements.txt", file=sys.stderr)
        return 1

    from ponte.core.backend import get_manager
    from ponte.gui.main_window import MainWindow
    from ponte.gui.theme import apply_theme

    QApplication.setApplicationName(__app_name__)
    QApplication.setApplicationVersion(__version__)
    QApplication.setOrganizationName("Ponte")
    if sys.platform == "win32":  # ícone próprio na barra de tarefas
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Ponte.Ponte")
        except Exception:  # noqa: BLE001
            pass

    app = QApplication([sys.argv[0], *qt_args])
    _setup_logging(args.debug)
    _install_crash_handler()
    _install_diagnostics(app)
    import platform

    logging.getLogger("ponte").info("Ponte %s iniciando (%s %s, Python %s)", __version__, platform.system(),
                                    platform.release(), platform.python_version())
    apply_theme(app)
    # android=False até as telas do Android existirem (docs/PLANO-ANDROID.md, PR 3)
    window = MainWindow(lambda: get_manager(demo=args.demo, android=False), demo=args.demo)
    window.show()
    code = app.exec()
    logging.getLogger("ponte").info("Ponte encerrado normalmente (código %s)", code)
    return code
