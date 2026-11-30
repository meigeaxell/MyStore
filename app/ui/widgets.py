"""Переиспользуемые виджеты: карточки, таблицы, кнопки, списки и график."""
import weakref
from decimal import Decimal, InvalidOperation
from typing import ClassVar

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeySequence,
    QPainter,
    QPalette,
    QPen,
    QShortcut,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app.ui import theme


def money_str(value) -> str:
    try:
        return f"{Decimal(str(value)):,.2f}"
    except (InvalidOperation, ValueError, TypeError):
        return "0.00"


def make_button(text: str, variant: str = "secondary") -> QPushButton:
    """Создаёт кнопку в едином стиле дизайн-системы MobileStore.

    variant: 'primary' | 'secondary' | 'danger' | 'dark' | 'success' | 'link'
    По умолчанию autoDefault=False, чтобы Enter в диалогах срабатывал строго на главной кнопке.
    """
    btn = QPushButton(text)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    btn.setAutoDefault(False)
    btn.setDefault(False)
    obj_map = {
        "primary": "primaryBtn",
        "secondary": "secondaryBtn",
        "danger": "dangerBtn",
        "dark": "darkBtn",
        "success": "successBtn",
        "link": "linkBtn",
        "ghost": "ghostBtn",
    }
    if variant in obj_map:
        btn.setObjectName(obj_map[variant])
    return btn


def configure_dialog_buttons(
    dialog: QDialog,
    primary_btn: QPushButton | None = None,
    cancel_btn: QPushButton | None = None,
) -> None:
    """Настраивает клавиатурное поведение диалога:

    - Снимает autoDefault/default со всех второстепенных кнопок.
    - Назначает единственной default-кнопкой главную цветную кнопку (primary_btn).
    - Привязывает Ctrl+Enter / Ctrl+Return к primary_btn (работает даже из QTextEdit и полей поиска).
    - Привязывает Esc к отмене (cancel_btn или dialog.reject).
    """
    for btn in dialog.findChildren(QPushButton):
        btn.setAutoDefault(False)
        btn.setDefault(False)

    if primary_btn is not None:
        primary_btn.setAutoDefault(True)
        primary_btn.setDefault(True)
        for seq in ("Ctrl+Return", "Ctrl+Enter"):
            sc = QShortcut(QKeySequence(seq), dialog)
            sc.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            sc.activated.connect(
                lambda b=primary_btn: b.click() if b.isEnabled() and b.isVisible() else None
            )

    if cancel_btn is not None:
        cancel_btn.setAutoDefault(False)
        cancel_btn.setDefault(False)


