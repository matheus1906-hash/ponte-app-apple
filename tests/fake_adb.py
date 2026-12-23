"""Servidor ADB falso, em socket real, apoiado numa pasta: imita um celular no nível do protocolo.

Os comandos são separados com shlex, como o sh do aparelho faria: um nome de arquivo que não
tenha sido escapado vira outro comando e o teste falha.
"""

import hashlib
import os
import shlex
import shutil
import socketserver
import struct
import threading
from pathlib import Path
from urllib.parse import unquote

INTERNAL = "/storage/emulated/0"
MISSING = 2


class _Handler(socketserver.BaseRequestHandler):
    def exact(self, n):
        data = b""
        while len(data) < n:
            part = self.request.recv(n - len(data))
            if not part:
                raise EOFError
            data += part
        return data

    def okay(self, text=None):
        self.request.sendall(b"OKAY" + (b"" if text is None else b"%04x" % len(text.encode()) + text.encode()))

    def fail(self, text):
        self.request.sendall(b"FAIL%04x" % len(text) + text.encode())

    def handle(self):
        phone = self.server.phone
        try:
            while True:
                service = self.exact(int(self.exact(4), 16)).decode()
                phone.services.append(service)
                if service == "host:devices-l":
                    return self.okay("".join(f"{line}\n" for line in phone.lines))
                if service.startswith("host-serial:"):
                    return self.okay(",".join(phone.features))
                if service.startswith("host:transport:"):
                    if phone.refuse:
                        return self.fail(phone.refuse)
                    self.okay()
                elif service.startswith("shell,v2,raw:"):
                    self.okay()
                    return self.shell(phone, service.split(":", 1)[1])
                elif service == "sync:":
                    self.okay()
                    while True:
                        self.sync(phone)
        except (EOFError, OSError):
            pass

    def shell(self, phone, command):
        code, out, err = phone.shell(command)
        for kind, data in ((1, out.encode()), (2, err.encode()), (3, bytes([code]))):
            if data:
                self.request.sendall(struct.pack("<BI", kind, len(data)) + data)

    def sync(self, phone):
        kind, size = struct.unpack("<4sI", self.exact(8))
        path = self.exact(size).decode()
        if kind == b"STA2":
            self.request.sendall(self.stat2(phone, b"STA2", phone.local(path)))
        elif kind in (b"LIS2", b"LIST"):
            folder = phone.local(path)
            for p in sorted(folder.iterdir()) if folder.is_dir() else ():
                name = p.name.encode()
                if kind == b"LIS2":
                    head = self.stat2(phone, b"DNT2", p)
                else:
                    s = p.stat()
                    head = struct.pack("<4sIII", b"DENT", s.st_mode, phone.size(p) & 0xFFFFFFFF, int(s.st_mtime))
                self.request.sendall(head + struct.pack("<I", len(name)) + name)
            self.request.sendall(b"DONE" + bytes(72 if kind == b"LIS2" else 16))
        elif kind == b"RECV":
            self.recv_file(phone, phone.local(path))
        elif kind == b"SEND":
            self.send_file(phone, phone.local(path.rsplit(",", 1)[0]))

    def stat2(self, phone, kind, p):
        if not p.exists():
            return struct.pack("<4sIQQIIIIQqqq", kind, MISSING, *[0] * 10)
        s = p.stat()
        return struct.pack("<4sIQQIIIIQqqq", kind, 0, 0, 0, s.st_mode, 1, 0, 0, phone.size(p), 0, int(s.st_mtime), 0)

    def status(self, kind, text=b""):
        self.request.sendall(kind + struct.pack("<I", len(text)) + text)

    def recv_file(self, phone, p):
        if not p.is_file():
            return self.status(b"FAIL", b"open failed: No such file or directory")
        data = p.read_bytes()
        for i in range(0, len(data), 65536):
            if phone.drop_after is not None and i >= phone.drop_after:
                raise EOFError
            self.status(b"DATA", data[i:i + 65536].replace(b"v", b"w") if phone.corrupt else data[i:i + 65536])
        self.status(b"DONE")

    def send_file(self, phone, p):
        p.parent.mkdir(parents=True, exist_ok=True)
        try:
            with p.open("wb") as fh:
                while True:
                    kind, size = struct.unpack("<4sI", self.exact(8))
                    if kind == b"DONE":
                        break
                    fh.write(self.exact(size))
                    if phone.full_after is not None and fh.tell() > phone.full_after:
                        self.status(b"FAIL", b"write failed: No space left on device")
                        raise EOFError
        except (EOFError, OSError):
            p.unlink(missing_ok=True)  # como o adbd: não deixa arquivo parcial
            raise
        self.status(b"OKAY")


