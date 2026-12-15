from decimal import Decimal

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)
from sqlalchemy.exc import SQLAlchemyError

from app.database.engine import SessionLocal
from app.services.cash_service import _convert_currency
from app.services.finance_service import FinanceService
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.widgets import (
    configure_dialog_buttons,
    make_button,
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

    def __init__(self, reference_entry: dict | None = None, parent=None, on_zero_cash=None) -> None:
        super().__init__(parent)
        self.reference_entry = reference_entry
        self._on_zero_cash = on_zero_cash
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
        self.direction_combo.addItem("Walýuta çalyşygy (USD ⇄ TMT)", "exchange")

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

        self.exchange_preview_label = QLabel("")
        self.exchange_preview_label.setWordWrap(True)
        self.exchange_preview_label.hide()

        self._cash_balances: dict[str, Decimal] = {"USD": Decimal("0.00"), "TMT": Decimal("0.00")}
        try:
            with SessionLocal() as session:
                bal = FinanceService.get_register_balances(session)
                self._cash_balances = {
                    "USD": Decimal(str(bal.get("usd_balance", "0.00"))),
                    "TMT": Decimal(str(bal.get("tmt_balance", "0.00"))),
                }
        except SQLAlchemyError:
            pass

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

        self.currency_row_label = QLabel("Walýuta *")
        self.reason_row_label = QLabel("Sebäp *")
        form.addRow("Amal görnüşi *", self.direction_combo)
        form.addRow(self.currency_row_label, self.currency_combo)
        form.addRow("Jemi *", self.amount_spin)
        form.addRow("Kurs (1 USD = X TMT) *", self.rate_spin)
        form.addRow(self.reason_row_label, self.reason_input)
        root.addLayout(form)
        root.addWidget(self.exchange_preview_label)

        buttons = QHBoxLayout()
        if self._on_zero_cash is not None and reference_entry is None:
            zero_btn = make_button("Kassany nolla", "danger")
            zero_btn.setToolTip("Kassadaky ähli puly nollamak / almak")
            zero_btn.clicked.connect(self._trigger_zero_cash)
            buttons.addWidget(zero_btn)
        buttons.addStretch()
        cancel_btn = make_button("Ýatyr")
        cancel_btn.clicked.connect(self.reject)
        self.save_btn = make_button("Düzedişi geçir", "primary")
        self.save_btn.clicked.connect(self._save)
        buttons.addWidget(cancel_btn)
        buttons.addWidget(self.save_btn)
        root.addLayout(buttons)

        self.direction_combo.currentIndexChanged.connect(self._update_mode_ui)
        self.currency_combo.currentIndexChanged.connect(self._update_mode_ui)
        self.amount_spin.valueChanged.connect(self._update_mode_ui)
        self.rate_spin.valueChanged.connect(self._update_mode_ui)
        self._update_mode_ui()

        configure_dialog_buttons(self, self.save_btn, cancel_btn)
        self.amount_spin.setFocus()

    def _trigger_zero_cash(self) -> None:
        self.reject()
        if callable(self._on_zero_cash):
            self._on_zero_cash()

    def _update_mode_ui(self) -> None:
        is_exchange = self.direction_combo.currentData() == "exchange"
        self.currency_row_label.setText("Berilýän walýuta *" if is_exchange else "Walýuta *")
        self.reason_row_label.setText("Bellik" if is_exchange else "Sebäp *")
        self.reason_input.setPlaceholderText(
            "Bellik (hökmany däl)..." if is_exchange else "Düzedişiň hökmany sebäbini görkeziň..."
        )
        self.save_btn.setText("Walýuta çalyş" if is_exchange else "Düzedişi geçir")
        if not is_exchange:
            self.exchange_preview_label.hide()
            return

        src = self.currency_combo.currentText()
        dst = "TMT" if src == "USD" else "USD"
        amt = Decimal(f"{self.amount_spin.value():.2f}")
        rate = Decimal(f"{self.rate_spin.value():.4f}")
        conv = _convert_currency(amt, src, dst, rate) if amt > 0 and rate > 0 else Decimal("0.00")
        avail = self._cash_balances.get(src, Decimal("0.00"))
        if amt > avail:
            self.exchange_preview_label.setText(
                f"Kassadan alynar: {money_str(amt)} {src} → Kassa geçer: {money_str(conv)} {dst}\n"
                f"Duýduryş: {src} kassasynda ýetmeýär (elýeterli: {money_str(avail)} {src})"
            )
            self.exchange_preview_label.setStyleSheet(
                f"color: {theme.DANGER}; font-size: 9pt; font-weight: 700; "
                "background: #FEF2F2; border: 1px solid #FECACA; border-radius: 8px; padding: 8px 10px;"
            )
        else:
            self.exchange_preview_label.setText(
                f"Kassadan alynar: {money_str(amt)} {src} → Kassa geçer: {money_str(conv)} {dst}\n"
                f"Kassa galyndysy: {money_str(avail)} {src}"
            )
            self.exchange_preview_label.setStyleSheet(
                f"color: {theme.PROFIT_TEXT}; font-size: 9pt; font-weight: 700; "
                "background: #ECFDF3; border: 1px solid #ABEFC6; border-radius: 8px; padding: 8px 10px;"
            )
        self.exchange_preview_label.show()

    def _save(self) -> None:
        direction = self.direction_combo.currentData()
        cur = self.currency_combo.currentText()
        amt = Decimal(f"{self.amount_spin.value():.2f}")
        rate = Decimal(f"{self.rate_spin.value():.4f}")
        reason = self.reason_input.text().strip()

        if amt <= 0:
            QMessageBox.warning(self, "Ýalňyşlyk", "Mukdar noldan uly bolmaly.")
            return

        if direction == "exchange":
            dst = "TMT" if cur == "USD" else "USD"
            conv = _convert_currency(amt, cur, dst, rate)
            confirm = QMessageBox.question(
                self,
                "Walýuta çalyşygyny tassyklamak",
                f"{money_str(amt)} {cur} kassadan alnyp, {money_str(conv)} {dst} kassa geçirilermi?\n"
                f"Kurs: 1 USD = {rate:.4f} TMT",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if confirm != QMessageBox.StandardButton.Yes:
                return
            try:
                with SessionLocal() as session:
                    FinanceService.record_currency_exchange(
                        session=session,
                        from_currency=cur,
                        amount=amt,
                        exchange_rate=rate,
                        reason=reason,
                    )
                    session.commit()
                show_toast(
                    self.parentWidget() or self,
                    f"Walýuta çalyşygy geçirildi: {money_str(amt)} {cur} → {money_str(conv)} {dst}.",
                    kind="success",
                )
                self.accept()
            except (ValueError, TypeError, SQLAlchemyError) as e:
                QMessageBox.warning(self, "Ýalňyşlyk", str(e))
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


