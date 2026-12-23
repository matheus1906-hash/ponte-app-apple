"""Janela principal do Ponte (v1.1).

Correções de estabilidade em relação à v1.0:
* nenhuma tentativa automática acontece "na hora": todas passam por um único
  timer com espera crescente (3 s → 15 s). Na v1.0 um erro disparava nova
  tentativa imediata, que falhava de novo — até ~80 vezes por segundo, fazendo a
  tela piscar e travar;
* a lista de apps é buscada uma vez por conexão (não a cada abertura de pasta);
* aparelho só é dado como desconectado após 2 verificações seguidas sem ele;
* erros com conteúdo já na tela viram uma faixa de aviso, em vez de trocar a tela;
* listagem, verificação de aparelhos, tarefas e miniaturas usam filas separadas:
  uma operação lenta nunca segura as outras.
"""

from __future__ import annotations

import logging
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from datetime import datetime
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QEvent, QItemSelectionModel, QObject, QPoint, QSize, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QCloseEvent, QDesktopServices, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QToolButton,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from ponte import __app_name__, __version__
from ponte.core.adb import find_adb
from ponte.core.backend import (
    BackendUnavailableError,
    DeviceDisconnectedError,
    DeviceError,
    DeviceLockedError,
    DeviceManager,
    DeviceSession,
    NotTrustedError,
    OperationCancelled,
    RemoteFileNotFoundError,
)
from ponte.core.backup_files import (
    BackupFilesSession,
    BackupMissingError,
    BackupPasswordError,
    delete_snapshot,
    has_snapshot,
    is_files_only,
    snapshot_dir,
)
from ponte.core.convert import heic_postprocess, heic_supported
from ponte.core.gallery import GallerySession, build_groups, library_counts
from ponte.core.importer import PhotoImporter
from ponte.core.models import AppInfo, DeviceInfo, DeviceStatus, FileEntry
from ponte.core.paths import UnsafePathError, device_join, device_parent, safe_local_name, validate_name
from ponte.core.transfer import (
    CancelToken,
    ConflictPolicy,
    Direction,
    TransferEngine,
    TransferResult,
    cleanup_stale_temp,
    format_size,
)
from ponte.gui.file_model import ENTRY_ROLE, FileModel, FileProxy
from ponte.gui.places import BACKUP_PLACES, EXPLORER, FILES_APP, GALLERY, GUIDES, Place, places_for
from ponte.gui.theme import ACCENT, DANGER, MUTED, TEXT, device_icon, file_icon, line_icon
from ponte.gui.thumbnails import ThumbnailService
from ponte.gui.widgets import (
    AboutDialog,
    AppSettings,
    Banner,
    Breadcrumb,
    DeviceCard,
    DropOverlay,
    EmptyState,
    FilesAppDialog,
    ImportDialog,
    SettingsDialog,
    StatusPanel,
    Toast,
    TransferCard,
    settings_store,
)
from ponte.gui.workers import TaskRunner

log = logging.getLogger(__name__)

POLL_MS = 2500
INSTALL = {"ios": "Instalar o componente da Apple", "android": "Instalar o componente do Android"}
SERVICES = {"ios": "O serviço da Apple", "android": "O serviço do Android"}
STATUS_MS = 30_000
RETRY_DELAYS_MS = (3000, 5000, 8000, 12000, 15000)
MISSES_BEFORE_GONE = 2
LISTING_CACHE = 300  # pastas lembradas para voltar/avançar instantâneo
_DESC, _ASC = Qt.SortOrder.DescendingOrder, Qt.SortOrder.AscendingOrder
# (rótulo, coluna, ordem) — colunas: 0 nome, 1 tamanho, 2 criado, 3 modificado, 4 tipo
SORTS = (("Data da foto: mais recentes", 2, _DESC), ("Data da foto: mais antigas", 2, _ASC),
         ("Modificação: mais recentes", 3, _DESC), ("Nome (A–Z)", 0, _ASC), ("Nome (Z–A)", 0, _DESC),
         ("Maiores primeiro", 1, _DESC), ("Menores primeiro", 1, _ASC), ("Tipo", 4, _ASC))
GROUPS = (("none", "Sem agrupar"), ("day", "Por dia"), ("month", "Por mês"), ("year", "Por ano"))
CHIPS = (("all", "Tudo"), ("photos", "Fotos"), ("videos", "Vídeos"), ("other", "Outros"))


@dataclass
class TransferJob:
    direction: Direction
    session: DeviceSession | None
    dest: str
    entries: list[FileEntry] = field(default_factory=list)
    local_paths: list[Path] = field(default_factory=list)
    policy: ConflictPolicy | None = None
    open_after: bool = False
    importer: PhotoImporter | None = None
    postprocess: Callable[[Path], Path] | None = None
    backup_udid: str | None = None  # tarefa de cópia do app Arquivos
    backup_all: bool = False  # guarda a cópia inteira, para o Explorador completo

    @property
    def count_label(self) -> str:
        if self.backup_udid:
            return "cópia do iPhone" if self.backup_all else "cópia do app Arquivos"
        if self.importer:
            return "fotos novas"
        n = len(self.entries) if self.direction is Direction.DOWNLOAD else len(self.local_paths)
        return f"{n} {'item' if n == 1 else 'itens'}"


def _section(text: str) -> QLabel:
    label = QLabel(text.upper())
    label.setObjectName("sectionLabel")
    return label


def _tool(icon: str, tip: str, slot: Callable[[], None] | None = None, checkable: bool = False) -> QToolButton:
    btn = QToolButton()
    btn.setIcon(line_icon(icon))
    btn.setIconSize(QSize(20, 20))
    btn.setToolTip(tip)
    btn.setCheckable(checkable)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if slot:
        btn.clicked.connect(slot)
    return btn


def _close_quietly(session: DeviceSession) -> None:
    """Fecha numa thread à parte: um aparelho que não responde nunca trava a janela."""

    def run() -> None:
        try:
            session.close()
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=run, name="ponte-close", daemon=True).start()