class FakePhone:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.lines = ["SERIAL1 device product:p model:Pixel_9 device:d transport_id:1"]
        self.features = ["shell_v2", "stat_v2", "ls_v2"]
        self.refuse = self.drop_after = self.full_after = None
        self.locked = self.starting = self.corrupt = False
        self.sizes = {}  # tamanhos fingidos, para arquivos acima de 4 GB
        self.packages = ["com.whatsapp", "com.exemplo.jogo"]
        self.services = []
        self.announced = []  # fotos avisadas à galeria do celular
        for folder in ("DCIM/Camera", "Pictures", "Download", "Android/media/com.whatsapp", "Android/data"):
            self.local(f"{INTERNAL}/{folder}").mkdir(parents=True)
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler)
        self.server.daemon_threads = True
        self.server.phone = self
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def local(self, path: str) -> Path:
        return self.root / path.replace("/sdcard", INTERNAL, 1).lstrip("/")

    def size(self, p: Path) -> int:
        return self.sizes.get(p.name, p.stat().st_size)

    def shell(self, command):
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        out, args, code = "", [], 0
        for token in [*lexer, ";"]:
            if token in (";", "&&"):
                code, text, err = self.run(args)
                out += text
                if code and (token == "&&" or err):
                    return code, out, err
                args = []
            else:
                args.append(token)
        return code, out, ""

    def run(self, args):
        name, *rest = args
        if name == "getprop":
            return 0, {"ro.build.version.release": "16\n", "ro.product.model": "Pixel 9\n"}[rest[0]], ""
        if name == "settings":
            return 0, "Celular da Ana\n", ""
        if name == "realpath":
            return (1, "", "realpath: No such file or directory") if self.starting else (0, INTERNAL + "\n", "")
        if name == "am" and rest[0] == "broadcast":
            self.announced.append(unquote(rest[-1]))
        elif name == "am":
            return 0, "RUNNING_LOCKED\n" if self.locked else "RUNNING_UNLOCKED\n", ""
        if name == "ls":
            return 0, "".join(f"{p.name}\n" for p in self.local(rest[0]).iterdir()) + "self\n", ""
        if name == "pm":
            if "--user" not in args:  # como um Samsung com Pasta Segura
                return 255, "", "Exception occurred:\njava.lang.SecurityException: user 150\n\tat com.android.Pilha\n"
            return 0, "".join(f"package:{p}\n" for p in self.packages), ""
        if name == "dumpsys":
            return 0, "Current Battery Service state:\n  status: 2\n  level: 81\n", ""
        if name == "df":
            return 0, ("Filesystem 1K-blocks Used Available Use% Mounted on\n"
                       "/dev/fuse 1000 400 600 40% /storage/emulated\n"), ""
        if name == "sha256sum":
            return 0, f"{hashlib.sha256(self.local(rest[0]).read_bytes()).hexdigest()}  {rest[0]}\n", ""
        if name == "mkdir":
            self.local(rest[1]).mkdir(parents=True, exist_ok=True)
        elif name == "rm":
            p = self.local(rest[1])
            shutil.rmtree(p) if p.is_dir() else p.unlink()
        elif name == "mv":
            src, dst = (self.local(p) for p in rest[1:])
            os.replace(src, dst / src.name if dst.is_dir() else dst)
        else:
            raise AssertionError(f"comando inesperado: {args}")
        return 0, "", ""
