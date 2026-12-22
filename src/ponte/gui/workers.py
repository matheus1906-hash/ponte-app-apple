"""Execução em segundo plano sem travar a interface.

Os resultados voltam sempre pela thread da interface: o trabalhador emite um
sinal do próprio `TaskRunner` (que vive na thread principal) com conexão
enfileirada, e só então os callbacks são chamados.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot

log = logging.getLogger(__name__)


class _Job(QRunnable):
    def __init__(self, runner: TaskRunner, task_id: int, fn: Callable[..., Any], with_progress: bool) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._runner = runner
        self._id = task_id
        self._fn = fn
        self._with_progress = with_progress

    def run(self) -> None:  # executa na thread do pool
        runner, tid = self._runner, self._id
        if runner._queued.pop(tid, None) is None:
            return  # cancelada por clear_pending() antes de começar

        def emit(signal, *args) -> None:
            # A janela pode ter sido fechada enquanto a tarefa rodava: o objeto
            # do Qt já não existe e o resultado simplesmente não interessa mais.
            # (Na v1.0 isso gerava "Signal source has been deleted" ao fechar.)
            try:
                signal.emit(*args)
            except RuntimeError:
                pass

        try:
            if self._with_progress:
                result = self._fn(lambda payload: emit(runner.progress_signal, tid, payload))
            else:
                result = self._fn()
        except BaseException as exc:  # noqa: BLE001 - entregue ao callback de erro
            emit(runner.result_signal, tid, False, exc)
        else:
            emit(runner.result_signal, tid, True, result)


class TaskRunner(QObject):
    result_signal = Signal(int, bool, object)
    progress_signal = Signal(int, object)

    def __init__(self, max_threads: int = 2, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(max_threads)
        self._callbacks: dict[int, tuple[Callable | None, Callable | None, Callable | None]] = {}
        # Tarefas que ainda não começaram. dict.pop é atômico: ou a tarefa começa, ou é cancelada.
        self._queued: dict[int, bool] = {}
        self._ids = itertools.count(1)
        self.result_signal.connect(self._on_result, Qt.ConnectionType.QueuedConnection)
        self.progress_signal.connect(self._on_progress, Qt.ConnectionType.QueuedConnection)

    def submit(
        self,
        fn: Callable[..., Any],
        on_done: Callable[[Any], None] | None = None,
        on_error: Callable[[BaseException], None] | None = None,
        on_progress: Callable[[Any], None] | None = None,
        priority: int = 0,
    ) -> int:
        """Executa `fn` no pool. Se `on_progress` for dado, `fn` recebe uma função `report(payload)`."""
        tid = next(self._ids)
        self._callbacks[tid] = (on_done, on_error, on_progress)
        self._queued[tid] = True
        self.pool.start(_Job(self, tid, fn, on_progress is not None), priority)
        return tid

    def forget(self, tid: int) -> None:
        """Ignora o resultado de uma tarefa (ex.: o usuário já navegou para outra pasta)."""
        self._callbacks.pop(tid, None)

    def clear_pending(self) -> None:
        self.pool.clear()
        for tid in list(self._queued):
            if self._queued.pop(tid, None):
                self._callbacks.pop(tid, None)

    def busy(self) -> bool:
        return self.pool.activeThreadCount() > 0

    def wait(self, msecs: int = 3000) -> bool:
        return self.pool.waitForDone(msecs)

    @Slot(int, bool, object)
    def _on_result(self, tid: int, ok: bool, payload: object) -> None:
        on_done, on_error, _ = self._callbacks.pop(tid, (None, None, None))
        try:
            if ok and on_done:
                on_done(payload)
            elif not ok:
                if on_error:
                    on_error(payload)  # type: ignore[arg-type]
                else:
                    log.error("Tarefa %s falhou: %s", tid, payload)
        except Exception:  # noqa: BLE001 - erro num callback não pode derrubar a interface
            log.exception("Erro ao processar resultado da tarefa %s", tid)

    @Slot(int, object)
    def _on_progress(self, tid: int, payload: object) -> None:
        cb = self._callbacks.get(tid)
        if cb and cb[2]:
            try:
                cb[2](payload)
            except Exception:  # noqa: BLE001
                log.exception("Erro no callback de progresso")
