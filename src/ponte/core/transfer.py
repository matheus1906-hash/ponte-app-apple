"""Motor de transferência: planejamento, cópia atômica, verificação e progresso.

Garantias:
* **Atômico**: grava num arquivo temporário e só troca pelo nome final quando a
  cópia termina e é verificada. Uma queda no meio nunca deixa arquivo pela metade
  com o nome definitivo.
* **Seguro**: nomes vindos do aparelho são sanitizados e confinados à pasta de
  destino; links simbólicos são ignorados; o temporário local é criado em modo
  exclusivo (`xb`), o que impede seguir um link plantado.
* **Rápido**: leitura do aparelho e gravação em disco acontecem em paralelo
  (pipeline com fila limitada), em blocos de 1 MiB.
* **Verificável**: confere o tamanho sempre e, no modo HASH, relê o destino e
  compara o SHA-256 com o calculado durante a cópia.
"""

from __future__ import annotations

import hashlib
import logging
import os
import queue
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from ponte.core.backend import (
    DEFAULT_CHUNK,
    DeviceDisconnectedError,
    DeviceError,
    DeviceSession,
    LocalFileError,
    OperationCancelled,
    RemoteFileNotFoundError,
)
from ponte.core.models import FileEntry
from ponte.core.paths import (
    UnsafePathError,
    device_join,
    device_parent,
    numbered_name,
    safe_local_join,
    safe_local_name,
    unique_local_path,
)

log = logging.getLogger(__name__)

TEMP_PREFIX = ".ponte-"
TEMP_SUFFIX = ".part"


class Direction(str, Enum):
    DOWNLOAD = "download"
    UPLOAD = "upload"


class ConflictPolicy(str, Enum):
    RENAME = "rename"  # mantém os dois: "foto (1).jpg"
    OVERWRITE = "overwrite"
    SKIP = "skip"
    SKIP_IDENTICAL = "skip_identical"  # pula se tiver o mesmo tamanho, senão renomeia


class VerifyMode(str, Enum):
    NONE = "none"
    SIZE = "size"
    HASH = "hash"


class VerificationError(DeviceError):
    pass


class CancelToken:
    def __init__(self) -> None:
        self._event = threading.Event()

    def cancel(self) -> None:
        self._event.set()

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def check(self) -> None:
        if self._event.is_set():
            raise OperationCancelled("Transferência cancelada.")


@dataclass(frozen=True, slots=True)
class TransferItem:
    direction: Direction
    source: str  # caminho do aparelho (download) ou local (upload)
    dest: str  # caminho local (download) ou do aparelho (upload)
    size: int = 0
    mtime: float | None = None
    is_dir: bool = False

    @property
    def name(self) -> str:
        return self.source.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


@dataclass(slots=True)
class TransferProgress:
    bytes_done: int
    bytes_total: int
    files_done: int
    files_total: int
    current: str
    speed: float  # bytes/s
    eta: float | None  # segundos

    @property
    def fraction(self) -> float:
        if self.bytes_total <= 0:
            return 1.0 if self.files_total == 0 else self.files_done / self.files_total
        return min(1.0, self.bytes_done / self.bytes_total)


@dataclass(slots=True)
class TransferResult:
    copied: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    done_sources: list[str] = field(default_factory=list)  # copiados ou já existentes iguais
    cancelled: bool = False
    bytes_copied: int = 0
    elapsed: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.failed and not self.cancelled


ProgressCallback = Callable[[TransferProgress], None]


# ----------------------------------------------------------------------------
# Pipeline de leitura antecipada
# ----------------------------------------------------------------------------
_END = object()


