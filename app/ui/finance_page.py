from datetime import datetime, time
from decimal import Decimal

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.exc import SQLAlchemyError

from app.database.engine import SessionLocal
from app.services.finance_service import FinanceService
from app.services.report_service import ReportService
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.icons import make_icon
from app.ui.purchase_page import PurchaseDetailsDialog
from app.ui.report_widgets import CategoryBreakdownBar, ReportKpiCard
from app.ui.sales_page import SaleDetailsDialog
from app.ui.table_system import BulkActionBar, export_table_to_csv, summarize_selected_rows
from app.ui.widgets import (
    NUM_ALIGN,
    Card,
    ClickableCard,
    align_numeric_columns,
    configure_dialog_buttons,
    configure_table,
    make_button,
    make_icon_button,
    money_str,
    show_toast,
    style_combo,
)


class ExpenseDialog(QDialog):
    """Окно регистрации операционного расхода магазина."""

    def __init__(
        self,
        parent=None,
        initial_category: str = "",
        initial_amount: float | Decimal | None = None,
        initial_currency: str = "",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Çykdajy hasaba almak")
        self.setMinimumWidth(450)
        self.setStyleSheet(theme.STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        title = QLabel("Täze çykdajy")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        form = QFormLayout()
        form.setSpacing(10)

        self.category_input = style_combo(QComboBox())
        self.category_input.setEditable(True)
        self.category_input.addItems([
            "Kärende",
            "Aýlyk",
            "Kommunal hyzmatlar",
            "Logistika we eltip bermek",
            "Mahabat we marketing",
            "Hojalyk zerurlyklary",
            "Beýleki çykdajylar",
        ])

        self.currency_combo = style_combo(QComboBox())
        self.currency_combo.addItems(["TMT", "USD"])

        self.amount_spin = QDoubleSpinBox()
        self.amount_spin.setRange(0, 10000000)
        self.amount_spin.setDecimals(2)
        self.amount_spin.setMinimumHeight(38)

        self.rate_spin = QDoubleSpinBox()
        self.rate_spin.setRange(0.0001, 100000)
        self.rate_spin.setDecimals(4)
        self.rate_spin.setValue(float(SettingsService.get_default_exchange_rate()))
        self.rate_spin.setMinimumHeight(38)

        self.desc_input = QLineEdit()
        self.desc_input.setPlaceholderText("Bellik / tölegiň maksady...")

        form.addRow("Çykdajy kategoriýasy *", self.category_input)
        form.addRow("Walýuta *", self.currency_combo)
        form.addRow("Jemi *", self.amount_spin)
        form.addRow("Kurs (1 USD = X TMT) *", self.rate_spin)
        form.addRow("Düşündiriş", self.desc_input)
        root.addLayout(form)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel_btn = make_button("Ýatyr")
        cancel_btn.clicked.connect(self.reject)
        save_btn = make_button("Çykdajyny ýatda sakla", "primary")
        save_btn.clicked.connect(self._save)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(save_btn)
        root.addLayout(buttons)

        configure_dialog_buttons(self, save_btn, cancel_btn)
        if initial_category:
            self.category_input.setCurrentText(initial_category)
        if initial_currency in ("TMT", "USD"):
            self.currency_combo.setCurrentText(initial_currency)
        if initial_amount is not None and float(initial_amount) > 0:
            self.amount_spin.setValue(float(initial_amount))
        self.amount_spin.setFocus()
        self.amount_spin.selectAll()

    def _save(self) -> None:
        cat = self.category_input.currentText().strip()
        amt = Decimal(f"{self.amount_spin.value():.2f}")
        cur = self.currency_combo.currentText()
        rate = Decimal(f"{self.rate_spin.value():.4f}")
        desc = self.desc_input.text().strip() or None

        if not cat:
            QMessageBox.warning(self, "Ýalňyşlyk", "Çykdajy kategoriýasyny görkeziň.")
            return
        if amt <= 0:
            QMessageBox.warning(self, "Ýalňyşlyk", "Çykdajy mukdary noldan uly bolmaly.")
            return

        try:
            with SessionLocal() as session:
                FinanceService.record_expense(
                    session=session,
                    category=cat,
                    amount=amt,
                    currency=cur,
                    exchange_rate=rate,
                    description=desc,
                )
                session.commit()
            show_toast(
                self.parentWidget() or self,
                f"Çykdajy hasaba alyndy: {money_str(amt)} {cur} ({cat})",
                kind="success",
            )
            self.accept()
        except (ValueError, TypeError, SQLAlchemyError) as e:
            QMessageBox.warning(self, "Ýalňyşlyk", str(e))


class CashAdjustmentDialog(QDialog):
    """Окно создания корректирующей / сторнирующей кассовой записи."""

    def __init__(self, reference_entry: dict | None = None, parent=None) -> None:
        super().__init__(parent)
        self.reference_entry = reference_entry
        self.setWindowTitle("Maliýe düzediş / Storno")
        self.setMinimumWidth(460)
        self.setStyleSheet(theme.STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(14)

        title = QLabel("Düzediş ýazgysy")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        note = QLabel(
            "Asyl amallar pozulmaýar we üýtgedilmeýär.\n"
            "Düzediş sebäbi görkezilip žurnalda aýratyn ýazgy döredýär."
        )
        note.setObjectName("mutedText")
        note.setWordWrap(True)
        root.addWidget(note)

        form = QFormLayout()
        form.setSpacing(10)

        self.direction_combo = style_combo(QComboBox())
        self.direction_combo.addItem("Kassa girdeji (+)", "income")
        self.direction_combo.addItem("Kassadan çykdajy (−)", "expense")

        self.currency_combo = style_combo(QComboBox())
        self.currency_combo.addItems(["TMT", "USD"])

        self.amount_spin = QDoubleSpinBox()
        self.amount_spin.setRange(0, 10000000)
        self.amount_spin.setDecimals(2)
        self.amount_spin.setMinimumHeight(38)

        self.rate_spin = QDoubleSpinBox()
        self.rate_spin.setRange(0.0001, 100000)
        self.rate_spin.setDecimals(4)
        self.rate_spin.setValue(float(SettingsService.get_default_exchange_rate()))
        self.rate_spin.setMinimumHeight(38)

        self.reason_input = QLineEdit()
        self.reason_input.setPlaceholderText("Düzedişiň hökmany sebäbini görkeziň...")

        if reference_entry:
            rev_dir = "expense" if reference_entry.get("is_inflow") else "income"
            idx = self.direction_combo.findData(rev_dir)
            if idx >= 0:
                self.direction_combo.setCurrentIndex(idx)
            self.currency_combo.setCurrentText(reference_entry.get("currency", "TMT"))
            self.amount_spin.setValue(float(reference_entry.get("amount", 0)))
            self.rate_spin.setValue(float(reference_entry.get("exchange_rate", 19.5)))
            self.reason_input.setText(
                f"Amal #{reference_entry['id']} storno ({reference_entry['type_label']})"
            )

        form.addRow("Amal görnüşi *", self.direction_combo)
        form.addRow("Walýuta *", self.currency_combo)
        form.addRow("Jemi *", self.amount_spin)
        form.addRow("Kurs (1 USD = X TMT) *", self.rate_spin)
        form.addRow("Sebäp *", self.reason_input)
        root.addLayout(form)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel_btn = make_button("Ýatyr")
        cancel_btn.clicked.connect(self.reject)
        save_btn = make_button("Düzedişi geçir", "primary")
        save_btn.clicked.connect(self._save)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(save_btn)
        root.addLayout(buttons)

        configure_dialog_buttons(self, save_btn, cancel_btn)
        self.amount_spin.setFocus()

    def _save(self) -> None:
        direction = self.direction_combo.currentData()
        cur = self.currency_combo.currentText()
        amt = Decimal(f"{self.amount_spin.value():.2f}")
        rate = Decimal(f"{self.rate_spin.value():.4f}")
        reason = self.reason_input.text().strip()

        if amt <= 0:
            QMessageBox.warning(self, "Ýalňyşlyk", "Düzediş mukdary noldan uly bolmaly.")
            return
        if not reason:
            QMessageBox.warning(self, "Ýalňyşlyk", "Düzedişiň sebäbini görkeziň.")
            return

        confirm = QMessageBox.question(
            self,
            "Düzedişi tassyklamak",
            f"{amt:,.2f} {cur} möçberinde maliýe düzedişini geçirmelimi?\n"
            f"Sebäbi: {reason}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return

        ref_id = self.reference_entry["id"] if self.reference_entry else None
        try:
            with SessionLocal() as session:
                FinanceService.record_cash_adjustment(
                    session=session,
                    direction=direction,
                    amount=amt,
                    currency=cur,
                    exchange_rate=rate,
                    reason=reason,
                    reference_movement_id=ref_id,
                )
                session.commit()
            show_toast(self.parentWidget() or self, "Düzediş ýazgysy üstünlikli döredildi.", kind="success")
            self.accept()
        except (ValueError, TypeError, SQLAlchemyError) as e:
            QMessageBox.warning(self, "Ýalňyşlyk", str(e))


class SimurgPayoutDialog(QDialog):
    """Окно приёма выплаты от Simurg (произвольной или готовой суммой по FIFO)."""

    def __init__(self, summary: dict, parent=None) -> None:
        super().__init__(parent)
        self.summary = summary
        self.setWindowTitle("Simurg tölegini kabul etmek")
        self.setMinimumWidth(480)
        self.setStyleSheet(theme.STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel("Simurg tölegini kabul etmek")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        tot = summary["total_debt"]
        rdy = summary["ready_amount"]
        info = QLabel(
            f"Jemi bergi: <b>{money_str(tot['TMT'])} TMT</b>  |  <b>${money_str(tot['USD'])} USD</b>   "
            f"({summary['total_items_count']} enjam)\n"
            f"Almak üçin taýýar (≥5 gün): <span style='color:{theme.GREEN}; font-weight:700;'>"
            f"{money_str(rdy['TMT'])} TMT  |  ${money_str(rdy['USD'])} USD</span> "
            f"({summary['ready_items_count']} enjam)"
        )
        info.setWordWrap(True)
        info.setStyleSheet(
            "background: #FFF8F1; border: 1px solid #FDBA74; border-radius: 8px; padding: 10px 12px;"
        )
        root.addWidget(info)

        form = QFormLayout()
        form.setSpacing(10)

        self.currency_combo = style_combo(QComboBox())
        self.currency_combo.addItems(["TMT", "USD"])
        if tot["TMT"] <= 0 and tot["USD"] > 0:
            self.currency_combo.setCurrentText("USD")
        self.currency_combo.currentTextChanged.connect(self._on_currency_changed)

        amt_row = QHBoxLayout()
        self.amount_spin = QDoubleSpinBox()
        self.amount_spin.setRange(0, 100000000)
        self.amount_spin.setDecimals(2)
        self.amount_spin.setMinimumHeight(38)
        amt_row.addWidget(self.amount_spin, 1)

        fill_ready_btn = make_button("Taýýar jemi", "link")
        fill_ready_btn.clicked.connect(self._fill_ready)
        fill_all_btn = make_button("Ähli bergi", "link")
        fill_all_btn.clicked.connect(self._fill_all)
        amt_row.addWidget(fill_ready_btn)
        amt_row.addWidget(fill_all_btn)

        self.rate_spin = QDoubleSpinBox()
        self.rate_spin.setRange(0.0001, 100000)
        self.rate_spin.setDecimals(4)
        self.rate_spin.setValue(float(SettingsService.get_default_exchange_rate()))
        self.rate_spin.setMinimumHeight(38)

        self.ready_only_cb = QCheckBox("Diňe taýýar arzalardan (≥5 gün) ýap")
        self.ready_only_cb.setChecked(False)

        self.note_input = QLineEdit()
        self.note_input.setPlaceholderText("Bellik (mysal üçin: Simurg geçirim)...")

        form.addRow("Walýuta *", self.currency_combo)
        form.addRow("Alnan pul *", amt_row)
        form.addRow("Kurs (1 USD = X TMT)", self.rate_spin)
        form.addRow("", self.ready_only_cb)
        form.addRow("Bellik", self.note_input)
        root.addLayout(form)

        hint = QLabel("Töleg iň köne Simurg arzalaryndan başlap awtomatiki (FIFO) ýapylýar we kassa geçýär.")
        hint.setObjectName("mutedText")
        hint.setWordWrap(True)
        root.addWidget(hint)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel_btn = make_button("Ýatyr")
        cancel_btn.clicked.connect(self.reject)
        save_btn = make_button("Tölegi kassa kabul et", "primary")
        save_btn.clicked.connect(self._collect)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(save_btn)
        root.addLayout(buttons)

        configure_dialog_buttons(self, save_btn, cancel_btn)
        self._on_currency_changed()
        self.amount_spin.setFocus()
        self.amount_spin.selectAll()

    def _on_currency_changed(self) -> None:
        cur = self.currency_combo.currentText()
        rdy = self.summary["ready_amount"][cur]
        tot = self.summary["total_debt"][cur]
        self.amount_spin.setValue(float(rdy if rdy > 0 else tot))

    def _fill_ready(self) -> None:
        cur = self.currency_combo.currentText()
        self.amount_spin.setValue(float(self.summary["ready_amount"][cur]))

    def _fill_all(self) -> None:
        cur = self.currency_combo.currentText()
        self.amount_spin.setValue(float(self.summary["total_debt"][cur]))

    def _collect(self) -> None:
        cur = self.currency_combo.currentText()
        amt = Decimal(f"{self.amount_spin.value():.2f}")
        rate = Decimal(f"{self.rate_spin.value():.4f}")
        if amt <= 0:
            QMessageBox.warning(self, "Ýalňyşlyk", "Töleg mukdary noldan uly bolmaly.")
            return
        try:
            with SessionLocal() as session, session.begin():
                res = FinanceService.collect_simurg_payout(
                    session=session,
                    currency=cur,
                    amount=amt,
                    ready_only=self.ready_only_cb.isChecked(),
                    exchange_rate=rate,
                    description=self.note_input.text().strip() or "Simurg tölegi",
                )
            show_toast(
                self.parentWidget() or self,
                f"Simurg tölegi kabul edildi: {money_str(res['collected_amount'])} {cur} ({res['sales_count']} çek)",
                kind="success",
                duration_ms=3400,
            )
            self.accept()
        except (ValueError, TypeError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))


class FinancePage(QWidget):
    """Страница «Финансы»: объединённый баланс кассы, Simurg, стоимость склада, поставщики, расходы и журнал."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setObjectName("page")
        self.journal_entries: list[dict] = []
        self.simurg_rows: list[dict] = []
        self.simurg_summary: dict = {}
        self.supplier_rows: list[dict] = []
        self.expense_rows: list = []

        self._build_ui()
        self.refresh_data()

    def open_simurg_tab(self) -> None:
        self.tabs.setCurrentIndex(1)

    def open_expenses_tab(self) -> None:
        self.tabs.setCurrentIndex(3)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 24)
        root.setSpacing(16)

        header = QHBoxLayout()
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("Maliýe we hasaplaşyklar")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "Kassa balansy, Simurg garaşaryna hasaplaşyklary, sklad bahasy we üpjün edijiler"
        )
        subtitle.setObjectName("mutedText")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        header.addLayout(title_col, 1)

        add_exp_btn = make_icon_button("+ Çykdajy ýaz", "plus", "secondary")
        add_exp_btn.clicked.connect(lambda: self._open_expense_dialog())
        header.addWidget(add_exp_btn)

        adjust_btn = make_button("Düzediş / Storno")
        adjust_btn.clicked.connect(self._open_adjustment_dialog)
        header.addWidget(adjust_btn)

        zero_cash_btn = make_icon_button("Kassany nolla", "trash", "danger")
        zero_cash_btn.clicked.connect(self._zero_cash_dialog)
        header.addWidget(zero_cash_btn)

        refresh_btn = make_icon_button("Täzele", "refresh", "primary")
        refresh_btn.clicked.connect(self.refresh_data)
        header.addWidget(refresh_btn)

        root.addLayout(header)

        # Ровная сетка 2x2 из 4 чистых 2-строчных карточек (детали — во всплывающей подсказке)
        cards_grid = QGridLayout()
        cards_grid.setSpacing(14)

        # 1. Kassa balansy (общая USD + TMT)
        self.cash_main_label = QLabel("$0.00 USD  |  0.00 TMT")
        self.cash_sub_label = QLabel("Jemi: 0.00 TMT • $0.00 USD")
        self.cash_card = self._build_clean_card(
            "Kassa balansy",
            self.cash_main_label,
            self.cash_sub_label,
            theme.NAVY,
        )
        cards_grid.addWidget(self.cash_card, 0, 0)

        # 2. Simurg bergisi (кликабельная -> открывает вкладку Simurg)
        self.simurg_main_label = QLabel("$0.00 USD  |  0.00 TMT")
        self.simurg_sub_label = QLabel("Taýýar: 0.00 TMT • 0 enjam")
        self.simurg_card = self._build_clean_card(
            "Simurg bergisi →",
            self.simurg_main_label,
            self.simurg_sub_label,
            theme.ACCENT,
            sub_color=theme.GREEN,
            clickable=True,
        )
        self.simurg_card.clicked.connect(lambda: self.tabs.setCurrentIndex(1))
        cards_grid.addWidget(self.simurg_card, 0, 1)

        # 3. Sklad jemi baha (USD / TMT)
        self.stock_val_main_label = QLabel("$0.00 USD  |  0.00 TMT")
        self.stock_val_sub_label = QLabel("0 sany (0 enjam • 0 aksessuar)")
        self.stock_card = self._build_clean_card(
            "Sklad jemi baha",
            self.stock_val_main_label,
            self.stock_val_sub_label,
            theme.BLUE,
        )
        cards_grid.addWidget(self.stock_card, 1, 0)

        # 4. Üpjün edijilere bergi (кликабельная -> вкладка поставщиков)
        self.sup_payable_main = QLabel("$0.00 USD  |  0.00 TMT")
        self.sup_payable_sub = QLabel("Hasaplaşyk üçin basyň →")
        self.sup_card = self._build_clean_card(
            "Üpjün edijilere bergi →",
            self.sup_payable_main,
            self.sup_payable_sub,
            theme.RED,
            clickable=True,
        )
        self.sup_card.clicked.connect(lambda: self.tabs.setCurrentIndex(2))
        cards_grid.addWidget(self.sup_card, 1, 1)

        cards_grid.setColumnStretch(0, 1)
        cards_grid.setColumnStretch(1, 1)
        root.addLayout(cards_grid)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._create_journal_tab(), "Maliýe amallary žurnaly")
        self.tabs.addTab(self._create_simurg_tab(), make_icon("bank", theme.NAVY, 16), "Simurg hasaplaşyklary")
        self.tabs.addTab(self._create_supplier_debts_tab(), "Üpjün edijiler bilen hasaplaşyk")
        self.tabs.addTab(self._create_expenses_tab(), make_icon("wallet", theme.NAVY, 16), "Çykdajylar")
        root.addWidget(self.tabs, 1)

    def _build_clean_card(
        self,
        title: str,
        value_label: QLabel,
        sub_label: QLabel,
        color: str,
        sub_color: str = theme.MUTED,
        clickable: bool = False,
    ) -> Card:
        card = (
            ClickableCard(margins=(18, 12, 18, 12), spacing=4)
            if clickable
            else Card(margins=(18, 12, 18, 12), spacing=4)
        )
        t = QLabel(title)
        t.setObjectName("mutedText")
        value_label.setStyleSheet(f"font-size: 14.5pt; font-weight: 800; color: {color};")
        sub_label.setStyleSheet(f"font-size: 9pt; font-weight: 600; color: {sub_color};")
        card.body.addWidget(t)
        card.body.addWidget(value_label)
        card.body.addWidget(sub_label)
        return card

    def _create_journal_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        filters = QHBoxLayout()
        filters.setSpacing(8)

        self.use_date_filter = QCheckBox("Döwür:")
        self.use_date_filter.setChecked(False)
        self.use_date_filter.toggled.connect(self._load_journal)
        filters.addWidget(self.use_date_filter)

        today = QDate.currentDate()
        self.date_from_edit = QDateEdit(today.addMonths(-1))
        self.date_from_edit.setCalendarPopup(True)
        self.date_from_edit.setDisplayFormat("dd.MM.yyyy")
        self.date_from_edit.setMinimumWidth(128)
        self.date_from_edit.dateChanged.connect(self._on_journal_date_changed)
        filters.addWidget(self.date_from_edit)

        filters.addWidget(QLabel("—"))

        self.date_to_edit = QDateEdit(today)
        self.date_to_edit.setCalendarPopup(True)
        self.date_to_edit.setDisplayFormat("dd.MM.yyyy")
        self.date_to_edit.setMinimumWidth(128)
        self.date_to_edit.dateChanged.connect(self._on_journal_date_changed)
        filters.addWidget(self.date_to_edit)

        self.journal_curr_combo = style_combo(QComboBox())
        self.journal_curr_combo.addItem("Walýuta: Ählisi", None)
        self.journal_curr_combo.addItem("USD", "USD")
        self.journal_curr_combo.addItem("TMT", "TMT")
        self.journal_curr_combo.setMinimumWidth(120)
        self.journal_curr_combo.currentIndexChanged.connect(self._load_journal)
        filters.addWidget(self.journal_curr_combo)

        self.journal_type_combo = style_combo(QComboBox())
        self.journal_type_combo.addItem("Ähli amallar", None)
        self.journal_type_combo.addItem("Satyş tölegi", "sale_payment")
        self.journal_type_combo.addItem("Simurg / Bergi tölegi", "customer_debt_payment")
        self.journal_type_combo.addItem("Müşderä gaýtargy", "sale_change")
        self.journal_type_combo.addItem("Çek ýatyrmada yzyna gaýtarma", "sale_refund")
        self.journal_type_combo.addItem("Üpjün edijä töleg", "purchase_payment")
        self.journal_type_combo.addItem("Üpjün edijiden yzyna gaýtarma", "purchase_refund")
        self.journal_type_combo.addItem("Çalyşyk goşmaça tölegi (Trade-in)", "exchange_payment")
        self.journal_type_combo.addItem("Operasion çykdajy", "expense")
        self.journal_type_combo.addItem("Düzediş (girdeji)", "correction_income")
        self.journal_type_combo.addItem("Düzediş (çykdajy)", "correction_expense")
        self.journal_type_combo.setMinimumWidth(130)
        self.journal_type_combo.currentIndexChanged.connect(self._load_journal)
        filters.addWidget(self.journal_type_combo)

        self.journal_search = QLineEdit()
        self.journal_search.setPlaceholderText("Gözleg...")
        self.journal_search.setClearButtonEnabled(True)
        self.journal_search.setMinimumWidth(120)
        self.journal_search.textChanged.connect(self._load_journal)
        filters.addWidget(self.journal_search, 1)

        open_doc_btn = make_icon_button("Aç", "list", "primary")
        open_doc_btn.setToolTip("Bagly resminamany aç")
        open_doc_btn.clicked.connect(self._open_selected_journal_doc)
        filters.addWidget(open_doc_btn)

        storno_btn = make_button("Storno", "danger")
        storno_btn.setToolTip("Saýlanan amaly storno et")
        storno_btn.clicked.connect(self._storno_selected_movement)
        filters.addWidget(storno_btn)

        layout.addLayout(filters)

        self.journal_table = QTableWidget(0, 9)
        self.journal_table.setHorizontalHeaderLabels([
            "ID", "Sene", "Ugur", "Amal görnüşi", "Jemi", "Walýuta", "Kurs", "Resminama", "Bellik",
        ])
        configure_table(self.journal_table)
        align_numeric_columns(self.journal_table, (4, 6))
        self.journal_table.horizontalHeader().setSectionResizeMode(8, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 52), (1, 138), (2, 96), (3, 128), (4, 108), (5, 74), (6, 82), (7, 118)):
            self.journal_table.setColumnWidth(col, width)
        self.journal_table.cellDoubleClicked.connect(self._open_journal_document)
        for seq in ("Return", "Enter"):
            sc = QShortcut(QKeySequence(seq), self.journal_table)
            sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            sc.activated.connect(self._open_selected_journal_doc)
        layout.addWidget(self.journal_table, 1)

        self.period_summary_label = QLabel()
        self.period_summary_label.setObjectName("mutedText")
        layout.addWidget(self.period_summary_label)

        return widget

    def _create_simurg_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        top = QHBoxLayout()
        top.setSpacing(8)

        self.simurg_filter_combo = style_combo(QComboBox())
        self.simurg_filter_combo.addItem("Ähli açyk Simurg bergileri", "open")
        self.simurg_filter_combo.addItem("Diňe almak üçin taýýar (≥5 gün)", "ready")
        self.simurg_filter_combo.addItem("Garaşylýanlar (<5 gün)", "pending")
        self.simurg_filter_combo.addItem("Ähli çekler (tölenenler bilen)", "all")
        self.simurg_filter_combo.currentIndexChanged.connect(self._load_simurg_table)
        top.addWidget(self.simurg_filter_combo)

        self.simurg_search = QLineEdit()
        self.simurg_search.setPlaceholderText("Çek, haryt/IMEI ýa-da müşderi boýunça gözleg...")
        self.simurg_search.setClearButtonEnabled(True)
        self.simurg_search.textChanged.connect(self._load_simurg_table)
        top.addWidget(self.simurg_search, 1)

        collect_ready_btn = make_icon_button("Taýýar puly al (≥5 gün)", "cash", "success")
        collect_ready_btn.clicked.connect(self._collect_all_ready_simurg)
        top.addWidget(collect_ready_btn)

        collect_custom_btn = make_icon_button("Töleg al (summa)", "cash", "primary")
        collect_custom_btn.clicked.connect(self._open_simurg_payout_dialog)
        top.addWidget(collect_custom_btn)

        open_btn = make_icon_button("Çeki aç", "list")
        open_btn.clicked.connect(self._open_selected_simurg_sale)
        top.addWidget(open_btn)

        zero_debt_btn = make_icon_button("Bergini nolla", "trash", "danger")
        zero_debt_btn.clicked.connect(self._zero_selected_simurg_debt)
        top.addWidget(zero_debt_btn)

        layout.addLayout(top)

        self.simurg_table = QTableWidget(0, 9)
        self.simurg_table.setHorizontalHeaderLabels([
            "ID",
            "Çek",
            "Satyş senesi",
            "Aljak güni (+5g)",
            "Haryt / IMEI",
            "Müşderi / Arza",
            "Jemi",
            "Galan bergi",
            "Ýagdaýy",
        ])
        configure_table(self.simurg_table)
        align_numeric_columns(self.simurg_table, (6, 7))
        self.simurg_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 52), (1, 115), (2, 105), (3, 128), (5, 145), (6, 105), (7, 105), (8, 115)):
            self.simurg_table.setColumnWidth(col, width)
        self.simurg_table.cellDoubleClicked.connect(lambda _r, _c: self._open_selected_simurg_sale())
        for seq in ("Return", "Enter"):
            sc = QShortcut(QKeySequence(seq), self.simurg_table)
            sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            sc.activated.connect(self._open_selected_simurg_sale)
        layout.addWidget(self.simurg_table, 1)

        self.simurg_bulk_bar = BulkActionBar(self)
        self.simurg_bulk_bar.add_action("Saýlananlary tölenen et", self._collect_selected_simurg_rows, "primary")
        self.simurg_bulk_bar.add_action(
            "CSV eksport",
            lambda: export_table_to_csv(self.simurg_table, self, selected_only=True, default_name="simurg_selected.csv"),
        )
        self.simurg_bulk_bar.clearSelectionRequested.connect(self.simurg_table.clearSelection)
        self.simurg_table.itemSelectionChanged.connect(self._on_simurg_selection_changed)
        layout.addWidget(self.simurg_bulk_bar)

        self.simurg_footer_label = QLabel()
        self.simurg_footer_label.setObjectName("mutedText")
        layout.addWidget(self.simurg_footer_label)

        return widget

    def _create_supplier_debts_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        top = QHBoxLayout()
        self.sup_filter_combo = style_combo(QComboBox())
        self.sup_filter_combo.addItem("Açyk bergiler", "open")
        self.sup_filter_combo.addItem("Ähli alyşlar (ýapylanlar bilen)", "all")
        self.sup_filter_combo.currentIndexChanged.connect(self._load_supplier_payables)
        top.addWidget(self.sup_filter_combo)

        self.sup_search = QLineEdit()
        self.sup_search.setPlaceholderText("Üpjün ediji ýa-da alyş № boýunça gözleg...")
        self.sup_search.setClearButtonEnabled(True)
        self.sup_search.textChanged.connect(self._load_supplier_payables)
        top.addWidget(self.sup_search, 1)

        open_btn = make_button("Alyşy aç / Töle", "primary")
        open_btn.clicked.connect(self._open_selected_supplier_purchase)
        top.addWidget(open_btn)

        pay_sup_btn = make_icon_button("Doly hasaplaş (kassa)", "check")
        pay_sup_btn.clicked.connect(lambda: self._settle_selected_supplier_debt(with_cash=True))
        top.addWidget(pay_sup_btn)

        zero_sup_btn = make_icon_button("Bergini nolla", "trash", "danger")
        zero_sup_btn.clicked.connect(lambda: self._settle_selected_supplier_debt(with_cash=False))
        top.addWidget(zero_sup_btn)

        layout.addLayout(top)

        self.sup_table = QTableWidget(0, 7)
        self.sup_table.setHorizontalHeaderLabels([
            "Alyş №",
            "Sene",
            "Üpjün ediji",
            "Walýuta (Kurs)",
            "Alyş jemi",
            "Tölendi",
            "Galan bergi",
        ])
        configure_table(self.sup_table)
        align_numeric_columns(self.sup_table, (4, 5, 6))
        self.sup_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.sup_table.setColumnWidth(0, 72)
        self.sup_table.setColumnWidth(1, 138)
        self.sup_table.cellDoubleClicked.connect(lambda _r, _c: self._open_selected_supplier_purchase())
        for seq in ("Return", "Enter"):
            sc = QShortcut(QKeySequence(seq), self.sup_table)
            sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            sc.activated.connect(self._open_selected_supplier_purchase)
        layout.addWidget(self.sup_table, 1)

        return widget

    def refresh_data(self) -> None:
        rate = SettingsService.get_default_exchange_rate()
        with SessionLocal() as session:
            balances = FinanceService.get_register_balances(session)
            combined = FinanceService.get_combined_cash_totals(session, rate)
            debts = FinanceService.get_all_outstanding_balances(session)
            flow = FinanceService.get_period_cash_summary(session)
            simurg = FinanceService.get_simurg_summary(session, include_paid=False)
            stock_val = ReportService.get_stock_valuation(session, rate)
            session.commit()

        self.simurg_summary = simurg

        # 1. Kassa balansy (объединённый, 2 строки + детали в tooltip)
        self.cash_main_label.setText(
            f"${balances['usd_balance']:,.2f} USD   |   {balances['tmt_balance']:,.2f} TMT"
        )
        self.cash_sub_label.setText(
            f"Jemi (kurs {combined['exchange_rate']:.2f}): {combined['total_in_tmt']:,.2f} TMT • ${combined['total_in_usd']:,.2f} USD"
        )
        self.cash_card.setToolTip(
            f"Girdeji: +${flow['USD']['income']:,.2f} / +{flow['TMT']['income']:,.2f} TMT\n"
            f"Çykdajy: −${flow['USD']['expense']:,.2f} / −{flow['TMT']['expense']:,.2f} TMT"
        )

        # 2. Simurg bergisi
        tot = simurg["total_debt"]
        rdy = simurg["ready_amount"]
        self.simurg_main_label.setText(
            f"${tot['USD']:,.2f} USD   |   {tot['TMT']:,.2f} TMT"
        )
        ready_parts = []
        if rdy["TMT"] > 0 or rdy["USD"] == 0:
            ready_parts.append(f"{rdy['TMT']:,.2f} TMT")
        if rdy["USD"] > 0:
            ready_parts.append(f"${rdy['USD']:,.2f} USD")
        self.simurg_sub_label.setText(
            f"Taýýar (≥5g): {' + '.join(ready_parts)}  •  {simurg['total_items_count']} enjam"
        )
        self.simurg_card.setToolTip(
            f"Açyk çekler: {simurg['open_sales_count']}\n"
            f"Enjamlar: {simurg['ready_items_count']} taýýar / {simurg['pending_items_count']} garaşylýar"
        )

        # 3. Sklad jemi baha
        self.stock_val_main_label.setText(
            f"${stock_val['total_in_usd']:,.2f} USD   |   {stock_val['total_in_tmt']:,.2f} TMT"
        )
        self.stock_val_sub_label.setText(
            f"{stock_val['total_units']} sany ({stock_val['devices_count']} enjam • {stock_val['accessories_count']} aksessuar)"
        )
        self.stock_card.setToolTip(
            f"Asyl walýuta boýunça: ${stock_val['usd_native']:,.2f} USD + {stock_val['tmt_native']:,.2f} TMT "
            f"(kurs {stock_val['exchange_rate']:.2f})"
        )

        # 4. Üpjün edijilere bergi
        sp = debts["supplier_payables"]
        self.sup_payable_main.setText(
            f"${sp['USD']:,.2f} USD   |   {sp['TMT']:,.2f} TMT"
        )

        self._load_journal()
        self._load_simurg_table()
        self._load_supplier_payables()
        self._load_expenses_tab()

    def _on_journal_date_changed(self, *_args) -> None:
        if not self.use_date_filter.isChecked():
            self.use_date_filter.blockSignals(True)
            self.use_date_filter.setChecked(True)
            self.use_date_filter.blockSignals(False)
        self._load_journal()

    def _load_journal(self, *_args) -> None:
        date_from = None
        date_to = None
        if self.use_date_filter.isChecked():
            d1 = self.date_from_edit.date().toPython()
            d2 = self.date_to_edit.date().toPython()
            date_from = datetime.combine(d1, time.min)
            date_to = datetime.combine(d2, time.max)

        curr = self.journal_curr_combo.currentData()
        mov_type = self.journal_type_combo.currentData()
        query = self.journal_search.text().strip()

        with SessionLocal() as session:
            self.journal_entries = FinanceService.get_financial_journal(
                session=session,
                date_from=date_from,
                date_to=date_to,
                currency=curr,
                movement_type=mov_type,
                search_query=query,
            )
            period_flow = FinanceService.get_period_cash_summary(
                session=session,
                date_from=date_from,
                date_to=date_to,
            )

        self.journal_table.setRowCount(len(self.journal_entries))
        for i, entry in enumerate(self.journal_entries):
            date_str = entry["date"].strftime("%d.%m.%Y %H:%M") if entry["date"] else "—"
            vals = [
                str(entry["id"]),
                date_str,
                entry["direction"],
                entry["type_label"],
                money_str(entry["amount"]),
                entry["currency"],
                f"{entry['exchange_rate']:,.4f}",
                entry["doc_label"],
                entry["description"],
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (4, 6):
                    cell.setTextAlignment(NUM_ALIGN)
                elif c in (0, 2, 5):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c in (2, 4):
                    cell.setForeground(
                        QColor(theme.GREEN if entry["is_inflow"] else theme.RED)
                    )
                self.journal_table.setItem(i, c, cell)

        u = period_flow["USD"]
        t = period_flow["TMT"]
        self.period_summary_label.setText(
            f"Saýlanan döwür — USD: Girdeji +${u['income']:,.2f}, Çykdajy −${u['expense']:,.2f}, Arassa akym: ${u['net']:,.2f}   |   "
            f"TMT: Girdeji +{t['income']:,.2f} m., Çykdajy −{t['expense']:,.2f} m., Arassa akym: {t['net']:,.2f} m."
        )

    def _load_simurg_table(self, *_args) -> None:
        mode = self.simurg_filter_combo.currentData()
        query = self.simurg_search.text().strip().lower()

        with SessionLocal() as session:
            summary = FinanceService.get_simurg_summary(
                session=session,
                include_paid=(mode == "all"),
            )
        self.simurg_summary = summary

        filtered = []
        for r in summary["rows"]:
            if mode == "open" and r["remaining_debt"] <= 0:
                continue
            if mode == "ready" and (r["remaining_debt"] <= 0 or not r["is_ready"]):
                continue
            if mode == "pending" and (r["remaining_debt"] <= 0 or r["is_ready"]):
                continue
            if query:
                hay = f"{r['receipt_number']} {r['items_summary']} {r['customer_name']} {r['comment']}".lower()
                if query not in hay:
                    continue
            filtered.append(r)

        self.simurg_rows = filtered
        self.simurg_table.setRowCount(len(filtered))
        for i, r in enumerate(filtered):
            sale_str = r["sale_date"].strftime("%d.%m.%Y") if r["sale_date"] else "—"
            payout_str = r["payout_date"].strftime("%d.%m.%Y") if r["payout_date"] else "—"
            cust_str = r["customer_name"]
            if r["comment"]:
                cust_str = f"{cust_str} • {r['comment']}"
            vals = [
                str(r["sale_id"]),
                r["receipt_number"],
                sale_str,
                payout_str,
                r["items_summary"],
                cust_str,
                f"{money_str(r['original_amount'])} {r['currency']}",
                f"{money_str(r['remaining_debt'])} {r['currency']}",
                r["status_label"],
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (6, 7):
                    cell.setTextAlignment(NUM_ALIGN)
                elif c in (0, 2, 3, 8):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 7 and r["remaining_debt"] > 0:
                    cell.setForeground(QColor(theme.GREEN if r["is_ready"] else theme.ACCENT))
                if c == 8:
                    f = cell.font()
                    f.setBold(True)
                    cell.setFont(f)
                    if r["remaining_debt"] <= 0:
                        cell.setForeground(QColor(theme.MUTED))
                    elif r["is_ready"]:
                        cell.setForeground(QColor(theme.GREEN))
                    else:
                        cell.setForeground(QColor(theme.ACCENT))
                self.simurg_table.setItem(i, c, cell)

        tot = summary["total_debt"]
        rdy = summary["ready_amount"]
        pnd = summary["pending_amount"]
        self.simurg_footer_label.setText(
            f"Simurg jemi: {summary['total_items_count']} enjam • "
            f"Taýýar (≥5g): {money_str(rdy['TMT'])} TMT / ${money_str(rdy['USD'])} USD   |   "
            f"Garaşylýar: {money_str(pnd['TMT'])} TMT / ${money_str(pnd['USD'])} USD   |   "
            f"Jemi bergi: {money_str(tot['TMT'])} TMT / ${money_str(tot['USD'])} USD"
        )

    def _load_supplier_payables(self, *_args) -> None:
        mode = self.sup_filter_combo.currentData()
        query = self.sup_search.text().strip().lower()

        with SessionLocal() as session:
            all_rows = FinanceService.get_supplier_payables_list(
                session=session,
                include_paid=(mode == "all"),
            )

        filtered = []
        for r in all_rows:
            if mode == "open" and r["store_debt_to_supplier"] <= 0:
                continue
            if query:
                hay = f"{r['purchase_id']} {r['supplier_name']}".lower()
                if query not in hay:
                    continue
            filtered.append(r)

        self.supplier_rows = filtered
        self.sup_table.setRowCount(len(filtered))
        for i, r in enumerate(filtered):
            date_str = r["purchase_date"].strftime("%d.%m.%Y %H:%M") if r["purchase_date"] else "—"
            vals = [
                str(r["purchase_id"]),
                date_str,
                r["supplier_name"],
                f"{r['currency']} ({r['exchange_rate']:,.2f})",
                money_str(r["original_amount"]),
                money_str(r["paid_amount"]),
                money_str(r["store_debt_to_supplier"]),
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (4, 5, 6):
                    cell.setTextAlignment(NUM_ALIGN)
                elif c in (0, 3):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 6 and r["store_debt_to_supplier"] > 0:
                    cell.setForeground(QColor(theme.RED))
                self.sup_table.setItem(i, c, cell)

    def _create_expenses_tab(self) -> QWidget:
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        # KPI row for Expenses: Period total, Net Profit after expenses, Top category
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)
        self.exp_kpi_total = ReportKpiCard("Döwür çykdajylary", theme.DANGER)
        self.exp_kpi_net = ReportKpiCard("Arassa peýda (Peýda − Çykdajy)", theme.PROFIT)
        self.exp_kpi_top = ReportKpiCard("Iň uly çykdajy maddasy", theme.ACCENT)
        kpi_row.addWidget(self.exp_kpi_total, 1)
        kpi_row.addWidget(self.exp_kpi_net, 1)
        kpi_row.addWidget(self.exp_kpi_top, 1)
        layout.addLayout(kpi_row)

        # Category structure bar
        self.exp_breakdown_bar = CategoryBreakdownBar("Kategoriýalar boýunça çykdajy paýlanyşy", self)
        layout.addWidget(self.exp_breakdown_bar)

        # Quick category templates + filters
        quick_row = QHBoxLayout()
        quick_row.setSpacing(6)
        q_lbl = QLabel("Çalt goşmak:")
        q_lbl.setObjectName("mutedText")
        quick_row.addWidget(q_lbl)
        for preset_cat in ("Kärende", "Aýlyk", "Kommunal hyzmatlar", "Mahabat we marketing", "Logistika we eltip bermek"):
            chip = QPushButton(f"+ {preset_cat}")
            chip.setObjectName("chip")
            chip.setAutoDefault(False)
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.clicked.connect(lambda _=False, c=preset_cat: self._open_expense_dialog(preset_category=c))
            quick_row.addWidget(chip)
        quick_row.addStretch(1)
        layout.addLayout(quick_row)

        filters = QHBoxLayout()
        filters.setSpacing(8)
        self.exp_period_combo = style_combo(QComboBox())
        self.exp_period_combo.addItem("Şu aý", "this_month")
        self.exp_period_combo.addItem("Soňky 30 gün", "last_30")
        self.exp_period_combo.addItem("Şu ýyl", "this_year")
        self.exp_period_combo.addItem("Ähli wagt", "all")
        self.exp_period_combo.currentIndexChanged.connect(lambda _i: self._load_expenses_tab())
        filters.addWidget(self.exp_period_combo)

        self.exp_cat_filter = style_combo(QComboBox())
        self.exp_cat_filter.addItem("Kategoriýa: Ählisi", None)
        self.exp_cat_filter.currentIndexChanged.connect(lambda _i: self._load_expenses_tab())
        filters.addWidget(self.exp_cat_filter)

        self.exp_curr_filter = style_combo(QComboBox())
        self.exp_curr_filter.addItem("Walýuta: Ählisi", None)
        self.exp_curr_filter.addItem("TMT", "TMT")
        self.exp_curr_filter.addItem("USD", "USD")
        self.exp_curr_filter.currentIndexChanged.connect(lambda _i: self._load_expenses_tab())
        filters.addWidget(self.exp_curr_filter)

        self.expenses_search = QLineEdit()
        self.expenses_search.setPlaceholderText("Kategoriýa ýa-da düşündiriş boýunça gözleg...")
        self.expenses_search.setClearButtonEnabled(True)
        self.expenses_search.textChanged.connect(lambda _t: self._load_expenses_tab())
        filters.addWidget(self.expenses_search, 1)

        add_btn = make_icon_button("+ Täze çykdajy", "plus", "primary")
        add_btn.clicked.connect(lambda: self._open_expense_dialog())
        filters.addWidget(add_btn)

        del_btn = make_icon_button("Poz / Storno", "trash", "danger")
        del_btn.setToolTip("Saýlanan çykdajyny pozmak we puly kassa yzyna gaýtarmak")
        del_btn.clicked.connect(self._delete_selected_expenses)
        filters.addWidget(del_btn)
        layout.addLayout(filters)

        self.expenses_table = QTableWidget(0, 6)
        self.expenses_table.setHorizontalHeaderLabels([
            "ID", "Sene", "Kategoriýa", "Jemi", "Walýuta", "Düşündiriş",
        ])
        configure_table(self.expenses_table, stretch_col=5, row_height=42)
        align_numeric_columns(self.expenses_table, (3,))
        for col, width in ((0, 56), (1, 138), (2, 180), (3, 118), (4, 76)):
            self.expenses_table.setColumnWidth(col, width)
        layout.addWidget(self.expenses_table, 1)

        self.exp_bulk_bar = BulkActionBar(self)
        self.exp_bulk_bar.add_action("Saýlananlary poz / storno", self._delete_selected_expenses, "danger")
        self.exp_bulk_bar.add_action(
            "CSV eksport",
            lambda: export_table_to_csv(self.expenses_table, self, selected_only=True, default_name="cykdajylar.csv"),
        )
        self.exp_bulk_bar.clearSelectionRequested.connect(self.expenses_table.clearSelection)
        self.expenses_table.itemSelectionChanged.connect(self._on_expenses_selection_changed)
        layout.addWidget(self.exp_bulk_bar)

        return widget

    def _on_simurg_selection_changed(self) -> None:
        if not hasattr(self, "simurg_bulk_bar"):
            return
        cnt, txt = summarize_selected_rows(self.simurg_table)
        extra = txt.split("•", 1)[1].strip() if "•" in txt else ""
        self.simurg_bulk_bar.set_selection_count(cnt, extra_text=extra, min_show=2)

    def _on_expenses_selection_changed(self) -> None:
        if not hasattr(self, "exp_bulk_bar"):
            return
        cnt, txt = summarize_selected_rows(self.expenses_table)
        extra = txt.split("•", 1)[1].strip() if "•" in txt else ""
        self.exp_bulk_bar.set_selection_count(cnt, extra_text=extra, min_show=2)

    def _collect_selected_simurg_rows(self) -> None:
        from app.services.sales_service import SalesService

        rows = sorted({idx.row() for idx in self.simurg_table.selectionModel().selectedRows()})
        open_targets = [
            self.simurg_rows[r]
            for r in rows
            if 0 <= r < len(self.simurg_rows) and self.simurg_rows[r]["remaining_debt"] > 0
        ]
        if not open_targets:
            show_toast(self, "Saýlananlaryň arasynda açyk Simurg bergisi ýok.", kind="info")
            return
        ans = QMessageBox.question(
            self,
            "Köpçülikleýin Simurg tölegi",
            f"Saýlanan {len(open_targets)} sany Simurg çekini doly tölenen hökmünde kassa kabul etmelimi?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        rate = SettingsService.get_default_exchange_rate()
        try:
            with SessionLocal() as session, session.begin():
                for target in open_targets:
                    SalesService.add_sale_payment(
                        session=session,
                        sale_id=int(target["sale_id"]),
                        currency=target["currency"],
                        amount=target["remaining_debt"],
                        exchange_rate=rate,
                        description="Simurg köpçülikleýin töleg",
                    )
            show_toast(self, f"{len(open_targets)} sany Simurg çeki kassa kabul edildi.", kind="success")
            self.refresh_data()
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _load_expenses_tab(self) -> None:
        if not hasattr(self, "expenses_table"):
            return
        now = datetime.now()
        period_key = self.exp_period_combo.currentData() or "this_month"
        date_from: datetime | None = None
        date_to: datetime | None = None
        if period_key == "this_month":
            date_from = datetime(now.year, now.month, 1, 0, 0, 0)
            date_to = now
        elif period_key == "last_30":
            from datetime import timedelta

            date_from = now - timedelta(days=30)
            date_to = now
        elif period_key == "this_year":
            date_from = datetime(now.year, 1, 1, 0, 0, 0)
            date_to = now

        cat_filter = self.exp_cat_filter.currentData()
        curr_filter = self.exp_curr_filter.currentData()
        query = self.expenses_search.text().strip()
        rate = SettingsService.get_default_exchange_rate()

        with SessionLocal() as session:
            all_period_rows = FinanceService.list_expenses(session, date_from=date_from, date_to=date_to)
            rows = FinanceService.list_expenses(
                session,
                date_from=date_from,
                date_to=date_to,
                category=cat_filter,
                currency=curr_filter,
                search=query,
            )
            profit_rep = ReportService.get_profit_report(session, date_from, date_to)

        # Populate category filter preserving selection
        existing_cats = sorted({r.category for r in all_period_rows if r.category})
        self.exp_cat_filter.blockSignals(True)
        cur_sel = self.exp_cat_filter.currentData()
        self.exp_cat_filter.clear()
        self.exp_cat_filter.addItem("Kategoriýa: Ählisi", None)
        for c in existing_cats:
            self.exp_cat_filter.addItem(c, c)
        idx = self.exp_cat_filter.findData(cur_sel)
        if idx >= 0:
            self.exp_cat_filter.setCurrentIndex(idx)
        self.exp_cat_filter.blockSignals(False)

        self.expense_rows = rows
        tot_usd = Decimal("0.00")
        tot_tmt = Decimal("0.00")
        tot_eq_tmt = Decimal("0.00")
        by_cat_tmt: dict[str, Decimal] = {}

        self.expenses_table.setRowCount(len(rows))
        for i, exp in enumerate(rows):
            amt = Decimal(str(exp.amount or 0)).quantize(Decimal("0.01"))
            cur = (exp.currency or "TMT").strip().upper()
            e_rate = Decimal(str(exp.exchange_rate or rate))
            eq_tmt = (amt * e_rate).quantize(Decimal("0.01")) if cur == "USD" else amt
            if cur == "USD":
                tot_usd += amt
            else:
                tot_tmt += amt
            tot_eq_tmt += eq_tmt
            by_cat_tmt[exp.category] = by_cat_tmt.get(exp.category, Decimal("0.00")) + eq_tmt

            vals = [
                str(exp.id),
                exp.expense_date.strftime("%d.%m.%Y %H:%M") if exp.expense_date else "—",
                exp.category,
                money_str(amt),
                cur,
                exp.description or "—",
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c == 3:
                    cell.setTextAlignment(NUM_ALIGN)
                    cell.setForeground(QColor(theme.DANGER))
                elif c in (0, 4):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.expenses_table.setItem(i, c, cell)
            self.expenses_table.item(i, 0).setData(Qt.ItemDataRole.UserRole, exp.id)

        gross_usd = profit_rep["by_currency"]["USD"]["gross_profit"]
        gross_tmt = profit_rep["by_currency"]["TMT"]["gross_profit"]
        gross_eq_tmt = (gross_tmt + gross_usd * rate).quantize(Decimal("0.01"))
        net_eq_tmt = (gross_eq_tmt - tot_eq_tmt).quantize(Decimal("0.01"))

        self.exp_kpi_total.set_values(
            f"{money_str(tot_eq_tmt)} TMT",
            sub_text=f"${money_str(tot_usd)} USD  |  {money_str(tot_tmt)} TMT  •  {len(rows)} ýazgy",
            value_color=theme.DANGER if tot_eq_tmt > 0 else theme.MUTED,
        )
        self.exp_kpi_net.set_values(
            f"{money_str(net_eq_tmt)} TMT",
            sub_text=f"Jemi peýda: {money_str(gross_eq_tmt)} TMT",
            value_color=theme.PROFIT_TEXT if net_eq_tmt >= 0 else theme.DANGER,
        )
        if by_cat_tmt:
            top_cat, top_val = max(by_cat_tmt.items(), key=lambda kv: kv[1])
            share = int((top_val / tot_eq_tmt * 100).quantize(Decimal(1))) if tot_eq_tmt > 0 else 0
            self.exp_kpi_top.set_values(
                top_cat,
                sub_text=f"{money_str(top_val)} TMT ({share}%)",
            )
            sorted_cats = sorted(by_cat_tmt.items(), key=lambda kv: kv[1], reverse=True)
            self.exp_breakdown_bar.set_items(
                [(k, float(v), f"{money_str(v)} TMT") for k, v in sorted_cats[:7]],
                right_hint=f"Jemi: {money_str(tot_eq_tmt)} TMT",
                empty_text="Bu döwürde çykdajy ýok",
            )
        else:
            self.exp_kpi_top.set_values("—", sub_text="Bu döwürde çykdajy ýok")
            self.exp_breakdown_bar.set_items([], empty_text="Bu döwürde çykdajy ýok")

    def _open_expense_dialog(self, preset_category: str = "") -> None:
        init_amt = None
        init_curr = ""
        if preset_category:
            with SessionLocal() as session:
                recent = FinanceService.list_expenses(session, category=preset_category)
                if recent:
                    init_amt = Decimal(str(recent[0].amount))
                    init_curr = recent[0].currency
        dlg = ExpenseDialog(
            self,
            initial_category=preset_category,
            initial_amount=init_amt,
            initial_currency=init_curr,
        )
        if dlg.exec():
            self.refresh_data()

    def _delete_selected_expenses(self) -> None:
        rows = sorted({idx.row() for idx in self.expenses_table.selectionModel().selectedRows()})
        if not rows:
            cur = self.expenses_table.currentRow()
            if cur >= 0:
                rows = [cur]
        if not rows:
            show_toast(self, "Pozmak üçin çykdajy setirini saýlaň.", kind="info")
            return
        ids = []
        for r in rows:
            it = self.expenses_table.item(r, 0)
            if it is not None and it.data(Qt.ItemDataRole.UserRole) is not None:
                ids.append(int(it.data(Qt.ItemDataRole.UserRole)))
        if not ids:
            return
        ans = QMessageBox.question(
            self,
            "Çykdajyny pozmak / storno",
            f"Saýlanan {len(ids)} sany çykdajy ýazgysyny pozup, puly kassa yzyna gaýtarmalymy?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            with SessionLocal() as session, session.begin():
                for eid in ids:
                    FinanceService.delete_expense_with_refund(session, eid)
            show_toast(self, f"{len(ids)} sany çykdajy storno edildi we pul kassa gaýtaryldy.", kind="success")
            self.refresh_data()
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _open_adjustment_dialog(self) -> None:
        dlg = CashAdjustmentDialog(parent=self)
        if dlg.exec():
            self.refresh_data()

    def _collect_all_ready_simurg(self) -> None:
        rdy = self.simurg_summary.get("ready_amount", {"USD": Decimal("0.00"), "TMT": Decimal("0.00")})
        rdy_tmt = rdy.get("TMT", Decimal("0.00"))
        rdy_usd = rdy.get("USD", Decimal("0.00"))
        if rdy_tmt <= 0 and rdy_usd <= 0:
            show_toast(self, "Häzirlikçe almak üçin taýýar (≥5 gün) Simurg puly ýok.", kind="info")
            return

        parts = []
        if rdy_tmt > 0:
            parts.append(f"{money_str(rdy_tmt)} TMT")
        if rdy_usd > 0:
            parts.append(f"${money_str(rdy_usd)} USD")

        ans = QMessageBox.question(
            self,
            "Simurg taýýar puly almak",
            f"Taýýar bolan ähli Simurg tölegini ({' + '.join(parts)}) kassa kabul etmelimi?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return

        rate = SettingsService.get_default_exchange_rate()
        try:
            total_sales = 0
            with SessionLocal() as session, session.begin():
                if rdy_tmt > 0:
                    res = FinanceService.collect_simurg_payout(
                        session, "TMT", amount=None, ready_only=True, exchange_rate=rate
                    )
                    total_sales += res["sales_count"]
                if rdy_usd > 0:
                    res = FinanceService.collect_simurg_payout(
                        session, "USD", amount=None, ready_only=True, exchange_rate=rate
                    )
                    total_sales += res["sales_count"]
            self.refresh_data()
            show_toast(
                self,
                f"Simurg taýýar puly kassa kabul edildi: {' + '.join(parts)} ({total_sales} çek).",
                kind="success",
                duration_ms=3400,
            )
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _open_simurg_payout_dialog(self) -> None:
        tot = self.simurg_summary.get("total_debt", {"USD": Decimal("0.00"), "TMT": Decimal("0.00")})
        if tot.get("TMT", 0) <= 0 and tot.get("USD", 0) <= 0:
            show_toast(self, "Açyk Simurg bergisi ýok.", kind="info")
            return
        dlg = SimurgPayoutDialog(self.simurg_summary, parent=self)
        if dlg.exec():
            self.refresh_data()

    def _open_selected_simurg_sale(self) -> None:
        row = self.simurg_table.currentRow()
        if not (0 <= row < len(self.simurg_rows)):
            show_toast(self, "Simurg tablisasyndan çek saýlaň.", kind="info")
            return
        sale_id = self.simurg_rows[row]["sale_id"]
        dlg = SaleDetailsDialog(sale_id, self)
        dlg.exec()
        self.refresh_data()

    def _zero_selected_simurg_debt(self) -> None:
        row = self.simurg_table.currentRow()
        if not (0 <= row < len(self.simurg_rows)):
            show_toast(self, "Nollamak üçin tablisadan çek saýlaň.", kind="info")
            return
        r = self.simurg_rows[row]
        if r["remaining_debt"] <= 0:
            show_toast(self, "Bu çek boýunça açyk bergi ýok.", kind="info")
            return

        reason, ok = QInputDialog.getText(
            self,
            "Bergini kassasyz nollamak",
            f"Çek: {r['receipt_number']} ({money_str(r['remaining_debt'])} {r['currency']})\n\nBellik / sebäp:",
            text=f"Simurg bergisi nollandy ({r['receipt_number']})",
        )
        if not ok:
            return
        try:
            with SessionLocal() as session, session.begin():
                FinanceService.settle_or_zero_customer_debt(
                    session, r["sale_id"], with_cash=False, reason=reason.strip()
                )
            self.refresh_data()
            show_toast(self, "Bergi üstünlikli nollandy (0.00).", kind="success")
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _zero_cash_dialog(self) -> None:
        rate = SettingsService.get_default_exchange_rate()
        with SessionLocal() as session:
            bal = FinanceService.get_register_balances(session)

        options = [
            f"Kassa TMT ({bal['tmt_balance']:,.2f} TMT)",
            f"Kassa USD (${bal['usd_balance']:,.2f} USD)",
            "Iki kassany hem nolla (USD + TMT)",
        ]
        choice, ok = QInputDialog.getItem(
            self,
            "Kassany nollamak / Pul almak",
            "Haýsy kassany nollamaly (0.00 etmeli)?",
            options,
            0,
            False,
        )
        if not ok or not choice:
            return

        reason, ok_r = QInputDialog.getText(
            self,
            "Sebäp / Bellik",
            "Kassany nollamagyň (pul almagyň) sebäbini ýazyň:",
            text="Kassadan pul almak / nollamak",
        )
        if not ok_r or not reason.strip():
            return

        targets = ["TMT", "USD"] if "Iki kassany" in choice else (["USD"] if "Kassa USD" in choice else ["TMT"])
        try:
            cleared = []
            with SessionLocal() as session, session.begin():
                for cur in targets:
                    amt = FinanceService.zero_cash_register(session, cur, rate, reason.strip())
                    cleared.append(f"{cur}: {amt:,.2f}")
            self.refresh_data()
            show_toast(self, "Kassa nollandy (" + " | ".join(cleared) + ").", kind="success")
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _settle_selected_supplier_debt(self, with_cash: bool) -> None:
        row = self.sup_table.currentRow()
        if not (0 <= row < len(self.supplier_rows)):
            show_toast(self, "Tablisadan alyş setirini saýlaň.", kind="info")
            return
        r = self.supplier_rows[row]
        purchase_id = r["purchase_id"]
        if r["store_debt_to_supplier"] <= 0:
            show_toast(self, "Bu alyş boýunça açyk bergi ýok.", kind="info")
            return

        amount = r["store_debt_to_supplier"]
        action_title = "Bergini kassa bilen doly ýapmak" if with_cash else "Bergini kassasyz nollamak"
        default_reason = (
            f"Alyş №{purchase_id} doly hasaplaşyk"
            if with_cash
            else f"Alyş №{purchase_id} bergisi nollandy"
        )
        reason, ok = QInputDialog.getText(
            self,
            action_title,
            f"Dükanyň üpjün edijä bergisi ({amount:,.2f} {r['currency']})\n"
            f"Alyş №{purchase_id} ({r['supplier_name']})\n\nBellik / sebäp:",
            text=default_reason,
        )
        if not ok:
            return
        try:
            with SessionLocal() as session, session.begin():
                FinanceService.settle_or_zero_supplier_debt(
                    session, purchase_id, with_cash=with_cash, reason=reason.strip()
                )
            self.refresh_data()
            show_toast(self, "Üpjün ediji bergisi üstünlikli ýapyldy (0.00).", kind="success")
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _storno_selected_movement(self) -> None:
        row = self.journal_table.currentRow()
        if not (0 <= row < len(self.journal_entries)):
            show_toast(self, "Storno üçin maliýe žurnalyndan setir saýlaň.", kind="info")
            return
        entry = self.journal_entries[row]
        dlg = CashAdjustmentDialog(reference_entry=entry, parent=self)
        if dlg.exec():
            self.refresh_data()

    def _open_selected_journal_doc(self) -> None:
        row = self.journal_table.currentRow()
        if not (0 <= row < len(self.journal_entries)):
            show_toast(self, "Maliýe žurnalyndan ýazgy saýlaň.", kind="info")
            return
        entry = self.journal_entries[row]
        if entry["doc_type"] in ("sale", "purchase") and entry["doc_id"]:
            self._open_journal_document(row, 0)
        else:
            show_toast(self, "Bu amal çeke ýa-da alyşa bagly däl.", kind="info")

    def _open_journal_document(self, row: int, _col: int) -> None:
        if not (0 <= row < len(self.journal_entries)):
            return
        entry = self.journal_entries[row]
        if entry["doc_type"] == "sale" and entry["doc_id"]:
            dlg = SaleDetailsDialog(entry["doc_id"], self)
            dlg.exec()
            self.refresh_data()
        elif entry["doc_type"] == "purchase" and entry["doc_id"]:
            dlg = PurchaseDetailsDialog(entry["doc_id"], self)
            dlg.exec()
            self.refresh_data()

    def _open_selected_supplier_purchase(self) -> None:
        row = self.sup_table.currentRow()
        if not (0 <= row < len(self.supplier_rows)):
            show_toast(self, "Üpjün edijiler tablisasyndan alyş setirini saýlaň.", kind="info")
            return
        purchase_id = self.supplier_rows[row]["purchase_id"]
        dlg = PurchaseDetailsDialog(purchase_id, self)
        dlg.exec()
        self.refresh_data()
