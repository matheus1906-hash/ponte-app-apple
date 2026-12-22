"""Cliente mínimo do ADB: fala com o servidor local (porta 5037) por socket.

Por que não a biblioteca `adbutils`: ela usa a versão 1 do protocolo de arquivos,
que informa o tamanho em 32 bits. Um vídeo de mais de 4 GB viria com o tamanho
errado e a verificação do motor de transferência o recusaria.

Referência: packages/modules/adb no AOSP (file_sync_protocol.h, shell_protocol.h).
"""

from __future__ import annotations

import atexit
import logging
import os
import re
import select
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

SYNC_MAX = 64 * 1024  # maior bloco que o protocolo aceita
CONNECT_TIMEOUT = 5
IO_TIMEOUT = 60
START_EVERY = 30  # segundos entre tentativas de iniciar o servidor
_STAT2 = struct.Struct("<4sIQQIIIIQqqq")
_DENT2 = struct.Struct("<4sIQQIIIIQqqqI")
_DENT1 = struct.Struct("<4sIIII")


class AdbError(Exception):
    """O servidor ADB ou o aparelho recusou o pedido (a mensagem vem em inglês)."""


class AdbUnavailableError(AdbError):
    """Não há servidor ADB e não foi possível iniciar um."""


@dataclass(frozen=True, slots=True)
class AdbDevice:
    serial: str
    state: str  # "device", "unauthorized", "offline", "no permissions"…
    model: str = ""


@dataclass(frozen=True, slots=True)
class AdbStat:
    name: str
    mode: int
    size: int
    mtime: int
    error: int = 0  # errno do Linux


