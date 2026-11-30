"""Бизнес-карточки новой главной панели: Top-5, Runway, SlowStock, Plan, Alert, StatusStrip."""

from __future__ import annotations

from decimal import Decimal

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from app.ui import theme
from app.ui.dashboard.models import (
    ZERO,
    DashboardData,
    GoalProgress,
    PlanProgress,
    RunwayRow,
    SlowStock,
    TopRow,
)
from app.ui.icons import make_icon
from app.ui.widgets import Card, make_button, money_str


class AlertBanner(QFrame):
    """Баннер критического остатка (только позиции с остатком 0), закрывается на сессию."""

    orderClicked = Signal()
    allItemsClicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dismissed = False
        self.setObjectName("dangerBanner")
        self.setStyleSheet(
            f"QFrame#dangerBanner {{ background: {theme.DANGER_BG}; "
            f"border: 1px solid {theme.DANGER_BORDER}; border-radius: 10px; }}"
        )
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 8, 12, 8)
        row.setSpacing(10)

        icon_lbl = QLabel()
        icon_lbl.setPixmap(make_icon("warning", theme.DANGER, 18).pixmap(18, 18))
        row.addWidget(icon_lbl)

        self._msg_lbl = QLabel("")
        self._msg_lbl.setStyleSheet(f"color: {theme.DANGER_TEXT}; font-weight: 700;")
        row.addWidget(self._msg_lbl, 1)

        order_btn = make_button("Sargyt et", "primary")
        order_btn.setFixedHeight(28)
        order_btn.clicked.connect(self.orderClicked.emit)
        row.addWidget(order_btn)

        all_btn = make_button("Ähli harytlar", "ghost")
        all_btn.setFixedHeight(28)
        all_btn.clicked.connect(self.allItemsClicked.emit)
        row.addWidget(all_btn)

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(26, 26)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setToolTip("Bu sessiýa üçin gizle")
        close_btn.setStyleSheet(
            f"QPushButton {{ background: transparent; border: 0; color: {theme.DANGER_TEXT}; font-weight: 700; }}"
            "QPushButton:hover { background: rgba(180,35,24,0.10); border-radius: 6px; }"
        )
        close_btn.clicked.connect(self._dismiss)
        row.addWidget(close_btn)
        self.setVisible(False)

    def _dismiss(self) -> None:
        self._dismissed = True
        self.setVisible(False)

    def set_items(self, critical_items: list[dict]) -> None:
        if self._dismissed or not critical_items:
            self.setVisible(False)
            return
        first_name = critical_items[0].get("name", "Haryt")
        if len(critical_items) == 1:
            self._msg_lbl.setText(f"«{first_name}» sklada gutardy (0 sany)")
        else:
            self._msg_lbl.setText(
                f"«{first_name}» we ýene {len(critical_items) - 1} haryt sklada gutardy (0 sany)"
            )
        self.setVisible(True)


