from PySide6.QtCore import Qt
from PySide6.QtNetwork import QLocalServer
from PySide6.QtWidgets import QApplication, QWidget

from app.config import DATABASE_PATH, PROJECT_ROOT
from app.main import (
    _activate_window,
    _instance_server_name,
    _notify_running_instance,
    _start_instance_server,
)


def test_project_paths_are_defined():
    assert PROJECT_ROOT.exists()
    assert DATABASE_PATH.name == "mobilestore.db"


def test_main_window_can_be_imported():
    from app.ui.main_window import MainWindow
    assert MainWindow is not None


def test_single_instance_handoff_restores_minimized_window(tmp_path):
    app = QApplication.instance() or QApplication([])
    server_name = _instance_server_name(tmp_path / "mobilestore.db")
    assert _notify_running_instance(server_name, timeout_ms=100) is False

    win = QWidget()
    win.show()
    win.setWindowState(Qt.WindowState.WindowMinimized)
    activated = []

    def _on_activate():
        activated.append(True)
        _activate_window(win)

    server = _start_instance_server(server_name, _on_activate)
    try:
        assert server.isListening()
        # Connect client asynchronously inside same event loop to avoid single-thread deadlock
        from PySide6.QtNetwork import QLocalSocket

        sock = QLocalSocket()
        sock.connectToServer(server_name)
        for _ in range(20):
            app.processEvents()
            if sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
                break
        sock.write(b"ACTIVATE\n")
        sock.flush()
        for _ in range(20):
            app.processEvents()
            if activated:
                break
        sock.disconnectFromServer()

        assert activated == [True]
        assert not (win.windowState() & Qt.WindowState.WindowMinimized)
    finally:
        win.close()
        server.close()
        QLocalServer.removeServer(server_name)
