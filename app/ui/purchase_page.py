from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from uuid import uuid4

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QCompleter,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.database.engine import SessionLocal
from app.models.cash_register import CashRegister
from app.models.category import Category
from app.models.product import Product
from app.models.purchase import Purchase
from app.models.purchase_item import PurchaseItem
from app.models.purchase_payment import PurchasePayment
from app.models.purchase_refund import PurchaseRefund
from app.models.stock_item import StockItem
from app.repositories.product_repository import (
    ensure_system_phone_categories,
    find_products_by_barcode,
    get_low_stock_products,
    list_distinct_phone_models,
)
from app.services.finance_service import FinanceService
from app.services.incoming_queue_service import count_queue_items
from app.services.purchase_service import (
    PERSONAL_SOURCE_LABEL,
    add_purchase_payment,
    add_purchase_refund,
    cancel_purchase,
    create_purchase,
    get_purchase_balance,
    get_supplier_debt,
    is_personal_source_purchase,
)
from app.services.sales_service import _convert_currency
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.report_widgets import ReportKpiCard, SegmentedBar
from app.ui.widgets import (
    NUM_ALIGN,
    Card,
    ClickableCard,
    SearchResultPopup,
    align_numeric_columns,
    configure_dialog_buttons,
    configure_table,
    make_button,
    make_icon_button,
    money_str,
    show_toast,
    style_combo,
)

CENT = Decimal("0.01")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(CENT, rounding=ROUND_HALF_UP)


def _luhn_valid(digits: str) -> bool:
    if not digits.isdigit() or len(digits) != 15:
        return False
    total = 0
    for idx, ch in enumerate(digits):
        d = int(ch)
        if idx % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _translate_ru_to_en(text: str) -> str:
    ru_layout = "йцукенгшщзхъфывапролджэячсмитьбю.ё"
    en_layout = "qwertyuiop[]asdfghjkl;'zxcvbnm,./`"
    ru_up = "ЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ,Ё"
    en_up = 'QWERTYUIOP{}ASDFGHJKL:"ZXCVBNM<>~'
    trans_map = {ord(r): ord(e) for r, e in zip(ru_layout, en_layout)}
    trans_map.update({ord(r): ord(e) for r, e in zip(ru_up, en_up)})
    return text.translate(trans_map)


def _format_phone_spec(
    memory: str | None,
    color: str | None,
    battery_health: str | None = None,
    cosmetic_condition: str | None = None,
) -> str | None:
    parts = [p.strip() for p in (memory or "", color or "") if p and p.strip()]
    if battery_health and battery_health.strip():
        bh = battery_health.strip()
        parts.append(bh if bh.lower().startswith("bat") else f"Bat: {bh}")
    if cosmetic_condition and cosmetic_condition.strip():
        parts.append(cosmetic_condition.strip())
    return " • ".join(parts) if parts else None


def money_input(maximum: float = 999999999) -> QDoubleSpinBox:
    field = QDoubleSpinBox()
    field.setRange(0, maximum)
    field.setDecimals(2)
    field.setSingleStep(10)
    field.setMinimumHeight(36)
    return field


def rate_input() -> QDoubleSpinBox:
    field = QDoubleSpinBox()
    field.setRange(0.0001, 999999.9999)
    field.setDecimals(4)
    field.setValue(float(SettingsService.get_default_exchange_rate()))
    field.setSingleStep(0.1)
    field.setMinimumHeight(36)
    return field


def fill_table(table: QTableWidget, rows: list[tuple]) -> None:
    table.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            cell = QTableWidgetItem(str(value))
            if column > 0:
                cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            table.setItem(row, column, cell)


class ImeiEntryDialog(QDialog):
    """Окно ввода IMEI для товарной позиции закупки."""

    def __init__(
        self,
        product_name: str,
        max_quantity: int,
        existing_imeis: list[dict] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"IMEI — {product_name}")
        self.setMinimumSize(640, 440)
        self.setStyleSheet(theme.STYLE)

        self.max_quantity = max_quantity
        self.imei_list: list[dict] = list(existing_imeis or [])

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel(f"Enjamlar: {product_name}")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        self.counter_label = QLabel()
        self.counter_label.setObjectName("mutedText")
        root.addWidget(self.counter_label)

        form_row = QHBoxLayout()
        self.imei1_input = QLineEdit()
        self.imei1_input.setPlaceholderText("IMEI 1 (hökmany)*")
        self.imei2_input = QLineEdit()
        self.imei2_input.setPlaceholderText("IMEI 2 (hökmany däl)")
        self.sn_input = QLineEdit()
        self.sn_input.setPlaceholderText("Seriýa №")
        self.cond_input = style_combo(QComboBox())
        self.cond_input.addItem("Täze", "new")
        self.cond_input.addItem("B/U", "used")

        add_btn = make_button("+ IMEI goş", "secondary")
        add_btn.clicked.connect(self._add_imei)
        self.imei1_input.returnPressed.connect(self._add_imei)
        self.imei2_input.returnPressed.connect(self._add_imei)
        self.sn_input.returnPressed.connect(self._add_imei)

        form_row.addWidget(self.imei1_input, 2)
        form_row.addWidget(self.imei2_input, 2)
        form_row.addWidget(self.sn_input, 1)
        form_row.addWidget(self.cond_input)
        form_row.addWidget(add_btn)
        root.addLayout(form_row)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["IMEI 1", "IMEI 2", "Seriýa №", "Ýagdaýy"])
        configure_table(self.table, stretch_col=[0, 1], row_height=42)
        root.addWidget(self.table, 1)

        footer = QHBoxLayout()
        rem_btn = make_button("Saýlanan IMEI-ni poz", "danger")
        rem_btn.clicked.connect(self._remove_selected)
        footer.addWidget(rem_btn)
        footer.addStretch()

        cancel_btn = make_button("Ýatyr")
        cancel_btn.clicked.connect(self.reject)
        save_btn = make_button("Taýýar", "primary")
        save_btn.clicked.connect(self.accept)
        footer.addWidget(cancel_btn)
        footer.addWidget(save_btn)
        root.addLayout(footer)

        configure_dialog_buttons(self, save_btn, cancel_btn)
        self._refresh_table()
        self.imei1_input.setFocus()

    def _add_imei(self) -> None:
        if len(self.imei_list) >= self.max_quantity:
            QMessageBox.warning(
                self,
                "Çäk doldy",
                f"IMEI sany setirdäki sanyndan ({self.max_quantity}) köp bolup bilmez.",
            )
            return
        imei1 = self.imei1_input.text().strip()
        imei2 = self.imei2_input.text().strip() or None
        sn = self.sn_input.text().strip() or None
        cond = self.cond_input.currentData()

        if not imei1:
            QMessageBox.warning(self, "Ýalňyşlyk", "IMEI 1 giriziň.")
            return
        if imei2 and imei1 == imei2:
            QMessageBox.warning(self, "Ýalňyşlyk", "IMEI 1 we IMEI 2 birmeňzeş bolup bilmez.")
            return

        for rec in self.imei_list:
            existing_set = {rec["imei1"]}
            if rec.get("imei2"):
                existing_set.add(rec["imei2"])
            if imei1 in existing_set or (imei2 and imei2 in existing_set):
                QMessageBox.warning(self, "Gaýtalanma", "Bu IMEI eýýäm sanawa goşuldy.")
                return

        self.imei_list.append({
            "imei1": imei1,
            "imei2": imei2,
            "serial_number": sn,
            "condition": cond,
        })
        self.imei1_input.clear()
        self.imei2_input.clear()
        self.sn_input.clear()
        self._refresh_table()

    def _remove_selected(self) -> None:
        row = self.table.currentRow()
        if 0 <= row < len(self.imei_list):
            self.imei_list.pop(row)
            self._refresh_table()

    def _refresh_table(self) -> None:
        self.counter_label.setText(
            f"Goşulan IMEI: {len(self.imei_list)} / {self.max_quantity} sany "
            "(aksessuarlar üçin boş galdyryp bolýar)"
        )
        rows = [
            (
                r["imei1"],
                r.get("imei2") or "—",
                r.get("serial_number") or "—",
                "Täze" if r.get("condition", "new") == "new" else "B/U",
            )
            for r in self.imei_list
        ]
        fill_table(self.table, rows)


