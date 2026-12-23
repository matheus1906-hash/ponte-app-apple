"""Testes da interface (rodam sem tela, com aparelhos simulados).

São pulados automaticamente quando o PySide6 não está instalado.
"""

import os
import time

import pytest

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def app():
    application = QApplication.instance() or QApplication([])
    from ponte.gui.theme import apply_theme

    apply_theme(application)
    return application


def wait_until(app, cond, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def make_window(tmp_path, manager=None):
    # preferências num arquivo temporário: os testes nunca mexem nas suas configurações
    os.environ["PONTE_SETTINGS_INI"] = str(tmp_path / "ponte-test.ini")
    from ponte.core.backend_mock import create_demo_manager
    from ponte.gui.main_window import MainWindow

    manager = manager or create_demo_manager(tmp_path / "devices")
    win = MainWindow(lambda: manager, demo=True)
    win.settings.ask_folder = False
    win.settings.download_dir = str(tmp_path / "baixados")
    win.settings.import_dir = str(tmp_path / "importados")
    win.show()
    return win, manager


def test_browse_download_upload_filters(app, tmp_path):
    from PySide6.QtCore import QItemSelectionModel

    from ponte.gui.places import DCIM, GALLERY

    win, _ = make_window(tmp_path)
    # abre na Galeria: todas as pastas do DCIM juntas, mais recente primeiro
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() == 23)
    assert win.place == GALLERY and win.cwd == "/"
    win.sort_combo.setCurrentIndex(0)
    first = win.proxy.index(0, 0).data(win_entry_role())
    assert first.path.startswith("/DCIM/101APPLE/")  # a foto de ontem aparece primeiro

    # uma foto só, na GRADE (regressão: antes só existia "Baixar tudo")
    win.set_view_mode("grid", save=False)
    win.table.selectionModel().select(win.proxy.index(0, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect)
    assert len(win.selected_entries()) == 1
    assert win.btn_download.text() == "Baixar 1 selecionado" and win.btn_download_all.isVisible()
    win.download_selected()
    assert wait_until(app, lambda: win.active_job is None and not win.queue, 20)
    assert [p.name for p in (tmp_path / "baixados").iterdir()] == [first.name]

    # grupo de 3 escolhidas no modo "Selecionar"
    win.btn_select.setChecked(True)
    for r in (1, 2, 3):
        win.table.selectionModel().select(win.proxy.index(r, 0), QItemSelectionModel.SelectionFlag.Select)
    assert len(win.selected_entries()) == 4
    win.btn_select.setChecked(False)
    win.table.clearSelection()

    # agrupar por dia: aparecem "Hoje"/"Ontem"
    win.group_combo.setCurrentIndex(win.group_combo.findData("day"))
    labels = [win.group_pick.itemText(i) for i in range(win.group_pick.count())]
    assert labels[0].startswith("Todos (23)") and len(labels) > 3  # vários dias diferentes
    win.group_pick.setCurrentIndex(1)
    assert 0 < win.proxy.rowCount() < 23
    win.group_combo.setCurrentIndex(0)
    assert win.proxy.rowCount() == 23
    # a Fototeca diz 60 itens e só ~23 estão no aparelho: aparece o aviso do iCloud
    assert wait_until(app, lambda: win.banner.isVisible() and "iCloud" in win.banner.text.text(), 10)

    # pastas da câmera continuam disponíveis
    win.open_place(DCIM)
    # espera a pasta terminar de carregar (senão a listagem é cancelada pela próxima navegação)
    assert wait_until(app, lambda: win.place == DCIM and win.cwd == "/DCIM" and win.model.rowCount() == 2)
    win.navigate("/DCIM/100APPLE")
    assert wait_until(app, lambda: win.model.rowCount() == 19)
    win.set_view_mode("list", save=False)
    win.table.selectAll()
    assert len(win.selected_entries()) == 19

    src = tmp_path / "enviar.txt"
    src.write_text("olá iPhone")
    win.upload_paths([src])
    assert wait_until(app, lambda: any(e.name == "enviar.txt" for e in win.model.entries()), 20)

    win.search.setText("IMG_000")
    assert win.proxy.rowCount() == 9
    win.search.clear()
    win.proxy.set_kind("videos")
    assert win.proxy.rowCount() == 1
    win.proxy.set_kind("all")
    win.go_back()
    assert win.cwd == "/DCIM" and win.model.rowCount() == 2  # do cache: aparece na hora
    win.close()


def win_entry_role():
    from ponte.gui.file_model import ENTRY_ROLE

    return ENTRY_ROLE


def test_files_app_via_backup(app, tmp_path, monkeypatch):
    from ponte.gui import main_window
    from ponte.gui.places import EXPLORER, FILES_APP

    monkeypatch.setattr(main_window.FilesAppDialog, "exec", lambda self: 1)
    win, manager = make_window(tmp_path)
    win.settings.backup_dir = str(tmp_path / "copias")
    assert wait_until(app, lambda: win.session is not None)
    win.open_place(FILES_APP)  # sem cópia: oferece fazer, faz e abre
    assert wait_until(app, lambda: win.place == FILES_APP and win.model.rowCount() >= 3, 20)
    assert manager.calls.get("backup") == 1
    assert win.banner.isVisible() and "Atualizar" in win.banner.button.text()
    assert not win.btn_newfolder.isVisible() and not win.btn_delete.isVisible()  # a cópia é somente leitura
    win.navigate("/Downloads")
    assert wait_until(app, lambda: any(e.name == "projeto.zip" for e in win.model.entries()))
    zip_row = next(r for r in range(win.proxy.rowCount())
                   if win.proxy.index(r, 0).data(win_entry_role()).name == "projeto.zip")
    from PySide6.QtCore import QItemSelectionModel

    win.table.selectionModel().select(win.proxy.index(zip_row, 0), QItemSelectionModel.SelectionFlag.ClearAndSelect)
    win.download_selected()
    assert wait_until(app, lambda: win.active_job is None and not win.queue, 20)
    got = tmp_path / "baixados" / "projeto.zip"
    original = tmp_path / "devices" / "DEMO-IPHONE-0001" / "files_app" / "Downloads" / "projeto.zip"
    assert got.read_bytes() == original.read_bytes()

    win.open_place(EXPLORER)  # a cópia só tem o app Arquivos: refaz inteira antes de abrir
    assert wait_until(app, lambda: win.place == EXPLORER and win.model.rowCount() >= 3, 20)
    assert manager.calls["backup"] == 2
    win.close()


def test_import_new_photos_twice(app, tmp_path, monkeypatch):
    from ponte.gui import main_window

    monkeypatch.setattr(main_window.ImportDialog, "exec", lambda self: 1)
    win, _ = make_window(tmp_path)
    assert wait_until(app, lambda: win.session is not None)
    win.import_new_photos()
    assert wait_until(app, lambda: win.active_job is None and not win.queue, 20)
    imported = [p for p in (tmp_path / "importados").rglob("*") if p.is_file() and not p.name.startswith(".")]
    assert len(imported) == 23  # inclui os originais baixados do iCloud (CPLAssets)
    win.import_new_photos()
    assert wait_until(app, lambda: win.active_job is None and not win.queue, 20)
    assert "Tudo em dia" in win.transfer_card.title.text()
    win.close()


def test_no_retry_storm_when_apps_fail(app, tmp_path):
    """Regressão da v1.0: falha ao listar apps virava um laço de ~80 tentativas/s."""
    from ponte.core.backend import DeviceLockedError
    from ponte.core.backend_mock import create_demo_manager

    manager = create_demo_manager(tmp_path / "devices")
    calls = {"apps": 0}

    def locked(udid):
        calls["apps"] += 1
        raise DeviceLockedError("bloqueado")

    manager.list_shared_apps = locked
    win, _ = make_window(tmp_path, manager)
    assert wait_until(app, lambda: win.session is not None)
    wait_until(app, lambda: False, timeout=3.0)  # deixa o tempo passar
    assert calls["apps"] <= 1
    assert manager.calls.get("list_devices", 0) <= 4  # só o timer de 2,5 s
    assert "tente de novo" in win.apps_hint.text()
    win.close()


def test_wifi_dialog_starts_and_stops(app, tmp_path):
    from ponte.gui.wifi_dialog import WifiDialog

    dlg = WifiDialog(tmp_path / "inbox", bind="127.0.0.1")  # local: não aciona o Firewall
    assert dlg.server.running and dlg.server.token in dlg.url.text()
    dlg.done(0)
    assert not dlg.server.running


def test_apple_service_hiccup_does_not_replace_screen(app, tmp_path):
    """Regressão da v1.1: uma falha do serviço da Apple mostrava "falta um componente" para sempre."""
    from ponte.core.backend import BackendUnavailableError
    from ponte.core.backend_mock import create_demo_manager

    manager = create_demo_manager(tmp_path / "devices")
    real = manager.list_devices
    state = {"fail": 0}

    def flaky():
        if state["fail"]:
            state["fail"] -= 1
            raise BackendUnavailableError("serviço ocupado")
        return real()

    manager.list_devices = flaky
    win, _ = make_window(tmp_path, manager)
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() > 0)

    # uma falha isolada com pasta aberta: nada muda na tela
    state["fail"] = 1
    win._poll_busy = False
    win.poll_devices()
    wait_until(app, lambda: state["fail"] == 0)
    wait_until(app, lambda: False, 0.3)
    assert win.content.currentWidget() is win.browser
    # (a faixa pode estar mostrando o aviso de fotos só no iCloud da demo — nunca o erro da Apple)
    assert not (win.banner.isVisible() and win.banner.text.text().startswith("O serviço da Apple"))

    # serviço fora do ar sem pasta aberta: mostra o aviso só depois de 3 falhas...
    win._on_current_device_gone()
    for _ in range(3):
        win._on_poll_error(BackendUnavailableError("parado"))
    assert win._backend_missing and win.content.currentWidget() is win.empty
    # ...e sai sozinho quando o serviço volta
    win._poll_busy = False
    win.poll_devices()
    assert wait_until(app, lambda: win.session is not None and win.content.currentWidget() is win.browser)
    win.close()


