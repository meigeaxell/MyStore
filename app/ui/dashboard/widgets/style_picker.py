"""Визуальный переключатель стиля Главной панели (Klassiki vs Analitika) с векторным превью."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout, QWidget

from app.ui import theme


class _DashboardPreviewCanvas(QWidget):
    """Чёткое векторное мини-превью интерфейса (отлично масштабируется на любом DPI Windows)."""

    def __init__(self, variant: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._variant = variant  # "classic" | "analytics"
        self.setMinimumSize(220, 118)
        self.setFixedHeight(124)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())

        # Рамка мини-экрана
        frame = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
        p.setPen(QPen(QColor(theme.BORDER_STRONG), 1.0))
        p.setBrush(QColor(theme.BG))
        p.drawRoundedRect(frame, 8.0, 8.0)

        # Мини-сайдбар слева
        rail_w = 18.0
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.WHITE))
        p.drawRoundedRect(QRectF(2.0, 2.0, rail_w, h - 4.0), 6.0, 6.0)
        p.setBrush(QColor(theme.SALES))
        p.drawRoundedRect(QRectF(6.0, 9.0, 10.0, 10.0), 3.0, 3.0)
        p.setBrush(QColor("#CBD5E1"))
        for idx in range(4):
            p.drawRoundedRect(QRectF(7.0, 25.0 + idx * 14.0, 8.0, 8.0), 2.5, 2.5)

        # Рабочая область справа от сайдбара
        cx = rail_w + 8.0
        cw = w - cx - 7.0
        if self._variant == "classic":
            self._paint_classic(p, cx, cw, h)
        else:
            self._paint_analytics(p, cx, cw, h)

        p.end()

    @staticmethod
    def _paint_classic(p: QPainter, x: float, cw: float, h: float) -> None:
        # 1. 4 яркие цветные карточки сверху
        gap = 5.0
        card_w = (cw - gap * 3.0) / 4.0
        y = 8.0
        colors = (theme.ACCENT, theme.NAVY, theme.TEAL, theme.BLUE)
        for i, col in enumerate(colors):
            rc = QRectF(x + i * (card_w + gap), y, card_w, 22.0)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(col))
            p.drawRoundedRect(rc, 4.5, 4.5)
            p.setBrush(QColor(255, 255, 255, 195))
            p.drawRoundedRect(QRectF(rc.left() + 4, rc.top() + 5, card_w * 0.55, 3.5), 1.5, 1.5)
            p.drawRoundedRect(QRectF(rc.left() + 4, rc.top() + 12, card_w * 0.72, 5.0), 2.0, 2.0)

        # 2. 2 широкие карточки KPI (Peýda + Kassa)
        y2 = 35.0
        kpi_w = (cw - gap) / 2.0
        for i, accent in enumerate((theme.GREEN, theme.NAVY)):
            rc = QRectF(x + i * (kpi_w + gap), y2, kpi_w, 18.0)
            p.setPen(QPen(QColor(theme.BORDER), 0.8))
            p.setBrush(QColor(theme.WHITE))
            p.drawRoundedRect(rc, 4.5, 4.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(accent))
            p.drawRoundedRect(QRectF(rc.left() + 5, rc.top() + 6, kpi_w * 0.48, 5.5), 2.0, 2.0)

        # 3. Низ: BarChart слева (60%) + Soňky amallar справа (40%)
        y3 = 58.0
        bh = h - y3 - 7.0
        left_w = cw * 0.58
        right_w = cw - left_w - gap

        # Карточка графика
        gr = QRectF(x, y3, left_w, bh)
        p.setPen(QPen(QColor(theme.BORDER), 0.8))
        p.setBrush(QColor(theme.WHITE))
        p.drawRoundedRect(gr, 5.0, 5.0)
        bar_heights = (0.35, 0.60, 0.45, 0.85, 0.52, 0.72, 0.40)
        slot = (left_w - 14.0) / len(bar_heights)
        for i, ratio in enumerate(bar_heights):
            b_h = (bh - 16.0) * ratio
            bx = gr.left() + 7.0 + i * slot + 1.5
            by = gr.bottom() - 6.0 - b_h
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.ACCENT_SOFT))
            p.drawRoundedRect(QRectF(bx, by - 3.0, max(4.0, slot - 4.0), b_h + 3.0), 2.0, 2.0)
            p.setBrush(QColor(theme.ACCENT))
            p.drawRoundedRect(QRectF(bx, by + b_h * 0.25, max(4.0, slot - 4.0), b_h * 0.75), 2.0, 2.0)

        # Правая карточка (список операций)
        rr = QRectF(x + left_w + gap, y3, right_w, bh)
        p.setPen(QPen(QColor(theme.BORDER), 0.8))
        p.setBrush(QColor(theme.WHITE))
        p.drawRoundedRect(rr, 5.0, 5.0)
        p.setPen(Qt.PenStyle.NoPen)
        for row_i in range(4):
            ry = rr.top() + 8.0 + row_i * 11.5
            if ry + 5.0 > rr.bottom() - 4.0:
                break
            p.setBrush(QColor("#E2E8F0"))
            p.drawRoundedRect(QRectF(rr.left() + 6, ry, right_w * 0.52, 4.5), 2.0, 2.0)
            p.setBrush(QColor(theme.ACCENT_SOFT))
            p.drawRoundedRect(QRectF(rr.right() - 24, ry, 18.0, 4.5), 2.0, 2.0)

    @staticmethod
    def _paint_analytics(p: QPainter, x: float, cw: float, h: float) -> None:
        gap = 5.0
        # 1. 4 белые KPI-карточки со спарклайнами
        card_w = (cw - gap * 3.0) / 4.0
        y = 8.0
        kpi_colors = (theme.SALES, theme.PROFIT, theme.PURCHASES, theme.NAVY)
        for i, col in enumerate(kpi_colors):
            rc = QRectF(x + i * (card_w + gap), y, card_w, 22.0)
            p.setPen(QPen(QColor(theme.BORDER), 0.8))
            p.setBrush(QColor(theme.WHITE))
            p.drawRoundedRect(rc, 4.5, 4.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(col))
            p.drawEllipse(QPointF(rc.left() + 5.5, rc.top() + 6.0), 2.2, 2.2)
            p.drawRoundedRect(QRectF(rc.left() + 4.5, rc.top() + 11.5, card_w * 0.48, 4.5), 1.8, 1.8)
            # Мини-спарклайн справа
            if i < 3:
                sp = QPainterPath()
                sx0 = rc.right() - card_w * 0.36
                sy0 = rc.bottom() - 5.0
                sp.moveTo(sx0, sy0)
                sp.lineTo(sx0 + 5.0, sy0 - 4.0)
                sp.lineTo(sx0 + 9.0, sy0 - 1.5)
                sp.lineTo(sx0 + 14.0, sy0 - 7.0)
                p.setPen(QPen(QColor(col), 1.3))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPath(sp)

        # 2. Главный ряд: Календарь Heatmap слева (58%) + Top-5 зелёные полосы справа (42%)
        y2 = 35.0
        mid_h = 52.0
        left_w = cw * 0.58
        right_w = cw - left_w - gap

        cal = QRectF(x, y2, left_w, mid_h)
        p.setPen(QPen(QColor(theme.BORDER), 0.8))
        p.setBrush(QColor(theme.WHITE))
        p.drawRoundedRect(cal, 5.0, 5.0)
        # Сетка 7×4 ячеек тепловой карты
        cols, rows = 7, 4
        cgap = 2.5
        cell_w = (left_w - 12.0 - cgap * (cols - 1)) / cols
        cell_h = (mid_h - 14.0 - cgap * (rows - 1)) / rows
        heat_pattern = (
            0, 0, 1, 0, 2, 1, 0,
            0, 2, 1, 0, 3, 2, 1,
            1, 0, 2, 4, 2, 1, 0,
            0, 3, 2, 1, 4, 0, 0,
        )
        p.setPen(Qt.PenStyle.NoPen)
        for idx, lv in enumerate(heat_pattern):
            r, c = divmod(idx, cols)
            rx = cal.left() + 6.0 + c * (cell_w + cgap)
            ry = cal.top() + 8.0 + r * (cell_h + cgap)
            p.setBrush(QColor(theme.HEAT_SCALE[lv]))
            p.drawRoundedRect(QRectF(rx, ry, cell_w, cell_h), 2.0, 2.0)

        # Карточка Top-5 справа
        top = QRectF(x + left_w + gap, y2, right_w, mid_h)
        p.setPen(QPen(QColor(theme.BORDER), 0.8))
        p.setBrush(QColor(theme.WHITE))
        p.drawRoundedRect(top, 5.0, 5.0)
        p.setPen(Qt.PenStyle.NoPen)
        for idx, frac in enumerate((0.88, 0.66, 0.54, 0.42, 0.30)):
            ty = top.top() + 7.5 + idx * 8.4
            p.setBrush(QColor(theme.SURFACE_SUBTLE))
            p.drawRoundedRect(QRectF(top.left() + 6, ty, right_w - 12, 4.0), 1.8, 1.8)
            p.setBrush(QColor(theme.PROFIT))
            p.drawRoundedRect(QRectF(top.left() + 6, ty, (right_w - 12) * frac, 4.0), 1.8, 1.8)

        # 3. Нижний ряд: 3 аналитические карточки (Runway / Doňan / Meýilnama)
        y3 = y2 + mid_h + 5.0
        bh = h - y3 - 7.0
        bw = (cw - gap * 2.0) / 3.0
        bot_accents = (theme.DANGER, theme.WARN, theme.PROFIT)
        for i, col in enumerate(bot_accents):
            rc = QRectF(x + i * (bw + gap), y3, bw, bh)
            p.setPen(QPen(QColor(theme.BORDER), 0.8))
            p.setBrush(QColor(theme.WHITE))
            p.drawRoundedRect(rc, 4.5, 4.5)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(col))
            p.drawRoundedRect(QRectF(rc.left() + 5, rc.top() + 6, bw * 0.55, 4.5), 2.0, 2.0)
            p.setBrush(QColor("#E2E8F0"))
            p.drawRoundedRect(QRectF(rc.left() + 5, rc.top() + 14, bw * 0.75, 3.5), 1.5, 1.5)


class DashboardStyleCard(QFrame):
    """Кликабельная карточка выбора стиля Главной панели с превью."""

    clicked = Signal()

    def __init__(
        self,
        variant: str,
        title: str,
        description: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._selected = False
        self.setObjectName("dashStyleCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(8)

        self._preview = _DashboardPreviewCanvas(variant, self)
        lay.addWidget(self._preview)

        head = QHBoxLayout()
        head.setSpacing(6)
        self._title_lbl = QLabel(title)
        self._title_lbl.setStyleSheet(
            f"font-size: 10.2pt; font-weight: 800; color: {theme.NAVY}; background: transparent;"
        )
        self._badge = QLabel("Saýlanan")
        self._badge.setStyleSheet(
            f"background: {theme.SALES}; color: {theme.WHITE}; "
            "border-radius: 9px; padding: 2px 8px; font-size: 7.8pt; font-weight: 700;"
        )
        head.addWidget(self._title_lbl, 1)
        head.addWidget(self._badge)
        lay.addLayout(head)

        desc = QLabel(description)
        desc.setWordWrap(True)
        desc.setStyleSheet(f"font-size: 8.5pt; color: {theme.MUTED}; background: transparent;")
        lay.addWidget(desc)

        self.set_selected(False)

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self._badge.setVisible(self._selected)
        if self._selected:
            self.setStyleSheet(
                f"QFrame#dashStyleCard {{ background: #FFF9F3; "
                f"border: 2px solid {theme.SALES}; border-radius: 12px; }}"
            )
        else:
            self.setStyleSheet(
                f"QFrame#dashStyleCard {{ background: {theme.WHITE}; "
                f"border: 1.5px solid {theme.BORDER}; border-radius: 12px; }}"
                f"QFrame#dashStyleCard:hover {{ background: {theme.SURFACE_ALT}; "
                f"border: 1.5px solid {theme.BORDER_STRONG}; }}"
            )

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class DashboardStylePicker(QWidget):
    """Две визуальные карточки выбора: Klassiki panel vs Analitika paneli."""

    modeSelected = Signal(bool)  # True = Analitika (new), False = Klassiki (legacy)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._use_new = False

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(14)

        self.classic_card = DashboardStyleCard(
            variant="classic",
            title="Klassiki panel",
            description="Yksym görnüş: reňkli kartoçkalar, 2D zumly sütün grafigi we soňky amallar sanawy.",
            parent=self,
        )
        self.analytics_card = DashboardStyleCard(
            variant="analytics",
            title="Analitika paneli",
            description="Aýlyk kalendar kartasy, sparkline KPI, Top-5 peýda, galyndy çaklamasy we aýlyk meýilnama.",
            parent=self,
        )

        self.classic_card.clicked.connect(lambda: self._select(False, emit=True))
        self.analytics_card.clicked.connect(lambda: self._select(True, emit=True))

        row.addWidget(self.classic_card, 1)
        row.addWidget(self.analytics_card, 1)
        self._select(False, emit=False)

    def is_new_selected(self) -> bool:
        return self._use_new

    def set_use_new(self, use_new: bool) -> None:
        self._select(bool(use_new), emit=False)

    def _select(self, use_new: bool, emit: bool) -> None:
        changed = self._use_new != use_new
        self._use_new = use_new
        self.classic_card.set_selected(not use_new)
        self.analytics_card.set_selected(use_new)
        if emit and changed:
            self.modeSelected.emit(use_new)
