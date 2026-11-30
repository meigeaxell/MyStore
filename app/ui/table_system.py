"""Единая система таблиц MobileStore: полноэкранный режим (F11), копирование Ctrl+C,
CSV-экспорт, контекстное меню и панель группового управления BulkActionBar."""

from __future__ import annotations

import csv
import weakref
from collections.abc import Callable
from decimal import Decimal, InvalidOperation

from PySide6.QtCore import QEvent, QObject, Qt, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QBoxLayout,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from app.ui import theme
from app.ui.icons import make_icon


def _table_headers(view: QTableWidget | QTreeWidget) -> list[str]:
    if isinstance(view, QTableWidget):
        return [
            (view.horizontalHeaderItem(c).text() if view.horizontalHeaderItem(c) else f"Col {c + 1}").strip()
            for c in range(view.columnCount())
        ]
    hdr = view.headerItem()
    return [
        (hdr.text(c) if hdr is not None else f"Col {c + 1}").strip()
        for c in range(view.columnCount())
    ]


def _extract_rows(view: QTableWidget | QTreeWidget, selected_only: bool = False) -> list[list[str]]:
    rows: list[list[str]] = []
    cols = view.columnCount()
    if isinstance(view, QTableWidget):
        if selected_only:
            indices = sorted({idx.row() for idx in view.selectionModel().selectedRows()})
            if not indices:
                indices = sorted({idx.row() for idx in view.selectedIndexes()})
        else:
            indices = [r for r in range(view.rowCount()) if not view.isRowHidden(r)]
        for r in indices:
            vals = []
            for c in range(cols):
                if view.isColumnHidden(c):
                    continue
                it = view.item(r, c)
                vals.append(it.text().strip() if it is not None else "")
            rows.append(vals)
    else:
        if selected_only:
            items = list(view.selectedItems())
        else:
            items = []

            def _walk(item) -> None:
                if item.isHidden():
                    return
                items.append(item)
                for i in range(item.childCount()):
                    _walk(item.child(i))

            for i in range(view.topLevelItemCount()):
                _walk(view.topLevelItem(i))
        for it in items:
            vals = [it.text(c).strip() for c in range(cols) if not view.isColumnHidden(c)]
            rows.append(vals)
    return rows


def copy_table_selection(view: QTableWidget | QTreeWidget) -> int:
    """Копирует выделенные строки (TSV, удобно для Excel/Sheets). Возвращает число строк."""
    rows = _extract_rows(view, selected_only=True)
    if not rows:
        return 0
    tsv = "\n".join("\t".join(r) for r in rows)
    cb = QApplication.clipboard()
    if cb is not None:
        cb.setText(tsv)
    return len(rows)


def export_table_to_csv(
    view: QTableWidget | QTreeWidget,
    parent: QWidget | None = None,
    selected_only: bool = False,
    default_name: str = "mobilestore_table.csv",
) -> bool:
    """Экспортирует видимые или выделенные строки таблицы в CSV (UTF-8 BOM)."""
    headers = [h for c, h in enumerate(_table_headers(view)) if not view.isColumnHidden(c)]
    rows = _extract_rows(view, selected_only=selected_only)
    if not rows:
        return False
    file_path, _ = QFileDialog.getSaveFileName(
        parent or view,
        "CSV faýly ýatda sakla",
        default_name,
        "CSV Files (*.csv)",
    )
    if not file_path:
        return False
    try:
        with open(file_path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f, delimiter=";")
            writer.writerow(headers)
            writer.writerows(rows)
    except OSError as err:
        from PySide6.QtWidgets import QMessageBox

        QMessageBox.warning(parent or view, "Eksport ýalňyşlygy", f"CSV faýly ýatda saklap bolmady:\n{err}")
        return False
    return True


def _parse_numeric_cell(text: str) -> Decimal | None:
    s = (text or "").strip()
    if not s or s in ("—", "-", "0"):
        return None
    for tok in ("TMT", "USD", "$", "m.", "sany", "%", "+", " "):
        s = s.replace(tok, "")
    s = s.replace("−", "-").replace(",", "")
    if not s:
        return None
    try:
        return Decimal(s)
    except InvalidOperation:
        return None


