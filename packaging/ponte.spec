# Receita única do PyInstaller, usada pelo release.yml (Windows e Linux) e pelo GERAR_PONTE_EXE.bat.
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules, copy_metadata

PACKAGING = Path(SPECPATH)  # noqa: F821 - SPECPATH, Analysis, PYZ, EXE e COLLECT vêm do PyInstaller

heif_datas, heif_binaries, heif_imports = collect_all("pillow_heif")

a = Analysis(  # noqa: F821
    [str(PACKAGING / "launcher.py")],
    pathex=[str(PACKAGING.parent / "src")],
    binaries=heif_binaries,
    datas=collect_data_files("pymobiledevice3") + copy_metadata("pymobiledevice3") + heif_datas,
    hiddenimports=["qrcode", "PIL.Image", "iphone_backup_decrypt", "sqlite3",
                   *collect_submodules("ponte"), *collect_submodules("pymobiledevice3"), *heif_imports],
    excludes=["tkinter", "pytest", "PySide6.QtNetwork", "IPython", "jedi", "matplotlib", "pandas", "scipy"],
)
pyz = PYZ(a.pure)  # noqa: F821
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="Ponte", console=False,  # noqa: F821
          icon=str(PACKAGING / "ponte.ico"))
COLLECT(exe, a.binaries, a.datas, name="Ponte")  # noqa: F821