def test_full_explorer_and_media_root(app, tmp_path, monkeypatch):
    from ponte.gui import main_window
    from ponte.gui.places import EXPLORER, MEDIA_ROOT

    monkeypatch.setattr(main_window.FilesAppDialog, "exec", lambda self: 1)
    win, manager = make_window(tmp_path)
    win.settings.backup_dir = str(tmp_path / "copias")
    assert wait_until(app, lambda: win.session is not None)

    win.open_place(MEDIA_ROOT)  # raiz da área de mídia: DCIM e PhotoData aparecem
    assert wait_until(app, lambda: win.place == MEDIA_ROOT and win.cwd == "/" and win.model.rowCount() >= 2)
    assert {"DCIM", "PhotoData"} <= {e.name for e in win.model.entries()}

    win.open_place(EXPLORER)  # sem cópia: faz o backup e abre o explorador completo
    assert wait_until(app, lambda: win.place == EXPLORER and win.model.rowCount() >= 3, 20)
    names = {e.name for e in win.model.entries()}
    assert "Apps" in names and "No meu iPhone (app Arquivos)" in names
    win.navigate("/Apps")
    assert wait_until(app, lambda: any("Chat Exemplo" in e.name for e in win.model.entries()))
    win.navigate("/Sistema")
    assert wait_until(app, lambda: win.model.rowCount() > 0)
    assert all("Keychain" not in e.name for e in win.model.entries())
    win.close()