def prefetch(source: Iterator[bytes], depth: int = 4) -> Iterator[bytes]:
    """Consome `source` numa thread separada, mantendo até `depth` blocos prontos.

    Assim a leitura USB e a gravação em disco se sobrepõem. Exceções do
    produtor são relançadas no consumidor; fechar o consumidor encerra o produtor.
    """
    q: queue.Queue[object] = queue.Queue(maxsize=depth)
    stop = threading.Event()

    def put(item: object) -> bool:
        while not stop.is_set():
            try:
                q.put(item, timeout=0.05)
                return True
            except queue.Full:
                continue
        return False

    def worker() -> None:
        try:
            for chunk in source:
                if not put(chunk):
                    break
        except BaseException as exc:  # noqa: BLE001 - repassado ao consumidor
            put(exc)
            return
        finally:
            close = getattr(source, "close", None)
            if close:
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass
        put(_END)

    thread = threading.Thread(target=worker, name="ponte-prefetch", daemon=True)
    thread.start()
    try:
        while True:
            item = q.get()
            if item is _END:
                return
            if isinstance(item, BaseException):
                raise item
            yield item  # type: ignore[misc]
    finally:
        stop.set()
        while True:  # esvazia para destravar o produtor
            try:
                q.get_nowait()
            except queue.Empty:
                break
        thread.join(timeout=5)


# ----------------------------------------------------------------------------
# Progresso
# ----------------------------------------------------------------------------
class _Reporter:
    def __init__(self, total_bytes: int, total_files: int, callback: ProgressCallback | None,
                 interval: float, clock: Callable[[], float]) -> None:
        self.total_bytes = total_bytes
        self.total_files = total_files
        self.callback = callback
        self.interval = interval
        self.clock = clock
        self.bytes_done = 0
        self.files_done = 0
        self.current = ""
        self._last_emit = -1e9
        self._last_bytes = 0
        self._last_t = clock()
        self.speed = 0.0

    def add(self, n: int) -> None:
        self.bytes_done += n
        self.emit()

    def file_done(self) -> None:
        self.files_done += 1
        self.emit(force=True)

    def emit(self, force: bool = False) -> None:
        if self.callback is None:
            return
        now = self.clock()
        if not force and now - self._last_emit < self.interval:
            return
        dt = now - self._last_t
        if dt >= 0.25:
            inst = (self.bytes_done - self._last_bytes) / dt
            # média móvel exponencial: velocidade estável na tela
            self.speed = inst if self.speed == 0 else 0.3 * inst + 0.7 * self.speed
            self._last_t, self._last_bytes = now, self.bytes_done
        remaining = max(0, self.total_bytes - self.bytes_done)
        eta = remaining / self.speed if self.speed > 0 else None
        self._last_emit = now
        self.callback(TransferProgress(self.bytes_done, self.total_bytes, self.files_done,
                                       self.total_files, self.current, self.speed, eta))


