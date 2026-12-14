"""Application bootstrap: services, storage, engine thread and the Qt window."""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtGui import QFont
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMessageBox

from agent.engine import AgentEngine
from app import theme
from app.bridge import EngineBridge
from app.main_window import MainWindow
from app.mascot import mascot_icon
from memory.database import Database
from memory.manager import MemoryManager
from services.logging_service import setup_logging
from services.secrets import load_dotenv
from services.settings import SettingsStore, data_dir

PROJECT_ROOT = Path(__file__).resolve().parent.parent
log = logging.getLogger(__name__)
INSTANCE_NAME = "orbit-desktop-pet"


def run() -> int:
    ddir = data_dir()
    setup_logging(ddir / "logs")
    load_dotenv(PROJECT_ROOT / ".env")
    log.info("ORBIT starting; data dir %s", ddir)

    app = QApplication(sys.argv)
    server = None
    if "--no-pet" not in sys.argv:
        probe = QLocalSocket()
        probe.connectToServer(INSTANCE_NAME)
        if probe.waitForConnected(300):    # already running: ask it to show itself
            probe.write(b"show")
            probe.waitForBytesWritten(500)
            return 0
        QLocalServer.removeServer(INSTANCE_NAME)
        server = QLocalServer()
        server.listen(INSTANCE_NAME)
    app.setApplicationName("ORBIT")
    app.setOrganizationName("ORBIT")
    app.setWindowIcon(mascot_icon())
    app.setFont(QFont("Segoe UI Variable Text", 10))
    app.setStyleSheet(theme.STYLESHEET)

    try:
        db = Database(ddir / "orbit.db")
        db.backup(ddir / "backups", keep=5)
    except Exception as exc:
        log.exception("Database failure")
        QMessageBox.critical(None, "ORBIT", f"Could not open the database:\n{exc}")
        return 1
    memory = MemoryManager(db)
    memory.tasks.mark_interrupted()
    store = SettingsStore()

    bridge = EngineBridge(lambda emit: AgentEngine(store, memory, ddir, emit))
    window = MainWindow(store, memory, bridge, ddir)
    pet = None
    if "--no-pet" in sys.argv:
        window.show()
    else:
        from app.pet import OrbitPet
        app.setQuitOnLastWindowClosed(False)
        window.keep_alive = True
        # Models live outside %LOCALAPPDATA%: sandboxed launchers redirect it, hiding them from a normal start.
        pet = OrbitPet(store, bridge, window, Path.home() / ".orbit" / "models", ddir)
        pet.start()

        def show_requested() -> None:
            server.nextPendingConnection()
            pet.pet.show()
            pet.panel.open_near(pet.pet.geometry())
        server.newConnection.connect(show_requested)
        if "--window" in sys.argv:
            window.show()
    code = app.exec()
    db.close()
    return code