def test_no_device_screen_is_not_stuck_and_text_fits(app, tmp_path):
    """Regressão da v1.4: sem iPhone, a tela ficava em "Procurando aparelhos…" e o texto cortado."""
    from ponte.core.backend_mock import FolderDeviceManager

    win, _ = make_window(tmp_path, FolderDeviceManager({}))
    assert wait_until(app, lambda: win.empty.title.text() == "Conecte seu celular")
    text = win.empty.text
    for tab in (0, 1):  # iPhone e Android
        win.empty.tab.emit(tab)
        wait_until(app, lambda: False, 0.2)
        assert text.height() >= text.heightForWidth(text.width()) - 2  # altura para todas as linhas
        for i in range(win.empty.steps_lay.count()):
            row = win.empty.steps_lay.itemAt(i).widget()
            assert row.height() >= row.sizeHint().height()
    assert "Permitir" in row.layout().itemAt(1).widget().text()
    win.close()


def test_wifi_dialog_never_overlaps_qr_and_steps(app, tmp_path):
    """Regressão da v1.5.1: em telas pequenas/com zoom o QR code ficava por cima das instruções."""
    from ponte.gui.wifi_dialog import WifiDialog

    dlg = WifiDialog(tmp_path / "inbox", bind="127.0.0.1")
    dlg.show()
    dlg._on_event("client", {"ip": "192.168.1.21"})  # mostra também o botão "Liberar"
    for size in ((720, 460), (880, 640)):
        dlg.resize(*size)
        wait_until(app, lambda: False, 0.2)
        assert dlg.qr.geometry().bottom() < dlg.steps.geometry().top(), size
        assert dlg.steps.geometry().bottom() <= dlg.url.geometry().top(), size
    dlg.done(0)


