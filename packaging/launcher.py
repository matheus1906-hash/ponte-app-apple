"""Ponto de entrada usado pelo PyInstaller."""

import sys
import traceback


def _fatal(text: str) -> None:
    """Mostra o erro mesmo sem Qt (caixa nativa do Windows) e salva num arquivo."""
    from pathlib import Path

    log = Path.home() / "ponte-erro.txt"
    try:
        log.write_text(text, encoding="utf-8")
    except OSError:
        pass
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, f"O Ponte não conseguiu abrir.\n\nDetalhes salvos em:\n{log}\n\n"
                                         f"{text[-1500:]}", "Ponte", 0x10)
    elif sys.stderr:
        sys.stderr.write(text)


if __name__ == "__main__":
    try:
        from ponte.__main__ import main

        code = main()
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        _fatal(traceback.format_exc())
        code = 1
    raise SystemExit(code)
