"""Модуль отчётов и аналитики MobileStore (Hasabatlar) в современном стиле Analitika paneli."""

from __future__ import annotations

import csv
from datetime import datetime
from decimal import Decimal
from html import escape
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor, QKeySequence, QPageLayout, QPageSize, QShortcut, QTextDocument
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy import select

from app.database.engine import SessionLocal
from app.models.category import Category
from app.services.report_service import ReportService
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.report_widgets import CategoryBreakdownBar, ReportKpiCard, SegmentedBar
from app.ui.sales_page import SaleDetailsDialog
from app.ui.widgets import (
    NUM_ALIGN,
    Card,
    align_numeric_columns,
    configure_dialog_buttons,
    configure_table,
    make_button,
    make_icon_button,
    money_str,
    show_toast,
    style_combo,
)

ZERO = Decimal("0.00")


class ProductHistoryDialog(QDialog):
    """Окно полной истории движений товара (Product History)."""

    def __init__(self, product_id: int, product_name: str, parent=None) -> None:
        super().__init__(parent)
        self.product_id = product_id
        self.setWindowTitle(f"Haryt taryhy — {product_name}")
        self.setMinimumSize(780, 480)
        self.setStyleSheet(theme.STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel(f"Hereket taryhy: {product_name}")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            "Sene",
            "Amal",
            "Galyndy üýtgeşmesi",
            "Resminama",
            "Baha / Öz bahasy",
            "Jikme-jik",
        ])
        configure_table(self.table)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

        footer = QHBoxLayout()
        footer.addStretch()
        close_btn = make_button("Ýap")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        configure_dialog_buttons(self, close_btn)
        self._load()

    def _load(self) -> None:
        with SessionLocal() as session:
            events = ReportService.get_product_history(session, self.product_id)

        self.table.setRowCount(len(events))
        for i, ev in enumerate(events):
            d_str = ev["date"].strftime("%d.%m.%Y %H:%M") if ev["date"] else "—"
            vals = [
                d_str,
                ev["event_type"],
                ev["quantity_change"],
                ev["document"],
                ev["price_info"],
                ev["details"],
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (2, 3, 4):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 2:
                    is_pos = val.startswith("+")
                    cell.setForeground(QColor(theme.PROFIT_TEXT if is_pos else theme.DANGER_TEXT))
                self.table.setItem(i, c, cell)


class ImeiHistoryDialog(QDialog):
    """Окно полной непрерывной истории устройства по IMEI (IMEI History)."""

    def __init__(self, stock_item_id: int, imei_label: str, model_name: str, parent=None) -> None:
        super().__init__(parent)
        self.stock_item_id = stock_item_id
        self.setWindowTitle(f"IMEI taryhy — {imei_label}")
        self.setMinimumSize(780, 480)
        self.setStyleSheet(theme.STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel(f"Enjam taryhy: {model_name} (IMEI: {imei_label})")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels([
            "Sene",
            "Tapgyr / Amal",
            "Resminama",
            "Jikme-jik",
        ])
        configure_table(self.table)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.table, 1)

        footer = QHBoxLayout()
        footer.addStretch()
        close_btn = make_button("Ýap")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        configure_dialog_buttons(self, close_btn)
        self._load()

    def _load(self) -> None:
        with SessionLocal() as session:
            events = ReportService.get_imei_history(session, self.stock_item_id)

        self.table.setRowCount(len(events))
        for i, ev in enumerate(events):
            d_str = ev["date"].strftime("%d.%m.%Y %H:%M") if ev["date"] else "—"
            vals = [d_str, ev["stage"], ev["document"], ev["details"]]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (0, 2):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(i, c, cell)


def _chip_button(text: str, checkable: bool = True) -> QPushButton:
    btn = QPushButton(text)
    btn.setObjectName("chip")
    btn.setCheckable(checkable)
    btn.setAutoDefault(False)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    return btn


class ReportsPage(QWidget):
    """Современный модуль отчётов и учёта: 4 раздела, KPI-карточки, полосы категорий, CSV/PDF."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("page")
        self.sales_rows: list[dict] = []
        self.profit_rows: list[dict] = []
        self.product_rows: list[dict] = []
        self.device_rows: list[dict] = []
        self.inventory_rows: list[dict] = []
        self.supplier_rows: list[dict] = []
        self.customer_rows: list[dict] = []

        self._active_preset = "current_month"
        self._active_currency: str | None = None
        self._sales_submode = "receipts"  # "receipts" | "items"
        self._stock_submode = "products"  # "products" | "devices" | "inventory"
        self._dirty_sections: set[int] = {0, 1, 2, 3}
        self._last_pdf_summary = ""

        self._build_ui()
        self.refresh_data()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 16, 20, 16)
        root.setSpacing(12)

        # 1. Шапка: заголовок + сегментированные разделы + экспорт
        header = QHBoxLayout()
        header.setSpacing(10)

        title = QLabel("Hasabatlar")
        title.setStyleSheet(f"font-size: 16pt; font-weight: 800; color: {theme.NAVY};")
        header.addWidget(title)

        self.section_bar = SegmentedBar([
            "Satyş we Peýda",
            "Sklad we Harytlar",
            "Üpjün edijiler",
            "Müşderiler",
        ])
        self.section_bar.currentChanged.connect(self._on_section_changed)
        header.addWidget(self.section_bar)
        header.addStretch(1)

        csv_btn = make_icon_button("CSV", "export", "ghost")
        csv_btn.setFixedHeight(34)
        csv_btn.setToolTip("Häzirki tablisany CSV faýlyna ýükle")
        csv_btn.clicked.connect(self._export_current_csv)
        header.addWidget(csv_btn)

        pdf_btn = make_icon_button("PDF", "print", "ghost")
        pdf_btn.setFixedHeight(34)
        pdf_btn.setToolTip("Häzirki hasabaty PDF görnüşinde sakla")
        pdf_btn.clicked.connect(self._export_current_pdf)
        header.addWidget(pdf_btn)

        refresh_btn = make_icon_button("Täzele", "refresh", "primary")
        refresh_btn.setFixedHeight(34)
        refresh_btn.clicked.connect(self.refresh_data)
        header.addWidget(refresh_btn)

        root.addLayout(header)

        # 2. Контекстная панель периода и валюты (видна только в «Satyş we Peýda»)
        self.period_card = Card(margins=(12, 8, 12, 8), spacing=0)
        pb = QHBoxLayout()
        pb.setSpacing(6)

        self._preset_group = QButtonGroup(self)
        self._preset_btns: dict[str, QPushButton] = {}
        for key, label in (
            ("today", "Şu gün"),
            ("current_week", "Şu hepde"),
            ("current_month", "Şu aý"),
            ("previous_month", "Geçen aý"),
            ("all_time", "Ähli wagt"),
            ("custom", "Saýlanan"),
        ):
            btn = _chip_button(label)
            btn.setChecked(key == self._active_preset)
            btn.clicked.connect(lambda _=False, k=key: self._select_preset(k))
            self._preset_group.addButton(btn)
            self._preset_btns[key] = btn
            pb.addWidget(btn)

        today = QDate.currentDate()
        self.date_from_edit = QDateEdit(QDate(today.year(), today.month(), 1))
        self.date_from_edit.setCalendarPopup(True)
        self.date_from_edit.setDisplayFormat("dd.MM.yyyy")
        self.date_from_edit.setFixedHeight(30)
        self.date_from_edit.dateChanged.connect(self._on_custom_date_changed)

        self._date_dash = QLabel("—")
        self._date_dash.setObjectName("mutedText")

        self.date_to_edit = QDateEdit(today)
        self.date_to_edit.setCalendarPopup(True)
        self.date_to_edit.setDisplayFormat("dd.MM.yyyy")
        self.date_to_edit.setFixedHeight(30)
        self.date_to_edit.dateChanged.connect(self._on_custom_date_changed)

        pb.addWidget(self.date_from_edit)
        pb.addWidget(self._date_dash)
        pb.addWidget(self.date_to_edit)
        pb.addStretch(1)

        self._curr_group = QButtonGroup(self)
        self._curr_btns: dict[str | None, QPushButton] = {}
        for c_val, c_lbl in ((None, "Ähli walýuta"), ("TMT", "TMT"), ("USD", "USD")):
            cb = _chip_button(c_lbl)
            cb.setChecked(c_val is None)
            cb.clicked.connect(lambda _=False, cv=c_val: self._select_currency(cv))
            self._curr_group.addButton(cb)
            self._curr_btns[c_val] = cb
            pb.addWidget(cb)

        self.period_card.body.addLayout(pb)
        root.addWidget(self.period_card)
        self._sync_custom_date_visibility()

        # 3. Основной стек 4 разделов
        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_sales_profit_section())
        self.stack.addWidget(self._build_stock_products_section())
        self.stack.addWidget(self._build_suppliers_section())
        self.stack.addWidget(self._build_customers_section())
        root.addWidget(self.stack, 1)

    # ==================== РАЗДЕЛ 0: SATYŞ WE PEÝDA ====================
    def _build_sales_profit_section(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self.sp_kpi_rev = ReportKpiCard("Girdeji (Satyş)", theme.SALES, theme.SALES_TEXT)
        self.sp_kpi_cogs = ReportKpiCard("Öz bahasy (COGS)", theme.PURCHASES, theme.PURCHASES)
        self.sp_kpi_profit = ReportKpiCard("Arassa peýda", theme.PROFIT, theme.PROFIT_TEXT)
        self.sp_kpi_cash = ReportKpiCard("Tölendi / Bergi", theme.NAVY, theme.NAVY)
        for i, card in enumerate((self.sp_kpi_rev, self.sp_kpi_cogs, self.sp_kpi_profit, self.sp_kpi_cash)):
            kpi_grid.addWidget(card, 0, i)
            kpi_grid.setColumnStretch(i, 1)
        lay.addLayout(kpi_grid)

        self.sp_cat_bar = CategoryBreakdownBar("Kategoriýalar boýunça peýda paýlanyşy")
        lay.addWidget(self.sp_cat_bar)

        # Панель подрежима и поиска
        sub_bar = QHBoxLayout()
        sub_bar.setSpacing(8)
        self._sp_sub_group = QButtonGroup(self)
        self._sp_receipts_btn = _chip_button("Çekler boýunça")
        self._sp_items_btn = _chip_button("Harytlar boýunça (COGS / Marža)")
        self._sp_receipts_btn.setChecked(True)
        self._sp_sub_group.addButton(self._sp_receipts_btn)
        self._sp_sub_group.addButton(self._sp_items_btn)
        self._sp_receipts_btn.clicked.connect(lambda: self._switch_sales_submode("receipts"))
        self._sp_items_btn.clicked.connect(lambda: self._switch_sales_submode("items"))
        sub_bar.addWidget(self._sp_receipts_btn)
        sub_bar.addWidget(self._sp_items_btn)

        self.sales_search = QLineEdit()
        self.sales_search.setPlaceholderText("Çek, haryt, IMEI ýa-da müşderi boýunça gözleg… (Ctrl+K)")
        self.sales_search.setClearButtonEnabled(True)
        self.sales_search.setFixedHeight(32)
        self.sales_search.textChanged.connect(self._filter_sales_profit_tables)
        sub_bar.addWidget(self.sales_search, 1)
        lay.addLayout(sub_bar)

        self.sp_table_stack = QStackedWidget()

        # Таблица чеков
        self.sales_table = QTableWidget(0, 10)
        self.sales_table.setHorizontalHeaderLabels([
            "Çek",
            "Sene",
            "Harytlar (Ady • Kategoriýa • Model)",
            "Müşderi",
            "Sany",
            "Walýuta",
            "Girdeji",
            "Peýda",
            "Tölendi",
            "Status / Bergi",
        ])
        configure_table(self.sales_table, stretch_col=2, row_height=40)
        align_numeric_columns(self.sales_table, (6, 7, 8))
        self.sales_table.cellDoubleClicked.connect(self._open_sales_report_receipt)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            sc = QShortcut(QKeySequence(key), self.sales_table)
            sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            sc.activated.connect(lambda: self._open_sales_report_receipt(self.sales_table.currentRow(), 0))
        self.sp_table_stack.addWidget(self.sales_table)

        # Таблица маржи по позициям (COGS)
        self.profit_table = QTableWidget(0, 9)
        self.profit_table.setHorizontalHeaderLabels([
            "Çek",
            "Sene",
            "Haryt",
            "IMEI",
            "Sany",
            "Walýuta",
            "Satyş bahasy",
            "Öz bahasy (COGS)",
            "Peýda (Marža)",
        ])
        configure_table(self.profit_table, stretch_col=2, row_height=40)
        align_numeric_columns(self.profit_table, (6, 7, 8))
        self.sp_table_stack.addWidget(self.profit_table)

        lay.addWidget(self.sp_table_stack, 1)
        return w

    # ==================== РАЗДЕЛ 1: SKLAD WE HARYTLAR ====================
    def _build_stock_products_section(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self.st_kpi_val = ReportKpiCard("Sklad jemi baha", theme.PURCHASES, theme.PURCHASES)
        self.st_kpi_units = ReportKpiCard("Jemi galyndy", theme.NAVY, theme.NAVY)
        self.st_kpi_low = ReportKpiCard("Az galyndy", theme.WARN, theme.WARN_TEXT)
        self.st_kpi_out = ReportKpiCard("Skladda ýok", theme.DANGER, theme.DANGER_TEXT)
        for i, card in enumerate((self.st_kpi_val, self.st_kpi_units, self.st_kpi_low, self.st_kpi_out)):
            kpi_grid.addWidget(card, 0, i)
            kpi_grid.setColumnStretch(i, 1)
        lay.addLayout(kpi_grid)

        self.st_cat_bar = CategoryBreakdownBar("Kategoriýalar boýunça sklad bahasy")
        lay.addWidget(self.st_cat_bar)

        # Панель подрежима, фильтров и поиска
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self._st_sub_group = QButtonGroup(self)
        self._st_prod_btn = _chip_button("Harytlar we taryh")
        self._st_dev_btn = _chip_button("Enjamlar (IMEI)")
        self._st_inv_btn = _chip_button("Galyndy ýagdaýy")
        self._st_prod_btn.setChecked(True)
        for btn, mode in (
            (self._st_prod_btn, "products"),
            (self._st_dev_btn, "devices"),
            (self._st_inv_btn, "inventory"),
        ):
            self._st_sub_group.addButton(btn)
            btn.clicked.connect(lambda _=False, m=mode: self._switch_stock_submode(m))
            bar.addWidget(btn)

        self.prod_cat_combo = style_combo(QComboBox())
        self.prod_cat_combo.setFixedHeight(32)
        self.prod_cat_combo.addItem("Ähli kategoriýalar", None)
        self.prod_cat_combo.currentIndexChanged.connect(self._reload_active_stock_subview)
        bar.addWidget(self.prod_cat_combo)

        self.dev_status_combo = style_combo(QComboBox())
        self.dev_status_combo.setFixedHeight(32)
        self.dev_status_combo.addItem("Ähli statuslar", None)
        self.dev_status_combo.addItem("Skladda bar", "in_stock")
        self.dev_status_combo.addItem("Satyldy", "sold")
        self.dev_status_combo.currentIndexChanged.connect(self._load_devices_report)
        self.dev_status_combo.setVisible(False)
        bar.addWidget(self.dev_status_combo)

        self.prod_search = QLineEdit()
        self.prod_search.setPlaceholderText("Haryt, SKU, IMEI ýa-da model boýunça gözleg… (Ctrl+K)")
        self.prod_search.setClearButtonEnabled(True)
        self.prod_search.setFixedHeight(32)
        self.prod_search.textChanged.connect(self._reload_active_stock_subview)
        bar.addWidget(self.prod_search, 1)

        self.st_history_btn = make_icon_button("Hereket taryhy", "history", "primary")
        self.st_history_btn.setFixedHeight(32)
        self.st_history_btn.clicked.connect(self._open_active_stock_history)
        bar.addWidget(self.st_history_btn)
        lay.addLayout(bar)

        self.st_table_stack = QStackedWidget()

        # Подвид 0: Товары и обороты
        self.products_table = QTableWidget(0, 10)
        self.products_table.setHorizontalHeaderLabels([
            "SKU",
            "Haryt",
            "Kategoriýa",
            "Galyndy",
            "Alyndy",
            "Satyldy",
            "Girdeji (USD / TMT)",
            "COGS (USD / TMT)",
            "Peýda (USD / TMT)",
            "Soňky satyş",
        ])
        configure_table(self.products_table, stretch_col=1, row_height=40)
        self.products_table.cellDoubleClicked.connect(lambda _r, _c: self._open_selected_product_history())
        self.st_table_stack.addWidget(self.products_table)

        # Подвид 1: IMEI устройства
        self.devices_table = QTableWidget(0, 10)
        self.devices_table.setHorizontalHeaderLabels([
            "IMEI 1",
            "Model",
            "Ýagdaýy",
            "Alyş senesi",
            "Üpjün ediji",
            "Öz bahasy",
            "Satyş senesi",
            "Satyş bahasy",
            "Peýda",
            "Status",
        ])
        configure_table(self.devices_table, stretch_col=1, row_height=40)
        self.devices_table.cellDoubleClicked.connect(lambda _r, _c: self._open_selected_imei_history())
        self.st_table_stack.addWidget(self.devices_table)

        # Подвид 2: Инвентарное состояние склада
        self.inventory_table = QTableWidget(0, 8)
        self.inventory_table.setHorizontalHeaderLabels([
            "SKU",
            "Ady",
            "Kategoriýa",
            "Model",
            "Skladda jemi",
            "IMEI enjamlar",
            "Ştuk / Aksessuar",
            "Galyndy ýagdaýy",
        ])
        configure_table(self.inventory_table, stretch_col=1, row_height=40)
        self.st_table_stack.addWidget(self.inventory_table)

        lay.addWidget(self.st_table_stack, 1)
        return w

    # ==================== РАЗДЕЛ 2: ÜPJÜN EDIJILER ====================
    def _build_suppliers_section(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self.sup_kpi_total = ReportKpiCard("Jemi alyşlar", theme.PURCHASES, theme.PURCHASES)
        self.sup_kpi_paid = ReportKpiCard("Tölenen", theme.PROFIT, theme.PROFIT_TEXT)
        self.sup_kpi_debt = ReportKpiCard("Dükanyň bergisi", theme.DANGER, theme.MUTED)
        for i, card in enumerate((self.sup_kpi_total, self.sup_kpi_paid, self.sup_kpi_debt)):
            kpi_grid.addWidget(card, 0, i)
            kpi_grid.setColumnStretch(i, 1)
        lay.addLayout(kpi_grid)

        top = QHBoxLayout()
        self.sup_rep_search = QLineEdit()
        self.sup_rep_search.setPlaceholderText("Üpjün edijiniň ady boýunça gözleg… (Ctrl+K)")
        self.sup_rep_search.setClearButtonEnabled(True)
        self.sup_rep_search.setFixedHeight(32)
        self.sup_rep_search.textChanged.connect(self._load_suppliers_section)
        top.addWidget(self.sup_rep_search, 1)
        lay.addLayout(top)

        self.suppliers_table = QTableWidget(0, 8)
        self.suppliers_table.setHorizontalHeaderLabels([
            "Üpjün ediji",
            "Alyşlar (Işjeň / Ýatyr.)",
            "Getirilen sany",
            "Alyş jemi (USD / TMT)",
            "Tölendi (USD / TMT)",
            "Dükanyň bergisi (USD / TMT)",
            "Üpjün edijiniň bergisi (USD / TMT)",
            "Hasaplaşyk statusy",
        ])
        configure_table(self.suppliers_table, stretch_col=0, row_height=40)
        lay.addWidget(self.suppliers_table, 1)
        return w

    # ==================== РАЗДЕЛ 3: MÜŞDERILER ====================
    def _build_customers_section(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(10)

        kpi_grid = QGridLayout()
        kpi_grid.setSpacing(10)
        self.cust_kpi_total = ReportKpiCard("Jemi satyşlar", theme.SALES, theme.SALES_TEXT)
        self.cust_kpi_paid = ReportKpiCard("Tölenen", theme.PROFIT, theme.PROFIT_TEXT)
        self.cust_kpi_debt = ReportKpiCard("Açyk bergi (Müşderi / Simurg)", theme.WARN, theme.WARN_TEXT)
        for i, card in enumerate((self.cust_kpi_total, self.cust_kpi_paid, self.cust_kpi_debt)):
            kpi_grid.addWidget(card, 0, i)
            kpi_grid.setColumnStretch(i, 1)
        lay.addLayout(kpi_grid)

        top = QHBoxLayout()
        self.cust_rep_search = QLineEdit()
        self.cust_rep_search.setPlaceholderText("Müşderiniň ady ýa-da telefony boýunça gözleg… (Ctrl+K)")
        self.cust_rep_search.setClearButtonEnabled(True)
        self.cust_rep_search.setFixedHeight(32)
        self.cust_rep_search.textChanged.connect(self._load_customers_section)
        top.addWidget(self.cust_rep_search, 1)
        lay.addLayout(top)

        self.customers_table = QTableWidget(0, 8)
        self.customers_table.setHorizontalHeaderLabels([
            "Müşderi",
            "Satyşlar (Işjeň / Ýatyr.)",
            "Çalyşyklar",
            "Satyş jemi (USD / TMT)",
            "Tölendi (USD / TMT)",
            "Müşderiniň bergisi (USD / TMT)",
            "Dükanyň müşderä bergisi (USD / TMT)",
            "Hasaplaşyk statusy",
        ])
        configure_table(self.customers_table, stretch_col=0, row_height=40)
        lay.addWidget(self.customers_table, 1)
        return w

    # ==================== НАВИГАЦИЯ И ФИЛЬТРЫ ====================
    def _on_section_changed(self, idx: int) -> None:
        self.stack.setCurrentIndex(idx)
        self.period_card.setVisible(idx == 0)
        if idx in self._dirty_sections:
            self._load_section(idx)

    def _select_preset(self, preset: str) -> None:
        self._active_preset = preset
        for k, btn in self._preset_btns.items():
            btn.setChecked(k == preset)
        if preset != "custom":
            d_from, d_to = ReportService.resolve_date_range(preset)
            if d_from and d_to:
                self.date_from_edit.blockSignals(True)
                self.date_to_edit.blockSignals(True)
                self.date_from_edit.setDate(QDate(d_from.year, d_from.month, d_from.day))
                self.date_to_edit.setDate(QDate(d_to.year, d_to.month, d_to.day))
                self.date_from_edit.blockSignals(False)
                self.date_to_edit.blockSignals(False)
        self._sync_custom_date_visibility()
        self._dirty_sections.add(0)
        if self.stack.currentIndex() == 0:
            self._load_sales_profit_section()

    def _sync_custom_date_visibility(self) -> None:
        show_dates = self._active_preset == "custom"
        self.date_from_edit.setVisible(show_dates)
        self._date_dash.setVisible(show_dates)
        self.date_to_edit.setVisible(show_dates)

    def _on_custom_date_changed(self) -> None:
        if self._active_preset != "custom":
            self._active_preset = "custom"
            for k, btn in self._preset_btns.items():
                btn.setChecked(k == "custom")
            self._sync_custom_date_visibility()
        self._dirty_sections.add(0)
        if self.stack.currentIndex() == 0:
            self._load_sales_profit_section()

    def _select_currency(self, curr: str | None) -> None:
        self._active_currency = curr
        for k, btn in self._curr_btns.items():
            btn.setChecked(k == curr)
        self._dirty_sections.add(0)
        if self.stack.currentIndex() == 0:
            self._load_sales_profit_section()

    def _get_date_range(self) -> tuple[datetime | None, datetime | None]:
        d1 = self.date_from_edit.date().toPython()
        d2 = self.date_to_edit.date().toPython()
        return ReportService.resolve_date_range(self._active_preset, d1, d2)

    def _switch_sales_submode(self, mode: str) -> None:
        self._sales_submode = mode
        self._sp_receipts_btn.setChecked(mode == "receipts")
        self._sp_items_btn.setChecked(mode == "items")
        self.sp_table_stack.setCurrentIndex(0 if mode == "receipts" else 1)

    def _switch_stock_submode(self, mode: str) -> None:
        self._stock_submode = mode
        self._st_prod_btn.setChecked(mode == "products")
        self._st_dev_btn.setChecked(mode == "devices")
        self._st_inv_btn.setChecked(mode == "inventory")
        self.prod_cat_combo.setVisible(mode in ("products", "inventory"))
        self.dev_status_combo.setVisible(mode == "devices")
        self.st_history_btn.setVisible(mode in ("products", "devices"))
        self.st_history_btn.setText("IMEI taryhy" if mode == "devices" else "Hereket taryhy")
        idx_map = {"products": 0, "devices": 1, "inventory": 2}
        self.st_table_stack.setCurrentIndex(idx_map[mode])
        self._reload_active_stock_subview()

    def _load_section(self, idx: int) -> None:
        if idx == 0:
            self._load_sales_profit_section()
        elif idx == 1:
            self._load_stock_products_section()
        elif idx == 2:
            self._load_suppliers_section()
        elif idx == 3:
            self._load_customers_section()
        self._dirty_sections.discard(idx)

    def refresh_data(self, *_args) -> None:
        self._reload_category_combo()
        self._dirty_sections = {0, 1, 2, 3}
        self._load_section(self.stack.currentIndex())

    def _reload_category_combo(self) -> None:
        cur_data = self.prod_cat_combo.currentData()
        self.prod_cat_combo.blockSignals(True)
        self.prod_cat_combo.clear()
        self.prod_cat_combo.addItem("Ähli kategoriýalar", None)
        with SessionLocal() as session:
            cats = session.scalars(select(Category).order_by(Category.name.asc())).all()
            for c in cats:
                self.prod_cat_combo.addItem(c.name, c.id)
        idx = self.prod_cat_combo.findData(cur_data)
        if idx >= 0:
            self.prod_cat_combo.setCurrentIndex(idx)
        self.prod_cat_combo.blockSignals(False)

    # ==================== ЗАГРУЗКА ДАННЫХ РАЗДЕЛОВ ====================
    def _load_sales_profit_section(self) -> None:
        d_from, d_to = self._get_date_range()
        curr = self._active_currency
        rate = SettingsService.get_default_exchange_rate()
        with SessionLocal() as session:
            s_data = ReportService.get_sales_report(session, d_from, d_to, curr)
            p_data = ReportService.get_profit_report(session, d_from, d_to, curr)

        su, st = s_data["by_currency"]["USD"], s_data["by_currency"]["TMT"]
        pu, pt = p_data["by_currency"]["USD"], p_data["by_currency"]["TMT"]

        rev_eq = (st["revenue"] + su["revenue"] * rate).quantize(Decimal("0.01"))
        cogs_eq = (pt["cogs"] + pu["cogs"] * rate).quantize(Decimal("0.01"))
        prof_eq = (pt["gross_profit"] + pu["gross_profit"] * rate).quantize(Decimal("0.01"))
        paid_eq = (st["paid"] + su["paid"] * rate).quantize(Decimal("0.01"))
        debt_eq = (st["customer_debt"] + su["customer_debt"] * rate).quantize(Decimal("0.01"))
        realized_rev_eq = (pt["revenue"] + pu["revenue"] * rate).quantize(Decimal("0.01"))
        margin_pct = (
            round((prof_eq / realized_rev_eq) * 100, 1) if realized_rev_eq > ZERO else 0.0
        )

        canc_cnt = s_data["cancelled_receipts_count"]
        act_cnt = s_data["active_receipts_count"]
        rev_badge = f"{act_cnt} çek" + (f" • {canc_cnt} ýat." if canc_cnt else "")
        self.sp_kpi_rev.set_values(
            f"{money_str(rev_eq)} TMT",
            f"${money_str(su['revenue'])}  |  {money_str(st['revenue'])} TMT • {s_data['units_sold']} sany",
            badge_text=rev_badge,
            badge_bg=theme.ACCENT_BG,
            badge_fg=theme.SALES_TEXT,
        )
        self.sp_kpi_cogs.set_values(
            f"{money_str(cogs_eq)} TMT",
            f"${money_str(pu['cogs'])}  |  {money_str(pt['cogs'])} TMT",
        )
        m_bg = theme.PROFIT_BG if prof_eq >= ZERO else theme.DANGER_BG
        m_fg = theme.PROFIT_TEXT if prof_eq >= ZERO else theme.DANGER_TEXT
        self.sp_kpi_profit.set_values(
            f"{money_str(prof_eq)} TMT",
            f"${money_str(pu['gross_profit'])}  |  {money_str(pt['gross_profit'])} TMT",
            badge_text=f"Marža {margin_pct}%",
            badge_bg=m_bg,
            badge_fg=m_fg,
            value_color=theme.PROFIT_TEXT if prof_eq >= ZERO else theme.DANGER_TEXT,
        )
        self.sp_kpi_cash.set_values(
            f"{money_str(paid_eq)} TMT",
            f"Bergi / Simurg: {money_str(debt_eq)} TMT" if debt_eq > ZERO else "Ähli çekler tölendi",
            badge_text="Açyk bergi bar" if debt_eq > ZERO else "Doly tölendi",
            badge_bg=theme.WARN_BG if debt_eq > ZERO else theme.PROFIT_BG,
            badge_fg=theme.WARN_TEXT if debt_eq > ZERO else theme.PROFIT_TEXT,
        )

        # Полоса распределения прибыли по категориям
        cat_prof: dict[str, Decimal] = {}
        for r in p_data["rows"]:
            c_name = r.get("category") or "Kategoriýasyz"
            val_tmt = r["gross_profit"] * rate if r["currency"] == "USD" else r["gross_profit"]
            if val_tmt > ZERO:
                cat_prof[c_name] = cat_prof.get(c_name, ZERO) + val_tmt
        cat_items = [
            (k, float(v), f"{money_str(v)} TMT")
            for k, v in sorted(cat_prof.items(), key=lambda x: x[1], reverse=True)
        ]
        self.sp_cat_bar.set_items(
            cat_items,
            right_hint=f"Jemi peýda: {money_str(prof_eq)} TMT",
            empty_text="Bu döwürde peýda paýlanyşy üçin maglumat ýok",
        )

        self._last_pdf_summary = (
            f"Girdeji: {money_str(rev_eq)} TMT | COGS: {money_str(cogs_eq)} TMT | "
            f"Peýda: {money_str(prof_eq)} TMT (Marža {margin_pct}%) | Tölendi: {money_str(paid_eq)} TMT"
        )

        self.sales_rows = s_data["rows"]
        self.profit_rows = p_data["rows"]
        self._filter_sales_profit_tables()

    def _filter_sales_profit_tables(self, *_args) -> None:
        q = self.sales_search.text().strip().lower()

        # 1. Таблица чеков
        filtered_sales = [
            r for r in self.sales_rows
            if not q or q in (
                f"{r['receipt_number']} {r.get('items_summary', '')} {r['customer_name']}"
            ).lower()
        ]
        self._filtered_sales_rows = filtered_sales
        self.sales_table.setRowCount(len(filtered_sales))
        for i, r in enumerate(filtered_sales):
            d_str = r["sale_date"].strftime("%d.%m.%Y %H:%M") if r["sale_date"] else "—"
            if r["status"] == "cancelled":
                st_txt = "Ýatyryldy"
            elif r["customer_debt"] > 0:
                st_txt = f"Bergi: {money_str(r['customer_debt'])} {r['currency']}"
            else:
                st_txt = "Tölendi"

            prof_val = r.get("profit_amount", ZERO)
            if r["status"] == "cancelled":
                prof_txt = "—"
            else:
                p_sign = "+" if prof_val >= 0 else "−"
                prof_txt = f"{p_sign}{money_str(abs(prof_val))}"

            vals = [
                r["receipt_number"],
                d_str,
                r.get("items_summary", "—"),
                r["customer_name"],
                str(r["units"]),
                r["currency"],
                money_str(r["total_amount"]),
                prof_txt,
                money_str(r["paid_amount"]),
                st_txt,
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (6, 7, 8):
                    cell.setTextAlignment(NUM_ALIGN)
                elif c in (4, 5, 9):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 2:
                    cell.setToolTip(r.get("items_summary", ""))
                if r["status"] == "cancelled":
                    cell.setForeground(QColor(theme.DANGER_TEXT))
                elif c == 7:
                    cell.setForeground(QColor(theme.PROFIT_TEXT if prof_val >= 0 else theme.DANGER_TEXT))
                elif c == 9 and r["customer_debt"] > 0:
                    cell.setForeground(QColor(theme.SALES_TEXT))
                elif c == 9:
                    cell.setForeground(QColor(theme.PROFIT_TEXT))
                self.sales_table.setItem(i, c, cell)

        # 2. Таблица позиций COGS / маржи
        filtered_prof = [
            r for r in self.profit_rows
            if not q or q in (
                f"{r['receipt_number']} {r.get('product_display', r['product_name'])} {r['imei']}"
            ).lower()
        ]
        self.profit_table.setRowCount(len(filtered_prof))
        for i, r in enumerate(filtered_prof):
            d_str = r["sale_date"].strftime("%d.%m.%Y %H:%M") if r["sale_date"] else "—"
            mpct = r["margin_pct"]
            prof_str = f"{money_str(r['gross_profit'])} ({mpct}%)"
            vals = [
                r["receipt_number"],
                d_str,
                r.get("product_display", r["product_name"]),
                r["imei"],
                str(r["quantity"]),
                r["currency"],
                money_str(r["selling_price"]),
                money_str(r["cogs"]),
                prof_str,
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (6, 7, 8):
                    cell.setTextAlignment(NUM_ALIGN)
                elif c in (4, 5):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 8:
                    if r["gross_profit"] < ZERO:
                        fg = theme.DANGER_TEXT
                    elif mpct >= Decimal(25):
                        fg = theme.PROFIT_TEXT
                    elif mpct < Decimal(10):
                        fg = theme.WARN_TEXT
                    else:
                        fg = theme.TEXT
                    cell.setForeground(QColor(fg))
                self.profit_table.setItem(i, c, cell)

    def _load_stock_products_section(self) -> None:
        rate = SettingsService.get_default_exchange_rate()
        with SessionLocal() as session:
            sv = ReportService.get_stock_valuation(session, rate)
            inv = ReportService.get_inventory_report(session)

        self.st_kpi_val.set_values(
            f"{money_str(sv['total_in_tmt'])} TMT",
            f"${money_str(sv['total_in_usd'])} USD (kurs {rate:.2f})",
        )
        self.st_kpi_units.set_values(
            f"{inv['total_units']:,} sany",
            f"{inv['total_devices']} IMEI enjam  •  {inv['total_accessories']} aksessuar",
        )
        low_c = inv["low_stock_count"]
        self.st_kpi_low.set_values(
            f"{low_c} haryt",
            "Iň az çäkden pes" if low_c else "Az galyndy ýok",
            value_color=theme.WARN_TEXT if low_c else theme.MUTED,
        )
        out_c = inv["out_of_stock_count"]
        self.st_kpi_out.set_values(
            f"{out_c} haryt",
            "Täze sargyt gerek" if out_c else "Gutaran haryt ýok",
            value_color=theme.DANGER_TEXT if out_c else theme.MUTED,
        )

        cat_items = [
            (c["category_name"], float(c["total_in_tmt"]), f"{money_str(c['total_in_tmt'])} TMT")
            for c in sv.get("by_category", [])
        ]
        self.st_cat_bar.set_items(
            cat_items,
            right_hint=f"{sv['total_units']} sany • {money_str(sv['total_in_tmt'])} TMT",
        )
        self._inv_cached_rows = inv["rows"]
        self._reload_active_stock_subview()

    def _reload_active_stock_subview(self, *_args) -> None:
        if self._stock_submode == "products":
            self._load_products_report()
        elif self._stock_submode == "devices":
            self._load_devices_report()
        else:
            self._load_inventory_report()

    def _load_products_report(self) -> None:
        cat_id = self.prod_cat_combo.currentData()
        query = self.prod_search.text().strip()
        with SessionLocal() as session:
            self.product_rows = ReportService.get_product_report(session, cat_id, query)

        self.products_table.setRowCount(len(self.product_rows))
        for i, r in enumerate(self.product_rows):
            last_str = r["last_sale_date"].strftime("%d.%m.%Y %H:%M") if r["last_sale_date"] else "—"
            vals = [
                r["sku"],
                r["name"],
                r["category"],
                str(r["current_stock"]),
                str(r["quantity_purchased"]),
                str(r["quantity_sold"]),
                f"${money_str(r['revenue_usd'])} / {money_str(r['revenue_tmt'])} m.",
                f"${money_str(r['cogs_usd'])} / {money_str(r['cogs_tmt'])} m.",
                f"${money_str(r['profit_usd'])} / {money_str(r['profit_tmt'])} m.",
                last_str,
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c >= 3:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.products_table.setItem(i, c, cell)

    def _load_devices_report(self, *_args) -> None:
        st_filter = self.dev_status_combo.currentData()
        query = self.prod_search.text().strip()
        with SessionLocal() as session:
            self.device_rows = ReportService.get_device_report(session, query, st_filter)

        self.devices_table.setRowCount(len(self.device_rows))
        for i, r in enumerate(self.device_rows):
            p_date = r["purchase_date"].strftime("%d.%m.%Y") if r["purchase_date"] else "—"
            s_date = r["sale_date"].strftime("%d.%m.%Y %H:%M") if r["sale_date"] else "—"
            sell_txt = (
                f"{money_str(r['selling_price'])} {r['sale_currency']}"
                if r["selling_price"] is not None
                else "—"
            )
            prof_txt = (
                f"{money_str(r['profit'])} {r['sale_currency']}"
                if r["profit"] is not None
                else "—"
            )
            vals = [
                r["imei1"],
                r["model_name"],
                "Täze" if r["condition"] == "new" else "B/U",
                p_date,
                r["supplier"],
                f"{money_str(r['purchase_cost'])} {r['cost_currency']}",
                s_date,
                sell_txt,
                prof_txt,
                r["status_label"],
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (2, 3, 5, 6, 7, 8, 9):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 9:
                    cell.setForeground(
                        QColor(theme.PROFIT_TEXT if r["status"] == "in_stock" else theme.MUTED)
                    )
                self.devices_table.setItem(i, c, cell)

    def _load_inventory_report(self) -> None:
        cat_name = self.prod_cat_combo.currentText() if self.prod_cat_combo.currentData() is not None else None
        q = self.prod_search.text().strip().lower()
        rows = getattr(self, "_inv_cached_rows", [])
        filtered = [
            r for r in rows
            if (cat_name is None or r["category"] == cat_name)
            and (not q or q in f"{r['sku']} {r['name']} {r['category']} {r['model']}".lower())
        ]
        self.inventory_rows = filtered
        self.inventory_table.setRowCount(len(filtered))
        for i, r in enumerate(filtered):
            vals = [
                r["sku"],
                r["name"],
                r["category"],
                r["model"],
                "IMEI" if r["stock_quantity"] is None else str(r["stock_quantity"]),
                str(r["imei_devices"]),
                str(r["quantitative_units"]),
                r["state"],
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (4, 5, 6, 7):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 7:
                    color = (
                        theme.DANGER_TEXT
                        if r["state"] == "Skladda ýok"
                        else (theme.WARN_TEXT if r["state"] == "Az galyndy" else theme.PROFIT_TEXT)
                    )
                    cell.setForeground(QColor(color))
                self.inventory_table.setItem(i, c, cell)

    def _load_suppliers_section(self, *_args) -> None:
        query = self.sup_rep_search.text().strip()
        rate = SettingsService.get_default_exchange_rate()
        with SessionLocal() as session:
            self.supplier_rows = ReportService.get_supplier_report(session, query)

        tot_u = sum((r["total_usd"] for r in self.supplier_rows), ZERO)
        tot_t = sum((r["total_tmt"] for r in self.supplier_rows), ZERO)
        paid_u = sum((r["paid_usd"] for r in self.supplier_rows), ZERO)
        paid_t = sum((r["paid_tmt"] for r in self.supplier_rows), ZERO)
        debt_u = sum((r["debt_usd"] for r in self.supplier_rows), ZERO)
        debt_t = sum((r["debt_tmt"] for r in self.supplier_rows), ZERO)

        self.sup_kpi_total.set_values(
            f"{money_str(tot_t + tot_u * rate)} TMT",
            f"${money_str(tot_u)}  |  {money_str(tot_t)} TMT • {len(self.supplier_rows)} üpjün ediji",
        )
        self.sup_kpi_paid.set_values(
            f"{money_str(paid_t + paid_u * rate)} TMT",
            f"${money_str(paid_u)}  |  {money_str(paid_t)} TMT",
        )
        has_d = debt_u > ZERO or debt_t > ZERO
        self.sup_kpi_debt.set_values(
            f"{money_str(debt_t + debt_u * rate)} TMT",
            f"${money_str(debt_u)}  |  {money_str(debt_t)} TMT" if has_d else "Üpjün edijilere bergi ýok",
            value_color=theme.DANGER_TEXT if has_d else theme.MUTED,
        )

        self.suppliers_table.setRowCount(len(self.supplier_rows))
        for i, r in enumerate(self.supplier_rows):
            has_debt = (
                r["debt_usd"] > 0
                or r["debt_tmt"] > 0
                or r["supplier_owes_usd"] > 0
                or r["supplier_owes_tmt"] > 0
            )
            status = "Açyk balans bar" if has_debt else "Hasaplaşyk ýapyldy"
            vals = [
                r["supplier_name"],
                f"{r['active_purchases']} / {r['cancelled_purchases']}",
                str(r["units_supplied"]),
                f"${money_str(r['total_usd'])} / {money_str(r['total_tmt'])} m.",
                f"${money_str(r['paid_usd'])} / {money_str(r['paid_tmt'])} m.",
                f"${money_str(r['debt_usd'])} / {money_str(r['debt_tmt'])} m.",
                f"${money_str(r['supplier_owes_usd'])} / {money_str(r['supplier_owes_tmt'])} m.",
                status,
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c >= 1:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 7:
                    cell.setForeground(QColor(theme.SALES_TEXT if has_debt else theme.PROFIT_TEXT))
                self.suppliers_table.setItem(i, c, cell)

    def _load_customers_section(self, *_args) -> None:
        query = self.cust_rep_search.text().strip()
        rate = SettingsService.get_default_exchange_rate()
        with SessionLocal() as session:
            self.customer_rows = ReportService.get_customer_report(session, query)

        tot_u = sum((r["total_usd"] for r in self.customer_rows), ZERO)
        tot_t = sum((r["total_tmt"] for r in self.customer_rows), ZERO)
        paid_u = sum((r["paid_usd"] for r in self.customer_rows), ZERO)
        paid_t = sum((r["paid_tmt"] for r in self.customer_rows), ZERO)
        debt_u = sum((r["debt_usd"] for r in self.customer_rows), ZERO)
        debt_t = sum((r["debt_tmt"] for r in self.customer_rows), ZERO)

        self.cust_kpi_total.set_values(
            f"{money_str(tot_t + tot_u * rate)} TMT",
            f"${money_str(tot_u)}  |  {money_str(tot_t)} TMT • {len(self.customer_rows)} müşderi",
        )
        self.cust_kpi_paid.set_values(
            f"{money_str(paid_t + paid_u * rate)} TMT",
            f"${money_str(paid_u)}  |  {money_str(paid_t)} TMT",
        )
        has_d = debt_u > ZERO or debt_t > ZERO
        self.cust_kpi_debt.set_values(
            f"{money_str(debt_t + debt_u * rate)} TMT",
            f"${money_str(debt_u)}  |  {money_str(debt_t)} TMT" if has_d else "Açyk bergi ýok",
            value_color=theme.WARN_TEXT if has_d else theme.MUTED,
        )

        self.customers_table.setRowCount(len(self.customer_rows))
        for i, r in enumerate(self.customer_rows):
            has_debt = (
                r["debt_usd"] > 0
                or r["debt_tmt"] > 0
                or r["store_owes_usd"] > 0
                or r["store_owes_tmt"] > 0
            )
            status = "Açyk balans bar" if has_debt else "Hasaplaşyk ýapyldy"
            vals = [
                r["customer_label"],
                f"{r['active_sales']} / {r['cancelled_sales']}",
                str(r["exchanges_count"]),
                f"${money_str(r['total_usd'])} / {money_str(r['total_tmt'])} m.",
                f"${money_str(r['paid_usd'])} / {money_str(r['paid_tmt'])} m.",
                f"${money_str(r['debt_usd'])} / {money_str(r['debt_tmt'])} m.",
                f"${money_str(r['store_owes_usd'])} / {money_str(r['store_owes_tmt'])} m.",
                status,
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c >= 1:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 7:
                    cell.setForeground(QColor(theme.SALES_TEXT if has_debt else theme.PROFIT_TEXT))
                self.customers_table.setItem(i, c, cell)

    # ==================== ДЕТАЛИЗАЦИЯ И ЭКСПОРТ ====================
    def _open_sales_report_receipt(self, row: int, _col: int) -> None:
        src = getattr(self, "_filtered_sales_rows", self.sales_rows)
        if not (0 <= row < len(src)):
            return
        sale_id = src[row]["sale_id"]
        dlg = SaleDetailsDialog(sale_id, self)
        dlg.exec()
        self.refresh_data()

    def _open_active_stock_history(self) -> None:
        if self._stock_submode == "devices":
            self._open_selected_imei_history()
        else:
            self._open_selected_product_history()

    def _open_selected_product_history(self) -> None:
        row = self.products_table.currentRow()
        if not (0 <= row < len(self.product_rows)):
            show_toast(self, "Hereket taryhyny açmak üçin tablisadan haryt saýlaň.", kind="info")
            return
        p = self.product_rows[row]
        dlg = ProductHistoryDialog(p["product_id"], p["name"], self)
        dlg.exec()

    def _open_selected_imei_history(self) -> None:
        row = self.devices_table.currentRow()
        if not (0 <= row < len(self.device_rows)):
            show_toast(self, "IMEI-niň doly taryhyny açmak üçin tablisadan enjam saýlaň.", kind="info")
            return
        d = self.device_rows[row]
        dlg = ImeiHistoryDialog(d["stock_item_id"], d["imei1"], d["model_name"], self)
        dlg.exec()

    def _current_report_meta(self) -> tuple[str, str, QTableWidget]:
        sec = self.stack.currentIndex()
        if sec == 0:
            if self._sales_submode == "items":
                return "profit_report", "Peýda hasabaty (COGS)", self.profit_table
            return "sales_report", "Satyş hasabaty", self.sales_table
        if sec == 1:
            if self._stock_submode == "devices":
                return "device_imei_report", "Enjam hasabaty (IMEI)", self.devices_table
            if self._stock_submode == "inventory":
                return "inventory_report", "Sklad hasabaty", self.inventory_table
            return "product_report", "Haryt hasabaty", self.products_table
        if sec == 2:
            return "supplier_report", "Üpjün edijiler hasabaty", self.suppliers_table
        return "customer_report", "Müşderiler hasabaty", self.customers_table

    def _default_export_filename(self, slug: str, ext: str) -> str:
        d_from, d_to = self._get_date_range()
        if d_from and d_to:
            period_str = f"{d_from:%Y%m%d}_{d_to:%Y%m%d}"
        else:
            period_str = f"all_{datetime.now():%Y%m%d}"
        return f"mobilestore_{slug}_{period_str}.{ext}"

    def _export_current_csv(self) -> None:
        slug, title, table = self._current_report_meta()
        default_name = self._default_export_filename(slug, "csv")

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            f"«{title}» CSV eksporty",
            str(Path.home() / default_name),
            "CSV Files (*.csv)",
        )
        if not file_path:
            return

        try:
            headers = [table.horizontalHeaderItem(c).text() for c in range(table.columnCount())]
            with Path(file_path).open("w", encoding="utf-8-sig", newline="") as f:
                writer = csv.writer(f)
                writer.writerow(headers)
                for r in range(table.rowCount()):
                    writer.writerow([
                        table.item(r, c).text() if table.item(r, c) else ""
                        for c in range(table.columnCount())
                    ])
            show_toast(self, f"CSV hasabat ýatda saklandy: {file_path}", kind="success", duration_ms=4000)
        except OSError as e:
            QMessageBox.critical(self, "Eksport ýalňyşlygy", f"CSV ýatda saklap bolmady:\n{e}")

    def _export_current_pdf(self) -> None:
        slug, title, table = self._current_report_meta()
        default_name = self._default_export_filename(slug, "pdf")

        file_path, _ = QFileDialog.getSaveFileName(
            self,
            f"«{title}» PDF eksporty",
            str(Path.home() / default_name),
            "PDF Files (*.pdf)",
        )
        if not file_path:
            return

        try:
            headers = [escape(table.horizontalHeaderItem(c).text()) for c in range(table.columnCount())]
            th_html = "".join(
                f"<th style='padding:6px;background:#F2F4F7;border:1px solid #D0D5DD;'>{h}</th>"
                for h in headers
            )
            rows_html = []
            for r in range(table.rowCount()):
                tds = "".join(
                    f"<td style='padding:5px;border:1px solid #E8EBF0;'>"
                    f"{escape(table.item(r, c).text() if table.item(r, c) else '')}</td>"
                    for c in range(table.columnCount())
                )
                rows_html.append(f"<tr>{tds}</tr>")

            now_str = datetime.now().strftime("%d.%m.%Y %H:%M")
            summary_html = (
                f"<p style='font-weight:600;color:#1B2A41;background:#F8F9FB;"
                f"padding:6px 10px;border:1px solid #E8EBF0;'>{escape(self._last_pdf_summary)}</p>"
                if self.stack.currentIndex() == 0 and self._last_pdf_summary
                else ""
            )
            html = f"""
            <html>
            <head><meta charset="utf-8"></head>
            <body style="font-family: sans-serif; font-size: 9pt; color: #1D2939;">
                <h2 style="margin-bottom:4px;">MobileStore — {escape(title)}</h2>
                <p style="color:#667085; margin-top:0;">Taýýarlandy: {now_str}</p>
                {summary_html}
                <table width="100%" cellspacing="0" cellpadding="3" style="border-collapse:collapse;">
                    <thead><tr>{th_html}</tr></thead>
                    <tbody>{''.join(rows_html)}</tbody>
                </table>
            </body>
            </html>
            """

            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
            printer.setOutputFileName(file_path)
            printer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
            printer.setPageOrientation(QPageLayout.Orientation.Landscape)

            doc = QTextDocument()
            doc.setHtml(html)
            doc.print_(printer)

            show_toast(self, f"PDF hasabat ýatda saklandy: {file_path}", kind="success", duration_ms=4000)
        except Exception as e:  # noqa: BLE001
            QMessageBox.critical(self, "PDF eksport ýalňyşlygy", f"PDF döredip bolmady:\n{e}")
