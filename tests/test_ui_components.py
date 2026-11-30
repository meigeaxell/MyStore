"""Смоук-тест базовых компонентов дизайн-системы (offscreen)."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.ui import icons, theme
from app.ui.widgets import InlineAlert, make_button, make_icon_button


def _app():
    return QApplication.instance() or QApplication([])


def test_all_icons_render_non_empty():
    _app()
    keys = list(icons._SHAPES) + sorted(icons.NAV_KEYS)
    for key in keys:
        pm = icons.make_icon(key, theme.NAVY, 18).pixmap(18, 18)
        assert not pm.isNull(), key
        img = pm.toImage()
        assert any(
            img.pixelColor(x, y).alpha() > 0 for x in range(img.width()) for y in range(img.height())
        ), key


def test_icon_button_variants():
    _app()
    for variant in ("primary", "secondary", "danger", "success", "dark", "ghost", "link"):
        btn = make_icon_button("Test", "plus", variant)
        assert not btn.icon().isNull()
        plain = make_button("Test", variant)
        assert plain.objectName()
    assert make_icon_button("x", "plus", "primary", "sm").property("btnSize") == "sm"


def test_inline_alert():
    _app()
    alert = InlineAlert()
    alert.show_message("Bahasy pes", "warning")
    assert not alert.isHidden()
    alert.clear()
    assert alert.isHidden()


def test_table_layout_presets():
    _app()
    from PySide6.QtWidgets import QTableWidget

    from app.ui.widgets import apply_table_preset, configure_table

    tbl = QTableWidget(1, 3)
    tbl.setHorizontalHeaderLabels(["ID", "Ady", "Jemi"])
    configure_table(tbl, stretch_col=1)
    for mode in ("auto_fit", "wrap_full", "compact", "wide_scroll"):
        apply_table_preset(tbl, [1], 46, preset=mode)
    assert tbl.columnCount() == 3