def test_clear_pending_forgets_cancelled_tasks(app):
    """Tarefas canceladas na fila não podem deixar callbacks guardados (vazamento de memória)."""
    import threading

    from ponte.gui.workers import TaskRunner

    runner = TaskRunner(1)
    started, release, done = threading.Event(), threading.Event(), []

    def first():
        started.set()
        release.wait(5)
        return "primeira"

    runner.submit(first, done.append)
    assert started.wait(5)
    for _ in range(20):
        runner.submit(lambda: "cancelada", done.append)
    runner.clear_pending()
    assert len(runner._callbacks) == 1  # só a que já está rodando
    release.set()
    runner.submit(lambda: "nova", done.append)
    assert wait_until(app, lambda: len(done) == 2)
    assert done == ["primeira", "nova"]
    assert not runner._callbacks and not runner._queued


def test_corrupted_setting_does_not_block_startup(app, tmp_path, monkeypatch):
    from ponte.gui.widgets import AppSettings, settings_store

    monkeypatch.setenv("PONTE_SETTINGS_INI", str(tmp_path / "ruim.ini"))
    settings_store().setValue("sort_index", "abc")
    assert AppSettings.load().sort_index == 0


def test_wipe_copies_keeps_other_files_of_the_user(app, tmp_path, monkeypatch):
    """A pasta das cópias é escolhida pelo usuário: "Apagar cópias" só pode apagar as cópias."""
    from PySide6.QtWidgets import QMessageBox

    from ponte.gui.widgets import AppSettings, SettingsDialog

    monkeypatch.setenv("PONTE_SETTINGS_INI", str(tmp_path / "ponte-test.ini"))
    monkeypatch.setattr(QMessageBox, "question", lambda *a: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a: None)
    base = tmp_path / "Documentos"
    for name, inside in (("UDID-1", "Manifest.db"), ("UDID-2", "Info.plist"), ("Trabalho", "contrato.pdf")):
        (base / name).mkdir(parents=True)
        (base / name / inside).write_bytes(b"x")
    (base / "foto.jpg").write_bytes(b"x")
    settings = AppSettings.load()
    settings.backup_dir = str(base)
    SettingsDialog(settings)._wipe_backups()
    assert sorted(p.name for p in base.iterdir()) == ["Trabalho", "foto.jpg"]


