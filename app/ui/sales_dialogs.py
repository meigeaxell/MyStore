from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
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
from app.models.sale import Sale
from app.models.sale_item import SaleItem
from app.models.sale_payment import SalePayment
from app.services.sales_service import SalesService, _convert_currency
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.receipt_printer import export_sale_receipt_pdf
from app.ui.widgets import (
    NUM_ALIGN,
    align_numeric_columns,
    configure_dialog_buttons,
    configure_table,
    make_button,
    make_icon_button,
    money_str,
    show_toast,
    style_combo,
)


class HeldCartsDialog(QDialog):
    """Окно просмотра и восстановления отложенных чеков (черновиков продаж)."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Garaşýan çekler")
        self.setMinimumSize(640, 400)
        self.setStyleSheet(theme.STYLE)
        self.carts = SettingsService.get_held_carts()
        self.selected_cart: dict | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)

        title = QLabel("Garaşýan çekler (garalamalar)")
        title.setObjectName("cardTitle")
        root.addWidget(title)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Wagt", "Müşderi / Bellik", "Setirler", "Jemi"])
        configure_table(self.table, stretch_col=1, row_height=42)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._restore_selected())
        root.addWidget(self.table, 1)

        footer = QHBoxLayout()
        del_btn = make_button("Garalamany poz", "danger")
        del_btn.clicked.connect(self._delete_selected)
        footer.addWidget(del_btn)
        footer.addStretch()

        close_btn = make_button("Ýap")
        close_btn.clicked.connect(self.reject)
        restore_btn = make_button("Çeki kassa gaýtar", "primary")
        restore_btn.clicked.connect(self._restore_selected)
        footer.addWidget(close_btn)
        footer.addWidget(restore_btn)
        root.addLayout(footer)

        configure_dialog_buttons(self, restore_btn, close_btn)
        self._refresh_table()

    def _refresh_table(self) -> None:
        self.table.setRowCount(len(self.carts))
        for r, c in enumerate(self.carts):
            items = c.get("items", [])
            total = sum(
                Decimal(str(i.get("quantity", 1))) * Decimal(str(i.get("unit_price", "0")))
                for i in items
            )
            cur = c.get("currency", "TMT")
            label = c.get("customer_name") or c.get("comment") or "Atsyz müşderi"
            vals = [
                c.get("created_at", "—"),
                label,
                f"{len(items)} setir",
                f"{money_str(total)} {cur}",
            ]
            for col, v in enumerate(vals):
                cell = QTableWidgetItem(v)
                if col in (0, 2, 3):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.table.setItem(r, col, cell)
        if self.carts:
            self.table.selectRow(0)

    def _restore_selected(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self.carts)):
            return
        self.selected_cart = self.carts.pop(row)
        SettingsService.save_held_carts(self.carts)
        self.accept()

    def _delete_selected(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self.carts)):
            return
        self.carts.pop(row)
        SettingsService.save_held_carts(self.carts)
        self._refresh_table()


class SaleDetailsDialog(QDialog):
    """Просмотр чека продажи, печать PDF, история платежей, долг клиента и отмена."""

    def __init__(self, sale_id: int, parent=None) -> None:
        super().__init__(parent)
        self.sale_id = sale_id

        self.setWindowTitle(f"Çek №{sale_id}")
        self.resize(860, 720)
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

        top_bar = QHBoxLayout()
        self.title_label = QLabel()
        self.title_label.setObjectName("pageTitle")
        top_bar.addWidget(self.title_label, 1)

        print_btn = make_icon_button("Çap et / PDF çek", "print", "primary")
        print_btn.clicked.connect(lambda: export_sale_receipt_pdf(self.sale_id, self))
        top_bar.addWidget(print_btn)
        root.addLayout(top_bar)

        self.info_label = QLabel()
        self.info_label.setObjectName("mutedText")
        self.info_label.setWordWrap(True)
        root.addWidget(self.info_label)

        self.status_label = QLabel()
        root.addWidget(self.status_label)

        self.debt_label = QLabel()
        root.addWidget(self.debt_label)

        self.cancel_info_label = QLabel()
        self.cancel_info_label.setObjectName("mutedText")
        self.cancel_info_label.setWordWrap(True)
        root.addWidget(self.cancel_info_label)

        items_title = QLabel("Çekiň setirleri")
        items_title.setObjectName("cardTitle")
        root.addWidget(items_title)

        self.items_table = QTableWidget(0, 9)
        self.items_table.setHorizontalHeaderLabels([
            "Haryt", "Kategoriýa", "Brend / Model", "IMEI", "Sany", "Baha", "Öz bahasy", "Jemi", "Peýda",
        ])
        configure_table(self.items_table, stretch_col=[0, 2], row_height=42)
        align_numeric_columns(self.items_table, (5, 6, 7, 8))
        self.items_table.setMinimumHeight(130)
        root.addWidget(self.items_table)

        payments_title = QLabel("Tölegler we hasaplaşyklar taryhy")
        payments_title.setObjectName("cardTitle")
        root.addWidget(payments_title)

        self.payments_table = QTableWidget(0, 5)
        self.payments_table.setHorizontalHeaderLabels([
            "Sene", "Görnüş", "Walýuta", "Jemi", "Kurs",
        ])
        configure_table(self.payments_table, stretch_col=1, row_height=40)
        self.payments_table.setMinimumHeight(110)
        root.addWidget(self.payments_table)

        self.pay_debt_section = QWidget()
        p_layout = QVBoxLayout(self.pay_debt_section)
        p_layout.setContentsMargins(0, 0, 0, 0)
        p_layout.setSpacing(8)

        p_title = QLabel("Müşderiniň bergisinden töleg kabul etmek")
        p_title.setObjectName("cardTitle")
        p_layout.addWidget(p_title)

        p_row = QHBoxLayout()
        self.pay_curr_combo = style_combo(QComboBox())
        self.pay_curr_combo.addItems(["TMT", "USD"])
        self.pay_amt_spin = QDoubleSpinBox()
        self.pay_amt_spin.setRange(0, 10000000)
        self.pay_amt_spin.setDecimals(2)
        self.pay_rate_spin = QDoubleSpinBox()
        self.pay_rate_spin.setRange(0.0001, 100000)
        self.pay_rate_spin.setDecimals(4)
        self.pay_rate_spin.setValue(19.5)

        add_pay_btn = make_button("Tölegi kabul et", "primary")
        add_pay_btn.clicked.connect(self._add_customer_payment)

        p_row.addWidget(QLabel("Walýuta:"))
        p_row.addWidget(self.pay_curr_combo)
        p_row.addWidget(QLabel("Jemi:"))
        p_row.addWidget(self.pay_amt_spin, 1)
        p_row.addWidget(QLabel("Kurs:"))
        p_row.addWidget(self.pay_rate_spin)
        p_row.addWidget(add_pay_btn)
        p_layout.addLayout(p_row)
        root.addWidget(self.pay_debt_section)

        self.settle_store_debt_section = QWidget()
        s_layout = QVBoxLayout(self.settle_store_debt_section)
        s_layout.setContentsMargins(0, 0, 0, 0)
        s_layout.setSpacing(8)

        s_title = QLabel("Dükanyň müşderä bergisini tölemek (ýatyrylan çek)")
        s_title.setObjectName("cardTitle")
        s_layout.addWidget(s_title)

        s_row = QHBoxLayout()
        self.settle_curr_combo = style_combo(QComboBox())
        self.settle_curr_combo.addItems(["TMT", "USD"])
        self.settle_amt_spin = QDoubleSpinBox()
        self.settle_amt_spin.setRange(0, 10000000)
        self.settle_amt_spin.setDecimals(2)
        self.settle_rate_spin = QDoubleSpinBox()
        self.settle_rate_spin.setRange(0.0001, 100000)
        self.settle_rate_spin.setDecimals(4)
        self.settle_rate_spin.setValue(19.5)

        settle_btn = make_button("Tölegi hasaba al", "primary")
        settle_btn.clicked.connect(self._settle_store_debt)

        s_row.addWidget(QLabel("Walýuta:"))
        s_row.addWidget(self.settle_curr_combo)
        s_row.addWidget(QLabel("Jemi:"))
        s_row.addWidget(self.settle_amt_spin, 1)
        s_row.addWidget(QLabel("Kurs:"))
        s_row.addWidget(self.settle_rate_spin)
        s_row.addWidget(settle_btn)
        s_layout.addLayout(s_row)
        root.addWidget(self.settle_store_debt_section)

        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        footer_bar = QWidget()
        footer_bar.setObjectName("dialogFooter")
        footer = QHBoxLayout(footer_bar)
        footer.setContentsMargins(24, 12, 24, 12)
        footer.addStretch()

        self.cancel_sale_btn = make_button("Çeki ýatyr", "danger")
        self.cancel_sale_btn.clicked.connect(self._cancel_sale)
        close_btn = make_button("Ýap")
        close_btn.clicked.connect(self.accept)

        footer.addWidget(self.cancel_sale_btn)
        footer.addWidget(close_btn)
        outer.addWidget(footer_bar)
        configure_dialog_buttons(self, add_pay_btn, close_btn)

    def _load_data(self) -> None:
        with SessionLocal() as session:
            sale = session.get(Sale, self.sale_id)
            if sale is None:
                QMessageBox.warning(self, "Tapylmady", "Çek tapylmady.")
                self.reject()
                return

            self.title_label.setText(f"Çek {sale.receipt_number}")
            customer_str = sale.customer_name or "Bölek müşderi"
            if sale.customer_phone:
                customer_str += f" ({sale.customer_phone})"

            simurg_str = ""
            if getattr(sale, "is_simurg", False):
                p_dt = getattr(sale, "simurg_payout_date", None)
                p_str = p_dt.strftime("%d.%m.%Y") if p_dt else "—"
                simurg_str = f"   |   Simurg (aljak güni: {p_str})"

            self.info_label.setText(
                f"Sene: {sale.sale_date:%d.%m.%Y %H:%M}   |   "
                f"Müşderi: {customer_str}   |   "
                f"Walýuta: {sale.currency} (Kurs: {sale.exchange_rate})   |   "
                f"Çekiň jemi: {money_str(sale.total_amount)} {sale.currency}{simurg_str}"
            )

            self.pay_rate_spin.setValue(float(Decimal(str(sale.exchange_rate or 19.5))))
            self.settle_rate_spin.setValue(float(Decimal(str(sale.exchange_rate or 19.5))))

            item_rows = session.execute(
                select(SaleItem, Product, Category.name)
                .join(Product, SaleItem.product_id == Product.id)
                .outerjoin(Category, Product.category_id == Category.id)
                .where(SaleItem.sale_id == sale.id)
            ).all()

            sale_rate = Decimal(str(sale.exchange_rate or 19.5))
            total_profit = Decimal("0.00")
            self.items_table.setRowCount(len(item_rows))
            for idx, (s_item, prod, cat_name) in enumerate(item_rows):
                line_sum = Decimal(str(s_item.unit_price)) * s_item.quantity - Decimal(str(s_item.discount))
                cost_cur = (s_item.cost_currency or sale.currency or "TMT").upper()
                line_cost_doc = _convert_currency(
                    Decimal(str(s_item.unit_cost or 0)),
                    cost_cur,
                    sale.currency,
                    sale_rate,
                ) * s_item.quantity
                line_profit = line_sum - line_cost_doc
                total_profit += line_profit
                cost_txt = f"{money_str(s_item.unit_cost)} {s_item.cost_currency}"
                p_sign = "+" if line_profit >= 0 else "−"
                profit_txt = f"{p_sign}{money_str(abs(line_profit))} {sale.currency}"
                bm = " / ".join(filter(None, [(prod.brand or "").strip(), (prod.model or "").strip()]))
                if not bm and getattr(prod, "is_phone_unit", False) and prod.specification:
                    bm = prod.specification.strip()
                vals = [
                    prod.name,
                    cat_name or "—",
                    bm or "—",
                    s_item.imei or "—",
                    str(s_item.quantity),
                    f"{money_str(s_item.unit_price)} {s_item.currency}",
                    cost_txt,
                    f"{money_str(line_sum)} {s_item.currency}",
                    profit_txt,
                ]
                for c, val in enumerate(vals):
                    cell = QTableWidgetItem(val)
                    if c in (5, 6, 7, 8):
                        cell.setTextAlignment(NUM_ALIGN)
                    elif c == 4:
                        cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    if c == 8:
                        cell.setForeground(QColor(theme.GREEN if line_profit >= 0 else theme.RED))
                    self.items_table.setItem(idx, c, cell)

            tp_sign = "+" if total_profit >= 0 else "−"
            self.info_label.setText(
                self.info_label.text()
                + f"   |   Peýda: {tp_sign}{money_str(abs(total_profit))} {sale.currency}"
            )

            payments = session.scalars(
                select(SalePayment)
                .where(SalePayment.sale_id == sale.id)
                .order_by(SalePayment.payment_date)
            ).all()
            self.payments_table.setRowCount(len(payments))
            type_labels = {
                "payment": "Müşderiniň tölegi",
                "reversal": "Ýatyrmada yzyna gaýtarma",
                "customer_debt_settlement": "Dükanyň bergisini ýapmak",
            }
            for idx, pay in enumerate(payments):
                p_date = pay.payment_date.strftime("%d.%m.%Y %H:%M") if pay.payment_date else "—"
                vals = [
                    p_date,
                    type_labels.get(pay.payment_type, pay.payment_type),
                    pay.currency,
                    money_str(pay.amount),
                    f"{Decimal(str(pay.exchange_rate)):,.4f}",
                ]
                for c, val in enumerate(vals):
                    cell = QTableWidgetItem(val)
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    self.payments_table.setItem(idx, c, cell)

            customer_debt = SalesService.get_customer_debt(session, sale)
            paid_amt = SalesService.get_sale_paid_amount(session, sale)

            if sale.status == "cancelled":
                self.status_label.setText("Status: Ýatyryldy (pul kassadan yzyna gaýtaryldy)")
                self.status_label.setStyleSheet(
                    "font-weight: 700; color: #737B86; background: #F0F1F3; padding: 8px 12px; border-radius: 8px;"
                )
                self.debt_label.setText("")
                self.debt_label.hide()
                c_date = sale.cancelled_at.strftime("%d.%m.%Y %H:%M") if sale.cancelled_at else "—"
                self.cancel_info_label.setText(
                    f"Ýatyrylan senesi: {c_date}   |   Sebäbi: {sale.cancellation_reason or '—'}"
                )
                self.pay_debt_section.hide()
                self.cancel_sale_btn.hide()
                self.settle_store_debt_section.hide()
            else:
                self.debt_label.show()
                self.status_label.setText(
                    "Status: Doly tölendi"
                    if customer_debt == Decimal("0.00")
                    else f"Status: Bölekleýin töleg / Bergä (tölendi: {money_str(paid_amt)} {sale.currency})"
                )
                self.status_label.setStyleSheet(
                    f"font-weight: 700; color: {theme.GREEN if customer_debt == 0 else theme.ACCENT}; "
                    "background: #EAF7EF; padding: 8px 12px; border-radius: 8px;"
                )
                self.debt_label.setText(
                    f"Müşderiniň galan bergisi: {money_str(customer_debt)} {sale.currency}"
                )
                self.debt_label.setStyleSheet(
                    f"font-size: 15pt; font-weight: 700; color: {theme.ACCENT if customer_debt > 0 else theme.GREEN};"
                )
                self.cancel_info_label.clear()
                self.pay_debt_section.setVisible(customer_debt > Decimal("0.00"))
                self.settle_store_debt_section.hide()
                self.cancel_sale_btn.show()

    def _add_customer_payment(self) -> None:
        amt = Decimal(f"{self.pay_amt_spin.value():.2f}")
        if amt <= 0:
            QMessageBox.warning(self, "Ýalňyşlyk", "Noldan uly töleg mukdaryny giriziň.")
            return
        try:
            with SessionLocal() as session:
                SalesService.add_sale_payment(
                    session=session,
                    sale_id=self.sale_id,
                    currency=self.pay_curr_combo.currentText(),
                    amount=amt,
                    exchange_rate=Decimal(f"{self.pay_rate_spin.value():.4f}"),
                )
                session.commit()
            self.pay_amt_spin.setValue(0)
            self._load_data()
            show_toast(self, "Töleg üstünlikli kabul edildi.", kind="success")
        except (ValueError, TypeError, SQLAlchemyError) as e:
            QMessageBox.warning(self, "Ýalňyşlyk", str(e))

    def _settle_store_debt(self) -> None:
        amt = Decimal(f"{self.settle_amt_spin.value():.2f}")
        if amt <= 0:
            QMessageBox.warning(self, "Ýalňyşlyk", "Noldan uly töleg mukdaryny giriziň.")
            return
        try:
            with SessionLocal() as session:
                SalesService.settle_store_debt_to_customer(
                    session=session,
                    sale_id=self.sale_id,
                    currency=self.settle_curr_combo.currentText(),
                    amount=amt,
                    exchange_rate=Decimal(f"{self.settle_rate_spin.value():.4f}"),
                )
                session.commit()
            self.settle_amt_spin.setValue(0)
            self._load_data()
            show_toast(self, "Müşderä bergi tölegi hasaba alyndy.", kind="success")
        except (ValueError, TypeError, SQLAlchemyError) as e:
            QMessageBox.warning(self, "Ýalňyşlyk", str(e))

    def _cancel_sale(self) -> None:
        reason, ok = QInputDialog.getText(self, "Çeki ýatyrmak", "Ýatyrmagyň sebäbini görkeziň:")
        if not ok or not reason.strip():
            return
        confirm = QMessageBox.question(
            self,
            "Ýatyrmagy tassyklamak",
            "Satyş çekini ýatyrmalymy?\n\n"
            "Harytlar sklada gaýdyp geler, tölenen pul bolsa kassadan yzyna gaýtarylar.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            with SessionLocal() as session:
                SalesService.cancel_sale(session, self.sale_id, reason)
                session.commit()
            self._load_data()
            show_toast(self, "Satyş ýatyryldy we pul kassadan yzyna gaýtaryldy.", kind="success")
        except (ValueError, TypeError, SQLAlchemyError) as e:
            QMessageBox.warning(self, "Duýduryş", str(e))


