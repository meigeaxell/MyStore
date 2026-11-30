"""Единая переиспользуемая форма полей телефона (IMEI) для закупок, склада и очереди приёмки."""
from __future__ import annotations

from decimal import Decimal

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QCompleter,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)
from sqlalchemy.exc import SQLAlchemyError

from app.repositories.product_repository import list_distinct_phone_models
from app.services.mobile_protocol import validate_imei_luhn
from app.services.settings_service import SettingsService
from app.ui import theme
from app.ui.widgets import style_combo

PHONE_SOURCES: list[tuple[str, str]] = [
    ("Üpjün ediji", "supplier"),
    ("Müşderi (B/U satyn alma)", "buyback"),
    ("Trade-in (Çalyşyk)", "trade_in"),
    ("Başlangyç galyndy", "initial_stock"),
]


def format_phone_spec(
    memory: str | None = None,
    color: str | None = None,
    battery_health: str | None = None,
    cosmetic_condition: str | None = None,
) -> str:
    """Собирает краткую строку характеристик телефона (256GB • Black • Bat: 91%)."""
    parts: list[str] = []
    if memory and str(memory).strip():
        parts.append(str(memory).strip())
    if color and str(color).strip():
        parts.append(str(color).strip())
    if battery_health and str(battery_health).strip():
        bh = str(battery_health).strip()
        parts.append(bh if bh.lower().startswith("bat") else f"Bat: {bh}")
    if cosmetic_condition and str(cosmetic_condition).strip():
        parts.append(str(cosmetic_condition).strip())
    return " • ".join(parts)


def apply_phone_category_badge(badge: QLabel, is_used: bool) -> None:
    """Оформляет бейдж автоматической системной категории телефона (Täze / B/U)."""
    if is_used:
        badge.setText("Kategoriýa: Telefon B/U")
        badge.setStyleSheet(
            f"background: {theme.ACCENT_BG}; color: {theme.ACCENT}; "
            f"border: 1px solid {theme.ACCENT}; border-radius: 8px; "
            "padding: 5px 10px; font-weight: 700; font-size: 9pt;"
        )
    else:
        badge.setText("Kategoriýa: Telefon Täze")
        badge.setStyleSheet(
            f"background: #E7F6EC; color: {theme.GREEN}; "
            f"border: 1px solid {theme.GREEN}; border-radius: 8px; "
            "padding: 5px 10px; font-weight: 700; font-size: 9pt;"
        )


