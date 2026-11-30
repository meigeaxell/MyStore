from decimal import Decimal

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QFont, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.exc import SQLAlchemyError

from app.database.engine import SessionLocal
from app.repositories.product_repository import (
    bulk_set_products_active,
    bulk_update_products_category,
    bulk_update_products_cost,
    bulk_update_products_min_stock,
    deactivate_product,
    is_system_category_code,
    list_categories,
    list_products_inventory,
    restore_product,
)
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.category_management_dialog import CategoryManagementDialog
from app.ui.icons import make_icon
from app.ui.product_dialog import ProductDialog
from app.ui.widgets import (
    make_button,
    make_icon_button,
    make_stat_card,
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



from app.ui.stock_dialogs import (
    EditStockItemDialog,
    StandalonePhoneIntakeDialog,
    StockItemDialog,
)


class StockPage(QWidget):
    """Harytlar we sklad bölümi."""

    def __init__(self) -> None:
        super().__init__()
        self.setObjectName("page")
        self.products: list[dict] = []
        self.categories: dict[int, str] = {}

        self._build_ui()
        self._load_data()

    def refresh_data(self) -> None:
        self._load_data()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        header = QHBoxLayout()
        header.setSpacing(10)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title = QLabel("Harytlar we sklad")
        title.setObjectName("pageTitle")
        subtitle = QLabel(
            "Haryt katalogi, sklad galyndylary, täze we B/U telefonlaryň IMEI hasaby"
        )
        subtitle.setObjectName("mutedText")
        title_col.addWidget(title)
        title_col.addWidget(subtitle)
        header.addLayout(title_col, 1)

        self.count_label = QLabel("Jemi: 0")
        self.count_label.setObjectName("mutedText")
        header.addWidget(self.count_label)

        cat_btn = make_button("Kategoriýalar")
        cat_btn.clicked.connect(self._open_category_management)
        header.addWidget(cat_btn)

        used_btn = make_icon_button("Enjam (IMEI)", "plus")
        used_btn.clicked.connect(lambda: self._open_device_intake(default_condition="new"))
        header.addWidget(used_btn)

        add_prod_btn = make_icon_button("Haryt goş (Ctrl+N)", "plus", "primary")
        add_prod_btn.clicked.connect(self._open_add_product)
        header.addWidget(add_prod_btn)

        self.add_product_shortcut = QShortcut(QKeySequence("Ctrl+N"), self)
        self.add_product_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.add_product_shortcut.activated.connect(self._open_add_product)

        refresh_btn = make_icon_button("Täzele", "refresh")
        refresh_btn.clicked.connect(self._load_data)
        header.addWidget(refresh_btn)

        layout.addLayout(header)

        # Görkeziji kartlary
        stats_layout = QHBoxLayout()
        stats_layout.setSpacing(14)

        self.total_value = QLabel("0")
        self.devices_value = QLabel("0 (Täze: 0 • B/U: 0)")
        self.low_stock_value = QLabel("0")
        self.out_of_stock_value = QLabel("0")

        stats_layout.addWidget(
            make_stat_card("Katalogdaky harytlar", self.total_value, theme.NAVY, "Işjeň modeller we aksessuarlar")
        )
        stats_layout.addWidget(
            make_stat_card(
                "IMEI boýunça bar enjamlar",
                self.devices_value,
                theme.BLUE,
                "Telefonlaryň aýratyn hasaby",
                small_value=True,
            )
        )
        stats_layout.addWidget(
            make_stat_card("Az galyndy", self.low_stock_value, theme.ACCENT, "Üstüni ýetirmeli")
        )
        stats_layout.addWidget(
            make_stat_card("Skladda ýok", self.out_of_stock_value, theme.RED, "Galyndysy nol")
        )
        layout.addLayout(stats_layout)

        # Gözleg we süzgüçler
        filters = QHBoxLayout()
        filters.setSpacing(10)

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText(
            "Ady, kategoriýa, brend, model, referens, ştrihkod ýa-da IMEI boýunça gözleg..."
        )
        self.search_input.setClearButtonEnabled(True)
        self.search_input.setMinimumHeight(40)
        self.search_input.textChanged.connect(self._filter_products)

        self.category_filter = style_combo(QComboBox())
        self.category_filter.setMinimumWidth(175)
        self.category_filter.setMinimumHeight(40)
        self.category_filter.addItem("Ähli kategoriýalar", None)
        self.category_filter.currentIndexChanged.connect(self._filter_products)

        self.status_filter = style_combo(QComboBox())
        self.status_filter.setMinimumWidth(190)
        self.status_filter.setMinimumHeight(40)
        self.status_filter.addItem("Ähli işjeň harytlar", "all")
        self.status_filter.addItem("Skladda bar", "in_stock")
        self.status_filter.addItem("B/U enjamlar bar", "has_used")
        self.status_filter.addItem("Köp duran (> 30 gün)", "stale_30")
        self.status_filter.addItem("Az galyndy", "low_stock")
        self.status_filter.addItem("Skladda ýok", "out_of_stock")
        self.status_filter.addItem("Arhiwdäki harytlar", "archived")
        self.status_filter.currentIndexChanged.connect(self._filter_products)

        self.group_combo = style_combo(QComboBox())
        self.group_combo.setMinimumWidth(205)
        self.group_combo.setMinimumHeight(40)
        self.group_combo.addItem("Topar: Ady boýunça", "name")
        self.group_combo.addItem("Topar: Brend boýunça", "brand")
        self.group_combo.addItem("Topar: Kategoriýa boýunça", "category")
        self.group_combo.addItem("Toparlama: Öçük", "none")
        self._sync_group_combo()
        self.group_combo.currentIndexChanged.connect(self._on_group_mode_changed)

        filters.addWidget(self.search_input, 1)
        filters.addWidget(self.category_filter)
        filters.addWidget(self.status_filter)
        filters.addWidget(self.group_combo)
        layout.addLayout(filters)

        # Harytlar we galyndylar agajy (toparlanan ýa-da adaty sanaw)
        self.tree = QTreeWidget()
        self.table = self.tree
        self.tree.setColumnCount(7)
        self.tree.setHeaderLabels([
            "Harydyň ady",
            "Kategoriýa",
            "Brend / Model",
            "Öz bahasy",
            "Skladda",
            "IMEI (Täze / B/U)",
            "Status",
        ])
        self.tree.headerItem().setTextAlignment(
            3, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self.tree.setAlternatingRowColors(True)
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(False)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setAllColumnsShowFocus(True)
        self.tree.setExpandsOnDoubleClick(False)
        self.tree.setIndentation(22)

        hdr = self.tree.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col, width in ((1, 125), (2, 145), (3, 105), (4, 85), (5, 130), (6, 100)):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.tree.setColumnWidth(col, width)

        from app.ui.table_system import (
            BulkActionBar,
            attach_table_enhancements,
            export_table_to_csv,
        )

        attach_table_enhancements(self.tree, title="Harytlar we sklad", allow_multi_select=True)

        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            sc = QShortcut(QKeySequence(key), self.tree)
            sc.setContext(Qt.ShortcutContext.WidgetShortcut)
            sc.activated.connect(self._on_item_activated)
        layout.addWidget(self.tree, 1)

        self.bulk_bar = BulkActionBar(self)
        self.bulk_bar.add_action("Kategoriýany üýtget", self._bulk_change_category)
        self.bulk_bar.add_action("Iň az galyndy", self._bulk_change_min_stock)
        self.bulk_bar.add_action("Öz bahasy", self._bulk_change_cost)
        self.bulk_bar.add_action("Arhiw / Öçür", self._bulk_deactivate_selected, "danger")
        self.bulk_bar.add_action(
            "CSV eksport",
            lambda: export_table_to_csv(self.tree, self, selected_only=True, default_name="sklad_selected.csv"),
        )
        self.bulk_bar.clearSelectionRequested.connect(self.tree.clearSelection)
        layout.addWidget(self.bulk_bar)

        # Sanawyň aşagyndaky amallar paneli
        actions_bar = QHBoxLayout()
        actions_bar.setSpacing(10)

        details_btn = make_icon_button("Haryt karty we enjamlar (IMEI)", "phone", "primary")
        details_btn.clicked.connect(self._open_selected_imei_dialog)
        actions_bar.addWidget(details_btn)

        edit_btn = make_icon_button("Harydy üýtget", "edit")
        edit_btn.clicked.connect(self._edit_selected_product)
        actions_bar.addWidget(edit_btn)

        self.archive_btn = make_icon_button("Arhiwe geçir / Dikelt", "archive")
        self.archive_btn.clicked.connect(self._toggle_archive_selected_product)
        actions_bar.addWidget(self.archive_btn)

        history_btn = make_icon_button("Hereket taryhy", "history")
        history_btn.clicked.connect(self._open_selected_product_history)
        actions_bar.addWidget(history_btn)

        actions_bar.addStretch()
        hint = QLabel(
            "Iki gezek / Enter: telefon (IMEI) — enjamy üýtgetmek, sanly haryt — harydy üýtgetmek."
        )
        hint.setObjectName("mutedText")
        actions_bar.addWidget(hint)
        layout.addLayout(actions_bar)

    def _sync_group_combo(self) -> None:
        mode = SettingsService.get_stock_group_mode()
        self.group_combo.blockSignals(True)
        idx = self.group_combo.findData(mode)
        if idx >= 0:
            self.group_combo.setCurrentIndex(idx)
        self.group_combo.blockSignals(False)

    def _on_group_mode_changed(self) -> None:
        mode = self.group_combo.currentData() or "name"
        SettingsService.set_stock_group_mode(mode)
        self._filter_products()

    def _load_data(self) -> None:
        self._sync_group_combo()
        self.products, self.categories = list_products_inventory(include_archived=True)
        self._update_statistics()
        self._update_category_filter()
        self._filter_products()

    def _update_statistics(self) -> None:
        active_products = [
            p
            for p in self.products
            if p.get("is_active", True) and not p.get("phone_sold", False)
        ]
        total = len(active_products)
        new_devs = sum(p["new_devices"] for p in active_products)
        used_devs = sum(p["used_devices"] for p in active_products)
        low_stock = sum(
            1
            for p in active_products
            if not p.get("is_phone_unit", False)
            and p["quantity"] > 0
            and p["minimum"] > 0
            and p["quantity"] <= p["minimum"]
        )
        out_of_stock = sum(
            1
            for p in active_products
            if not p.get("is_phone_unit", False) and p["quantity"] == 0
        )

        self.total_value.setText(str(total))
        self.devices_value.setText(f"{new_devs + used_devs} (Täze: {new_devs} • B/U: {used_devs})")
        self.low_stock_value.setText(str(low_stock))
        self.out_of_stock_value.setText(str(out_of_stock))

    def _update_category_filter(self) -> None:
        selected_category = self.category_filter.currentData()
        self.category_filter.blockSignals(True)
        self.category_filter.clear()
        self.category_filter.addItem("Ähli kategoriýalar", None)
        for category_id, name in self.categories.items():
            self.category_filter.addItem(name, category_id)
        index = self.category_filter.findData(selected_category)
        if index >= 0:
            self.category_filter.setCurrentIndex(index)
        self.category_filter.blockSignals(False)

    def _filter_products(self, *_args) -> None:
        search = self.search_input.text().strip().lower()
        tokens = search.split() if search else []
        category_id = self.category_filter.currentData()
        status_mode = self.status_filter.currentData()

        filtered = []
        status_pool = []
        for p in self.products:
            is_active = p.get("is_active", True)
            is_phone = bool(p.get("is_phone_unit", False))
            phone_sold = bool(p.get("phone_sold", False))

            if status_mode == "archived":
                if is_active:
                    continue
            else:
                if not is_active:
                    continue
                # Sold standalone phone units disappear from warehouse & active stock filters
                if phone_sold:
                    continue
            if category_id is not None and p["category_id"] != category_id:
                continue
            if status_mode == "in_stock":
                if is_phone:
                    if p.get("devices_in_stock", 0) <= 0:
                        continue
                elif p["quantity"] <= 0:
                    continue
            if status_mode == "has_used" and p["used_devices"] <= 0:
                continue
            if status_mode == "stale_30" and p.get("max_days_in_stock", 0) < 30:
                continue
            if status_mode == "low_stock" and (
                is_phone or not (0 < p["quantity"] <= p["minimum"] and p["minimum"] > 0)
            ):
                continue
            if status_mode == "out_of_stock" and (is_phone or p["quantity"] != 0):
                continue

            status_pool.append(p)
            if tokens:
                from app.services.search_engine import matches_query_in_memory

                searchable = " ".join([
                    p["name"],
                    p["category"],
                    p["brand"],
                    p["model"],
                    p.get("reference", ""),
                    p.get("barcode", ""),
                    p["imei_search_blob"],
                ])
                if not matches_query_in_memory(searchable, search):
                    continue

            filtered.append(p)

        if tokens and not filtered:
            from app.services.search_engine import search_products

            with SessionLocal() as session:
                res = search_products(session, search, category_id=category_id, limit=80, enable_fuzzy=True)
                fuzzy_ids = {h.product.id for h in res.hits}
            if fuzzy_ids:
                filtered = [p for p in status_pool if p["id"] in fuzzy_ids]

        self._show_products(filtered, has_search=bool(tokens))

    def _make_product_tree_item(self, p: dict) -> QTreeWidgetItem:
        is_phone = bool(p.get("is_phone_unit", False))

        if is_phone:
            spec_parts = [x for x in (p.get("memory"), p.get("color")) if x]
            if p.get("phone_condition") != "new" and p.get("battery_health"):
                bh = str(p["battery_health"]).strip()
                spec_parts.append(bh if bh.lower().startswith("bat") else f"Bat: {bh}")
            brand_model = " • ".join(spec_parts) or p.get("specification") or "—"

            stock_col = "IMEI"

            cond_lbl = "Täze" if p.get("phone_condition") == "new" else "B/U"
            if cond_lbl == "B/U" and p.get("battery_health"):
                cond_badge = f"B/U • {str(p['battery_health']).strip()}"
            else:
                cond_badge = cond_lbl
            imei1 = (p.get("imei1") or "").strip()
            imei_summary = f"{imei1} ({cond_badge})" if imei1 else cond_badge

            if not p.get("is_active", True):
                status = "Arhiw"
                color = theme.MUTED
            elif p.get("phone_sold"):
                status = "Satyldy"
                color = theme.MUTED
            else:
                status = "Bar"
                color = theme.GREEN
        else:
            brand_model = " / ".join(filter(None, [p["brand"], p["model"]])) or "—"
            stock_col = f"{p['quantity']} sany"
            if p["total_devices"] > 0:
                imei_summary = f"Täze: {p['new_devices']} • B/U: {p['used_devices']}"
            else:
                imei_summary = "San boýunça hasap"

            if not p.get("is_active", True):
                status = "Arhiw"
                color = theme.MUTED
            elif p["quantity"] == 0:
                status = "Skladda ýok"
                color = theme.RED
            elif p["minimum"] > 0 and p["quantity"] <= p["minimum"]:
                status = "Az galyndy"
                color = theme.ACCENT
            else:
                status = "Bar"
                color = theme.GREEN

        item = QTreeWidgetItem([
            p["name"],
            p["category"],
            brand_model,
            p.get("cost_display", "—"),
            stock_col,
            imei_summary,
            status,
        ])
        for col in (4, 5, 6):
            item.setTextAlignment(col, Qt.AlignmentFlag.AlignCenter)
        item.setTextAlignment(
            3, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )

        if is_phone:
            item.setForeground(
                5,
                QColor(theme.BLUE if p.get("phone_condition") == "new" else theme.ACCENT),
            )

        status_font = QFont(self.tree.font())
        status_font.setBold(True)
        item.setFont(6, status_font)
        item.setForeground(6, QColor(color))
        item.setSizeHint(0, QSize(0, 42))

        tooltip_parts = []
        if is_phone:
            if p.get("imei1"):
                tooltip_parts.append(f"IMEI 1: {p['imei1']}")
            if p.get("imei2"):
                tooltip_parts.append(f"IMEI 2: {p['imei2']}")
            if p.get("serial_number"):
                tooltip_parts.append(f"S/N: {p['serial_number']}")
            if p.get("memory"):
                tooltip_parts.append(f"Ýat: {p['memory']}")
            if p.get("color"):
                tooltip_parts.append(f"Reňk: {p['color']}")
            if p.get("battery_health"):
                tooltip_parts.append(f"Batareýa: {p['battery_health']}")
            if p.get("cosmetic_condition"):
                tooltip_parts.append(f"Umumy ýagdaýy: {p['cosmetic_condition']}")
        else:
            if p.get("reference"):
                tooltip_parts.append(f"Referens (OCR): {p['reference']}")
            if p.get("barcode"):
                tooltip_parts.append(f"Ştrihkod: {p['barcode']}")
            if p.get("minimum"):
                tooltip_parts.append(f"Iň az galyndy: {p['minimum']} sany")
        if tooltip_parts:
            tip = "\n".join(tooltip_parts)
            for col in range(7):
                item.setToolTip(col, tip)

        item.setData(0, ROLE_ITEM_TYPE, "product")
        item.setData(0, ROLE_PRODUCT_ID, p["id"])
        item.setData(0, ROLE_PRODUCT_NAME, p["name"])
        item.setData(0, ROLE_IS_ACTIVE, bool(p.get("is_active", True)))
        item.setData(0, ROLE_TOTAL_DEVICES, int(p.get("total_devices", 0)))
        item.setData(0, ROLE_IS_PHONE_UNIT, is_phone)
        item.setData(0, ROLE_PRIMARY_STOCK_ITEM_ID, p.get("primary_stock_item_id"))
        return item

    def _iter_tree_items(self) -> list[QTreeWidgetItem]:
        """Возвращает плоский список всех элементов дерева в порядке отображения."""
        result: list[QTreeWidgetItem] = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top is None:
                continue
            result.append(top)
            for j in range(top.childCount()):
                ch = top.child(j)
                if ch is not None:
                    result.append(ch)
        return result

    def _capture_tree_state(self) -> dict:
        cur = self.tree.currentItem()
        all_items = self._iter_tree_items()
        flat_idx = all_items.index(cur) if cur in all_items else -1
        collapsed_keys: set[str] = set()
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            if top is not None and top.data(0, ROLE_ITEM_TYPE) == "group" and not top.isExpanded():
                gk = top.data(0, ROLE_GROUP_KEY)
                if gk:
                    collapsed_keys.add(str(gk))
        return {
            "item_type": cur.data(0, ROLE_ITEM_TYPE) if cur is not None else None,
            "product_id": cur.data(0, ROLE_PRODUCT_ID) if cur is not None else None,
            "stock_item_id": cur.data(0, ROLE_PRIMARY_STOCK_ITEM_ID) if cur is not None else None,
            "group_key": cur.data(0, ROLE_GROUP_KEY) if cur is not None else None,
            "flat_idx": flat_idx,
            "scroll_val": self.tree.verticalScrollBar().value(),
            "collapsed_keys": collapsed_keys,
            "had_focus": self.tree.hasFocus(),
        }

    def _restore_tree_state(
        self,
        state: dict | None,
        prefer_product_id: int | None = None,
        force_focus: bool = False,
    ) -> None:
        if not state and prefer_product_id is None:
            return
        all_items = self._iter_tree_items()
        if not all_items:
            return

        target: QTreeWidgetItem | None = None
        if prefer_product_id is not None:
            for it in all_items:
                if it.data(0, ROLE_ITEM_TYPE) == "product" and it.data(0, ROLE_PRODUCT_ID) == prefer_product_id:
                    target = it
                    break

        if target is None and state:
            if state.get("item_type") == "product":
                pid = state.get("product_id")
                sid = state.get("stock_item_id")
                for it in all_items:
                    if it.data(0, ROLE_ITEM_TYPE) != "product":
                        continue
                    if (pid is not None and it.data(0, ROLE_PRODUCT_ID) == pid) or (
                        sid is not None and it.data(0, ROLE_PRIMARY_STOCK_ITEM_ID) == sid
                    ):
                        target = it
                        break
            elif state.get("item_type") == "group" and state.get("group_key"):
                gk = state["group_key"]
                for it in all_items:
                    if it.data(0, ROLE_ITEM_TYPE) == "group" and it.data(0, ROLE_GROUP_KEY) == gk:
                        target = it
                        break

            if target is None and state.get("flat_idx", -1) >= 0:
                idx = min(state["flat_idx"], len(all_items) - 1)
                target = all_items[idx]

        if target is not None:
            parent = target.parent()
            if parent is not None and not parent.isExpanded():
                parent.setExpanded(True)
            self.tree.setCurrentItem(target)

        scroll_val = state.get("scroll_val", 0) if state else 0
        sb = self.tree.verticalScrollBar()
        sb.setValue(min(scroll_val, sb.maximum()))

        def _apply_scroll_and_focus() -> None:
            try:
                cur_sb = self.tree.verticalScrollBar()
                if scroll_val > 0 and cur_sb.maximum() > 0:
                    cur_sb.setValue(min(scroll_val, cur_sb.maximum()))
                if target is not None:
                    self.tree.scrollToItem(target, QAbstractItemView.ScrollHint.EnsureVisible)
            except RuntimeError:
                return
            if force_focus or (state and state.get("had_focus")):
                self.tree.setFocus()

        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, _apply_scroll_and_focus)

    def _show_products(self, products: list[dict], has_search: bool = False) -> None:
        prev_state = self._capture_tree_state()
        collapsed_keys = prev_state.get("collapsed_keys", set())

        self.tree.setUpdatesEnabled(False)
        try:
            self.tree.clear()
            group_mode = self.group_combo.currentData() or "name"

            if group_mode == "none":
                self.tree.setRootIsDecorated(False)
                self.tree.setIndentation(0)
                for p in products:
                    self.tree.addTopLevelItem(self._make_product_tree_item(p))
                self.count_label.setText(f"Jemi: {len(products)}")
                return

            self.tree.setRootIsDecorated(True)
            self.tree.setIndentation(22)

            groups: dict[str, tuple[str, list[dict]]] = {}
            for p in products:
                if group_mode == "brand":
                    raw = (p.get("brand") or "").strip()
                    if raw:
                        key = raw.lower()
                        display = raw
                    elif p.get("is_phone_unit"):
                        key = "\ufffe__phones__"
                        display = "Telefonlar (IMEI)"
                    else:
                        key = "\uffff__no_brand__"
                        display = "Brendsiz"
                elif group_mode == "category":
                    raw = (p.get("category") or "").strip()
                    key = raw.lower() if raw else "\uffff__no_cat__"
                    display = raw if raw else "Kategoriýasyz"
                else:
                    raw = (p.get("name") or "").strip()
                    key = raw.lower() if raw else "\uffff__unnamed__"
                    display = raw if raw else "—"

                if key not in groups:
                    groups[key] = (display, [])
                groups[key][1].append(p)

            sorted_groups = sorted(groups.items(), key=lambda kv: kv[0])

            group_font = QFont(self.tree.font())
            group_font.setBold(True)
            group_bg = QColor("#EEF2F6")
            group_fg = QColor(theme.NAVY)

            for g_key, (label, items) in sorted_groups:
                quant_qty = sum(
                    int(x.get("quantity", 0)) for x in items if not x.get("is_phone_unit", False)
                )
                phone_cnt = sum(1 for x in items if x.get("is_phone_unit", False))
                total_devs = sum(int(x.get("total_devices", 0)) for x in items)
                g_new = sum(int(x.get("new_devices", 0)) for x in items)
                g_used = sum(int(x.get("used_devices", 0)) for x in items)

                if quant_qty > 0 and phone_cnt > 0:
                    qty_col = f"{quant_qty} sany / {phone_cnt} enjam"
                elif phone_cnt > 0:
                    qty_col = f"{phone_cnt} enjam"
                else:
                    qty_col = f"{quant_qty} sany"

                if group_mode == "name":
                    cats = list(dict.fromkeys(x["category"] for x in items if x.get("category")))
                    if len(cats) > 3:
                        cats_str = f"{', '.join(cats[:3])} +{len(cats) - 3}"
                    else:
                        cats_str = ", ".join(cats)
                    header_title, group_icon = label, "folder"
                    sub_col = f"{len(items)} enjam" if phone_cnt == len(items) else f"{len(items)} görnüş"
                    meta_col = cats_str
                elif group_mode == "brand":
                    header_title, group_icon = label, "price"
                    sub_col = f"{len(items)} haryt"
                    meta_col = ""
                else:
                    header_title, group_icon = label, "list"
                    sub_col = f"{len(items)} haryt"
                    meta_col = ""

                imei_col = f"Täze: {g_new} • B/U: {g_used}" if total_devs > 0 else ""

                group_item = QTreeWidgetItem([
                    header_title,
                    sub_col,
                    meta_col,
                    "",
                    qty_col,
                    imei_col,
                    "",
                ])
                group_item.setIcon(0, make_icon(group_icon, theme.NAVY, 16))
                group_item.setData(0, ROLE_ITEM_TYPE, "group")
                group_item.setData(0, ROLE_GROUP_KEY, f"{group_mode}:{g_key}")
                group_item.setSizeHint(0, QSize(0, 38))
                for col in range(7):
                    group_item.setFont(col, group_font)
                    group_item.setBackground(col, group_bg)
                    group_item.setForeground(col, group_fg)
                for col in (4, 5):
                    group_item.setTextAlignment(col, Qt.AlignmentFlag.AlignCenter)

                for prod in items:
                    group_item.addChild(self._make_product_tree_item(prod))

                self.tree.addTopLevelItem(group_item)
                full_gk = f"{group_mode}:{g_key}"
                if (has_search or len(sorted_groups) <= 40) and full_gk not in collapsed_keys:
                    group_item.setExpanded(True)

            self.count_label.setText(f"Jemi: {len(products)} ({len(sorted_groups)} topar)")
        finally:
            self.tree.setUpdatesEnabled(True)
            self._restore_tree_state(
                prev_state,
                prefer_product_id=getattr(self, "_pending_select_product_id", None),
                force_focus=getattr(self, "_pending_restore_focus", False),
            )
            self._pending_select_product_id = None
            self._pending_restore_focus = False

    def _selected_product_meta(self, silent: bool = False) -> dict | None:
        item = self.tree.currentItem()
        if item is None or item.data(0, ROLE_ITEM_TYPE) != "product":
            if not silent:
                show_toast(
                    self,
                    "Bu amaly ýerine ýetirmek üçin sanawdan haryt setirini saýlaň.",
                    kind="info",
                )
            return None
        return {
            "id": item.data(0, ROLE_PRODUCT_ID),
            "name": item.data(0, ROLE_PRODUCT_NAME) or item.text(0),
            "is_active": bool(item.data(0, ROLE_IS_ACTIVE)),
            "total_devices": int(item.data(0, ROLE_TOTAL_DEVICES) or 0),
            "is_phone_unit": bool(item.data(0, ROLE_IS_PHONE_UNIT)),
            "primary_stock_item_id": item.data(0, ROLE_PRIMARY_STOCK_ITEM_ID),
        }

    def _open_add_product(self) -> None:
        dlg = ProductDialog(self)
        if dlg.exec():
            self._pending_select_product_id = getattr(dlg, "created_product_id", None)
            self._pending_restore_focus = True
            self._load_data()

    def _edit_selected_product(self) -> None:
        meta = self._selected_product_meta()
        if meta is None:
            return
        if meta.get("is_phone_unit") and meta.get("primary_stock_item_id") is not None:
            dlg = EditStockItemDialog(int(meta["primary_stock_item_id"]), self)
            if dlg.exec():
                self._pending_select_product_id = meta["id"]
                self._pending_restore_focus = True
                self._load_data()
            else:
                self.tree.setFocus()
            return
        dlg = ProductDialog(self, product_id=meta["id"])
        if dlg.exec():
            self._pending_select_product_id = meta["id"]
            self._pending_restore_focus = True
            self._load_data()
        else:
            self.tree.setFocus()

    def _toggle_archive_selected_product(self) -> None:
        meta = self._selected_product_meta()
        if meta is None:
            return
        product_id = meta["id"]
        prod_name = meta["name"]
        is_active = meta["is_active"]

        if not is_active:
            try:
                restore_product(product_id)
                self._pending_select_product_id = product_id
                self._pending_restore_focus = True
                self._load_data()
                show_toast(
                    self,
                    f"«{prod_name}» harydy arhiwden işjeň kataloga gaýtaryldy.",
                    kind="success",
                )
            except (ValueError, SQLAlchemyError) as err:
                QMessageBox.warning(self, "Ýalňyşlyk", str(err))
            return

        ans = QMessageBox.question(
            self,
            "Harydy arhiwe geçirmek",
            f"«{prod_name}» harydyny arhiwe geçirmek isleýärsiňizmi?\n"
            "Skladda galyndy bolsa-da arhiwe geçiriler (galyndylar we taryh saklanar, islendik wagt dikeldip bolýar).",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            self.tree.setFocus()
            return
        try:
            deactivate_product(product_id, force=True)
            self._pending_restore_focus = True
            self._load_data()
            show_toast(self, f"«{prod_name}» arhiwe geçirildi.", kind="success")
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _open_category_management(self) -> None:
        dlg = CategoryManagementDialog(self)
        dlg.exec()
        self._load_data()

    def _open_device_intake(self, default_condition: str = "new") -> None:
        dlg = StandalonePhoneIntakeDialog(
            default_condition=default_condition,
            parent=self,
        )
        dlg.exec()
        self._load_data()

    def _open_selected_imei_dialog(self) -> None:
        meta = self._selected_product_meta()
        if meta is None:
            return
        if meta.get("is_phone_unit") and meta.get("primary_stock_item_id") is not None:
            dlg = EditStockItemDialog(int(meta["primary_stock_item_id"]), self)
            if dlg.exec():
                self._pending_select_product_id = meta["id"]
                self._pending_restore_focus = True
                self._load_data()
            else:
                self.tree.setFocus()
            return
        dlg = StockItemDialog(product_id=meta["id"], product_name=meta["name"], parent=self)
        dlg.exec()
        self._pending_select_product_id = meta["id"]
        self._pending_restore_focus = True
        self._load_data()

    def _open_selected_product_history(self) -> None:
        from app.ui.reports_page import ProductHistoryDialog

        meta = self._selected_product_meta()
        if meta is None:
            return
        dlg = ProductHistoryDialog(meta["id"], meta["name"], self)
        dlg.exec()
        self.tree.setFocus()

    def _activate_tree_item(self, item: QTreeWidgetItem | None) -> None:
        if item is None:
            return
        item_type = item.data(0, ROLE_ITEM_TYPE)
        if item_type == "group":
            item.setExpanded(not item.isExpanded())
            return
        if item_type != "product":
            return

        prod_id = item.data(0, ROLE_PRODUCT_ID)
        prod_name = item.data(0, ROLE_PRODUCT_NAME) or item.text(0)
        total_devices = int(item.data(0, ROLE_TOTAL_DEVICES) or 0)
        is_phone_unit = bool(item.data(0, ROLE_IS_PHONE_UNIT))
        primary_stock_item_id = item.data(0, ROLE_PRIMARY_STOCK_ITEM_ID)

        if is_phone_unit and primary_stock_item_id is not None:
            dlg = EditStockItemDialog(int(primary_stock_item_id), self)
            if dlg.exec():
                self._pending_select_product_id = prod_id
                self._pending_restore_focus = True
                self._load_data()
            else:
                self.tree.setFocus()
        elif total_devices > 0:
            dlg = StockItemDialog(product_id=prod_id, product_name=prod_name, parent=self)
            dlg.exec()
            self._pending_select_product_id = prod_id
            self._pending_restore_focus = True
            self._load_data()
        else:
            dlg = ProductDialog(self, product_id=prod_id)
            if dlg.exec():
                self._pending_select_product_id = prod_id
                self._pending_restore_focus = True
                self._load_data()
            else:
                self.tree.setFocus()

    def _on_item_double_clicked(self, item: QTreeWidgetItem, _col: int) -> None:
        self._activate_tree_item(item)

    def _on_item_activated(self) -> None:
        self._activate_tree_item(self.tree.currentItem())

    # ── Групповое управление товарами (BulkActionBar) ──────────────────

    def _selected_product_ids(self) -> list[int]:
        ids: list[int] = []
        seen: set[int] = set()
        for it in self.tree.selectedItems():
            if it.data(0, ROLE_ITEM_TYPE) != "product":
                continue
            pid = it.data(0, ROLE_PRODUCT_ID)
            if pid is not None and int(pid) not in seen:
                seen.add(int(pid))
                ids.append(int(pid))
        return ids

    def _on_tree_selection_changed(self) -> None:
        if not hasattr(self, "bulk_bar"):
            return
        ids = self._selected_product_ids()
        self.bulk_bar.set_selection_count(len(ids), min_show=2)

    def _bulk_change_category(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        ids = self._selected_product_ids()
        if not ids:
            return
        cats = [c for c in list_categories(active_only=True) if not is_system_category_code(c.code)]
        if not cats:
            show_toast(self, "Elýeterli kategoriýa ýok.", kind="info")
            return
        labels = [c.name for c in cats]
        chosen, ok = QInputDialog.getItem(
            self,
            "Kategoriýany köpçülikleýin üýtgetmek",
            f"Saýlanan {len(ids)} harydy haýsy kategoriýa geçirmeli?",
            labels,
            0,
            False,
        )
        if not ok:
            return
        target_cat = cats[labels.index(chosen)]
        try:
            updated = bulk_update_products_category(ids, target_cat.id)
            show_toast(self, f"{updated} haryt «{target_cat.name}» kategoriýasyna geçirildi.", kind="success")
            self._load_data()
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _bulk_change_min_stock(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        ids = self._selected_product_ids()
        if not ids:
            return
        val, ok = QInputDialog.getInt(
            self,
            "Iň az galyndyny köpçülikleýin üýtgetmek",
            f"Saýlanan {len(ids)} ştuk haryt üçin täze iň az galyndy çägi (sany):",
            2,
            0,
            100000,
        )
        if not ok:
            return
        try:
            updated = bulk_update_products_min_stock(ids, val)
            show_toast(self, f"{updated} harydyň iň az galyndysy {val} edildi.", kind="success")
            self._load_data()
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _bulk_change_cost(self) -> None:
        from PySide6.QtWidgets import QInputDialog

        ids = self._selected_product_ids()
        if not ids:
            return
        curr, ok1 = QInputDialog.getItem(
            self, "Öz bahasyny üýtgetmek", "Walýutany saýlaň:", ["USD", "TMT"], 0, False
        )
        if not ok1:
            return
        val, ok2 = QInputDialog.getDouble(
            self,
            "Öz bahasyny köpçülikleýin üýtgetmek",
            f"Saýlanan {len(ids)} ştuk haryt üçin täze öz bahasy ({curr}):",
            0.0,
            0.0,
            100_000_000.0,
            2,
        )
        if not ok2:
            return
        try:
            updated = bulk_update_products_cost(ids, Decimal(f"{val:.2f}"), curr)
            show_toast(self, f"{updated} harydyň öz bahasy {val:,.2f} {curr} edildi.", kind="success")
            self._load_data()
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))

    def _bulk_deactivate_selected(self) -> None:
        ids = self._selected_product_ids()
        if not ids:
            return
        ans = QMessageBox.question(
            self,
            "Köpçülikleýin arhiwlemek",
            f"Saýlanan {len(ids)} harydyň arasyndan galyndysy 0 bolanlary arhiwe geçirmelimi?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            changed = bulk_set_products_active(ids, False)
            show_toast(
                self,
                f"{changed} haryt arhiwe geçirildi (galyndysy bar harytlar saklandy).",
                kind="info",
                duration_ms=3600,
            )
            self._load_data()
        except (ValueError, SQLAlchemyError) as err:
            QMessageBox.warning(self, "Ýalňyşlyk", str(err))