class StoreStatusStrip(Card):
    """Компактная полоса: Simurg, Üpjün edijiler, Sklad jemi baha, Sklad häzir."""

    simurgClicked = Signal()
    suppliersClicked = Signal()
    stockValuationClicked = Signal()
    stockClicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(margins=(14, 9, 14, 9), spacing=0)
        if parent is not None:
            self.setParent(parent)

        row = QHBoxLayout()
        row.setSpacing(10)

        self._sim_box, self._sim_val, self._sim_sub = self._make_tile(
            "Simurg bergisi →", theme.ACCENT_BG, "#FDBA74", theme.SALES_TEXT, self.simurgClicked
        )
        self._sup_box, self._sup_val, self._sup_sub = self._make_tile(
            "Üpjün edijilere bergi →", theme.SURFACE_SUBTLE, theme.BORDER, theme.TEXT, self.suppliersClicked
        )
        self._val_box, self._val_val, self._val_sub = self._make_tile(
            "Sklad jemi baha →", theme.PURCHASES_BG, "#BFDBFE", theme.PURCHASES, self.stockValuationClicked
        )
        self._inv_box, self._inv_val, self._inv_sub = self._make_tile(
            "Sklad häzir →", theme.SURFACE_SUBTLE, theme.BORDER, theme.TEXT, self.stockClicked
        )

        for box in (self._sim_box, self._sup_box, self._val_box, self._inv_box):
            row.addWidget(box, 1)

        self.body.addLayout(row)

    @staticmethod
    def _make_tile(title: str, bg: str, border: str, val_color: str, sig) -> tuple[QFrame, QLabel, QLabel]:
        box = QFrame()
        box.setCursor(Qt.CursorShape.PointingHandCursor)
        box.setStyleSheet(
            f"QFrame {{ background: {bg}; border: 1px solid {border}; border-radius: 9px; }}"
        )
        lay = QVBoxLayout(box)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(1)
        t = QLabel(title)
        t.setStyleSheet(f"font-size: 8.2pt; font-weight: 600; color: {theme.MUTED}; background: transparent; border: 0;")
        v = QLabel("—")
        v.setStyleSheet(f"font-size: 10.5pt; font-weight: 800; color: {val_color}; background: transparent; border: 0;")
        s = QLabel("")
        s.setStyleSheet(f"font-size: 7.9pt; color: {theme.MUTED}; background: transparent; border: 0;")
        lay.addWidget(t)
        lay.addWidget(v)
        lay.addWidget(s)

        def _on_press(ev, _sig=sig):
            if ev.button() == Qt.MouseButton.LeftButton:
                _sig.emit()

        box.mousePressEvent = _on_press  # type: ignore[method-assign]
        return box, v, s

    def set_data(self, data: DashboardData) -> None:
        sim = data.simurg
        tot = sim["total_debt"]
        rdy = sim["ready_amount"]
        has_sim = tot["USD"] > ZERO or tot["TMT"] > ZERO
        self._sim_val.setText(f"${money_str(tot['USD'])}  |  {money_str(tot['TMT'])} TMT")
        self._sim_sub.setText(
            f"Taýýar (≥5g): {money_str(rdy['TMT'])} TMT • {sim['total_items_count']} enjam"
            if has_sim
            else "Açyk Simurg bergisi ýok"
        )
        if has_sim:
            self._sim_box.setStyleSheet(
                f"QFrame {{ background: {theme.ACCENT_BG}; border: 1px solid #FDBA74; border-radius: 9px; }}"
            )
            self._sim_val.setStyleSheet(
                f"font-size: 10.5pt; font-weight: 800; color: {theme.SALES_TEXT}; background: transparent; border: 0;"
            )
        else:
            self._sim_box.setStyleSheet(
                f"QFrame {{ background: {theme.SURFACE_SUBTLE}; border: 1px solid {theme.BORDER}; border-radius: 9px; }}"
            )
            self._sim_val.setStyleSheet(
                f"font-size: 10.5pt; font-weight: 800; color: {theme.MUTED}; background: transparent; border: 0;"
            )

        # Поставщики: красный ТОЛЬКО если долг > 0, иначе нейтральный (D2)
        sp = data.debts["supplier_payables"]
        has_sup = sp["USD"] > ZERO or sp["TMT"] > ZERO
        self._sup_val.setText(f"${money_str(sp['USD'])}  |  {money_str(sp['TMT'])} TMT")
        self._sup_sub.setText("Tölenmeli bergi bar" if has_sup else "Bergi ýok")
        if has_sup:
            self._sup_box.setStyleSheet(
                f"QFrame {{ background: {theme.DANGER_BG}; border: 1px solid {theme.DANGER_BORDER}; border-radius: 9px; }}"
            )
            self._sup_val.setStyleSheet(
                f"font-size: 10.5pt; font-weight: 800; color: {theme.DANGER_TEXT}; background: transparent; border: 0;"
            )
        else:
            self._sup_box.setStyleSheet(
                f"QFrame {{ background: {theme.SURFACE_SUBTLE}; border: 1px solid {theme.BORDER}; border-radius: 9px; }}"
            )
            self._sup_val.setStyleSheet(
                f"font-size: 10.5pt; font-weight: 800; color: {theme.MUTED}; background: transparent; border: 0;"
            )

        sv = data.stock_val
        self._val_val.setText(f"${money_str(sv['total_in_usd'])}  |  {money_str(sv['total_in_tmt'])} TMT")
        self._val_sub.setText(f"{sv['total_units']} sany ({sv['devices_count']} enjam • {sv['accessories_count']} ştuk)")

        self._inv_val.setText(f"{data.new_phones} täze  •  {data.used_phones} B/U")
        self._inv_sub.setText(f"Aksessuarlar: {data.accessories} sany")