class ToastNotification(QFrame):
    """Неблокирующее всплывающее уведомление с автоисчезновением."""

    _active_toast: "ToastNotification | None" = None

    def __init__(
        self,
        parent: QWidget,
        message: str,
        kind: str = "success",
        duration_ms: int = 2800,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("toastNotification")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

        palettes = {
            "success": (theme.WHITE, theme.ACCENT, theme.ACCENT_HOVER, "check"),
            "info": (theme.WHITE, theme.ACCENT, theme.ACCENT_HOVER, "info"),
            "warning": (theme.WHITE, "#D97706", "#B45309", "warning"),
            "error": (theme.WHITE, theme.RED, "#C81E1E", "close"),
        }
        fg, bg, border, icon_key = palettes.get(kind, palettes["info"])

        self.setStyleSheet(
            f"QFrame#toastNotification {{ background: {bg}; border: 1px solid {border}; "
            f"border-radius: 10px; }}"
        )

        row = QHBoxLayout(self)
        row.setContentsMargins(16, 8, 18, 8)
        row.setSpacing(8)

        from app.ui.icons import make_icon

        icon_lbl = QLabel()
        icon_lbl.setFixedSize(16, 16)
        icon_lbl.setStyleSheet("background: transparent;")
        icon_lbl.setPixmap(make_icon(icon_key, fg, 16).pixmap(QSize(16, 16)))
        row.addWidget(icon_lbl)

        text_lbl = QLabel(message)
        text_lbl.setWordWrap(True)
        text_lbl.setMaximumWidth(460)
        text_lbl.setStyleSheet(f"color: {fg}; font-size: 9.5pt; font-weight: 600; background: transparent;")
        row.addWidget(text_lbl, 1)

        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(1.0)
        self.setGraphicsEffect(self._opacity)

        self._fade_anim: QPropertyAnimation | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._fade_out)
        self._duration_ms = max(1200, int(duration_ms))

    def mousePressEvent(self, event) -> None:
        self._timer.stop()
        self.close()
        super().mousePressEvent(event)

    def show_animated(self) -> None:
        self.adjustSize()
        parent = self.parentWidget()
        if parent is not None:
            pw = parent.width()
            # Центрируем по рабочей области (с учётом сайдбара, если это MainWindow)
            x = max(16, (pw - self.width()) // 2)
            y = 12
            self.move(x, y)
        self.show()
        self.raise_()
        self._timer.start(self._duration_ms)

    def _fade_out(self) -> None:
        anim = QPropertyAnimation(self._opacity, b"opacity", self)
        anim.setDuration(260)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(self.close)
        self._fade_anim = anim
        anim.start()


def show_toast(
    parent: QWidget | None,
    message: str,
    kind: str = "success",
    duration_ms: int = 2800,
) -> ToastNotification | None:
    """Показывает аккуратное всплывающее уведомление без блокировки экрана."""
    host = parent.window() if parent is not None else QApplication.activeWindow()
    if host is None:
        return None
    prev = ToastNotification._active_toast
    if _is_qt_alive(prev):
        try:
            prev.close()
        except RuntimeError:
            pass
    toast = ToastNotification(host, message, kind=kind, duration_ms=duration_ms)
    ToastNotification._active_toast = toast
    toast.show_animated()
    return toast


def style_combo(combo: QComboBox) -> QComboBox:
    """Настраивает всплывающий список QComboBox со строго непрозрачным белым фоном без наезда строк."""
    view = QListView(combo)
    view.setUniformItemSizes(True)
    view.setSpacing(0)
    view.setFrameShape(QFrame.Shape.NoFrame)
    view.setAutoFillBackground(True)
    combo.setView(view)

    container = view.window()
    container.setAutoFillBackground(True)
    container.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
    container.setStyleSheet(
        f"background-color: {theme.WHITE}; border: 1px solid #D0D5DD;"
    )

    pal = view.palette()
    pal.setColor(QPalette.ColorRole.Window, QColor(theme.WHITE))
    pal.setColor(QPalette.ColorRole.Base, QColor(theme.WHITE))
    pal.setColor(QPalette.ColorRole.AlternateBase, QColor(theme.WHITE))
    pal.setColor(QPalette.ColorRole.Text, QColor(theme.TEXT))
    pal.setColor(QPalette.ColorRole.WindowText, QColor(theme.TEXT))
    pal.setColor(QPalette.ColorRole.Highlight, QColor(theme.ACCENT_SOFT))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(theme.NAVY))
    container.setPalette(pal)
    view.setPalette(pal)
    return combo


_CONFIGURED_TABLES: list[tuple[weakref.ref, list[int] | None, int]] = []
_CACHED_TABLE_PRESET: str | None = None


def _is_qt_alive(obj) -> bool:
    if obj is None:
        return False
    try:
        from shiboken6 import isValid

        return bool(isValid(obj))
    except (ImportError, RuntimeError):
        return True


def _get_active_table_preset() -> str:
    global _CACHED_TABLE_PRESET
    if _CACHED_TABLE_PRESET is not None:
        return _CACHED_TABLE_PRESET
    try:
        from sqlalchemy.exc import SQLAlchemyError

        from app.services.settings_service import SettingsService

        _CACHED_TABLE_PRESET = SettingsService.get_table_layout_preset()
    except (ImportError, RuntimeError, ValueError, SQLAlchemyError):
        _CACHED_TABLE_PRESET = "auto_fit"
    return _CACHED_TABLE_PRESET


