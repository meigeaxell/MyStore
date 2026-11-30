"""Диалоги главной панели: разбивка стоимости склада по категориям и список товаров с низким остатком."""
from __future__ import annotations

from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.ui import theme
from app.ui.widgets import configure_dialog_buttons, configure_table, make_button, money_str


class StockValuationByCategoryDialog(QDialog):
    """Интерактивная разбивка общей стоимости склада по категориям."""

    def __init__(self, stock_val: dict, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Sklad bahasy — kategoriýalar boýunça")
        self.setMinimumSize(860, 480)
        self.setStyleSheet(theme.STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel("Kategoriýalar boýunça sklad jemi bahasy")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        rate = stock_val.get("exchange_rate", Decimal("19.5000"))
        summary = QLabel(
            f"Jemi sklad bahasy (kurs {rate:.2f}): "
            f"<b>${money_str(stock_val['total_in_usd'])} USD</b>  •  "
            f"<b>{money_str(stock_val['total_in_tmt'])} TMT</b>   |   "
            f"Enjam (IMEI): <b>{stock_val['devices_count']}</b>  •  "
            f"Aksessuar (sany): <b>{stock_val['accessories_count']}</b>"
        )
        summary.setObjectName("mutedText")
        summary.setWordWrap(True)
        root.addWidget(summary)

        rows = stock_val.get("by_category") or []
        table = QTableWidget(len(rows), 8)
        table.setHorizontalHeaderLabels([
            "Kategoriýa",
            "Görnüş",
            "IMEI enjam",
            "Ştuk (sany)",
            "USD baha",
            "TMT baha",
            "Jemi ($ USD)",
            "Jemi (TMT)",
        ])
        configure_table(table, stretch_col=0, row_height=42)
        for col, width in ((1, 75), (2, 95), (3, 95), (4, 105), (5, 110), (6, 115), (7, 135)):
            table.setColumnWidth(col, width)

        for r, entry in enumerate(rows):
            vals = [
                entry["category_name"],
                str(entry["products_count"]),
                str(entry["devices_count"]),
                str(entry["accessories_count"]),
                f"${money_str(entry['usd_native'])}",
                f"{money_str(entry['tmt_native'])} m.",
                f"${money_str(entry['total_in_usd'])}",
                f"{money_str(entry['total_in_tmt'])} m.",
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c >= 1:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c in (6, 7):
                    cell.setForeground(QColor(theme.BLUE))
                table.setItem(r, c, cell)
        root.addWidget(table, 1)

        footer = QHBoxLayout()
        footer.addStretch()
        close_btn = make_button("Ýap", "primary")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(close_btn)
        root.addLayout(footer)
        configure_dialog_buttons(self, close_btn, close_btn)


class LowStockDialog(QDialog):
    """Интерактивное окно всех товаров с низким остатком (название, категория, бренд/модель)."""

    def __init__(self, low_stock_items: list[dict], parent=None) -> None:
        super().__init__(parent)
        self.navigate_target: str | None = None
        self.setWindowTitle(f"Skladda az galan harytlar ({len(low_stock_items)})")
        self.setMinimumSize(820, 460)
        self.setStyleSheet(theme.STYLE)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)

        title = QLabel(f"Az galyndyly harytlar ({len(low_stock_items)} görnüş)")
        title.setObjectName("pageTitle")
        root.addWidget(title)

        sub = QLabel(
            "Aşakdaky harytlaryň galyndysy bellenen iň az çäkden pes ýa-da deň. "
            "Üstüni ýetirmek üçin «Alyş et» düwmesine basyň."
        )
        sub.setObjectName("mutedText")
        sub.setWordWrap(True)
        root.addWidget(sub)

        table = QTableWidget(len(low_stock_items), 6)
        table.setHorizontalHeaderLabels([
            "Harydyň ady",
            "Kategoriýa",
            "Brend / Model",
            "Skladda",
            "Iň az galyndy",
            "Ýetmeýän",
        ])
        configure_table(table, stretch_col=[0, 2], row_height=42)
        for col, width in ((1, 130), (3, 100), (4, 125), (5, 105)):
            table.setColumnWidth(col, width)

        for r, item in enumerate(low_stock_items):
            bm = " / ".join(filter(None, [item.get("brand", ""), item.get("model", "")])) or "—"
            vals = [
                item["name"],
                item.get("category", "—"),
                bm,
                f"{item['stock_quantity']} sany",
                f"{item['min_stock_quantity']} sany",
                f"+{item['deficit']} sany" if item["deficit"] > 0 else "Çäk boýunça",
            ]
            for c, val in enumerate(vals):
                cell = QTableWidgetItem(val)
                if c >= 3:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                if c == 3:
                    cell.setForeground(
                        QColor(theme.RED if item["stock_quantity"] == 0 else theme.ACCENT)
                    )
                table.setItem(r, c, cell)
        root.addWidget(table, 1)

        footer = QHBoxLayout()
        stock_btn = make_button("Harytlar we sklad →")
        stock_btn.clicked.connect(lambda: self._go("Harytlar we sklad"))
        footer.addWidget(stock_btn)
        footer.addStretch()
        buy_btn = make_button("Alyş et →", "primary")
        buy_btn.clicked.connect(lambda: self._go("Alyşlar"))
        close_btn = make_button("Ýap")
        close_btn.clicked.connect(self.accept)
        footer.addWidget(buy_btn)
        footer.addWidget(close_btn)
        root.addLayout(footer)
        configure_dialog_buttons(self, buy_btn, close_btn)

    def _go(self, page_title: str) -> None:
        self.navigate_target = page_title
        self.accept()
