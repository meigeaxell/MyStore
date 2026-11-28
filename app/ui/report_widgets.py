"""Современные визуальные компоненты для вкладки Hasabatlar (в стиле Analitika paneli)."""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QWidget,
)

from app.ui import theme
from app.ui.widgets import Card

SEGMENT_PALETTE = (
    theme.SALES,
    theme.PURCHASES,
    theme.PROFIT,
    theme.TEAL,
    theme.WARN,
    "#7C3AED",
    "#94A3B8",
)


class ReportKpiCard(Card):
    """Компактная KPI-карточка для отчётов с семантической точкой, бейджем и подписью."""

    def __init__(
        self,
        title: str,
        accent_color: str = theme.NAVY,
        value_color: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(margins=(14, 10, 14, 10), spacing=3)
        if parent is not None:
            self.setParent(parent)
        self._accent = accent_color
        self._value_color = value_color or accent_color

        top = QHBoxLayout()
        top.setSpacing(6)
        self._dot = QLabel("●")
        self._dot.setStyleSheet(f"color: {accent_color}; font-size: 8.5pt; background: transparent;")
        self._title_lbl = QLabel(title)
        self._title_lbl.setStyleSheet(
            f"font-size: 9pt; font-weight: 600; color: {theme.MUTED}; background: transparent;"
        )
        self._badge_lbl = QLabel("")
        self._badge_lbl.setVisible(False)
        top.addWidget(self._dot)
        top.addWidget(self._title_lbl, 1)
        top.addWidget(self._badge_lbl)
        self.body.addLayout(top)

        self._val_lbl = QLabel("—")
        self._val_lbl.setStyleSheet(
            f"font-size: 13.5pt; font-weight: 800; color: {self._value_color}; background: transparent;"
        )
        self.body.addWidget(self._val_lbl)

        self._sub_lbl = QLabel("")
        self._sub_lbl.setStyleSheet(
            f"font-size: 8.2pt; color: {theme.MUTED}; background: transparent;"
        )
        self.body.addWidget(self._sub_lbl)

    def set_values(
        self,
        main_text: str,
        sub_text: str = "",
        badge_text: str = "",
        badge_bg: str = theme.SURFACE_SUBTLE,
        badge_fg: str = theme.MUTED,
        value_color: str | None = None,
    ) -> None:
        self._val_lbl.setText(main_text)
        vc = value_color or self._value_color
        self._val_lbl.setStyleSheet(
            f"font-size: 13.5pt; font-weight: 800; color: {vc}; background: transparent;"
        )
        self._sub_lbl.setText(sub_text)
        self._sub_lbl.setVisible(bool(sub_text))
        if badge_text:
            self._badge_lbl.setText(badge_text)
            self._badge_lbl.setStyleSheet(
                f"background: {badge_bg}; color: {badge_fg}; "
                "border-radius: 9px; padding: 1px 8px; font-size: 7.9pt; font-weight: 700;"
            )
            self._badge_lbl.setVisible(True)
        else:
            self._badge_lbl.setVisible(False)


class SegmentedBar(QFrame):
    """Современный сегментированный переключатель разделов (pill tabs)."""

    currentChanged = Signal(int)

    def __init__(self, labels: list[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("segmentedBar")
        self.setStyleSheet(
            f"QFrame#segmentedBar {{ background: {theme.SURFACE_SUBTLE}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 10px; }}"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(3, 3, 3, 3)
        row.setSpacing(3)

        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: list[QPushButton] = []

        for idx, text in enumerate(labels):
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(32)
            btn.clicked.connect(lambda _=False, i=idx: self._on_clicked(i))
            self._group.addButton(btn, idx)
            self._buttons.append(btn)
            row.addWidget(btn)

        self._current = 0
        if self._buttons:
            self._buttons[0].setChecked(True)
        self._apply_styles()

    def current_index(self) -> int:
        return self._current

    def set_current_index(self, idx: int, emit: bool = False) -> None:
        if 0 <= idx < len(self._buttons):
            self._current = idx
            self._buttons[idx].setChecked(True)
            self._apply_styles()
            if emit:
                self.currentChanged.emit(idx)

    def _on_clicked(self, idx: int) -> None:
        if idx == self._current:
            return
        self._current = idx
        self._apply_styles()
        self.currentChanged.emit(idx)

    def _apply_styles(self) -> None:
        for i, btn in enumerate(self._buttons):
            if i == self._current:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {theme.WHITE}; color: {theme.NAVY}; "
                    f"border: 1px solid {theme.BORDER}; border-radius: 8px; "
                    "padding: 0 14px; font-weight: 700; font-size: 9.2pt; }"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: {theme.MUTED}; "
                    "border: 0; border-radius: 8px; padding: 0 14px; "
                    "font-weight: 600; font-size: 9.2pt; }"
                    f"QPushButton:hover {{ color: {theme.NAVY}; }}"
                )


class _StackedStripPainter(QWidget):
    """Горизонтальная полоса распределения долей с закруглёнными сегментами."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._segments: list[tuple[float, str]] = []
        self.setFixedHeight(10)

    def set_segments(self, segments: list[tuple[float, str]]) -> None:
        self._segments = segments
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        p.setPen(Qt.PenStyle.NoPen)

        if not self._segments:
            p.setBrush(QColor(theme.SURFACE_SUBTLE))
            p.drawRoundedRect(QRectF(0.0, 0.0, w, h), 5.0, 5.0)
            p.end()
            return

        total = sum(v for v, _ in self._segments)
        if total <= 0:
            p.setBrush(QColor(theme.SURFACE_SUBTLE))
            p.drawRoundedRect(QRectF(0.0, 0.0, w, h), 5.0, 5.0)
            p.end()
            return

        gap = 2.0
        avail = max(10.0, w - gap * max(0, len(self._segments) - 1))
        x = 0.0
        for idx, (val, col) in enumerate(self._segments):
            seg_w = max(4.0, (val / total) * avail)
            if idx == len(self._segments) - 1:
                seg_w = max(4.0, w - x)
            p.setBrush(QColor(col))
            p.drawRoundedRect(QRectF(x, 0.0, seg_w, h), 4.0, 4.0)
            x += seg_w + gap
        p.end()


class CategoryBreakdownBar(Card):
    """Карточка распределения по категориям (полоса + компактная легенда с %)."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(margins=(14, 9, 14, 9), spacing=6)
        if parent is not None:
            self.setParent(parent)

        head = QHBoxLayout()
        head.setSpacing(8)
        self._title_lbl = QLabel(title)
        self._title_lbl.setStyleSheet(
            f"font-size: 9pt; font-weight: 700; color: {theme.NAVY}; background: transparent;"
        )
        self._right_lbl = QLabel("")
        self._right_lbl.setStyleSheet(
            f"font-size: 8.3pt; color: {theme.MUTED}; background: transparent;"
        )
        head.addWidget(self._title_lbl, 1)
        head.addWidget(self._right_lbl)
        self.body.addLayout(head)

        self._strip = _StackedStripPainter(self)
        self.body.addWidget(self._strip)

        self._legend_lbl = QLabel("")
        self._legend_lbl.setWordWrap(True)
        self._legend_lbl.setStyleSheet(
            f"font-size: 8.3pt; color: {theme.TEXT}; background: transparent;"
        )
        self.body.addWidget(self._legend_lbl)

    def set_items(
        self,
        items: list[tuple[str, float, str]],
        right_hint: str = "",
        empty_text: str = "Maglumat ýok",
    ) -> None:
        """items: [(label, numeric_weight, formatted_value), ...] (отсортированы по убыванию)."""
        self._right_lbl.setText(right_hint)
        positive = [(lbl, float(w), fmt) for lbl, w, fmt in items if float(w) > 0]
        if not positive:
            self._strip.set_segments([])
            self._legend_lbl.setText(f"<span style='color:{theme.MUTED}'>{empty_text}</span>")
            return

        # Группируем хвост после топ-5 в «Beýlekiler»
        top = positive[:5]
        rest = positive[5:]
        if rest:
            rest_sum = sum(w for _, w, _ in rest)
            top.append(("Beýlekiler", rest_sum, f"{rest_sum:,.0f}"))

        total = sum(w for _, w, _ in top)
        segs: list[tuple[float, str]] = []
        legend_parts: list[str] = []
        for idx, (lbl, w, fmt) in enumerate(top):
            col = SEGMENT_PALETTE[idx % len(SEGMENT_PALETTE)]
            segs.append((w, col))
            pct = round((w / total) * 100) if total > 0 else 0
            legend_parts.append(
                f"<span style='color:{col}; font-weight:800;'>●</span> "
                f"<b>{lbl}</b> {fmt} <span style='color:{theme.MUTED};'>({pct}%)</span>"
            )
        self._strip.set_segments(segs)
        self._legend_lbl.setText("&nbsp;&nbsp;&nbsp;&nbsp;".join(legend_parts))