def apply_table_preset(
    table: QTableWidget,
    stretch_cols: list[int] | None = None,
    base_row_height: int = 46,
    preset: str | None = None,
) -> None:
    """Применяет выбранный шаблон построения таблицы (auto_fit | wrap_full | compact | wide_scroll)."""
    if not _is_qt_alive(table):
        return
    mode = preset or _get_active_table_preset()
    header = table.horizontalHeader()
    vheader = table.verticalHeader()
    col_count = table.columnCount()
    stretch_set = set(stretch_cols or [])

    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)

    if mode == "wide_scroll":
        table.setWordWrap(False)
        table.setTextElideMode(Qt.TextElideMode.ElideNone)
        header.setStretchLastSection(False)
        for col in range(col_count):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        vheader.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vheader.setDefaultSectionSize(max(38, min(base_row_height, 44)))
    elif mode == "wrap_full":
        table.setWordWrap(True)
        table.setTextElideMode(Qt.TextElideMode.ElideNone)
        header.setStretchLastSection(False)
        for col in range(col_count):
            if col in stretch_set:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
            else:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        # Фиксированная двухстрочная высота вместо ResizeToContents (исключает лаги Qt на больших таблицах)
        vheader.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vheader.setDefaultSectionSize(max(56, base_row_height + 12))
    elif mode == "compact":
        table.setWordWrap(False)
        table.setTextElideMode(Qt.TextElideMode.ElideRight)
        header.setStretchLastSection(False)
        for col in range(col_count):
            if col in stretch_set:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
            else:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        vheader.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vheader.setDefaultSectionSize(theme.ROW_H_COMPACT)
    else:
        # auto_fit (по умолчанию): быстрый фиксированный ритм строк + интерактивные колонки с авто-подбором
        table.setWordWrap(False)
        table.setTextElideMode(Qt.TextElideMode.ElideRight)
        header.setStretchLastSection(False)
        for col in range(col_count):
            if col in stretch_set:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
            else:
                header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        vheader.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        vheader.setDefaultSectionSize(base_row_height)

    _schedule_table_fit(table, mode, stretch_set)


def _schedule_table_fit(table: QTableWidget, mode: str, stretch_set: set[int]) -> None:
    if mode not in ("auto_fit", "wide_scroll"):
        return
    if getattr(table, "_fit_pending", False):
        return
    table._fit_pending = True
    t_ref = weakref.ref(table)

    def _run() -> None:
        t = t_ref()
        if not _is_qt_alive(t):
            return
        t._fit_pending = False
        _fit_table_after_data(t, mode, stretch_set)

    QTimer.singleShot(25, _run)


def _fit_table_after_data(table: QTableWidget, mode: str, stretch_set: set[int]) -> None:
    """Быстрый O(1) автоподбор ширины колонок по заголовку и первым 60 строкам (без тормозов на 5000+ строках)."""
    if not _is_qt_alive(table):
        return
    try:
        col_count = table.columnCount()
        row_count = table.rowCount()
        if col_count == 0 or row_count == 0:
            return
        max_w = 420 if mode == "wide_scroll" else 260
        sample_rows = min(row_count, 60)
        fm = QFontMetrics(table.font())
        hfm = QFontMetrics(table.horizontalHeader().font())
        for col in range(col_count):
            if (mode == "auto_fit" and col in stretch_set) or table.isColumnHidden(col):
                continue
            hdr_item = table.horizontalHeaderItem(col)
            best = hfm.horizontalAdvance(hdr_item.text()) + 28 if hdr_item else 54
            for r in range(sample_rows):
                it = table.item(r, col)
                if it is not None:
                    txt = it.text()
                    if txt:
                        w = fm.horizontalAdvance(txt) + 26
                        if w > best:
                            best = w
                            if best >= max_w:
                                break
            table.setColumnWidth(col, max(54, min(best, max_w)))
    except RuntimeError:
        pass


def apply_table_layout_preset_all(preset: str | None = None) -> None:
    """Мгновенно применяет шаблон таблиц ко всем открытым таблицам приложения."""
    global _CACHED_TABLE_PRESET
    if preset is not None:
        _CACHED_TABLE_PRESET = preset
    mode = preset or _get_active_table_preset()
    alive: list[tuple[weakref.ref, list[int] | None, int]] = []
    for ref, stretch_cols, base_h in _CONFIGURED_TABLES:
        tbl = ref()
        if _is_qt_alive(tbl):
            try:
                apply_table_preset(tbl, stretch_cols, base_h, preset=mode)
                alive.append((ref, stretch_cols, base_h))
            except RuntimeError:
                pass
    _CONFIGURED_TABLES[:] = alive