def summarize_selected_rows(view: QTableWidget | QTreeWidget) -> tuple[int, str]:
    """Возвращает (кол-во выделенных строк, строку статуса с автоподсчётом суммы при наличии)."""
    if isinstance(view, QTableWidget):
        row_ids = sorted({idx.row() for idx in view.selectionModel().selectedRows()})
        if not row_ids:
            row_ids = sorted({idx.row() for idx in view.selectedIndexes()})
        cnt = len(row_ids)
        if cnt < 2:
            return cnt, ""
        # Подсчёт последней числовой колонки (обычно «Jemi» / «Peýda» / «Galan bergi»)
        headers = _table_headers(view)
        num_parts: list[str] = []
        for c in range(view.columnCount()):
            h_low = headers[c].lower()
            if not any(k in h_low for k in ("jemi", "peýda", "bergi", "tölendi", "baha", "girdeji", "çykdajy")):
                continue
            col_sum = Decimal("0.00")
            parsed_any = False
            for r in row_ids:
                it = view.item(r, c)
                val = _parse_numeric_cell(it.text() if it else "")
                if val is not None:
                    col_sum += val
                    parsed_any = True
            if parsed_any:
                num_parts.append(f"{headers[c]}: {col_sum:,.2f}")
        extra = f"  •  {'  |  '.join(num_parts[:2])}" if num_parts else ""
        return cnt, f"Saýlandy: {cnt}{extra}"
    items = list(view.selectedItems())
    return len(items), f"Saýlandy: {len(items)}" if len(items) >= 2 else ""


