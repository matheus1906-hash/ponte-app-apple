"""Ponte + pymobiledevice3 DE VERDADE, com um iPhone simulado no nível do protocolo.

Os testes de test_backend_ios.py trocam a biblioteca por uma imitação, então não percebem quando
ela muda a API (foi assim que abrir a pasta de um app pelo cabo parou de funcionar).
"""

import struct

import pytest

pytest.importorskip("pymobiledevice3")

from ponte.core.backend_ios import IOSDeviceManager  # noqa: E402
from ponte.core.transfer import TransferEngine, VerifyMode  # noqa: E402

STATUS, DATA, READ_DIR, STAT, MKDIR, FOPEN, FOPEN_RES, READ, WRITE, CLOSE, RENAME = (
    1, 2, 3, 0xA, 9, 0xD, 0xE, 0xF, 0x10, 0x14, 0x18)
NOT_FOUND = 8


class FakePhoneConnection:
    """Responde ao house_arrest (plist) e depois ao AFC (binário), como o iPhone."""

    def __init__(self):
        self.commands, self.out = [], b""
        self.files, self.dirs, self.handles = {}, {"/", "/Documents"}, {}

    async def send_recv_plist(self, message):
        self.commands.append(message)
        return {"Status": "Complete"}

    async def recvall(self, size):
        data, self.out = self.out[:size], self.out[size:]
        return data

    async def close(self):
        pass

    async def sendall(self, packet):
        _, _, _, number, op = struct.unpack("<8sQQQQ", packet[:40])
        reply_op, body = self.answer(op, packet[40:])
        self.out += struct.pack("<8sQQQQ", b"CFA6LPAA", 40 + len(body), 40 + len(body), number, reply_op) + body

    def answer(self, op, body):
        ok, missing = (STATUS, struct.pack("<Q", 0)), (STATUS, struct.pack("<Q", NOT_FOUND))
        if op in (READ_DIR, STAT, MKDIR, RENAME):
            path, *rest = [p.decode() for p in body.split(b"\0")]
            if op == MKDIR:
                self.dirs.add(path)
                return ok
            if op == RENAME:
                self.files[rest[0]] = self.files.pop(path)
                return ok
            if path not in self.dirs and path not in self.files:
                return missing
            if op == READ_DIR:
                items = [".", ".."] + [p.rsplit("/", 1)[1] for p in [*self.files, *self.dirs]
                                       if p != "/" and (p.rsplit("/", 1)[0] or "/") == path]
            else:
                kind = "S_IFDIR" if path in self.dirs else "S_IFREG"
                items = ["st_size", str(len(self.files.get(path, b""))), "st_blocks", "1", "st_nlink", "1",
                         "st_ifmt", kind, "st_mtime", "1700000000000000000", "st_birthtime", "1700000000000000000"]
            return DATA, b"".join(i.encode() + b"\0" for i in items)
        if op == FOPEN:
            mode, path = struct.unpack("<Q", body[:8])[0], body[8:].split(b"\0")[0].decode()
            if mode != 1:
                self.files[path] = b""
            self.handles[len(self.handles) + 1] = [path, 0]
            return FOPEN_RES, struct.pack("<Q", len(self.handles))
        handle = self.handles[struct.unpack("<Q", body[:8])[0]]
        if op == READ:
            size = struct.unpack("<Q", body[8:16])[0]
            data = self.files[handle[0]][handle[1]:handle[1] + size]
            handle[1] += len(data)
            return DATA, data
        if op == WRITE:
            self.files[handle[0]] += body[8:]
        return ok


@pytest.fixture
def phone():
    connection = FakePhoneConnection()

    class Lockdown:
        udid = "UDID-1"
        all_values = {"DeviceName": "iPhone do Teste", "ProductType": "iPhone15,3", "ProductVersion": "18.1"}

        async def start_lockdown_service(self, name, include_escrow_bag=False):
            assert "house_arrest" in name
            return connection

    manager = IOSDeviceManager()
    manager._lockdowns["UDID-1"] = Lockdown()
    return manager, connection


def test_app_folder_opens_writes_and_reads_over_the_cable(phone, tmp_path):
    manager, connection = phone
    session = manager.open_app("UDID-1", "org.videolan.vlc-ios", "VLC")
    assert connection.commands == [{"Command": "VendDocuments", "Identifier": "org.videolan.vlc-ios"}]

    sources = {"relatório.pdf": b"%PDF" + b"p" * 300_000, "projeto.zip": b"PK" + b"z" * 5000}
    for name, data in sources.items():
        (tmp_path / name).write_bytes(data)
    engine = TransferEngine(session, verify=VerifyMode.HASH)
    result = engine.run(engine.plan_upload([tmp_path / n for n in sources], session.home_path))
    assert result.ok and connection.files == {f"/Documents/{n}": d for n, d in sources.items()}

    out = tmp_path / "volta"
    result = engine.run(engine.plan_download(session.listdir("/Documents"), out))
    assert result.ok and {p.name: p.read_bytes() for p in out.iterdir()} == sources
    session.close()