def configure_table(
    table: QTableWidget,
    stretch_col: int | list[int] | None = None,
    row_height: int = 46,
) -> None:
    """Применяет единые настройки и поведение таблицы MobileStore."""
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(row_height)
    cols: list[int] | None = None
    if stretch_col is not None:
        cols = [stretch_col] if isinstance(stretch_col, int) else list(stretch_col)
        cols = [c for c in cols if 0 <= c < table.columnCount()]

    apply_table_preset(table, cols, row_height)

    # Лёгкий дебаунс-автоподбор ширины колонок при загрузке данных (без SQLite-запросов)
    tbl_ref = weakref.ref(table)
    stretch_set = set(cols or [])

    def _on_data_changed(*_args, _ref=tbl_ref, _ss=stretch_set) -> None:
        t = _ref()
        if not _is_qt_alive(t):
            return
        mode = _get_active_table_preset()
        if mode in ("auto_fit", "wide_scroll"):
            _schedule_table_fit(t, mode, _ss)

    model = table.model()
    if model is not None:
        model.rowsInserted.connect(_on_data_changed)
        model.modelReset.connect(_on_data_changed)

    _CONFIGURED_TABLES.append((tbl_ref, cols, row_height))

    header = table.horizontalHeader()
    header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
    header.customContextMenuRequested.connect(
        lambda pos, _ref=tbl_ref: _show_header_column_menu(_ref(), pos) if _is_qt_alive(_ref()) else None
    )

    # Единая система таблиц: кнопка Doly ekran (F11), Ctrl+C, CSV и контекстное меню
    from app.ui.table_system import attach_table_enhancements

    attach_table_enhancements(table)


def _show_header_column_menu(table: QTableWidget, pos) -> None:
    """Контекстное меню заголовка таблицы для включения/скрытия колонок и автоподбора ширины."""
    menu = QMenu(table)
    fit_action = menu.addAction("Sütün giňliklerini awto-düz")
    fit_action.triggered.connect(lambda: table.resizeColumnsToContents())
    menu.addSeparator()
    visible_cnt = sum(not table.isColumnHidden(c) for c in range(table.columnCount()))
    for col in range(table.columnCount()):
        item = table.horizontalHeaderItem(col)
        title = (item.text() if item else "").strip() or f"Sütün {col + 1}"
        action = menu.addAction(title)
        action.setCheckable(True)
        is_vis = not table.isColumnHidden(col)
        action.setChecked(is_vis)
        if is_vis and visible_cnt <= 1:
            action.setEnabled(False)
        action.toggled.connect(
            lambda checked, c=col, t=table: t.setColumnHidden(c, not checked)
        )
    menu.exec(table.horizontalHeader().mapToGlobal(pos))


def make_stat_card(
    title: str,
    value_label: QLabel,
    color: str,
    subtitle: str = "",
    small_value: bool = False,
) -> "Card":
    """Создаёт компактную карточку показателя со значением и подписью."""
    card = Card(margins=(16, 12, 16, 12), spacing=4)
    title_lbl = QLabel(title)
    title_lbl.setObjectName("mutedText")
    font_size = "13.5pt" if small_value else "19pt"
    value_label.setStyleSheet(f"color: {color}; font-size: {font_size}; font-weight: 700;")
    card.body.addWidget(title_lbl)
    card.body.addWidget(value_label)
    if subtitle:
        sub_lbl = QLabel(subtitle)
        sub_lbl.setStyleSheet(f"color: {theme.MUTED}; font-size: 8.5pt;")
        card.body.addWidget(sub_lbl)
    return card


def shadow(widget: QWidget, blur: int = 18, y: int = 2, alpha: int = 18) -> None:
    fx = QGraphicsDropShadowEffect(widget)
    fx.setBlurRadius(blur)
    fx.setOffset(0, y)
    fx.setColor(QColor(16, 24, 40, alpha))
    widget.setGraphicsEffect(fx)


