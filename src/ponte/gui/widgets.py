"""Componentes visuais reutilizáveis."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import (
    QEasingCurve,
    QPropertyAnimation,
    QSettings,
    QStandardPaths,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ponte import __author__, __url__, __version__
from ponte.core.backup_files import delete_snapshot, list_snapshots, snapshot_size
from ponte.core.convert import heic_supported
from ponte.core.models import DeviceInfo, DeviceStatus
from ponte.core.transfer import ConflictPolicy, TransferProgress, VerifyMode, format_eta, format_size
from ponte.gui.theme import MUTED, device_icon, hero_phone, line_icon


# ---------------------------------------------------------------------------
# Configurações
# ---------------------------------------------------------------------------
def _default_download_dir() -> str:
    pics = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.PicturesLocation)
    return str(Path(pics or Path.home()) / "Ponte")


def _default_backup_dir() -> str:
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    return str(Path(base or Path.home() / ".ponte") / "Copias do app Arquivos")


def settings_store() -> QSettings:
    """Onde as preferências ficam. PONTE_SETTINGS_INI permite isolar (usado pelos testes)."""
    ini = os.environ.get("PONTE_SETTINGS_INI")
    if ini:
        return QSettings(ini, QSettings.Format.IniFormat)
    return QSettings("Ponte", "Ponte")


@dataclass
class AppSettings:
    download_dir: str
    conflict: ConflictPolicy
    verify: VerifyMode
    thumbnails: bool
    ask_folder: bool
    view_mode: str  # "grid" | "list"
    import_dir: str
    import_dir_android: str
    by_date: bool
    convert_heic: bool
    sort_index: int
    group_mode: str
    backup_dir: str
    keep_backup: bool

    @classmethod
    def load(cls) -> AppSettings:
        s = settings_store()

        def enum(key: str, kind, default):
            try:
                return kind(s.value(key, default.value))
            except ValueError:
                return default

        try:
            sort_index = int(s.value("sort_index", 0) or 0)
        except (TypeError, ValueError):  # valor corrompido no registro não pode impedir o app de abrir
            sort_index = 0

        return cls(
            download_dir=str(s.value("download_dir", _default_download_dir())),
            conflict=enum("conflict", ConflictPolicy, ConflictPolicy.SKIP_IDENTICAL),
            verify=enum("verify", VerifyMode, VerifyMode.SIZE),
            thumbnails=str(s.value("thumbnails", "true")).lower() == "true",
            ask_folder=str(s.value("ask_folder", "true")).lower() == "true",
            view_mode=str(s.value("view_mode", "grid")),
            import_dir=str(s.value("import_dir", str(Path(_default_download_dir()) / "Fotos do iPhone"))),
            import_dir_android=str(s.value("import_dir_android",
                                           str(Path(_default_download_dir()) / "Fotos do Android"))),
            by_date=str(s.value("by_date", "true")).lower() == "true",
            convert_heic=str(s.value("convert_heic", "false")).lower() == "true",
            sort_index=sort_index,
            group_mode=str(s.value("group_mode", "none")),
            backup_dir=str(s.value("backup_dir", _default_backup_dir())),
            keep_backup=str(s.value("keep_backup", "true")).lower() == "true",
        )

    def save(self) -> None:
        s = settings_store()
        s.setValue("download_dir", self.download_dir)
        s.setValue("conflict", self.conflict.value)
        s.setValue("verify", self.verify.value)
        s.setValue("thumbnails", "true" if self.thumbnails else "false")
        s.setValue("ask_folder", "true" if self.ask_folder else "false")
        s.setValue("view_mode", self.view_mode)
        s.setValue("import_dir", self.import_dir)
        s.setValue("import_dir_android", self.import_dir_android)
        s.setValue("by_date", "true" if self.by_date else "false")
        s.setValue("convert_heic", "true" if self.convert_heic else "false")
        s.setValue("sort_index", self.sort_index)
        s.setValue("group_mode", self.group_mode)
        s.setValue("backup_dir", self.backup_dir)
        s.setValue("keep_backup", "true" if self.keep_backup else "false")


CONFLICT_LABELS = {
    ConflictPolicy.SKIP_IDENTICAL: "Pular se for igual, senão manter os dois",
    ConflictPolicy.RENAME: "Manter os dois (renomear)",
    ConflictPolicy.OVERWRITE: "Substituir",
    ConflictPolicy.SKIP: "Pular",
}
VERIFY_LABELS = {
    VerifyMode.SIZE: "Rápida (confere o tamanho)",
    VerifyMode.HASH: "Completa (SHA-256, mais lenta)",
    VerifyMode.NONE: "Nenhuma",
}


class SettingsDialog(QDialog):
    def __init__(self, settings: AppSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Preferências")
        self.setMinimumWidth(520)
        self.settings = settings

        self.folder = QLineEdit(settings.download_dir)
        pick = QPushButton("Escolher…")
        pick.clicked.connect(self._pick)
        row = QHBoxLayout()
        row.addWidget(self.folder, 1)
        row.addWidget(pick)

        self.ask = QCheckBox("Perguntar onde salvar a cada download")
        self.ask.setChecked(settings.ask_folder)
        self.conflict = QComboBox()
        for policy, label in CONFLICT_LABELS.items():
            self.conflict.addItem(label, policy)
        self.conflict.setCurrentIndex(list(CONFLICT_LABELS).index(settings.conflict))
        self.conflict.setMinimumWidth(300)
        self.verify = QComboBox()
        for mode, label in VERIFY_LABELS.items():
            self.verify.addItem(label, mode)
        self.verify.setCurrentIndex(list(VERIFY_LABELS).index(settings.verify))
        self.thumbs = QCheckBox("Mostrar miniaturas das fotos")
        self.thumbs.setChecked(settings.thumbnails)
        self.heic = QCheckBox("Converter fotos HEIC para JPG ao baixar")
        self.heic.setChecked(settings.convert_heic)
        if not heic_supported():
            self.heic.setEnabled(False)
            self.heic.setToolTip("Componente pillow-heif não instalado")

        form = QFormLayout()
        form.setVerticalSpacing(12)
        form.setHorizontalSpacing(16)
        form.addRow("Pasta de downloads", row)
        form.addRow("", self.ask)
        form.addRow("Se o arquivo já existir", self.conflict)
        form.addRow("Verificação", self.verify)
        form.addRow("", self.thumbs)
        form.addRow("", self.heic)
        self.keep = QCheckBox("Manter a cópia do app Arquivos no PC (atualizações bem mais rápidas)")
        self.keep.setChecked(settings.keep_backup)
        form.addRow("", self.keep)
        self.wipe = QPushButton("Apagar cópias do app Arquivos deste PC")
        self.wipe.setObjectName("danger")
        self.wipe.clicked.connect(self._wipe_backups)
        form.addRow("", self.wipe)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Salvar")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Cancelar")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(18)
        title = QLabel("Preferências")
        title.setObjectName("emptyTitle")
        lay.addWidget(title)
        lay.addLayout(form)
        lay.addWidget(buttons)

    def _wipe_backups(self) -> None:
        # Só as cópias: a pasta é escolhida pelo usuário e pode ter outros arquivos dele.
        base = Path(self.settings.backup_dir)
        copies = list_snapshots(base)
        if not copies:
            QMessageBox.information(self, "Cópias", "Não há cópias salvas neste PC.")
            return
        answer = QMessageBox.question(self, "Apagar cópias",
                                      f"Apagar {format_size(sum(map(snapshot_size, copies)))} de cópias do app "
                                      f"Arquivos em {base}?\n"
                                      "Nada é apagado do iPhone; a próxima leitura será completa de novo.")
        if answer == QMessageBox.StandardButton.Yes:
            for copy in copies:
                delete_snapshot(base, copy.name)
            QMessageBox.information(self, "Cópias", "Cópias apagadas.")

    def _pick(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Pasta de downloads", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def accept(self) -> None:
        self.settings.download_dir = self.folder.text().strip() or _default_download_dir()
        self.settings.ask_folder = self.ask.isChecked()
        # o Qt pode devolver o enum como texto puro; a conversão aceita os dois
        self.settings.conflict = ConflictPolicy(self.conflict.currentData())
        self.settings.verify = VerifyMode(self.verify.currentData())
        self.settings.thumbnails = self.thumbs.isChecked()
        self.settings.convert_heic = self.heic.isChecked() and self.heic.isEnabled()
        self.settings.keep_backup = self.keep.isChecked()
        self.settings.save()
        super().accept()


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sobre o Ponte")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(28, 24, 28, 20)
        lay.setSpacing(8)
        art = QLabel()
        art.setPixmap(hero_phone(96))
        art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name = QLabel(f"Ponte {__version__}")
        name.setObjectName("emptyTitle")
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        desc = QLabel("Arquivos entre o celular (iPhone, iPad ou Android) e o computador,\npor cabo, sem nuvem e sem compactar.")
        desc.setObjectName("emptyText")
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        credit = QLabel(f"Desenvolvido por {__author__}")
        credit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        link = QPushButton(__url__.replace("https://", ""))
        link.setObjectName("link")
        link.setCursor(Qt.CursorShape.PointingHandCursor)
        link.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(__url__)))
        close = QPushButton("Fechar")
        close.clicked.connect(self.accept)
        for w in (art, name, desc):
            lay.addWidget(w)
        lay.addSpacing(10)
        lay.addWidget(credit)
        lay.addWidget(link, 0, Qt.AlignmentFlag.AlignCenter)
        lay.addSpacing(8)
        lay.addWidget(close, 0, Qt.AlignmentFlag.AlignCenter)


# ---------------------------------------------------------------------------
# Barra lateral
# ---------------------------------------------------------------------------
class DeviceCard(QWidget):
    def __init__(self, info: DeviceInfo, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        icon = QLabel()
        icon.setPixmap(device_icon(info.kind, 30).pixmap(30, 30))
        name = QLabel(info.name)
        name.setObjectName("deviceName")
        if info.trusted:
            sub_text = " · ".join(x for x in (info.os_label, info.connection.value) if x)
        else:
            sub_text = f"Toque em “{'Permitir' if info.platform == 'android' else 'Confiar'}” no aparelho"
        sub = QLabel(sub_text)
        sub.setObjectName("deviceSub")
        texts = QVBoxLayout()
        texts.setSpacing(0)
        texts.addWidget(name)
        texts.addWidget(sub)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 2, 4, 2)
        lay.setSpacing(10)
        lay.addWidget(icon)
        lay.addLayout(texts, 1)


# ---------------------------------------------------------------------------
# Estado vazio
# ---------------------------------------------------------------------------
class EmptyState(QWidget):
    action = Signal()
    secondary = Signal()
    tab = Signal(int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._state: tuple | None = None
        self.art = QLabel()
        self.art.setPixmap(hero_phone(140))
        self.art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = QLabel()
        self.title.setObjectName("emptyTitle")
        self.title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title.setWordWrap(True)
        self.text = QLabel()
        self.text.setObjectName("emptyText")
        self.text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text.setWordWrap(True)
        self.text.setOpenExternalLinks(True)
        self.tabs = QWidget()
        self.tabs_lay = QHBoxLayout(self.tabs)
        self.tabs_lay.setContentsMargins(0, 6, 0, 6)
        self.steps = QWidget()
        self.steps_lay = QVBoxLayout(self.steps)
        self.steps_lay.setContentsMargins(0, 8, 0, 0)
        self.steps_lay.setSpacing(10)
        self.button = QPushButton()
        self.button.setObjectName("primary")
        self.button.clicked.connect(self.action)
        self.button.hide()
        self.button2 = QPushButton()
        self.button2.setIcon(line_icon("wifi", "#0a84ff", 18))
        self.button2.setObjectName("link")
        self.button2.clicked.connect(self.secondary)
        self.button2.hide()

        # Coluna central de largura fixa: o texto quebra linha DENTRO dela e o layout
        # calcula a altura certa. (Na v1.4 o rótulo era centralizado "solto" e o Qt
        # reservava só uma linha — o texto aparecia cortado.)
        column = QWidget()
        column.setMinimumWidth(380)
        column.setMaximumWidth(560)
        col = QVBoxLayout(column)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(8)
        col.addWidget(self.art)
        col.addSpacing(12)
        col.addWidget(self.title)
        col.addWidget(self.tabs, 0, Qt.AlignmentFlag.AlignHCenter)
        col.addWidget(self.text)
        col.addWidget(self.steps, 0, Qt.AlignmentFlag.AlignHCenter)
        col.addSpacing(8)
        col.addWidget(self.button, 0, Qt.AlignmentFlag.AlignHCenter)
        col.addWidget(self.button2, 0, Qt.AlignmentFlag.AlignHCenter)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(column, 4)
        row.addStretch(1)
        lay = QVBoxLayout(self)
        lay.addStretch(1)
        lay.addLayout(row)
        lay.addStretch(2)

    def show_state(self, title: str, text: str = "", steps: list[str] | None = None,
                   button: str | None = None, secondary: str | None = None,
                   tabs: tuple[str, ...] = (), tab: int = 0) -> None:
        state = (title, text, tuple(steps or ()), button, secondary, tabs, tab)
        if state == self._state:
            return  # nada mudou: não reconstrói (era uma das causas do pisca-pisca)
        self._state = state
        self.button2.setVisible(bool(secondary))
        if secondary:
            self.button2.setText(secondary)
        self.title.setText(title)
        self.text.setText(text)
        self.text.setVisible(bool(text))
        while self.tabs_lay.count():
            chip = self.tabs_lay.takeAt(0).widget()
            chip.hide()
            chip.deleteLater()
        for i, label in enumerate(tabs):
            chip = QPushButton(label)
            chip.setObjectName("chip")
            chip.setCheckable(True)
            chip.setChecked(i == tab)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _=False, i=i: self.tab.emit(i))
            self.tabs_lay.addWidget(chip)
        self.tabs.setVisible(bool(tabs))
        while self.steps_lay.count():
            item = self.steps_lay.takeAt(0)
            if item.widget():
                item.widget().hide()  # deleteLater() só age depois: até lá ficaria por cima do novo
                item.widget().deleteLater()
        for i, step in enumerate(steps or [], 1):
            row = QWidget()
            h = QHBoxLayout(row)
            h.setContentsMargins(0, 0, 0, 0)
            h.setSpacing(10)
            num = QLabel(str(i))
            num.setObjectName("stepNum")
            num.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label = QLabel(step)
            label.setObjectName("emptyText")
            h.addWidget(num)
            h.addWidget(label)
            h.addStretch(1)
            self.steps_lay.addWidget(row)
        self.steps.setVisible(bool(steps))
        self.button.setVisible(bool(button))
        if button:
            self.button.setText(button)


# ---------------------------------------------------------------------------
# Trilha de navegação
# ---------------------------------------------------------------------------
class Breadcrumb(QWidget):
    navigate = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._lay = QHBoxLayout(self)
        self._lay.setContentsMargins(0, 0, 0, 0)
        self._lay.setSpacing(0)

    def set_path(self, path: str, root_label: str, root: str = "/") -> None:
        while self._lay.count():
            item = self._lay.takeAt(0)
            if item.widget():
                item.widget().hide()  # deleteLater() só age depois: até lá ficaria por cima do novo
                item.widget().deleteLater()
        if not root_label:
            return
        acc = root.rstrip("/")
        parts = [p for p in path[len(acc):].split("/") if p]
        crumbs = [(root_label, root)]
        for part in parts:
            acc += "/" + part
            crumbs.append((part, acc))
        # caminhos muito longos: mostra o começo, reticências e os últimos níveis
        if len(crumbs) > 5:
            crumbs = [crumbs[0], ("…", crumbs[-4][1]), *crumbs[-3:]]
        for i, (label, target) in enumerate(crumbs):
            last = i == len(crumbs) - 1
            btn = QPushButton(label)
            btn.setObjectName("crumbLast" if last else "crumb")
            btn.setFlat(True)
            btn.setCursor(Qt.CursorShape.ArrowCursor if last else Qt.CursorShape.PointingHandCursor)
            if not last:
                btn.clicked.connect(lambda _=False, t=target: self.navigate.emit(t))
            self._lay.addWidget(btn)
            if not last:
                sep = QLabel("›")
                sep.setObjectName("crumbSep")
                self._lay.addWidget(sep)
        self._lay.addStretch(1)


# ---------------------------------------------------------------------------
# Cartão de transferência
# ---------------------------------------------------------------------------
class TransferCard(QFrame):
    cancel_requested = Signal()
    open_folder = Signal()
    dismissed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("transferCard")
        self.icon = QLabel()
        self.title = QLabel()
        self.title.setObjectName("transferTitle")
        self.sub = QLabel()
        self.sub.setObjectName("transferSub")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.cancel_btn = QPushButton("Cancelar")
        self.cancel_btn.clicked.connect(self.cancel_requested)
        self.open_btn = QPushButton("Abrir pasta")
        self.open_btn.setObjectName("primary")
        self.open_btn.clicked.connect(self.open_folder)
        self.close_btn = QToolButton()
        self.close_btn.setIcon(line_icon("close", MUTED, 16))
        self.close_btn.clicked.connect(self.dismissed)

        texts = QVBoxLayout()
        texts.setSpacing(4)
        texts.addWidget(self.title)
        texts.addWidget(self.bar)
        texts.addWidget(self.sub)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 12, 12)
        lay.setSpacing(14)
        lay.addWidget(self.icon)
        lay.addLayout(texts, 1)
        lay.addWidget(self.cancel_btn)
        lay.addWidget(self.open_btn)
        lay.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignTop)

    def start(self, upload: bool, label: str) -> None:
        self.icon.setPixmap(line_icon("upload" if upload else "download", "#0a84ff", 26).pixmap(26, 26))
        self.title.setText(label)
        self.sub.setText("Preparando…")
        self.bar.setValue(0)
        self.bar.show()
        self.cancel_btn.show()
        self.cancel_btn.setEnabled(True)
        self.open_btn.hide()
        self.close_btn.hide()
        self.show()

    def update_progress(self, verb: str, p: TransferProgress, queued: int) -> None:
        self.bar.setValue(int(p.fraction * 1000))
        current = f" · {p.current}" if p.current else ""
        self.title.setText(f"{verb} {min(p.files_done + 1, p.files_total)} de {p.files_total}{current}")
        extra = f" · +{queued} na fila" if queued else ""
        self.sub.setText(
            f"{format_size(p.bytes_done)} de {format_size(p.bytes_total)} · "
            f"{format_size(p.speed)}/s · restam {format_eta(p.eta)}{extra}"
        )

    def finish(self, title: str, detail: str, can_open: bool) -> None:
        self.bar.setValue(1000)
        self.bar.hide()
        self.title.setText(title)
        self.sub.setText(detail)
        self.cancel_btn.hide()
        self.open_btn.setVisible(can_open)
        self.close_btn.show()


# ---------------------------------------------------------------------------
# Sobreposições
# ---------------------------------------------------------------------------
class DropOverlay(QFrame):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("dropOverlay")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        lay = QVBoxLayout(self)
        icon = QLabel()
        icon.setPixmap(line_icon("upload", "#0a84ff", 44).pixmap(44, 44))
        icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon.setStyleSheet("background: transparent;")
        self.label = QLabel("Solte para enviar ao aparelho")
        self.label.setObjectName("dropLabel")
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addStretch(1)
        lay.addWidget(icon)
        lay.addWidget(self.label)
        lay.addStretch(1)
        self.hide()

    def cover(self) -> None:
        self.setGeometry(self.parentWidget().rect().adjusted(12, 12, -12, -12))
        self.raise_()
        self.show()


class Toast(QLabel):
    """Mensagem curta que aparece e some sozinha."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("toast")
        self.setWordWrap(True)
        self.setMaximumWidth(460)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._effect = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self._effect)
        self._anim = QPropertyAnimation(self._effect, b"opacity", self)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._fade_out)
        self._anim.finished.connect(self._after_anim)
        self.hide()

    def show_message(self, text: str, msecs: int = 3200) -> None:
        was_visible = self.isVisible()
        self.setText(text)
        self.adjustSize()
        parent = self.parentWidget()
        self.move((parent.width() - self.width()) // 2, parent.height() - self.height() - 96)
        self.raise_()
        self.show()
        self._anim.stop()
        self._anim.setDuration(160)
        self._anim.setStartValue(self._effect.opacity() if was_visible else 0.0)
        self._anim.setEndValue(1.0)
        self._anim.start()
        self._timer.start(msecs)

    def _fade_out(self) -> None:
        self._anim.stop()
        self._anim.setDuration(400)
        self._anim.setStartValue(1.0)
        self._anim.setEndValue(0.0)
        self._anim.start()

    def _after_anim(self) -> None:
        if self._effect.opacity() <= 0.01:
            self.hide()


# ---------------------------------------------------------------------------
# Faixa de aviso (não substitui o conteúdo: evita a tela "piscar")
# ---------------------------------------------------------------------------
class Banner(QFrame):
    action = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("banner")
        self.icon = QLabel()
        self.icon.setPixmap(line_icon("info", "#ffd60a", 18).pixmap(18, 18))
        self.text = QLabel()
        self.text.setWordWrap(True)
        self.button = QPushButton()
        self.button.setObjectName("link")
        self.button.clicked.connect(self.action)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(14, 8, 10, 8)
        lay.setSpacing(10)
        lay.addWidget(self.icon)
        lay.addWidget(self.text, 1)
        lay.addWidget(self.button)
        self.hide()

    def show_message(self, text: str, button: str | None = None) -> None:
        if self.isVisible() and self.text.text() == text:
            return
        self.text.setText(text)
        self.button.setVisible(bool(button))
        self.button.setText(button or "")
        self.show()


# ---------------------------------------------------------------------------
# Painel de bateria e armazenamento
# ---------------------------------------------------------------------------
class StatusPanel(QFrame):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("statusPanel")
        self.storage = QLabel()
        self.storage.setObjectName("deviceSub")
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(6)
        self.battery = QLabel()
        self.battery.setObjectName("deviceSub")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(5)
        lay.addWidget(self.storage)
        lay.addWidget(self.bar)
        lay.addWidget(self.battery)
        self.hide()

    def set_status(self, st: DeviceStatus | None) -> None:
        if st is None or (st.total_bytes is None and st.battery is None):
            self.hide()
            return
        if st.total_bytes and st.free_bytes is not None:
            used = st.total_bytes - st.free_bytes
            self.bar.setValue(int(used / st.total_bytes * 1000))
            self.storage.setText(f"{format_size(st.free_bytes)} livres de {format_size(st.total_bytes)}")
            self.storage.show()
            self.bar.show()
        else:
            self.storage.hide()
            self.bar.hide()
        if st.battery is not None:
            plug = " · carregando" if st.charging else ""
            self.battery.setText(f"Bateria {st.battery}%{plug}")
            self.battery.show()
        else:
            self.battery.hide()
        self.show()


# ---------------------------------------------------------------------------
# Importar fotos novas
# ---------------------------------------------------------------------------
class ImportDialog(QDialog):
    def __init__(self, settings: AppSettings, parent: QWidget | None = None, folder_key: str = "import_dir") -> None:
        super().__init__(parent)
        self.setWindowTitle("Importar fotos e vídeos novos")
        self.setMinimumWidth(520)
        self.settings = settings
        title = QLabel("Importar fotos e vídeos novos")
        title.setObjectName("emptyTitle")
        text = QLabel("Copia do rolo da câmera só o que ainda não foi importado para este computador. "
                      "Nada é apagado do aparelho.")
        text.setObjectName("emptyText")
        text.setWordWrap(True)
        self.folder = QLineEdit(getattr(settings, folder_key))
        self.folder_key = folder_key  # iPhone e Android importam para pastas separadas
        pick = QPushButton("Escolher…")
        pick.clicked.connect(self._pick)
        row = QHBoxLayout()
        row.addWidget(self.folder, 1)
        row.addWidget(pick)
        self.by_date = QCheckBox("Organizar em pastas por ano e mês (ex.: 2026 / 12 - Dezembro)")
        self.by_date.setChecked(settings.by_date)
        self.heic = QCheckBox("Converter fotos HEIC para JPG")
        self.heic.setChecked(settings.convert_heic and heic_supported())
        self.heic.setEnabled(heic_supported())
        buttons = QDialogButtonBox()
        go = buttons.addButton("Procurar e importar", QDialogButtonBox.ButtonRole.AcceptRole)
        go.setObjectName("primary")
        buttons.addButton("Cancelar", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(title)
        lay.addWidget(text)
        lay.addSpacing(4)
        lay.addWidget(QLabel("Salvar em"))
        lay.addLayout(row)
        lay.addWidget(self.by_date)
        lay.addWidget(self.heic)
        lay.addSpacing(6)
        lay.addWidget(buttons)

    def _pick(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Importar para", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def accept(self) -> None:
        if self.folder.text().strip():
            setattr(self.settings, self.folder_key, self.folder.text().strip())
        self.settings.by_date = self.by_date.isChecked()
        self.settings.convert_heic = self.heic.isChecked() and self.heic.isEnabled()
        self.settings.save()
        super().accept()


# ---------------------------------------------------------------------------
# "No meu iPhone" (app Arquivos) pelo cabo
# ---------------------------------------------------------------------------
class FilesAppDialog(QDialog):
    def __init__(self, settings: AppSettings, phone_used: int | None, parent: QWidget | None = None,
                 updating: bool = False, everything: bool = False) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cópia do iPhone" if everything else "App Arquivos pelo cabo")
        self.setMinimumWidth(560)
        self.settings = settings
        title = QLabel("Atualizar a cópia do iPhone" if updating else (
            "Ler o app Arquivos e os dados dos apps" if everything else "Ler o app Arquivos"))
        title.setObjectName("emptyTitle")
        text = QLabel(
            "A Apple não libera o app Arquivos por cabo diretamente. O caminho oficial é a "
            "<b>cópia de segurança (backup)</b>: o Ponte pede o backup ao iPhone e "
            + ("guarda tudo no PC: “No meu iPhone” e os dados de cada app (ex.: mídias do WhatsApp). "
               "Senhas (chaveiro) nunca são exibidas." if everything else
               "<b>guarda no PC só os arquivos de “No meu iPhone”</b> (zip, PDF, Downloads…). "
               "O resto passa pelo cabo e é descartado.")
            + "<br><br>• Na primeira vez o iPhone envia tudo, o que pode levar de 10 minutos a 1 hora."
            "<br>• As próximas enviam só o que mudou (bem mais rápido)."
            "<br>• Arquivos que estão só no iCloud Drive não entram no backup — para esses, use o Wi‑Fi."
            "<br>• Mantenha o iPhone conectado e desbloqueado. Se ele pedir o código, digite no iPhone.")
        text.setObjectName("emptyText")
        text.setWordWrap(True)
        self.folder = QLineEdit(settings.backup_dir)
        pick = QPushButton("Escolher…")
        pick.clicked.connect(self._pick)
        row = QHBoxLayout()
        row.addWidget(self.folder, 1)
        row.addWidget(pick)
        self.space = QLabel()
        self.space.setObjectName("deviceSub")
        self.space.setWordWrap(True)
        self._phone_used = phone_used if everything else None  # sem isso, só o app Arquivos ocupa o disco
        self.folder.textChanged.connect(self._update_space)
        self.keep = QCheckBox("Manter a cópia no PC (as próximas atualizações ficam muito mais rápidas)")
        self.keep.setChecked(settings.keep_backup)
        buttons = QDialogButtonBox()
        go = buttons.addButton("Atualizar agora" if updating else "Fazer a cópia agora",
                               QDialogButtonBox.ButtonRole.AcceptRole)
        go.setObjectName("primary")
        buttons.addButton("Cancelar", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        lay.addWidget(title)
        lay.addWidget(text)
        lay.addWidget(QLabel("Guardar a cópia em"))
        lay.addLayout(row)
        lay.addWidget(self.space)
        lay.addWidget(self.keep)
        lay.addWidget(buttons)
        self._update_space()

    def _update_space(self) -> None:
        import shutil

        folder = Path(self.folder.text().strip() or self.settings.backup_dir)
        probe = folder
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        try:
            free = shutil.disk_usage(probe).free
        except OSError:
            self.space.setText("")
            return
        msg = f"Espaço livre nesse disco: {format_size(free)}."
        if self._phone_used:
            msg += f" O iPhone tem cerca de {format_size(self._phone_used)} em uso"
            if free < self._phone_used:
                msg += " — <b style='color:#ff453a'>pode faltar espaço; escolha outro disco</b>."
            else:
                msg += " (a cópia costuma ser menor que isso)."
        self.space.setText(msg)

    def _pick(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Guardar a cópia em", self.folder.text())
        if folder:
            self.folder.setText(folder)

    def accept(self) -> None:
        self.settings.backup_dir = self.folder.text().strip() or self.settings.backup_dir
        self.settings.keep_backup = self.keep.isChecked()
        self.settings.save()
        super().accept()