class FullscreenTableDialog(QDialog):
    """Универсальный полноэкранный просмотр любой таблицы приложения (живой reparent без потери событий)."""

    def __init__(
        self,
        view: QTableWidget | QTreeWidget,
        title: str = "Tablisa — Doly ekran",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent or view.window())
        self._view = view
        self._restored = False
        self._has_active_filter = False
        self._orig_parent = view.parentWidget()
        self._orig_layout: QLayout | None = None
        self._orig_index: int = -1
        self._orig_stretch: int = 0
        self._orig_grid_pos: tuple[int, int, int, int] | None = None
        self._orig_splitter: QSplitter | None = None
        self._orig_min_h: int = view.minimumHeight()

        self._detach_from_origin()

        self.setWindowTitle(title)
        self.setStyleSheet(theme.STYLE)
        self.setWindowFlags(
            self.windowFlags()
            | Qt.WindowType.WindowMaximizeButtonHint
            | Qt.WindowType.WindowCloseButtonHint
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(10)

        # Header bar
        head = QHBoxLayout()
        head.setSpacing(10)

        lbl = QLabel(title)
        lbl.setObjectName("pageTitle")
        head.addWidget(lbl)

        self._filter_input = QLineEdit()
        self._filter_input.setPlaceholderText("Tablisanyň içinde çalt süzgüç (ähli sütünler boýunça)...")
        self._filter_input.setClearButtonEnabled(True)
        self._filter_input.setFixedHeight(36)
        self._filter_input.textChanged.connect(self._apply_filter)
        head.addWidget(self._filter_input, 1)

        copy_btn = QPushButton("Göçür (Ctrl+C)")
        copy_btn.setFixedHeight(36)
        copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        copy_btn.clicked.connect(self._copy_sel)
        head.addWidget(copy_btn)

        csv_btn = QPushButton("CSV eksport")
        csv_btn.setFixedHeight(36)
        csv_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        csv_btn.clicked.connect(lambda: export_table_to_csv(self._view, self))
        head.addWidget(csv_btn)

        close_btn = QPushButton("Ýap (Esc)")
        close_btn.setObjectName("primaryBtn")
        close_btn.setFixedHeight(36)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.accept)
        head.addWidget(close_btn)
        root.addLayout(head)

        # Host the live table
        self._view.setMinimumHeight(200)
        root.addWidget(self._view, 1)

        # Footer summary bar
        foot = QHBoxLayout()
        self._summary_lbl = QLabel("")
        self._summary_lbl.setStyleSheet(f"color: {theme.MUTED}; font-size: 9pt; font-weight: 600;")
        foot.addWidget(self._summary_lbl, 1)

        hint = QLabel("Esc ýa-da F11 — adaty görnüşe gaýtmak  •  Ctrl+C — saýlananlary göçürmek")
        hint.setObjectName("mutedText")
        foot.addWidget(hint)
        root.addLayout(foot)

        self._sel_conn = self._view.itemSelectionChanged.connect(self._update_summary)
        QShortcut(QKeySequence("F11"), self, activated=self.accept)

        # Hide floating expand button while in fullscreen
        overlay_btn = getattr(self._view, "_fullscreen_overlay_btn", None)
        if overlay_btn is not None:
            overlay_btn.hide()

        self._update_summary()
        self.showMaximized()

    def _detach_from_origin(self) -> None:
        parent = self._orig_parent
        if parent is None:
            return
        if isinstance(parent, QSplitter):
            self._orig_splitter = parent
            self._orig_index = parent.indexOf(self._view)
            return
        lay = parent.layout()
        if lay is None:
            return
        idx = lay.indexOf(self._view)
        if idx < 0:
            return
        self._orig_layout = lay
        self._orig_index = idx
        if isinstance(lay, QGridLayout):
            self._orig_grid_pos = lay.getItemPosition(idx)
        elif isinstance(lay, QBoxLayout):
            self._orig_stretch = lay.stretch(idx)
        lay.removeWidget(self._view)

    def _restore_to_origin(self) -> None:
        if self._restored:
            return
        self._restored = True
        # Clear any temporary fullscreen row filter before returning
        if self._has_active_filter or self._filter_input.text():
            self._apply_filter("")
        try:
            self._view.itemSelectionChanged.disconnect(self._update_summary)
        except (RuntimeError, TypeError):
            pass

        self._view.setMinimumHeight(self._orig_min_h)
        if self._orig_splitter is not None:
            self._orig_splitter.insertWidget(max(0, self._orig_index), self._view)
        elif self._orig_layout is not None:
            if isinstance(self._orig_layout, QGridLayout) and self._orig_grid_pos is not None:
                r, c, rs, cs = self._orig_grid_pos
                self._orig_layout.addWidget(self._view, r, c, rs, cs)
            elif isinstance(self._orig_layout, QBoxLayout):
                self._orig_layout.insertWidget(max(0, self._orig_index), self._view, self._orig_stretch)
            else:
                self._orig_layout.addWidget(self._view)
        elif self._orig_parent is not None:
            self._view.setParent(self._orig_parent)
        self._view.show()

        overlay_btn = getattr(self._view, "_fullscreen_overlay_btn", None)
        if overlay_btn is not None:
            overlay_btn.show()
            overlay_btn.raise_()

    def _apply_filter(self, text: str) -> None:
        q = (text or "").strip().lower()
        words = [w for w in q.split() if w]
        self._has_active_filter = bool(words)
        if isinstance(self._view, QTableWidget):
            cols = self._view.columnCount()
            for r in range(self._view.rowCount()):
                if not words:
                    self._view.setRowHidden(r, False)
                    continue
                hay = " ".join(
                    (self._view.item(r, c).text() if self._view.item(r, c) else "")
                    for c in range(cols)
                ).lower()
                self._view.setRowHidden(r, not all(w in hay for w in words))
        else:
            cols = self._view.columnCount()

            def _filter_tree_item(item) -> bool:
                child_vis = False
                for i in range(item.childCount()):
                    if _filter_tree_item(item.child(i)):
                        child_vis = True
                if not words:
                    item.setHidden(False)
                    return True
                hay = " ".join(item.text(c) for c in range(cols)).lower()
                self_match = all(w in hay for w in words)
                vis = self_match or child_vis
                item.setHidden(not vis)
                return vis

            for i in range(self._view.topLevelItemCount()):
                _filter_tree_item(self._view.topLevelItem(i))
        self._update_summary()

    def _copy_sel(self) -> None:
        cnt = copy_table_selection(self._view)
        if cnt > 0:
            self._summary_lbl.setText(f"✓ {cnt} setir göçürildi")

    def _update_summary(self) -> None:
        if isinstance(self._view, QTableWidget):
            total = self._view.rowCount()
            vis = sum(1 for r in range(total) if not self._view.isRowHidden(r))
            base = f"Setirler: {vis} / {total}"
        else:
            base = f"Bölümler: {self._view.topLevelItemCount()}"
        cnt, sel_txt = summarize_selected_rows(self._view)
        self._summary_lbl.setText(f"{base}   •   {sel_txt}" if cnt >= 2 else base)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            if self._filter_input.hasFocus() and self._filter_input.text():
                self._filter_input.clear()
                self._filter_input.clearFocus()
                return
            self.accept()
            return
        super().keyPressEvent(event)

    def done(self, result: int) -> None:
        self._restore_to_origin()
        super().done(result)

    def closeEvent(self, event) -> None:
        self._restore_to_origin()
        super().closeEvent(event)