# ----------------------------------------------------------------------------
# Motor
# ----------------------------------------------------------------------------
class TransferEngine:
    def __init__(
        self,
        session: DeviceSession,
        *,
        chunk_size: int = DEFAULT_CHUNK,
        policy: ConflictPolicy = ConflictPolicy.RENAME,
        verify: VerifyMode = VerifyMode.SIZE,
        preserve_mtime: bool = True,
        durable: bool = True,
        progress_interval: float = 0.1,
        prefetch_depth: int = 4,
        clock: Callable[[], float] = time.monotonic,
        postprocess: Callable[[Path], Path] | None = None,
    ) -> None:
        self.session = session
        self.chunk_size = chunk_size
        self.policy = policy
        self.verify = verify
        self.preserve_mtime = preserve_mtime
        self.durable = durable
        self.progress_interval = progress_interval
        self.prefetch_depth = prefetch_depth
        self.clock = clock
        self.postprocess = postprocess  # ex.: converter HEIC→JPG depois do download

    # -- planejamento ---------------------------------------------------------
    def plan_download(self, entries: Iterable[FileEntry], dest_dir: Path,
                      cancel: CancelToken | None = None) -> list[TransferItem]:
        dest_dir = Path(dest_dir)
        items: list[TransferItem] = []

        def walk(entry: FileEntry, rel: tuple[str, ...]) -> None:
            if cancel:
                cancel.check()
            local = safe_local_join(dest_dir, *rel)
            if entry.is_dir:
                items.append(TransferItem(Direction.DOWNLOAD, entry.path, str(local), 0, entry.mtime, True))
                for child in sorted(self.session.listdir(entry.path), key=lambda e: e.name):
                    walk(child, (*rel, child.name))
            else:
                items.append(TransferItem(Direction.DOWNLOAD, entry.path, str(local), entry.size, entry.mtime))

        for entry in entries:
            walk(entry, (entry.name,))
        return items

    def plan_upload(self, local_paths: Iterable[Path], dest_dir: str,
                    cancel: CancelToken | None = None) -> list[TransferItem]:
        items: list[TransferItem] = []

        def walk(path: Path, device_path: str) -> None:
            if cancel:
                cancel.check()
            if path.is_symlink():
                return  # evita ciclos e enviar arquivos fora da seleção
            st = path.stat()
            if path.is_dir():
                items.append(TransferItem(Direction.UPLOAD, str(path), device_path, 0, st.st_mtime, True))
                with os.scandir(path) as it:
                    children = sorted(it, key=lambda e: e.name)
                for child in children:
                    walk(Path(child.path), device_join(device_path, child.name))
            elif path.is_file():
                items.append(TransferItem(Direction.UPLOAD, str(path), device_path, st.st_size, st.st_mtime))

        for p in local_paths:
            p = Path(p)
            walk(p, device_join(dest_dir, p.name))
        return items

    # -- execução -------------------------------------------------------------
    def run(self, items: list[TransferItem], on_progress: ProgressCallback | None = None,
            cancel: CancelToken | None = None) -> TransferResult:
        cancel = cancel or CancelToken()
        files = [i for i in items if not i.is_dir]
        rep = _Reporter(sum(i.size for i in files), len(files), on_progress, self.progress_interval, self.clock)
        result = TransferResult()
        start = self.clock()
        rep.emit(force=True)

        for index, item in enumerate(items):
            if cancel.cancelled:
                result.cancelled = True
                break
            rep.current = item.name
            before = rep.bytes_done
            try:
                if item.is_dir:
                    self._make_dir(item)
                    continue
                final = self._copy(item, rep, cancel)
                if final is not None:
                    result.copied.append(final)
                    result.bytes_copied += item.size
                else:
                    result.skipped.append(item.source)
                result.done_sources.append(item.source)
                rep.bytes_done = before + item.size  # corrige diferenças e conta pulados
                rep.file_done()
            except OperationCancelled:
                result.cancelled = True
                break
            except DeviceDisconnectedError as exc:
                # Sem aparelho não há o que tentar: registra o restante como falha.
                for rest in items[index:]:
                    if not rest.is_dir:
                        result.failed.append((rest.source, str(exc)))
                break
            except (DeviceError, LocalFileError, UnsafePathError, OSError) as exc:
                result.failed.append((item.source, _friendly(exc)))
                if not item.is_dir:
                    rep.bytes_done = before + item.size
                    rep.file_done()

        result.elapsed = self.clock() - start
        rep.current = ""
        rep.emit(force=True)
        return result

    # -- diretórios -----------------------------------------------------------
    def _make_dir(self, item: TransferItem) -> None:
        if item.direction is Direction.DOWNLOAD:
            try:
                Path(item.dest).mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise LocalFileError(f"Não foi possível criar a pasta {item.dest}: {exc}") from exc
        else:
            self.session.mkdir(item.dest)

    # -- arquivos -------------------------------------------------------------
    def _copy(self, item: TransferItem, rep: _Reporter, cancel: CancelToken) -> str | None:
        """Copia um arquivo; retorna o destino real (após renomear) ou None se pulado."""
        if item.direction is Direction.DOWNLOAD:
            return self._download(item, rep, cancel)
        return self._upload(item, rep, cancel)

    def _resolve_local(self, dest: Path, size: int) -> Path | None:
        if not dest.exists():
            return dest
        if self.policy is ConflictPolicy.OVERWRITE:
            if dest.is_dir():
                raise LocalFileError(f"Já existe uma pasta com o nome {dest.name}.")
            return dest
        if self.policy is ConflictPolicy.SKIP:
            return None
        if self.policy is ConflictPolicy.SKIP_IDENTICAL and dest.is_file() and dest.stat().st_size == size:
            return None
        return unique_local_path(dest)

    def _download(self, item: TransferItem, rep: _Reporter, cancel: CancelToken) -> str | None:
        dest = self._resolve_local(Path(item.dest), item.size)
        if dest is None:
            return None
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise LocalFileError(f"Não foi possível criar a pasta de destino: {exc}") from exc
        tmp = dest.with_name(f"{TEMP_PREFIX}{uuid.uuid4().hex[:12]}{TEMP_SUFFIX}")
        hasher = hashlib.sha256() if self.verify is VerifyMode.HASH else None
        written = 0
        try:
            try:
                fh = open(tmp, "xb")  # noqa: SIM115 - fechado no finally abaixo
            except OSError as exc:
                raise LocalFileError(f"Sem permissão para gravar em {dest.parent}: {exc}") from exc
            try:
                stream = self.session.read_chunks(item.source, self.chunk_size)
                if self.prefetch_depth > 0:
                    stream = prefetch(stream, self.prefetch_depth)
                try:
                    for chunk in stream:
                        cancel.check()
                        try:
                            fh.write(chunk)
                        except OSError as exc:
                            raise LocalFileError(f"Erro ao gravar no disco (espaço cheio?): {exc}") from exc
                        if hasher:
                            hasher.update(chunk)
                        written += len(chunk)
                        rep.add(len(chunk))
                finally:
                    close = getattr(stream, "close", None)
                    if close:
                        close()
                fh.flush()
                if self.durable:
                    os.fsync(fh.fileno())
            finally:
                fh.close()

            if self.verify is not VerifyMode.NONE and written != item.size:
                raise VerificationError(
                    f"Tamanho divergente em {item.name}: esperado {item.size}, recebido {written}."
                )
            if hasher:
                # O Android calcula o hash no próprio aparelho, o que pega também um erro no caminho até aqui.
                # O iPhone não oferece isso: nele, a conferência cobre só a gravação no disco.
                remote_hash = getattr(self.session, "sha256", None)
                expected = {hasher.hexdigest(), remote_hash(item.source) if remote_hash else hasher.hexdigest()}
                if expected != {_hash_local(tmp, self.chunk_size)}:
                    raise VerificationError(f"Falha na verificação SHA-256 de {item.name}.")
            os.replace(tmp, dest)
        except BaseException:
            _silent_unlink(tmp)
            raise
        if self.preserve_mtime and item.mtime:
            try:
                os.utime(dest, (item.mtime, item.mtime))
            except OSError:
                pass
        if self.postprocess is not None:
            try:
                dest = self.postprocess(dest)
            except Exception as exc:  # noqa: BLE001 - o arquivo original já está salvo
                log.warning("Pós-processamento falhou em %s: %s", dest, exc)
        return str(dest)

    def _resolve_remote(self, dest: str, size: int) -> tuple[str | None, bool]:
        """Retorna (destino, precisa_substituir)."""
        try:
            existing = self.session.stat(dest)
        except RemoteFileNotFoundError:
            return dest, False
        if self.policy is ConflictPolicy.OVERWRITE:
            if existing.is_dir:
                raise DeviceError(f"Já existe uma pasta com o nome {existing.name} no aparelho.")
            return dest, True
        if self.policy is ConflictPolicy.SKIP:
            return None, False
        if self.policy is ConflictPolicy.SKIP_IDENTICAL and not existing.is_dir and existing.size == size:
            return None, False
        parent, name = device_parent(dest), dest.rsplit("/", 1)[-1]
        for n in range(1, 10_000):
            candidate = device_join(parent, numbered_name(name, n))
            if not self.session.exists(candidate):
                return candidate, False
        raise DeviceError("Não foi possível achar um nome livre no aparelho.")

    def _replace_remote(self, tmp: str, dest: str) -> None:
        """Troca `dest` por `tmp`; o arquivo antigo só é apagado depois que o novo está no lugar."""
        try:
            self.session.rename(tmp, dest)
            return
        except DeviceError:
            pass  # o aparelho não renomeou por cima: tira o antigo do caminho primeiro
        old = f"{dest}.ponte-old-{uuid.uuid4().hex[:6]}"
        self.session.rename(dest, old)
        try:
            self.session.rename(tmp, dest)
        except DeviceError:
            try:
                self.session.rename(old, dest)
            except DeviceError:
                log.error("Não foi possível devolver o nome original: %s ficou salvo como %s", dest, old)
            raise
        try:
            self.session.remove(old)
        except DeviceError as exc:
            log.warning("A cópia antiga ficou no aparelho em %s: %s", old, exc)

    def _upload(self, item: TransferItem, rep: _Reporter, cancel: CancelToken) -> str | None:
        dest, replace = self._resolve_remote(item.dest, item.size)
        if dest is None:
            return None
        tmp = device_join(device_parent(dest), f"{TEMP_PREFIX}{uuid.uuid4().hex[:12]}{TEMP_SUFFIX}")
        hasher = hashlib.sha256() if self.verify is VerifyMode.HASH else None

        def local_chunks() -> Iterator[bytes]:
            try:
                with open(item.source, "rb") as fh:
                    while True:
                        cancel.check()
                        chunk = fh.read(self.chunk_size)
                        if not chunk:
                            return
                        if hasher:
                            hasher.update(chunk)
                        rep.add(len(chunk))
                        yield chunk
            except OSError as exc:
                raise LocalFileError(f"Não foi possível ler {item.source}: {exc}") from exc

        try:
            written = self.session.write_chunks(tmp, local_chunks())
            cancel.check()
            if self.verify is not VerifyMode.NONE:
                remote_size = self.session.stat(tmp).size
                if written != item.size or remote_size != item.size:
                    raise VerificationError(
                        f"Tamanho divergente em {item.name}: esperado {item.size}, no aparelho {remote_size}."
                    )
            if hasher:
                remote = hashlib.sha256()
                for chunk in self.session.read_chunks(tmp, self.chunk_size):
                    cancel.check()
                    remote.update(chunk)
                if remote.hexdigest() != hasher.hexdigest():
                    raise VerificationError(f"Falha na verificação SHA-256 de {item.name}.")
            if replace:
                self._replace_remote(tmp, dest)
            else:
                self.session.rename(tmp, dest)
        except BaseException:
            try:
                self.session.remove(tmp)
            except Exception:  # noqa: BLE001 - pode não existir ou aparelho caiu
                pass
            raise
        return dest