def test_reconnected_device_is_searched_again(app, tmp_path):
    from collections import OrderedDict

    win, _ = make_window(tmp_path)
    assert wait_until(app, lambda: win.current_udid is not None and win._apps_state.get(win.current_udid) == "ok")
    udid = win.current_udid
    win.poll_timer.stop()
    win._library_counts[udid] = (60, 1)
    win._app_names[udid] = {"a": "A"}
    win._render_devices(OrderedDict())
    assert udid not in win._apps_state and udid not in win._library_counts and udid not in win._app_names
    win.close()


def test_close_waits_for_running_task_before_closing_session(app, tmp_path):
    win, _ = make_window(tmp_path)
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() == 23)
    order = []
    original = win.session.close
    win.session.close = lambda: (order.append("conexão fechada"), original())
    started = []
    win.tasks.submit(lambda: (started.append(1), time.sleep(0.5), order.append("tarefa terminou")))
    assert wait_until(app, lambda: started)
    win.close()
    assert wait_until(app, lambda: len(order) == 2)
    assert order == ["tarefa terminou", "conexão fechada"]


def test_log_survives_two_open_windows(tmp_path):
    """No Windows a outra janela trava o arquivo do log: nenhuma linha pode se perder."""
    import logging
    from logging.handlers import RotatingFileHandler

    from ponte.gui.app import _rotate

    # backupCount alto: aqui só interessa a troca do arquivo, não o descarte dos antigos
    handlers = [RotatingFileHandler(tmp_path / "ponte.log", maxBytes=2000, backupCount=50, encoding="utf-8")
                for _ in range(2)]
    for h in handlers:
        h.rotator = _rotate
    if os.name != "nt":
        handlers = handlers[:1]  # no Linux a troca sempre funciona; basta conferir uma janela
    for i in range(200):
        for h in handlers:
            h.handle(logging.LogRecord("t", logging.INFO, "", 0, "linha %s", (i,), None))
    for h in handlers:
        h.close()
    lines = sum(f.read_text(encoding="utf-8").count("\n") for f in tmp_path.iterdir())
    assert lines == 200 * len(handlers)


def test_send_from_files_app_goes_to_an_app_folder(app, tmp_path, monkeypatch):
    """Em "No meu iPhone" o envio pelo cabo vai para a pasta de um app, que o app Arquivos mostra."""
    from PySide6.QtWidgets import QInputDialog

    from ponte.gui.places import FILES_APP

    win, manager = make_window(tmp_path)
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() == 23)
    udid = win.current_udid
    manager.backup_files_app(udid, tmp_path / "copias", lambda _p: None, None)
    win.settings.backup_dir = str(tmp_path / "copias")
    win.open_place(FILES_APP)
    assert wait_until(app, lambda: win.place == FILES_APP and win.model.rowCount() > 0)
    assert win.btn_upload.isVisible() and not win.btn_delete.isVisible()

    monkeypatch.setattr(QInputDialog, "getItem", lambda *a: (a[3][0], True))
    src = tmp_path / "contrato.pdf"
    src.write_bytes(b"%PDF-1.7")
    win.upload_paths([src])
    target = manager.open_app(udid, manager.list_shared_apps(udid)[0].bundle_id)
    path = f"{target.home_path.rstrip('/')}/contrato.pdf"
    assert wait_until(app, lambda: target.exists(path) and win.active_job is None, 20)
    assert b"".join(target.read_chunks(path)) == b"%PDF-1.7" and not win._retired
    win.close()


