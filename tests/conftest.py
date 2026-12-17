import os
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ponte.core.backend_mock import FolderDeviceManager, FolderSession  # noqa: E402
from ponte.core.models import AppInfo, DeviceInfo  # noqa: E402

INFO = DeviceInfo("TEST-UDID-1", "iPhone Teste", "iPhone15,2", "17.5")


@pytest.fixture
def device_root(tmp_path: Path) -> Path:
    root = tmp_path / "device"
    album = root / "DCIM" / "100APPLE"
    album.mkdir(parents=True)
    for i in range(5):
        (album / f"IMG_{i:04d}.JPG").write_bytes(os.urandom(1000 + i * 3000))
    (album / "VID_0001.MOV").write_bytes(os.urandom(3 * 1024 * 1024 + 17))
    (root / "DCIM" / "Vazia").mkdir()
    return root


@pytest.fixture
def session(device_root: Path) -> FolderSession:
    return FolderSession(INFO, device_root, home_path="/DCIM")


@pytest.fixture
def manager(tmp_path: Path, device_root: Path) -> FolderDeviceManager:
    dev = tmp_path / "devwrap"
    shutil.copytree(device_root, dev / "media")
    (dev / "apps" / "com.t.app" / "Documents").mkdir(parents=True)
    return FolderDeviceManager({INFO.udid: (INFO, dev)}, {INFO.udid: [AppInfo("com.t.app", "App T")]})


def symlink_or_skip(link: Path, target: Path, is_dir: bool = False) -> None:
    """No Windows, criar links simbólicos exige modo desenvolvedor ou administrador."""
    try:
        link.symlink_to(target, target_is_directory=is_dir)
    except (OSError, NotImplementedError):
        pytest.skip("sistema não permite criar links simbólicos")