class _TableOverlayFilter(QObject):
    """Позиционирует компактную кнопку «Doly ekran» в правом верхнем углу любой таблицы."""

    def __init__(self, view: QTableWidget | QTreeWidget, btn: QPushButton) -> None:
        super().__init__(view)
        self._view_ref = weakref.ref(view)
        self._btn = btn

    def reposition(self) -> None:
        view = self._view_ref()
        if view is None:
            return
        btn = self._btn
        # Помещаем кнопку в правый нижний угол таблицы, чтобы никогда не перекрывать заголовки столбцов
        vsb = view.verticalScrollBar()
        hsb = view.horizontalScrollBar()
        right_pad = (vsb.width() if vsb is not None and vsb.isVisible() else 0) + 8
        bottom_pad = (hsb.height() if hsb is not None and hsb.isVisible() else 0) + 8
        x = max(4, view.width() - btn.width() - right_pad)
        y = max(4, view.height() - btn.height() - bottom_pad)
        btn.move(x, y)
        btn.raise_()

    def eventFilter(self, watched, event) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show, QEvent.Type.LayoutRequest):
            self.reposition()
        return super().eventFilter(watched, event)


def open_table_fullscreen(view: QTableWidget | QTreeWidget, title: str | None = None) -> None:
    """Открывает указанную таблицу в полноэкранном окне."""
    if getattr(view, "_in_fullscreen_mode", False):
        return
    view._in_fullscreen_mode = True
    try:
        win_title = title or getattr(view, "_fullscreen_title", "") or "Tablisa — Doly ekran"
        dlg = FullscreenTableDialog(view, title=win_title, parent=view.window())
        dlg.exec()
    finally:
        view._in_fullscreen_mode = False


def attach_table_enhancements(
    view: QTableWidget | QTreeWidget,
    title: str = "Tablisa — Doly ekran",
    allow_multi_select: bool = True,
) -> None:
    """Подключает ко всем таблицам единую систему: кнопка Doly ekran, F11, Ctrl+C, CSV и контекстное меню."""
    if getattr(view, "_table_system_attached", False):
        if title:
            view._fullscreen_title = title
        return
    view._table_system_attached = True
    view._fullscreen_title = title

    if allow_multi_select and view.selectionMode() == QAbstractItemView.SelectionMode.SingleSelection:
        view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

    # Floating «Doly ekran» button inside the table top-right header corner
    btn = QPushButton(view)
    btn.setObjectName("tableFullscreenBtn")
    btn.setIcon(make_icon("export", theme.MUTED, 13))
    btn.setFixedSize(24, 24)
    btn.setAutoDefault(False)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setToolTip("Tablisany doly ekranda açmak (F11)")
    btn.setStyleSheet(
        f"QPushButton#tableFullscreenBtn {{ background: rgba(255,255,255,0.88); "
        f"border: 1px solid {theme.BORDER}; border-radius: 6px; padding: 0px; }}"
        f"QPushButton#tableFullscreenBtn:hover {{ background: {theme.ACCENT_BG}; "
        f"border-color: {theme.ACCENT}; }}"
    )
    view_ref = weakref.ref(view)
    btn.clicked.connect(lambda: open_table_fullscreen(view_ref()) if view_ref() is not None else None)
    view._fullscreen_overlay_btn = btn

    flt = _TableOverlayFilter(view, btn)
    view._fullscreen_overlay_filter = flt
    view.installEventFilter(flt)
    flt.reposition()

    # Keyboard shortcuts: F11 fullscreen, Ctrl+C copy selection
    sc_fs = QShortcut(QKeySequence("F11"), view)
    sc_fs.setContext(Qt.ShortcutContext.WidgetShortcut)
    sc_fs.activated.connect(lambda: open_table_fullscreen(view_ref()) if view_ref() is not None else None)

    sc_cp = QShortcut(QKeySequence.StandardKey.Copy, view)
    sc_cp.setContext(Qt.ShortcutContext.WidgetShortcut)
    sc_cp.activated.connect(lambda: copy_table_selection(view_ref()) if view_ref() is not None else None)

    # Unified right-click context menu on viewport (only if caller didn't set a custom one)
    if view.contextMenuPolicy() == Qt.ContextMenuPolicy.DefaultContextMenu:
        view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        def _show_ctx(pos, _ref=view_ref) -> None:
            v = _ref()
            if v is None:
                return
            menu = QMenu(v)
            act_fs = menu.addAction("Doly ekranda aç (F11)")
            act_fs.triggered.connect(lambda: open_table_fullscreen(v))
            menu.addSeparator()
            act_cp = menu.addAction("Saýlananlary göçür (Ctrl+C)")
            act_cp.triggered.connect(lambda: copy_table_selection(v))
            act_all = menu.addAction("Ählisini saýla (Ctrl+A)")
            act_all.triggered.connect(v.selectAll)
            menu.addSeparator()
            act_csv_all = menu.addAction("Ählisini CSV-e çykar…")
            act_csv_all.triggered.connect(lambda: export_table_to_csv(v, v.window(), selected_only=False))
            cnt, sum_txt = summarize_selected_rows(v)
            if cnt >= 1:
                act_csv_sel = menu.addAction(f"Saýlananlary ({cnt}) CSV-e çykar…")
                act_csv_sel.triggered.connect(lambda: export_table_to_csv(v, v.window(), selected_only=True))
            if sum_txt:
                menu.addSeparator()
                info_act = menu.addAction(sum_txt)
                info_act.setEnabled(False)
            menu.exec(v.viewport().mapToGlobal(pos))

        view.customContextMenuRequested.connect(_show_ctx)