def test_navigation_stops_at_session_root(app, tmp_path):
    """No Android a raiz visível é o armazenamento interno, não "/": nada acima dela pode ser aberto."""
    from ponte.core.backend_mock import FolderDeviceManager
    from ponte.core.models import DeviceInfo
    from ponte.gui.places import MEDIA_ROOT
    from ponte.gui.widgets import Breadcrumb

    root = "/storage/emulated/0"
    (tmp_path / "dev" / "media" / root[1:] / "Download" / "Notas").mkdir(parents=True)
    info = DeviceInfo("ANDROID-1", "Android Teste", "Pixel 9", "16", platform="android")
    manager = FolderDeviceManager({info.udid: (info, tmp_path / "dev")})
    open_media = manager.open_media

    def open_at_root(udid):
        session = open_media(udid)
        session.root_path, session.media_roots = root, (f"{root}/DCIM",)
        return session

    manager.open_media = open_at_root
    win, _ = make_window(tmp_path, manager)
    assert wait_until(app, lambda: win.session is not None)
    win.open_place(MEDIA_ROOT)
    assert wait_until(app, lambda: win.place == MEDIA_ROOT and win.cwd == root and win.model.rowCount() == 1)
    assert not win.btn_up.isEnabled()
    win.go_up()
    assert win.cwd == root
    win.navigate(f"{root}/Download/Notas")
    win.go_up()
    assert win.cwd == f"{root}/Download" and win.btn_up.isEnabled()
    win.navigate(f"{root}/apagada")  # pasta que sumiu: volta para a de cima
    assert wait_until(app, lambda: win.cwd == root and win.model.rowCount() == 1)
    win.close()

    crumb, clicked = Breadcrumb(), []
    crumb.navigate.connect(clicked.append)
    crumb.set_path(f"{root}/Download/Notas", "Interno", root)
    buttons = [crumb._lay.itemAt(i).widget() for i in range(crumb._lay.count())]
    buttons = [b for b in buttons if hasattr(b, "click")]
    assert [b.text() for b in buttons] == ["Interno", "Download", "Notas"]
    buttons[0].click()
    buttons[1].click()
    assert clicked == [root, f"{root}/Download"]


def place_names(win):
    return [win.places.item(i).text() for i in range(win.places.count())]


def test_switch_between_iphone_and_android(app, tmp_path, monkeypatch):
    from ponte.gui import main_window
    from ponte.gui.places import STORAGE

    imports = []
    monkeypatch.setattr(main_window.ImportDialog, "exec", lambda self: imports.append(self.folder_key) or 1)
    win, _ = make_window(tmp_path)
    win.settings.import_dir_android = str(tmp_path / "do-android")
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() == 23)
    assert "No meu iPhone" in place_names(win)

    win.select_device("DEMO-ANDROID-0003")
    assert win.model.rowCount() == 0  # nada do iPhone fica na tela enquanto o outro abre
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() == 14)  # câmera + WhatsApp + SD
    assert place_names(win) == ["Galeria", "Pastas da câmera", "Armazenamento interno", "Cartão SD"]
    assert not win.banner.isVisible()
    win.import_new_photos()
    assert wait_until(app, lambda: win.active_job is None and not win.queue, 20)
    photos = [p for p in (tmp_path / "do-android").rglob("*.jpg")]
    assert imports == ["import_dir_android"] and len(photos) == 14 and not (tmp_path / "importados").exists()

    win.open_place(STORAGE)
    assert wait_until(app, lambda: win.place == STORAGE and win.model.rowCount() == 3)
    assert {e.name for e in win.model.entries()} == {"DCIM", "Download", "Android"} and win.btn_upload.isVisible()
    card = win.places.item(3)
    win._on_place_clicked(card)
    assert wait_until(app, lambda: win.cwd == "/storage/4BA3-15F2" and win.model.rowCount() == 1)
    assert not win.btn_up.isEnabled() and win.places.count() == 4

    win.select_device("DEMO-IPHONE-0001")
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() == 23)
    assert "No meu iPhone" in place_names(win)
    win.close()


