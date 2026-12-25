from __future__ import annotations

import json
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.exc import SQLAlchemyError

from app.repositories.product_repository import (
    list_services,
    save_service,
    set_service_active,
)
from app.services.backup_service import BackupService
from app.services.mobile_ws_server import MobileWebSocketServer
from app.services.settings_service import SettingsService
from app.services.update_service import UpdateService
from app.ui import theme
from app.ui.qr_widget import QrCodeWidget
from app.ui.report_widgets import SegmentedBar
from app.ui.widgets import (
    NUM_ALIGN,
    Card,
    align_numeric_columns,
    apply_table_layout_preset_all,
    configure_table,
    make_button,
    make_icon_button,
    money_str,
    show_toast,
    style_combo,
)

_INPUT_H = 36

_GOAL_METRICS = (
    ("sales", "Satyş"),
    ("profit", "Peýda"),
)
_GOAL_SEGMENTS = (
    ("all", "Ähli harytlar"),
    ("piece", "Ştuk harytlar"),
    ("imei", "Telefonlar (IMEI)"),
    ("new_phone", "Täze telefonlar"),
    ("used_phone", "B/U telefonlar"),
    ("simurg", "Simurg"),
    ("service", "Serwis hyzmatlary"),
)
_METRIC_LABELS = dict(_GOAL_METRICS)
_SEGMENT_LABELS = dict(_GOAL_SEGMENTS)
_SEGMENT_SHORT_LABELS = {
    "all": "Ähli harytlar",
    "piece": "Ştuk",
    "imei": "IMEI",
    "new_phone": "Täze tel.",
    "used_phone": "B/U tel.",
    "simurg": "Simurg",
    "service": "Serwis",
}


def _format_segments_label(segments: list[str], short: bool = False) -> str:
    norm = SettingsService.normalize_goal_segments(segments)
    if len(norm) == 1:
        return _SEGMENT_LABELS.get(norm[0], norm[0])
    labels = _SEGMENT_SHORT_LABELS if short else _SEGMENT_LABELS
    return " + ".join(labels.get(s, s) for s in norm)