class TopProductsCard(Card):
    """Карточка «Peýda boýunça Top-5» с переключателем Harytlar | Brendler."""

    rowClicked = Signal(object)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(margins=(14, 12, 14, 12), spacing=8)
        if parent is not None:
            self.setParent(parent)
        self._mode = "products"
        self._data: DashboardData | None = None
        self._item_filter = "all"

        head = QHBoxLayout()
        head.setSpacing(6)
        title = QLabel("Peýda boýunça Top-5")
        title.setObjectName("cardTitle")
        head.addWidget(title, 1)

        grp = QButtonGroup(self)
        self._prod_btn = QPushButton("Harytlar")
        self._brand_btn = QPushButton("Brendler")
        for btn, m in ((self._prod_btn, "products"), (self._brand_btn, "brands")):
            btn.setObjectName("chip")
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _=False, mode=m: self._set_mode(mode))
            grp.addButton(btn)
            head.addWidget(btn)
        self._prod_btn.setChecked(True)
        self.body.addLayout(head)

        # 5 фиксированных строк (не пересоздаются при set_data!)
        self._row_widgets: list[tuple[QWidget, QLabel, QLabel, QLabel, QProgressBar]] = []
        for _ in range(5):
            w = QWidget()
            w.setCursor(Qt.CursorShape.PointingHandCursor)
            v = QVBoxLayout(w)
            v.setContentsMargins(0, 2, 0, 2)
            v.setSpacing(3)
            top_l = QHBoxLayout()
            top_l.setSpacing(6)
            name_l = QLabel("")
            name_l.setStyleSheet(f"font-weight: 700; font-size: 9pt; color: {theme.TEXT};")
            val_l = QLabel("")
            val_l.setStyleSheet(f"font-weight: 700; font-size: 9pt; color: {theme.PROFIT_TEXT};")
            top_l.addWidget(name_l, 1)
            top_l.addWidget(val_l)
            v.addLayout(top_l)

            sub_l = QLabel("")
            sub_l.setStyleSheet(f"font-size: 7.9pt; color: {theme.MUTED};")
            v.addWidget(sub_l)

            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setTextVisible(False)
            bar.setFixedHeight(5)
            bar.setStyleSheet(
                f"QProgressBar {{ background: {theme.SURFACE_SUBTLE}; border: 0; border-radius: 2px; }}"
                f"QProgressBar::chunk {{ background: {theme.PROFIT}; border-radius: 2px; }}"
            )
            v.addWidget(bar)
            w.setVisible(False)
            self.body.addWidget(w)
            self._row_widgets.append((w, name_l, sub_l, val_l, bar))

        self._empty_lbl = QLabel("Bu döwürde peýdaly satyş ýok")
        self._empty_lbl.setObjectName("mutedText")
        self._empty_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_lbl.setVisible(False)
        self.body.addWidget(self._empty_lbl)

        self.body.addStretch(1)
        self._footer_lbl = QLabel("")
        self._footer_lbl.setStyleSheet(
            f"font-size: 8.3pt; font-weight: 600; color: {theme.MUTED}; padding-top: 4px; "
            f"border-top: 1px solid {theme.BORDER};"
        )
        self.body.addWidget(self._footer_lbl)

    def _set_mode(self, mode: str) -> None:
        if mode != self._mode:
            self._mode = mode
            self._render()

    def set_data(self, data: DashboardData, item_filter: str = "all") -> None:
        self._data = data
        self._item_filter = item_filter
        self._render()

    def _render(self) -> None:
        if self._data is None:
            return
        rows: list[TopRow] = (
            self._data.top_products_by_filter.get(self._item_filter, [])
            if self._mode == "products"
            else self._data.top_brands_by_filter.get(self._item_filter, [])
        )
        tot_period = self._data.period_profit_by_filter.get(self._item_filter, ZERO)
        max_val = max((r.profit_eq_tmt for r in rows), default=Decimal("1.00"))

        self._empty_lbl.setVisible(len(rows) == 0)
        for i, (w, name_l, sub_l, val_l, bar) in enumerate(self._row_widgets):
            if i < len(rows):
                r = rows[i]
                name_l.setText(f"{i + 1}. {r.name}")
                sub_l.setText(r.subtitle or f"{r.units_sold} sany")
                val_l.setText(f"+{money_str(r.profit_eq_tmt)} TMT")
                pct_bar = int(min(100, (r.profit_eq_tmt / max_val) * 100)) if max_val > ZERO else 0
                bar.setValue(max(4, pct_bar))
                w.setVisible(True)
            else:
                w.setVisible(False)

        if rows:
            top_sum = sum((r.profit_eq_tmt for r in rows), ZERO)
            top_pct = round((top_sum / tot_period) * 100) if tot_period > ZERO else 0
            self._footer_lbl.setText(f"Jemi top-5: {money_str(top_sum)} TMT ({top_pct}% peýdanyň)")
            self._footer_lbl.setVisible(True)
        else:
            self._footer_lbl.setVisible(False)


