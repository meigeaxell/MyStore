"""Фоновый загрузчик данных новой главной панели (QRunnable в QThreadPool)."""

from __future__ import annotations

import logging
from datetime import date

from PySide6.QtCore import QObject, QRunnable, Signal

from app.database.engine import SessionLocal
from app.services.dashboard_service import DashboardService
from app.services.settings_service import SettingsService
from app.ui.dashboard.timescale import build_timescale

logger = logging.getLogger(__name__)


class _LoaderSignals(QObject):
    loaded = Signal(int, object)
    failed = Signal(int, str)


class DashboardLoadTask(QRunnable):
    """Выполняет DashboardService.load в фоновом потоке со своей сессией БД."""

    def __init__(self, request_id: int, level: str, focus_date: date) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self.request_id = request_id
        self.level = level
        self.focus_date = focus_date
        self.signals = _LoaderSignals()

    def run(self) -> None:
        try:
            scale = build_timescale(self.level, self.focus_date)
            rate = SettingsService.get_default_exchange_rate()
            cfg = SettingsService.get_dashboard_analytics_config()
            with SessionLocal() as session:
                data = DashboardService.load(
                    session=session,
                    scale=scale,
                    exchange_rate=rate,
                    analytics_cfg=cfg,
                )
            self.signals.loaded.emit(self.request_id, data)
        except Exception as exc:
            logger.exception("DashboardLoadTask failed (request_id=%s)", self.request_id)
            self.signals.failed.emit(self.request_id, str(exc))