def test_other_device_that_fails_to_open_never_shows_the_previous_files(app, tmp_path):
    """Com os arquivos do iPhone na tela e o Android selecionado, "Excluir" agiria no aparelho errado."""
    from ponte.core.backend import NotTrustedError

    win, manager = make_window(tmp_path)
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() == 23)
    real, state = manager.open_media, {"trusted": False}

    def open_media(udid):
        if "ANDROID" in udid and not state["trusted"]:
            raise NotTrustedError("toque em Permitir")
        return real(udid)

    manager.open_media = open_media
    win.select_device("DEMO-ANDROID-0003")
    assert wait_until(app, lambda: win.empty.title.text() == "Permita a depuração USB")
    assert win.session is None and win.content.currentWidget() is win.empty and not win.btn_delete.isEnabled()
    state["trusted"] = True  # tocou em "Permitir": abre sozinho
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() == 14, 15)
    win.close()


def test_missing_component_only_affects_its_own_platform(app, tmp_path, monkeypatch):
    from ponte.core.backend_mock import FolderDeviceManager, create_demo_manager
    from ponte.gui import main_window

    demo = create_demo_manager(tmp_path / "devices")
    manager = FolderDeviceManager({})
    manager.missing = {"ios": "O serviço da Apple não respondeu."}
    win, _ = make_window(tmp_path, manager)

    def poll(times):
        win.poll_timer.stop()
        for _ in range(times):
            before = manager.calls.get("list_devices", 0)
            win._poll_busy = False
            win.poll_devices()
            assert wait_until(app, lambda: manager.calls["list_devices"] > before and not win._poll_busy)

    assert wait_until(app, lambda: win.empty.title.text() == "Conecte seu celular")
    assert win.empty.button.isHidden()  # uma falha isolada não assusta ninguém
    poll(3)
    assert "não respondeu" in win.empty.text.text() and not win.empty.button.isHidden()
    win.empty.tab.emit(1)  # quem só tem Android segue sem ver o problema da Apple
    assert "Depuração USB" in win.empty.text.text() and win.empty.button.isHidden()

    # Sem o ADB, a aba Android oferece a instalação; se ela falhar, o botão volta.
    from PySide6.QtCore import QProcess

    started = []
    monkeypatch.setattr(QProcess, "startDetached", lambda exe, args: started.append(args[-1]))
    monkeypatch.setattr(main_window, "find_adb", lambda: None)
    monkeypatch.setattr(win, "_setup_script", lambda platform: tmp_path / f"setup_{platform}.ps1")
    manager.missing = {"ios": "O serviço da Apple não respondeu.", "android": "O ADB não foi encontrado."}
    poll(3)
    assert win.empty.button.text() == main_window.INSTALL["android"]
    win.empty.action.emit()
    assert started[0].endswith("setup_android.ps1") and "Baixando" in win.empty.text.text()
    win.empty.action.emit()
    assert win.empty.button.text() == main_window.INSTALL["android"] and len(started) == 1

    manager._devices = {"DEMO-ANDROID-0003": demo._devices["DEMO-ANDROID-0003"]}
    poll(1)
    assert wait_until(app, lambda: win.session is not None and win.model.rowCount() == 14)
    assert not win.banner.isVisible()
    manager.missing = {"android": "sem ADB"}  # agora o problema é do aparelho aberto: avisa sem trocar a tela
    poll(3)
    assert win.banner.text.text().startswith("O serviço do Android") and win.session is not None
    manager.missing = {}
    poll(1)
    assert not win.banner.isVisible()
    win.close()


def test_wifi_keeps_the_folder_of_older_versions(app, tmp_path, monkeypatch):
    from ponte.gui import wifi_dialog

    used = []
    monkeypatch.setattr(wifi_dialog, "WifiDialog", lambda inbox, parent: used.append(inbox.name) or type(
        "D", (), {"exec": lambda self: 0})())
    win, _ = make_window(tmp_path)
    win.open_wifi()
    (tmp_path / "baixados" / "Recebidos do iPhone").mkdir(parents=True)
    win.open_wifi()
    assert used == ["Recebidos do celular", "Recebidos do iPhone"]
    win.close()