def find_adb() -> str | None:
    """O adb que o Ponte baixou (packaging/setup_android.ps1), depois o do Android SDK, depois o do PATH."""
    exe = "adb.exe" if sys.platform == "win32" else "adb"
    folders = []
    if os.environ.get("LOCALAPPDATA"):
        folders.append(Path(os.environ["LOCALAPPDATA"]) / "Ponte" / "adb")
    for var in ("ANDROID_HOME", "ANDROID_SDK_ROOT"):
        if os.environ.get(var):
            folders.append(Path(os.environ[var]) / "platform-tools")
    if os.environ.get("LOCALAPPDATA"):
        folders.append(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk" / "platform-tools")
    folders.append(Path.home() / "Android" / "Sdk" / "platform-tools")
    for folder in folders:
        if (folder / exe).is_file():
            return str(folder / exe)
    return shutil.which("adb")


def recv_exact(sock: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise ConnectionResetError("o ADB encerrou a conexão")
        data += part
    return bytes(data)


class AdbClient:
    def __init__(self, port: int | None = None) -> None:
        self.port = port or int(os.environ.get("ANDROID_ADB_SERVER_PORT") or 5037)
        self._lock = threading.Lock()
        self._last_start = 0.0
        self._failure = ""  # por que a última tentativa não deu certo
        self._started = False

    # -- servidor -------------------------------------------------------------
    def ensure_server(self) -> None:
        """Usa o servidor que já estiver rodando (ex.: Android Studio) ou inicia o nosso."""
        with self._lock:
            # No Windows, cada tentativa sem servidor leva 2 s e atrasaria também a busca de iPhones.
            if self._failure and time.monotonic() - self._last_start < START_EVERY:
                raise AdbUnavailableError(self._failure)
            self._failure = ""
            try:
                self._connect().close()
                return
            except OSError:
                pass
            self._last_start = time.monotonic()
            adb = find_adb()
            if adb is None:
                self._failure = "O componente do Android (ADB) não foi encontrado neste computador."
                raise AdbUnavailableError(self._failure)
            log.info("Iniciando o servidor ADB: %s", adb)
            try:
                # Sem pipes: o servidor herdaria a saída e o run() nunca terminaria.
                subprocess.run([adb, "-P", str(self.port), "start-server"], timeout=20, check=True,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                self._connect().close()
            except (OSError, subprocess.SubprocessError) as exc:
                log.warning("O ADB não iniciou: %s", exc)
                self._failure = "O serviço do Android (ADB) não iniciou. O Ponte tenta de novo sozinho."
                raise AdbUnavailableError(self._failure) from exc
            if not self._started:
                self._started = True
                atexit.register(self._stop)

    def _stop(self) -> None:
        """Encerra só o servidor que nós iniciamos: ele prenderia o adb.exe ao atualizar o Ponte."""
        try:
            with self._connect() as sock:
                self._send(sock, "host:kill")
        except (OSError, AdbError):
            pass

    def _connect(self) -> socket.socket:
        sock = socket.create_connection(("127.0.0.1", self.port), CONNECT_TIMEOUT)
        sock.settimeout(IO_TIMEOUT)
        return sock

    @staticmethod
    def _send(sock: socket.socket, service: str) -> None:
        data = service.encode("utf-8")
        sock.sendall(b"%04x" % len(data) + data)
        status = recv_exact(sock, 4)
        if status != b"OKAY":
            size = int(recv_exact(sock, 4), 16)
            raise AdbError(recv_exact(sock, size).decode("utf-8", "replace"))

    def _query(self, service: str) -> str:
        with self._connect() as sock:
            self._send(sock, service)
            return recv_exact(sock, int(recv_exact(sock, 4), 16)).decode("utf-8", "replace")

    # -- aparelhos ------------------------------------------------------------
    def devices(self) -> list[AdbDevice]:
        found = []
        for line in self._query("host:devices-l").splitlines():
            m = re.match(r"(\S+)\s+(no permissions|\S+)(.*)", line)
            if m:
                model = re.search(r"\bmodel:(\S+)", m[3])
                found.append(AdbDevice(m[1], m[2], model[1].replace("_", " ") if model else ""))
        return found

    def features(self, serial: str) -> set[str]:
        return set(self._query(f"host-serial:{serial}:features").split(","))

    def open(self, serial: str, service: str) -> socket.socket:
        """Abre um serviço no aparelho; quem chama fecha o socket."""
        sock = self._connect()
        try:
            self._send(sock, f"host:transport:{serial}")
            self._send(sock, service)
        except BaseException:
            sock.close()
            raise
        return sock

    def shell(self, serial: str, command: str) -> tuple[int, str, str]:
        """(código de saída, saída, erros). Quem monta `command` escapa os nomes com shlex.quote."""
        out = {1: bytearray(), 2: bytearray()}
        with self.open(serial, f"shell,v2,raw:{command}") as sock:
            while True:
                kind, size = struct.unpack("<BI", recv_exact(sock, 5))
                data = recv_exact(sock, size)
                if kind == 3:
                    return data[0], out[1].decode("utf-8", "replace"), out[2].decode("utf-8", "replace")
                if kind in out:
                    out[kind] += data


class AdbSync:
    """Uma conexão no modo de arquivos. Atende um pedido por vez."""

    def __init__(self, client: AdbClient, serial: str) -> None:
        self.sock = client.open(serial, "sync:")

    def close(self) -> None:
        self.sock.close()

    def __enter__(self) -> AdbSync:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _request(self, kind: bytes, path: str) -> None:
        data = path.encode("utf-8", "surrogateescape")
        self.sock.sendall(kind + struct.pack("<I", len(data)) + data)

    def _fail(self, size: int) -> AdbError:
        return AdbError(recv_exact(self.sock, size).decode("utf-8", "replace"))

    def stat(self, path: str) -> AdbStat:
        """Segue links simbólicos."""
        return next(self.stats([path]))

    def stats(self, paths: list[str]) -> Iterator[AdbStat]:
        """Como stat(), em lotes: esperar cada resposta levaria 5 s numa pasta com 2.000 fotos."""
        for i in range(0, len(paths), 64):
            batch = paths[i:i + 64]
            for path in batch:
                self._request(b"STA2", path)
            for path in batch:
                _, error, _, _, mode, _, _, _, size, _, mtime, _ = _STAT2.unpack(recv_exact(self.sock, _STAT2.size))
                yield AdbStat(path.rsplit("/", 1)[-1], mode, size, mtime, error)

    def listdir(self, path: str, v2: bool) -> list[AdbStat]:
        """Atenção: uma pasta que não existe ou é proibida volta vazia, sem erro.

        Com v2=False (Android 8 a 10), o tamanho vem em 32 bits: confirme com stat().
        """
        self._request(b"LIS2" if v2 else b"LIST", path)
        header = _DENT2 if v2 else _DENT1
        found = []
        while True:
            raw = recv_exact(self.sock, header.size)
            if raw[:4] == b"FAIL":
                raise AdbError("falha ao listar a pasta")
            if raw[:4] == b"DONE":
                return found
            if v2:
                _, error, _, _, mode, _, _, _, size, _, mtime, _, length = header.unpack(raw)
            else:
                (_, mode, size, mtime, length), error = header.unpack(raw), 0
            name = recv_exact(self.sock, length).decode("utf-8", "surrogateescape")
            found.append(AdbStat(name, mode, size, mtime, error))

    def recv(self, path: str) -> Iterator[bytes]:
        """Se o consumidor parar no meio, a conexão não serve mais: feche-a."""
        self._request(b"RECV", path)
        while True:
            kind, size = struct.unpack("<4sI", recv_exact(self.sock, 8))
            if kind == b"DONE":
                return
            if kind == b"FAIL":
                raise self._fail(size)
            if kind != b"DATA" or size > SYNC_MAX:
                raise AdbError(f"resposta inesperada: {kind!r}")
            yield recv_exact(self.sock, size)

    def send(self, path: str, chunks: Iterable[bytes]) -> int:
        """Se `chunks` falhar no meio, feche a conexão: o aparelho apaga o arquivo parcial."""
        self._request(b"SEND", f"{path},{0o100644}")
        written = 0
        for chunk in chunks:
            if select.select([self.sock], [], [], 0)[0]:
                break  # o aparelho já respondeu (ex.: sem espaço): não adianta mandar o resto
            view = memoryview(chunk)
            for i in range(0, len(view), SYNC_MAX):
                part = view[i:i + SYNC_MAX]
                self.sock.sendall(b"DATA" + struct.pack("<I", len(part)))
                self.sock.sendall(part)
            written += len(view)
        else:
            self.sock.sendall(b"DONE" + struct.pack("<I", int(time.time())))
        kind, size = struct.unpack("<4sI", recv_exact(self.sock, 8))
        if kind != b"OKAY":
            raise self._fail(size)
        return written