class _MultiSegmentPicker(QPushButton):
    """Выпадающая кнопка с чекбоксами для выбора одного или нескольких видов товаров."""

    def __init__(self, initial_segments: list[str] | None = None, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._selected: list[str] = SettingsService.normalize_goal_segments(initial_segments)
        self._actions: dict[str, QAction] = {}
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setStyleSheet(
            f"QPushButton {{ text-align: left; padding: 0 12px; background: {theme.WHITE}; "
            f"color: {theme.TEXT}; border: 1px solid {theme.BORDER}; border-radius: 8px; "
            f"font-weight: 500; }}"
            f"QPushButton:hover {{ border-color: {theme.ACCENT}; background: {theme.SURFACE_ALT}; }}"
        )
        self._menu = QMenu(self)
        for key, label in _GOAL_SEGMENTS:
            act = QAction(label, self._menu)
            act.setCheckable(True)
            act.setChecked(key in self._selected)
            act.triggered.connect(lambda checked, k=key: self._on_toggle(k, checked))
            self._menu.addAction(act)
            self._actions[key] = act
        self.clicked.connect(self._open_menu)
        self._refresh_caption()

    def _open_menu(self) -> None:
        self._menu.setMinimumWidth(max(210, self.width()))
        self._menu.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def _on_toggle(self, key: str, checked: bool) -> None:
        if key == "all":
            self._selected = ["all"]
        else:
            cur = [s for s in self._selected if s != "all"]
            if checked and key not in cur:
                cur.append(key)
            elif not checked and key in cur:
                cur.remove(key)
            self._selected = SettingsService.normalize_goal_segments(cur)
        self._sync_actions()
        self._refresh_caption()

    def _sync_actions(self) -> None:
        for k, act in self._actions.items():
            act.blockSignals(True)
            act.setChecked(k in self._selected)
            act.blockSignals(False)

    def _refresh_caption(self) -> None:
        text = _format_segments_label(self._selected, short=(len(self._selected) > 1))
        if len(self._selected) > 2:
            text = f"{_SEGMENT_SHORT_LABELS.get(self._selected[0], self._selected[0])} + {len(self._selected) - 1} bölüm"
        self.setText(f"{text}  ▾")
        self.setToolTip(_format_segments_label(self._selected, short=False))

    def selected_segments(self) -> list[str]:
        return list(self._selected)

    def set_segments(self, segments: list[str]) -> None:
        self._selected = SettingsService.normalize_goal_segments(segments)
        self._sync_actions()
        self._refresh_caption()

_GOAL_PRESETS = (
    ("Satyş (Ştuk)", "sales", "piece", "20000"),
    ("Peýda (Ştuk)", "profit", "piece", "5000"),
    ("Satyş (Simurg)", "sales", "simurg", "30000"),
    ("Peýda (Simurg)", "profit", "simurg", "6000"),
    ("Satyş (B/U)", "sales", "used_phone", "25000"),
    ("Peýda (B/U)", "profit", "used_phone", "5000"),
    ("Satyş (IMEI)", "sales", "imei", "50000"),
    ("Peýda (IMEI)", "profit", "imei", "8000"),
    ("Satyş (Serwis)", "sales", "service", "5000"),
)


def _std_field(widget: QWidget) -> QWidget:
    widget.setFixedHeight(_INPUT_H)
    return widget


class SettingsPage(QWidget):
    """Единый переработанный модуль настроек с автосохранением, целями Aýlyk meýilnama и сервисами."""

    def __init__(self, mobile_server: MobileWebSocketServer | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.mobile_server = mobile_server
        self.backups_list: list[dict] = []
        self._goals_list: list[dict] = []
        self._services_list: list[dict] = []
        self._editing_service_id: int | None = None
        self._loading = False
        self._updating_goals_table = False

        # Debounce-таймеры автосохранения текстовых полей
        self._general_save_timer = QTimer(self)
        self._general_save_timer.setSingleShot(True)
        self._general_save_timer.setInterval(400)
        self._general_save_timer.timeout.connect(self._auto_save_general)

        self._mobile_save_timer = QTimer(self)
        self._mobile_save_timer.setSingleShot(True)
        self._mobile_save_timer.setInterval(450)
        self._mobile_save_timer.timeout.connect(self._auto_save_mobile_fields)

        self._saved_badge_timer = QTimer(self)
        self._saved_badge_timer.setSingleShot(True)
        self._saved_badge_timer.setInterval(2400)
        self._saved_badge_timer.timeout.connect(lambda: self.save_status_badge.setVisible(False))

        self._build_ui()
        if self.mobile_server is not None:
            self.mobile_server.devicesChanged.connect(self._update_mobile_devices_table)
            self.mobile_server.activityLogged.connect(self._append_mobile_log)
            self.mobile_server.serverStateChanged.connect(self._on_mobile_server_state_changed)
        self.refresh_data()

    # ── UI Construction ───────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(14)

        header = QHBoxLayout()
        header.setSpacing(12)

        title = QLabel("Sazlamalar")
        title.setObjectName("pageTitle")
        header.addWidget(title)

        self.section_bar = SegmentedBar(
            [
                "Umumy",
                "Analitika we Meýilnama",
                "Serwis",
                "Ätiýaçlyk nusga",
                "Mobil skaner",
                "Gözleg sözlügi",
            ],
            self,
        )
        self.section_bar.currentChanged.connect(self._on_section_changed)
        header.addWidget(self.section_bar)

        header.addStretch(1)

        self.save_status_badge = QLabel("✓ Ýatda saklandy")
        self.save_status_badge.setStyleSheet(
            f"background: {theme.PROFIT_BG}; color: {theme.PROFIT_TEXT}; "
            "border-radius: 9px; padding: 4px 11px; font-size: 8.4pt; font-weight: 700;"
        )
        self.save_status_badge.setVisible(False)
        header.addWidget(self.save_status_badge)

        refresh_btn = make_icon_button("Täzele", "refresh")
        refresh_btn.setFixedHeight(34)
        refresh_btn.clicked.connect(self.refresh_data)
        header.addWidget(refresh_btn)

        root.addLayout(header)

        self.pages_stack = QStackedWidget()
        self.pages_stack.addWidget(self._create_general_tab())
        self.pages_stack.addWidget(self._create_analytics_goals_tab())
        self.pages_stack.addWidget(self._create_services_tab())
        self.pages_stack.addWidget(self._create_backup_tab())
        self.pages_stack.addWidget(self._create_mobile_scanner_tab())
        self.pages_stack.addWidget(self._create_search_glossary_tab())
        root.addWidget(self.pages_stack, 1)

    def _on_section_changed(self, idx: int) -> None:
        self.pages_stack.setCurrentIndex(idx)
        if idx == 2:
            self._reload_services_table()
        elif idx == 3:
            self._reload_backups_table()
        elif idx == 5:
            self._reload_glossary_tab()

    def _show_saved_indicator(self) -> None:
        self.save_status_badge.setVisible(True)
        self._saved_badge_timer.start()

    def _notify_dashboard_changed(self) -> None:
        win = self.window()
        if win is not None and getattr(win, "dashboard_page", None) is not None:
            dash = win.dashboard_page
            if hasattr(dash, "refresh_data"):
                try:
                    dash.refresh_data(force=True)
                except TypeError:
                    dash.refresh_data()

    # ── Section 0: General Settings (auto-save, unified heights) ──────

    def _create_general_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        widget = QWidget()
        widget.setObjectName("page")
        root = QVBoxLayout(widget)
        root.setContentsMargins(4, 4, 4, 16)
        root.setSpacing(14)

        top_row = QHBoxLayout()
        top_row.setSpacing(14)

        # Card 1: Store Profile
        store_card = Card(margins=(18, 16, 18, 16), spacing=10)
        st_title = QLabel("Dükan profili we çek")
        st_title.setObjectName("cardTitle")
        store_card.body.addWidget(st_title)

        s_form = QFormLayout()
        s_form.setSpacing(10)
        s_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.store_name_input = QLineEdit()
        self.store_phone_input = QLineEdit()
        self.store_address_input = QLineEdit()
        self.receipt_footer_input = QLineEdit()
        for inp in (
            self.store_name_input,
            self.store_phone_input,
            self.store_address_input,
            self.receipt_footer_input,
        ):
            _std_field(inp)
            inp.textChanged.connect(self._schedule_general_save)

        s_form.addRow("Dükanyň ady:", self.store_name_input)
        s_form.addRow("Telefon:", self.store_phone_input)
        s_form.addRow("Salgy:", self.store_address_input)
        s_form.addRow("Çek aşagy:", self.receipt_footer_input)
        store_card.body.addLayout(s_form)
        store_card.body.addStretch(1)

        # Card 2: Accounting & Currency
        acc_card = Card(margins=(18, 16, 18, 16), spacing=10)
        ac_title = QLabel("Hasap, walýuta we format")
        ac_title.setObjectName("cardTitle")
        acc_card.body.addWidget(ac_title)

        a_form = QFormLayout()
        a_form.setSpacing(10)
        a_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.default_curr_combo = style_combo(QComboBox())
        _std_field(self.default_curr_combo)
        self.default_curr_combo.addItems(["TMT", "USD"])
        self.default_curr_combo.currentIndexChanged.connect(lambda _i: self._auto_save_general())

        self.default_rate_spin = QDoubleSpinBox()
        _std_field(self.default_rate_spin)
        self.default_rate_spin.setRange(0.0001, 100000)
        self.default_rate_spin.setDecimals(4)
        self.default_rate_spin.setValue(19.5)
        self.default_rate_spin.valueChanged.connect(self._schedule_general_save)

        self.min_stock_spin = QSpinBox()
        _std_field(self.min_stock_spin)
        self.min_stock_spin.setRange(0, 10000)
        self.min_stock_spin.setValue(2)
        self.min_stock_spin.valueChanged.connect(self._schedule_general_save)

        a_form.addRow("Esasy çek walýutasy:", self.default_curr_combo)
        a_form.addRow("Esasy kurs (1 USD = X TMT):", self.default_rate_spin)
        a_form.addRow("Az galyndy çägi (sany):", self.min_stock_spin)
        acc_card.body.addLayout(a_form)
        acc_card.body.addStretch(1)

        top_row.addWidget(store_card, 1)
        top_row.addWidget(acc_card, 1)
        root.addLayout(top_row)

        # Card 3: Interface & Stock
        ui_card = Card(margins=(18, 16, 18, 16), spacing=12)
        ui_title = QLabel("Interfeýs we sklad sazlamalary")
        ui_title.setObjectName("cardTitle")
        ui_card.body.addWidget(ui_title)

        st_form = QFormLayout()
        st_form.setSpacing(10)
        st_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.stock_group_combo = style_combo(QComboBox())
        _std_field(self.stock_group_combo)
        self.stock_group_combo.addItem("Ady boýunça (Note 15 Pro → Çehol, Udarnyk…)", "name")
        self.stock_group_combo.addItem("Brend boýunça", "brand")
        self.stock_group_combo.addItem("Kategoriýa boýunça", "category")
        self.stock_group_combo.addItem("Toparlamazdan (adaty sanaw)", "none")
        self.stock_group_combo.currentIndexChanged.connect(lambda _i: self._auto_save_general())
        st_form.addRow("Skladda toparlamak:", self.stock_group_combo)

        self.table_preset_combo = style_combo(QComboBox())
        _std_field(self.table_preset_combo)
        self.table_preset_combo.addItem("Awtomatiki giňlik (maslahat berilýär)", "auto_fit")
        self.table_preset_combo.addItem("Doly tekst (2–3 setire bükülýär)", "wrap_full")
        self.table_preset_combo.addItem("Giň tablisa (gorizontal aýlawly)", "wide_scroll")
        self.table_preset_combo.addItem("Yksym rejim (kiçi setir beýikligi)", "compact")
        self.table_preset_combo.currentIndexChanged.connect(lambda _i: self._auto_save_general())
        st_form.addRow("Tablisa gurluş şablony:", self.table_preset_combo)

        self.sidebar_mode_combo = style_combo(QComboBox())
        _std_field(self.sidebar_mode_combo)
        self.sidebar_mode_combo.addItem("Üstüne baranda açylýan (Hover)", "hover")
        self.sidebar_mode_combo.addItem("Hemişe açyk (Berkidilen)", "expanded")
        self.sidebar_mode_combo.addItem("Hemişe ýapyk (Diňe nyşanlar)", "collapsed")
        self.sidebar_mode_combo.currentIndexChanged.connect(lambda _i: self._auto_save_general())
        st_form.addRow("Çep menýu režimi:", self.sidebar_mode_combo)
        ui_card.body.addLayout(st_form)

        remember_title = QLabel("«+ Haryt goş» açylanda öňki girizilenleri ýatda sakla:")
        remember_title.setStyleSheet(f"font-weight: 600; color: {theme.NAVY}; padding-top: 4px;")
        ui_card.body.addWidget(remember_title)

        remember_grid = QGridLayout()
        remember_grid.setHorizontalSpacing(22)
        remember_grid.setVerticalSpacing(8)
        remember_defs = [
            ("category", "Kategoriýa", 0, 0),
            ("brand", "Brend", 0, 1),
            ("model", "Model", 0, 2),
            ("reference", "Referens (OCR)", 0, 3),
            ("cost", "Öz bahasy we walýuta", 1, 0),
            ("min_stock", "Iň az galyndy", 1, 1),
            ("name", "Harydyň ady", 1, 2),
            ("barcode", "Ştrihkod", 1, 3),
        ]
        self.remember_checkboxes: dict[str, QCheckBox] = {}
        for key, label, r, c in remember_defs:
            chk = QCheckBox(label)
            chk.toggled.connect(lambda _v: self._auto_save_general())
            self.remember_checkboxes[key] = chk
            remember_grid.addWidget(chk, r, c)
        ui_card.body.addLayout(remember_grid)

        auto_hint = QLabel("Ähli üýtgetmeler awtomatiki ýatda saklanýar we dessine ulanylýar.")
        auto_hint.setObjectName("mutedText")
        ui_card.body.addWidget(auto_hint)
        root.addWidget(ui_card)
        root.addStretch(1)

        scroll.setWidget(widget)
        return scroll

    # ── Section 1: Analytics & Custom Monthly Goals (Aýlyk meýilnama) ─

    def _create_analytics_goals_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        widget = QWidget()
        widget.setObjectName("page")
        root = QVBoxLayout(widget)
        root.setContentsMargins(4, 4, 4, 16)
        root.setSpacing(14)

        # Card 1: Profit split + thresholds
        dash_card = Card(margins=(18, 16, 18, 16), spacing=12)
        dash_title = QLabel("Esasy panel we analitika")
        dash_title.setObjectName("cardTitle")
        dash_card.body.addWidget(dash_title)

        opts_row = QHBoxLayout()
        opts_row.setSpacing(16)

        self.split_profit_chk = QCheckBox("Esasy panelde IMEI we Ştuk peýdasyny aýratyn görkez")
        self.split_profit_chk.setToolTip(
            "«Peýda» KPI kartasynda IMEI telefonlar we ştuk harytlar boýunça peýda bölünişigini görkezýär"
        )
        self.split_profit_chk.toggled.connect(self._on_split_profit_toggled)
        opts_row.addWidget(self.split_profit_chk, 1)

        slow_lbl = QLabel("Doňan haryt çägi (gün):")
        slow_lbl.setObjectName("mutedText")
        self.slow_days_spin = QSpinBox()
        _std_field(self.slow_days_spin)
        self.slow_days_spin.setRange(1, 365)
        self.slow_days_spin.setValue(30)
        self.slow_days_spin.setFixedWidth(92)
        self.slow_days_spin.valueChanged.connect(self._schedule_general_save)

        runway_lbl = QLabel("Galyndy çaklama (gün):")
        runway_lbl.setObjectName("mutedText")
        self.runway_days_spin = QSpinBox()
        _std_field(self.runway_days_spin)
        self.runway_days_spin.setRange(1, 365)
        self.runway_days_spin.setValue(30)
        self.runway_days_spin.setFixedWidth(92)
        self.runway_days_spin.valueChanged.connect(self._schedule_general_save)

        opts_row.addWidget(slow_lbl)
        opts_row.addWidget(self.slow_days_spin)
        opts_row.addWidget(runway_lbl)
        opts_row.addWidget(self.runway_days_spin)
        dash_card.body.addLayout(opts_row)
        root.addWidget(dash_card)

        # Card 2: Customizable Monthly Goals (Aýlyk meýilnama)
        goals_card = Card(margins=(18, 16, 18, 16), spacing=12)
        g_title = QLabel("Aýlyk meýilnama — hususy maksatlar")
        g_title.setObjectName("cardTitle")
        goals_card.body.addWidget(g_title)

        g_hint = QLabel(
            "Islän maksatlaryňyzy goşuň we açyp/ýapyň (mysal: Satyş ştuk, Peýda Simurg, Peýda B/U, Satyş Serwis). "
            "Işjeň maksatlar Esasy paneldäki «Aýlyk meýilnama» kartasynda görkeziler."
        )
        g_hint.setObjectName("mutedText")
        g_hint.setWordWrap(True)
        goals_card.body.addWidget(g_hint)

        # Quick preset chips
        preset_row = QHBoxLayout()
        preset_row.setSpacing(6)
        p_lbl = QLabel("Çalt şablon:")
        p_lbl.setObjectName("mutedText")
        preset_row.addWidget(p_lbl)
        for p_label, p_metric, p_seg, p_val in _GOAL_PRESETS[:6]:
            chip = QPushButton(f"+ {p_label}")
            chip.setObjectName("chip")
            chip.setAutoDefault(False)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(
                lambda _=False, lbl=p_label, m=p_metric, s=p_seg, v=p_val: self._add_goal_preset(lbl, m, s, v)
            )
            preset_row.addWidget(chip)
        preset_row.addStretch(1)
        goals_card.body.addLayout(preset_row)

        # Add custom goal form row
        add_row = QHBoxLayout()
        add_row.setSpacing(8)

        self.goal_label_input = QLineEdit()
        _std_field(self.goal_label_input)
        self.goal_label_input.setPlaceholderText("Maksat ady (boş bolsa awto)")

        self.goal_metric_combo = style_combo(QComboBox())
        _std_field(self.goal_metric_combo)
        for k, lbl in _GOAL_METRICS:
            self.goal_metric_combo.addItem(lbl, k)

        self.goal_segment_picker = _MultiSegmentPicker(["all"])
        _std_field(self.goal_segment_picker)
        self.goal_segment_picker.setMinimumWidth(180)

        self.goal_target_spin = QDoubleSpinBox()
        _std_field(self.goal_target_spin)
        self.goal_target_spin.setRange(0, 100_000_000)
        self.goal_target_spin.setDecimals(2)
        self.goal_target_spin.setSingleStep(1000)
        self.goal_target_spin.setValue(10000.0)
        self.goal_target_spin.setMinimumWidth(120)

        self.goal_curr_combo = style_combo(QComboBox())
        _std_field(self.goal_curr_combo)
        self.goal_curr_combo.addItems(["TMT", "USD"])
        self.goal_curr_combo.setFixedWidth(96)

        add_goal_btn = make_icon_button("Maksat goş", "plus", "primary")
        add_goal_btn.setFixedHeight(_INPUT_H)
        add_goal_btn.clicked.connect(self._add_custom_goal)

        add_row.addWidget(self.goal_label_input, 2)
        add_row.addWidget(self.goal_metric_combo, 1)
        add_row.addWidget(self.goal_segment_picker, 2)
        add_row.addWidget(self.goal_target_spin, 1)
        add_row.addWidget(self.goal_curr_combo)
        add_row.addWidget(add_goal_btn)
        goals_card.body.addLayout(add_row)

        self.goals_table = QTableWidget(0, 7)
        self.goals_table.setHorizontalHeaderLabels([
            "Işjeň", "Maksat ady", "Görkeziji", "Bölüm", "Maksat mukdary", "Walýuta", "",
        ])
        configure_table(self.goals_table, stretch_col=1, row_height=42)
        align_numeric_columns(self.goals_table, (4,))
        for col, width in ((0, 62), (2, 88), (3, 200), (4, 130), (5, 74), (6, 44)):
            self.goals_table.setColumnWidth(col, width)
        self.goals_table.setMinimumHeight(210)
        self.goals_table.itemChanged.connect(self._on_goal_table_changed)
        self.goals_table.cellClicked.connect(self._on_goal_cell_clicked)
        goals_card.body.addWidget(self.goals_table, 1)

        root.addWidget(goals_card, 1)
        scroll.setWidget(widget)
        return scroll

    # ── Section 2: Non-Inventory Services (Serwis) ────────────────────

    def _create_services_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(14)

        form_card = Card(margins=(18, 16, 18, 16), spacing=10)
        t = QLabel("Serwis hyzmatlary (galyndysyz harytlar)")
        t.setObjectName("cardTitle")
        form_card.body.addWidget(t)

        hint = QLabel(
            "Serwis hyzmatlarynyň sklad sany we galyndysy bolmaýar — olar diňe şu ýerden goşulýar we "
            "Satyş (Kassa) bölüminde «Serwis ▾» ýa-da gözleg arkaly satylýar."
        )
        hint.setObjectName("mutedText")
        hint.setWordWrap(True)
        form_card.body.addWidget(hint)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.srv_name_input = QLineEdit()
        _std_field(self.srv_name_input)
        self.srv_name_input.setPlaceholderText("Hyzmat ady * (mysal: Ekran çalyşmak, Diagnostika, Proşiwka)")

        self.srv_mode_combo = style_combo(QComboBox())
        _std_field(self.srv_mode_combo)
        self.srv_mode_combo.addItem("Fiksirlenen baha", "fixed")
        self.srv_mode_combo.addItem("Göterim (%) — Komissiýa", "percent")
        self.srv_mode_combo.setMinimumWidth(175)

        self.srv_price_spin = QDoubleSpinBox()
        _std_field(self.srv_price_spin)
        self.srv_price_spin.setRange(0, 10_000_000)
        self.srv_price_spin.setDecimals(2)
        self.srv_price_spin.setPrefix("Baha: ")
        self.srv_price_spin.setMinimumWidth(135)

        self.srv_curr_combo = style_combo(QComboBox())
        _std_field(self.srv_curr_combo)
        self.srv_curr_combo.addItems(["TMT", "USD"])
        self.srv_curr_combo.setFixedWidth(92)

        self.srv_cost_spin = QDoubleSpinBox()
        _std_field(self.srv_cost_spin)
        self.srv_cost_spin.setRange(0, 10_000_000)
        self.srv_cost_spin.setDecimals(2)
        self.srv_cost_spin.setPrefix("Öz bahasy: ")
        self.srv_cost_spin.setToolTip("Adatça 0 (100% peýda), ýöne gerek bolsa görkezip bolýar")
        self.srv_cost_spin.setMinimumWidth(145)

        self.srv_percent_spin = QDoubleSpinBox()
        _std_field(self.srv_percent_spin)
        self.srv_percent_spin.setRange(0.01, 100.0)
        self.srv_percent_spin.setDecimals(2)
        self.srv_percent_spin.setValue(2.0)
        self.srv_percent_spin.setPrefix("Peýda: ")
        self.srv_percent_spin.setSuffix(" %")
        self.srv_percent_spin.setToolTip("Mysal: 50 USD geçirimden 2% peýda (1 USD peýda, 49 USD öz bahasy)")
        self.srv_percent_spin.setMinimumWidth(145)
        self.srv_percent_spin.hide()

        self.srv_mode_combo.currentIndexChanged.connect(self._on_service_mode_changed)

        row1.addWidget(self.srv_name_input, 2)
        row1.addWidget(self.srv_mode_combo)
        row1.addWidget(self.srv_price_spin, 1)
        row1.addWidget(self.srv_curr_combo)
        row1.addWidget(self.srv_cost_spin, 1)
        row1.addWidget(self.srv_percent_spin, 1)
        form_card.body.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        self.srv_desc_input = QLineEdit()
        _std_field(self.srv_desc_input)
        self.srv_desc_input.setPlaceholderText("Gysgaça düşündiriş (hökmany däl)")

        self.srv_save_btn = make_icon_button("Serwis goş", "plus", "primary")
        self.srv_save_btn.setFixedHeight(_INPUT_H)
        self.srv_save_btn.clicked.connect(self._save_service_entry)

        self.srv_reset_btn = make_button("Täze")
        self.srv_reset_btn.setFixedHeight(_INPUT_H)
        self.srv_reset_btn.clicked.connect(self._reset_service_form)

        row2.addWidget(self.srv_desc_input, 1)
        row2.addWidget(self.srv_save_btn)
        row2.addWidget(self.srv_reset_btn)
        form_card.body.addLayout(row2)
        layout.addWidget(form_card)

        list_card = Card(margins=(18, 14, 18, 14), spacing=10)
        lh = QHBoxLayout()
        lt = QLabel("Döredilen serwis hyzmatlary")
        lt.setObjectName("cardTitle")
        lh.addWidget(lt, 1)

        self.srv_toggle_btn = make_button("Öçür / Dikelt", "danger")
        self.srv_toggle_btn.setFixedHeight(32)
        self.srv_toggle_btn.clicked.connect(self._toggle_selected_service_active)
        lh.addWidget(self.srv_toggle_btn)
        list_card.body.addLayout(lh)

        self.services_table = QTableWidget(0, 6)
        self.services_table.setHorizontalHeaderLabels([
            "SKU", "Hyzmat ady", "Düşündiriş", "Esasy baha", "Öz bahasy", "Ýagdaýy",
        ])
        configure_table(self.services_table, stretch_col=[1, 2], row_height=42)
        align_numeric_columns(self.services_table, (3, 4))
        for col, width in ((0, 118), (3, 120), (4, 115), (5, 124)):
            self.services_table.setColumnWidth(col, width)
        self.services_table.cellClicked.connect(self._on_service_row_clicked)
        list_card.body.addWidget(self.services_table, 1)
        layout.addWidget(list_card, 1)

        return widget

    # ── Section 3: Backup & Restore (auto-saving policy) ──────────────

    def _create_backup_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(14)

        cfg_card = Card(margins=(18, 16, 18, 16), spacing=10)
        cl = cfg_card.body

        top_row = QHBoxLayout()
        t = QLabel("SQLite ätiýaçlyk nusga dolandyryşy")
        t.setObjectName("cardTitle")
        top_row.addWidget(t, 1)

        self.last_backup_label = QLabel("Soňky nusga: —")
        self.last_backup_label.setStyleSheet(f"font-weight: 600; color: {theme.TEAL};")
        top_row.addWidget(self.last_backup_label)
        cl.addLayout(top_row)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(8)
        dir_row.addWidget(QLabel("Nusga bukjasy:"))
        self.backup_dir_input = QLineEdit()
        _std_field(self.backup_dir_input)
        self.backup_dir_input.setReadOnly(True)
        dir_row.addWidget(self.backup_dir_input, 1)
        browse_dir_btn = make_button("Bukja saýla…")
        browse_dir_btn.setFixedHeight(_INPUT_H)
        browse_dir_btn.clicked.connect(self._choose_backup_dir)
        dir_row.addWidget(browse_dir_btn)
        cl.addLayout(dir_row)

        policy_row = QHBoxLayout()
        policy_row.setSpacing(10)
        self.auto_backup_chk = QCheckBox("Awtomatiki ätiýaçlyk nusgany aç")
        self.auto_backup_chk.toggled.connect(lambda _v: self._save_backup_policy(silent=True))
        policy_row.addWidget(self.auto_backup_chk)

        policy_row.addWidget(QLabel("Ýygylyk:"))
        self.freq_combo = style_combo(QComboBox())
        _std_field(self.freq_combo)
        self.freq_combo.addItem("Her gün (ilkinji açylyşda)", "daily")
        self.freq_combo.addItem("Her açylanda", "on_startup")
        self.freq_combo.addItem("Diňe el bilen", "manual")
        self.freq_combo.currentIndexChanged.connect(lambda _i: self._save_backup_policy(silent=True))
        policy_row.addWidget(self.freq_combo)

        policy_row.addWidget(QLabel("Soňky nusgalar:"))
        self.retention_spin = QSpinBox()
        _std_field(self.retention_spin)
        self.retention_spin.setRange(1, 200)
        self.retention_spin.setValue(15)
        self.retention_spin.setFixedWidth(84)
        self.retention_spin.valueChanged.connect(lambda _v: self._save_backup_policy(silent=True))
        policy_row.addWidget(self.retention_spin)
        policy_row.addStretch(1)
        cl.addLayout(policy_row)

        actions_row = QHBoxLayout()
        actions_row.setSpacing(8)
        create_now_btn = make_icon_button("Häzir nusga döret", "plus", "primary")
        create_now_btn.setFixedHeight(_INPUT_H)
        create_now_btn.clicked.connect(self._create_manual_backup)
        actions_row.addWidget(create_now_btn)

        verify_btn = make_icon_button("Barla", "check")
        verify_btn.setFixedHeight(_INPUT_H)
        verify_btn.clicked.connect(self._verify_selected_backup)
        actions_row.addWidget(verify_btn)

        restore_file_btn = make_icon_button("Faýldan dikelt…", "folder")
        restore_file_btn.setFixedHeight(_INPUT_H)
        restore_file_btn.clicked.connect(self._restore_from_external_file)
        actions_row.addWidget(restore_file_btn)

        restore_selected_btn = make_icon_button("Saýlanany dikelt", "restore", "danger")
        restore_selected_btn.setFixedHeight(_INPUT_H)
        restore_selected_btn.clicked.connect(self._restore_selected_backup)
        actions_row.addWidget(restore_selected_btn)

        actions_row.addStretch(1)

        update_zip_btn = make_icon_button("Programmany täzele (ZIP)", "export")
        update_zip_btn.setFixedHeight(_INPUT_H)
        update_zip_btn.clicked.connect(self._update_from_zip)
        actions_row.addWidget(update_zip_btn)
        cl.addLayout(actions_row)
        layout.addWidget(cfg_card)

        self.backups_table = QTableWidget(0, 4)
        self.backups_table.setHorizontalHeaderLabels([
            "Ätiýaçlyk nusga faýly",
            "Döredilen senesi",
            "Ölçegi (KB)",
            "Doly ýoly",
        ])
        configure_table(self.backups_table, stretch_col=3, row_height=42)
        self.backups_table.setColumnWidth(1, 148)
        self.backups_table.setColumnWidth(2, 100)
        self.backups_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.backups_table, 1)

        return widget

    # ── Section 4: Mobile Scanner (Android + QR) ──────────────────────

    def _create_mobile_scanner_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(14)

        top_split = QHBoxLayout()
        top_split.setSpacing(14)

        cfg_card = Card(margins=(18, 16, 18, 16), spacing=10)
        cl = cfg_card.body

        title_row = QHBoxLayout()
        t = QLabel("Ýerli sinhronizasiýa serweri (Wi-Fi / LAN)")
        t.setObjectName("cardTitle")
        title_row.addWidget(t, 1)

        self.ws_status_label = QLabel("● Duruzyldy")
        self.ws_status_label.setStyleSheet(f"font-weight: 700; color: {theme.MUTED};")
        title_row.addWidget(self.ws_status_label)
        cl.addLayout(title_row)

        self.ws_urls_label = QLabel("Birikme salgysy: —")
        self.ws_urls_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.ws_urls_label.setWordWrap(True)
        self.ws_urls_label.setStyleSheet(
            f"padding: 8px 10px; border-radius: 8px; background: {theme.SURFACE_SUBTLE}; "
            f"color: {theme.TEXT}; font-family: monospace; font-weight: 600;"
        )
        cl.addWidget(self.ws_urls_label)

        form = QFormLayout()
        form.setSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.ws_enabled_chk = QCheckBox("MobileStore açylanda serweri awtomatiki başlat")
        self.ws_enabled_chk.toggled.connect(lambda _v: self._schedule_mobile_save())
        form.addRow("", self.ws_enabled_chk)

        self.ws_port_spin = QSpinBox()
        _std_field(self.ws_port_spin)
        self.ws_port_spin.setRange(1024, 65535)
        self.ws_port_spin.setValue(8765)
        self.ws_port_spin.valueChanged.connect(self._update_mobile_qr)
        self.ws_port_spin.valueChanged.connect(self._schedule_mobile_save)
        form.addRow("WebSocket porty:", self.ws_port_spin)

        token_row = QHBoxLayout()
        token_row.setSpacing(6)
        self.ws_token_input = QLineEdit()
        _std_field(self.ws_token_input)
        self.ws_token_input.setPlaceholderText("6 sanly PIN")
        self.ws_token_input.textChanged.connect(self._update_mobile_qr)
        self.ws_token_input.textChanged.connect(self._schedule_mobile_save)
        token_row.addWidget(self.ws_token_input, 1)

        regen_btn = make_icon_button("Täze PIN", "refresh")
        regen_btn.setFixedHeight(_INPUT_H)
        regen_btn.clicked.connect(self._regenerate_mobile_token)
        token_row.addWidget(regen_btn)
        form.addRow("Giriş PIN kody:", token_row)

        self.ws_wifi_ssid_input = QLineEdit()
        _std_field(self.ws_wifi_ssid_input)
        self.ws_wifi_ssid_input.setPlaceholderText("Meýletin: QR üçin Wi-Fi ady (SSID)")
        self.ws_wifi_ssid_input.textChanged.connect(self._update_mobile_qr)
        self.ws_wifi_ssid_input.textChanged.connect(self._schedule_mobile_save)
        form.addRow("Wi-Fi ady (QR):", self.ws_wifi_ssid_input)

        self.ws_wifi_pass_input = QLineEdit()
        _std_field(self.ws_wifi_pass_input)
        self.ws_wifi_pass_input.setEchoMode(QLineEdit.EchoMode.PasswordEchoOnEdit)
        self.ws_wifi_pass_input.setPlaceholderText("Meýletin: Wi-Fi paroly")
        self.ws_wifi_pass_input.textChanged.connect(self._update_mobile_qr)
        self.ws_wifi_pass_input.textChanged.connect(self._schedule_mobile_save)
        form.addRow("Wi-Fi paroly (QR):", self.ws_wifi_pass_input)

        cfg_and_qr = QHBoxLayout()
        cfg_and_qr.setSpacing(14)
        cfg_and_qr.addLayout(form, 1)

        qr_box = QVBoxLayout()
        qr_box.setSpacing(6)
        qr_box.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        qr_lbl = QLabel("Telefon bilen skanirläň")
        qr_lbl.setStyleSheet(f"font-weight: 700; font-size: 9pt; color: {theme.NAVY};")
        qr_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        qr_box.addWidget(qr_lbl)

        self.ws_qr_widget = QrCodeWidget(176, self)
        self.ws_qr_widget.setStyleSheet(f"border: 1px solid {theme.BORDER}; border-radius: 8px;")
        qr_box.addWidget(self.ws_qr_widget, 0, Qt.AlignmentFlag.AlignCenter)

        self.ws_qr_ip_combo = style_combo(QComboBox())
        self.ws_qr_ip_combo.setFixedSize(176, 32)
        self.ws_qr_ip_combo.currentTextChanged.connect(self._update_mobile_qr)
        qr_box.addWidget(self.ws_qr_ip_combo, 0, Qt.AlignmentFlag.AlignCenter)
        cfg_and_qr.addLayout(qr_box)
        cl.addLayout(cfg_and_qr)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        restart_ws_btn = make_icon_button("Täzeden başlat", "refresh", "primary")
        restart_ws_btn.setFixedHeight(_INPUT_H)
        restart_ws_btn.clicked.connect(self._save_and_restart_mobile_server)
        btn_row.addWidget(restart_ws_btn)

        copy_url_btn = make_icon_button("Salgyny göçür", "copy")
        copy_url_btn.setFixedHeight(_INPUT_H)
        copy_url_btn.clicked.connect(self._copy_mobile_url)
        btn_row.addWidget(copy_url_btn)

        stop_ws_btn = make_button("Duruz")
        stop_ws_btn.setFixedHeight(_INPUT_H)
        stop_ws_btn.clicked.connect(self._stop_mobile_server)
        btn_row.addWidget(stop_ws_btn)

        disconnect_all_btn = make_icon_button("Ählisini aýyr", "close", "danger")
        disconnect_all_btn.setFixedHeight(_INPUT_H)
        disconnect_all_btn.clicked.connect(self._disconnect_all_mobile_devices)
        btn_row.addWidget(disconnect_all_btn)
        cl.addLayout(btn_row)
        top_split.addWidget(cfg_card, 3)

        log_card = Card(margins=(18, 16, 18, 16), spacing=8)
        ll = log_card.body
        log_hdr = QHBoxLayout()
        lt = QLabel("Birikmeler žurnaly")
        lt.setObjectName("cardTitle")
        log_hdr.addWidget(lt, 1)
        clear_log_btn = make_button("Arassala")
        clear_log_btn.setFixedHeight(30)
        clear_log_btn.clicked.connect(lambda: self.ws_log_view.clear())
        log_hdr.addWidget(clear_log_btn)
        ll.addLayout(log_hdr)

        self.ws_log_view = QPlainTextEdit()
        self.ws_log_view.setReadOnly(True)
        self.ws_log_view.setMaximumBlockCount(200)
        self.ws_log_view.setStyleSheet(
            "font-family: monospace; font-size: 9pt; background: #0F172A; color: #E2E8F0; "
            "border-radius: 8px; padding: 8px;"
        )
        ll.addWidget(self.ws_log_view, 1)
        top_split.addWidget(log_card, 2)
        layout.addLayout(top_split, 1)

        dev_card = Card(margins=(18, 12, 18, 12), spacing=8)
        dt = QLabel("Birikdirilen telefonlar")
        dt.setObjectName("cardTitle")
        dev_card.body.addWidget(dt)

        self.ws_devices_table = QTableWidget(0, 6)
        self.ws_devices_table.setHorizontalHeaderLabels([
            "Enjam", "IP-salgy", "Status", "Wersiýa", "Birikdi", "Soňky işjeňlik",
        ])
        configure_table(self.ws_devices_table, stretch_col=0, row_height=42)
        dev_card.body.addWidget(self.ws_devices_table)
        layout.addWidget(dev_card, 1)

        return widget

    # ── Section 5: Search Glossary ────────────────────────────────────

    def _create_search_glossary_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        content = QWidget()
        content.setObjectName("page")
        root = QVBoxLayout(content)
        root.setContentsMargins(4, 4, 4, 16)
        root.setSpacing(14)

        self.glossary_syn_card = Card(margins=(18, 16, 18, 16), spacing=10)
        sl = self.glossary_syn_card.body
        syn_title = QLabel("Meňzeş sözler (Sinonimlar)")
        syn_title.setObjectName("cardTitle")
        sl.addWidget(syn_title)

        syn_hint = QLabel(
            "Dükanda ulanylýan gysgaltmalary we meňzeş sözleri ýazyp bilersiňiz — "
            "olar PK-da hem-de Android skanerde derrew işleýär."
        )
        syn_hint.setObjectName("mutedText")
        syn_hint.setWordWrap(True)
        sl.addWidget(syn_hint)

        form_row = QHBoxLayout()
        form_row.setSpacing(8)
        self.syn_term_input = QLineEdit()
        _std_field(self.syn_term_input)
        self.syn_term_input.setPlaceholderText("Gysga söz (mysal: 16pm, udarnyk)")
        self.syn_exp_input = QLineEdit()
        _std_field(self.syn_exp_input)
        self.syn_exp_input.setPlaceholderText("Meňzeş sözler otur bilen (mysal: iphone 16 pro max)")
        self.syn_save_btn = make_icon_button("Goş", "plus", "primary")
        self.syn_save_btn.setFixedHeight(_INPUT_H)
        self.syn_save_btn.clicked.connect(self._save_synonym_entry)
        self.syn_del_btn = make_icon_button("Poz", "trash", "danger")
        self.syn_del_btn.setFixedHeight(_INPUT_H)
        self.syn_del_btn.clicked.connect(self._delete_selected_synonym)
        self.syn_reset_btn = make_icon_button("Standart dikelt", "refresh")
        self.syn_reset_btn.setFixedHeight(_INPUT_H)
        self.syn_reset_btn.clicked.connect(self._reset_default_synonyms)

        form_row.addWidget(self.syn_term_input, 1)
        form_row.addWidget(self.syn_exp_input, 2)
        form_row.addWidget(self.syn_save_btn)
        form_row.addWidget(self.syn_del_btn)
        form_row.addWidget(self.syn_reset_btn)
        sl.addLayout(form_row)

        self.synonyms_table = QTableWidget(0, 2)
        self.synonyms_table.setHorizontalHeaderLabels([
            "Gysga söz / Adalga", "Meňzeş sözler (sinonimlar)",
        ])
        configure_table(self.synonyms_table, stretch_col=1, row_height=42)
        self.synonyms_table.setColumnWidth(0, 190)
        self.synonyms_table.setMinimumHeight(210)
        self.synonyms_table.cellClicked.connect(self._on_synonym_row_clicked)
        sl.addWidget(self.synonyms_table, 1)
        root.addWidget(self.glossary_syn_card, 1)

        self.glossary_test_card = Card(margins=(18, 16, 18, 16), spacing=10)
        tl = self.glossary_test_card.body
        test_title = QLabel("Gözlegi barla")
        test_title.setObjectName("cardTitle")
        tl.addWidget(test_title)

        test_row = QHBoxLayout()
        test_row.setSpacing(8)
        self.glossary_test_input = QLineEdit()
        _std_field(self.glossary_test_input)
        self.glossary_test_input.setPlaceholderText("Synag üçin ýazyň (mysal: 16pm udarnyk ýa-da samsng a55)...")
        self.glossary_test_input.setClearButtonEnabled(True)
        self.glossary_test_input.textChanged.connect(self._run_glossary_test_search)
        rebuild_btn = make_icon_button("Indeksi täzele", "refresh")
        rebuild_btn.setFixedHeight(_INPUT_H)
        rebuild_btn.clicked.connect(self._rebuild_search_index)
        test_row.addWidget(self.glossary_test_input, 1)
        test_row.addWidget(rebuild_btn)
        tl.addLayout(test_row)

        self.glossary_test_result = QLabel("Synag sözüni ýazyň — netijeler şu ýerde görkeziler.")
        self.glossary_test_result.setObjectName("mutedText")
        self.glossary_test_result.setWordWrap(True)
        self.glossary_test_result.setMinimumHeight(50)
        tl.addWidget(self.glossary_test_result)
        root.addWidget(self.glossary_test_card)

        self.glossary_ocr_card = Card(margins=(18, 16, 18, 16), spacing=10)
        ol = self.glossary_ocr_card.body
        ocr_head = QHBoxLayout()
        ocr_title = QLabel("Guty OCR ýatda saklananlar")
        ocr_title.setObjectName("cardTitle")
        ocr_del_btn = make_icon_button("Saýlanany poz", "trash", "danger")
        ocr_del_btn.setFixedHeight(32)
        ocr_del_btn.clicked.connect(self._delete_selected_ocr_alias)
        ocr_head.addWidget(ocr_title, 1)
        ocr_head.addWidget(ocr_del_btn)
        ol.addLayout(ocr_head)

        self.ocr_aliases_table = QTableWidget(0, 3)
        self.ocr_aliases_table.setHorizontalHeaderLabels([
            "Guty teksti (OCR)", "Berkidilen haryt", "Ulanyş sany",
        ])
        configure_table(self.ocr_aliases_table, stretch_col=0, row_height=42)
        self.ocr_aliases_table.setColumnWidth(1, 240)
        self.ocr_aliases_table.setColumnWidth(2, 110)
        self.ocr_aliases_table.setMinimumHeight(160)
        ol.addWidget(self.ocr_aliases_table)
        root.addWidget(self.glossary_ocr_card)

        scroll.setWidget(content)
        return scroll

    # ── Data Loading & Dynamic Auto-Save ──────────────────────────────

    def _load_general_settings(self, cfg: dict[str, str] | None = None) -> None:
        if cfg is None:
            cfg = SettingsService.get_all()
        self._loading = True
        try:
            self.store_name_input.setText(cfg.get("store_name", ""))
            self.store_phone_input.setText(cfg.get("store_phone", ""))
            self.store_address_input.setText(cfg.get("store_address", ""))
            self.receipt_footer_input.setText(cfg.get("receipt_footer", ""))

            self.default_curr_combo.setCurrentText(cfg.get("default_currency", "TMT"))
            self.default_rate_spin.setValue(float(SettingsService.get_default_exchange_rate()))
            self.min_stock_spin.setValue(SettingsService.get_default_min_stock())

            grp_idx = self.stock_group_combo.findData(SettingsService.get_stock_group_mode())
            if grp_idx >= 0:
                self.stock_group_combo.setCurrentIndex(grp_idx)

            tbl_idx = self.table_preset_combo.findData(SettingsService.get_table_layout_preset())
            if tbl_idx >= 0:
                self.table_preset_combo.setCurrentIndex(tbl_idx)

            self.sync_sidebar_mode_combo(SettingsService.get_sidebar_mode())
            self.split_profit_chk.setChecked(SettingsService.get_split_dashboard_profit())

            dash_cfg = SettingsService.get_dashboard_analytics_config()
            self.slow_days_spin.setValue(int(dash_cfg.get("slow_stock_days", 30)))
            self.runway_days_spin.setValue(int(dash_cfg.get("runway_window_days", 30)))

            remember = SettingsService.get_product_remember_fields()
            for key, chk in self.remember_checkboxes.items():
                chk.setChecked(bool(remember.get(key, False)))
        finally:
            self._loading = False

    def sync_sidebar_mode_combo(self, mode: str) -> None:
        self.sidebar_mode_combo.blockSignals(True)
        sb_idx = self.sidebar_mode_combo.findData(mode)
        if sb_idx >= 0:
            self.sidebar_mode_combo.setCurrentIndex(sb_idx)
        self.sidebar_mode_combo.blockSignals(False)

    def refresh_data(self) -> None:
        cfg = SettingsService.get_all()
        self._load_general_settings(cfg)

        self._loading = True
        try:
            self.backup_dir_input.setText(cfg.get("backup_directory", ""))
            self.auto_backup_chk.setChecked(cfg.get("auto_backup_enabled", "1") == "1")
            fr_idx = self.freq_combo.findData(cfg.get("auto_backup_frequency", "daily"))
            if fr_idx >= 0:
                self.freq_combo.setCurrentIndex(fr_idx)
            try:
                self.retention_spin.setValue(max(1, int(cfg.get("backup_retention_count", "15"))))
            except ValueError:
                self.retention_spin.setValue(15)
            last_at = cfg.get("last_backup_at") or "entek döredilmedi"
            self.last_backup_label.setText(f"Soňky nusga: {last_at}")
        finally:
            self._loading = False

        self._goals_list = SettingsService.get_monthly_goals()
        self._render_goals_table()
        self._reload_services_table()
        self._refresh_mobile_scanner_tab(cfg)
        self._reload_backups_table()
        self._reload_glossary_tab()

    def _schedule_general_save(self, *_args) -> None:
        if self._loading:
            return
        self._general_save_timer.start()

    def _auto_save_general(self) -> None:
        if self._loading:
            return
        values = {
            "store_name": self.store_name_input.text().strip() or "MobileStore",
            "store_phone": self.store_phone_input.text().strip(),
            "store_address": self.store_address_input.text().strip(),
            "receipt_footer": self.receipt_footer_input.text().strip(),
            "default_currency": self.default_curr_combo.currentText(),
            "default_exchange_rate": f"{self.default_rate_spin.value():.4f}",
            "default_min_stock_quantity": str(self.min_stock_spin.value()),
        }
        try:
            SettingsService.set_many(values)
            SettingsService.set_stock_group_mode(self.stock_group_combo.currentData() or "name")
            preset = self.table_preset_combo.currentData() or "auto_fit"
            SettingsService.set_table_layout_preset(preset)
            apply_table_layout_preset_all(preset)
            sb_mode = self.sidebar_mode_combo.currentData() or "hover"
            SettingsService.set_sidebar_mode(sb_mode)

            cur_dash_cfg = SettingsService.get_dashboard_analytics_config()
            SettingsService.set_dashboard_analytics_config(
                runway_window_days=self.runway_days_spin.value(),
                lead_time_days=cur_dash_cfg["lead_time_days"],
                slow_stock_days=self.slow_days_spin.value(),
                monthly_sales_plan_tmt=cur_dash_cfg.get("monthly_sales_plan_tmt"),
            )
            SettingsService.set_product_remember_fields({
                key: chk.isChecked() for key, chk in self.remember_checkboxes.items()
            })

            win = self.window()
            if win is not None and hasattr(win, "apply_sidebar_mode"):
                win.apply_sidebar_mode(sb_mode, persist=False)
            if win is not None and hasattr(win, "_update_status_bar_meta"):
                win._update_status_bar_meta()
            self._notify_dashboard_changed()
            self._show_saved_indicator()
        except SQLAlchemyError as e:
            QMessageBox.critical(self, "Ýalňyşlyk", f"Sazlamalary ýatda saklap bolmady:\n{e}")

    def _on_split_profit_toggled(self, checked: bool) -> None:
        if self._loading:
            return
        SettingsService.set_split_dashboard_profit(checked)
        self._notify_dashboard_changed()
        self._show_saved_indicator()

    # ── Custom Monthly Goals Management ───────────────────────────────

    def _add_goal_preset(self, label: str, metric: str, segment: str, target: str) -> None:
        segs = SettingsService.normalize_goal_segments([segment])
        self._goals_list.append({
            "id": f"goal_{uuid4().hex[:6]}",
            "label": label,
            "metric": metric,
            "segments": segs,
            "segment": segs[0],
            "target": target,
            "currency": "TMT",
            "enabled": True,
        })
        self._persist_goals()

    def _add_custom_goal(self) -> None:
        metric = self.goal_metric_combo.currentData() or "sales"
        segments = self.goal_segment_picker.selected_segments()
        curr = self.goal_curr_combo.currentText()
        tgt = Decimal(f"{self.goal_target_spin.value():.2f}")
        if tgt <= 0:
            QMessageBox.warning(self, "Nädogry mukdar", "Maksat mukdary noldan uly bolmaly.")
            return
        seg_text = _format_segments_label(segments, short=(len(segments) > 1))
        lbl = self.goal_label_input.text().strip() or f"{_METRIC_LABELS[metric]} ({seg_text})"
        self._goals_list.append({
            "id": f"goal_{uuid4().hex[:6]}",
            "label": lbl,
            "metric": metric,
            "segments": segments,
            "segment": segments[0],
            "target": f"{tgt:.2f}",
            "currency": curr,
            "enabled": True,
        })
        self.goal_label_input.clear()
        self._persist_goals()

    def _persist_goals(self) -> None:
        SettingsService.set_monthly_goals(self._goals_list)
        self._render_goals_table()
        self._notify_dashboard_changed()
        self._show_saved_indicator()

    def _render_goals_table(self) -> None:
        self._updating_goals_table = True
        try:
            for r in range(self.goals_table.rowCount()):
                for c in (0, 6):
                    old_w = self.goals_table.cellWidget(r, c)
                    if old_w is not None:
                        old_w.hide()
                        self.goals_table.removeCellWidget(r, c)
                        old_w.deleteLater()
            self.goals_table.setRowCount(0)
            self.goals_table.setRowCount(len(self._goals_list))
            for i, g in enumerate(self._goals_list):
                # Col 0: Active toggle checkbox
                chk = QCheckBox()
                chk.setChecked(bool(g.get("enabled", True)))
                chk.toggled.connect(lambda on, idx=i: self._toggle_goal_enabled(idx, on))
                chk_wrap = QWidget()
                chk_wrap.setStyleSheet("background: transparent;")
                cl = QHBoxLayout(chk_wrap)
                cl.setContentsMargins(0, 0, 0, 0)
                cl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                cl.addWidget(chk)
                self.goals_table.setCellWidget(i, 0, chk_wrap)

                c_lbl = QTableWidgetItem(str(g.get("label") or ""))
                c_met = QTableWidgetItem(_METRIC_LABELS.get(g.get("metric", "sales"), "Satyş"))
                c_met.setFlags(c_met.flags() & ~Qt.ItemFlag.ItemIsEditable)
                c_met.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                segs = SettingsService.normalize_goal_segments(
                    g.get("segments"), str(g.get("segment", "all"))
                )
                seg_disp = _format_segments_label(segs, short=(len(segs) > 1))
                c_seg = QTableWidgetItem(f"{seg_disp} ▾")
                c_seg.setToolTip(f"{_format_segments_label(segs, short=False)} (üýtgetmek üçin basyň)")
                c_seg.setFlags(c_seg.flags() & ~Qt.ItemFlag.ItemIsEditable)
                c_seg.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                c_tgt = QTableWidgetItem(str(g.get("target", "0.00")))
                c_tgt.setTextAlignment(NUM_ALIGN)

                c_cur = QTableWidgetItem(str(g.get("currency", "TMT")))
                c_cur.setFlags(c_cur.flags() & ~Qt.ItemFlag.ItemIsEditable)
                c_cur.setTextAlignment(Qt.AlignmentFlag.AlignCenter)

                self.goals_table.setItem(i, 1, c_lbl)
                self.goals_table.setItem(i, 2, c_met)
                self.goals_table.setItem(i, 3, c_seg)
                self.goals_table.setItem(i, 4, c_tgt)
                self.goals_table.setItem(i, 5, c_cur)

                del_btn = QPushButton("×")
                del_btn.setFixedSize(26, 26)
                del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                del_btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: {theme.MUTED}; border: 0; "
                    "border-radius: 6px; padding: 0px; font-size: 13pt; font-weight: 700; }"
                    f"QPushButton:hover {{ background: #FEE2E2; color: {theme.DANGER}; }}"
                )
                del_btn.clicked.connect(lambda _=False, idx=i: self._delete_goal(idx))
                dw = QWidget()
                dw.setStyleSheet("background: transparent;")
                dl = QHBoxLayout(dw)
                dl.setContentsMargins(0, 0, 0, 0)
                dl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                dl.addWidget(del_btn)
                self.goals_table.setCellWidget(i, 6, dw)
        finally:
            self._updating_goals_table = False

    def _toggle_goal_enabled(self, idx: int, enabled: bool) -> None:
        if 0 <= idx < len(self._goals_list):
            self._goals_list[idx]["enabled"] = bool(enabled)
            SettingsService.set_monthly_goals(self._goals_list)
            self._notify_dashboard_changed()
            self._show_saved_indicator()

    def _delete_goal(self, idx: int) -> None:
        if 0 <= idx < len(self._goals_list):
            self._goals_list.pop(idx)
            self._persist_goals()

    def _on_goal_cell_clicked(self, row: int, col: int) -> None:
        if col != 3 or not (0 <= row < len(self._goals_list)):
            return
        g = self._goals_list[row]
        current = SettingsService.normalize_goal_segments(
            g.get("segments"), str(g.get("segment", "all"))
        )
        menu = QMenu(self)
        actions: dict[str, QAction] = {}
        for key, label in _GOAL_SEGMENTS:
            act = QAction(label, menu)
            act.setCheckable(True)
            act.setChecked(key in current)
            menu.addAction(act)
            actions[key] = act

        def _toggle(k: str, on: bool) -> None:
            nonlocal current
            if k == "all":
                current = ["all"]
            else:
                cur = [s for s in current if s != "all"]
                if on and k not in cur:
                    cur.append(k)
                elif not on and k in cur:
                    cur.remove(k)
                current = SettingsService.normalize_goal_segments(cur)
            g["segments"] = current
            g["segment"] = current[0]
            self._persist_goals()

        for key, act in actions.items():
            act.triggered.connect(lambda checked, k=key: _toggle(k, checked))

        rect = self.goals_table.visualItemRect(self.goals_table.item(row, col))
        menu.exec(self.goals_table.viewport().mapToGlobal(rect.bottomLeft()))

    def _on_goal_table_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_goals_table:
            return
        r = item.row()
        c = item.column()
        if not (0 <= r < len(self._goals_list)):
            return
        if c == 1:
            self._goals_list[r]["label"] = item.text().strip()
            SettingsService.set_monthly_goals(self._goals_list)
            self._notify_dashboard_changed()
            self._show_saved_indicator()
        elif c == 4:
            raw = item.text().strip().replace(" ", "").replace(",", ".")
            try:
                val = Decimal(raw).quantize(Decimal("0.01"))
                if val > 0:
                    self._goals_list[r]["target"] = f"{val:.2f}"
                    SettingsService.set_monthly_goals(self._goals_list)
                    self._notify_dashboard_changed()
                    self._show_saved_indicator()
            except (InvalidOperation, ValueError):
                pass
            self._render_goals_table()

    # ── Non-Inventory Services Management ─────────────────────────────

    def _on_service_mode_changed(self) -> None:
        is_pct = self.srv_mode_combo.currentData() == "percent"
        self.srv_cost_spin.setVisible(not is_pct)
        self.srv_percent_spin.setVisible(is_pct)
        self.srv_price_spin.setPrefix("Adaty jemi: " if is_pct else "Baha: ")

    def _reload_services_table(self) -> None:
        if not hasattr(self, "services_table"):
            return
        self._services_list = list_services(include_inactive=True)
        self.services_table.setRowCount(len(self._services_list))
        for i, s in enumerate(self._services_list):
            is_pct = s.get("pricing_mode") == "percent"
            p_txt = (
                f"{money_str(s['default_price'])} {s['price_currency']}"
                if s["default_price"] > 0
                else ("Kassada" if is_pct else "—")
            )
            c_txt = (
                f"Peýda: {s.get('profit_percent', Decimal('0.00')):.2f}%"
                if is_pct
                else (f"{money_str(s['default_cost'])} {s['cost_currency']}" if s["default_cost"] > 0 else "0.00")
            )
            st_txt = "Işjeň" if s["is_active"] else "Öçürilen"
            vals = [s["sku"], s["name"], s["description"] or "—", p_txt, c_txt, st_txt]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (3, 4):
                    cell.setTextAlignment(NUM_ALIGN)
                elif c in (0, 5):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.services_table.setItem(i, c, cell)
            self.services_table.item(i, 0).setData(Qt.ItemDataRole.UserRole, s["id"])

    def _on_service_row_clicked(self, row: int, _col: int) -> None:
        if not (0 <= row < len(self._services_list)):
            return
        s = self._services_list[row]
        self._editing_service_id = s["id"]
        self.srv_name_input.setText(s["name"])
        mode_idx = self.srv_mode_combo.findData(s.get("pricing_mode", "fixed"))
        if mode_idx >= 0:
            self.srv_mode_combo.setCurrentIndex(mode_idx)
        self.srv_price_spin.setValue(float(s["default_price"]))
        self.srv_curr_combo.setCurrentText(s["price_currency"])
        self.srv_cost_spin.setValue(float(s["default_cost"]))
        self.srv_percent_spin.setValue(float(s.get("profit_percent") or 2.0))
        self.srv_desc_input.setText(s["description"])
        self._on_service_mode_changed()
        self.srv_save_btn.setText("Üýtgetmäni ýatda sakla")

    def _reset_service_form(self) -> None:
        self._editing_service_id = None
        self.srv_name_input.clear()
        self.srv_mode_combo.setCurrentIndex(0)
        self.srv_price_spin.setValue(0.0)
        self.srv_cost_spin.setValue(0.0)
        self.srv_percent_spin.setValue(2.0)
        self.srv_desc_input.clear()
        self._on_service_mode_changed()
        self.srv_save_btn.setText("Serwis goş")

    def _save_service_entry(self) -> None:
        try:
            mode = str(self.srv_mode_combo.currentData() or "fixed")
            save_service(
                service_id=self._editing_service_id,
                name=self.srv_name_input.text(),
                default_price=Decimal(f"{self.srv_price_spin.value():.2f}"),
                price_currency=self.srv_curr_combo.currentText(),
                default_cost=Decimal(f"{self.srv_cost_spin.value():.2f}"),
                cost_currency=self.srv_curr_combo.currentText(),
                description=self.srv_desc_input.text(),
                pricing_mode=mode,
                profit_percent=Decimal(f"{self.srv_percent_spin.value():.2f}"),
            )
            self._reset_service_form()
            self._reload_services_table()
            self._show_saved_indicator()
            show_toast(self, "Serwis hyzmaty ýatda saklandy.", kind="success")
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _toggle_selected_service_active(self) -> None:
        row = self.services_table.currentRow()
        if not (0 <= row < len(self._services_list)):
            show_toast(self, "Tablisadan serwis hyzmatyny saýlaň.", kind="info")
            return
        s = self._services_list[row]
        try:
            set_service_active(s["id"], not s["is_active"])
            self._reload_services_table()
            self._show_saved_indicator()
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    # ── Mobile Scanner ────────────────────────────────────────────────

    def _schedule_mobile_save(self, *_args) -> None:
        if self._loading:
            return
        self._mobile_save_timer.start()

    def _auto_save_mobile_fields(self) -> None:
        if self._loading:
            return
        token = self.ws_token_input.text().strip()
        if len(token) < 4:
            return
        try:
            SettingsService.set_many({
                "mobile_server_enabled": "1" if self.ws_enabled_chk.isChecked() else "0",
                "mobile_server_port": str(self.ws_port_spin.value()),
                "mobile_server_token": token,
                "mobile_wifi_ssid": self.ws_wifi_ssid_input.text().strip(),
                "mobile_wifi_password": self.ws_wifi_pass_input.text(),
            })
            self._show_saved_indicator()
        except SQLAlchemyError:
            pass

    def _refresh_mobile_scanner_tab(self, cfg: dict[str, str] | None = None) -> None:
        if cfg is None:
            cfg = SettingsService.get_all()
        self._loading = True
        try:
            self.ws_enabled_chk.setChecked(cfg.get("mobile_server_enabled", "1") == "1")
            self.ws_port_spin.setValue(SettingsService.get_mobile_server_port())
            self.ws_token_input.setText(SettingsService.get_or_create_mobile_token())
            self.ws_wifi_ssid_input.setText(cfg.get("mobile_wifi_ssid", ""))
            self.ws_wifi_pass_input.setText(cfg.get("mobile_wifi_password", ""))
        finally:
            self._loading = False

        port = self.mobile_server.port if self.mobile_server is not None else self.ws_port_spin.value()
        ips = MobileWebSocketServer.get_local_ips()
        urls_text = "   |   ".join(f"ws://{ip}:{port}" for ip in ips)
        self.ws_urls_label.setText(f"Ýerli Wi-Fi salgysy:  {urls_text}")

        prev_ip = self.ws_qr_ip_combo.currentText()
        self.ws_qr_ip_combo.blockSignals(True)
        self.ws_qr_ip_combo.clear()
        self.ws_qr_ip_combo.addItems(ips)
        if prev_ip in ips:
            self.ws_qr_ip_combo.setCurrentText(prev_ip)
        self.ws_qr_ip_combo.blockSignals(False)
        self._update_mobile_qr()

        if self.mobile_server is not None:
            running = self.mobile_server.is_running()
            self._on_mobile_server_state_changed(running, "")
            self._update_mobile_devices_table(self.mobile_server.get_connected_devices())
            self.ws_log_view.setPlainText("\n".join(self.mobile_server.get_recent_logs()))
        else:
            self.ws_status_label.setText("● Başladylmady")

    def _on_mobile_server_state_changed(self, running: bool, _message: str) -> None:
        if running:
            port = self.mobile_server.port if self.mobile_server is not None else self.ws_port_spin.value()
            self.ws_status_label.setText(f"● Serwer işleýär (port {port})")
            self.ws_status_label.setStyleSheet(f"font-weight: 700; color: {theme.GREEN};")
            ips = MobileWebSocketServer.get_local_ips()
            urls_text = "   |   ".join(f"ws://{ip}:{port}" for ip in ips)
            self.ws_urls_label.setText(f"Ýerli Wi-Fi salgysy:  {urls_text}")
        else:
            self.ws_status_label.setText("● Serwer duruzyldy")
            self.ws_status_label.setStyleSheet(f"font-weight: 700; color: {theme.RED};")

    def _update_mobile_devices_table(self, devices: list[dict]) -> None:
        self.ws_devices_table.setRowCount(len(devices))
        for i, dev in enumerate(devices):
            status_text = "Tassyklandy" if dev.get("authenticated") else "PIN garaşylýar"
            vals = [
                dev.get("device_name") or "—",
                dev.get("ip") or "—",
                status_text,
                dev.get("app_version") or "—",
                dev.get("connected_at") or "—",
                dev.get("last_seen") or "—",
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (1, 2, 3, 4, 5):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.ws_devices_table.setItem(i, c, cell)

    def _append_mobile_log(self, line: str) -> None:
        current = self.ws_log_view.toPlainText()
        self.ws_log_view.setPlainText(f"{line}\n{current}" if current else line)

    def _update_mobile_qr(self, *_args) -> None:
        if not hasattr(self, "ws_qr_widget"):
            return
        host = (self.ws_qr_ip_combo.currentText() or "").strip()
        if not host:
            ips = MobileWebSocketServer.get_local_ips()
            host = ips[0] if ips else "127.0.0.1"
        payload: dict[str, object] = {
            "app": "mobilestore",
            "v": 1,
            "host": host,
            "port": int(self.ws_port_spin.value()),
            "token": self.ws_token_input.text().strip(),
        }
        ssid = self.ws_wifi_ssid_input.text().strip()
        wifi_pass = self.ws_wifi_pass_input.text()
        if ssid:
            payload["ssid"] = ssid
            if wifi_pass:
                payload["pass"] = wifi_pass
        self.ws_qr_widget.set_payload(json.dumps(payload, separators=(",", ":"), ensure_ascii=False))

    def _regenerate_mobile_token(self) -> None:
        new_pin = SettingsService.regenerate_mobile_token()
        self.ws_token_input.setText(new_pin)
        self._update_mobile_qr()
        if self.mobile_server is not None:
            self.mobile_server.disconnect_all()
        show_toast(self, f"Täze PIN kod döredildi: {new_pin}", kind="success", duration_ms=4000)

    def _save_and_restart_mobile_server(self) -> None:
        token = self.ws_token_input.text().strip()
        if len(token) < 4:
            QMessageBox.warning(self, "Gysga PIN kod", "Azyndan 4 simwoldan ybarat PIN kod giriziň.")
            return
        port = self.ws_port_spin.value()
        enabled = self.ws_enabled_chk.isChecked()
        self._auto_save_mobile_fields()
        if self.mobile_server is None:
            return
        if enabled:
            ok, msg = self.mobile_server.restart(port=port)
            if ok:
                show_toast(self, f"Serwer başlady: {msg}", kind="success")
            else:
                QMessageBox.warning(self, "Serwer başlatma ýalňyşlygy", msg)
        else:
            self.mobile_server.stop()
            show_toast(self, "Mobil skaneriň ýerli serweri öçürildi.", kind="info")
        self._refresh_mobile_scanner_tab()

    def _stop_mobile_server(self) -> None:
        if self.mobile_server is not None:
            self.mobile_server.stop()
            self._refresh_mobile_scanner_tab()
            show_toast(self, "Mobil skaner serweri duruzyldy.", kind="info")

    def _disconnect_all_mobile_devices(self) -> None:
        if self.mobile_server is not None:
            self.mobile_server.disconnect_all()
            show_toast(self, "Ähli birikdirilen enjamlar aýryldy.", kind="info")

    def _copy_mobile_url(self) -> None:
        port = self.mobile_server.port if self.mobile_server is not None else self.ws_port_spin.value()
        ips = MobileWebSocketServer.get_local_ips()
        url = f"ws://{ips[0]}:{port}"
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(url)
        show_toast(self, f"Salgy göçürildi: {url}", kind="success")

    # ── Backups ───────────────────────────────────────────────────────

    def _reload_backups_table(self) -> None:
        b_dir = self.backup_dir_input.text().strip() or None
        self.backups_list = BackupService.list_backups(b_dir)
        self.backups_table.setRowCount(len(self.backups_list))
        for i, b in enumerate(self.backups_list):
            d_str = b["modified_at"].strftime("%d.%m.%Y %H:%M:%S")
            vals = [b["name"], d_str, f"{b['size_kb']:,.1f} KB", str(b["path"])]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (1, 2):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.backups_table.setItem(i, c, cell)

    def _choose_backup_dir(self) -> None:
        cur_dir = self.backup_dir_input.text().strip() or str(BackupService.get_backup_directory())
        folder = QFileDialog.getExistingDirectory(self, "Ätiýaçlyk nusgalar üçin bukja saýlaň", cur_dir)
        if folder:
            self.backup_dir_input.setText(folder)
            self._save_backup_policy(silent=True)
            self._reload_backups_table()

    def _save_backup_policy(self, silent: bool = False) -> None:
        if self._loading:
            return
        b_dir = self.backup_dir_input.text().strip() or str(BackupService.get_backup_directory())
        values = {
            "backup_directory": b_dir,
            "auto_backup_enabled": "1" if self.auto_backup_chk.isChecked() else "0",
            "auto_backup_frequency": self.freq_combo.currentData() or "daily",
            "backup_retention_count": str(self.retention_spin.value()),
        }
        try:
            SettingsService.set_many(values)
            BackupService.enforce_retention_policy(b_dir)
            self._show_saved_indicator()
            if not silent:
                show_toast(self, "Ätiýaçlyk nusga düzgüni ýatda saklandy.", kind="success")
        except (OSError, SQLAlchemyError) as e:
            QMessageBox.critical(self, "Ýalňyşlyk", f"Düzgüni ýatda saklap bolmady:\n{e}")

    def _create_manual_backup(self) -> None:
        self._save_backup_policy(silent=True)
        b_dir = self.backup_dir_input.text().strip() or None
        try:
            created = BackupService.create_backup(target_dir=b_dir, apply_retention=True)
            self.refresh_data()
            show_toast(self, f"Ätiýaçlyk nusga döredildi: {Path(created).name}", kind="success", duration_ms=4000)
        except (OSError, ValueError, sqlite3.Error) as e:
            QMessageBox.critical(self, "Nusga döretme ýalňyşlygy", str(e))

    def _verify_selected_backup(self) -> None:
        row = self.backups_table.currentRow()
        if not (0 <= row < len(self.backups_list)):
            show_toast(self, "Barlamak üçin tablisadan nusgany saýlaň.", kind="info")
            return
        path = self.backups_list[row]["path"]
        ok, msg = BackupService.verify_backup(path)
        if ok:
            show_toast(self, f"Barlag üstünlikli ({path.name}): {msg}", kind="success", duration_ms=4000)
        else:
            QMessageBox.warning(self, "Barlag ýalňyşlygy", f"Faýl: {path.name}\n{msg}")

    def _restore_selected_backup(self) -> None:
        row = self.backups_table.currentRow()
        if not (0 <= row < len(self.backups_list)):
            show_toast(self, "Dikeltmek üçin tablisadan nusgany saýlaň.", kind="info")
            return
        self._confirm_and_restore(self.backups_list[row]["path"])

    def _restore_from_external_file(self) -> None:
        cur_dir = self.backup_dir_input.text().strip() or str(BackupService.get_backup_directory())
        file_path, _ = QFileDialog.getOpenFileName(
            self, "SQLite ätiýaçlyk nusga faýlyny saýlaň", cur_dir, "SQLite Database (*.db *.sqlite)"
        )
        if file_path:
            self._confirm_and_restore(Path(file_path))

    def _confirm_and_restore(self, backup_path: Path) -> None:
        ok, msg = BackupService.verify_backup(backup_path)
        if not ok:
            QMessageBox.critical(self, "Faýl zeperlenen ýa-da gabat gelmeýär", f"Barlagdan geçmedi:\n{msg}")
            return
        confirm = QMessageBox.warning(
            self,
            "Maglumat bazasyny dikeltmegi tassyklamak",
            f"Häzirki işjeň bazany şu nusga bilen çalyşmalymy?\n«{backup_path.name}»\n\n"
            f"Barlag: {msg}\nDikeltmezden öň gorag nusgasy (pre_restore_safety_*.db) dörediler.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            safety = BackupService.restore_backup(backup_path, create_safety_backup=True)
            self.refresh_data()
            safety_note = f" (gorag nusgasy: {Path(safety).name})" if safety else ""
            show_toast(
                self, f"Maglumat bazasy «{backup_path.name}» faýlyndan dikeldildi{safety_note}.", kind="success", duration_ms=4500
            )
        except (OSError, ValueError, sqlite3.Error) as e:
            QMessageBox.critical(self, "Dikeltme ýalňyşlygy", f"Maglumat bazasyny dikeldip bolmady:\n{e}")

    def _update_from_zip(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self, "Täze MobileStore Windows ZIP arhiwini saýlaň", str(Path.home()), "ZIP Archive (*.zip)"
        )
        if not file_path:
            return
        ok, msg, _prefix = UpdateService.inspect_update_zip(file_path)
        if not ok:
            QMessageBox.warning(self, "Nädogry täzeleme arhiwi", msg)
            return
        confirm = QMessageBox.question(
            self,
            "Programmany täzelemek",
            f"Saýlanan arhiw: {Path(file_path).name}\n\n"
            "• data/ we backups/ saklanar.\n"
            "• Öňünden gorag nusgasy dörediler.\nDowam etmelimi?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        launched, result_msg = UpdateService.prepare_and_launch_update(file_path)
        if launched:
            QMessageBox.information(self, "Täzeleme başlady", result_msg)
            app = QApplication.instance()
            if app is not None:
                app.quit()
        else:
            QMessageBox.information(self, "Täzeleme maglumaty", result_msg)
            self.refresh_data()

    # ── Glossary ──────────────────────────────────────────────────────

    def _reload_glossary_tab(self) -> None:
        if not hasattr(self, "synonyms_table"):
            return
        from app.services.search_engine import list_ocr_aliases, list_synonyms

        syns = list_synonyms()
        self._synonyms_cache = syns
        self.synonyms_table.setRowCount(len(syns))
        for i, row in enumerate(syns):
            c0 = QTableWidgetItem(row.term)
            c0.setData(Qt.ItemDataRole.UserRole, row.id)
            c1 = QTableWidgetItem(row.expansions)
            self.synonyms_table.setItem(i, 0, c0)
            self.synonyms_table.setItem(i, 1, c1)

        aliases = list_ocr_aliases()
        self._ocr_aliases_cache = aliases
        self.ocr_aliases_table.setRowCount(len(aliases))
        for i, a in enumerate(aliases):
            c0 = QTableWidgetItem(a["raw_text"])
            c0.setData(Qt.ItemDataRole.UserRole, a["id"])
            prod_lbl = f"{a['product_name']} ({a['brand_model']})" if a["brand_model"] else a["product_name"]
            c1 = QTableWidgetItem(prod_lbl)
            c2 = QTableWidgetItem(str(a["usage_count"]))
            c2.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.ocr_aliases_table.setItem(i, 0, c0)
            self.ocr_aliases_table.setItem(i, 1, c1)
            self.ocr_aliases_table.setItem(i, 2, c2)

    def _on_synonym_row_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < len(getattr(self, "_synonyms_cache", [])):
            s = self._synonyms_cache[row]
            self.syn_term_input.setText(s.term)
            self.syn_exp_input.setText(s.expansions)

    def _save_synonym_entry(self) -> None:
        from app.services.search_engine import upsert_synonym

        try:
            upsert_synonym(self.syn_term_input.text(), self.syn_exp_input.text())
            self.syn_term_input.clear()
            self.syn_exp_input.clear()
            self._reload_glossary_tab()
            self._run_glossary_test_search()
            self._show_saved_indicator()
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _delete_selected_synonym(self) -> None:
        from app.services.search_engine import delete_synonym

        row = self.synonyms_table.currentRow()
        if row < 0:
            return
        item = self.synonyms_table.item(row, 0)
        if item is not None and item.data(Qt.ItemDataRole.UserRole) is not None:
            delete_synonym(int(item.data(Qt.ItemDataRole.UserRole)))
            self._reload_glossary_tab()
            self._run_glossary_test_search()
            self._show_saved_indicator()

    def _reset_default_synonyms(self) -> None:
        from app.services.search_engine import reset_default_synonyms

        reset_default_synonyms()
        self._reload_glossary_tab()
        self._run_glossary_test_search()
        show_toast(self, "Standart gözleg sözlügi dikeldildi.", kind="success")

    def _delete_selected_ocr_alias(self) -> None:
        from app.services.search_engine import delete_ocr_alias

        row = self.ocr_aliases_table.currentRow()
        if row < 0:
            return
        item = self.ocr_aliases_table.item(row, 0)
        if item is not None and item.data(Qt.ItemDataRole.UserRole) is not None:
            delete_ocr_alias(int(item.data(Qt.ItemDataRole.UserRole)))
            self._reload_glossary_tab()
            self._show_saved_indicator()

    def _rebuild_search_index(self) -> None:
        from app.services.search_engine import rebuild_fts_index

        cnt = rebuild_fts_index()
        self._run_glossary_test_search()
        show_toast(self, f"Gözleg indeksi täzelendi ({cnt} haryt).", kind="success")

    def _run_glossary_test_search(self, *_args) -> None:
        if not hasattr(self, "glossary_test_input"):
            return
        q = self.glossary_test_input.text().strip()
        if not q:
            self.glossary_test_result.setText("Synag sözüni ýazyň — netijeler şu ýerde görkeziler.")
            return
        from app.database.engine import SessionLocal
        from app.services.search_engine import search_products

        with SessionLocal() as session:
            res = search_products(session, q, limit=5, enable_fuzzy=True)
        if not res.hits:
            self.glossary_test_result.setText(
                f"Açylyşy: {res.expanded_preview or q}\nNetije: gabat gelýän haryt tapylmady."
            )
            return
        lines = [f"Açylyşy: {res.expanded_preview}"]
        for h in res.hits:
            tag = "fuzzy" if h.matched_by == "fuzzy" else "takyk"
            qty_txt = "Serwis" if getattr(h.product, "is_service", False) else f"galyndy: {h.product.stock_quantity}"
            lines.append(f"• {h.product.name} ({h.category_name or '—'}) — {qty_txt} [{tag}]")
        self.glossary_test_result.setText("\n".join(lines))