# ----------------------------------------------------------------------------
# Utilidades
# ----------------------------------------------------------------------------
def _hash_local(path: Path, chunk: int) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while data := fh.read(chunk):
            h.update(data)
    return h.hexdigest()


def _silent_unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _friendly(exc: BaseException) -> str:
    if isinstance(exc, PermissionError):
        return "Sem permissão para acessar o arquivo."
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return "Disco cheio."
    return str(exc) or type(exc).__name__


def cleanup_stale_temp(folder: Path, older_than: float = 3600) -> int:
    """Remove temporários `.ponte-*.part` esquecidos por quedas de energia."""
    removed = 0
    now = time.time()
    try:
        for p in Path(folder).glob(f"{TEMP_PREFIX}*{TEMP_SUFFIX}"):
            try:
                if p.is_file() and not p.is_symlink() and now - p.stat().st_mtime > older_than:
                    p.unlink()
                    removed += 1
            except OSError:
                continue
    except OSError:
        pass
    return removed


def format_size(n: float) -> str:
    units = ("B", "KB", "MB", "GB", "TB")
    i = 0
    while n >= 1024 and i < len(units) - 1:
        n /= 1024
        i += 1
    return f"{n:.0f} {units[i]}" if i == 0 else f"{n:.1f} {units[i]}".replace(".", ",")


def format_eta(seconds: float | None) -> str:
    if seconds is None or seconds != seconds or seconds > 86400 * 2:
        return "calculando…"
    s = int(seconds)
    if s < 60:
        return f"{s} s"
    if s < 3600:
        return f"{s // 60} min {s % 60:02d} s"
    return f"{s // 3600} h {(s % 3600) // 60:02d} min"


__all__ = [
    "CancelToken", "ConflictPolicy", "Direction", "TransferEngine", "TransferItem",
    "TransferProgress", "TransferResult", "VerificationError", "VerifyMode",
    "cleanup_stale_temp", "format_eta", "format_size", "prefetch", "safe_local_name",
]