class QuickPhonePurchaseDialog(QDialog):
    """Компактное одноэкранное окно быстрого добавления телефона (IMEI) прямо в закупку."""

    def __init__(
        self,
        parent=None,
        currency: str = "USD",
        initial_query: str = "",
        existing_invoice_imeis: set[str] | None = None,
    ) -> None:
        super().__init__(parent)
        self.currency = currency
        self._existing_invoice_imeis = set(existing_invoice_imeis or set())
        self.phone_data: dict | None = None

        self.setWindowTitle("Täze telefon (IMEI) alyşa goşmak")
        self.setMinimumWidth(500)
        self.setStyleSheet(theme.STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel("Täze telefon (IMEI)")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        hint = QLabel(
            "Telefon aýratyn IMEI birligi hökmünde göni şu alyş fakturasyna goşular "
            "(kataloga aýratyn girip döretmek gerek däl)."
        )
        hint.setObjectName("mutedText")
        hint.setWordWrap(True)
        root.addWidget(hint)

        form = QFormLayout()
        form.setSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.model_input = QLineEdit()
        self.model_input.setMinimumHeight(36)
        self.model_input.setPlaceholderText("Mysal: iPhone 15 Pro Max ýa-da Redmi Note 14 Pro")
        models = list_distinct_phone_models()
        if models:
            completer = QCompleter(models, self.model_input)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            self.model_input.setCompleter(completer)
        form.addRow("Model *", self.model_input)

        spec_row = QHBoxLayout()
        spec_row.setSpacing(8)
        self.memory_input = style_combo(QComboBox())
        self.memory_input.setEditable(True)
        self.memory_input.setMinimumHeight(36)
        self.memory_input.addItems(["", "64GB", "128GB", "256GB", "512GB", "1TB"])
        if self.memory_input.lineEdit():
            self.memory_input.lineEdit().setPlaceholderText("Ýat (mysal: 256GB)")

        self.color_input = QLineEdit()
        self.color_input.setMinimumHeight(36)
        self.color_input.setPlaceholderText("Reňk (mysal: Gara, Titanium)")
        spec_row.addWidget(self.memory_input, 1)
        spec_row.addWidget(self.color_input, 1)
        form.addRow("Ýat / Reňk", spec_row)

        self.condition_combo = style_combo(QComboBox())
        self.condition_combo.setMinimumHeight(36)
        self.condition_combo.addItem("Täze", "new")
        self.condition_combo.addItem("B/U", "used")
        self.condition_combo.currentIndexChanged.connect(self._on_condition_changed)
        form.addRow("Ýagdaýy", self.condition_combo)

        self.used_row_widget = QWidget()
        used_row = QHBoxLayout(self.used_row_widget)
        used_row.setContentsMargins(0, 0, 0, 0)
        used_row.setSpacing(8)
        self.battery_input = QLineEdit()
        self.battery_input.setMinimumHeight(36)
        self.battery_input.setPlaceholderText("Batareýa % (mysal: 91%)")
        self.cosmetic_input = QLineEdit()
        self.cosmetic_input.setMinimumHeight(36)
        self.cosmetic_input.setPlaceholderText("Daşky görnüşi (mysal: Arassa)")
        used_row.addWidget(self.battery_input, 1)
        used_row.addWidget(self.cosmetic_input, 1)
        self.used_row_label = QLabel("B/U maglumaty")
        form.addRow(self.used_row_label, self.used_row_widget)
        self.used_row_label.setVisible(False)
        self.used_row_widget.setVisible(False)

        imei1_box = QVBoxLayout()
        imei1_box.setSpacing(3)
        self.imei1_input = QLineEdit()
        self.imei1_input.setMinimumHeight(36)
        self.imei1_input.setPlaceholderText("15 sanly IMEI 1 (skaner ýa-da el bilen)")
        self.imei1_input.textChanged.connect(self._update_imei_hint)
        self.imei_hint = QLabel("")
        self.imei_hint.setStyleSheet(f"font-size: 8.2pt; color: {theme.MUTED};")
        self.imei_hint.setVisible(False)
        imei1_box.addWidget(self.imei1_input)
        imei1_box.addWidget(self.imei_hint)
        form.addRow("IMEI 1 *", imei1_box)

        opt_ids = QHBoxLayout()
        opt_ids.setSpacing(8)
        self.imei2_input = QLineEdit()
        self.imei2_input.setMinimumHeight(36)
        self.imei2_input.setPlaceholderText("IMEI 2 (hökmany däl)")
        self.sn_input = QLineEdit()
        self.sn_input.setMinimumHeight(36)
        self.sn_input.setPlaceholderText("Seriýa № (hökmany däl)")
        opt_ids.addWidget(self.imei2_input, 1)
        opt_ids.addWidget(self.sn_input, 1)
        form.addRow("IMEI 2 / S/N", opt_ids)

        self.cost_input = money_input()
        self.cost_input.setSuffix(f" {currency}")
        form.addRow(f"Öz bahasy ({currency})", self.cost_input)

        root.addLayout(form)

        footer = QHBoxLayout()
        footer.addStretch()
        cancel_btn = make_button("Ýatyr")
        cancel_btn.clicked.connect(self.reject)
        add_btn = make_button("Alyşa goş", "primary")
        add_btn.clicked.connect(self._submit)
        footer.addWidget(cancel_btn)
        footer.addWidget(add_btn)
        root.addLayout(footer)

        configure_dialog_buttons(self, add_btn, cancel_btn)

        q = (initial_query or "").strip()
        if q:
            if q.isdigit() and 14 <= len(q) <= 16:
                self.imei1_input.setText(q)
                self.model_input.setFocus()
            else:
                self.model_input.setText(q)
                self.imei1_input.setFocus()
        else:
            self.model_input.setFocus()

    def _on_condition_changed(self) -> None:
        is_used = self.condition_combo.currentData() == "used"
        self.used_row_label.setVisible(is_used)
        self.used_row_widget.setVisible(is_used)

    def _update_imei_hint(self, text: str) -> None:
        s = text.strip()
        if not s:
            self.imei_hint.setVisible(False)
            return
        self.imei_hint.setVisible(True)
        if s.isdigit() and len(s) == 15:
            if _luhn_valid(s):
                self.imei_hint.setText("15 san • Luhn barlagy dogry")
                self.imei_hint.setStyleSheet(f"font-size: 8.2pt; font-weight: 600; color: {theme.GREEN};")
            else:
                self.imei_hint.setText("15 san • Luhn barlagy gabat gelmedi (sanlary barlaň)")
                self.imei_hint.setStyleSheet(f"font-size: 8.2pt; font-weight: 600; color: {theme.WARN_TEXT};")
        else:
            self.imei_hint.setText(f"Uzynlygy: {len(s)} nyşan (adatça 15 san)")
            self.imei_hint.setStyleSheet(f"font-size: 8.2pt; color: {theme.MUTED};")

    def _submit(self) -> None:
        model_name = self.model_input.text().strip()
        imei1 = self.imei1_input.text().strip()
        imei2 = self.imei2_input.text().strip() or None
        sn = self.sn_input.text().strip() or None
        memory = self.memory_input.currentText().strip() or None
        color = self.color_input.text().strip() or None
        condition = self.condition_combo.currentData() or "new"
        battery = self.battery_input.text().strip() or None if condition == "used" else None
        cosmetic = self.cosmetic_input.text().strip() or None if condition == "used" else None
        unit_cost = _q2(Decimal(str(self.cost_input.value())))

        if not model_name:
            QMessageBox.warning(self, "Model görkezilmedik", "Telefon modeliniň adyny giriziň.")
            self.model_input.setFocus()
            return
        if not imei1:
            QMessageBox.warning(self, "IMEI görkezilmedik", "Hökmany IMEI 1 giriziň.")
            self.imei1_input.setFocus()
            return
        if imei2 and imei1 == imei2:
            QMessageBox.warning(self, "Ýalňyşlyk", "IMEI 1 we IMEI 2 birmeňzeş bolup bilmez.")
            return
        if imei1 in self._existing_invoice_imeis or (imei2 and imei2 in self._existing_invoice_imeis):
            QMessageBox.warning(self, "Gaýtalanma", "Bu IMEI eýýäm häzirki alyş fakturasyna goşuldy.")
            return

        with SessionLocal() as session:
            existing = session.execute(
                select(StockItem, Product.name)
                .join(Product, StockItem.product_id == Product.id)
                .where(
                    (StockItem.imei1 == imei1)
                    | (StockItem.imei2 == imei1)
                    | (
                        (StockItem.imei1 == imei2) | (StockItem.imei2 == imei2)
                        if imei2
                        else False
                    )
                )
            ).first()
            if existing is not None:
                ex_item, ex_name = existing
                status_lbl = "Skladda bar" if ex_item.status == "in_stock" else "Satyldy"
                QMessageBox.warning(
                    self,
                    "IMEI bazada bar",
                    f"IMEI {imei1} eýýäm bazada hasaba alnan:\n"
                    f"Model: {ex_name} (ID #{ex_item.id}, status: {status_lbl}).",
                )
                return

        self.phone_data = {
            "model_name": model_name,
            "memory": memory,
            "color": color,
            "condition": condition,
            "battery_health": battery,
            "cosmetic_condition": cosmetic,
            "imei1": imei1,
            "imei2": imei2,
            "serial_number": sn,
            "unit_cost": unit_cost,
            "spec_summary": _format_phone_spec(memory, color, battery, cosmetic),
        }
        self.accept()


class RefundDialog(QDialog):
    """Регистрация возврата денег от поставщика."""

    def __init__(self, purchase_currency: str, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Üpjün edijiden puluň yzyna gaýtarylmasy")
        self.setMinimumWidth(440)
        self.setStyleSheet(theme.STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel("Yzyna gaýtarmany hasaba almak")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        info = QLabel(
            f"Alyş walýutasy: {purchase_currency}\n"
            "Hakyky alnan mukdary we gaýtarylan günki kursy görkeziň."
        )
        info.setObjectName("mutedText")
        info.setWordWrap(True)
        root.addWidget(info)

        form = QFormLayout()
        form.setSpacing(10)
        self.currency_input = style_combo(QComboBox())
        self.currency_input.addItems(["USD", "TMT"])
        self.amount_input = money_input()
        self.rate_input = rate_input()
        self.description_input = QLineEdit()
        self.description_input.setPlaceholderText("Hökmany däl")

        form.addRow("Gaýtarma walýutasy", self.currency_input)
        form.addRow("Gaýtarma mukdary", self.amount_input)
        form.addRow("Kurs (1 USD = X TMT)", self.rate_input)
        form.addRow("Bellik", self.description_input)
        root.addLayout(form)

        buttons = QHBoxLayout()
        buttons.addStretch()
        cancel_button = make_button("Ýatyr")
        cancel_button.clicked.connect(self.reject)
        save_button = make_button("Gaýtarmany hasaba al", "primary")
        save_button.clicked.connect(self._validate)
        buttons.addWidget(cancel_button)
        buttons.addWidget(save_button)
        root.addLayout(buttons)
        configure_dialog_buttons(self, save_button, cancel_button)
        self.amount_input.setFocus()

    def _validate(self) -> None:
        if self.amount_input.value() <= 0:
            QMessageBox.warning(self, "Nädogry mukdar", "Gaýtarma mukdary noldan uly bolmaly.")
            return
        self.accept()

    def get_data(self) -> dict:
        return {
            "currency": self.currency_input.currentText(),
            "amount": Decimal(str(self.amount_input.value())),
            "exchange_rate": Decimal(str(self.rate_input.value())),
            "description": self.description_input.text().strip() or None,
        }


class PurchaseDetailsDialog(QDialog):
    """Просмотр закупки, платежей, аннулирования и возвратов с адаптивной прокруткой."""

    def __init__(self, purchase_id: int, parent=None) -> None:
        super().__init__(parent)
        self.purchase_id = purchase_id

        self.setWindowTitle(f"Alyş №{purchase_id}")
        self.resize(860, 740)
        self.setMinimumSize(700, 520)
        self.setStyleSheet(theme.STYLE)

        self._build_ui()
        self._load_data()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("page")
        root = QVBoxLayout(content)
        root.setContentsMargins(24, 20, 24, 16)
        root.setSpacing(12)

        self.title_label = QLabel(f"Alyş №{self.purchase_id}")
        self.title_label.setObjectName("pageTitle")
        root.addWidget(self.title_label)

        self.info_label = QLabel()
        self.info_label.setObjectName("mutedText")
        self.info_label.setWordWrap(True)
        root.addWidget(self.info_label)

        self.status_label = QLabel()
        root.addWidget(self.status_label)

        self.balance_label = QLabel()
        root.addWidget(self.balance_label)

        self.cancellation_label = QLabel()
        self.cancellation_label.setWordWrap(True)
        self.cancellation_label.setObjectName("mutedText")
        root.addWidget(self.cancellation_label)

        items_title = QLabel("Alyşyň düzümi")
        items_title.setObjectName("cardTitle")
        root.addWidget(items_title)

        self.items_table = QTableWidget(0, 6)
        self.items_table.setHorizontalHeaderLabels([
            "Haryt", "Kategoriýa", "Brend / Model", "Sany", "Baha", "Jemi",
        ])
        configure_table(self.items_table, stretch_col=[0, 2], row_height=42)
        self.items_table.setMinimumHeight(130)
        root.addWidget(self.items_table)

        payments_title = QLabel("Tölegler taryhy")
        payments_title.setObjectName("cardTitle")
        root.addWidget(payments_title)

        self.payments_table = QTableWidget(0, 4)
        self.payments_table.setHorizontalHeaderLabels(["Sene", "Walýuta", "Jemi", "Kurs"])
        configure_table(self.payments_table, stretch_col=0, row_height=40)
        self.payments_table.setMinimumHeight(110)
        root.addWidget(self.payments_table)

        self.payment_section = QWidget()
        payment_layout = QVBoxLayout(self.payment_section)
        payment_layout.setContentsMargins(0, 0, 0, 0)
        payment_layout.setSpacing(8)

        payment_title = QLabel("Üpjün edijä töleg goşmak")
        payment_title.setObjectName("cardTitle")
        payment_layout.addWidget(payment_title)

        payment_row = QHBoxLayout()
        self.payment_currency = style_combo(QComboBox())
        self.payment_currency.addItems(["USD", "TMT"])
        self.payment_amount = money_input()
        self.payment_rate = rate_input()
        add_payment_button = make_button("Töleg goş", "primary")
        add_payment_button.clicked.connect(self._add_payment)

        payment_row.addWidget(QLabel("Walýuta"))
        payment_row.addWidget(self.payment_currency)
        payment_row.addWidget(QLabel("Jemi"))
        payment_row.addWidget(self.payment_amount, 1)
        payment_row.addWidget(QLabel("Kurs"))
        payment_row.addWidget(self.payment_rate)
        payment_row.addWidget(add_payment_button)
        payment_layout.addLayout(payment_row)
        root.addWidget(self.payment_section)

        refunds_title = QLabel("Üpjün edijiden yzyna gaýtarmalar taryhy")
        refunds_title.setObjectName("cardTitle")
        root.addWidget(refunds_title)

        self.refunds_table = QTableWidget(0, 4)
        self.refunds_table.setHorizontalHeaderLabels(["Sene", "Walýuta", "Jemi", "Bellik"])
        configure_table(self.refunds_table, stretch_col=3, row_height=40)
        self.refunds_table.setMinimumHeight(105)
        root.addWidget(self.refunds_table)

        self.refund_section = QWidget()
        refund_layout = QVBoxLayout(self.refund_section)
        refund_layout.setContentsMargins(0, 0, 0, 0)
        self.refund_hint = QLabel()
        self.refund_hint.setObjectName("mutedText")
        self.refund_hint.setWordWrap(True)
        refund_layout.addWidget(self.refund_hint)
        self.refund_button = make_button("Gaýtarmany hasaba al", "primary")
        self.refund_button.clicked.connect(self._open_refund)
        refund_layout.addWidget(self.refund_button, alignment=Qt.AlignmentFlag.AlignLeft)
        root.addWidget(self.refund_section)

        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        footer = QWidget()
        footer.setObjectName("dialogFooter")
        buttons = QHBoxLayout(footer)
        buttons.setContentsMargins(24, 12, 24, 12)
        buttons.addStretch()

        self.cancel_purchase_button = make_button("Alyşy ýatyr", "danger")
        self.cancel_purchase_button.clicked.connect(self._cancel_purchase)
        close_button = make_button("Ýap")
        close_button.clicked.connect(self.accept)

        buttons.addWidget(self.cancel_purchase_button)
        buttons.addWidget(close_button)
        outer.addWidget(footer)
        configure_dialog_buttons(self, add_payment_button, close_button)

    def _load_data(self) -> None:
        with SessionLocal() as session:
            purchase = session.get(Purchase, self.purchase_id)
            if purchase is None:
                QMessageBox.warning(self, "Alyş tapylmady", "Resminama ýok.")
                self.reject()
                return

            self.currency = purchase.currency
            self.status = purchase.status
            self.document_rate = Decimal(str(purchase.exchange_rate))
            self.cancelled_at = purchase.cancelled_at if purchase.status == "cancelled" else None
            self.cancellation_reason = (
                purchase.cancellation_reason if purchase.status == "cancelled" else None
            )

            self.is_personal_source = is_personal_source_purchase(purchase)
            supplier_text = (
                PERSONAL_SOURCE_LABEL
                if self.is_personal_source
                else (purchase.supplier_name or "").strip()
            )
            self.info_label.setText(
                f"Sene: {purchase.purchase_date:%d.%m.%Y %H:%M}   |   "
                f"Üpjün ediji: {supplier_text}   |   "
                f"Walýuta: {purchase.currency}   |   "
                f"Kurs: {purchase.exchange_rate}"
            )

            items = session.execute(
                select(PurchaseItem, Product, Category.name)
                .join(Product, PurchaseItem.product_id == Product.id)
                .outerjoin(Category, Product.category_id == Category.id)
                .where(PurchaseItem.purchase_id == self.purchase_id)
            ).all()

            payments = session.scalars(
                select(PurchasePayment)
                .where(PurchasePayment.purchase_id == self.purchase_id)
                .order_by(PurchasePayment.payment_date)
            ).all()

            refunds = session.scalars(
                select(PurchaseRefund)
                .where(PurchaseRefund.purchase_id == self.purchase_id)
                .order_by(PurchaseRefund.refund_date)
            ).all()

            item_rows = []
            for item, prod, cat_name in items:
                bm = " / ".join(filter(None, [(prod.brand or "").strip(), (prod.model or "").strip()]))
                if not bm and getattr(prod, "is_phone_unit", False) and prod.specification:
                    bm = prod.specification.strip()
                item_rows.append((
                    prod.name,
                    cat_name or "—",
                    bm or "—",
                    item.quantity,
                    money_str(item.unit_cost),
                    money_str(item.total_cost),
                ))
            payment_rows = [
                (
                    p.payment_date.strftime("%d.%m.%Y %H:%M"),
                    p.currency,
                    money_str(p.amount),
                    money_str(p.exchange_rate),
                )
                for p in payments
            ]
            refund_rows = [
                (
                    r.refund_date.strftime("%d.%m.%Y %H:%M"),
                    r.currency,
                    money_str(r.amount),
                    r.description or "—",
                )
                for r in refunds
            ]

        fill_table(self.items_table, item_rows)
        fill_table(self.payments_table, payment_rows)
        fill_table(self.refunds_table, refund_rows)

        if self.status == "cancelled":
            debt = get_supplier_debt(self.purchase_id)
            self.status_label.setText("Status: Ýatyryldy")
            self.status_label.setStyleSheet(
                "font-weight: 700; color: #737B86; background: #F0F1F3; padding: 8px 12px; border-radius: 8px;"
            )
            self.balance_label.setText(f"Üpjün edijiniň bergisi: {money_str(debt)} {self.currency}")
            self.balance_label.setStyleSheet(
                f"font-size: 15pt; font-weight: 700; color: {theme.RED};"
            )
            cancelled_text = "Ýatyrylan senesi: "
            if self.cancelled_at:
                cancelled_text += self.cancelled_at.strftime("%d.%m.%Y %H:%M")
            cancelled_text += f"   |   Sebäbi: {self.cancellation_reason or '—'}"
            self.cancellation_label.setText(cancelled_text)

            self.payment_section.hide()
            self.cancel_purchase_button.hide()
            self.refund_section.show()
            self.refund_hint.setText(
                f"Üpjün ediji gaýtarmaly: {money_str(debt)} {self.currency}. Gaýtarmalar bölekleýin bolup biler."
            )
            self.refund_button.setEnabled(debt > 0)
        else:
            balance = get_purchase_balance(self.purchase_id)
            if self.is_personal_source:
                self.status_label.setText(f"Status: {PERSONAL_SOURCE_LABEL}")
                self.status_label.setStyleSheet(
                    f"font-weight: 700; color: {theme.BLUE}; background: #EFF6FF; padding: 8px 12px; border-radius: 8px;"
                )
                self.balance_label.setText(
                    f"Dükanyň galan bergisi: 0.00 {self.currency} ({PERSONAL_SOURCE_LABEL}, bergisiz)"
                )
                self.balance_label.setStyleSheet(
                    f"font-size: 15pt; font-weight: 700; color: {theme.GREEN};"
                )
                self.cancellation_label.clear()
                self.payment_section.hide()
                self.cancel_purchase_button.show()
                self.refund_section.hide()
            else:
                self.status_label.setText("Status: Tölendi" if balance == 0 else "Status: Işjeň alyş")
                self.status_label.setStyleSheet(
                    f"font-weight: 700; color: {theme.GREEN}; background: #EAF7EF; padding: 8px 12px; border-radius: 8px;"
                )
                self.balance_label.setText(f"Dükanyň galan bergisi: {money_str(balance)} {self.currency}")
                self.balance_label.setStyleSheet(
                    f"font-size: 15pt; font-weight: 700; color: {theme.ACCENT};"
                )
                self.cancellation_label.clear()
                self.payment_section.show()
                self.cancel_purchase_button.show()
                self.refund_section.hide()
                self.payment_rate.setValue(float(self.document_rate))

    def _add_payment(self) -> None:
        amount = Decimal(str(self.payment_amount.value()))
        if amount <= 0:
            QMessageBox.warning(self, "Nädogry mukdar", "Töleg mukdary noldan uly bolmaly.")
            return
        try:
            add_purchase_payment(
                purchase_id=self.purchase_id,
                currency=self.payment_currency.currentText(),
                amount=amount,
                exchange_rate=self.payment_rate.value(),
            )
            self.payment_amount.setValue(0)
            self._load_data()
        except (ValueError, TypeError) as error:
            QMessageBox.warning(self, "Maglumatlary barlaň", str(error))
        except SQLAlchemyError as error:
            QMessageBox.critical(self, "Töleg ýalňyşlygy", f"Tölegi goşup bolmady:\n{error}")

    def _cancel_purchase(self) -> None:
        reason, accepted = QInputDialog.getText(
            self, "Alyşy ýatyrmak", "Ýatyrmagyň sebäbini görkeziň:"
        )
        if not accepted:
            return
        if not reason.strip():
            QMessageBox.warning(self, "Sebäp görkezilmedik", "Ýatyrmak üçin sebäbini görkezmek hökmany.")
            return

        confirmation = QMessageBox.question(
            self,
            "Ýatyrmagy tassyklamak",
            "Alyşy ýatyrmalymy?\n\n"
            "Harytlar skladdan aýrylar. Dükanyň tölenmedik bergisi nollanar, "
            "eýýäm tölenen pul bolsa üpjün edijiniň dükana bergisi bolar.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return

        try:
            cancel_purchase(self.purchase_id, reason)
            show_toast(self, "Alyş üstünlikli ýatyryldy.", kind="success")
            self._load_data()
        except (ValueError, TypeError) as error:
            QMessageBox.warning(self, "Alyşy ýatyryp bolmaýar", str(error))
        except SQLAlchemyError as error:
            QMessageBox.critical(self, "Ýalňyşlyk", f"Alyşy ýatyryp bolmady:\n{error}")

    def _open_refund(self) -> None:
        dialog = RefundDialog(self.currency, self)
        if not dialog.exec():
            return
        data = dialog.get_data()
        try:
            add_purchase_refund(
                purchase_id=self.purchase_id,
                currency=data["currency"],
                amount=data["amount"],
                exchange_rate=data["exchange_rate"],
                description=data["description"],
            )
            show_toast(self, "Gaýtarma hasaba alyndy we kassa žurnalyna goşuldy.", kind="success")
            self._load_data()
        except (ValueError, TypeError) as error:
            QMessageBox.warning(self, "Gaýtarmany hasaba alyp bolmaýar", str(error))
        except SQLAlchemyError as error:
            QMessageBox.critical(self, "Gaýtarma ýalňyşlygy", f"Gaýtarmany hasaba alyp bolmady:\n{error}")


class PurchasePage(QWidget):
    """Современное рабочее пространство приёмки/закупок (Täze alyş + Alyş taryhy)."""

    navigateRequested = Signal(str)

    COL_NAME = 0
    COL_IMEI = 1
    COL_QTY = 2
    COL_COST = 3
    COL_TOTAL = 4
    COL_DEL = 5

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("page")

        self.invoice_items: list[dict] = []
        self.purchases: list[dict] = []
        self.suppliers: list[str] = []
        self._cash_balances: dict[str, Decimal] = {
            "USD": Decimal("0.00"),
            "TMT": Decimal("0.00"),
        }
        self._prev_doc_currency: str = "USD"
        self._payment_mode: str = "personal"  # personal | full_cash | credit
        self._updating_table: bool = False
        self._updating_mixed: bool = False

        self._live_search_timer = QTimer(self)
        self._live_search_timer.setSingleShot(True)
        self._live_search_timer.timeout.connect(self._run_live_search)

        self._build_ui()
        self._setup_shortcuts()
        self._load_data()

    # ── UI Construction ───────────────────────────────────────────────

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 18, 24, 18)
        root.setSpacing(14)

        # Top header bar: Title + SegmentedBar + optional Incoming Queue pill
        header = QHBoxLayout()
        header.setSpacing(14)

        title = QLabel("Alyşlar")
        title.setObjectName("pageTitle")
        header.addWidget(title)

        self.section_bar = SegmentedBar(["Täze alyş", "Alyş taryhy"], self)
        self.section_bar.currentChanged.connect(self._on_section_changed)
        header.addWidget(self.section_bar)

        header.addStretch(1)

        self.queue_pill_btn = QPushButton("")
        self.queue_pill_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.queue_pill_btn.setFixedHeight(34)
        self.queue_pill_btn.setStyleSheet(
            f"QPushButton {{ background: {theme.ACCENT_BG}; color: {theme.ACCENT}; "
            f"border: 1px solid {theme.ACCENT}; border-radius: 10px; "
            "padding: 0 14px; font-weight: 700; font-size: 8.8pt; }"
            f"QPushButton:hover {{ background: {theme.ACCENT}; color: {theme.WHITE}; }}"
        )
        self.queue_pill_btn.clicked.connect(
            lambda: self.navigateRequested.emit("Kabul ediş nobaty")
        )
        self.queue_pill_btn.setVisible(False)
        header.addWidget(self.queue_pill_btn)

        root.addLayout(header)

        # Stacked workspace pages
        self.pages_stack = QStackedWidget()
        self.pages_stack.addWidget(self._build_new_purchase_tab())
        self.pages_stack.addWidget(self._build_history_tab())
        root.addWidget(self.pages_stack, 1)

        # Floating live-search popup
        self.live_search_popup = SearchResultPopup(self)
        self.live_search_popup.itemClicked.connect(self._on_live_search_item_clicked)
        self.live_search_popup.hide()

    def _build_new_purchase_tab(self) -> QWidget:
        page = QWidget()
        split = QHBoxLayout(page)
        split.setContentsMargins(0, 0, 0, 0)
        split.setSpacing(16)

        # ── Left column (65%): Unified Search + Quick Create + Inline Table ──
        left_card = Card(margins=(16, 14, 16, 14), spacing=10)

        search_row = QHBoxLayout()
        search_row.setSpacing(8)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "Haryt ady, model, ştrihkod ýa-da SKU ýazyň / skan ediň (Ctrl+K)..."
        )
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumHeight(40)
        self.search_input.textChanged.connect(self._schedule_live_search)
        self.search_input.returnPressed.connect(self._on_search_enter)
        self.search_input.installEventFilter(self)
        search_row.addWidget(self.search_input, 1)

        self.quick_new_product_btn = make_icon_button("Täze ştuk", "plus", "secondary")
        self.quick_new_product_btn.setMinimumHeight(40)
        self.quick_new_product_btn.setToolTip(
            "Katalogda ýok täze ştuk haryt (aksessuar, zapçast we ş.m.) döredip göni alyşa goşmak"
        )
        self.quick_new_product_btn.clicked.connect(lambda: self._open_quick_create_product())
        search_row.addWidget(self.quick_new_product_btn)

        self.quick_new_phone_btn = make_icon_button("+ Telefon (IMEI)", "phone", "secondary")
        self.quick_new_phone_btn.setMinimumHeight(40)
        self.quick_new_phone_btn.setToolTip(
            "Täze ýa-da B/U telefony IMEI bilen göni alyşa goşmak"
        )
        self.quick_new_phone_btn.clicked.connect(lambda: self._open_quick_create_phone())
        search_row.addWidget(self.quick_new_phone_btn)

        left_card.body.addLayout(search_row)

        # Sub-toolbar above invoice table
        tools_row = QHBoxLayout()
        tools_row.setSpacing(8)

        self.invoice_meta_label = QLabel("Setirler: 0  •  Jemi sany: 0")
        self.invoice_meta_label.setStyleSheet(
            f"color: {theme.MUTED}; font-size: 9pt; font-weight: 600;"
        )
        tools_row.addWidget(self.invoice_meta_label)
        tools_row.addStretch(1)

        low_stock_btn = make_icon_button("Az galanlary doldur", "bolt")
        low_stock_btn.setToolTip("Skladda iň az çäkden pes harytlary awtomat goşmak")
        low_stock_btn.clicked.connect(self._fill_low_stock_products)
        tools_row.addWidget(low_stock_btn)

        clear_btn = make_button("Arassala")
        clear_btn.clicked.connect(self._clear_invoice_prompt)
        tools_row.addWidget(clear_btn)

        left_card.body.addLayout(tools_row)

        # Inline-editable invoice table
        self.items_table = QTableWidget(0, 6)
        self.items_table.setHorizontalHeaderLabels([
            "Haryt (Kategoriýa • Brend / Model)",
            "IMEI",
            "Sany",
            "Öz bahasy",
            "Jemi",
            "",
        ])
        configure_table(self.items_table, stretch_col=0, row_height=46)
        self.items_table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        align_numeric_columns(self.items_table, (self.COL_QTY, self.COL_COST, self.COL_TOTAL))
        for col, width in (
            (self.COL_IMEI, 138),
            (self.COL_QTY, 74),
            (self.COL_COST, 114),
            (self.COL_TOTAL, 118),
            (self.COL_DEL, 44),
        ):
            self.items_table.setColumnWidth(col, width)

        self.items_table.itemChanged.connect(self._on_invoice_item_changed)
        self.items_table.cellDoubleClicked.connect(self._on_invoice_cell_double_clicked)
        left_card.body.addWidget(self.items_table, 1)

        hint_lbl = QLabel(
            "Sany we Öz bahasy öýjüklerini göni tablisada üýtgedip bilersiňiz  •  "
            "IMEI goşmak üçin IMEI sütünine iki gezek basyň  •  Del — setiri pozmak"
        )
        hint_lbl.setObjectName("mutedText")
        hint_lbl.setStyleSheet(f"color: {theme.MUTED}; font-size: 8.3pt;")
        left_card.body.addWidget(hint_lbl)

        split.addWidget(left_card, 13)

        # ── Right column (35%): Document settings, 3-mode payment, Confirm ──
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        right_scroll.setMinimumWidth(345)
        right_scroll.setMaximumWidth(440)

        right_card = Card(margins=(18, 16, 18, 16), spacing=12)

        sec_title = QLabel("Resminama we töleg")
        sec_title.setObjectName("cardTitle")
        right_card.body.addWidget(sec_title)

        # Document currency + exchange rate
        curr_rate_row = QHBoxLayout()
        curr_rate_row.setSpacing(8)

        curr_col = QVBoxLayout()
        curr_col.setSpacing(4)
        curr_lbl = QLabel("Walýuta")
        curr_lbl.setObjectName("mutedText")
        self.doc_currency_combo = style_combo(QComboBox())
        self.doc_currency_combo.setMinimumHeight(36)
        self.doc_currency_combo.addItems(["USD", "TMT"])
        self.doc_currency_combo.currentTextChanged.connect(self._on_doc_currency_changed)
        curr_col.addWidget(curr_lbl)
        curr_col.addWidget(self.doc_currency_combo)

        rate_col = QVBoxLayout()
        rate_col.setSpacing(4)
        rate_lbl = QLabel("Kurs (1 USD = X TMT)")
        rate_lbl.setObjectName("mutedText")
        self.doc_rate_spin = rate_input()
        self.doc_rate_spin.valueChanged.connect(lambda _v: self._refresh_totals_and_payment())
        rate_col.addWidget(rate_lbl)
        rate_col.addWidget(self.doc_rate_spin)

        curr_rate_row.addLayout(curr_col, 2)
        curr_rate_row.addLayout(rate_col, 3)
        right_card.body.addLayout(curr_rate_row)

        # 3 Clear Payment Modes
        mode_lbl = QLabel("Töleg görnüşi")
        mode_lbl.setObjectName("mutedText")
        right_card.body.addWidget(mode_lbl)

        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_buttons: dict[str, QPushButton] = {}

        for key, text in (
            ("personal", "Şahsy çeşme"),
            ("full_cash", "Kassadan töle"),
            ("credit", "Bergä al"),
        ):
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setMinimumHeight(36)
            btn.clicked.connect(lambda _=False, m=key: self._set_payment_mode(m))
            self._mode_group.addButton(btn)
            self._mode_buttons[key] = btn
            mode_row.addWidget(btn, 1)
        right_card.body.addLayout(mode_row)

        # Supplier field
        sup_col = QVBoxLayout()
        sup_col.setSpacing(4)
        self.supplier_label = QLabel("Üpjün ediji")
        self.supplier_label.setObjectName("mutedText")
        self.supplier_combo = style_combo(QComboBox())
        self.supplier_combo.setEditable(True)
        self.supplier_combo.setMinimumHeight(36)
        sup_col.addWidget(self.supplier_label)
        sup_col.addWidget(self.supplier_combo)
        right_card.body.addLayout(sup_col)

        # Context-sensitive payment details box
        self.payment_box = QFrame()
        self.payment_box.setObjectName("purchasePayBox")
        self.payment_box.setStyleSheet(
            f"QFrame#purchasePayBox {{ background: {theme.SURFACE_SUBTLE}; "
            f"border: 1px solid {theme.BORDER}; border-radius: 10px; }}"
        )
        pay_box_lay = QVBoxLayout(self.payment_box)
        pay_box_lay.setContentsMargins(12, 10, 12, 10)
        pay_box_lay.setSpacing(8)

        # Mode A: Personal info
        self.personal_info_label = QLabel(
            "Kassadan pul alynmaýar we üpjün edijä bergi döremeýär. "
            "Harytlar göni sklada girizilýär."
        )
        self.personal_info_label.setWordWrap(True)
        self.personal_info_label.setStyleSheet(
            f"color: {theme.MUTED}; font-size: 8.6pt; background: transparent;"
        )
        pay_box_lay.addWidget(self.personal_info_label)

        # Mode B: Full Cash payment widget
        self.full_cash_widget = QWidget()
        self.full_cash_widget.setStyleSheet("background: transparent;")
        fc_lay = QVBoxLayout(self.full_cash_widget)
        fc_lay.setContentsMargins(0, 0, 0, 0)
        fc_lay.setSpacing(8)

        self.cash_source_combo = style_combo(QComboBox())
        self.cash_source_combo.setMinimumHeight(34)
        self.cash_source_combo.addItem("Kassa USD", "USD")
        self.cash_source_combo.addItem("Kassa TMT", "TMT")
        self.cash_source_combo.addItem("Garyşyk (USD + TMT)", "MIXED")
        self.cash_source_combo.currentIndexChanged.connect(self._on_cash_source_changed)
        fc_lay.addWidget(self.cash_source_combo)

        self.cash_balance_label = QLabel("")
        self.cash_balance_label.setStyleSheet(
            f"color: {theme.MUTED}; font-size: 8.3pt; background: transparent;"
        )
        fc_lay.addWidget(self.cash_balance_label)

        self.cash_deduct_label = QLabel("")
        self.cash_deduct_label.setWordWrap(True)
        self.cash_deduct_label.setStyleSheet(
            f"color: {theme.NAVY}; font-size: 9pt; font-weight: 700; background: transparent;"
        )
        fc_lay.addWidget(self.cash_deduct_label)

        self.mixed_widget = QWidget()
        self.mixed_widget.setStyleSheet("background: transparent;")
        mix_form = QFormLayout(self.mixed_widget)
        mix_form.setContentsMargins(0, 2, 0, 0)
        mix_form.setSpacing(6)
        self.mixed_usd_spin = money_input()
        self.mixed_usd_spin.setSuffix(" USD")
        self.mixed_usd_spin.valueChanged.connect(self._on_mixed_usd_changed)
        self.mixed_tmt_spin = money_input()
        self.mixed_tmt_spin.setSuffix(" TMT")
        self.mixed_tmt_spin.valueChanged.connect(self._on_mixed_tmt_changed)
        mix_form.addRow("USD kassa:", self.mixed_usd_spin)
        mix_form.addRow("TMT kassa:", self.mixed_tmt_spin)
        self.mixed_status_label = QLabel("")
        self.mixed_status_label.setStyleSheet(
            f"color: {theme.MUTED}; font-size: 8.3pt; background: transparent;"
        )
        mix_form.addRow(self.mixed_status_label)
        fc_lay.addWidget(self.mixed_widget)
        pay_box_lay.addWidget(self.full_cash_widget)

        # Mode C: Credit (Debt) widget with optional advance
        self.credit_widget = QWidget()
        self.credit_widget.setStyleSheet("background: transparent;")
        cr_lay = QVBoxLayout(self.credit_widget)
        cr_lay.setContentsMargins(0, 0, 0, 0)
        cr_lay.setSpacing(8)

        adv_lbl = QLabel("Öňünden töleg / awans (0 — doly bergä)")
        adv_lbl.setStyleSheet(f"color: {theme.MUTED}; font-size: 8.4pt; background: transparent;")
        cr_lay.addWidget(adv_lbl)

        adv_row = QHBoxLayout()
        adv_row.setSpacing(6)
        self.advance_currency_combo = style_combo(QComboBox())
        self.advance_currency_combo.setMinimumHeight(34)
        self.advance_currency_combo.addItems(["USD", "TMT"])
        self.advance_currency_combo.currentTextChanged.connect(
            lambda _t: self._refresh_totals_and_payment()
        )
        self.advance_amount_spin = money_input()
        self.advance_amount_spin.setMinimumHeight(34)
        self.advance_amount_spin.valueChanged.connect(
            lambda _v: self._refresh_totals_and_payment()
        )
        adv_row.addWidget(self.advance_currency_combo)
        adv_row.addWidget(self.advance_amount_spin, 1)
        cr_lay.addLayout(adv_row)

        self.credit_balance_hint = QLabel("")
        self.credit_balance_hint.setStyleSheet(
            f"color: {theme.MUTED}; font-size: 8.2pt; background: transparent;"
        )
        cr_lay.addWidget(self.credit_balance_hint)

        self.credit_debt_preview = QLabel("")
        self.credit_debt_preview.setWordWrap(True)
        self.credit_debt_preview.setStyleSheet(
            f"color: {theme.ACCENT}; font-size: 9pt; font-weight: 700; background: transparent;"
        )
        cr_lay.addWidget(self.credit_debt_preview)
        pay_box_lay.addWidget(self.credit_widget)

        right_card.body.addWidget(self.payment_box)

        # Note input
        note_col = QVBoxLayout()
        note_col.setSpacing(4)
        note_lbl = QLabel("Bellik")
        note_lbl.setObjectName("mutedText")
        self.note_input = QLineEdit()
        self.note_input.setMinimumHeight(36)
        self.note_input.setPlaceholderText("Hökmany däl (mysal: faktura №)")
        note_col.addWidget(note_lbl)
        note_col.addWidget(self.note_input)
        right_card.body.addLayout(note_col)

        right_card.body.addStretch(1)

        # Divider + Totals block
        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setStyleSheet(f"color: {theme.BORDER}; background: {theme.BORDER}; max-height: 1px;")
        right_card.body.addWidget(divider)

        total_row = QHBoxLayout()
        total_cap = QLabel("JEMI")
        total_cap.setStyleSheet(f"font-size: 10pt; font-weight: 700; color: {theme.MUTED};")
        self.total_amount_label = QLabel("0.00 USD")
        self.total_amount_label.setStyleSheet(
            f"font-size: 17pt; font-weight: 800; color: {theme.NAVY};"
        )
        total_row.addWidget(total_cap)
        total_row.addStretch(1)
        total_row.addWidget(self.total_amount_label)
        right_card.body.addLayout(total_row)

        self.total_equiv_label = QLabel("≈ 0.00 TMT")
        self.total_equiv_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.total_equiv_label.setStyleSheet(f"font-size: 8.6pt; color: {theme.MUTED};")
        right_card.body.addWidget(self.total_equiv_label)

        self.confirm_btn = make_button("Alyşy tassykla (F12)", "primary")
        self.confirm_btn.setFixedHeight(44)
        self.confirm_btn.clicked.connect(self._confirm_purchase)
        right_card.body.addWidget(self.confirm_btn)

        right_scroll.setWidget(right_card)
        split.addWidget(right_scroll, 7)

        self._set_payment_mode("personal")
        return page

    def _build_history_tab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        # KPI cards row
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(12)

        self.kpi_total = ReportKpiCard("Jemi alyşlar", theme.NAVY)
        kpi_row.addWidget(self.kpi_total, 2)

        self.kpi_paid = ReportKpiCard("Tölenen (işjeň)", theme.PROFIT)
        kpi_row.addWidget(self.kpi_paid, 3)

        self.kpi_debt = ReportKpiCard("Üpjün edijilere bergi", theme.DANGER)
        kpi_row.addWidget(self.kpi_debt, 3)

        # Preserved clickable monthly expenses card
        self.expenses_card = ClickableCard(margins=(14, 10, 14, 10), spacing=3)
        self.expenses_card.setToolTip("Täze çykdajy ýazmak üçin basyň")
        self.expenses_card.clicked.connect(self._open_expense_dialog)
        exp_head = QHBoxLayout()
        exp_title = QLabel("Çykdajylar (şu aý)")
        exp_title.setStyleSheet(f"font-size: 9pt; font-weight: 600; color: {theme.MUTED};")
        exp_badge = QLabel("+ Ýaz →")
        exp_badge.setStyleSheet(
            f"color: {theme.ACCENT}; font-size: 8pt; font-weight: 700; "
            f"background: {theme.ACCENT_BG}; padding: 1px 7px; border-radius: 7px;"
        )
        exp_head.addWidget(exp_title, 1)
        exp_head.addWidget(exp_badge)
        self.expenses_card.body.addLayout(exp_head)

        self.expenses_value = QLabel("$0.00  |  0.00 TMT")
        self.expenses_value.setStyleSheet(
            f"color: {theme.ACCENT}; font-size: 12.5pt; font-weight: 800;"
        )
        self.expenses_sub = QLabel("Şu aýda 0 ýazgy")
        self.expenses_sub.setStyleSheet(f"color: {theme.MUTED}; font-size: 8.2pt;")
        self.expenses_card.body.addWidget(self.expenses_value)
        self.expenses_card.body.addWidget(self.expenses_sub)
        kpi_row.addWidget(self.expenses_card, 3)

        lay.addLayout(kpi_row)

        # Filter bar
        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)

        self.purchase_history_search = QLineEdit()
        self.purchase_history_search.setPlaceholderText(
            "Alyş belgisi, haryt, kategoriýa, model, üpjün ediji ýa-da bellik boýunça gözleg..."
        )
        self.purchase_history_search.setClearButtonEnabled(True)
        self.purchase_history_search.setMinimumHeight(38)
        self.purchase_history_search.textChanged.connect(self._filter_history)
        filter_row.addWidget(self.purchase_history_search, 1)

        self.history_status_bar = SegmentedBar(
            ["Ählisi", "Bergili", "Tölendi", "Şahsy çeşme", "Ýatyryldy"], self
        )
        self.history_status_bar.currentChanged.connect(lambda _i: self._filter_history())
        filter_row.addWidget(self.history_status_bar)

        refresh_btn = make_icon_button("Täzele", "refresh")
        refresh_btn.clicked.connect(self._load_data)
        filter_row.addWidget(refresh_btn)

        lay.addLayout(filter_row)

        # History table
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels([
            "№",
            "Sene",
            "Harytlar (Ady • Kategoriýa • Model)",
            "Üpjün ediji",
            "Walýuta",
            "Jemi",
            "Tölendi",
            "Galan bergi",
            "Ýagdaýy",
        ])
        configure_table(self.table, stretch_col=2, row_height=46)
        align_numeric_columns(self.table, (5, 6, 7))
        for col, width in (
            (0, 52), (1, 138), (3, 125), (4, 72),
            (5, 100), (6, 100), (7, 105), (8, 126),
        ):
            self.table.setColumnWidth(col, width)
        self.table.cellDoubleClicked.connect(self._open_selected)
        for seq in ("Return", "Enter"):
            sc = QShortcut(QKeySequence(seq), self.table)
            sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            sc.activated.connect(self._open_selected_button)
        lay.addWidget(self.table, 1)

        # Footer action bar
        actions = QHBoxLayout()
        open_btn = make_icon_button("Saýlanan alyşy aç", "list", "primary")
        open_btn.clicked.connect(self._open_selected_button)
        actions.addWidget(open_btn)

        repeat_btn = make_icon_button("Täze alyşa göçür (Gaýtala)", "repeat")
        repeat_btn.clicked.connect(self._repeat_selected_purchase)
        actions.addWidget(repeat_btn)

        actions.addStretch(1)

        self.history_count_label = QLabel("Resminamalar: 0")
        self.history_count_label.setObjectName("mutedText")
        actions.addWidget(self.history_count_label)
        lay.addLayout(actions)

        return page

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence("Escape"), self, activated=self._hide_live_search_popup)

        f12 = QShortcut(QKeySequence("F12"), self)
        f12.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        f12.activated.connect(self._on_f12_pressed)

        del_sc = QShortcut(QKeySequence("Delete"), self.items_table)
        del_sc.setContext(Qt.ShortcutContext.WidgetShortcut)
        del_sc.activated.connect(self._remove_selected_invoice_row)

    def _on_f12_pressed(self) -> None:
        if self.pages_stack.currentIndex() == 0:
            self._confirm_purchase()

    # ── Section & Popup Navigation ────────────────────────────────────

    def _on_section_changed(self, idx: int) -> None:
        self._hide_live_search_popup()
        self.pages_stack.setCurrentIndex(idx)
        if idx == 0:
            self.search_input.setFocus()
        else:
            self._load_history_and_kpis()

    def _hide_live_search_popup(self) -> None:
        if self._live_search_timer is not None:
            self._live_search_timer.stop()
        if hasattr(self, "live_search_popup") and self.live_search_popup is not None:
            self.live_search_popup.hide()

    def _check_hide_live_search_popup(self) -> None:
        if not hasattr(self, "live_search_popup") or not self.live_search_popup.isVisible():
            return
        if self.search_input.hasFocus() or self.live_search_popup.is_interacting():
            return
        self._hide_live_search_popup()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.search_input:
            etype = event.type()
            if etype == QEvent.Type.FocusOut:
                QTimer.singleShot(140, self._check_hide_live_search_popup)
            elif etype == QEvent.Type.KeyPress:
                key = event.key()
                if key == Qt.Key.Key_Escape:
                    self._hide_live_search_popup()
                    self.search_input.clear()
                    self.search_input.clearFocus()
                    return True
                if self.live_search_popup.isVisible():
                    if key == Qt.Key.Key_Down:
                        self.live_search_popup.step_selection(1)
                        return True
                    if key == Qt.Key.Key_Up:
                        self.live_search_popup.step_selection(-1)
                        return True
                    if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                        cur = self.live_search_popup.currentItem()
                        if cur is not None:
                            self._on_live_search_item_clicked(cur)
                            return True
        return super().eventFilter(watched, event)

    # ── Data Loading & Refresh ────────────────────────────────────────

    def refresh_data(self) -> None:
        self._load_data()

    def _load_data(self) -> None:
        self._load_suppliers_and_cash()
        self._refresh_queue_pill()
        self._load_history_and_kpis()
        self._refresh_totals_and_payment()

    def _load_suppliers_and_cash(self) -> None:
        prev_sup = self.supplier_combo.currentText()
        with SessionLocal() as session:
            raw_sups = session.scalars(
                select(Purchase.supplier_name)
                .where(Purchase.supplier_name.is_not(None))
                .distinct()
                .order_by(Purchase.supplier_name)
            ).all()
            self.suppliers = [s.strip() for s in raw_sups if s and s.strip()]

            regs = session.scalars(select(CashRegister)).all()
            self._cash_balances = {"USD": Decimal("0.00"), "TMT": Decimal("0.00")}
            for reg in regs:
                cur = (reg.currency or "").upper()
                if cur in self._cash_balances:
                    self._cash_balances[cur] = _q2(Decimal(str(reg.balance or 0)))

        self.supplier_combo.blockSignals(True)
        self.supplier_combo.clear()
        self.supplier_combo.addItem("")
        for sup in self.suppliers:
            self.supplier_combo.addItem(sup)
        if prev_sup:
            self.supplier_combo.setCurrentText(prev_sup)
        self.supplier_combo.blockSignals(False)

    def _refresh_queue_pill(self) -> None:
        try:
            total_q = int(count_queue_items().get("total", 0))
        except SQLAlchemyError:
            total_q = 0
        if total_q > 0:
            self.queue_pill_btn.setText(f"Mobil skanerden {total_q} haryt garaşýar  →  Nobaty aç")
            self.queue_pill_btn.setVisible(True)
        else:
            self.queue_pill_btn.setVisible(False)

    def _load_history_and_kpis(self) -> None:
        with SessionLocal() as session:
            purchases = session.scalars(
                select(Purchase).order_by(Purchase.purchase_date.desc())
            ).all()
            monthly_exp = FinanceService.get_monthly_expenses_summary(session)
            pur_ids = [p.id for p in purchases]
            pur_items_summary: dict[int, str] = {}
            if pur_ids:
                pi_rows = session.execute(
                    select(PurchaseItem, Product, Category.name)
                    .join(Product, PurchaseItem.product_id == Product.id)
                    .outerjoin(Category, Product.category_id == Category.id)
                    .where(PurchaseItem.purchase_id.in_(pur_ids))
                    .order_by(PurchaseItem.id.asc())
                ).all()
                grouped_p: dict[int, list[str]] = {}
                for pi, prod, cat_name in pi_rows:
                    bm = " / ".join(
                        filter(None, [(prod.brand or "").strip(), (prod.model or "").strip()])
                    )
                    if not bm and getattr(prod, "is_phone_unit", False) and prod.specification:
                        bm = prod.specification.strip()
                    meta = " • ".join(x for x in (cat_name or "", bm) if x)
                    qty_txt = f" ×{pi.quantity}" if int(pi.quantity or 1) > 1 else ""
                    lbl = f"{prod.name} ({meta}){qty_txt}" if meta else f"{prod.name}{qty_txt}"
                    grouped_p.setdefault(pi.purchase_id, []).append(lbl)
                for pid_k, labels in grouped_p.items():
                    if len(labels) > 2:
                        pur_items_summary[pid_k] = f"{', '.join(labels[:2])} (+{len(labels) - 2})"
                    else:
                        pur_items_summary[pid_k] = ", ".join(labels)

            self.purchases = [
                {
                    "id": p.id,
                    "date": p.purchase_date,
                    "items_summary": pur_items_summary.get(p.id, "—"),
                    "supplier": (
                        PERSONAL_SOURCE_LABEL
                        if is_personal_source_purchase(p)
                        else (p.supplier_name or "").strip()
                    ),
                    "is_personal": is_personal_source_purchase(p),
                    "currency": p.currency,
                    "total": Decimal(str(p.total_amount)),
                    "note": p.note or "",
                    "status": p.status,
                }
                for p in purchases
            ]

        debt_usd = Decimal("0.00")
        debt_tmt = Decimal("0.00")
        paid_usd = Decimal("0.00")
        paid_tmt = Decimal("0.00")
        active_cnt = 0
        debt_docs = 0

        for purchase in self.purchases:
            purchase["balance"] = get_purchase_balance(purchase["id"])
            if purchase["status"] == "cancelled":
                purchase["paid"] = Decimal("0.00")
                continue
            active_cnt += 1
            if purchase["is_personal"]:
                purchase["paid"] = Decimal("0.00")
            else:
                purchase["paid"] = purchase["total"] - purchase["balance"]
                if purchase["currency"] == "USD":
                    paid_usd += purchase["paid"]
                    debt_usd += purchase["balance"]
                else:
                    paid_tmt += purchase["paid"]
                    debt_tmt += purchase["balance"]
                if purchase["balance"] > 0:
                    debt_docs += 1

        self.kpi_total.set_values(
            f"{active_cnt}",
            sub_text=f"Jemi resminama: {len(self.purchases)}",
        )
        self.kpi_paid.set_values(
            f"${money_str(paid_usd)}  |  {money_str(paid_tmt)} TMT",
            sub_text="Üpjün edijilere tölenen jemi",
        )
        has_debt = debt_usd > 0 or debt_tmt > 0
        self.kpi_debt.set_values(
            f"${money_str(debt_usd)}  |  {money_str(debt_tmt)} TMT",
            sub_text=(
                f"{debt_docs} sany bergili alyş"
                if has_debt
                else "Üpjün edijilere bergi ýok"
            ),
            value_color=theme.DANGER if has_debt else theme.MUTED,
        )
        self.expenses_value.setText(
            f"${money_str(monthly_exp['USD'])}  |  {money_str(monthly_exp['TMT'])} TMT"
        )
        self.expenses_sub.setText(
            f"Şu aýda {monthly_exp['count']} ýazgy • Çykdajy goşmak üçin basyň"
        )
        self._filter_history()

    # ── Live Search & Adding Items ────────────────────────────────────

    def _schedule_live_search(self, text: str) -> None:
        if len(text.strip()) < 2:
            self._hide_live_search_popup()
            return
        self._live_search_timer.start(160)

    def _resolve_cost_in_doc_currency(
        self,
        session,
        product_id: int,
        doc_currency: str,
        rate: Decimal,
    ) -> tuple[Decimal, Decimal, str]:
        """Возвращает (cost_in_doc_curr, raw_cost, raw_curr) по приоритету default_cost -> last PurchaseItem."""
        default_cost = SettingsService.get_product_default_cost(product_id, session=session)
        if default_cost is not None and default_cost[0] > 0:
            raw_c, raw_cur = default_cost[0], default_cost[1]
            return _convert_currency(raw_c, raw_cur, doc_currency, rate), raw_c, raw_cur

        row = session.execute(
            select(PurchaseItem.unit_cost, Purchase.currency)
            .join(Purchase, PurchaseItem.purchase_id == Purchase.id)
            .where(
                PurchaseItem.product_id == product_id,
                Purchase.status == "active",
            )
            .order_by(Purchase.purchase_date.desc(), PurchaseItem.id.desc())
        ).first()
        if row and row[0] is not None:
            raw_c = _q2(Decimal(str(row[0])))
            raw_cur = (row[1] or doc_currency).upper()
            return _convert_currency(raw_c, raw_cur, doc_currency, rate), raw_c, raw_cur

        return Decimal("0.00"), Decimal("0.00"), doc_currency

    def _run_live_search(self) -> None:
        if (
            not self.isVisible()
            or self.pages_stack.currentIndex() != 0
            or not self.search_input.hasFocus()
        ):
            self._hide_live_search_popup()
            return
        text = self.search_input.text().strip()
        if len(text) < 2:
            self._hide_live_search_popup()
            return

        doc_curr = self.doc_currency_combo.currentText()
        rate = Decimal(f"{self.doc_rate_spin.value():.4f}")

        self.live_search_popup.clear()
        with SessionLocal() as session:
            from app.services.search_engine import search_products

            search_res = search_products(
                session,
                text,
                in_stock_only=False,
                limit=28,
                enable_fuzzy=True,
                include_services=False,
            )
            for hit in search_res.hits:
                p = hit.product
                if getattr(p, "is_phone_unit", False):
                    continue
                cat_label = hit.category_name or "—"
                bm = " / ".join(filter(None, [p.brand, p.model])) or "—"
                sub_txt = f"{bm}  •  {p.specification}" if p.specification else bm
                cost_doc, _, _ = self._resolve_cost_in_doc_currency(session, p.id, doc_curr, rate)
                cost_str = f"Öz bahasy: {money_str(cost_doc)} {doc_curr}" if cost_doc > 0 else "Öz bahasy: —"
                qty = int(p.stock_quantity or 0)
                self.live_search_popup.add_result_card(
                    title=p.name,
                    category=cat_label,
                    subtitle=sub_txt,
                    cost_text=cost_str,
                    badge_text=f"Skladda: {qty}",
                    badge_tone="green" if qty > 0 else "orange",
                    icon_kind="product",
                    payload={"action": "add_product", "product_id": p.id},
                )

        # Always show 1-click create actions at the bottom of the popup!
        short_q = text if len(text) <= 36 else f"{text[:33]}..."
        self.live_search_popup.add_result_card(
            title=f"+ Täze ştuk haryt döret: «{short_q}»",
            category="Täze haryt",
            subtitle="Kataloga goşup göni şu alyş fakturasyna geçirer",
            cost_text="",
            badge_text="Täze ştuk",
            badge_tone="blue",
            icon_kind="product",
            payload={"action": "create_product", "query": text},
        )
        self.live_search_popup.add_result_card(
            title=f"+ Täze telefon (IMEI) goş: «{short_q}»",
            category="Telefon (IMEI)",
            subtitle="Model, ýat, reňk we IMEI girizip göni alyşa goşuň",
            cost_text="",
            badge_text="IMEI",
            badge_tone="blue",
            icon_kind="imei",
            payload={"action": "create_phone", "query": text},
        )

        self.live_search_popup.show_below(self.search_input, min_width=640, max_height=430)

    def _on_live_search_item_clicked(self, item: QListWidgetItem) -> None:
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        self._hide_live_search_popup()
        action = data.get("action")
        if action == "add_product" and data.get("product_id") is not None:
            self._append_product_by_id(int(data["product_id"]), focus_cell=True)
            self.search_input.clear()
        elif action == "create_product":
            self._open_quick_create_product(initial_query=str(data.get("query") or ""))
        elif action == "create_phone":
            self._open_quick_create_phone(initial_query=str(data.get("query") or ""))

    def _on_search_enter(self) -> None:
        self._hide_live_search_popup()
        raw = self.search_input.text().strip()
        if not raw:
            return
        code_en = _translate_ru_to_en(raw)

        # 1. Exact barcode/SKU match first (scanner speed!)
        matches = find_products_by_barcode(raw) or find_products_by_barcode(code_en)
        matches = [m for m in matches if not getattr(m, "is_phone_unit", False)]
        if len(matches) == 1:
            self._append_product_by_id(matches[0].id, focus_cell=False)
            self.search_input.clear()
            self.search_input.setFocus()
            return
        if len(matches) > 1:
            labels = [
                f"{p.name}"
                + (
                    f" — {' / '.join(filter(None, [p.brand, p.model, p.specification]))}"
                    if any((p.brand, p.model, p.specification))
                    else ""
                )
                for p in matches
            ]
            chosen, ok = QInputDialog.getItem(
                self,
                "Ştrihkod boýunça saýlaň",
                f"«{raw}» koduna {len(matches)} haryt gabat geldi:",
                labels,
                0,
                False,
            )
            if ok:
                self._append_product_by_id(matches[labels.index(chosen)].id, focus_cell=True)
                self.search_input.clear()
            return

        # 2. Smart search match
        with SessionLocal() as session:
            from app.services.search_engine import search_products

            res = search_products(
                session, raw, in_stock_only=False, limit=10, enable_fuzzy=True, include_services=False
            )
            hits = [h for h in res.hits if not getattr(h.product, "is_phone_unit", False)]
            if len(hits) == 1:
                self._append_product_by_id(hits[0].product.id, focus_cell=True)
                self.search_input.clear()
                return
            if len(hits) > 1:
                self._run_live_search()
                return

        # 3. Nothing found — offer immediate creation!
        if raw.isdigit() and 14 <= len(raw) <= 16:
            self._open_quick_create_phone(initial_query=raw)
        else:
            ans = QMessageBox.question(
                self,
                "Haryt tapylmady",
                f"«{raw}» boýunça katalogda haryt tapylmady.\n"
                "Täze ştuk haryt döredip göni alyşa goşmalymy?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.Yes,
            )
            if ans == QMessageBox.StandardButton.Yes:
                self._open_quick_create_product(initial_query=raw)

    def _open_quick_create_product(self, initial_query: str = "") -> None:
        from app.ui.product_dialog import ProductDialog

        q = (initial_query or self.search_input.text()).strip()
        is_barcode = bool(q) and q.isdigit() and len(q) >= 6
        dlg = ProductDialog(
            self,
            initial_barcode=q if is_barcode else "",
            initial_name="" if is_barcode else q,
        )
        if dlg.exec() and dlg.created_product_id is not None:
            self._append_product_by_id(dlg.created_product_id, focus_cell=True)
            self.search_input.clear()
            show_toast(self, "Täze haryt döredildi we alyşa goşuldy.", kind="success")

    def _collect_invoice_imeis(self) -> set[str]:
        out: set[str] = set()
        for it in self.invoice_items:
            for rec in it.get("imeis") or []:
                if rec.get("imei1"):
                    out.add(str(rec["imei1"]))
                if rec.get("imei2"):
                    out.add(str(rec["imei2"]))
        return out

    def _open_quick_create_phone(self, initial_query: str = "") -> None:
        q = (initial_query or self.search_input.text()).strip()
        dlg = QuickPhonePurchaseDialog(
            parent=self,
            currency=self.doc_currency_combo.currentText(),
            initial_query=q,
            existing_invoice_imeis=self._collect_invoice_imeis(),
        )
        if not dlg.exec() or not dlg.phone_data:
            return
        pd = dlg.phone_data
        cond_lbl = "Telefon Täze" if pd["condition"] == "new" else "Telefon B/U"
        self.invoice_items.append({
            "product_id": None,
            "pending_phone": pd,
            "name": pd["model_name"],
            "meta": " • ".join(x for x in (cond_lbl, pd.get("spec_summary") or "") if x),
            "stock_qty": 0,
            "prev_cost": Decimal("0.00"),
            "prev_cost_curr": self.doc_currency_combo.currentText(),
            "quantity": 1,
            "unit_cost": pd["unit_cost"],
            "imeis": [
                {
                    "imei1": pd["imei1"],
                    "imei2": pd.get("imei2"),
                    "serial_number": pd.get("serial_number"),
                    "condition": pd["condition"],
                }
            ],
        })
        self.search_input.clear()
        self._refresh_invoice_table()
        row = len(self.invoice_items) - 1
        if pd["unit_cost"] <= 0:
            self._focus_table_cell(row, self.COL_COST)
        else:
            self.items_table.selectRow(row)
            self.search_input.setFocus()

    def _append_product_by_id(
        self,
        product_id: int,
        quantity: int = 1,
        unit_cost_override: Decimal | None = None,
        focus_cell: bool = True,
    ) -> None:
        # If quantitative row already exists without IMEIs, increment qty
        if unit_cost_override is None:
            for idx, it in enumerate(self.invoice_items):
                if (
                    it.get("product_id") == product_id
                    and not it.get("pending_phone")
                    and not it.get("imeis")
                ):
                    it["quantity"] += quantity
                    self._refresh_invoice_table()
                    if focus_cell:
                        self._focus_table_cell(
                            idx,
                            self.COL_QTY if it["unit_cost"] > 0 else self.COL_COST,
                        )
                    return

        doc_curr = self.doc_currency_combo.currentText()
        rate = Decimal(f"{self.doc_rate_spin.value():.4f}")

        with SessionLocal() as session:
            prod = session.get(Product, product_id)
            if prod is None or not prod.is_active:
                return
            cat = session.get(Category, prod.category_id)
            cat_name = cat.name if cat else ""
            bm = " / ".join(filter(None, [(prod.brand or "").strip(), (prod.model or "").strip()]))
            if not bm and prod.specification:
                bm = prod.specification.strip()
            meta = " • ".join(x for x in (cat_name, bm) if x)
            cost_doc, raw_cost, raw_cur = self._resolve_cost_in_doc_currency(
                session, prod.id, doc_curr, rate
            )
            unit_cost = _q2(unit_cost_override) if unit_cost_override is not None else cost_doc
            stock_qty = max(0, int(prod.stock_quantity or 0))

        self.invoice_items.append({
            "product_id": prod.id,
            "pending_phone": None,
            "name": prod.name,
            "meta": meta,
            "stock_qty": stock_qty,
            "prev_cost": raw_cost,
            "prev_cost_curr": raw_cur,
            "quantity": max(1, int(quantity)),
            "unit_cost": unit_cost,
            "imeis": [],
        })
        self._refresh_invoice_table()
        row = len(self.invoice_items) - 1
        if focus_cell:
            self._focus_table_cell(row, self.COL_QTY if unit_cost > 0 else self.COL_COST)

    def _focus_table_cell(self, row: int, col: int) -> None:
        if 0 <= row < self.items_table.rowCount():
            self.items_table.setCurrentCell(row, col)
            item = self.items_table.item(row, col)
            if item is not None and (item.flags() & Qt.ItemFlag.ItemIsEditable):
                self.items_table.editItem(item)

    def _fill_low_stock_products(self) -> None:
        low_products = get_low_stock_products()
        if not low_products:
            show_toast(self, "Skladda iň az çäkden pes galyndyly haryt ýok.", kind="info")
            return
        added = 0
        for prod in low_products:
            if getattr(prod, "is_phone_unit", False):
                continue
            if any(it.get("product_id") == prod.id for it in self.invoice_items):
                continue
            needed_qty = max(1, (prod.min_stock_quantity - prod.stock_quantity) or 1)
            self._append_product_by_id(prod.id, quantity=needed_qty, focus_cell=False)
            added += 1
        if added > 0:
            show_toast(self, f"Sklady doldurmak üçin {added} sany setir goşuldy.", kind="success")
        else:
            show_toast(self, "Az galan harytlar eýýäm alyş tablisasynda bar.", kind="info")

    # ── Invoice Table Rendering & Inline Editing ──────────────────────

    def _weighted_avg_tooltip(self, item: dict) -> str:
        lines = [item["name"]]
        if item.get("meta"):
            lines.append(item["meta"])
        old_qty = int(item.get("stock_qty") or 0)
        if old_qty > 0 and not item.get("imeis") and not item.get("pending_phone"):
            doc_curr = self.doc_currency_combo.currentText()
            rate = Decimal(f"{self.doc_rate_spin.value():.4f}")
            prev_c = Decimal(str(item.get("prev_cost") or 0))
            prev_cur = str(item.get("prev_cost_curr") or doc_curr)
            if prev_c > 0:
                prev_in_doc = _convert_currency(prev_c, prev_cur, doc_curr, rate)
                new_qty = int(item["quantity"])
                new_cost = Decimal(str(item["unit_cost"]))
                weighted = _q2(
                    ((prev_in_doc * old_qty) + (new_cost * new_qty)) / Decimal(old_qty + new_qty)
                )
                lines.append(
                    f"Skladda bar: {old_qty} sany ({money_str(prev_in_doc)} {doc_curr})"
                )
                lines.append(
                    f"Täze ortaça öz bahasy: {money_str(weighted)} {doc_curr} ({old_qty + new_qty} sany)"
                )
        return "\n".join(lines)

    def _refresh_invoice_table(self) -> None:
        self._updating_table = True
        try:
            self.items_table.setRowCount(len(self.invoice_items))
            total_qty = 0
            for row, item in enumerate(self.invoice_items):
                qty = int(item["quantity"])
                cost = Decimal(str(item["unit_cost"]))
                line_total = _q2(cost * qty)
                total_qty += qty

                has_imeis = bool(item.get("imeis"))
                is_pending_phone = bool(item.get("pending_phone"))

                # Col 0: Name + meta
                display_name = (
                    f"{item['name']}  •  {item['meta']}"
                    if item.get("meta")
                    else item["name"]
                )
                c_name = QTableWidgetItem(display_name)
                c_name.setFlags(c_name.flags() & ~Qt.ItemFlag.ItemIsEditable)
                c_name.setToolTip(self._weighted_avg_tooltip(item))
                self.items_table.setItem(row, self.COL_NAME, c_name)

                # Col 1: IMEI
                imeis = item.get("imeis") or []
                if len(imeis) == 1:
                    imei_txt = str(imeis[0].get("imei1") or "1 IMEI")
                elif len(imeis) > 1:
                    imei_txt = f"{len(imeis)} IMEI"
                else:
                    imei_txt = "—"
                c_imei = QTableWidgetItem(imei_txt)
                c_imei.setFlags(c_imei.flags() & ~Qt.ItemFlag.ItemIsEditable)
                c_imei.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if has_imeis:
                    c_imei.setForeground(QColor(theme.BLUE))
                    f = c_imei.font()
                    f.setBold(True)
                    c_imei.setFont(f)
                else:
                    c_imei.setForeground(QColor(theme.MUTED))
                self.items_table.setItem(row, self.COL_IMEI, c_imei)

                # Col 2: Quantity (editable if not phone/IMEI-locked)
                c_qty = QTableWidgetItem("—" if (is_pending_phone or has_imeis) else str(qty))
                c_qty.setTextAlignment(NUM_ALIGN)
                if is_pending_phone or has_imeis:
                    c_qty.setFlags(c_qty.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    c_qty.setForeground(QColor(theme.MUTED))
                self.items_table.setItem(row, self.COL_QTY, c_qty)

                # Col 3: Unit cost (inline editable)
                c_cost = QTableWidgetItem(f"{cost:.2f}")
                c_cost.setTextAlignment(NUM_ALIGN)
                if cost <= 0:
                    c_cost.setForeground(QColor(theme.ACCENT))
                self.items_table.setItem(row, self.COL_COST, c_cost)

                # Col 4: Line total (read-only)
                c_tot = QTableWidgetItem(money_str(line_total))
                c_tot.setFlags(c_tot.flags() & ~Qt.ItemFlag.ItemIsEditable)
                c_tot.setTextAlignment(NUM_ALIGN)
                ft = c_tot.font()
                ft.setBold(True)
                c_tot.setFont(ft)
                self.items_table.setItem(row, self.COL_TOTAL, c_tot)

                # Col 5: Remove button
                del_btn = QPushButton("×")
                del_btn.setToolTip("Setiri pozmak")
                del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
                del_btn.setFixedSize(28, 28)
                del_btn.setStyleSheet(
                    f"QPushButton {{ background: transparent; color: {theme.MUTED}; "
                    "border: 1px solid transparent; border-radius: 6px; padding: 0px; "
                    "font-size: 13pt; font-weight: 700; }"
                    f"QPushButton:hover {{ background: #FEE2E2; color: {theme.DANGER}; border-color: #FECACA; }}"
                )
                del_btn.clicked.connect(lambda _=False, r=row: self._remove_invoice_row(r))
                wrap = QWidget()
                wrap.setStyleSheet("background: transparent;")
                wlay = QHBoxLayout(wrap)
                wlay.setContentsMargins(0, 0, 0, 0)
                wlay.setAlignment(Qt.AlignmentFlag.AlignCenter)
                wlay.addWidget(del_btn)
                self.items_table.setCellWidget(row, self.COL_DEL, wrap)

            self.invoice_meta_label.setText(
                f"Setirler: {len(self.invoice_items)}  •  Jemi sany: {total_qty}"
            )
        finally:
            self._updating_table = False

        self._refresh_totals_and_payment()

    def _on_invoice_item_changed(self, cell: QTableWidgetItem) -> None:
        if self._updating_table:
            return
        row = cell.row()
        col = cell.column()
        if not (0 <= row < len(self.invoice_items)):
            return
        item = self.invoice_items[row]
        raw_txt = (cell.text() or "").strip().replace(" ", "").replace(",", ".")

        if col == self.COL_QTY:
            try:
                val = int(Decimal(raw_txt))
                if val < 1:
                    raise ValueError
                if len(item.get("imeis") or []) > val:
                    val = len(item["imeis"])
                item["quantity"] = val
            except (InvalidOperation, ValueError):
                pass
            self._refresh_invoice_table()
        elif col == self.COL_COST:
            try:
                val_dec = _q2(Decimal(raw_txt))
                if val_dec < 0:
                    raise ValueError
                item["unit_cost"] = val_dec
            except (InvalidOperation, ValueError):
                pass
            self._refresh_invoice_table()

    def _on_invoice_cell_double_clicked(self, row: int, col: int) -> None:
        if col != self.COL_IMEI or not (0 <= row < len(self.invoice_items)):
            return
        item = self.invoice_items[row]
        if item.get("pending_phone"):
            pd = item["pending_phone"]
            QMessageBox.information(
                self,
                f"Telefon — {pd['model_name']}",
                f"Model: {pd['model_name']}\n"
                f"Aýratynlyk: {pd.get('spec_summary') or '—'}\n"
                f"IMEI 1: {pd['imei1']}\n"
                f"IMEI 2: {pd.get('imei2') or '—'}\n"
                f"Seriýa №: {pd.get('serial_number') or '—'}\n"
                f"Ýagdaýy: {'Täze' if pd['condition'] == 'new' else 'B/U'}",
            )
            return
        dlg = ImeiEntryDialog(
            product_name=item["name"],
            max_quantity=int(item["quantity"]),
            existing_imeis=item.get("imeis", []),
            parent=self,
        )
        if dlg.exec():
            item["imeis"] = dlg.imei_list
            self._refresh_invoice_table()

    def _remove_invoice_row(self, row: int) -> None:
        if 0 <= row < len(self.invoice_items):
            self.invoice_items.pop(row)
            self._refresh_invoice_table()

    def _remove_selected_invoice_row(self) -> None:
        row = self.items_table.currentRow()
        if row >= 0:
            self._remove_invoice_row(row)

    def _clear_invoice_prompt(self) -> None:
        if not self.invoice_items:
            return
        ans = QMessageBox.question(
            self,
            "Fakturany arassalamak",
            "Häzirki alyş tablisasyndaky ähli haryt setirlerini aýyrmalymy?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans == QMessageBox.StandardButton.Yes:
            self._reset_invoice_form()

    def _reset_invoice_form(self) -> None:
        self.invoice_items.clear()
        self.note_input.clear()
        self.advance_amount_spin.setValue(0.0)
        self.mixed_usd_spin.setValue(0.0)
        self.mixed_tmt_spin.setValue(0.0)
        self._refresh_invoice_table()
        self.search_input.setFocus()

    # ── Currency Conversion & 3-Mode Payment Panel ────────────────────

    def _invoice_total(self) -> Decimal:
        total = Decimal("0.00")
        for it in self.invoice_items:
            total += Decimal(str(it["unit_cost"])) * int(it["quantity"])
        return _q2(total)

    def _on_doc_currency_changed(self, new_curr: str) -> None:
        old_curr = self._prev_doc_currency
        if new_curr == old_curr:
            return
        rate = Decimal(f"{self.doc_rate_spin.value():.4f}")
        if rate > 0 and self.invoice_items:
            for it in self.invoice_items:
                cost = Decimal(str(it["unit_cost"]))
                if cost > 0:
                    it["unit_cost"] = _convert_currency(cost, old_curr, new_curr, rate)
        self._prev_doc_currency = new_curr
        # Keep cash source & advance currency synced nicely with document currency
        if self.cash_source_combo.currentData() in ("USD", "TMT"):
            idx = self.cash_source_combo.findData(new_curr)
            if idx >= 0:
                self.cash_source_combo.setCurrentIndex(idx)
        self.advance_currency_combo.setCurrentText(new_curr)
        self._refresh_invoice_table()

    def _set_payment_mode(self, mode: str) -> None:
        self._payment_mode = mode
        for key, btn in self._mode_buttons.items():
            active = key == mode
            btn.setChecked(active)
            if active:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {theme.NAVY}; color: {theme.WHITE}; "
                    f"border: 1px solid {theme.NAVY}; border-radius: 9px; "
                    "padding: 4px 8px; font-weight: 700; font-size: 8.7pt; }"
                )
            else:
                btn.setStyleSheet(
                    f"QPushButton {{ background: {theme.WHITE}; color: {theme.NAVY}; "
                    f"border: 1px solid {theme.BORDER}; border-radius: 9px; "
                    "padding: 4px 8px; font-weight: 600; font-size: 8.7pt; }"
                    f"QPushButton:hover {{ border-color: {theme.ACCENT}; color: {theme.ACCENT}; }}"
                )

        is_personal = mode == "personal"
        self.supplier_combo.setEnabled(not is_personal)
        if is_personal:
            self.supplier_label.setText("Üpjün ediji (şahsy çeşme — gerek däl)")
            if self.supplier_combo.lineEdit():
                self.supplier_combo.lineEdit().setPlaceholderText(
                    "Şahsy çeşme — üpjün ediji gerek däl"
                )
        else:
            self.supplier_label.setText("Üpjün ediji *")
            if self.supplier_combo.lineEdit():
                self.supplier_combo.lineEdit().setPlaceholderText(
                    "Üpjün edijini saýlaň ýa-da täze adyny ýazyň..."
                )

        self.personal_info_label.setVisible(mode == "personal")
        self.full_cash_widget.setVisible(mode == "full_cash")
        self.credit_widget.setVisible(mode == "credit")
        self._on_cash_source_changed()
        self._refresh_totals_and_payment()

    def _on_cash_source_changed(self) -> None:
        is_mixed = self.cash_source_combo.currentData() == "MIXED"
        self.mixed_widget.setVisible(is_mixed)
        self.cash_deduct_label.setVisible(not is_mixed)
        if is_mixed:
            self._prefill_mixed_from_total()
        self._refresh_totals_and_payment()

    def _prefill_mixed_from_total(self) -> None:
        total = self._invoice_total()
        doc_curr = self.doc_currency_combo.currentText()
        self._updating_mixed = True
        try:
            if doc_curr == "USD":
                self.mixed_usd_spin.setValue(float(total))
                self.mixed_tmt_spin.setValue(0.0)
            else:
                self.mixed_usd_spin.setValue(0.0)
                self.mixed_tmt_spin.setValue(float(total))
        finally:
            self._updating_mixed = False

    def _on_mixed_usd_changed(self, _val: float) -> None:
        if self._updating_mixed:
            return
        total = self._invoice_total()
        doc_curr = self.doc_currency_combo.currentText()
        rate = Decimal(f"{self.doc_rate_spin.value():.4f}")
        usd_val = _q2(Decimal(str(self.mixed_usd_spin.value())))
        usd_in_doc = _convert_currency(usd_val, "USD", doc_curr, rate)
        rem_in_doc = max(Decimal("0.00"), total - usd_in_doc)
        rem_tmt = _convert_currency(rem_in_doc, doc_curr, "TMT", rate)
        self._updating_mixed = True
        try:
            self.mixed_tmt_spin.setValue(float(rem_tmt))
        finally:
            self._updating_mixed = False
        self._refresh_totals_and_payment()

    def _on_mixed_tmt_changed(self, _val: float) -> None:
        if self._updating_mixed:
            return
        self._refresh_totals_and_payment()

    def _refresh_totals_and_payment(self) -> None:
        total = self._invoice_total()
        doc_curr = self.doc_currency_combo.currentText()
        other_curr = "TMT" if doc_curr == "USD" else "USD"
        rate = Decimal(f"{self.doc_rate_spin.value():.4f}")
        equiv = _convert_currency(total, doc_curr, other_curr, rate) if rate > 0 else Decimal("0.00")

        self.total_amount_label.setText(f"{money_str(total)} {doc_curr}")
        self.total_equiv_label.setText(f"≈ {money_str(equiv)} {other_curr}")

        bal_usd = self._cash_balances.get("USD", Decimal("0.00"))
        bal_tmt = self._cash_balances.get("TMT", Decimal("0.00"))
        bal_str = f"Kassa galyndysy: ${money_str(bal_usd)} USD  •  {money_str(bal_tmt)} TMT"
        self.cash_balance_label.setText(bal_str)
        self.credit_balance_hint.setText(bal_str)

        if self._payment_mode == "full_cash":
            src = self.cash_source_combo.currentData()
            if src in ("USD", "TMT"):
                pay_amt = _convert_currency(total, doc_curr, src, rate)
                avail = self._cash_balances.get(src, Decimal("0.00"))
                if pay_amt > avail:
                    self.cash_deduct_label.setText(
                        f"Kassadan alynjak: {money_str(pay_amt)} {src}  "
                        f"(ýetmeýär: elýeterli {money_str(avail)} {src})"
                    )
                    self.cash_deduct_label.setStyleSheet(
                        f"color: {theme.DANGER}; font-size: 8.8pt; font-weight: 700; background: transparent;"
                    )
                else:
                    self.cash_deduct_label.setText(
                        f"Kassadan doly tölenjek: {money_str(pay_amt)} {src}"
                    )
                    self.cash_deduct_label.setStyleSheet(
                        f"color: {theme.PROFIT_TEXT}; font-size: 9pt; font-weight: 700; background: transparent;"
                    )
            else:
                usd_v = _q2(Decimal(str(self.mixed_usd_spin.value())))
                tmt_v = _q2(Decimal(str(self.mixed_tmt_spin.value())))
                paid_doc = _convert_currency(usd_v, "USD", doc_curr, rate) + _convert_currency(
                    tmt_v, "TMT", doc_curr, rate
                )
                diff = _q2(total - paid_doc)
                if abs(diff) <= Decimal("0.02"):
                    self.mixed_status_label.setText("Doly gabat gelýär")
                    self.mixed_status_label.setStyleSheet(
                        f"color: {theme.PROFIT_TEXT}; font-size: 8.4pt; font-weight: 700; background: transparent;"
                    )
                elif diff > 0:
                    self.mixed_status_label.setText(
                        f"Ýetmeýän bölegi: {money_str(diff)} {doc_curr} (bergi bolar)"
                    )
                    self.mixed_status_label.setStyleSheet(
                        f"color: {theme.WARN_TEXT}; font-size: 8.4pt; font-weight: 600; background: transparent;"
                    )
                else:
                    self.mixed_status_label.setText(
                        f"Artyk girizildi: {money_str(abs(diff))} {doc_curr}"
                    )
                    self.mixed_status_label.setStyleSheet(
                        f"color: {theme.DANGER}; font-size: 8.4pt; font-weight: 700; background: transparent;"
                    )
        elif self._payment_mode == "credit":
            adv_amt = _q2(Decimal(str(self.advance_amount_spin.value())))
            adv_curr = self.advance_currency_combo.currentText()
            adv_in_doc = _convert_currency(adv_amt, adv_curr, doc_curr, rate) if adv_amt > 0 else Decimal("0.00")
            rem = _q2(total - adv_in_doc)
            if rem < 0:
                self.credit_debt_preview.setText(
                    f"Awans jemi mukdardan köp ({money_str(total)} {doc_curr})"
                )
                self.credit_debt_preview.setStyleSheet(
                    f"color: {theme.DANGER}; font-size: 8.8pt; font-weight: 700; background: transparent;"
                )
            else:
                self.credit_debt_preview.setText(
                    f"Üpjün edijä galjak bergi: {money_str(rem)} {doc_curr}"
                )
                self.credit_debt_preview.setStyleSheet(
                    f"color: {theme.ACCENT if rem > 0 else theme.PROFIT_TEXT}; "
                    "font-size: 9pt; font-weight: 700; background: transparent;"
                )

    # ── Purchase Confirmation ─────────────────────────────────────────

    def _confirm_purchase(self) -> None:
        if not self.invoice_items:
            QMessageBox.warning(self, "Haryt ýok", "Alyş üçin iň bolmanda bir haryt goşuň.")
            self.search_input.setFocus()
            return

        doc_curr = self.doc_currency_combo.currentText()
        rate = Decimal(f"{self.doc_rate_spin.value():.4f}")
        total = self._invoice_total()
        note = self.note_input.text().strip() or None

        supplier_name: str | None = None
        payments: list[dict] = []

        if self._payment_mode == "personal":
            supplier_name = None
            payments = []
        else:
            supplier_name = self.supplier_combo.currentText().strip() or None
            if not supplier_name:
                QMessageBox.warning(
                    self,
                    "Üpjün ediji görkezilmedik",
                    "Kassadan töleg ýa-da bergä alyş üçin üpjün edijiniň adyny görkeziň.",
                )
                self.supplier_combo.setFocus()
                return

            if self._payment_mode == "full_cash":
                if total > 0:
                    src = self.cash_source_combo.currentData()
                    if src in ("USD", "TMT"):
                        pay_amt = _convert_currency(total, doc_curr, src, rate)
                        if pay_amt > 0:
                            payments.append({
                                "currency": src,
                                "amount": pay_amt,
                                "exchange_rate": rate,
                            })
                    else:
                        usd_v = _q2(Decimal(str(self.mixed_usd_spin.value())))
                        tmt_v = _q2(Decimal(str(self.mixed_tmt_spin.value())))
                        if usd_v <= 0 and tmt_v <= 0:
                            QMessageBox.warning(
                                self,
                                "Töleg mukdary",
                                "Garyşyk töleg üçin USD ýa-da TMT mukdaryny giriziň.",
                            )
                            return
                        if usd_v > 0:
                            payments.append({
                                "currency": "USD",
                                "amount": usd_v,
                                "exchange_rate": rate,
                            })
                        if tmt_v > 0:
                            payments.append({
                                "currency": "TMT",
                                "amount": tmt_v,
                                "exchange_rate": rate,
                            })
            elif self._payment_mode == "credit":
                adv_amt = _q2(Decimal(str(self.advance_amount_spin.value())))
                if adv_amt > 0:
                    payments.append({
                        "currency": self.advance_currency_combo.currentText(),
                        "amount": adv_amt,
                        "exchange_rate": rate,
                    })

        # Create standalone phone products for any pending_phone rows right before create_purchase
        created_phone_pids: list[int] = []
        pending_phone_meta: list[tuple[int, dict]] = []
        payload_items: list[dict] = []

        try:
            with SessionLocal() as session, session.begin():
                cat_ids = None
                for it in self.invoice_items:
                    pd = it.get("pending_phone")
                    if pd is not None:
                        if cat_ids is None:
                            cat_ids = ensure_system_phone_categories(session)
                        cat_id = cat_ids["used"] if pd["condition"] == "used" else cat_ids["new"]
                        prod = Product(
                            category_id=cat_id,
                            sku=f"PHN-{uuid4().hex[:8].upper()}",
                            barcode=None,
                            name=pd["model_name"],
                            brand=None,
                            model=pd.get("memory"),
                            specification=pd.get("spec_summary"),
                            stock_quantity=0,
                            min_stock_quantity=0,
                            is_active=True,
                            is_phone_unit=True,
                        )
                        session.add(prod)
                        session.flush()
                        created_phone_pids.append(prod.id)
                        pending_phone_meta.append((prod.id, pd))
                        pid = prod.id
                    else:
                        pid = int(it["product_id"])

                    payload_items.append({
                        "product_id": pid,
                        "quantity": int(it["quantity"]),
                        "unit_cost": Decimal(str(it["unit_cost"])),
                        "imeis": list(it.get("imeis") or []),
                    })

            purchase_id = create_purchase(
                items=payload_items,
                currency=doc_curr,
                exchange_rate=rate,
                payments=payments,
                note=note,
                supplier_name=supplier_name,
            )

            # Attach extended phone metadata onto created StockItems
            if pending_phone_meta:
                with SessionLocal() as session, session.begin():
                    for pid, pd in pending_phone_meta:
                        st = session.scalar(
                            select(StockItem).where(
                                StockItem.product_id == pid,
                                StockItem.imei1 == pd["imei1"],
                            )
                        )
                        if st is not None:
                            st.memory = pd.get("memory")
                            st.color = pd.get("color")
                            st.battery_health = pd.get("battery_health")
                            st.cosmetic_condition = pd.get("cosmetic_condition")

            show_toast(
                self,
                f"Alyş №{purchase_id} üstünlikli ýatda saklandy.",
                kind="success",
            )
            self._reset_invoice_form()
            self._load_data()
        except (ValueError, TypeError, KeyError, SQLAlchemyError) as error:
            # Clean up any freshly created orphan phone products if create_purchase failed
            if created_phone_pids:
                try:
                    with SessionLocal() as session, session.begin():
                        for orphan_id in created_phone_pids:
                            orphan = session.get(Product, orphan_id)
                            if orphan is not None and orphan.stock_quantity == 0:
                                session.delete(orphan)
                except SQLAlchemyError:
                    pass
            if isinstance(error, SQLAlchemyError):
                QMessageBox.critical(
                    self, "Ýatda saklama ýalňyşlygy", f"Alyşy ýatda saklap bolmady:\n{error}"
                )
            else:
                QMessageBox.warning(self, "Maglumatlary barlaň", str(error))

    # ── History Tab Filtering & Actions ───────────────────────────────

    def _open_expense_dialog(self) -> None:
        from app.ui.finance_page import ExpenseDialog

        dlg = ExpenseDialog(self)
        if dlg.exec():
            self._load_data()

    def _filter_history(self, *_args) -> None:
        query = self.purchase_history_search.text().strip().lower()
        words = [w for w in query.split() if w]
        status_idx = self.history_status_bar.current_index()
        # 0=Ählisi, 1=Bergili, 2=Tölendi, 3=Şahsy çeşme, 4=Ýatyryldy

        filtered = []
        for p in self.purchases:
            cancelled = p["status"] == "cancelled"
            is_personal = bool(p.get("is_personal"))
            bal = p["balance"]

            if status_idx == 1 and (cancelled or is_personal or bal <= 0):
                continue
            if status_idx == 2 and (cancelled or is_personal or bal > 0):
                continue
            if status_idx == 3 and (cancelled or not is_personal):
                continue
            if status_idx == 4 and not cancelled:
                continue

            if words:
                hay = f"{p['id']} {p['items_summary']} {p['supplier']} {p['note']}".lower()
                if not all(w in hay for w in words):
                    continue
            filtered.append(p)

        self.history_count_label.setText(f"Resminamalar: {len(filtered)} / {len(self.purchases)}")
        self.table.setRowCount(len(filtered))

        for row, purchase in enumerate(filtered):
            balance = purchase["balance"]
            cancelled = purchase["status"] == "cancelled"

            if cancelled:
                status = "Ýatyryldy"
                status_color = "#858B94"
                paid_text = "—"
                balance_text = "—"
            elif purchase.get("is_personal"):
                status = PERSONAL_SOURCE_LABEL
                status_color = theme.BLUE
                paid_text = "—"
                balance_text = "0.00"
            else:
                status = "Tölendi" if balance == 0 else "Bergi bar"
                status_color = theme.GREEN if balance == 0 else theme.ACCENT
                paid_text = money_str(purchase["paid"])
                balance_text = money_str(balance)

            values = [
                str(purchase["id"]),
                purchase["date"].strftime("%d.%m.%Y %H:%M"),
                purchase["items_summary"],
                purchase["supplier"],
                purchase["currency"],
                money_str(purchase["total"]),
                paid_text,
                balance_text,
                status,
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                if column in (5, 6, 7):
                    cell.setTextAlignment(NUM_ALIGN)
                elif column in (0, 4):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if column == 2:
                    cell.setToolTip(purchase["items_summary"])
                if column == 8:
                    f = cell.font()
                    f.setBold(True)
                    cell.setFont(f)
                    cell.setForeground(QColor(status_color))
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if cancelled and column != 8:
                    cell.setForeground(QColor("#858B94"))
                self.table.setItem(row, column, cell)

            self.table.item(row, 0).setData(Qt.ItemDataRole.UserRole, purchase["id"])

    def _open_selected_button(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            show_toast(self, "Tablisadan alyş setirini saýlaň.", kind="info")
            return
        self._open_selected(row, 0)

    def _open_selected(self, row: int, _column: int) -> None:
        item = self.table.item(row, 0)
        if item is None:
            return
        purchase_id = item.data(Qt.ItemDataRole.UserRole)
        dialog = PurchaseDetailsDialog(purchase_id, self)
        dialog.exec()
        self._load_data()

    def _repeat_selected_purchase(self) -> None:
        row = self.table.currentRow()
        if row < 0 or self.table.item(row, 0) is None:
            show_toast(self, "Gaýtalamak isleýän alyşyňyzy tablisadan saýlaň.", kind="info")
            return
        purchase_id = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        with SessionLocal() as session:
            pur = session.get(Purchase, purchase_id)
            if pur is None:
                return
            p_items = session.execute(
                select(PurchaseItem, Product)
                .join(Product, PurchaseItem.product_id == Product.id)
                .where(PurchaseItem.purchase_id == pur.id, Product.is_active.is_(True))
            ).all()
            sup_name = (pur.supplier_name or "").strip()
            pur_curr = pur.currency if pur.currency in ("USD", "TMT") else "USD"
            pur_rate = float(pur.exchange_rate)
            item_specs = [
                (pi.product_id, pi.quantity, Decimal(str(pi.unit_cost)))
                for pi, prod in p_items
                if not getattr(prod, "is_phone_unit", False)
            ]

        self._reset_invoice_form()
        self._prev_doc_currency = pur_curr
        self.doc_currency_combo.blockSignals(True)
        self.doc_currency_combo.setCurrentText(pur_curr)
        self.doc_currency_combo.blockSignals(False)
        self.doc_rate_spin.setValue(pur_rate)

        if sup_name:
            self._set_payment_mode("full_cash")
            self.supplier_combo.setCurrentText(sup_name)
        else:
            self._set_payment_mode("personal")

        for pid, qty, ucost in item_specs:
            self._append_product_by_id(pid, quantity=qty, unit_cost_override=ucost, focus_cell=False)

        self.section_bar.set_current_index(0, emit=True)
        show_toast(self, f"Alyş №{purchase_id} täze alyşa göçürildi.", kind="success")
