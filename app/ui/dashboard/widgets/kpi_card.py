"""Компактная KPI-карточка новой главной панели (под 5 карточек в ряд, детали — при наведении)."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from app.ui import theme
from app.ui.dashboard.models import KpiValue
from app.ui.dashboard.widgets.sparkline import Sparkline
from app.ui.widgets import Card, money_str


class KpiCard(Card):
    """Карточка KPI без пересоздания виджетов при обновлении (через set_data)."""

    clicked = Signal()
    quickActionClicked = Signal()

    def __init__(
        self,
        title: str,
        accent_color: str,
        text_color: str,
        semantic_delta: bool = True,
        invert_delta: bool = False,
        equiv_tooltip: str = "Resminamalaryň kursy boýunça ekwiwalent",
        quick_action_tooltip: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(margins=(12, 10, 12, 10), spacing=3)
        if parent is not None:
            self.setParent(parent)
        self._accent = accent_color
        self._text_color = text_color
        self._semantic_delta = semantic_delta
        self._invert_delta = invert_delta
        self._base_tooltip = equiv_tooltip
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        # Верхняя строка: цветная точка + заголовок + чип дельты + опциональная кнопка '+'
        top = QHBoxLayout()
        top.setSpacing(5)
        dot = QLabel("●")
        dot.setStyleSheet(f"color: {accent_color}; font-size: 8.2pt; background: transparent;")
        self._title_lbl = QLabel(title)
        self._title_lbl.setStyleSheet(
            f"font-size: 8.6pt; font-weight: 600; color: {theme.MUTED}; background: transparent;"
        )
        self._delta_lbl = QLabel("")
        self._delta_lbl.setVisible(False)

        top.addWidget(dot)
        top.addWidget(self._title_lbl, 1)
        top.addWidget(self._delta_lbl)

        self._quick_btn: QPushButton | None = None
        if quick_action_tooltip:
            btn = QPushButton("+")
            btn.setFixedSize(22, 22)
            btn.setAutoDefault(False)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setToolTip(quick_action_tooltip)
            btn.setStyleSheet(
                f"QPushButton {{ background: {theme.ACCENT_BG}; color: {theme.ACCENT}; "
                f"border: 1px solid #FDBA74; border-radius: 6px; padding: 0px; "
                "font-size: 11pt; font-weight: 800; }"
                f"QPushButton:hover {{ background: {theme.ACCENT}; color: {theme.WHITE}; }}"
            )
            btn.clicked.connect(self.quickActionClicked.emit)
            top.addWidget(btn)
            self._quick_btn = btn

        self.body.addLayout(top)

        # Средняя строка: главное число TMT + компактный sparkline справа
        mid = QHBoxLayout()
        mid.setSpacing(6)
        self._main_lbl = QLabel("0.00 TMT")
        self._main_lbl.setStyleSheet(
            f"font-size: 13pt; font-weight: 800; color: {text_color}; background: transparent;"
        )
        self._spark = Sparkline(color=accent_color, parent=self)
        self._spark.setFixedWidth(54)
        self._spark.setVisible(False)
        mid.addWidget(self._main_lbl, 1)
        mid.addWidget(self._spark, 0, Qt.AlignmentFlag.AlignBottom)
        self.body.addLayout(mid)

        # Компактная нижняя строка: либо USD | TMT, либо разбивка (IMEI • Ştuk)
        self._sub_lbl = QLabel("$0.00  •  0.00 TMT")
        self._sub_lbl.setStyleSheet(
            f"font-size: 8pt; color: {theme.MUTED}; background: transparent;"
        )
        self.body.addWidget(self._sub_lbl)

        self._custom_sub_text: str | None = None
        self._extra_tooltip: str = ""

    def set_title(self, title: str) -> None:
        self._title_lbl.setText(title)

    def set_split_line(self, text: str | None, tooltip: str = "") -> None:
        """Показывает компактную разбивку (например, IMEI • Ştuk) в нижней строке, а детали — в tooltip."""
        self._custom_sub_text = text
        self._extra_tooltip = tooltip
        if text:
            self._sub_lbl.setText(text)
            self._sub_lbl.setStyleSheet(
                f"font-size: 7.9pt; font-weight: 600; color: {theme.MUTED}; background: transparent;"
            )
        else:
            self._sub_lbl.setStyleSheet(
                f"font-size: 8pt; color: {theme.MUTED}; background: transparent;"
            )

    def set_data(self, kpi: KpiValue) -> None:
        m = kpi.current
        self._main_lbl.setText(f"{money_str(m.eq_tmt)} TMT")
        val_color = theme.DANGER if (kpi.key == "profit" and m.eq_tmt < 0) else self._text_color
        self._main_lbl.setStyleSheet(
            f"font-size: 13pt; font-weight: 800; color: {val_color}; background: transparent;"
        )

        native_str = f"${money_str(m.usd)} USD  |  {money_str(m.tmt)} TMT"
        if self._custom_sub_text:
            self._sub_lbl.setText(self._custom_sub_text)
        else:
            if m.usd > 0 and m.tmt > 0:
                self._sub_lbl.setText(f"${money_str(m.usd)}  •  {money_str(m.tmt)} TMT")
            elif m.usd > 0:
                self._sub_lbl.setText(f"${money_str(m.usd)} USD")
            else:
                self._sub_lbl.setText(f"{money_str(m.tmt)} TMT")

        tip_lines = [
            f"{self._title_lbl.text()}: {money_str(m.eq_tmt)} TMT",
            f"Walýutalar: {native_str}",
        ]
        if kpi.previous_eq_tmt is not None:
            tip_lines.append(f"Öňki döwür: {money_str(kpi.previous_eq_tmt)} TMT")
        if self._extra_tooltip:
            tip_lines.append(self._extra_tooltip)
        if self._base_tooltip:
            tip_lines.append(self._base_tooltip)
        self.setToolTip("\n".join(tip_lines))

        if kpi.is_new:
            self._delta_lbl.setText("Täze")
            self._delta_lbl.setStyleSheet(
                f"background: {theme.SURFACE_SUBTLE}; color: {theme.MUTED}; "
                "border-radius: 8px; padding: 1px 6px; font-size: 7.6pt; font-weight: 700;"
            )
            self._delta_lbl.setVisible(True)
        elif kpi.delta_pct is not None:
            pct = kpi.delta_pct
            if pct > 0:
                txt = f"▲ +{pct}%"
                good = not self._invert_delta
                bg = (theme.PROFIT_BG if good else theme.DANGER_BG) if self._semantic_delta else theme.SURFACE_SUBTLE
                fg = (theme.PROFIT_TEXT if good else theme.DANGER_TEXT) if self._semantic_delta else theme.MUTED
            elif pct < 0:
                txt = f"▼ {pct}%"
                good = self._invert_delta
                bg = (theme.PROFIT_BG if good else theme.DANGER_BG) if self._semantic_delta else theme.SURFACE_SUBTLE
                fg = (theme.PROFIT_TEXT if good else theme.DANGER_TEXT) if self._semantic_delta else theme.MUTED
            else:
                txt = "0%"
                bg = theme.SURFACE_SUBTLE
                fg = theme.MUTED
            self._delta_lbl.setText(txt)
            self._delta_lbl.setStyleSheet(
                f"background: {bg}; color: {fg}; "
                "border-radius: 8px; padding: 1px 6px; font-size: 7.6pt; font-weight: 700;"
            )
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
            if self._quick_btn is not None and self._quick_btn.geometry().contains(event.pos()):
                return
            self.clicked.emit()
        super().mousePressEvent(event)
