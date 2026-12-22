"""Janela "Wi‑Fi": QR code para o iPhone enviar/baixar arquivos pelo Safari."""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QGuiApplication, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ponte.core.transfer import format_size
from ponte.core.wifi_share import ShareServer, lan_addresses
from ponte.gui.theme import TEXT, file_icon, kind_for, line_icon

log = logging.getLogger(__name__)


def qr_pixmap(text: str, size: int = 240) -> QPixmap | None:
    """Desenha o QR code. Retorna None se a biblioteca `qrcode` não estiver instalada."""
    try:
        import qrcode
        from qrcode.constants import ERROR_CORRECT_M
    except ImportError:
        return None
    qr = qrcode.QRCode(border=2, error_correction=ERROR_CORRECT_M)
    qr.add_data(text)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    scale = max(1, size // n)
    img = QImage(n * scale, n * scale, QImage.Format.Format_RGB32)
    img.fill(QColor("white"))
    p = QPainter(img)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("black"))
    for y, row in enumerate(matrix):
        for x, on in enumerate(row):
            if on:
                p.drawRect(x * scale, y * scale, scale, scale)
    p.end()
    return QPixmap.fromImage(img)


class _Bridge(QObject):
    """Leva eventos das threads do servidor para a thread da interface."""

    event = Signal(str, dict)