class StockRunwayCard(Card):
    """Карточка «Näçe güne ýeter» (прогноз остатков по темпу продаж)."""

    orderClicked = Signal()
    allItemsClicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(margins=(14, 12, 14, 12), spacing=7)
        if parent is not None:
            self.setParent(parent)

        head = QHBoxLayout()
        title = QLabel("Näçe güne ýeter")
        title.setObjectName("cardTitle")
        head.addWidget(title, 1)
        all_btn = make_button("Ählisi →", "link")
        all_btn.clicked.connect(self.allItemsClicked.emit)
        head.addWidget(all_btn)
        self.body.addLayout(head)

        self._rows_ui: list[tuple[QWidget, QLabel, QLabel, QLabel, QProgressBar]] = []
        for _ in range(4):
            w = QWidget()
            v = QVBoxLayout(w)
            v.setContentsMargins(0, 1, 0, 1)
            v.setSpacing(3)
            top = QHBoxLayout()
            n_l = QLabel("")
            n_l.setStyleSheet(f"font-weight: 700; font-size: 8.9pt; color: {theme.TEXT};")
            chip = QLabel("")
            top.addWidget(n_l, 1)
            top.addWidget(chip)
            v.addLayout(top)
            s_l = QLabel("")
            s_l.setStyleSheet(f"font-size: 7.8pt; color: {theme.MUTED};")
            v.addWidget(s_l)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setTextVisible(False)
            bar.setFixedHeight(5)
            v.addWidget(bar)
            w.setVisible(False)
            self.body.addWidget(w)
            self._rows_ui.append((w, n_l, s_l, chip, bar))

        self._empty_lbl = QLabel("Ähli harytlaryň galyndysy ýeterlik")
        self._empty_lbl.setObjectName("mutedText")
        self._empty_lbl.setVisible(False)
        self.body.addWidget(self._empty_lbl)

        self.body.addStretch(1)
        order_btn = make_button("Sargyt düz (Alyşlar)", "ghost")
        order_btn.setFixedHeight(30)
        order_btn.clicked.connect(self.orderClicked.emit)
        self.body.addWidget(order_btn)

    def set_data(self, rows: list[RunwayRow]) -> None:
        self._empty_lbl.setVisible(len(rows) == 0)
        for i, (w, n_l, s_l, chip, bar) in enumerate(self._rows_ui):
            if i < len(rows):
                r = rows[i]
                n_l.setText(r.name)
                s_l.setText(f"Galyndy: {r.stock_qty} sany • {r.subtitle}" if r.subtitle else f"Galyndy: {r.stock_qty} sany")
                if r.status == "out":
                    chip_txt, bg, fg, bar_c, bar_v = "gutardy", theme.DANGER_BG, theme.DANGER_TEXT, theme.DANGER, 2
                elif r.status == "critical":
                    chip_txt, bg, fg, bar_c, bar_v = f"≈ {r.days_left} gün", theme.DANGER_BG, theme.DANGER_TEXT, theme.DANGER, max(6, min(100, int((r.days_left or 1) / 14 * 100)))
                elif r.status == "warn":
                    chip_txt, bg, fg, bar_c, bar_v = f"≈ {r.days_left} gün", theme.WARN_BG, theme.WARN_TEXT, theme.WARN, max(12, min(100, int((r.days_left or 1) / 14 * 100)))
                elif r.status == "ok":
                    chip_txt, bg, fg, bar_c, bar_v = f"≈ {r.days_left} gün", theme.PROFIT_BG, theme.PROFIT_TEXT, theme.PROFIT, min(100, int((r.days_left or 14) / 14 * 100))
                else:
                    chip_txt, bg, fg, bar_c, bar_v = "satyş ýok", theme.SURFACE_SUBTLE, theme.MUTED, theme.BORDER_STRONG, 15

                chip.setText(chip_txt)
                chip.setStyleSheet(
                    f"background: {bg}; color: {fg}; border-radius: 8px; padding: 1px 7px; font-size: 7.8pt; font-weight: 700;"
                )
                bar.setStyleSheet(
                    f"QProgressBar {{ background: {theme.SURFACE_SUBTLE}; border: 0; border-radius: 2px; }}"
                    f"QProgressBar::chunk {{ background: {bar_c}; border-radius: 2px; }}"
                )
                bar.setValue(bar_v)
                w.setVisible(True)
            else:
                w.setVisible(False)