class BulkActionBar(QFrame):
    """Всплывающая тёмная панель группового управления при выделении нескольких строк таблицы."""

    clearSelectionRequested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("bulkActionBar")
        self.setStyleSheet(
            f"QFrame#bulkActionBar {{ background: {theme.NAVY}; border-radius: 10px; }}"
        )
        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(14, 7, 12, 7)
        self._row.setSpacing(8)

        self._count_lbl = QLabel("Saýlandy: 0")
        self._count_lbl.setStyleSheet(
            f"color: {theme.WHITE}; font-weight: 700; font-size: 9pt; background: transparent;"
        )
        self._row.addWidget(self._count_lbl)

        self._buttons_box = QHBoxLayout()
        self._buttons_box.setSpacing(6)
        self._row.addLayout(self._buttons_box)
        self._row.addStretch(1)

        clear_btn = QPushButton("× Saýlamany aýyr")
        clear_btn.setAutoDefault(False)
        clear_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        clear_btn.setFixedHeight(28)
        clear_btn.setStyleSheet(
            "QPushButton { background: rgba(255,255,255,0.12); color: #E2E8F0; "
            "border: 0; border-radius: 7px; padding: 0 10px; font-size: 8.4pt; font-weight: 600; }"
            "QPushButton:hover { background: rgba(255,255,255,0.22); color: #FFFFFF; }"
        )
        clear_btn.clicked.connect(self.clearSelectionRequested.emit)
        self._row.addWidget(clear_btn)

        self.setVisible(False)

    def add_action(
        self,
        text: str,
        callback: Callable[[], None],
        tone: str = "default",
    ) -> QPushButton:
        btn = QPushButton(text)
        btn.setAutoDefault(False)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFixedHeight(28)
        if tone == "primary":
            btn.setStyleSheet(
                f"QPushButton {{ background: {theme.ACCENT}; color: {theme.WHITE}; border: 0; "
                "border-radius: 7px; padding: 0 12px; font-size: 8.5pt; font-weight: 700; }"
                f"QPushButton:hover {{ background: {theme.ACCENT_HOVER}; }}"
            )
        elif tone == "danger":
            btn.setStyleSheet(
                f"QPushButton {{ background: {theme.DANGER}; color: {theme.WHITE}; border: 0; "
                "border-radius: 7px; padding: 0 12px; font-size: 8.5pt; font-weight: 700; }"
                "QPushButton:hover { background: #B91C1C; }"
            )
        else:
            btn.setStyleSheet(
                "QPushButton { background: rgba(255,255,255,0.16); color: #FFFFFF; border: 0; "
                "border-radius: 7px; padding: 0 11px; font-size: 8.5pt; font-weight: 600; }"
                "QPushButton:hover { background: rgba(255,255,255,0.28); }"
            )
        btn.clicked.connect(callback)
        self._buttons_box.addWidget(btn)
        return btn

    def set_selection_count(self, count: int, extra_text: str = "", min_show: int = 2) -> None:
        if count >= min_show:
            lbl = f"Saýlandy: {count}  •  {extra_text}" if extra_text else f"Saýlandy: {count}"
            self._count_lbl.setText(lbl)
            self.setVisible(True)
        else:
            self.setVisible(False)
