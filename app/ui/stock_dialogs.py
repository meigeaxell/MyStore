from datetime import datetime
from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.database.engine import SessionLocal
from app.repositories.product_repository import (
    delete_stock_item,
    get_product_with_devices,
    list_distinct_phone_models,
    list_products_inventory,
    register_standalone_phone,
    register_stock_item,
    update_standalone_phone,
    update_stock_item,
)
from app.services.report_service import ReportService
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.icons import make_icon
from app.ui.product_dialog import ProductDialog
from app.ui.widgets import (
    Card,
    configure_dialog_buttons,
    configure_table,
    make_button,
    make_icon_button,
    money_str,
    show_toast,
    style_combo,
)

SOURCES = [
    ("Üpjün ediji / Alyş", "supplier"),
    ("Müşderiden satyn alma (B/U)", "direct_buyout"),
    ("Trade-In (Çalyşyk)", "trade_in"),
    ("Başlangyç galyndy girizmek", "initial_stock"),
]

SOURCE_LABELS = {code: label for label, code in SOURCES}

STOCK_ITEM_STATUSES = [
    ("Skladda bar (in_stock)", "in_stock"),
    ("Satyldy (sold)", "sold"),
    ("Hasapdan çykaryldy (written_off)", "written_off"),
]

ROLE_ITEM_TYPE = Qt.ItemDataRole.UserRole
ROLE_PRODUCT_ID = Qt.ItemDataRole.UserRole + 1
ROLE_PRODUCT_NAME = Qt.ItemDataRole.UserRole + 2
ROLE_IS_ACTIVE = Qt.ItemDataRole.UserRole + 3
ROLE_TOTAL_DEVICES = Qt.ItemDataRole.UserRole + 4
ROLE_IS_PHONE_UNIT = Qt.ItemDataRole.UserRole + 5
ROLE_PRIMARY_STOCK_ITEM_ID = Qt.ItemDataRole.UserRole + 6
ROLE_GROUP_KEY = Qt.ItemDataRole.UserRole + 7


from app.ui.phone_form import (
    PhoneFieldsForm,
    format_phone_spec,
)
from app.ui.phone_form import (
    apply_phone_category_badge as _apply_phone_category_badge,
)