class SlowStockCard(Card):
    """Карточка «Doňan harytlar» (залежавшийся товар и замороженные деньги)."""

    allItemsClicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(margins=(14, 12, 14, 12), spacing=7)
        if parent is not None:
            self.setParent(parent)

        head = QHBoxLayout()
        title = QLabel("Doňan harytlar")
        title.setObjectName("cardTitle")
        head.addWidget(title, 1)
        all_btn = make_button("Sklad →", "link")
        all_btn.clicked.connect(self.allItemsClicked.emit)
        head.addWidget(all_btn)
        self.body.addLayout(head)

        self._summary_lbl = QLabel("Doňdurylan: 0.00 TMT")
        self._summary_lbl.setStyleSheet(
            f"font-size: 11pt; font-weight: 800; color: {theme.WARN_TEXT}; "
            f"background: {theme.WARN_BG}; border-radius: 8px; padding: 5px 9px;"
        )
        self.body.addWidget(self._summary_lbl)

        self._rows_ui: list[tuple[QWidget, QLabel, QLabel, QLabel]] = []
        for _ in range(3):
            w = QWidget()
            h = QHBoxLayout(w)
            h.setContentsMargins(0, 2, 0, 2)
            col = QVBoxLayout()
            col.setSpacing(1)
            n_l = QLabel("")
            n_l.setStyleSheet(f"font-weight: 700; font-size: 8.8pt; color: {theme.TEXT};")
            s_l = QLabel("")
            s_l.setStyleSheet(f"font-size: 7.8pt; color: {theme.MUTED};")
            col.addWidget(n_l)
            col.addWidget(s_l)
            v_l = QLabel("")
            v_l.setStyleSheet(f"font-weight: 700; font-size: 8.8pt; color: {theme.NAVY};")
            h.addLayout(col, 1)
            h.addWidget(v_l)
            w.setVisible(False)
            self.body.addWidget(w)
            self._rows_ui.append((w, n_l, s_l, v_l))

        self._empty_lbl = QLabel("Doňan haryt ýok")
        self._empty_lbl.setObjectName("mutedText")
        self._empty_lbl.setVisible(False)
        self.body.addWidget(self._empty_lbl)
        self.body.addStretch(1)

    def set_data(self, slow: SlowStock) -> None:
        if slow.total_count == 0:
            self._summary_lbl.setText(f"≥{slow.threshold_days} gün satylmadyk ýok")
            self._summary_lbl.setStyleSheet(
                f"font-size: 9.5pt; font-weight: 700; color: {theme.PROFIT_TEXT}; "
                f"background: {theme.PROFIT_BG}; border-radius: 8px; padding: 5px 9px;"
            )
            self._empty_lbl.setVisible(True)
        else:
            self._summary_lbl.setText(
                f"Doňdurylan: {money_str(slow.total_frozen_tmt)} TMT ({slow.total_count} haryt)"
            )
            self._summary_lbl.setStyleSheet(
                f"font-size: 10.2pt; font-weight: 800; color: {theme.WARN_TEXT}; "
                f"background: {theme.WARN_BG}; border-radius: 8px; padding: 5px 9px;"
            )
            self._empty_lbl.setVisible(False)

        for i, (w, n_l, s_l, v_l) in enumerate(self._rows_ui):
            if i < len(slow.rows):
                r = slow.rows[i]
                n_l.setText(r.name)
                s_l.setText(f"{r.age_days} gün • {r.subtitle}" if r.subtitle else f"{r.age_days} gün")
                v_l.setText(f"{money_str(r.frozen_tmt)} TMT")
                w.setVisible(True)
            else:
                w.setVisible(False)