class Card(QFrame):
    """Белая карточка с мягкой тенью."""

    def __init__(self, margins=(20, 18, 20, 18), spacing=12) -> None:
        super().__init__()
        self.setObjectName("card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(*margins)
        self.body.setSpacing(spacing)
        shadow(self)


class ClickableCard(Card):
    """Интерактивная карточка, реагирующая на клик и наведение (например, «Çykdajylar» или «Simurg»)."""

    clicked = Signal()

    def __init__(self, margins=(16, 12, 16, 12), spacing=4) -> None:
        super().__init__(margins=margins, spacing=spacing)
        self.setObjectName("clickableCard")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event) -> None:
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
            event.accept()
            return
        super().keyPressEvent(event)



SEARCH_CARD_ROLE = Qt.ItemDataRole.UserRole + 21


class SearchResultDelegate(QStyledItemDelegate):
    """Отрисовывает аккуратные 2-строчные карточки результатов живого поиска
    с иконкой, категорией, статусом/остатком и себестоимостью."""

    ROW_HEIGHT = 56

    def sizeHint(self, option, index) -> QSize:
        return QSize(option.rect.width(), self.ROW_HEIGHT)

    def paint(self, painter: QPainter, option, index) -> None:
        meta = index.data(SEARCH_CARD_ROLE)
        if not isinstance(meta, dict):
            super().paint(painter, option, index)
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = option.rect
        is_selected = bool(option.state & QStyle.StateFlag.State_Selected)
        is_hovered = bool(option.state & QStyle.StateFlag.State_MouseOver)

        # Фон строки и разделитель
        if is_selected:
            bg = QColor(theme.ACCENT_BG)
        elif is_hovered:
            bg = QColor("#FFF8F1")
        elif index.row() % 2 == 1:
            bg = QColor("#FAFBFC")
        else:
            bg = QColor("#FFFFFF")

        painter.fillRect(rect, bg)

        if is_selected or is_hovered:
            accent_bar = QRectF(rect.left() + 2, rect.top() + 5, 3.5, rect.height() - 10)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(theme.ACCENT if is_selected else "#FDBA74"))
            painter.drawRoundedRect(accent_bar, 2, 2)

        painter.setPen(QPen(QColor("#EEF2F6"), 1))
        painter.drawLine(rect.left() + 12, rect.bottom(), rect.right() - 12, rect.bottom())

        # Левая векторная иконка-бейдж (без зависимости от emoji-шрифтов ОС)
        icon_kind = meta.get("icon_kind", "product")
        icon_styles = {
            "phone": ("#EFF6FF", "#BFDBFE", "#1D4ED8"),
            "imei": ("#EFF6FF", "#BFDBFE", "#1D4ED8"),
            "sale": ("#F1F5F9", "#CBD5E1", "#475569"),
            "product": ("#FFF3E6", "#FED7AA", "#C2410C"),
        }
        icon_bg, icon_border, icon_fg = icon_styles.get(icon_kind, icon_styles["product"])
        icon_rect = QRectF(rect.left() + 12, rect.top() + (rect.height() - 34) / 2, 34, 34)
        painter.setPen(QPen(QColor(icon_border), 1))
        painter.setBrush(QColor(icon_bg))
        painter.drawRoundedRect(icon_rect, 8, 8)

        cx = icon_rect.center().x()
        cy = icon_rect.center().y()
        painter.setPen(QPen(QColor(icon_fg), 1.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if icon_kind in ("phone", "imei"):
            painter.drawRoundedRect(QRectF(cx - 6, cy - 9, 12, 18), 2.5, 2.5)
            painter.drawLine(int(cx - 2), int(cy + 6), int(cx + 2), int(cy + 6))
        elif icon_kind == "sale":
            painter.drawRoundedRect(QRectF(cx - 6.5, cy - 8.5, 13, 17), 2.0, 2.0)
            painter.drawLine(int(cx - 3.5), int(cy - 3), int(cx + 3.5), int(cy - 3))
            painter.drawLine(int(cx - 3.5), int(cy + 0.5), int(cx + 3.5), int(cy + 0.5))
            painter.drawLine(int(cx - 3.5), int(cy + 4), int(cx + 1.5), int(cy + 4))
        else:
            # Коробка товара
            painter.drawRoundedRect(QRectF(cx - 7.5, cy - 6.5, 15, 13), 2.0, 2.0)
            painter.drawLine(int(cx - 7.5), int(cy - 2), int(cx + 7.5), int(cy - 2))
            painter.drawLine(int(cx), int(cy - 6.5), int(cx), int(cy - 2))

        content_left = int(icon_rect.right()) + 10
        content_right = rect.right() - 12

        # Верхняя строка: справа бейдж статуса/остатка + бейдж категории
        right_cursor = content_right
        badge_text = (meta.get("badge_text") or "").strip()
        badge_tone = meta.get("badge_tone", "green")
        tone_map = {
            "green": ("#E7F6EC", "#BBF7D0", "#15803D"),
            "blue": ("#EFF6FF", "#BFDBFE", "#1D4ED8"),
            "orange": ("#FFEDD5", "#FDBA74", "#C2410C"),
            "red": ("#FDECEA", "#FECACA", "#B42318"),
            "muted": ("#F1F5F9", "#E2E8F0", "#475569"),
        }

        badge_font = QFont(option.font)
        badge_font.setPointSizeF(8.3)
        badge_font.setBold(True)
        badge_fm = QFontMetrics(badge_font)

        if badge_text:
            b_bg, b_bd, b_fg = tone_map.get(badge_tone, tone_map["green"])
            bw = badge_fm.horizontalAdvance(badge_text) + 16
            bh = 20
            b_rect = QRectF(right_cursor - bw, rect.top() + 7, bw, bh)
            painter.setPen(QPen(QColor(b_bd), 1))
            painter.setBrush(QColor(b_bg))
            painter.drawRoundedRect(b_rect, 6, 6)
            painter.setFont(badge_font)
            painter.setPen(QColor(b_fg))
            painter.drawText(b_rect, Qt.AlignmentFlag.AlignCenter, badge_text)
            right_cursor = int(b_rect.left()) - 6

        cat_text = (meta.get("category") or "").strip()
        if cat_text and cat_text != "—":
            cw = min(160, badge_fm.horizontalAdvance(cat_text) + 16)
            ch = 20
            c_rect = QRectF(right_cursor - cw, rect.top() + 7, cw, ch)
            painter.setPen(QPen(QColor("#E2E8F0"), 1))
            painter.setBrush(QColor("#F8FAFC"))
            painter.drawRoundedRect(c_rect, 6, 6)
            painter.setFont(badge_font)
            painter.setPen(QColor("#334155"))
            elided_cat = badge_fm.elidedText(cat_text, Qt.TextElideMode.ElideRight, int(cw - 10))
            painter.drawText(c_rect, Qt.AlignmentFlag.AlignCenter, elided_cat)
            right_cursor = int(c_rect.left()) - 8

        # Верхняя строка: название товара (жирный NAVY)
        title_font = QFont(option.font)
        title_font.setPointSizeF(10.0)
        title_font.setBold(True)
        title_fm = QFontMetrics(title_font)
        title_w = max(40, right_cursor - content_left)
        title_str = title_fm.elidedText(
            str(meta.get("title") or ""),
            Qt.TextElideMode.ElideRight,
            title_w,
        )
        painter.setFont(title_font)
        painter.setPen(QColor(theme.NAVY))
        painter.drawText(
            QRectF(content_left, rect.top() + 6, title_w, 22),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            title_str,
        )

        # Нижняя строка: справа себестоимость / сумма
        cost_text = (meta.get("cost_text") or "").strip()
        sub_right = content_right
        if cost_text and cost_text != "—":
            cost_font = QFont(option.font)
            cost_font.setPointSizeF(8.8)
            cost_font.setBold(True)
            cost_fm = QFontMetrics(cost_font)
            cost_w = cost_fm.horizontalAdvance(cost_text) + 6
            painter.setFont(cost_font)
            painter.setPen(QColor("#0F172A"))
            painter.drawText(
                QRectF(content_right - cost_w, rect.top() + 30, cost_w, 20),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                cost_text,
            )
            sub_right = content_right - cost_w - 10

        # Нижняя строка: бренд / модель / IMEI (приглушённый)
        sub_font = QFont(option.font)
        sub_font.setPointSizeF(8.7)
        sub_font.setBold(False)
        sub_fm = QFontMetrics(sub_font)
        sub_w = max(40, sub_right - content_left)
        sub_str = sub_fm.elidedText(
            str(meta.get("subtitle") or ""),
            Qt.TextElideMode.ElideRight,
            sub_w,
        )
        painter.setFont(sub_font)
        painter.setPen(QColor(theme.MUTED))
        painter.drawText(
            QRectF(content_left, rect.top() + 30, sub_w, 20),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            sub_str,
        )

        painter.restore()


class SearchResultPopup(QListWidget):
    """Стилизованный, прокручиваемый выпадающий список результатов живого поиска
    в виде встроенного оверлея поверх окна (без багов фокуса/скролла QToolTip)."""

    def __init__(self, host_window: QWidget | None = None) -> None:
        super().__init__(host_window)
        self._anchor: QWidget | None = None
        self._app_filter_installed = False
        self.setObjectName("searchResultPopup")
        self.setItemDelegate(SearchResultDelegate(self))
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.verticalScrollBar().setSingleStep(18)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setStyleSheet(f"""
            QListWidget#searchResultPopup {{
                background: {theme.WHITE};
                border: 1.5px solid #D0D5DD;
                border-radius: 12px;
                padding: 4px;
                outline: none;
            }}
            QListWidget#searchResultPopup::item {{
                border: none;
                padding: 0px;
            }}
            QScrollBar:vertical {{
                background: #F8FAFC;
                width: 9px;
                margin: 4px 2px 4px 0px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical {{
                background: #CBD5E1;
                min-height: 28px;
                border-radius: 4px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {theme.ACCENT};
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
        """)
        shadow(self, blur=24, y=8, alpha=36)
        self.hide()

    def add_result_card(
        self,
        *,
        title: str,
        category: str,
        subtitle: str,
        cost_text: str,
        badge_text: str,
        badge_tone: str,
        icon_kind: str,
        payload: dict,
    ) -> QListWidgetItem:
        item = QListWidgetItem(title)
        item.setSizeHint(QSize(0, SearchResultDelegate.ROW_HEIGHT))
        item.setData(Qt.ItemDataRole.UserRole, payload)
        item.setData(
            SEARCH_CARD_ROLE,
            {
                "title": title,
                "category": category,
                "subtitle": subtitle,
                "cost_text": cost_text,
                "badge_text": badge_text,
                "badge_tone": badge_tone,
                "icon_kind": icon_kind,
            },
        )
        self.addItem(item)
        return item

    def show_below(self, anchor: QWidget, min_width: int = 640, max_height: int = 420) -> None:
        if self.count() == 0:
            self.hide()
            return
        self._anchor = anchor
        host = anchor.window()
        if host is not None and self.parentWidget() is not host:
            self.setParent(host)
        if host is None:
            return

        top_left = anchor.mapTo(host, QPoint(0, anchor.height() + 4))
        w = min(max(min_width, anchor.width()), max(360, host.width() - 28))
        x = max(14, min(top_left.x(), host.width() - w - 14))
        avail_h = max(140, host.height() - top_left.y() - 18)
        desired_h = self.count() * SearchResultDelegate.ROW_HEIGHT + 12
        h = min(max_height, avail_h, desired_h)

        self.setGeometry(x, top_left.y(), w, h)
        self.raise_()
        self.show()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        app = QApplication.instance()
        if app is not None and not self._app_filter_installed:
            app.installEventFilter(self)
            self._app_filter_installed = True

    def hideEvent(self, event) -> None:
        app = QApplication.instance()
        if app is not None and self._app_filter_installed:
            app.removeEventFilter(self)
            self._app_filter_installed = False
        super().hideEvent(event)

    def eventFilter(self, obj, event) -> bool:
        if self.isVisible():
            et = event.type()
            if et == QEvent.Type.MouseButtonPress and hasattr(event, "globalPosition"):
                gpos = event.globalPosition().toPoint()
                in_popup = self.rect().contains(self.mapFromGlobal(gpos))
                in_anchor = (
                    self._anchor is not None
                    and self._anchor.isVisible()
                    and self._anchor.rect().contains(self._anchor.mapFromGlobal(gpos))
                )
                if not in_popup and not in_anchor:
                    self.hide()
            elif et == QEvent.Type.WindowDeactivate and obj is self.window():
                self.hide()
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.hide()
            if self._anchor is not None:
                self._anchor.setFocus()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            cur = self.currentItem()
            if cur is not None:
                self.itemClicked.emit(cur)
                return
        super().keyPressEvent(event)

    def step_selection(self, delta: int) -> None:
        n = self.count()
        if n == 0:
            return
        cur = self.currentRow()
        if cur < 0:
            nxt = 0 if delta > 0 else n - 1
        else:
            nxt = max(0, min(n - 1, cur + delta))
        self.setCurrentRow(nxt)
        item = self.item(nxt)
        if item is not None:
            self.scrollToItem(item, QAbstractItemView.ScrollHint.EnsureVisible)

    def is_interacting(self) -> bool:
        if not self.isVisible():
            return False
        fw = QApplication.focusWidget()
        if fw is self or (fw is not None and self.isAncestorOf(fw)):
            return True
        if self.underMouse():
            return True
        sb = self.verticalScrollBar()
        return bool(sb is not None and (sb.underMouse() or sb.isSliderDown()))


# ---------------------------------------------------------------------------
# Базовые компоненты дизайн-системы (шаг 2). Старые классы выше не изменены.
# ---------------------------------------------------------------------------

_ICON_COLORS = {
    "primary": theme.WHITE,
    "success": theme.WHITE,
    "dark": theme.WHITE,
    "danger": theme.RED,
    "ghost": theme.TEXT_NAV,
    "secondary": theme.NAVY,
    "link": theme.ACCENT,
}


def make_icon_button(
    text: str,
    icon_key: str,
    variant: str = "secondary",
    size: str = "md",
) -> QPushButton:
    """Кнопка с векторной иконкой вместо эмодзи. size: 'sm' | 'md' | 'lg'."""
    from app.ui.icons import icon_size as _icon_size
    from app.ui.icons import make_icon

    btn = make_button(text, "secondary" if variant == "ghost" else variant)
    if variant == "ghost":
        btn.setObjectName("ghostBtn")
    if size in ("sm", "lg"):
        btn.setProperty("btnSize", size)
    px = 14 if size == "sm" else 20 if size == "lg" else 17
    btn.setIcon(make_icon(icon_key, _ICON_COLORS.get(variant, theme.NAVY), px))
    btn.setIconSize(_icon_size(px))
    return btn



class InlineAlert(QFrame):
    """Встроенное предупреждение (не модальное). tone = info | warning | danger.

    Используется вместо QMessageBox для некритичных предупреждений:
    скрыто по умолчанию, `show_message()` показывает, `clear()` прячет.
    """

    _ICONS: ClassVar[dict[str, str]] = {"info": "info", "warning": "warning", "danger": "warning"}
    _COLORS: ClassVar[dict[str, str]] = {"info": "#1D4ED8", "warning": "#B45309", "danger": theme.DANGER_TEXT}

    def __init__(self, tone: str = "warning") -> None:
        super().__init__()
        self.setObjectName("inlineAlert")
        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 10, 6)
        row.setSpacing(8)
        self._icon = QLabel()
        self._icon.setFixedSize(18, 18)
        self._text = QLabel()
        self._text.setObjectName("inlineAlertText")
        self._text.setWordWrap(True)
        row.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self._text, 1)
        self.set_tone(tone)
        self.hide()

    def set_tone(self, tone: str) -> None:
        from app.ui.icons import make_icon

        self._tone = tone
        self.setProperty("tone", tone)
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        color = self._COLORS.get(tone, theme.MUTED)
        self._icon.setPixmap(make_icon(self._ICONS.get(tone, "info"), color, 18).pixmap(QSize(18, 18)))

    def show_message(self, message: str, tone: str | None = None) -> None:
        if tone and tone != self._tone:
            self.set_tone(tone)
        self._text.setText(message)
        self.setVisible(bool(message))

    def clear(self) -> None:
        self._text.clear()
        self.hide()



NUM_ALIGN = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def align_numeric_columns(table: QTableWidget, cols: list[int] | tuple[int, ...]) -> None:
    """Выравнивает заголовки числовых/денежных колонок вправо (ячейки задаются через NUM_ALIGN)."""
    for col in cols:
        item = table.horizontalHeaderItem(col)
        if item is not None:
            item.setTextAlignment(NUM_ALIGN)