class PhoneFieldsForm(QWidget):
    """Единая форма полей телефона: Model, Memory/Color, IMEI1 (Luhn), IMEI2/SN, Condition + B/U, Cost, Notes."""

    def __init__(
        self,
        *,
        show_model: bool = True,
        show_category_badge: bool = True,
        show_currency_and_rate: bool = True,
        fixed_currency: str | None = None,
        show_source: bool = False,
        show_notes: bool = True,
        default_condition: str = "new",
        default_rate: Decimal | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._show_category_badge = show_category_badge
        self._fixed_currency = (fixed_currency or "").strip().upper() or None

        form = QFormLayout(self)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(10)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.form_layout = form

        # Model + completer
        self.model_input = QLineEdit()
        self.model_input.setMinimumHeight(36)
        self.model_input.setPlaceholderText("Mysal: iPhone 15 Pro Max, Samsung S24 Ultra, Redmi Note 14...")
        self.refresh_model_completer()
        if show_model:
            form.addRow("Model *:", self.model_input)

        # Memory + Color
        spec_row = QHBoxLayout()
        spec_row.setSpacing(8)
        self.memory_input = style_combo(QComboBox())
        self.memory_input.setEditable(True)
        self.memory_input.setMinimumHeight(36)
        self.memory_input.addItems(["", "64GB", "128GB", "256GB", "512GB", "1TB"])
        if self.memory_input.lineEdit():
            self.memory_input.lineEdit().setPlaceholderText("Ýat (256GB)")
        self.color_input = QLineEdit()
        self.color_input.setMinimumHeight(36)
        self.color_input.setPlaceholderText("Reňk (Black, Titanium...)")
        spec_row.addWidget(self.memory_input, 1)
        spec_row.addWidget(self.color_input, 1)
        if show_model:
            form.addRow("Ýat / Reňk:", spec_row)

        # Condition + optional category badge
        cond_row = QHBoxLayout()
        cond_row.setSpacing(10)
        self.condition_combo = style_combo(QComboBox())
        self.condition_combo.setMinimumHeight(36)
        self.condition_combo.addItem("Täze", "new")
        self.condition_combo.addItem("B/U (Ulanylan)", "used")
        if default_condition == "used":
            self.condition_combo.setCurrentIndex(1)
        self.condition_combo.currentIndexChanged.connect(self.sync_condition_ui)
        self.category_badge = QLabel()
        self.category_badge.setVisible(show_category_badge)
        cond_row.addWidget(self.condition_combo, 1 if show_category_badge else 0)
        if show_category_badge:
            cond_row.addWidget(self.category_badge)
        form.addRow("Ýagdaýy:", cond_row)

        # Conditional B/U row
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
        used_row.addWidget(self.cosmetic_input, 2)
        self.used_row_label = QLabel("B/U maglumat:")
        form.addRow(self.used_row_label, self.used_row_widget)

        # IMEI 1 + live Luhn badge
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
        form.addRow("IMEI 1 *:", imei1_box)

        # IMEI 2 / S/N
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
        form.addRow("IMEI 2 / S/N:", opt_ids)

        # Cost (+ optional Currency / Rate / Source)
        cost_row = QHBoxLayout()
        cost_row.setSpacing(8)
        self.cost_spin = QDoubleSpinBox()
        self.cost_spin.setMinimumHeight(36)
        self.cost_spin.setRange(0.0, 10_000_000.0)
        self.cost_spin.setDecimals(2)
        if self._fixed_currency:
            self.cost_spin.setSuffix(f" {self._fixed_currency}")
        cost_row.addWidget(self.cost_spin, 1)

        self.currency_combo = style_combo(QComboBox())
        self.currency_combo.setMinimumHeight(36)
        self.currency_combo.addItems(["USD", "TMT"])
        self.currency_combo.setFixedWidth(92)
        if self._fixed_currency in ("USD", "TMT"):
            self.currency_combo.setCurrentText(self._fixed_currency)

        self.rate_spin = QDoubleSpinBox()
        self.rate_spin.setMinimumHeight(36)
        self.rate_spin.setRange(0.0001, 100_000.0)
        self.rate_spin.setDecimals(4)
        self.rate_spin.setValue(
            float(default_rate if default_rate is not None else SettingsService.get_default_exchange_rate())
        )

        self.source_combo = style_combo(QComboBox())
        self.source_combo.setMinimumHeight(36)
        for lbl, code in PHONE_SOURCES:
            self.source_combo.addItem(lbl, code)
        if default_condition == "used":
            self.source_combo.setCurrentIndex(1)

        if show_currency_and_rate:
            cost_row.addWidget(self.currency_combo)
            cost_row.addWidget(QLabel("Kurs:"))
            cost_row.addWidget(self.rate_spin)
        if show_source:
            cost_row.addWidget(QLabel("Çeşme:"))
            cost_row.addWidget(self.source_combo, 1)

        cost_lbl = f"Öz bahasy ({self._fixed_currency}):" if self._fixed_currency else "Öz bahasy:"
        form.addRow(cost_lbl, cost_row)

        self.notes_input = QLineEdit()
        self.notes_input.setMinimumHeight(36)
        self.notes_input.setPlaceholderText("Goşmaça bellik (komplekt, guty, kepillik...)")
        if show_notes:
            form.addRow("Bellik:", self.notes_input)

        self.sync_condition_ui()

    def refresh_model_completer(self) -> None:
        try:
            models = list_distinct_phone_models()
        except SQLAlchemyError:
            models = []
        if models:
            completer = QCompleter(models, self.model_input)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            self.model_input.setCompleter(completer)

    def sync_condition_ui(self) -> None:
        is_used = self.condition_combo.currentData() == "used"
        self.used_row_label.setVisible(is_used)
        self.used_row_widget.setVisible(is_used)
        if self._show_category_badge:
            apply_phone_category_badge(self.category_badge, is_used)

    def _update_imei_hint(self, text: str) -> None:
        s = text.strip()
        if not s:
            self.imei_hint.setVisible(False)
            return
        self.imei_hint.setVisible(True)
        if s.isdigit() and len(s) == 15:
            if validate_imei_luhn(s):
                self.imei_hint.setText("15 san • Luhn barlagy dogry")
                self.imei_hint.setStyleSheet(f"font-size: 8.2pt; font-weight: 600; color: {theme.GREEN};")
            else:
                self.imei_hint.setText("15 san • Luhn barlagy gabat gelmedi (sanlary barlaň)")
                self.imei_hint.setStyleSheet(f"font-size: 8.2pt; font-weight: 600; color: {theme.WARN_TEXT};")
        else:
            self.imei_hint.setText(f"Uzynlygy: {len(s)} nyşan (adatça 15 san)")
            self.imei_hint.setStyleSheet(f"font-size: 8.2pt; color: {theme.MUTED};")

    def get_values(self) -> dict:
        cond = self.condition_combo.currentData() or "new"
        is_used = cond == "used"
        memory = self.memory_input.currentText().strip() or None
        color = self.color_input.text().strip() or None
        battery = self.battery_input.text().strip() or None if is_used else None
        cosmetic = self.cosmetic_input.text().strip() or None if is_used else None
        return {
            "model_name": self.model_input.text().strip(),
            "memory": memory,
            "color": color,
            "condition": cond,
            "battery_health": battery,
            "cosmetic_condition": cosmetic,
            "imei1": self.imei1_input.text().strip(),
            "imei2": self.imei2_input.text().strip() or None,
            "serial_number": self.sn_input.text().strip() or None,
            "unit_cost": Decimal(f"{self.cost_spin.value():.2f}"),
            "currency": self._fixed_currency or self.currency_combo.currentText().strip().upper() or "USD",
            "exchange_rate": Decimal(f"{self.rate_spin.value():.4f}"),
            "acquisition_source": self.source_combo.currentData() or None,
            "notes": self.notes_input.text().strip() or None,
            "spec_summary": format_phone_spec(memory, color, battery, cosmetic),
        }

    def clear_fields(self, *, keep_model: bool = False) -> None:
        if not keep_model:
            self.model_input.clear()
            self.memory_input.setCurrentText("")
            self.color_input.clear()
            self.cost_spin.setValue(0.0)
        self.imei1_input.clear()
        self.imei2_input.clear()
        self.sn_input.clear()
        self.battery_input.clear()
        self.cosmetic_input.clear()
        self.notes_input.clear()
