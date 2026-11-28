"""KPI-карточка новой главной панели с эквивалентом TMT, дельтой и sparkline."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QWidget

from app.ui import theme
from app.ui.dashboard.models import KpiValue
from app.ui.dashboard.widgets.sparkline import Sparkline
from app.ui.widgets import Card, money_str


class KpiCard(Card):
    """Карточка KPI без пересоздания виджетов при обновлении (через set_data)."""

    clicked = Signal()

    def __init__(
        self,
        title: str,
        accent_color: str,
        text_color: str,
        semantic_delta: bool = True,
        equiv_tooltip: str = "Resminamalaryň kursy boýunça ekwiwalent",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(margins=(14, 12, 14, 12), spacing=4)
        if parent is not None:
            self.setParent(parent)
        self._accent = accent_color
        self._text_color = text_color
        self._semantic_delta = semantic_delta
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        # Верхняя строка: цветная точка + заголовок + чип дельты
        top = QHBoxLayout()
        top.setSpacing(6)
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {accent_color}; font-size: 9pt; background: transparent;")
        self._title_lbl = QLabel(title)
        self._title_lbl.setStyleSheet(
            f"font-size: 9.2pt; font-weight: 600; color: {theme.MUTED}; background: transparent;"
        )
        self._delta_lbl = QLabel("")
        self._delta_lbl.setVisible(False)

        top.addWidget(dot)
        top.addWidget(self._title_lbl, 1)
        top.addWidget(self._delta_lbl)
        self.body.addLayout(top)

        # Средняя строка: главное число TMT + sparkline справа
        mid = QHBoxLayout()
        mid.setSpacing(8)
        self._main_lbl = QLabel("0.00 TMT")
        self._main_lbl.setToolTip(equiv_tooltip)
        self._main_lbl.setStyleSheet(
            f"font-size: 14.5pt; font-weight: 800; color: {text_color}; background: transparent;"
        )
        self._spark = Sparkline(color=accent_color, parent=self)
        self._spark.setVisible(False)
        mid.addWidget(self._main_lbl, 1)
        mid.addWidget(self._spark, 0, Qt.AlignmentFlag.AlignBottom)
        self.body.addLayout(mid)

        # Нижняя строка: нативные валюты USD | TMT
        self._sub_lbl = QLabel("$0.00  |  0.00 TMT")
        self._sub_lbl.setStyleSheet(
            f"font-size: 8.4pt; color: {theme.MUTED}; background: transparent;"
        )
        self.body.addWidget(self._sub_lbl)

    def set_title(self, title: str) -> None:
        self._title_lbl.setText(title)

    def set_data(self, kpi: KpiValue) -> None:
        m = kpi.current
        self._main_lbl.setText(f"{money_str(m.eq_tmt)} TMT")
        val_color = theme.DANGER if (kpi.key == "profit" and m.eq_tmt < 0) else self._text_color
        self._main_lbl.setStyleSheet(
            f"font-size: 14.5pt; font-weight: 800; color: {val_color}; background: transparent;"
        )
        self._sub_lbl.setText(f"${money_str(m.usd)}  |  {money_str(m.tmt)} TMT")

        if kpi.is_new:
            self._delta_lbl.setText("Täze")
            self._delta_lbl.setStyleSheet(
                f"background: {theme.SURFACE_SUBTLE}; color: {theme.MUTED}; "
                "border-radius: 9px; padding: 1px 7px; font-size: 8pt; font-weight: 700;"
            )
            self._delta_lbl.setToolTip("Öňki döwürde 0 bolupdy")
            self._delta_lbl.setVisible(True)
        elif kpi.delta_pct is not None:
            pct = kpi.delta_pct
            if pct > 0:
                txt = f"▲ +{pct}%"
                bg = theme.PROFIT_BG if self._semantic_delta else theme.SURFACE_SUBTLE
                fg = theme.PROFIT_TEXT if self._semantic_delta else theme.MUTED
            elif pct < 0:
                txt = f"▼ {pct}%"
                bg = theme.DANGER_BG if self._semantic_delta else theme.SURFACE_SUBTLE
                fg = theme.DANGER_TEXT if self._semantic_delta else theme.MUTED
            else:
                txt = "0%"
                bg = theme.SURFACE_SUBTLE
                fg = theme.MUTED
            self._delta_lbl.setText(txt)
            self._delta_lbl.setStyleSheet(
                f"background: {bg}; color: {fg}; "
                "border-radius: 9px; padding: 1px 7px; font-size: 8pt; font-weight: 700;"
            )
            prev_s = money_str(kpi.previous_eq_tmt or 0)
            self._delta_lbl.setToolTip(f"Öňki döwür bilen deňeşdirmede ({prev_s} TMT)")
            self._delta_lbl.setVisible(True)
        else:
            self._delta_lbl.setVisible(False)

        if len(kpi.sparkline) >= 2:
            self._spark.set_points(kpi.sparkline, color=self._accent)
            self._spark.setVisible(True)
        else:
            self._spark.setVisible(False)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)