class _PlanBarWidget(QWidget):
    """Полоса прогресса плана с вертикальной меткой ожидаемого темпа на сегодня."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._progress_pct = 0
        self._expected_pct = 0
        self._on_track = True
        self.setFixedHeight(16)

    def set_values(self, progress_pct: int, expected_pct: int, on_track: bool) -> None:
        self._progress_pct = max(0, progress_pct)
        self._expected_pct = max(0, min(100, expected_pct))
        self._on_track = on_track
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w = float(self.width())
        h = float(self.height())
        bar_y = 4.0
        bar_h = h - 8.0

        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.SURFACE_SUBTLE))
        p.drawRoundedRect(0.0, bar_y, w, bar_h, 4.0, 4.0)

        fill_w = w * min(100, self._progress_pct) / 100.0
        if fill_w > 0:
            p.setBrush(QColor(theme.PROFIT if self._on_track else theme.WARN))
            p.drawRoundedRect(0.0, bar_y, max(6.0, fill_w), bar_h, 4.0, 4.0)

        # Вертикальная метка ожидаемого темпа
        if 0 < self._expected_pct < 100:
            mx = w * self._expected_pct / 100.0
            p.setBrush(QColor(theme.NAVY))
            p.drawRoundedRect(mx - 1.5, 1.0, 3.0, h - 2.0, 1.5, 1.5)
        p.end()


class PlanProgressCard(Card):
    """Карточка «Aýlyk meýilnama» с поддержкой нескольких пользовательских целей."""

    setPlanClicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(margins=(14, 12, 14, 12), spacing=8)
        if parent is not None:
            self.setParent(parent)

        head = QHBoxLayout()
        title = QLabel("Aýlyk meýilnama")
        title.setObjectName("cardTitle")
        head.addWidget(title, 1)

        self._edit_btn = make_button("Düzet", "ghost")
        self._edit_btn.setFixedHeight(26)
        self._edit_btn.setToolTip("Aýlyk maksatlary goşmak ýa-da üýtgetmek (Sazlamalar)")
        self._edit_btn.clicked.connect(self.setPlanClicked.emit)
        head.addWidget(self._edit_btn)
        self.body.addLayout(head)

        # Пул до 5 компактных строк целей (без пересоздания виджетов)
        self._active_box = QWidget()
        al = QVBoxLayout(self._active_box)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(8)
        self._goal_rows: list[tuple[QWidget, QLabel, QLabel, QLabel, _PlanBarWidget]] = []
        for _ in range(5):
            row_w = QWidget()
            rv = QVBoxLayout(row_w)
            rv.setContentsMargins(0, 0, 0, 0)
            rv.setSpacing(2)

            top_r = QHBoxLayout()
            top_r.setSpacing(6)
            lbl_name = QLabel("")
            lbl_name.setStyleSheet(f"font-size: 8.6pt; font-weight: 700; color: {theme.NAVY};")
            lbl_val = QLabel("")
            lbl_val.setStyleSheet(f"font-size: 8.2pt; font-weight: 600; color: {theme.MUTED};")
            lbl_pct = QLabel("")
            top_r.addWidget(lbl_name, 1)
            top_r.addWidget(lbl_val)
            top_r.addWidget(lbl_pct)
            rv.addLayout(top_r)

            bar = _PlanBarWidget(row_w)
            bar.setFixedHeight(13)
            rv.addWidget(bar)

            row_w.setVisible(False)
            al.addWidget(row_w)
            self._goal_rows.append((row_w, lbl_name, lbl_val, lbl_pct, bar))

        self._more_lbl = QLabel("")
        self._more_lbl.setStyleSheet(f"font-size: 8pt; color: {theme.MUTED};")
        self._more_lbl.setVisible(False)
        al.addWidget(self._more_lbl)
        self.body.addWidget(self._active_box)

        # Пустое состояние (цели не заданы)
        self._empty_box = QWidget()
        el = QVBoxLayout(self._empty_box)
        el.setContentsMargins(0, 4, 0, 4)
        el.setSpacing(8)
        em = QLabel("Aýlyk meýilnama maksatlary heniz bellenmedi (satyş, peýda, Simurg, B/U…).")
        em.setObjectName("mutedText")
        em.setWordWrap(True)
        set_btn = make_button("+ Maksat goş", "primary")
        set_btn.setFixedHeight(32)
        set_btn.clicked.connect(self.setPlanClicked.emit)
        el.addWidget(em)
        el.addWidget(set_btn)
        self.body.addWidget(self._empty_box)
        self.body.addStretch(1)

    def set_data(
        self,
        plan: PlanProgress | None = None,
        goals: list[GoalProgress] | None = None,
    ) -> None:
        items: list[GoalProgress] = list(goals or [])
        if not items and plan is not None:
            items = [
                GoalProgress(
                    goal_id="legacy",
                    label="Umumy satyş",
                    metric="sales",
                    segment="all",
                    currency="TMT",
                    target=plan.plan_tmt,
                    fact=plan.fact_tmt,
                    expected=plan.expected_tmt,
                    progress_pct=plan.progress_pct,
                    expected_pct=plan.expected_pct,
                    behind=plan.behind_tmt,
                    is_on_track=plan.is_on_track,
                )
            ]

        if not items:
            self._active_box.setVisible(False)
            self._empty_box.setVisible(True)
            return

        self._active_box.setVisible(True)
        self._empty_box.setVisible(False)

        for idx, (row_w, lbl_name, lbl_val, lbl_pct, bar) in enumerate(self._goal_rows):
            if idx < len(items):
                g = items[idx]
                lbl_name.setText(g.label)
                cur_sym = "$" if g.currency == "USD" else ""
                cur_sfx = "" if g.currency == "USD" else " TMT"
                lbl_val.setText(f"{cur_sym}{money_str(g.fact)} / {cur_sym}{money_str(g.target)}{cur_sfx}")
                lbl_pct.setText(f"{g.progress_pct}%")
                if g.is_on_track:
                    lbl_pct.setStyleSheet(
                        f"background: {theme.PROFIT_BG}; color: {theme.PROFIT_TEXT}; "
                        "border-radius: 7px; padding: 1px 6px; font-size: 7.8pt; font-weight: 700;"
                    )
                    status_txt = "Grafikde gidýär"
                else:
                    lbl_pct.setStyleSheet(
                        f"background: {theme.WARN_BG}; color: {theme.WARN_TEXT}; "
                        "border-radius: 7px; padding: 1px 6px; font-size: 7.8pt; font-weight: 700;"
                    )
                    status_txt = f"Grafikden yza: {cur_sym}{money_str(g.behind)}{cur_sfx}"
                bar.set_values(g.progress_pct, g.expected_pct, g.is_on_track)
                row_w.setToolTip(
                    f"{g.label}\n"
                    f"Hakyky: {cur_sym}{money_str(g.fact)}{cur_sfx} ({g.progress_pct}%)\n"
                    f"Maksat: {cur_sym}{money_str(g.target)}{cur_sfx}\n"
                    f"Şu güne garaşylýan: {cur_sym}{money_str(g.expected)}{cur_sfx} ({g.expected_pct}%)\n"
                    f"{status_txt}"
                )
                row_w.setVisible(True)
            else:
                row_w.setVisible(False)

        if len(items) > 5:
            self._more_lbl.setText(f"we ýene +{len(items) - 5} maksat (Sazlamalarda)")
            self._more_lbl.setVisible(True)
        else:
            self._more_lbl.setVisible(False)