class WifiDialog(QDialog):
    received = Signal(str)  # caminho do arquivo recebido

    IDLE_MINUTES = 30

    def __init__(self, inbox: Path, parent: QWidget | None = None, bind: str | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Ponte — Wi‑Fi")
        self.setMinimumSize(720, 460)
        self.resize(880, 640)
        self.inbox = Path(inbox)
        self._bridge = _Bridge(self)
        self._bridge.event.connect(self._on_event, Qt.ConnectionType.QueuedConnection)
        self._fixed_bind = bind
        self._ips = lan_addresses()
        self._error: str | None = None
        self.server: ShareServer | None = None
        self._start_server(bind or self._ips[0])
        self._build()
        self._idle = QTimer(self)
        self._idle.setInterval(30_000)
        self._idle.timeout.connect(self._check_idle)
        self._idle.start()

    def _start_server(self, ip: str) -> None:
        """Escuta só no IP da rede escolhida. Ao trocar de rede, mantém o mesmo link secreto."""
        old = self.server
        token = old.token if old else None
        if old is not None:
            old.stop()
        self.server = ShareServer(self.inbox, on_event=lambda k, d: self._bridge.event.emit(k, d),
                                  bind=ip, token=token)
        if old is not None:
            for fid, path in old.shared.items():
                self.server.shared[fid] = path
        try:
            self.server.start()
            self._error = None
        except OSError as exc:
            self._error = str(exc)

    # -- interface ---------------------------------------------------------------
    def _build(self) -> None:
        title = QLabel("Receber e enviar pelo Wi‑Fi")
        title.setObjectName("emptyTitle")
        sub = QLabel("Funciona com qualquer arquivo do iPhone, inclusive do app Arquivos (zip, PDF, iCloud Drive) "
                     "— sem cabo e sem instalar nada no celular. O iPhone e o PC precisam estar na mesma rede.")
        sub.setObjectName("emptyText")
        sub.setWordWrap(True)

        left = QVBoxLayout()
        left.setSpacing(10)
        self.qr = QLabel()
        self.qr.setObjectName("qrBox")
        self.qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr.setFixedSize(236, 236)
        left.addWidget(self.qr, 0, Qt.AlignmentFlag.AlignHCenter)
        steps = QLabel("1. Abra a <b>Câmera</b> do iPhone e aponte para o código<br>"
                       "2. Toque no link amarelo (abre no Safari)<br>"
                       "3. Toque em <b>Escolher arquivos</b> → <b>Escolher arquivo</b>")
        steps.setObjectName("emptyText")
        steps.setWordWrap(True)
        self.steps = steps
        left.addWidget(steps)
        self.ip_combo = QComboBox()
        for ip in ([self._fixed_bind] if self._fixed_bind else self._ips):
            self.ip_combo.addItem(ip)
        self.ip_combo.currentIndexChanged.connect(self._on_ip_changed)
        self.ip_combo.setVisible(self.ip_combo.count() > 1)
        self.ip_combo.setToolTip("Se o iPhone não abrir a página, tente outro endereço")
        left.addWidget(self.ip_combo)
        url_row = QHBoxLayout()
        # Campo somente leitura: o endereço inteiro cabe (rola dentro do campo) e dá para selecionar.
        self.url = QLineEdit()
        self.url.setObjectName("urlLabel")
        self.url.setReadOnly(True)
        copy = QPushButton(line_icon("copy", TEXT, 16), "")
        copy.setToolTip("Copiar endereço")
        copy.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.url.text()))
        url_row.addWidget(self.url, 1)
        url_row.addWidget(copy)
        left.addLayout(url_row)
        self.client_label = QLabel("Nenhum aparelho conectado ainda.")
        self.client_label.setObjectName("deviceSub")
        self.client_label.setWordWrap(True)
        left.addWidget(self.client_label)
        self.release_btn = QPushButton("Liberar para outro aparelho")
        self.release_btn.setToolTip("Por segurança, só o primeiro aparelho que abrir a página pode usá-la")
        self.release_btn.clicked.connect(self._release_client)
        self.release_btn.hide()
        left.addWidget(self.release_btn)
        left.addStretch(1)

        right = QVBoxLayout()
        right.setSpacing(8)
        rec_title = QLabel("RECEBIDOS DO IPHONE")
        rec_title.setObjectName("sectionLabel")
        right.addWidget(rec_title)
        self.progress_label = QLabel("Aguardando arquivos…")
        self.progress_label.setObjectName("deviceSub")
        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.hide()
        right.addWidget(self.progress_label)
        right.addWidget(self.progress)
        self.received_list = QListWidget()
        self.received_list.setIconSize(QSize(28, 28))
        self.received_list.itemDoubleClicked.connect(
            lambda it: QDesktopServices.openUrl(QUrl.fromLocalFile(it.data(Qt.ItemDataRole.UserRole))))
        right.addWidget(self.received_list, 2)
        open_inbox = QPushButton(line_icon("folderopen", TEXT, 16), "Abrir pasta de recebidos")
        open_inbox.clicked.connect(self._open_inbox)
        right.addWidget(open_inbox)

        send_title = QLabel("DO PC PARA O IPHONE")
        send_title.setObjectName("sectionLabel")
        right.addWidget(send_title)
        self.shared_list = QListWidget()
        self.shared_list.setIconSize(QSize(28, 28))
        right.addWidget(self.shared_list, 1)
        add = QPushButton(line_icon("upload", "#ffffff", 16), "Adicionar arquivos…")
        add.setObjectName("primary")
        add.clicked.connect(self._add_shared)
        right.addWidget(add)

        # O conteúdo fica numa área com rolagem: em telas pequenas ou com zoom (125%/150%)
        # a janela pode ficar mais baixa que o conteúdo. Antes, o Qt espremia a coluna e o
        # QR code ficava por cima das instruções; agora aparece uma barra de rolagem.
        left_box = QWidget()
        left_box.setFixedWidth(320)
        left_box.setLayout(left)
        right_box = QWidget()
        right_box.setLayout(right)
        body_widget = QWidget()
        body_widget.setObjectName("scrollBody")
        body = QHBoxLayout(body_widget)
        body.setContentsMargins(0, 0, 8, 0)
        body.setSpacing(24)
        body.addWidget(left_box, 0)
        body.addWidget(right_box, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(body_widget)
        scroll.viewport().setAutoFillBackground(False)
        body_widget.setAutoFillBackground(False)
        self.scroll = scroll

        close = QPushButton("Fechar e desligar")
        close.clicked.connect(self.accept)
        foot = QHBoxLayout()
        self.note = QLabel("O compartilhamento fica ativo só enquanto esta janela estiver aberta.")
        self.note.setObjectName("deviceSub")
        foot.addWidget(self.note, 1)
        foot.addWidget(close)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(12)
        lay.addWidget(title)
        lay.addWidget(sub)
        lay.addWidget(scroll, 1)
        lay.addLayout(foot)
        self._refresh_url()

    def _on_ip_changed(self, _index: int) -> None:
        ip = self.ip_combo.currentText()
        if ip and (self.server is None or self.server._bind != ip):
            self._start_server(ip)
        self._refresh_url()

    def _release_client(self) -> None:
        if self.server:
            self.server.allow_new_client()
        self.client_label.setText("Liberado: o próximo aparelho que abrir o link poderá usar a página.")
        self.release_btn.hide()

    def _check_idle(self) -> None:
        if self.server is None or not self.server.running:
            return
        idle_min = (time.monotonic() - self.server.last_activity) / 60
        if idle_min >= self.IDLE_MINUTES:
            self.server.stop()
            self.qr.clear()
            self.qr.setText("Desligado por segurança\napós 30 min sem uso.\nFeche e abra de novo.")
            self.url.setText("desligado")
            self.note.setText("Compartilhamento desligado por inatividade.")

    def _refresh_url(self) -> None:
        if self._error:
            self.url.setText("indisponível")
            self.qr.setText(f"Não foi possível ligar o Wi‑Fi:\n{self._error}")
            return
        url = self.server.url(self.server._bind)
        self.url.setText(url)
        self.url.setCursorPosition(0)  # mostra o começo (http://192.168…), não o fim
        pm = qr_pixmap(url, 220)
        if pm is None:
            self.qr.setText("Digite no Safari do iPhone\no endereço abaixo")
        else:
            self.qr.setPixmap(pm)
        if sys.platform == "win32":
            self.note.setText("Se o Windows perguntar sobre o Firewall, permita em “Redes privadas”. "
                              "O compartilhamento desliga ao fechar esta janela.")

    # -- eventos do servidor ----------------------------------------------------
    def _on_event(self, kind: str, data: dict) -> None:
        if kind == "receiving":
            total = max(1, int(data["total"]))
            self.progress.show()
            self.progress.setValue(int(data["done"] / total * 1000))
            self.progress_label.setText(f"Recebendo {data['name']} — {format_size(data['done'])} de "
                                        f"{format_size(total)}")
        elif kind == "received":
            self.progress.hide()
            self.progress_label.setText(f"Último: {data['name']} ({format_size(data['size'])})")
            item = QListWidgetItem(file_icon(kind_for(data["name"], False), 40),
                                   f"{data['name']}  ·  {format_size(data['size'])}")
            item.setData(Qt.ItemDataRole.UserRole, data["path"])
            item.setToolTip("Duplo clique para abrir")
            self.received_list.insertItem(0, item)
            self.received.emit(data["path"])
        elif kind == "client":
            self.client_label.setText(f"Conectado: aparelho {data['ip']}. Só ele pode usar esta página.")
            self.release_btn.show()
        elif kind == "blocked":
            self.client_label.setText(f"Bloqueado: outro aparelho ({data['ip']}) tentou abrir a página.")
            self.release_btn.show()
        elif kind == "no_space":
            self.progress.hide()
            self.progress_label.setText(f"Sem espaço no PC para {data['name']} ({format_size(data['size'])}; "
                                        f"livres: {format_size(data['free'])}). Libere espaço ou troque a pasta.")
        elif kind == "failed":
            self.progress.hide()
            self.progress_label.setText(f"Não foi possível receber {data['name']}. Tente enviar de novo.")
        elif kind == "sent":
            self.progress_label.setText(f"O iPhone baixou {data['name']}")

    def _add_shared(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Arquivos para o iPhone baixar", str(Path.home()))
        for f in files:
            try:
                self.server.share(Path(f))
            except OSError:
                continue
            item = QListWidgetItem(file_icon(kind_for(f, False), 40), Path(f).name)
            self.shared_list.addItem(item)

    def _open_inbox(self) -> None:
        self.inbox.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.inbox)))

    def done(self, result: int) -> None:  # fecha por qualquer caminho (X, Esc, botão)
        self._idle.stop()
        if self.server is not None:
            self.server.stop()
        super().done(result)
