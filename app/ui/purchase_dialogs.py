from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.database.engine import SessionLocal
from app.models.category import Category
from app.models.product import Product
from app.models.purchase import Purchase
from app.models.purchase_item import PurchaseItem
from app.models.purchase_payment import PurchasePayment
from app.models.purchase_refund import PurchaseRefund
from app.models.stock_item import StockItem
from app.services.cash_service import _convert_currency
from app.services.finance_service import FinanceService
from app.services.purchase_service import (
    PERSONAL_SOURCE_LABEL,
    add_purchase_payment,
    add_purchase_refund,
    cancel_purchase,
    get_purchase_balance,
    get_supplier_debt,
    is_personal_source_purchase,
)
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.widgets import (
    configure_dialog_buttons,
    configure_table,
    make_button,
    money_str,
    show_toast,
    style_combo,
)

CENT = Decimal("0.01")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(CENT, rounding=ROUND_HALF_UP)


def resolve_cross_currency_payment(
    parent: QWidget | None,
    currency: str,
    amount: Decimal,
    rate: Decimal,
    balances: dict[str, Decimal] | None = None,
) -> tuple[str, Decimal] | None:
    """Проверяет остаток в кассе; при нехватке предлагает оплату другой валютой (USD ⇄ TMT) с предупреждением."""
    src = (currency or "USD").strip().upper()
    amt = _q2(Decimal(str(amount)))
    if amt <= 0:
        return src, amt

    if balances is None:
        with SessionLocal() as session:
            raw = FinanceService.get_register_balances(session)
        balances = {
            "USD": _q2(Decimal(str(raw.get("usd_balance", "0.00")))),
            "TMT": _q2(Decimal(str(raw.get("tmt_balance", "0.00")))),
        }

    avail = _q2(balances.get(src, Decimal("0.00")))
    if amt <= avail:
        return src, amt

    alt = "TMT" if src == "USD" else "USD"
    alt_amt = _q2(_convert_currency(amt, src, alt, rate))
    alt_avail = _q2(balances.get(alt, Decimal("0.00")))

    if alt_amt > 0 and alt_avail >= alt_amt:
        choice = QMessageBox.warning(
            parent,
            f"{src} kassasynda pul ýetmeýär",
            f"{src} kassasynda pul ýeterlik däl "
            f"(gerek: {money_str(amt)} {src}, elýeterli: {money_str(avail)} {src}).\n\n"
            f"Onuň ýerine {alt} kassasyndan tölemelimi?\n"
            f"Bahasy ({alt}): {money_str(alt_amt)} {alt}\n"
            f"Kurs: 1 USD = {rate:.4f} TMT  •  {alt} kassasynda: {money_str(alt_avail)} {alt}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if choice == QMessageBox.StandardButton.Yes:
            return alt, alt_amt
        return None

    QMessageBox.warning(
        parent,
        "Kassada pul ýetmeýär",
        f"{src} kassasynda pul ýeterlik däl (gerek: {money_str(amt)} {src}, elýeterli: {money_str(avail)} {src}).\n"
        f"{alt} kassasynda hem ýeterlik däl (gerek: {money_str(alt_amt)} {alt}, elýeterli: {money_str(alt_avail)} {alt}).",
    )
    return None


def _luhn_valid(digits: str) -> bool:
    from app.services.mobile_protocol import validate_imei_luhn

    return validate_imei_luhn(digits)


def _translate_ru_to_en(text: str) -> str:
    from app.services.search_engine import _LAYOUT_MAP

    return text.translate(_LAYOUT_MAP)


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

        from app.ui.phone_form import PhoneFieldsForm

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

        self.form = PhoneFieldsForm(
            show_model=True,
            show_category_badge=False,
            show_currency_and_rate=False,
            fixed_currency=currency,
            show_source=False,
            show_notes=False,
            parent=self,
        )
        root.addWidget(self.form)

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
                self.form.imei1_input.setText(q)
                self.form.model_input.setFocus()
            else:
                self.form.model_input.setText(q)
                self.form.imei1_input.setFocus()
        else:
            self.form.model_input.setFocus()

    def _submit(self) -> None:
        vals = self.form.get_values()
        model_name = vals["model_name"]
        imei1 = vals["imei1"]
        imei2 = vals["imei2"]

        if not model_name:
            QMessageBox.warning(self, "Model görkezilmedik", "Telefon modeliniň adyny giriziň.")
            self.form.model_input.setFocus()
            return
        if not imei1:
            QMessageBox.warning(self, "IMEI görkezilmedik", "Hökmany IMEI 1 giriziň.")
            self.form.imei1_input.setFocus()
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
            "memory": vals["memory"],
            "color": vals["color"],
            "condition": vals["condition"],
            "battery_health": vals["battery_health"],
            "cosmetic_condition": vals["cosmetic_condition"],
            "imei1": imei1,
            "imei2": imei2,
            "serial_number": vals["serial_number"],
            "unit_cost": vals["unit_cost"],
            "spec_summary": vals["spec_summary"],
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
        amount = _q2(Decimal(str(self.payment_amount.value())))
        if amount <= 0:
            QMessageBox.warning(self, "Nädogry mukdar", "Töleg mukdary noldan uly bolmaly.")
            return
        rate = Decimal(f"{self.payment_rate.value():.4f}")
        resolved = resolve_cross_currency_payment(
            self, self.payment_currency.currentText(), amount, rate
        )
        if resolved is None:
            return
        pay_curr, pay_amt = resolved
        try:
            add_purchase_payment(
                purchase_id=self.purchase_id,
                currency=pay_curr,
                amount=pay_amt,
                exchange_rate=rate,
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