class MainWindow(QMainWindow):
    def __init__(self, manager_factory: Callable[[], DeviceManager], demo: bool = False) -> None:
        super().__init__()
        self.setWindowTitle(__app_name__)
        self.setWindowIcon(device_icon("iPhone", 64, ACCENT))
        self.resize(1200, 780)
        self.setMinimumSize(900, 560)

        self.demo = demo
        self.settings = AppSettings.load()
        self._manager_factory = manager_factory
        self.manager: DeviceManager | None = None

        # Filas independentes: nenhuma operação lenta segura as outras.
        self.poll_runner = TaskRunner(1, self)
        self.list_runner = TaskRunner(1, self)
        self.tasks = TaskRunner(2, self)
        self.transfers = TaskRunner(1, self)
        self.thumbs = ThumbnailService(self)

        self.devices: OrderedDict[str, DeviceInfo] = OrderedDict()
        self._misses: dict[str, int] = {}
        self.current_udid: str | None = None
        self.place = GALLERY
        self._pending_place: Place | None = None
        self.session: DeviceSession | None = None
        self.cwd = "/"
        self.back_stack: list[str] = []
        self.forward_stack: list[str] = []
        self._cache: OrderedDict[tuple[str, str], list[FileEntry]] = OrderedDict()
        self._apps_state: dict[str, str] = {}
        self._open_token = 0
        self._list_gen = 0
        self._shown_key: tuple[str, str] | None = None
        self._poll_busy = False
        self._poll_failures = 0
        self._first_poll_done = False
        self._installing: set[str] = set()  # plataformas com a instalação do componente em andamento
        self._backend_missing = False
        self._guide = "ios"  # aba da tela inicial
        self._missing: dict[str, str] = {}  # {plataforma: por que o componente dela não responde}
        self._missing_polls: dict[str, int] = {}
        self._shown_places: tuple | None = None
        self._status_busy = False
        self._retry_count = 0
        self._retry_action: Callable[[], None] | None = None
        self._closing = False
        self._banner_callback: Callable[[], None] | None = None
        self._backup_passwords: dict[str, str] = {}
        self._library_counts: dict[str, tuple[int, int] | None] = {}
        self._app_names: dict[str, dict[str, str]] = {}
        self._after_backup: Place = FILES_APP
        self._last_status: DeviceStatus | None = None

        self.queue: list[TransferJob] = []
        self.active_job: TransferJob | None = None
        self.active_cancel: CancelToken | None = None
        self._retired: list[DeviceSession] = []
        self._last_folder: str | None = None
        self._dark_titlebar_done = False

        # Timers ANTES da interface: montar a tela já dispara sinais que os usam.
        # (Na v1.2 eles eram criados depois e o programa não abria.)
        self.poll_timer = QTimer(self)
        self.poll_timer.setInterval(POLL_MS)
        self.poll_timer.timeout.connect(self.poll_devices)
        self.retry_timer = QTimer(self)
        self.retry_timer.setSingleShot(True)
        self.retry_timer.timeout.connect(self._run_retry)
        self.status_timer = QTimer(self)
        self.status_timer.setInterval(STATUS_MS)
        self.status_timer.timeout.connect(self.refresh_status)
        self.visible_timer = QTimer(self)
        self.visible_timer.setSingleShot(True)
        self.visible_timer.setInterval(120)
        self.visible_timer.timeout.connect(self._request_visible_thumbs)

        self._build_ui()
        self._build_actions()
        self.thumbs.updated.connect(self.model.refresh_icons)
        self.model.thumb_lookup = self.thumbs.icon
        self.thumbs.enabled = self.settings.thumbnails
        self._set_browser_enabled(False)
        self.empty.show_state("Procurando aparelhos…", "Conecte o celular com o cabo USB.")

        geo = settings_store().value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        self._init_manager()

    # ==================================================================
    # Construção da interface
    # ==================================================================
    def _build_ui(self) -> None:
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_sidebar())
        root.addWidget(self._build_main(), 1)
        self.toast = Toast(central)

    def _build_sidebar(self) -> QWidget:
        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(270)
        lay = QVBoxLayout(side)
        lay.setContentsMargins(14, 18, 14, 14)
        lay.setSpacing(2)

        brand_icon = QLabel()
        brand_icon.setPixmap(device_icon("iPhone", 30, ACCENT).pixmap(30, 30))
        brand = QLabel(__app_name__)
        brand.setObjectName("brand")
        sub = QLabel("Modo demonstração" if self.demo else "iPhone e Android ↔ computador")
        sub.setObjectName("brandSub")
        names = QVBoxLayout()
        names.setSpacing(0)
        names.addWidget(brand)
        names.addWidget(sub)
        head = QHBoxLayout()
        head.setContentsMargins(4, 0, 0, 6)
        head.setSpacing(10)
        head.addWidget(brand_icon)
        head.addLayout(names, 1)
        lay.addLayout(head)

        lay.addWidget(_section("Aparelhos"))
        self.device_list = QListWidget()
        self.device_list.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.device_list.itemClicked.connect(self._on_device_clicked)
        lay.addWidget(self.device_list)
        self.no_device_label = QLabel("Nenhum aparelho conectado")
        self.no_device_label.setStyleSheet(f"color: {MUTED}; padding: 4px 8px;")
        lay.addWidget(self.no_device_label)
        self.status_panel = StatusPanel()
        lay.addWidget(self.status_panel)

        self.places_label = _section("Locais")
        lay.addWidget(self.places_label)
        self.places = QListWidget()
        self.places.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.places.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.places.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.places.setIconSize(QSize(20, 20))
        self.places.itemClicked.connect(self._on_place_clicked)
        lay.addWidget(self.places)

        self.apps_label = _section("Arquivos de apps")
        lay.addWidget(self.apps_label)
        self.apps = QListWidget()
        self.apps.setIconSize(QSize(20, 20))
        self.apps.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.apps.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.apps.itemClicked.connect(self._on_place_clicked)
        lay.addWidget(self.apps, 1)
        self.apps_hint = QLabel()
        self.apps_hint.setWordWrap(True)
        self.apps_hint.setStyleSheet(f"color: {MUTED}; font-size: 8.5pt; padding: 4px 8px;")
        self.apps_hint.linkActivated.connect(lambda _: self._load_apps(self.current_udid, force=True))
        lay.addWidget(self.apps_hint)
        self._device_widgets = (self.places_label, self.places, self.apps_label, self.apps, self.apps_hint)
        for w in self._device_widgets:
            w.hide()
        self.side_spacer = QWidget()
        lay.addWidget(self.side_spacer, 1)

        self.btn_wifi = QPushButton(line_icon("wifi", ACCENT, 18), "  Wi‑Fi (QR code)")
        self.btn_wifi.setToolTip("Receber qualquer arquivo do celular pelo Wi‑Fi, sem cabo")
        self.btn_wifi.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_wifi.clicked.connect(self.open_wifi)
        lay.addSpacing(8)
        lay.addWidget(self.btn_wifi)

        bottom = QHBoxLayout()
        settings_btn = QToolButton()
        settings_btn.setText("Preferências")
        settings_btn.setIcon(line_icon("settings", MUTED, 18))
        settings_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        settings_btn.clicked.connect(self.open_settings)
        about_btn = _tool("info", "Sobre", self.open_about)
        about_btn.setIcon(line_icon("info", MUTED, 18))
        bottom.addWidget(settings_btn)
        bottom.addStretch(1)
        bottom.addWidget(about_btn)
        lay.addLayout(bottom)
        return side

    def _build_main(self) -> QWidget:
        main = QWidget()
        v = QVBoxLayout(main)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        # --- barra superior ---
        top = QFrame()
        top.setObjectName("topbar")
        top.setFixedHeight(58)
        h = QHBoxLayout(top)
        h.setContentsMargins(12, 8, 12, 8)
        h.setSpacing(4)
        self.btn_back = _tool("back", "Voltar (Alt+←)", self.go_back)
        self.btn_forward = _tool("forward", "Avançar (Alt+→)", self.go_forward)
        self.btn_up = _tool("up", "Pasta acima (Alt+↑)", self.go_up)
        for b in (self.btn_back, self.btn_forward, self.btn_up):
            h.addWidget(b)
        h.addSpacing(8)
        self.breadcrumb = Breadcrumb()
        self.breadcrumb.navigate.connect(self.navigate)
        h.addWidget(self.breadcrumb, 1)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Buscar nesta pasta")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(line_icon("search", MUTED, 16), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setFixedWidth(220)
        self.search.textChanged.connect(self._on_search)
        h.addWidget(self.search)
        h.addSpacing(6)
        self.btn_grid = _tool("grid", "Grade", checkable=True)
        self.btn_list = _tool("list", "Lista", checkable=True)
        group = QButtonGroup(self)
        group.setExclusive(True)
        group.addButton(self.btn_grid)
        group.addButton(self.btn_list)
        self.btn_grid.clicked.connect(lambda: self.set_view_mode("grid"))
        self.btn_list.clicked.connect(lambda: self.set_view_mode("list"))
        h.addWidget(self.btn_grid)
        h.addWidget(self.btn_list)
        self.btn_refresh = _tool("refresh", "Atualizar (F5)", lambda: self.refresh(force=True))
        h.addWidget(self.btn_refresh)
        v.addWidget(top)

        # --- filtros e ordenação ---
        filters = QFrame()
        filters.setObjectName("topbar")
        fl = QHBoxLayout(filters)
        fl.setContentsMargins(16, 6, 16, 6)
        fl.setSpacing(6)
        self.chip_group = QButtonGroup(self)
        self.chip_group.setExclusive(True)
        for key, label in CHIPS:
            chip = QPushButton(label)
            chip.setObjectName("chip")
            chip.setCheckable(True)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setProperty("kind", key)
            chip.setChecked(key == "all")
            self.chip_group.addButton(chip)
            fl.addWidget(chip)
        self.chip_group.buttonClicked.connect(self._on_chip)
        fl.addSpacing(10)
        self.group_combo = QComboBox()
        for key, label in GROUPS:
            self.group_combo.addItem(label, key)
        self.group_combo.setToolTip("Agrupar as fotos por data de criação")
        self.group_combo.currentIndexChanged.connect(self._on_group_mode)
        fl.addWidget(self.group_combo)
        self.group_pick = QComboBox()
        self.group_pick.setMinimumWidth(200)
        self.group_pick.setMaxVisibleItems(20)
        self.group_pick.currentIndexChanged.connect(self._on_group_pick)
        self.group_pick.hide()
        fl.addWidget(self.group_pick)
        fl.addStretch(1)
        self.btn_select = QPushButton("Selecionar")
        self.btn_select.setObjectName("chip")
        self.btn_select.setCheckable(True)
        self.btn_select.setToolTip("Modo seleção: cada clique marca ou desmarca um item")
        self.btn_select.toggled.connect(self._on_select_mode)
        fl.addWidget(self.btn_select)
        self.btn_select_all = QPushButton("Selecionar tudo")
        self.btn_select_all.setObjectName("chip")
        self.btn_select_all.clicked.connect(self._toggle_select_all)
        fl.addWidget(self.btn_select_all)
        fl.addSpacing(10)
        sort_label = QLabel("Ordenar:")
        sort_label.setObjectName("deviceSub")
        fl.addWidget(sort_label)
        self.sort_combo = QComboBox()
        for label, _, _ in SORTS:
            self.sort_combo.addItem(label)
        self.sort_combo.currentIndexChanged.connect(self._on_sort)
        fl.addWidget(self.sort_combo)
        self.filters_bar = filters
        v.addWidget(filters)

        # --- faixa de aviso ---
        banner_holder = QWidget()
        bl = QVBoxLayout(banner_holder)
        bl.setContentsMargins(16, 8, 16, 0)
        self.banner = Banner()
        self.banner.action.connect(lambda: (self._banner_callback or self._retry_now)())
        bl.addWidget(self.banner)
        banner_holder.setVisible(True)
        v.addWidget(banner_holder)

        # --- conteúdo ---
        self.content = QStackedWidget()
        self.empty = EmptyState()
        self.empty.action.connect(self._empty_action)
        self.empty.secondary.connect(self.open_wifi)
        self.empty.tab.connect(self._on_guide_tab)
        self.content.addWidget(self.empty)
        self.browser = QWidget()
        b = QVBoxLayout(self.browser)
        b.setContentsMargins(0, 0, 0, 0)
        self.views = QStackedWidget()
        b.addWidget(self.views)
        self.content.addWidget(self.browser)
        v.addWidget(self.content, 1)

        self.model = FileModel(self)
        self.proxy = FileProxy(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setDynamicSortFilter(True)

        self.grid = QListView()
        self.grid.setModel(self.proxy)
        self.grid.setViewMode(QListView.ViewMode.IconMode)
        self.grid.setIconSize(QSize(96, 96))
        self.grid.setGridSize(QSize(136, 146))
        self.grid.setResizeMode(QListView.ResizeMode.Adjust)
        self.grid.setMovement(QListView.Movement.Static)
        self.grid.setUniformItemSizes(True)
        self.grid.setWordWrap(True)
        self.grid.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.grid.setLayoutMode(QListView.LayoutMode.Batched)
        self.grid.setBatchSize(400)
        self.grid.setStyleSheet("QListView { padding: 12px; }")

        self.table = QTreeView()
        self.table.setModel(self.proxy)
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.table.setIconSize(QSize(26, 26))
        self.table.setAllColumnsShowFocus(True)
        header = self.table.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 100), (2, 150), (3, 150), (4, 130)):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            header.resizeSection(col, width)
        header.sortIndicatorChanged.connect(lambda *_: self._schedule_visible())

        self.grid.setSelectionModel(self.table.selectionModel())  # seleção única para as duas vistas
        for view in (self.grid, self.table):
            view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            view.customContextMenuRequested.connect(self._context_menu)
            view.activated.connect(self._on_activated)
            view.setAcceptDrops(True)
            view.viewport().setAcceptDrops(True)
            view.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
            view.viewport().installEventFilter(self)
            view.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
            view.verticalScrollBar().valueChanged.connect(self._schedule_visible)
            self.views.addWidget(view)
        self.table.selectionModel().selectionChanged.connect(self._update_selection_info)

        self.folder_empty = QLabel(self.browser)
        self.folder_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.folder_empty.setStyleSheet(f"color: {MUTED}; font-size: 11pt; background: transparent;")
        self.folder_empty.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.folder_empty.hide()
        self.drop_overlay = DropOverlay(self.browser)

        # --- transferência ---
        holder = QWidget()
        hl = QVBoxLayout(holder)
        hl.setContentsMargins(16, 0, 16, 10)
        self.transfer_card = TransferCard()
        self.transfer_card.cancel_requested.connect(self.cancel_transfer)
        self.transfer_card.open_folder.connect(self._open_last_folder)
        self.transfer_card.dismissed.connect(self.transfer_card.hide)
        self.transfer_card.hide()
        hl.addWidget(self.transfer_card)
        v.addWidget(holder)

        # --- barra de ações ---
        bar = QFrame()
        bar.setObjectName("actionbar")
        bar.setFixedHeight(62)
        a = QHBoxLayout(bar)
        a.setContentsMargins(16, 10, 16, 10)
        a.setSpacing(8)
        self.selection_info = QLabel("")
        self.selection_info.setObjectName("selectionInfo")
        a.addWidget(self.selection_info, 1)
        self.btn_import = QPushButton(line_icon("photos", TEXT, 18), "Importar fotos novas")
        self.btn_import.setToolTip("Copia só o que ainda não foi importado, organizado por ano e mês")
        self.btn_import.clicked.connect(self.import_new_photos)
        self.btn_newfolder = QPushButton(line_icon("newfolder", TEXT, 18), "Nova pasta")
        self.btn_newfolder.clicked.connect(self.new_folder)
        self.btn_delete = QPushButton(line_icon("trash", DANGER, 18), "Excluir")
        self.btn_delete.setObjectName("danger")
        self.btn_delete.clicked.connect(self.delete_selected)
        self.btn_upload = QPushButton(line_icon("upload", TEXT, 18), "Enviar")
        upload_menu = QMenu(self.btn_upload)
        upload_menu.addAction(line_icon("upload", TEXT, 16), "Arquivos…", self.upload_files)
        upload_menu.addAction(line_icon("newfolder", TEXT, 16), "Pasta inteira…", self.upload_folder)
        self.btn_upload.setMenu(upload_menu)
        self.btn_download_all = QPushButton("Baixar tudo")
        self.btn_download_all.setToolTip("Baixa todos os itens mostrados, ignorando a seleção")
        self.btn_download_all.clicked.connect(lambda: self.download_all())
        self.btn_download_all.hide()
        self.btn_download = QPushButton(line_icon("download", "#ffffff", 18), "Baixar tudo")
        self.btn_download.setObjectName("primary")
        self.btn_download.clicked.connect(lambda: self.download_selected())
        for btn in (self.btn_import, self.btn_newfolder, self.btn_delete, self.btn_upload, self.btn_download_all,
                    self.btn_download):
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            a.addWidget(btn)
        v.addWidget(bar)

        self.set_view_mode(self.settings.view_mode, save=False)
        self.sort_combo.setCurrentIndex(min(max(self.settings.sort_index, 0), len(SORTS) - 1))
        self._on_sort(self.sort_combo.currentIndex())
        gi = self.group_combo.findData(self.settings.group_mode)
        self.group_combo.blockSignals(True)
        self.group_combo.setCurrentIndex(max(0, gi))
        self.group_combo.blockSignals(False)
        return main

    def _build_actions(self) -> None:
        def act(keys: list, slot: Callable[[], None]) -> None:
            action = QAction(self)
            action.setShortcuts([QKeySequence(k) for k in keys])
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            action.triggered.connect(slot)
            self.addAction(action)

        act([QKeySequence.StandardKey.Back, "Backspace"], self.go_back)
        act([QKeySequence.StandardKey.Forward], self.go_forward)
        act(["Alt+Up"], self.go_up)
        act([QKeySequence.StandardKey.Refresh, "F5"], lambda: self.refresh(force=True))
        act([QKeySequence.StandardKey.Find], lambda: self.search.setFocus())
        act([QKeySequence.StandardKey.Delete], self.delete_selected)
        act(["Ctrl+Shift+N"], self.new_folder)
        act(["Ctrl+D"], self.download_selected)
        act(["Ctrl+I"], self.import_new_photos)
        act(["F2"], self.rename_selected)

    # ==================================================================
    # Tentativas com espera crescente (única fonte de "tentar de novo")
    # ==================================================================
    def _schedule_retry(self, action: Callable[[], None]) -> None:
        if self._closing:
            return
        delay = RETRY_DELAYS_MS[min(self._retry_count, len(RETRY_DELAYS_MS) - 1)]
        self._retry_count += 1
        self._retry_action = action
        self.retry_timer.start(delay)
        log.debug("Nova tentativa em %s ms (tentativa %s)", delay, self._retry_count)

    def _run_retry(self) -> None:
        action, self._retry_action = self._retry_action, None
        if action is not None:
            action()

    def _banner(self, text: str, button: str | None = None,
                callback: Callable[[], None] | None = None) -> None:
        self._banner_callback = callback
        self.banner.show_message(text, button)

    def _retry_now(self) -> None:
        """Botão "Tentar de novo": executa já, sem esperar o timer."""
        self.retry_timer.stop()
        self._retry_count = 0
        if self.manager is None:
            self.empty.show_state("Procurando aparelhos…")
            self._init_manager()
        elif self._retry_action is not None:
            self._run_retry()
        elif self.current_udid:
            self.open_place(self._pending_place or self.place)
        else:
            self.poll_devices()

    def _clear_retry(self) -> None:
        self.retry_timer.stop()
        self._retry_action = None
        self._retry_count = 0

    # ==================================================================
    # Gerenciador e aparelhos
    # ==================================================================
    def _init_manager(self) -> None:
        self.tasks.submit(self._manager_factory, self._on_manager_ready, self._on_manager_error)

    def _on_manager_ready(self, manager: DeviceManager) -> None:
        self.manager = manager
        self.poll_devices()
        self.poll_timer.start()
        self.status_timer.start()

    def _on_manager_error(self, exc: BaseException) -> None:
        log.warning("Backend indisponível: %s", exc)
        self._backend_missing = True
        self._missing = {"ios": str(exc)}
        self._show_no_devices()

    @staticmethod
    def _setup_script(platform: str) -> Path | None:
        """Script que instala o Apple Devices/iTunes ou o ADB (vem com o instalador do Ponte)."""
        if sys.platform != "win32":
            return None
        here = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[3]
        name = "setup_android.ps1" if platform == "android" else "setup_apple.ps1"
        for candidate in (here / "tools" / name, here / "packaging" / name):
            if candidate.is_file():
                return candidate
        return None

    def _empty_action(self) -> None:
        platform = self._guide
        if self.empty.button.text() == INSTALL[platform]:
            self._installing.add(platform)
            from PySide6.QtCore import QProcess

            script = self._setup_script(platform)
            log.info("Instalando o componente: %s", script)
            QProcess.startDetached("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)])
            self._show_no_devices()
            return
        self._installing.discard(platform)  # não deu certo? o botão de instalar volta
        self._retry_now()
        if self.empty.button.text() == "Tentar novamente" and self.session is None and not self.devices:
            self._show_no_devices()

    def poll_devices(self) -> None:
        if self.manager is None or self._poll_busy or self._closing:
            return
        self._poll_busy = True
        self.poll_runner.submit(self.manager.list_devices, self._on_devices, self._on_poll_error)

    def _on_poll_error(self, exc: BaseException) -> None:
        self._poll_busy = False
        self._poll_failures += 1
        log.info("Verificação de aparelhos falhou (%sª vez seguida): %s", self._poll_failures, exc)
        # Uma falha isolada do serviço da Apple é comum (ele fica ocupado por instantes).
        # Na v1.1 ela já trocava a tela inteira por "falta um componente" — e a tela não
        # voltava sozinha. Agora: só avisa depois de 3 falhas seguidas e nunca derruba
        # uma pasta que já está aberta (mostra uma faixa).
        if not isinstance(exc, BackendUnavailableError) or self._poll_failures < 3:
            return
        if self.session is not None:
            self._banner(f"{SERVICES[self.session.info.platform]} não está respondendo. Tentando de novo…")
        else:
            self._backend_missing = True
            self._missing = getattr(self.manager, "missing", None) or {"ios": str(exc)}
            self._show_no_devices()

    def _on_devices(self, devices: list[DeviceInfo]) -> None:
        self._poll_busy = False
        self._poll_failures = 0
        # Uma plataforma pode falhar sozinha. Vale a mesma tolerância: só conta após 3 buscas seguidas.
        failing = getattr(self.manager, "missing", {})
        self._missing_polls = {p: self._missing_polls.get(p, 0) + 1 for p in failing}
        missing = {p: text for p, text in failing.items() if self._missing_polls[p] >= 3}
        guide_changed, self._missing = missing != self._missing, missing
        if self._backend_missing:
            # O serviço voltou: sai da tela de erro sozinho.
            log.info("Serviço de conexão respondendo de novo")
            self._backend_missing = False
            self.banner.hide()
            if self.session is not None:
                self._set_browser_enabled(True)
                self.content.setCurrentWidget(self.browser)
            elif not devices:
                self._show_no_devices()
            elif self.current_udid in {d.udid for d in devices}:
                self.open_place(self._pending_place or self.place)
            else:
                self.current_udid = None  # deixa _render_devices escolher o aparelho
                self.devices = OrderedDict()
        elif self.session is not None and self.session.info.platform in missing:
            self._banner(f"{SERVICES[self.session.info.platform]} não está respondendo. Tentando de novo…")
        elif self.session is not None and self.banner.isVisible() \
                and self.banner.text.text().startswith(tuple(SERVICES.values())):
            self.banner.hide()
        present = {d.udid: d for d in devices}
        merged: OrderedDict[str, DeviceInfo] = OrderedDict()
        for udid, old in self.devices.items():  # mantém a ordem; tolera uma ausência momentânea
            if udid in present:
                self._misses.pop(udid, None)
                merged[udid] = present[udid]
            else:
                self._misses[udid] = self._misses.get(udid, 0) + 1
                if self._misses[udid] < MISSES_BEFORE_GONE:
                    merged[udid] = old
                else:
                    self._misses.pop(udid, None)
        for udid, d in present.items():
            merged.setdefault(udid, d)
        first = not self._first_poll_done
        self._first_poll_done = True
        # Na primeira verificação sempre desenha — sem aparelho, a v1.4 ficava presa em
        # "Procurando aparelhos…" porque "nenhum" era igual a "nenhum" e nada mudava.
        if first or list(merged.items()) != list(self.devices.items()):
            self._render_devices(merged)
        elif guide_changed and not merged:
            self._show_no_devices()

    def _render_devices(self, devices: OrderedDict[str, DeviceInfo]) -> None:
        old = self.devices
        log.info("Aparelhos: %s", ", ".join(f"{d.name} ({d.model or '?'}, {d.os_label or '?'}, "
                                              f"{'confiado' if d.trusted else 'aguardando confiança'})"
                                              for d in devices.values()) or "nenhum")
        self.devices = devices
        # Ao reconectar, busca de novo: os apps e as fotos podem ter mudado.
        for cache in (self._apps_state, self._library_counts, self._app_names):
            for udid in cache.keys() - devices.keys():
                del cache[udid]
        self.device_list.clear()
        for d in devices.values():
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, d.udid)
            item.setSizeHint(QSize(220, 52))
            self.device_list.addItem(item)
            self.device_list.setItemWidget(item, DeviceCard(d))
            if d.udid == self.current_udid:
                item.setSelected(True)
        self.device_list.setFixedHeight(max(1, len(devices)) * 56 + 4)
        self.device_list.setVisible(bool(devices))
        self.no_device_label.setVisible(not devices)

        for udid in devices.keys() - old.keys():
            if old or self.current_udid:
                self.toast.show_message(f"{devices[udid].name} conectado")

        if self.current_udid and self.current_udid not in devices:
            self._on_current_device_gone()
        if self.current_udid is None and devices:
            first = next(iter(devices.values()))
            self.select_device(first.udid)
        if not devices:
            self._show_no_devices()
        elif self.current_udid and old.get(self.current_udid) and not old[self.current_udid].trusted \
                and devices[self.current_udid].trusted and self.session is None:
            self._retry_now()  # acabou de tocar em "Confiar": abre sem esperar o timer

    def _show_no_devices(self) -> None:
        """Tela inicial: como conectar um iPhone ou um Android, e o que falta no computador para isso."""
        self._set_browser_enabled(False)
        self.content.setCurrentWidget(self.empty)
        self.status_panel.hide()
        self.banner.hide()
        platform = self._guide
        _, text, steps = GUIDES[platform]
        button = None
        problem = self._missing.get(platform)
        if problem and platform == "ios":
            text, button = problem, "Tentar novamente"
            if platform in self._installing:
                text = ("Instalando o componente da Apple. Acompanhe a janela azul que abriu; quando terminar, "
                        "conecte o iPhone: o Ponte reconecta sozinho.")
            elif sys.platform == "win32":
                steps = ["Se ainda não tiver, instale o “Apple Devices” (Microsoft Store)\nou o iTunes",
                         "Se já tiver: abra o Apple Devices uma vez (isso liga o serviço)\nou reinicie o PC",
                         "Conecte o aparelho e desbloqueie a tela"]
                button = INSTALL[platform] if self._setup_script(platform) else button
            else:
                steps = ["Instale o usbmuxd: sudo apt install usbmuxd (ou dnf install usbmuxd)",
                         "Conecte o aparelho e desbloqueie a tela"]
        elif problem:
            text, button = problem, "Tentar novamente"
            if platform in self._installing:
                text = ("Baixando o componente do Android. Quando a janela que abriu fechar, conecte o celular: "
                        "o Ponte reconecta sozinho em até 30 segundos.")
            elif find_adb() is None and self._setup_script(platform):
                button = INSTALL[platform]
                text += (" Ele é baixado do Google (8 MB), nos termos do "
                         f"<a href='https://developer.android.com/studio/terms' style='color:{ACCENT}'>Android SDK</a>.")
            elif find_adb() is None and sys.platform != "win32":
                text += " No Ubuntu: sudo apt install adb. No Fedora ou Arch, o pacote é o android-tools."
        elif platform == "android" and sys.platform == "win32":
            text += (" O celular não aparece? Instale o "
                     f"<a href='https://developer.android.com/studio/run/oem-usb' style='color:{ACCENT}'>"
                     "driver USB do fabricante</a>.")
        self.empty.show_state("Conecte seu celular", text, steps, button, "Sem cabo? Receber arquivos pelo Wi‑Fi",
                              tuple(label for label, _, _ in GUIDES.values()), list(GUIDES).index(platform))
        for w in self._device_widgets:
            w.hide()

    def _on_guide_tab(self, index: int) -> None:
        self._guide = list(GUIDES)[index]
        self._show_no_devices()

    def _on_current_device_gone(self) -> None:
        self.toast.show_message("O aparelho foi desconectado.")
        self.current_udid = None
        self._drop_session()
        self._show_no_devices()

    def _drop_session(self) -> None:
        self._open_token += 1
        self._clear_retry()
        self._release_session(self.session)
        self.session = None
        self.thumbs.reset("", None)
        self._list_gen += 1  # uma listagem ainda em andamento não pode voltar para a tela
        self.model.set_entries([])
        self._shown_key = None

    def _on_device_clicked(self, item: QListWidgetItem) -> None:
        self.select_device(item.data(Qt.ItemDataRole.UserRole))

    def select_device(self, udid: str) -> None:  # abre a Galeria, como o app Fotos
        if udid == self.current_udid and self.session is not None:
            return
        if self.session is not None:
            # Se o outro aparelho não abrir, a tela não pode continuar com os arquivos deste:
            # "Excluir" agiria no aparelho errado.
            self._drop_session()
            self._set_browser_enabled(False)
            self.banner.hide()
        self.current_udid = udid
        self.place = GALLERY
        self._render_places()
        for i in range(self.device_list.count()):
            it = self.device_list.item(i)
            it.setSelected(it.data(Qt.ItemDataRole.UserRole) == udid)
        self.places.setCurrentRow(0)
        self.apps.clearSelection()
        for w in self._device_widgets:
            w.show()
        if self._apps_state.get(udid) != "ok":
            self.apps.clear()
            self.apps_hint.setText("As pastas dos apps aparecem depois de abrir o aparelho.")
        self._clear_retry()
        self.open_place(GALLERY)
        self.refresh_status()

    def _platform(self) -> str:
        info = self.devices.get(self.current_udid or "")
        return info.platform if info else "ios"

    def _render_places(self, cards: tuple[str, ...] = ()) -> None:
        """Locais do aparelho atual; os cartões SD só são conhecidos depois de abrir."""
        places = places_for(self._platform(), cards)
        if places == self._shown_places:
            return
        self._shown_places = places
        self.places.clear()
        for place, icon, tip in places:
            item = QListWidgetItem(file_icon(icon, 40), place.name)
            item.setData(Qt.ItemDataRole.UserRole, place)
            item.setToolTip(tip)
            self.places.addItem(item)
            if place == self.place:
                self.places.setCurrentItem(item)
        self.places.setFixedHeight(len(places) * 42 + 6)

    # ==================================================================
    # Apps com compartilhamento de arquivos (uma busca por conexão)
    # ==================================================================
    def _load_apps(self, udid: str | None, force: bool = False) -> None:
        if self.manager is None or udid is None:
            return
        state = self._apps_state.get(udid)
        if state == "loading" or (state in ("ok", "error") and not force):
            return
        self._apps_state[udid] = "loading"
        self.apps_hint.setText("Procurando apps com arquivos…")
        self.apps_hint.show()
        manager = self.manager

        def done(apps: list[AppInfo]) -> None:
            self._apps_state[udid] = "ok"
            if udid != self.current_udid:
                return
            self.apps.clear()
            for app in apps:
                item = QListWidgetItem(file_icon("folder", 40), app.name)
                item.setData(Qt.ItemDataRole.UserRole, Place("app", app.bundle_id, app.name))
                item.setToolTip(app.bundle_id)
                self.apps.addItem(item)
            if apps:
                self.apps_hint.hide()
            else:
                self.apps_hint.setText(
                    "Nenhum app com pasta própria acessível. Os outros arquivos estão em “Armazenamento interno”."
                    if self._platform() == "android" else
                    "Nenhum app com “Compartilhamento de Arquivos”. Ex.: VLC, Documents, Infuse. "
                    "Para arquivos do app Arquivos, use o botão Wi‑Fi abaixo.")

        def fail(exc: BaseException) -> None:
            self._apps_state[udid] = "error"
            log.info("Apps indisponíveis (%s): %s", getattr(exc, "origin", type(exc).__name__), exc)
            if udid == self.current_udid:
                link = "tente de novo" if isinstance(exc, DeviceLockedError) else "Tentar de novo"
                prefix = "Desbloqueie o aparelho e " if isinstance(exc, DeviceLockedError) else ""
                self.apps_hint.setText(f"Não foi possível listar os apps agora. {prefix}"
                                       f"<a href='retry' style='color:{ACCENT}'>{link}</a>.")
                self.apps_hint.show()

        self.tasks.submit(lambda: manager.list_shared_apps(udid), done, fail)

    # ==================================================================
    # Sessões
    # ==================================================================
    def _on_place_clicked(self, item: QListWidgetItem) -> None:
        place: Place = item.data(Qt.ItemDataRole.UserRole)
        other = self.apps if item.listWidget() is self.places else self.places
        other.clearSelection()
        if place != self.place or self.session is None:
            self._clear_retry()
            self.open_place(place)

    def _place_key(self, udid: str, place: Place) -> str:
        return f"{udid}|{place.kind}|{place.bundle or ''}"

    def _session_factory(self, udid: str, place: Place) -> Callable[[], DeviceSession]:
        manager = self.manager
        if place.kind == "gallery":
            return lambda: GallerySession(manager.open_media(udid))
        if place.kind == "media":
            return lambda: manager.open_media(udid)
        if place.kind == "media_root":
            def open_root() -> DeviceSession:
                session = manager.open_media(udid)
                session.home_path = session.root_path
                return session

            return open_root
        if place.kind == "volume":
            def open_card() -> DeviceSession:
                session = manager.open_media(udid)
                session.root_path = session.home_path = place.bundle
                session.root_label = place.name
                return session

            return open_card
        if place.kind in BACKUP_PLACES:
            info = self.devices.get(udid) or DeviceInfo(udid, "iPhone")
            snap = snapshot_dir(Path(self.settings.backup_dir), udid)
            password = self._backup_passwords.get(udid)
            if place.kind == "files":
                return lambda: BackupFilesSession(info, snap, password)
            cached = self._app_names

            def open_all() -> DeviceSession:
                names = cached.get(udid)
                if names is None:
                    names = cached[udid] = getattr(manager, "app_names", lambda _u: {})(udid)
                return BackupFilesSession(info, snap, password, scope="all", app_names=names)

            return open_all
        return lambda: manager.open_app(udid, place.bundle or "", place.name)

    def open_place(self, place: Place) -> None:
        if self.manager is None or self.current_udid is None or self._closing:
            return
        udid = self.current_udid
        base = Path(self.settings.backup_dir)
        if place.kind in BACKUP_PLACES and (
                not has_snapshot(base, udid) or (place == EXPLORER and is_files_only(base, udid))):
            self._after_backup = place
            self.offer_files_backup()
            return
        self._open_token += 1
        token = self._open_token
        self._pending_place = place
        if self.session is None:
            self.content.setCurrentWidget(self.empty)
            self.empty.show_state("Conectando ao aparelho…", "Isso leva só alguns segundos.")
        self.selection_info.setText("Conectando…")
        factory = self._session_factory(udid, place)
        started = time.monotonic()

        def done(session: DeviceSession) -> None:
            if token != self._open_token or udid != self.current_udid:
                _close_quietly(session)
                return
            log.info("Aberto: %s em %.1f s", place.name, time.monotonic() - started)
            self._clear_retry()
            self._banner_callback = None
            self.banner.hide()
            self._release_session(self.session)
            self.session = session
            self.place = place
            self._render_places(getattr(getattr(session, "media", session), "cards", ()))
            self.thumbs.reset(self._place_key(udid, place), factory)
            self.back_stack.clear()
            self.forward_stack.clear()
            self._set_browser_enabled(True)
            self._apply_capabilities(place, session)
            self.navigate(session.home_path, record=False)
            if place.kind in ("media", "gallery"):
                self._load_apps(udid)
            if place.kind in BACKUP_PLACES:
                self._show_files_banner(session)

        def fail(exc: BaseException) -> None:
            if token != self._open_token or udid != self.current_udid:
                return
            self._handle_open_error(exc, place)

        self.tasks.submit(factory, done, fail)

    def _apply_capabilities(self, place: Place, session: DeviceSession) -> None:
        """Mostra só os botões que fazem sentido no local aberto."""
        read_only = bool(getattr(session, "read_only", False))
        writable = not read_only and place.kind != "gallery"
        self.btn_upload.setVisible(writable or place.kind == "files")  # ver _upload_to_files_app
        self.btn_newfolder.setVisible(writable)
        self.btn_delete.setVisible(not read_only)
        self.btn_import.setVisible(place.kind in ("gallery", "media"))

    def _show_files_banner(self, session: DeviceSession) -> None:
        when = getattr(session, "backup_time", None)
        stamp = datetime.fromtimestamp(when).strftime("%d/%m/%Y às %H:%M") if when else "?"
        count = getattr(session, "file_count", 0)
        self._banner(f"Cópia do iPhone feita em {stamp} · {count} arquivo(s). "
                     "Mudou algo no iPhone? Atualize.", "Atualizar do iPhone",
                     lambda: self._update_backup())

    def _update_backup(self) -> None:
        self._after_backup = self.place if self.place.kind in BACKUP_PLACES else FILES_APP
        self.offer_files_backup(updating=True)

    def _check_icloud_only(self, entries: list[FileEntry]) -> None:
        """Compara o que está no aparelho com o total da Fototeca e explica a diferença."""
        udid, session = self.current_udid, self.session
        if udid is None or session is None:
            return
        # Live Photo = foto + vídeo com o mesmo nome: conta uma vez só, como o app Fotos.
        local = len({e.name.rsplit(".", 1)[0].upper() for e in entries if not e.is_dir})

        def show(counts) -> None:
            self._library_counts[udid] = counts
            if counts is None or udid != self.current_udid or self.place.kind != "gallery":
                return
            total, _videos = counts
            missing = total - local
            log.info("Fototeca: %s itens no total, %s guardados no aparelho", total, local)
            if missing > 3:
                self._banner(f"O app Fotos tem {total} itens, mas só {local} estão guardados neste iPhone. "
                             f"Os outros {missing} estão só no iCloud (“Otimizar Armazenamento”).",
                             "Como trazer todas", self._explain_icloud)

        if udid in self._library_counts:
            show(self._library_counts[udid])
            return
        media = getattr(session, "media", session)
        self.tasks.submit(lambda: library_counts(media), show, lambda exc: None)

    def _explain_icloud(self) -> None:
        QMessageBox.information(
            self, "Fotos que estão só no iCloud",
            "Com “Otimizar Armazenamento” ligado, o iPhone guarda só versões reduzidas das fotos antigas "
            "e os originais ficam no iCloud. Nenhum programa consegue copiar pelo cabo um original que "
            "não está no aparelho.\n\n"
            "Para trazer todas pelo cabo:\n"
            "1. No iPhone: Ajustes › Fotos › marque “Baixar e Manter Originais”.\n"
            "2. Deixe o iPhone no Wi‑Fi e carregando até o Fotos terminar de baixar "
            "(pode levar horas, dependendo da quantidade).\n"
            "3. Volte ao Ponte e clique em Atualizar (F5) na Galeria.\n\n"
            "Precisa de espaço livre no iPhone para os originais. Sem espaço? Baixe pelo site "
            "icloud.com/photos no PC, ou importe aos poucos.")

    def offer_files_backup(self, updating: bool = False) -> None:
        if self.manager is None or self.current_udid is None:
            return
        used = None
        if self._last_status and self._last_status.total_bytes and self._last_status.free_bytes is not None:
            used = self._last_status.total_bytes - self._last_status.free_bytes
        everything = self._after_backup == EXPLORER
        if not FilesAppDialog(self.settings, used, self, updating=updating, everything=everything).exec():
            return
        base = Path(self.settings.backup_dir)
        try:
            base.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Pasta inválida", f"Não foi possível usar {base}:\n{exc}")
            return
        self.enqueue(TransferJob(Direction.DOWNLOAD, None, str(base), backup_udid=self.current_udid,
                                 backup_all=everything))

    def _ask_backup_password(self, udid: str, wrong: bool) -> bool:
        text = ("Senha incorreta. " if wrong else "") + (
            "O backup deste iPhone é criptografado (opção “Criptografar backup local”).\n"
            "Digite a senha do backup para ler os arquivos. Ela é usada só neste PC e não é guardada.")
        pw, ok = QInputDialog.getText(self, "Senha do backup", text, QLineEdit.EchoMode.Password)
        if ok and pw:
            self._backup_passwords[udid] = pw
            return True
        return False

    def _handle_open_error(self, exc: BaseException, place: Place) -> None:
        log.info("Abrir %s falhou (%s): %s", place.name, getattr(exc, "origin", type(exc).__name__), exc)
        self.selection_info.setText("")
        if isinstance(exc, BackupPasswordError) and self.current_udid:
            wrong = self.current_udid in self._backup_passwords
            self._backup_passwords.pop(self.current_udid, None)
            if self._ask_backup_password(self.current_udid, wrong):
                self.open_place(place)
            return
        if isinstance(exc, BackupMissingError):
            self.offer_files_backup()
            return
        if isinstance(exc, BackendUnavailableError):
            self._missing = {self._platform(): str(exc)}
            self._guide = self._platform()
            self._show_no_devices()
            return
        if self.session is not None:
            # Já há conteúdo na tela: avisa numa faixa, sem trocar a tela.
            self._banner(f"{place.name}: {exc}", "Tentar agora")
        else:
            self._set_browser_enabled(False)
            self.content.setCurrentWidget(self.empty)
            android = self._platform() == "android"
            if isinstance(exc, NotTrustedError) and android:
                self.empty.show_state(
                    "Permita a depuração USB",
                    "O celular precisa autorizar este computador. O Ponte abre sozinho assim que você permitir.",
                    ["Desbloqueie a tela do celular", "Marque “Sempre permitir neste computador”", "Toque em “Permitir”",
                     "O aviso não apareceu? Tire o cabo e conecte de novo"], "Tentar agora")
            elif isinstance(exc, NotTrustedError):
                self.empty.show_state(
                    "Confie neste computador",
                    "O aparelho precisa autorizar o acesso. Isso só é pedido na primeira vez.",
                    ["Desbloqueie a tela do aparelho", "Toque em “Confiar” no aviso que aparecer",
                     "Digite o código do aparelho, se ele pedir"], "Tentar agora")
            elif isinstance(exc, DeviceLockedError):
                self.empty.show_state("Desbloqueie o aparelho",
                                      str(exc) if android else
                                      "Por segurança, o iOS só libera os arquivos com a tela desbloqueada.",
                                      None, "Tentar agora")
            else:
                self.empty.show_state("Não foi possível abrir", str(exc), None, "Tentar agora")
        if isinstance(exc, (NotTrustedError, DeviceLockedError, DeviceDisconnectedError)):
            self._schedule_retry(lambda: self.open_place(place))

    def _session_in_use(self, session: DeviceSession) -> bool:
        return (self.active_job is not None and self.active_job.session is session) or any(
            j.session is session for j in self.queue)

    def _release_session(self, session: DeviceSession | None) -> None:
        if session is None:
            return
        if self._session_in_use(session):
            self._retired.append(session)
        else:
            _close_quietly(session)

    def _close_retired(self) -> None:
        keep = []
        for s in self._retired:
            if self._session_in_use(s):
                keep.append(s)
            else:
                _close_quietly(s)
        self._retired = keep

    # ==================================================================
    # Status (bateria e armazenamento)
    # ==================================================================
    def refresh_status(self) -> None:
        if self.manager is None or self.current_udid is None or self._status_busy or self._closing:
            return
        self._status_busy = True
        udid, manager, session = self.current_udid, self.manager, self.session

        def work() -> DeviceStatus:
            st = manager.device_status(udid)
            if st.total_bytes is None and session is not None:
                usage = session.disk_usage()
                if usage:
                    st = DeviceStatus(usage[0], usage[1], st.battery, st.charging)
            return st

        def done(st: DeviceStatus) -> None:
            self._status_busy = False
            if udid == self.current_udid:
                self._last_status = st
                self.status_panel.set_status(st)

        def fail(_exc: BaseException) -> None:
            self._status_busy = False

        self.tasks.submit(work, done, fail)

    # ==================================================================
    # Navegação e listagem
    # ==================================================================
    def navigate(self, path: str, record: bool = True) -> None:
        if self.session is None:
            return
        if record and path != self.cwd:
            self.back_stack.append(self.cwd)
            self.forward_stack.clear()
        self.cwd = path
        if self.search.text():
            self.search.blockSignals(True)
            self.search.clear()
            self.proxy.set_text("")
            self.search.blockSignals(False)
        self.breadcrumb.set_path(path, self.session.root_label, self.session.root_path)
        self._update_nav_buttons()
        self._load_listing(scroll_top=True)

    def _load_listing(self, scroll_top: bool = False) -> None:
        session, path = self.session, self.cwd
        if session is None or self.current_udid is None:
            return
        key = (self._place_key(self.current_udid, self.place), path)
        self._list_gen += 1
        gen = self._list_gen
        self.thumbs.cancel_pending()
        cached = self._cache.get(key)
        # Atualizar a pasta que já está na tela: mantém o conteúdo e troca só no fim (sem piscar).
        same_folder = key == self._shown_key and self.model.rowCount() > 0
        streaming = cached is None and not same_folder
        self._shown_key = key
        if same_folder and cached is None:
            pass  # continua mostrando o que já está na tela até a lista nova chegar
        elif cached is not None:
            self._cache.move_to_end(key)
            if not self.model.same_as(cached):
                self._show_entries(cached, preserve=not scroll_top)
            self.content.setCurrentWidget(self.browser)
            self._after_entries_changed()
        else:
            self.model.set_entries([])
            self.content.setCurrentWidget(self.browser)
            self.selection_info.setText("Carregando…")
            self._update_empty_label(loading=True)
        if scroll_top:
            self.grid.scrollToTop()
            self.table.scrollToTop()

        def work(report: Callable[[list[FileEntry]], None]) -> list[FileEntry]:
            entries: list[FileEntry] = []
            batch: list[FileEntry] = []
            last = time.monotonic()
            for entry in session.iter_listdir(path):
                if gen != self._list_gen:
                    raise OperationCancelled("listagem substituída")
                entries.append(entry)
                if streaming:
                    batch.append(entry)
                    now = time.monotonic()
                    if len(batch) >= 250 or now - last > 0.25:
                        report(batch)
                        batch, last = [], now
            if streaming and batch:
                report(batch)
            return entries

        def progress(batch: list[FileEntry]) -> None:
            if gen == self._list_gen:
                self.model.append_entries(batch)
                self.content.setCurrentWidget(self.browser)
                self._update_empty_label(loading=True)
                self._schedule_visible()

        started = time.monotonic()

        def done(entries: list[FileEntry]) -> None:
            if gen != self._list_gen:
                return
            log.info("Pasta %s: %s itens em %.1f s", path, len(entries), time.monotonic() - started)
            self._cache[key] = entries
            self._cache.move_to_end(key)
            while len(self._cache) > LISTING_CACHE:
                self._cache.popitem(last=False)
            if not self.model.same_as(entries):
                self._show_entries(entries, preserve=True)
            self.content.setCurrentWidget(self.browser)
            if self._retry_action is not None:
                self._clear_retry()
            if self._banner_callback is None:  # some só avisos de erro; a faixa do app Arquivos fica
                self.banner.hide()
            self._after_entries_changed()
            if self.place.kind == "gallery" and session.info.platform == "ios":
                self._check_icloud_only(entries)

        def fail(exc: BaseException) -> None:
            if gen != self._list_gen or isinstance(exc, OperationCancelled):
                return
            self._handle_listing_error(exc, path)

        self.list_runner.clear_pending()
        self.list_runner.submit(work, done, fail, progress)

    def _show_entries(self, entries: list[FileEntry], preserve: bool) -> None:
        """Troca a lista mantendo seleção e posição de rolagem (sem "pulo" na tela)."""
        selected = {e.path for e in self.selected_entries()} if preserve else set()
        view = self.views.currentWidget()
        scroll = view.verticalScrollBar().value() if preserve else 0
        self.model.set_entries(entries)
        if selected:
            sel = self.table.selectionModel()
            flags = QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows
            for row in range(self.proxy.rowCount()):
                idx = self.proxy.index(row, 0)
                if idx.data(ENTRY_ROLE).path in selected:
                    sel.select(idx, flags)
        if preserve:
            view.verticalScrollBar().setValue(scroll)

    def _after_entries_changed(self) -> None:
        if self.group_combo.currentData() not in (None, "none"):
            self._rebuild_groups(keep=True)
        self._update_empty_label()
        self._update_selection_info()
        self._schedule_visible()

    def _handle_listing_error(self, exc: BaseException, path: str) -> None:
        log.info("Listar %s falhou (%s): %s", path, getattr(exc, "origin", type(exc).__name__), exc)
        self.selection_info.setText("")
        self._update_empty_label()
        if isinstance(exc, RemoteFileNotFoundError):
            self.toast.show_message("Essa pasta não existe mais.")
            self._cache.pop((self._place_key(self.current_udid or "", self.place), path), None)
            if self.session is not None and path != self.session.root_path:
                self.navigate(device_parent(path), record=False)
        elif isinstance(exc, DeviceLockedError):
            self._banner("O aparelho está bloqueado. Desbloqueie a tela para continuar.", "Tentar agora")
            self._schedule_retry(self._load_listing)
        elif isinstance(exc, NotTrustedError):
            self._banner(str(exc), "Tentar agora")
            self._schedule_retry(lambda: self.open_place(self.place))
        elif isinstance(exc, DeviceDisconnectedError):
            self._banner("A conexão com o aparelho caiu. Reconectando…", "Tentar agora")
            self.poll_devices()
            self._schedule_retry(lambda: self.open_place(self.place))
        else:
            self.toast.show_message(str(exc))

    def refresh(self, force: bool = False) -> None:
        if self.session is None:
            return
        if force and self.current_udid:
            self._cache.pop((self._place_key(self.current_udid, self.place), self.cwd), None)
        self._load_listing()

    def _invalidate(self, *paths: str) -> None:
        if self.current_udid is None:
            return
        prefix = self._place_key(self.current_udid, self.place)
        for p in paths:
            self._cache.pop((prefix, p), None)

    def go_back(self) -> None:
        if self.back_stack and not self.search.hasFocus():
            self.forward_stack.append(self.cwd)
            self.navigate(self.back_stack.pop(), record=False)

    def go_forward(self) -> None:
        if self.forward_stack:
            self.back_stack.append(self.cwd)
            self.navigate(self.forward_stack.pop(), record=False)

    def go_up(self) -> None:
        if self.session is not None and self.cwd != self.session.root_path:
            self.navigate(device_parent(self.cwd))

    def _update_nav_buttons(self) -> None:
        enabled = self.session is not None
        self.btn_back.setEnabled(enabled and bool(self.back_stack))
        self.btn_forward.setEnabled(enabled and bool(self.forward_stack))
        self.btn_up.setEnabled(enabled and self.cwd != self.session.root_path)

    def _set_browser_enabled(self, enabled: bool) -> None:
        for w in (self.btn_refresh, self.search, self.btn_newfolder, self.btn_delete, self.btn_upload,
                  self.btn_download, self.btn_download_all, self.btn_grid, self.btn_list, self.btn_import,
                  self.sort_combo, self.group_combo, self.group_pick, self.btn_select, self.btn_select_all):
            w.setEnabled(enabled)
        self.filters_bar.setVisible(enabled)
        if not enabled:
            self.breadcrumb.set_path("/", "")
            self.selection_info.setText("")
        self._update_nav_buttons()

    def set_view_mode(self, mode: str, save: bool = True) -> None:
        mode = "list" if mode == "list" else "grid"
        self.views.setCurrentWidget(self.table if mode == "list" else self.grid)
        self.btn_grid.setChecked(mode == "grid")
        self.btn_list.setChecked(mode == "list")
        if save:
            self.settings.view_mode = mode
            self.settings.save()
        self._schedule_visible()

    def _on_search(self, text: str) -> None:
        self.proxy.set_text(text)
        self._after_entries_changed()

    def _on_chip(self, button: QPushButton) -> None:
        self.proxy.set_kind(button.property("kind"))
        self._after_entries_changed()

    def _on_sort(self, index: int) -> None:
        if not 0 <= index < len(SORTS):
            return
        _, col, order = SORTS[index]
        self.table.sortByColumn(col, order)
        if index != self.settings.sort_index:
            self.settings.sort_index = index
            self.settings.save()
        self._schedule_visible()

    def _on_group_mode(self, _index: int) -> None:
        mode = self.group_combo.currentData()
        if mode != self.settings.group_mode:
            self.settings.group_mode = mode
            self.settings.save()
        self._rebuild_groups(keep=False)

    def _rebuild_groups(self, keep: bool = True) -> None:
        """Atualiza a lista de dias/meses/anos (com quantidades) a partir do que está na pasta."""
        mode = self.group_combo.currentData()
        if mode in (None, "none"):
            self.group_pick.hide()
            self.proxy.set_group(None, None)
            self._after_filter_change()
            return
        current = self.group_pick.currentData() if keep else None
        groups = build_groups(self.model.entries(), mode)
        self.group_pick.blockSignals(True)
        self.group_pick.clear()
        total = sum(n for _, _, n in groups)
        self.group_pick.addItem(f"Todos ({total})", None)
        for key, label, n in groups:
            self.group_pick.addItem(f"{label} ({n})", key)
        idx = self.group_pick.findData(current) if current else 0
        self.group_pick.setCurrentIndex(max(0, idx))
        self.group_pick.blockSignals(False)
        self.group_pick.show()
        self.proxy.set_group(mode, self.group_pick.currentData())
        self._after_filter_change()

    def _on_group_pick(self, _index: int) -> None:
        self.proxy.set_group(self.group_combo.currentData(), self.group_pick.currentData())
        self._after_filter_change()

    def _after_filter_change(self) -> None:
        self._update_empty_label()
        self._update_selection_info()
        self._schedule_visible()

    def _update_empty_label(self, loading: bool = False) -> None:
        if self.proxy.rowCount() == 0:
            if loading:
                text = "Carregando…"
            elif self.proxy.filtering:
                text = "Nada encontrado com esse filtro."
            else:
                text = "Pasta vazia\nArraste arquivos para cá para enviar ao aparelho."
            self.folder_empty.setText(text)
            self.folder_empty.setGeometry(self.browser.rect())
            self.folder_empty.raise_()
            self.folder_empty.show()
        else:
            self.folder_empty.hide()

    # ==================================================================
    # Miniaturas: só o que está visível
    # ==================================================================
    def _schedule_visible(self, *_: object) -> None:
        timer = getattr(self, "visible_timer", None)  # defesa extra durante a montagem da tela
        if timer is not None and not self._closing:
            timer.start()

    def _request_visible_thumbs(self) -> None:
        if not self.settings.thumbnails or self.session is None:
            return
        rows = self.proxy.rowCount()
        if rows == 0:
            return
        view = self.views.currentWidget()
        rect = view.viewport().rect()
        first = view.indexAt(rect.topLeft() + QPoint(6, 6))
        last = view.indexAt(rect.bottomRight() - QPoint(6, 6))
        start = first.row() if first.isValid() else 0
        end = last.row() if last.isValid() else min(rows - 1, start + 60)
        end = min(rows - 1, end + 40)  # adianta a próxima tela
        entries = [self.proxy.index(r, 0).data(ENTRY_ROLE) for r in range(start, end + 1)]
        self.thumbs.request(e for e in entries if e is not None)

    # ==================================================================
    # Seleção e itens
    # ==================================================================
    def selected_entries(self) -> list[FileEntry]:
        # Na grade só a coluna 0 fica selecionada; selectedRows() exigia a linha inteira
        # e voltava vazio — por isso a v1.2 só oferecia "Baixar tudo".
        rows: dict[int, FileEntry] = {}
        for idx in self.table.selectionModel().selectedIndexes():
            if idx.row() not in rows:
                entry = self.proxy.index(idx.row(), 0).data(ENTRY_ROLE)
                if entry is not None:
                    rows[idx.row()] = entry
        return [rows[r] for r in sorted(rows)]

    def visible_entries(self) -> list[FileEntry]:
        return [self.proxy.index(r, 0).data(ENTRY_ROLE) for r in range(self.proxy.rowCount())]

    def _update_selection_info(self, *_: object) -> None:
        if self.session is None:
            return
        sel = self.selected_entries()
        total = self.proxy.rowCount()
        if sel:
            size = sum(e.size for e in sel)
            extra = f" · {format_size(size)}" if size else ""
            plural = len(sel) > 1
            self.selection_info.setText(f"{len(sel)} de {total} selecionado{'s' if plural else ''}{extra}")
            self.btn_download.setText(f"Baixar {len(sel)} selecionado{'s' if plural else ''}")
            self.btn_select_all.setText("Limpar seleção")
        else:
            size = sum(e.size for e in self.visible_entries())
            hint = "" if self.btn_select.isChecked() else " · Ctrl+clique ou “Selecionar” para escolher vários"
            self.selection_info.setText(f"{total} {'item' if total == 1 else 'itens'}"
                                        + (f" · {format_size(size)}" if size else "") + (hint if total else ""))
            self.btn_download.setText(f"Baixar tudo ({total})" if total else "Baixar tudo")
            self.btn_select_all.setText("Selecionar tudo")
        self.btn_download_all.setVisible(bool(sel))
        self.btn_download.setEnabled(total > 0)
        self.btn_delete.setEnabled(bool(sel))

    def _on_select_mode(self, on: bool) -> None:
        mode = QAbstractItemView.SelectionMode.MultiSelection if on else QAbstractItemView.SelectionMode.ExtendedSelection
        for view in (self.grid, self.table):
            view.setSelectionMode(mode)
        self._update_selection_info()

    def _toggle_select_all(self) -> None:
        if self.selected_entries():
            self.table.clearSelection()
        else:
            self.table.selectAll()

    def _on_activated(self, index) -> None:
        entry: FileEntry = index.data(ENTRY_ROLE)
        if entry is None:
            return
        if entry.is_dir:
            self.navigate(entry.path)
        else:
            self.open_entry(entry)

    def _context_menu(self, pos) -> None:
        if self.session is None:
            return
        view = self.sender()
        index = view.indexAt(pos)
        if index.isValid() and not view.selectionModel().isSelected(index):
            view.selectionModel().select(index, QItemSelectionModel.SelectionFlag.ClearAndSelect
                                         | QItemSelectionModel.SelectionFlag.Rows)
        sel = self.selected_entries()
        menu = QMenu(self)
        if sel:
            if len(sel) == 1:
                e = sel[0]
                menu.addAction(line_icon("open", TEXT, 16), "Abrir",
                               lambda: self.navigate(e.path) if e.is_dir else self.open_entry(e))
            menu.addAction(line_icon("download", TEXT, 16), f"Baixar {len(sel)} selecionado(s)…",
                           self.download_selected)
            menu.addAction(line_icon("download", TEXT, 16), "Baixar tudo desta visão…", self.download_all)
            if len(sel) == 1:
                menu.addAction(line_icon("rename", TEXT, 16), "Renomear…", self.rename_selected)
            menu.addSeparator()
            menu.addAction(line_icon("trash", DANGER, 16), "Excluir…", self.delete_selected)
        else:
            menu.addAction(line_icon("download", TEXT, 16), "Baixar tudo…", self.download_selected)
            menu.addAction(line_icon("upload", TEXT, 16), "Enviar arquivos…", self.upload_files)
            menu.addAction(line_icon("newfolder", TEXT, 16), "Nova pasta…", self.new_folder)
            menu.addSeparator()
            menu.addAction(line_icon("refresh", TEXT, 16), "Atualizar", lambda: self.refresh(force=True))
        menu.exec(view.viewport().mapToGlobal(pos))

    # ==================================================================
    # Ações
    # ==================================================================
    def _postprocess(self) -> Callable[[Path], Path] | None:
        return heic_postprocess if self.settings.convert_heic and heic_supported() else None

    def download_all(self) -> None:
        self.download_selected(everything=True)

    def download_selected(self, everything: bool = False) -> None:
        if self.session is None:
            return
        entries = (None if everything else self.selected_entries()) or self.visible_entries()
        if not entries:
            return
        dest = self.settings.download_dir
        if self.settings.ask_folder:
            Path(dest).mkdir(parents=True, exist_ok=True)
            chosen = QFileDialog.getExistingDirectory(self, "Salvar em", dest)
            if not chosen:
                return
            dest = chosen
            self.settings.download_dir = chosen
            self.settings.save()
        try:
            Path(dest).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Pasta inválida", f"Não foi possível usar {dest}:\n{exc}")
            return
        self.enqueue(TransferJob(Direction.DOWNLOAD, self.session, dest, entries=entries,
                                 postprocess=self._postprocess()))

    def import_new_photos(self) -> None:
        if self.session is None or self.place.kind not in ("media", "gallery"):
            return
        folder_key = "import_dir_android" if self.session.info.platform == "android" else "import_dir"
        if not ImportDialog(self.settings, self, folder_key).exec():
            return
        dest = Path(getattr(self.settings, folder_key))
        try:
            dest.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            QMessageBox.warning(self, "Pasta inválida", f"Não foi possível usar {dest}:\n{exc}")
            return
        media = getattr(self.session, "media", self.session)  # a galeria embrulha a sessão de mídia
        importer = PhotoImporter(media, dest, by_date=self.settings.by_date)
        self.enqueue(TransferJob(Direction.DOWNLOAD, self.session, str(dest), importer=importer,
                                 policy=ConflictPolicy.SKIP_IDENTICAL, postprocess=self._postprocess()))

    def open_entry(self, entry: FileEntry) -> None:
        if self.session is None:
            return
        cache = Path(tempfile.gettempdir()) / "Ponte" / safe_local_name(self.session.info.udid)
        cache.mkdir(parents=True, exist_ok=True)
        self.enqueue(TransferJob(Direction.DOWNLOAD, self.session, str(cache), entries=[entry],
                                 policy=ConflictPolicy.OVERWRITE, open_after=True))

    def upload_files(self) -> None:
        if self.session is None:
            return
        files, _ = QFileDialog.getOpenFileNames(self, "Enviar para o aparelho", str(Path.home()))
        if files:
            self.upload_paths([Path(f) for f in files])

    def upload_folder(self) -> None:
        if self.session is None:
            return
        folder = QFileDialog.getExistingDirectory(self, "Enviar pasta para o aparelho", str(Path.home()))
        if folder:
            self.upload_paths([Path(folder)])

    def _upload_to_files_app(self, paths: list[Path]) -> None:
        """A Apple não deixa gravar na raiz de "No meu iPhone" pelo cabo, mas a pasta de um app aparece lá."""
        manager, udid = self.manager, self.current_udid
        if manager is None or udid is None or not paths:
            return

        def fail(exc: BaseException) -> None:
            self.toast.show_message(str(exc))

        def choose(apps: list[AppInfo]) -> None:
            if udid != self.current_udid or self._closing:
                return
            apps = [a for a in apps if a.in_files_app]
            if not apps:
                QMessageBox.information(
                    self, "Enviar para o app Arquivos",
                    "Pelo cabo, a Apple só deixa gravar dentro da pasta de um app, e nenhum app deste aparelho "
                    "permite isso.\n\nInstale um app compatível (ex.: VLC ou Documents) e tente de novo, "
                    "ou envie pelo Wi‑Fi.")
                return
            names = [a.name for a in apps]
            name, ok = QInputDialog.getItem(
                self, "Enviar para o app Arquivos",
                "Pelo cabo, a Apple só deixa gravar dentro da pasta de um app.\n"
                "No iPhone, ela aparece em Arquivos › No meu iPhone.\n\nSalvar na pasta de:", names, 0, False)
            if ok:
                app = apps[names.index(name)]
                self.tasks.submit(lambda: manager.open_app(udid, app.bundle_id, app.name), send, fail)

        def send(session: DeviceSession) -> None:
            if self._closing:
                _close_quietly(session)
                return
            self.enqueue(TransferJob(Direction.UPLOAD, session, session.home_path, local_paths=paths))
            self._retired.append(session)  # fecha sozinha quando o envio terminar
            self.toast.show_message(f"No iPhone: Arquivos › No meu iPhone › {session.root_label}", 8000)

        self.tasks.submit(lambda: manager.list_shared_apps(udid), choose, fail)

    def upload_paths(self, paths: list[Path]) -> None:
        if self.session is not None and self.place.kind == "files":
            self._upload_to_files_app([p for p in paths if p.exists() and not p.is_symlink()])
            return
        if self.session is not None and (getattr(self.session, "read_only", False) or self.place.kind == "gallery"):
            self.toast.show_message("Aqui não dá para enviar arquivos. Abra “Pastas da câmera” "
                                    "ou outro local da barra lateral.")
            return
        paths = [p for p in paths if p.exists() and not p.is_symlink()]
        if paths and self.session is not None:
            self.enqueue(TransferJob(Direction.UPLOAD, self.session, self.cwd, local_paths=paths))

    def _ask_name(self, title: str, label: str, initial: str) -> str | None:
        name, ok = QInputDialog.getText(self, title, label, QLineEdit.EchoMode.Normal, initial)
        name = name.strip()
        if not ok or not name:
            return None
        try:
            return validate_name(name)
        except UnsafePathError:
            QMessageBox.warning(self, "Nome inválido", "Use um nome sem “/” e diferente de “.” ou “..”.")
            return None

    def new_folder(self) -> None:
        if self.session is None:
            return
        name = self._ask_name("Nova pasta", "Nome da pasta:", "Nova pasta")
        if name is None:
            return
        path, session, cwd = device_join(self.cwd, name), self.session, self.cwd

        def work() -> None:
            if session.exists(path):
                raise DeviceError("Já existe um item com esse nome.")
            session.mkdir(path)

        def done(_: object) -> None:
            self._invalidate(cwd)
            self.refresh()

        self.tasks.submit(work, done, lambda exc: self.toast.show_message(str(exc)))

    def rename_selected(self) -> None:
        sel = self.selected_entries()
        if self.session is None or len(sel) != 1:
            return
        entry = sel[0]
        name = self._ask_name("Renomear", "Novo nome:", entry.name)
        if name is None or name == entry.name:
            return
        target, session, cwd = device_join(device_parent(entry.path), name), self.session, self.cwd

        def work() -> None:
            if session.exists(target):
                raise DeviceError("Já existe um item com esse nome.")
            session.rename(entry.path, target)

        def done(_: object) -> None:
            self._invalidate(cwd, entry.path)
            self.refresh()

        self.tasks.submit(work, done, lambda exc: self.toast.show_message(str(exc)))

    def delete_selected(self) -> None:
        sel = self.selected_entries()
        if self.session is None or not sel:
            return
        what = f"“{sel[0].name}”" if len(sel) == 1 else f"{len(sel)} itens"
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Excluir do aparelho")
        box.setText(f"Excluir {what} do aparelho?")
        box.setInformativeText("Os arquivos são apagados direto do aparelho e não vão para a lixeira.")
        delete = box.addButton("Excluir", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton("Cancelar", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if box.clickedButton() is not delete:
            return
        session, cwd = self.session, self.cwd

        def work() -> int:
            for e in sel:
                session.remove(e.path)
            return len(sel)

        def done(n: int) -> None:
            self.toast.show_message(f"{n} {'item excluído' if n == 1 else 'itens excluídos'}")
            self._invalidate(cwd, *(e.path for e in sel))
            self.refresh()

        def fail(exc: BaseException) -> None:
            self.toast.show_message(str(exc))
            self._invalidate(cwd)
            self.refresh()

        self.tasks.submit(work, done, fail)

    # ==================================================================
    # Fila de transferências
    # ==================================================================
    def enqueue(self, job: TransferJob) -> None:
        self.queue.append(job)
        if self.active_job is None:
            self._start_next()
        else:
            self.toast.show_message(f"Adicionado à fila ({job.count_label})")

    def _start_next(self) -> None:
        if self.active_job is not None or not self.queue:
            return
        job = self.queue.pop(0)
        self.active_job = job
        cancel = CancelToken()
        self.active_cancel = cancel
        upload = job.direction is Direction.UPLOAD
        if job.backup_udid:
            self._start_backup_job(job, cancel)
            return
        if job.importer:
            verb = "Importando"
            self.transfer_card.start(False, "Procurando fotos e vídeos novos…")
        else:
            verb = "Enviando" if upload else ("Abrindo" if job.open_after else "Baixando")
            self.transfer_card.start(upload, f"{verb} {job.count_label}…")
        policy = job.policy or self.settings.conflict
        verify = self.settings.verify

        def work(report):
            engine = TransferEngine(job.session, policy=policy, verify=verify, postprocess=job.postprocess)
            if job.importer:
                plan = job.importer.plan(cancel, on_found=lambda n: report(("scan", n)))
                if not plan.items:
                    return plan, TransferResult()
                result = engine.run(plan.items, report, cancel)
                job.importer.record(plan, result)
                return plan, result
            if upload:
                items = engine.plan_upload(job.local_paths, job.dest, cancel)
            else:
                cleanup_stale_temp(Path(job.dest))
                items = engine.plan_download(job.entries, Path(job.dest), cancel)
            return None, engine.run(items, report, cancel)

        def progress(p) -> None:
            if self.active_job is not job or cancel.cancelled:
                return
            if isinstance(p, tuple):
                self.transfer_card.sub.setText(f"{p[1]} fotos e vídeos encontrados até agora…")
            else:
                self.transfer_card.update_progress(verb, p, len(self.queue))

        self.transfers.submit(work, lambda r: self._on_job_done(job, *r), lambda e: self._on_job_error(job, e),
                              progress)

    def _start_backup_job(self, job: TransferJob, cancel: CancelToken) -> None:
        manager, udid, base = self.manager, job.backup_udid, Path(job.dest)
        what = "Copiando o iPhone" if job.backup_all else "Lendo o app Arquivos do iPhone"
        self.transfer_card.start(False, f"{what}…")
        self.transfer_card.sub.setText("Mantenha o iPhone conectado e desbloqueado. "
                                       "Se ele pedir o código, digite no iPhone.")
        started = time.monotonic()

        def work(report):
            return manager.backup_files_app(udid, base, lambda pct: report(pct), cancel, job.backup_all)

        def progress(pct) -> None:
            if self.active_job is not job or cancel.cancelled:
                return
            self.transfer_card.bar.setValue(int(float(pct) * 10))
            mins = (time.monotonic() - started) / 60
            self.transfer_card.title.setText(f"{what}… {float(pct):.0f}%")
            self.transfer_card.sub.setText(f"{mins:.0f} min até agora · mantenha o iPhone conectado e desbloqueado")

        def done(_snapshot) -> None:
            log.info("Cópia do app Arquivos pronta em %.1f min", (time.monotonic() - started) / 60)
            self.active_job = None
            self.active_cancel = None
            self.transfer_card.finish("Cópia pronta!", f"Abrindo {self._after_backup.name}…", False)
            QTimer.singleShot(5000, lambda: self.active_job is None and not self._closing
                              and self.transfer_card.hide())
            if self.current_udid == udid:
                self._cache = OrderedDict((k, v) for k, v in self._cache.items()
                                          if not any(k[0].startswith(f"{udid}|{kind}|") for kind in BACKUP_PLACES))
                self.open_place(self._after_backup)
            self._after_job()

        def fail(exc: BaseException) -> None:
            log.warning("Cópia do app Arquivos falhou: %s", exc)
            self.active_job = None
            self.active_cancel = None
            if isinstance(exc, OperationCancelled):
                self.transfer_card.finish("Cópia cancelada", "Nada foi alterado no iPhone.", False)
            elif isinstance(exc, DeviceLockedError):
                self.transfer_card.finish("Desbloqueie o iPhone",
                                          "O iPhone precisa estar desbloqueado durante a cópia. Tente de novo.", False)
            else:
                self.transfer_card.finish("A cópia falhou", str(exc), False)
            self._after_job()

        self.transfers.submit(work, done, fail, progress)

    def _on_job_done(self, job: TransferJob, plan, result: TransferResult) -> None:
        log.info("Transferência %s: %s copiados, %s pulados, %s falhas, %s em %.1f s%s",
                 job.direction.value, len(result.copied), len(result.skipped), len(result.failed),
                 format_size(result.bytes_copied), result.elapsed, " (cancelada)" if result.cancelled else "")
        for src, err in result.failed[:5]:
            log.info("  falha: %s — %s", src, err)
        self.active_job = None
        self.active_cancel = None
        upload = job.direction is Direction.UPLOAD
        n = len(result.copied)
        if job.importer and plan is not None and not plan.items and not result.cancelled:
            self.transfer_card.finish(
                "Tudo em dia! Nenhuma foto ou vídeo novo",
                f"{plan.already_imported} já importados anteriormente para {job.dest}", True)
        elif job.open_after and result.copied:
            QDesktopServices.openUrl(QUrl.fromLocalFile(result.copied[0]))
            self.transfer_card.hide()
        elif result.cancelled:
            self.transfer_card.finish("Transferência cancelada",
                                      f"{n} arquivo(s) concluído(s) antes do cancelamento.", bool(n) and not upload)
        elif result.failed:
            src, err = result.failed[0]
            name = src.replace("\\", "/").rsplit("/", 1)[-1]
            self.transfer_card.finish(f"Concluído com {len(result.failed)} falha(s)",
                                      f"{n} copiado(s). Primeira falha: {name} — {err}", bool(n) and not upload)
        else:
            skipped = f" · {len(result.skipped)} já existiam" if result.skipped else ""
            if job.importer:
                head = f"Pronto! {n} {'foto/vídeo importado' if n == 1 else 'fotos e vídeos importados'}"
            else:
                what = "enviados ao aparelho" if upload else "salvos no computador"
                head = f"Pronto! {n} {'arquivo' if n == 1 else 'arquivos'} {what}"
            secs = max(result.elapsed, 0.1)
            self.transfer_card.finish(
                head, f"{format_size(result.bytes_copied)} em {secs:.1f} s "
                      f"({format_size(result.bytes_copied / secs)}/s){skipped}", not upload)
            QTimer.singleShot(12000, lambda: self.active_job is None and not self.queue
                              and not self._closing and self.transfer_card.hide())
        if not upload:
            self._last_folder = job.dest
        if upload and job.session is self.session:
            self._invalidate(self.cwd)
            self.refresh()
        self._after_job()

    def _on_job_error(self, job: TransferJob, exc: BaseException) -> None:
        log.warning("Transferência falhou: %s", exc, exc_info=exc)
        self.active_job = None
        self.active_cancel = None
        if isinstance(exc, OperationCancelled):
            self.transfer_card.finish("Transferência cancelada", "", False)
        else:
            self.transfer_card.finish("A transferência falhou", str(exc), False)
        self._after_job()

    def _after_job(self) -> None:
        self._close_retired()
        self.refresh_status()
        if self.queue:
            self._start_next()

    def cancel_transfer(self) -> None:
        if self.active_cancel:
            self.active_cancel.cancel()
            self.transfer_card.cancel_btn.setEnabled(False)
            self.transfer_card.sub.setText("Cancelando e limpando arquivos parciais…")

    def _open_last_folder(self) -> None:
        if self._last_folder:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._last_folder))

    # ==================================================================
    # Diálogos
    # ==================================================================
    def open_wifi(self) -> None:
        from ponte.gui.wifi_dialog import WifiDialog

        inbox = Path(self.settings.download_dir) / "Recebidos do iPhone"  # nome usado até a 1.5
        if not inbox.is_dir():
            inbox = inbox.with_name("Recebidos do celular")
        dlg = WifiDialog(inbox, self)
        dlg.exec()

    def open_settings(self) -> None:
        if SettingsDialog(self.settings, self).exec():
            self.thumbs.enabled = self.settings.thumbnails
            self._schedule_visible()

    def open_about(self) -> None:
        AboutDialog(self).exec()

    # ==================================================================
    # Eventos
    # ==================================================================
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802 - arrastar e soltar
        et = event.type()
        if et in (QEvent.Type.DragEnter, QEvent.Type.DragMove):
            if self.session is not None and event.mimeData().hasUrls():
                event.acceptProposedAction()
                if et == QEvent.Type.DragEnter:
                    self.drop_overlay.cover()
                return True
        elif et == QEvent.Type.DragLeave:
            self.drop_overlay.hide()
            return True
        elif et == QEvent.Type.Drop:
            self.drop_overlay.hide()
            if self.session is not None and event.mimeData().hasUrls():
                paths = [Path(u.toLocalFile()) for u in event.mimeData().urls() if u.isLocalFile()]
                event.acceptProposedAction()
                self.upload_paths(paths)
                return True
        elif et == QEvent.Type.Resize:
            self._schedule_visible()
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self.folder_empty.isVisible():
            self.folder_empty.setGeometry(self.browser.rect())

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if sys.platform == "win32" and not self._dark_titlebar_done:
            self._dark_titlebar_done = True
            try:  # barra de título escura no Windows 10/11
                import ctypes

                hwnd = int(self.winId())
                value = ctypes.c_int(1)
                for attr in (20, 19):
                    if ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value),
                                                                  ctypes.sizeof(value)) == 0:
                        break
            except Exception:  # noqa: BLE001
                pass

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        if self.active_job is not None:
            answer = QMessageBox.question(
                self, "Transferência em andamento",
                "Há uma transferência em andamento. Cancelar e sair?\nArquivos parciais serão removidos.")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.queue.clear()
            if self.active_cancel:
                self.active_cancel.cancel()
        self._closing = True
        settings_store().setValue("geometry", self.saveGeometry())
        for timer in (self.poll_timer, self.retry_timer, self.status_timer, self.visible_timer):
            timer.stop()
        self._list_gen += 1  # interrompe listagens em andamento
        for runner in (self.poll_runner, self.list_runner, self.tasks):
            runner.clear_pending()
        self.transfers.wait(8000)
        self.list_runner.wait(2000)
        self.tasks.wait(5000)  # ex.: uma exclusão em andamento termina antes de a conexão fechar
        self.thumbs.shutdown()
        for s in [self.session, *self._retired]:
            if s is not None:
                _close_quietly(s)
        if not self.settings.keep_backup:
            for udid in list(self.devices):
                delete_snapshot(Path(self.settings.backup_dir), udid)
        log.info("Ponte %s encerrado", __version__)
        event.accept()