class StandalonePhoneIntakeDialog(QDialog):
    """Özbaşdak IMEI telefon kabul ediş penjiresi (katalogdan saýlamazdan, hemişelik kategoriýa bilen)."""

    def __init__(self, default_condition: str = "new", parent=None) -> None:
        super().__init__(parent)
        self.default_condition = "used" if default_condition == "used" else "new"
        self.session_added_count = 0

        self.setWindowTitle("Telefony sklada kabul etmek (IMEI)")
        self.setMinimumSize(860, 720)
        self.setStyleSheet(theme.STYLE)

        self._build_ui()
        self._load_in_stock_phones()
        self.form.model_input.setFocus()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel("Telefony sklada goşmak (IMEI)")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        subtitle = QLabel(
            "Her telefon öz IMEI belgisi bilen aýratyn hasaba alynýar we awtomatiki hemişelik "
            "«Telefon Täze» ýa-da «Telefon B/U» kategoriýasyna düşýär."
        )
        subtitle.setObjectName("mutedText")
        subtitle.setWordWrap(True)
        root.addWidget(subtitle)

        card = Card(margins=(18, 16, 18, 16), spacing=10)
        self.form = PhoneFieldsForm(
            show_model=True,
            show_category_badge=True,
            show_currency_and_rate=True,
            show_source=True,
            show_notes=True,
            default_condition=self.default_condition,
            parent=self,
        )
        card.body.addWidget(self.form)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        clear_btn = make_icon_button("Arassala", "refresh")
        clear_btn.setToolTip("Ähli öýjükleri arassalamak")
        clear_btn.clicked.connect(self._clear_all)
        btn_row.addWidget(clear_btn)
        btn_row.addStretch()

        self.add_phone_btn = make_icon_button("Telefony sklada goş", "plus", "primary")
        self.add_phone_btn.clicked.connect(self._add_phone)
        btn_row.addWidget(self.add_phone_btn)
        card.body.addLayout(btn_row)

        root.addWidget(card)

        list_header = QHBoxLayout()
        self.list_title = QLabel("Skladdaky özbaşdak telefonlar (IMEI)")
        self.list_title.setObjectName("cardTitle")
        list_header.addWidget(self.list_title, 1)
        self.session_badge = QLabel("Şu sessiýada goşulan: 0")
        self.session_badge.setObjectName("mutedText")
        list_header.addWidget(self.session_badge)
        root.addLayout(list_header)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels([
            "ID",
            "Model",
            "Ýat / Reňk",
            "IMEI 1",
            "Ýagdaýy",
            "Öz bahasy",
            "Kategoriýa",
        ])
        configure_table(self.table, stretch_col=[1, 2], row_height=40)
        self.table.setMinimumHeight(165)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._edit_selected())
        root.addWidget(self.table, 1)

        footer = QHBoxLayout()
        edit_btn = make_icon_button("Saýlanan telefony üýtget", "edit")
        edit_btn.clicked.connect(self._edit_selected)
        footer.addWidget(edit_btn)
        footer.addStretch()

        close_btn = make_button("Ýap")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        configure_dialog_buttons(self, self.add_phone_btn, close_btn)

    def _clear_all(self) -> None:
        self.form.clear_fields(keep_model=False)
        self.form.condition_combo.setCurrentIndex(0)
        self.form.currency_combo.setCurrentText("USD")
        self.form.rate_spin.setValue(float(SettingsService.get_default_exchange_rate()))
        self.form.source_combo.setCurrentIndex(0)
        self.form.sync_condition_ui()
        self.form.model_input.setFocus()

    def _add_phone(self) -> None:
        vals = self.form.get_values()
        try:
            register_standalone_phone(
                model_name=vals["model_name"],
                imei1=vals["imei1"],
                memory=vals["memory"],
                color=vals["color"],
                imei2=vals["imei2"],
                serial_number=vals["serial_number"],
                condition=vals["condition"],
                battery_health=vals["battery_health"],
                cosmetic_condition=vals["cosmetic_condition"],
                unit_cost=vals["unit_cost"],
                cost_currency=vals["currency"],
                cost_exchange_rate=vals["exchange_rate"],
                acquisition_source=vals["acquisition_source"],
                notes=vals["notes"],
            )
            self.session_added_count += 1
            self.session_badge.setText(f"Şu sessiýada goşulan: {self.session_added_count}")
            # Clear ONLY IMEI 1 / IMEI 2 / S/N for fast consecutive phone entry
            self.form.imei1_input.clear()
            self.form.imei2_input.clear()
            self.form.sn_input.clear()
            self.form.refresh_model_completer()
            self._load_in_stock_phones()
            self.form.imei1_input.setFocus()
            show_toast(self, "Telefon sklada üstünlikli goşuldy.", kind="success")
        except ValueError as err:
            QMessageBox.warning(self, "Maglumatlary barlaň", str(err))
        except (IntegrityError, SQLAlchemyError) as err:
            QMessageBox.critical(self, "Ýalňyşlyk", f"Telefony ýatda saklap bolmady:\n{err}")

    def _load_in_stock_phones(self) -> None:
        from app.models.category import Category
        from app.models.product import Product
        from app.models.stock_item import StockItem

        with SessionLocal() as session:
            rows = session.execute(
                select(StockItem, Product, Category.name)
                .join(Product, StockItem.product_id == Product.id)
                .outerjoin(Category, Product.category_id == Category.id)
                .where(
                    Product.is_active.is_(True),
                    Product.is_phone_unit.is_(True),
                    StockItem.status == "in_stock",
                )
                .order_by(StockItem.id.desc())
                .limit(100)
            ).all()

        self.table.setRowCount(len(rows))
        for r, (st, prod, cat_name) in enumerate(rows):
            spec_text = (
                format_phone_spec(
                    st.memory,
                    st.color,
                    st.battery_health if st.condition != "new" else None,
                )
                or "—"
            )
            cond_text = "Täze" if st.condition == "new" else "B/U"
            cost_text = (
                f"{money_str(st.unit_cost)} {st.cost_currency or ''}".strip()
                if st.unit_cost is not None and Decimal(str(st.unit_cost)) > 0
                else "—"
            )
            vals = [
                str(st.id),
                prod.name,
                spec_text,
                st.imei1,
                cond_text,
                cost_text,
                cat_name or ("Telefon Täze" if st.condition == "new" else "Telefon B/U"),
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c in (0, 3, 4, 5, 6):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 4:
                    cell.setForeground(
                        QColor(theme.BLUE if st.condition == "new" else theme.ACCENT)
                    )
                self.table.setItem(r, c, cell)

    def _edit_selected(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            show_toast(self, "Üýtgetmek üçin tablisadan telefon saýlaň.", kind="info")
            return
        id_cell = self.table.item(row, 0)
        if not id_cell:
            return
        dlg = EditStockItemDialog(int(id_cell.text()), self)
        if dlg.exec():
            self._refresh_model_completer()
            self._load_in_stock_phones()


class EditStockItemDialog(QDialog):
    """Полное редактирование отдельного устройства (StockItem) по IMEI."""

    def __init__(self, stock_item_id: int, parent=None) -> None:
        super().__init__(parent)
        self.stock_item_id = stock_item_id
        self.is_phone_unit = False
        self._product_name = ""
        self._imei1_loaded = ""
        self.setWindowTitle(f"Enjamy üýtgetmek (ID #{stock_item_id})")
        self.setMinimumWidth(560)
        self.setStyleSheet(theme.STYLE)

        self._build_ui()
        self._load_data()
        if self.is_phone_unit:
            self.model_name_input.setFocus()
        else:
            self.imei1_input.setFocus()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        self.title_label = QLabel(f"Enjamyň (ID #{self.stock_item_id}) maglumatlaryny üýtgetmek")
        self.title_label.setObjectName("pageTitle")
        root.addWidget(self.title_label)

        # Legacy product selector (hidden for standalone phones)
        self.legacy_product_box = QWidget()
        legacy_form = QFormLayout(self.legacy_product_box)
        legacy_form.setContentsMargins(0, 0, 0, 0)
        legacy_form.setSpacing(10)
        self.product_combo = style_combo(QComboBox())
        legacy_form.addRow("Model / Haryt *:", self.product_combo)
        root.addWidget(self.legacy_product_box)

        # Standalone phone direct fields (shown only for standalone phones)
        self.phone_identity_box = QWidget()
        phone_form = QFormLayout(self.phone_identity_box)
        phone_form.setContentsMargins(0, 0, 0, 0)
        phone_form.setSpacing(10)

        self.model_name_input = QLineEdit()
        self.model_name_input.setPlaceholderText("Mysal: iPhone 15 Pro Max, Samsung S24 Ultra...")
        phone_form.addRow("Model ady *:", self.model_name_input)

        mem_col_box = QWidget()
        mem_col_box.setMinimumHeight(40)
        mem_col_row = QHBoxLayout(mem_col_box)
        mem_col_row.setContentsMargins(0, 1, 0, 1)
        mem_col_row.setSpacing(8)
        self.memory_input = QLineEdit()
        self.memory_input.setPlaceholderText("128GB, 256GB, 512GB...")
        self.color_input = QLineEdit()
        self.color_input.setPlaceholderText("Black, Natural Titanium...")
        mem_col_row.addWidget(QLabel("Ýat:"))
        mem_col_row.addWidget(self.memory_input, 1)
        mem_col_row.addWidget(QLabel("Reňk:"))
        mem_col_row.addWidget(self.color_input, 1)
        phone_form.addRow("Ýat / Reňk:", mem_col_box)
        root.addWidget(self.phone_identity_box)

        form = QFormLayout()
        form.setSpacing(10)

        self.imei1_input = QLineEdit()
        self.imei1_input.setPlaceholderText("IMEI 1 *")
        form.addRow("IMEI 1 *:", self.imei1_input)

        self.imei2_input = QLineEdit()
        self.imei2_input.setPlaceholderText("IMEI 2 (hökmany däl)")
        form.addRow("IMEI 2:", self.imei2_input)

        self.sn_input = QLineEdit()
        self.sn_input.setPlaceholderText("Seriýa belgisi S/N (hökmany däl)")
        form.addRow("Seriýa belgisi (S/N):", self.sn_input)

        cond_box = QWidget()
        cond_box.setMinimumHeight(40)
        cond_row = QHBoxLayout(cond_box)
        cond_row.setContentsMargins(0, 1, 0, 1)
        cond_row.setSpacing(10)
        self.condition_combo = style_combo(QComboBox())
        self.condition_combo.addItem("Täze", "new")
        self.condition_combo.addItem("B/U (Ulanylan)", "used")
        self.condition_combo.currentIndexChanged.connect(self._sync_condition_ui)
        self.category_badge = QLabel()
        cond_row.addWidget(self.condition_combo)
        cond_row.addWidget(self.category_badge)
        cond_row.addStretch()
        form.addRow("Ýagdaýy:", cond_box)

        root.addLayout(form)

        # Conditional B/U fields (shown only for standalone phones when B/U is selected)
        self.used_fields_box = QWidget()
        used_form = QFormLayout(self.used_fields_box)
        used_form.setContentsMargins(0, 0, 0, 0)
        used_form.setSpacing(10)
        self.battery_input = QLineEdit()
        self.battery_input.setPlaceholderText("88%, 92%...")
        used_form.addRow("Batareýa %:", self.battery_input)
        self.cosmetic_input = QLineEdit()
        self.cosmetic_input.setPlaceholderText("Arassa, korpusda çyzyk ýok, komplekt...")
        used_form.addRow("Umumy ýagdaýy:", self.cosmetic_input)
        root.addWidget(self.used_fields_box)

        form2 = QFormLayout()
        form2.setSpacing(10)

        self.status_combo = style_combo(QComboBox())
        for label, code in STOCK_ITEM_STATUSES:
            self.status_combo.addItem(label, code)
        form2.addRow("Status:", self.status_combo)

        self.source_combo = style_combo(QComboBox())
        self.source_combo.addItem("— Görkezilmedik —", "")
        for label, code in SOURCES:
            self.source_combo.addItem(label, code)
        form2.addRow("Çeşme:", self.source_combo)

        cost_box = QWidget()
        cost_box.setMinimumHeight(40)
        cost_row = QHBoxLayout(cost_box)
        cost_row.setContentsMargins(0, 1, 0, 1)
        self.cost_spin = QDoubleSpinBox()
        self.cost_spin.setRange(0, 10000000)
        self.cost_spin.setDecimals(2)
        self.cost_curr_combo = style_combo(QComboBox())
        self.cost_curr_combo.addItems(["USD", "TMT"])
        self.rate_spin = QDoubleSpinBox()
        self.rate_spin.setRange(0.0001, 100000)
        self.rate_spin.setDecimals(4)
        self.rate_spin.setValue(float(SettingsService.get_default_exchange_rate()))
        cost_row.addWidget(self.cost_spin, 1)
        cost_row.addWidget(self.cost_curr_combo)
        cost_row.addWidget(QLabel("Kurs:"))
        cost_row.addWidget(self.rate_spin)
        form2.addRow("Öz bahasy:", cost_box)

        self.notes_input = QLineEdit()
        self.notes_input.setPlaceholderText("Goşmaça bellik...")
        form2.addRow("Bellik:", self.notes_input)

        root.addLayout(form2)

        footer = QHBoxLayout()
        self.delete_btn = make_icon_button("Poz", "trash", "danger")
        self.delete_btn.clicked.connect(self._delete_item)
        self.delete_btn.hide()
        footer.addWidget(self.delete_btn)

        self.history_btn = make_icon_button("IMEI taryhy", "history")
        self.history_btn.clicked.connect(self._open_imei_history)
        self.history_btn.hide()
        footer.addWidget(self.history_btn)

        footer.addStretch()
        cancel_btn = make_button("Ýatyr")
        cancel_btn.clicked.connect(self.reject)
        save_btn = make_button("Üýtgeşmeleri ýatda sakla", "primary")
        save_btn.clicked.connect(self._save)
        footer.addWidget(cancel_btn)
        footer.addWidget(save_btn)
        root.addLayout(footer)

        configure_dialog_buttons(self, save_btn, cancel_btn)

    def _sync_condition_ui(self) -> None:
        if not self.is_phone_unit:
            self.category_badge.hide()
            self.used_fields_box.hide()
            return
        is_used = self.condition_combo.currentData() == "used"
        self.category_badge.show()
        _apply_phone_category_badge(self.category_badge, is_used)
        self.used_fields_box.setVisible(is_used)

    def _load_data(self) -> None:
        from app.models.product import Product
        from app.models.stock_item import StockItem

        with SessionLocal() as session:
            st = session.get(StockItem, self.stock_item_id)
            if st is None:
                QMessageBox.warning(self, "Tapylmady", "Enjam bazada tapylmady.")
                self.reject()
                return
            prod = session.get(Product, st.product_id)
            self.is_phone_unit = bool(prod is not None and getattr(prod, "is_phone_unit", False))
            self._product_name = prod.name if prod is not None else ""
            self._imei1_loaded = st.imei1 or ""

            if self.is_phone_unit:
                self.setWindowTitle(f"Telefony üýtgetmek — {self._product_name}")
                self.title_label.setText(f"Telefony üýtgetmek — {self._product_name}")
                self.legacy_product_box.hide()
                self.phone_identity_box.show()
                self.delete_btn.show()
                self.history_btn.show()

                try:
                    models = list_distinct_phone_models()
                except SQLAlchemyError:
                    models = []
                completer = QCompleter(models, self)
                completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
                completer.setFilterMode(Qt.MatchFlag.MatchContains)
                self.model_name_input.setCompleter(completer)

                self.model_name_input.setText(prod.name if prod is not None else "")
                self.memory_input.setText(st.memory or "")
                self.color_input.setText(st.color or "")
                self.battery_input.setText(st.battery_health or "")
                self.cosmetic_input.setText(st.cosmetic_condition or "")
            else:
                self.legacy_product_box.show()
                self.phone_identity_box.hide()
                self.used_fields_box.hide()
                self.category_badge.hide()

                products, _cats = list_products_inventory(include_archived=True)
                self.product_combo.clear()
                for p in products:
                    if p.get("is_phone_unit") and p["id"] != st.product_id:
                        continue
                    suffix = " [ARHIW]" if not p.get("is_active", True) else ""
                    cat_part = f" ({p['category']})" if p.get("category") else ""
                    self.product_combo.addItem(f"{p['name']}{cat_part}{suffix}", p["id"])
                idx = self.product_combo.findData(st.product_id)
                if idx >= 0:
                    self.product_combo.setCurrentIndex(idx)

            self.imei1_input.setText(st.imei1 or "")
            self.imei2_input.setText(st.imei2 or "")
            self.sn_input.setText(st.serial_number or "")
            c_idx = self.condition_combo.findData("used" if st.condition != "new" else "new")
            if c_idx >= 0:
                self.condition_combo.setCurrentIndex(c_idx)
            s_idx = self.status_combo.findData(st.status)
            if s_idx >= 0:
                self.status_combo.setCurrentIndex(s_idx)
            src_idx = self.source_combo.findData(st.acquisition_source or "")
            if src_idx >= 0:
                self.source_combo.setCurrentIndex(src_idx)
            if st.unit_cost is not None:
                self.cost_spin.setValue(float(st.unit_cost))
            if st.cost_currency in ("USD", "TMT"):
                self.cost_curr_combo.setCurrentText(st.cost_currency)
            if st.cost_exchange_rate is not None and float(st.cost_exchange_rate) > 0:
                self.rate_spin.setValue(float(st.cost_exchange_rate))
            self.notes_input.setText(st.notes or "")

        self._sync_condition_ui()

    def _delete_item(self) -> None:
        ans = QMessageBox.question(
            self,
            "Telefony pozmak",
            f"«{self._product_name}» (IMEI: {self._imei1_loaded}) telefonyny skladyň sanawyndan pozmalymy?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            delete_stock_item(self.stock_item_id)
            show_toast(self.parentWidget() or self, "Telefon üstünlikli pozuldy.", kind="success")
            self.accept()
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Pozup bolmady", str(err))

    def _open_imei_history(self) -> None:
        from app.ui.reports_page import ImeiHistoryDialog

        dlg = ImeiHistoryDialog(
            self.stock_item_id,
            self.imei1_input.text().strip() or self._imei1_loaded,
            self.model_name_input.text().strip() or self._product_name,
            self,
        )
        dlg.exec()

    def _save(self) -> None:
        try:
            if self.is_phone_unit:
                cond = self.condition_combo.currentData() or "new"
                is_used = cond == "used"
                update_standalone_phone(
                    stock_item_id=self.stock_item_id,
                    model_name=self.model_name_input.text(),
                    imei1=self.imei1_input.text(),
                    memory=self.memory_input.text(),
                    color=self.color_input.text(),
                    imei2=self.imei2_input.text(),
                    serial_number=self.sn_input.text(),
                    condition=cond,
                    status=self.status_combo.currentData(),
                    battery_health=self.battery_input.text() if is_used else None,
                    cosmetic_condition=self.cosmetic_input.text() if is_used else None,
                    unit_cost=Decimal(f"{self.cost_spin.value():.2f}"),
                    cost_currency=self.cost_curr_combo.currentText(),
                    cost_exchange_rate=Decimal(f"{self.rate_spin.value():.4f}"),
                    acquisition_source=self.source_combo.currentData() or None,
                    notes=self.notes_input.text(),
                )
            else:
                pid = self.product_combo.currentData()
                if pid is None:
                    QMessageBox.warning(self, "Ýalňyşlyk", "Haryt modelini saýlaň.")
                    return
                update_stock_item(
                    stock_item_id=self.stock_item_id,
                    product_id=int(pid),
                    imei1=self.imei1_input.text(),
                    imei2=self.imei2_input.text(),
                    serial_number=self.sn_input.text(),
                    condition=self.condition_combo.currentData(),
                    status=self.status_combo.currentData(),
                    unit_cost=Decimal(f"{self.cost_spin.value():.2f}"),
                    cost_currency=self.cost_curr_combo.currentText(),
                    cost_exchange_rate=Decimal(f"{self.rate_spin.value():.4f}"),
                    acquisition_source=self.source_combo.currentData() or None,
                    notes=self.notes_input.text(),
                )
            show_toast(
                self.parentWidget() or self,
                "Enjamyň maglumatlary üstünlikli täzelendi.",
                kind="success",
            )
            self.accept()
        except ValueError as err:
            QMessageBox.warning(self, "Maglumatlary barlaň", str(err))
        except (IntegrityError, SQLAlchemyError) as err:
            QMessageBox.critical(self, "Ýalňyşlyk", f"Üýtgeşmeleri saklap bolmady:\n{err}")


class StockItemDialog(QDialog):
    """Haryt karty: IMEI boýunça enjamlar (täze we B/U), hasaba alyş we hereket taryhy."""

    def __init__(
        self,
        product_id: int | None = None,
        product_name: str = "",
        default_condition: str = "new",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.product_id = product_id
        self.product_name = product_name
        self.default_condition = default_condition
        self._products_cache: list[dict] = []

        self.setWindowTitle(
            f"Haryt karty we enjamlar — {product_name}"
            if product_name
            else "Enjamy hasaba almak (IMEI)"
        )
        self.setMinimumSize(880, 620)
        self.setStyleSheet(theme.STYLE)

        self._build_ui()
        self._reload_products_combo()
        self._load_items()
        self.imei1_input.setFocus()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        top = QHBoxLayout()
        self.title_label = QLabel("Haryt karty we aýratyn enjamlar (IMEI)")
        self.title_label.setObjectName("pageTitle")
        top.addWidget(self.title_label, 1)

        edit_prod_btn = make_icon_button("Harydy üýtget", "edit")
        edit_prod_btn.clicked.connect(self._edit_current_product)
        top.addWidget(edit_prod_btn)
        root.addLayout(top)

        self.summary_label = QLabel()
        self.summary_label.setObjectName("mutedText")
        self.summary_label.setWordWrap(True)
        root.addWidget(self.summary_label)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_devices_tab(), make_icon("phone", theme.NAVY, 16), "Enjamlar (IMEI) we hasaba alyş")
        self.tabs.addTab(self._build_history_tab(), make_icon("history", theme.NAVY, 16), "Alyş, satyş we hereket taryhy")
        root.addWidget(self.tabs, 1)

        footer = QHBoxLayout()
        edit_imei_btn = make_icon_button("Saýlanan enjamy üýtget", "edit", "primary")
        edit_imei_btn.clicked.connect(self._edit_selected_stock_item)
        footer.addWidget(edit_imei_btn)

        del_imei_btn = make_icon_button("Enjamy poz", "trash", "danger")
        del_imei_btn.clicked.connect(self._delete_selected_stock_item)
        footer.addWidget(del_imei_btn)

        imei_hist_btn = make_icon_button("Saýlanan IMEI-niň doly taryhy", "history")
        imei_hist_btn.clicked.connect(self._open_selected_imei_history)
        footer.addWidget(imei_hist_btn)
        footer.addStretch()

        close_btn = make_button("Ýap")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)

        configure_dialog_buttons(self, self.add_device_btn, close_btn)

    def _build_devices_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(12)

        add_card = Card(margins=(16, 14, 16, 14), spacing=10)
        add_title = QLabel("Enjamy sklada hasaba al (Täze ýa-da B/U)")
        add_title.setObjectName("cardTitle")
        add_card.body.addWidget(add_title)

        form = QFormLayout()
        form.setSpacing(8)

        prod_row = QHBoxLayout()
        self.product_combo = style_combo(QComboBox())
        self.product_combo.currentIndexChanged.connect(self._on_product_combo_changed)
        prod_row.addWidget(self.product_combo, 1)
        new_prod_btn = make_icon_button("Täze model döret", "plus")
        new_prod_btn.clicked.connect(self._create_new_product)
        prod_row.addWidget(new_prod_btn)
        form.addRow("Model / Haryt *:", prod_row)

        row1 = QHBoxLayout()
        self.imei1_input = QLineEdit()
        self.imei1_input.setPlaceholderText("IMEI 1 (hökmany)*")
        self.imei2_input = QLineEdit()
        self.imei2_input.setPlaceholderText("IMEI 2 (hökmany däl)")
        self.sn_input = QLineEdit()
        self.sn_input.setPlaceholderText("Seriýa belgisi (S/N)")
        row1.addWidget(self.imei1_input, 2)
        row1.addWidget(self.imei2_input, 2)
        row1.addWidget(self.sn_input, 1)
        form.addRow("Belgiler:", row1)

        row2 = QHBoxLayout()
        self.condition_combo = style_combo(QComboBox())
        self.condition_combo.addItem("Täze", "new")
        self.condition_combo.addItem("B/U (Ulanylan)", "used")
        if self.default_condition == "used":
            self.condition_combo.setCurrentIndex(1)

        self.source_combo = style_combo(QComboBox())
        for label, code in SOURCES:
            self.source_combo.addItem(label, code)
        if self.default_condition == "used":
            self.source_combo.setCurrentIndex(1)

        self.cost_spin = QDoubleSpinBox()
        self.cost_spin.setRange(0, 10000000)
        self.cost_spin.setDecimals(2)
        self.cost_curr_combo = style_combo(QComboBox())
        self.cost_curr_combo.addItems(["USD", "TMT"])
        self.rate_spin = QDoubleSpinBox()
        self.rate_spin.setRange(0.0001, 100000)
        self.rate_spin.setDecimals(4)
        self.rate_spin.setValue(float(SettingsService.get_default_exchange_rate()))

        row2.addWidget(QLabel("Ýagdaýy:"))
        row2.addWidget(self.condition_combo)
        row2.addWidget(QLabel("Çeşme:"))
        row2.addWidget(self.source_combo)
        row2.addWidget(QLabel("Öz bahasy:"))
        row2.addWidget(self.cost_spin)
        row2.addWidget(self.cost_curr_combo)
        row2.addWidget(QLabel("Kurs:"))
        row2.addWidget(self.rate_spin)
        form.addRow("Şertler:", row2)

        row3 = QHBoxLayout()
        self.notes_input = QLineEdit()
        self.notes_input.setPlaceholderText(
            "Bellik: korpusyň ýagdaýy, batareýa %, komplekt (hökmany däl)..."
        )
        self.add_device_btn = make_icon_button("Enjamy sklada goş", "plus", "primary")
        self.add_device_btn.clicked.connect(self._add_stock_item)
        row3.addWidget(self.notes_input, 1)
        row3.addWidget(self.add_device_btn)
        form.addRow("Bellik:", row3)

        add_card.body.addLayout(form)
        layout.addWidget(add_card)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "ID",
            "IMEI 1",
            "IMEI 2 / S/N",
            "Ýagdaýy",
            "Çeşme",
            "Öz bahasy",
            "Status",
            "Bellik",
        ])
        configure_table(self.table, stretch_col=[1, 7], row_height=42)
        self.table.cellDoubleClicked.connect(lambda _r, _c: self._edit_selected_stock_item())
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            sc = QShortcut(QKeySequence(key), self.table)
            sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            sc.activated.connect(self._edit_selected_stock_item)
        layout.addWidget(self.table, 1)
        return tab

    def _build_history_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.history_table = QTableWidget(0, 6)
        self.history_table.setHorizontalHeaderLabels([
            "Sene",
            "Amal",
            "Üýtgeşme",
            "Resminama",
            "Baha / Öz bahasy",
            "Jikme-jik",
        ])
        configure_table(self.history_table, stretch_col=5, row_height=42)
        layout.addWidget(self.history_table, 1)
        return tab

    def _reload_products_combo(self) -> None:
        products, _cats = list_products_inventory()
        self._products_cache = products
        self.product_combo.blockSignals(True)
        self.product_combo.clear()
        for p in products:
            if p.get("is_phone_unit") and p["id"] != self.product_id:
                continue
            cat_part = f" ({p['category']})" if p.get("category") else ""
            self.product_combo.addItem(f"{p['name']}{cat_part}", p["id"])
        if self.product_id is not None:
            idx = self.product_combo.findData(self.product_id)
            if idx >= 0:
                self.product_combo.setCurrentIndex(idx)
        elif self.product_combo.count() > 0:
            self.product_combo.setCurrentIndex(0)
            self.product_id = self.product_combo.currentData()
        self.product_combo.blockSignals(False)

    def _on_product_combo_changed(self) -> None:
        self.product_id = self.product_combo.currentData()
        self._load_items()

    def _create_new_product(self) -> None:
        dlg = ProductDialog(self)
        if dlg.exec() and dlg.created_product_id is not None:
            self.product_id = dlg.created_product_id
            self._reload_products_combo()
            self._load_items()

    def _edit_current_product(self) -> None:
        if self.product_id is None:
            return
        dlg = ProductDialog(self, product_id=self.product_id)
        if dlg.exec():
            self._reload_products_combo()
            self._load_items()

    def _load_items(self) -> None:
        if self.product_id is None:
            return
        product, in_stock_cnt, items = get_product_with_devices(self.product_id)
        if product is None:
            return

        self.product_name = product.name
        self.title_label.setText(f"{product.name} ({product.sku})")
        new_in_stock = sum(1 for i in items if i.status == "in_stock" and i.condition == "new")
        used_in_stock = sum(1 for i in items if i.status == "in_stock" and i.condition != "new")
        brand_model = " / ".join(filter(None, [product.brand, product.model])) or "—"

        self.summary_label.setText(
            f"Brend / Model: {brand_model}   |   "
            f"Skladdaky jemi galyndy: {product.stock_quantity} sany (iň azy: {product.min_stock_quantity})   |   "
            f"IMEI-li bar enjamlar: {in_stock_cnt} (Täze: {new_in_stock}, B/U: {used_in_stock})   |   "
            f"Jemi IMEI ýazgysy: {len(items)}"
        )

        self.table.setRowCount(len(items))
        now = datetime.now()
        for r, it in enumerate(items):
            cost_text = (
                f"{money_str(it.unit_cost)} {it.cost_currency or ''}".strip()
                if it.unit_cost is not None
                else "—"
            )
            if it.status == "in_stock":
                days = max(0, (now - it.created_at).days) if it.created_at else 0
                status_text = f"Bar ({days} gün)"
            elif it.status == "written_off":
                status_text = "Hasapdan çykaryldy"
            else:
                status_text = "Satyldy"
            cond_text = "Täze" if it.condition == "new" else "B/U"
            imei2_sn = " / ".join(filter(None, [it.imei2, it.serial_number])) or "—"
            src_text = SOURCE_LABELS.get(it.acquisition_source or "", it.acquisition_source or "—")

            vals = [
                str(it.id),
                it.imei1,
                imei2_sn,
                cond_text,
                src_text,
                cost_text,
                status_text,
                it.notes or "—",
            ]
            for c, v in enumerate(vals):
                cell = QTableWidgetItem(v)
                if c in (0, 3, 4, 5, 6):
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 3:
                    cell.setForeground(
                        QColor(theme.BLUE if it.condition == "new" else theme.ACCENT)
                    )
                if c == 6:
                    cell.setForeground(
                        QColor(theme.GREEN if it.status == "in_stock" else theme.MUTED)
                    )
                self.table.setItem(r, c, cell)

        with SessionLocal() as session:
            events = ReportService.get_product_history(session, self.product_id)

        self.history_table.setRowCount(len(events))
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
                    cell.setForeground(
                        QColor(theme.GREEN if val.startswith("+") else theme.RED)
                    )
                self.history_table.setItem(i, c, cell)

    def _add_stock_item(self) -> None:
        if self.product_id is None:
            QMessageBox.warning(self, "Haryt saýlaň", "Ilki haryt modelini saýlaň ýa-da dörediň.")
            return
        try:
            register_stock_item(
                product_id=self.product_id,
                imei1=self.imei1_input.text(),
                imei2=self.imei2_input.text(),
                serial_number=self.sn_input.text(),
                condition=self.condition_combo.currentData(),
                unit_cost=Decimal(f"{self.cost_spin.value():.2f}"),
                cost_currency=self.cost_curr_combo.currentText(),
                cost_exchange_rate=Decimal(f"{self.rate_spin.value():.4f}"),
                acquisition_source=self.source_combo.currentData(),
                notes=self.notes_input.text(),
                increment_stock=True,
            )
            self.imei1_input.clear()
            self.imei2_input.clear()
            self.sn_input.clear()
            self.notes_input.clear()
            self._load_items()
            self.imei1_input.setFocus()
            show_toast(self, "Enjam sklada üstünlikli hasaba alyndy.", kind="success")
        except ValueError as err:
            QMessageBox.warning(self, "Maglumatlary barlaň", str(err))
        except (IntegrityError, SQLAlchemyError) as err:
            QMessageBox.critical(self, "Ýalňyşlyk", f"Enjamy ýatda saklap bolmady:\n{err}")

    def _edit_selected_stock_item(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            show_toast(self, "Üýtgetmek üçin tablisadan enjam setirini saýlaň.", kind="info")
            return
        id_cell = self.table.item(row, 0)
        if not id_cell:
            return
        dlg = EditStockItemDialog(int(id_cell.text()), self)
        if dlg.exec():
            self._load_items()

    def _delete_selected_stock_item(self) -> None:
        row = self.table.currentRow()
        if row < 0:
            show_toast(self, "Pozmak üçin tablisadan enjam setirini saýlaň.", kind="info")
            return
        id_cell = self.table.item(row, 0)
        imei_cell = self.table.item(row, 1)
        if not id_cell or not imei_cell:
            return
        ans = QMessageBox.question(
            self,
            "Enjamy pozmak",
            f"IMEI {imei_cell.text()} enjamyny skladyň sanawyndan hakykatdan hem pozmalymy?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            delete_stock_item(int(id_cell.text()))
            self._load_items()
            show_toast(self, "Enjam üstünlikli pozuldy.", kind="success")
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Pozup bolmady", str(err))

    def _open_selected_imei_history(self) -> None:
        from app.ui.reports_page import ImeiHistoryDialog

        row = self.table.currentRow()
        if row < 0:
            show_toast(self, "Doly taryhyny görmek üçin tablisadan enjam setirini saýlaň.", kind="info")
            return
        id_cell = self.table.item(row, 0)
        imei_cell = self.table.item(row, 1)
        if not id_cell or not imei_cell:
            return
        dlg = ImeiHistoryDialog(
            int(id_cell.text()),
            imei_cell.text(),
            self.product_name,
            self,
        )
        dlg.exec()


