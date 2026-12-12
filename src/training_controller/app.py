"""Application entry point: database, services and the main window."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import QStandardPaths
from PySide6.QtWidgets import QApplication

from training_controller.services.run_service import RunService
from training_controller.services.scheduler import ScheduleService
from training_controller.services.update_service import UpdateService
from training_controller.storage.database import Database
from training_controller.ui.main_window import MainWindow
from training_controller.version import __version__


def _database_path() -> Path:
    location = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    base = Path(location) if location else Path.home() / ".training-controller"
    base.mkdir(parents=True, exist_ok=True)
    return base / "controller.db"


def main(argv: list[str] | None = None) -> int:
    app = QApplication.instance() or QApplication(sys.argv if argv is None else argv)
    app.setApplicationName("Training Process Controller")
    app.setApplicationVersion(__version__)
    app.setOrganizationName("TrainingController")

    db_path = _database_path()
    db = Database(db_path)
    db.initialize()
    run_service = RunService(db)
    schedule_service = ScheduleService(db, run_service)
    schedule_service.restore_pending()
    update_service = UpdateService(
        __version__,
        "Grove-vuslat/TCP_GroveApp",
        db_path.parent / "update-cache.json",
    )

    window = MainWindow(run_service, schedule_service, update_service=update_service)
    window.show()
    window.start_update_check()
    try:
        return app.exec()
    finally:
        schedule_service.dispose()
        run_service.dispose()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
