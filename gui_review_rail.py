"""Numbered, paired thumbnails shared by acquisition and offline review."""
from collections import OrderedDict

from PySide6.QtCore import QEvent, QRect, Qt, Signal, QSignalBlocker
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QFrame, QHBoxLayout, QScrollArea,
                               QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from gui_records import REASONS, STATES
from gui_theme import ComboBox, button, label


def configure_jump(jump, size, total):
    """An open feeder has a navigable range but no denominator yet."""
    with QSignalBlocker(jump):
        jump.setSpecialValueText("" if size else "—")
        jump.setRange(1 if size else 0, size)
        jump.setSuffix(f" / {total}" if total else "")
        sample = f"{size}{jump.suffix()}"
        jump.setFixedWidth(max(66, jump.fontMetrics().horizontalAdvance(sample) + 16))


class _Thumbnail(QToolButton):
    """Draw an uncropped miniature and a separate state marker, also at high DPI."""
    def __init__(self, number):
        super().__init__()
        self.setObjectName(f"face{number}")
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Expanding)
        self.badge = ""

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        if self.underMouse() and self.isEnabled():
            painter.fillRect(self.rect(), QColor("#11164fc4"))
        if not self.isEnabled():
            painter.setOpacity(.45)
        box = self.rect().adjusted(6, 8, -6, -8)
        if not self.icon().isNull():
            pix = self.icon().pixmap(200, 200)
            size = pix.size().scaled(box.size(), Qt.KeepAspectRatio)
            box = QRect(0, 0, size.width(), size.height())
            box.moveCenter(self.rect().center())
            painter.setPen(QColor("#c8d0da"))
            painter.drawRect(box.adjusted(-1, -1, 0, 0))
            painter.drawPixmap(box, pix)
        else:
            painter.setPen(QColor("#526175"))
            painter.drawText(box, Qt.AlignCenter, self.text())
        if self.isChecked() or self.hasFocus():
            painter.setPen(QPen(QColor("#1454db" if self.isChecked() else "#84a6d9"), 2))
            painter.drawRect(box.adjusted(-2, -2, 2, 2))
        if self.badge:
            glyph, color = self.badge
            tag = QRect(box.right() - 11, box.top() - 4, 16, 16)
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.white)
            painter.setBrush(QColor(color))
            painter.drawRoundedRect(tag, 4, 4)
            font = painter.font()
            font.setPixelSize(12)
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(tag, Qt.AlignCenter, glyph)


class Rail(QFrame):
    faceRequested = Signal(int)
    filterChanged = Signal()

    def __init__(self, parent=None, *, progress=False):
        super().__init__(parent)
        self.progress = progress
        self.setObjectName("paperRail")
        self.setStyleSheet("""
            #paperRail { background:white; border-right:1px solid #cfd7e1; }
            #paperRail QPushButton { padding:0 3px; font-size:14px; font-weight:500; }
            #paperRail QPushButton:checked { background:#e5efff; color:#1649bc;
                border-color:transparent; font-weight:600; }
            #paperRail QComboBox { padding:0 3px; font-size:13px; background:white;
                border:1px solid transparent; color:#526175; }
            #paperRail QComboBox:hover, #paperRail QComboBox:focus { border-color:#b8c7db; }
            #paperRail QScrollArea, #thumbList { background:white; border:none; }
            #paperRail QScrollBar:vertical { width:6px; margin:0; background:white; }
            #paperRail QScrollBar::handle:vertical { background:#cbd4df; min-height:20px; border-radius:3px; }
            #paperRail QScrollBar::add-line:vertical, #paperRail QScrollBar::sub-line:vertical { height:0; }
            #paperRail QScrollBar::add-page:vertical, #paperRail QScrollBar::sub-page:vertical { background:white; }
            #paperRail QFrame#columns { border-bottom:1px solid #d8dfe8; }
            #paperRail QFrame#sheet { background:white; border-bottom:1px solid #e8ecf2; }
            #paperRail QFrame#sheet[selected="true"] { background:#e5efff; }
            #paperRail QFrame#sheet[selected="true"] QLabel { color:#134bc6; font-weight:650; }
        """)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        title = QHBoxLayout()
        title.setContentsMargins(10, 0, 8, 0)
        title.setSpacing(8)
        self.heading = label("原稿一覧", "heading")
        title.addWidget(self.heading)
        self.count = label("", "muted")
        title.addWidget(self.count)
        title.addStretch()
        self.category = ComboBox()
        self.category.setAccessibleName("指摘の種類")
        self.category.setToolTip("指摘の種類で絞り込む")
        self.category.addItem("種類", "")
        for key, (text, _) in REASONS.items():
            self.category.addItem(text, key)
        self.category.view().setMinimumWidth(154)
        self.category.setVisible(not progress)
        title.addWidget(self.category)
        layout.addLayout(title)
        tabs = QHBoxLayout()
        tabs.setContentsMargins(10, 0, 10, 0)
        tabs.setSpacing(6)
        self.group = QButtonGroup(self)
        self.all_button = button("すべて")
        self.only = button("要確認 0")
        self.only.setObjectName("onlyFlagged")
        self.only.setToolTip("未確認の指摘と保留・要再取込の面を表示します。確認方式は変わりません。")
        for tab, stretch in ((self.all_button, 4), (self.only, 5)):
            self.group.addButton(tab)
            tab.setCheckable(True)
            tab.setFixedHeight(30)
            tabs.addWidget(tab, stretch)
        layout.addLayout(tabs)
        self.columns = QFrame()
        self.columns.setObjectName("columns")
        self.columns.setToolTip("表・裏は転送順による仮表示です。")
        columns = QHBoxLayout(self.columns)
        columns.setContentsMargins(2, 0, 6, 0)
        columns.setSpacing(0)
        columns.addSpacing(28)
        for side in ("表", "裏"):
            columns.addWidget(label(side, "muted"), 1, Qt.AlignCenter)
        layout.addWidget(self.columns)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        container = QWidget()
        container.setObjectName("thumbList")
        self.thumbs, self.sheets = {}, []
        self._icons = OrderedDict()
        self._rows, self._matching = [], set()
        self.empty = label("該当する面はありません", "muted", container)
        self.empty.setAlignment(Qt.AlignCenter)
        self.scroll.setWidget(container)
        layout.addWidget(self.scroll, 1)
        self.set_compact(False)
        self.reset()
        self.scroll.viewport().installEventFilter(self)
        self.scroll.verticalScrollBar().valueChanged.connect(self._mount)
        self.only.toggled.connect(self._filter)
        self.category.currentIndexChanged.connect(self._filter)
        self.all_button.clicked.connect(lambda: self.category.setCurrentIndex(0))

    def set_compact(self, compact):
        self.setFixedWidth(174 if compact else 237)
        self.heading.setFixedHeight(35 if compact else 44)
        self.category.setFixedHeight(35 if compact else 28)
        self.columns.setFixedHeight(28 if compact else 34)
        self._row_height = 70 if compact else 84
        self._layout_rows()
        if self._matching:
            self.select(self._selected)
        self._title()

    def _title(self):
        active = bool(self.category.currentData())
        self.count.setVisible(self.progress or not active and self.width() > 190)
        self.heading.setVisible(not (active and self.width() < 190))
        self.category.setFixedWidth(130 if active else 60)
        self.category.setToolTip("指摘の種類　" + (self.category.currentText() if active else "すべて"))

    def reset(self):
        self._faces, self.matches, self._selected = {}, [], None
        self._rows, self._matching = [], set()
        self._icons.clear()
        self.count.clear()
        with QSignalBlocker(self.only), QSignalBlocker(self.category):
            self.all_button.setChecked(True)
            self.category.setCurrentIndex(0)
        self._title()
        self.only.setText("要確認 0")
        self.empty.hide()
        self.scroll.verticalScrollBar().setValue(0)
        self.scroll.widget().setMinimumHeight(0)
        for sheet in self.sheets:
            self._highlight(sheet, False)
            sheet.hide()
            for thumb in sheet.buttons:
                thumb.setIcon(QIcon())
                thumb.setText("未確定" if self.progress else "…")
                thumb.setToolTip("")
                thumb.setAccessibleName("")
                thumb.badge = ""
                thumb.setEnabled(False)
                thumb.setChecked(False)
                thumb.binding = None

    def _request(self, n):
        if n in self.thumbs and n in self._matching:
            self.thumbs[n].setChecked(n == self._selected)
            self.faceRequested.emit(n)

    def set_faces(self, faces):
        self._faces = {f["n"]: (f["raw"], f["png"], f["state"], dict(f["flags"])) for f in faces}
        self._filter(notify=False)

    def set_progress(self, size, raw, png, warnings):
        warning = {"warning": "指摘あり・照合画面で理由を確認"}
        self._faces = {n: (n in raw, n in png, "pending", warning if n in warnings else {})
                       for n in range(1, size + 1)}
        self._filter(notify=False)

    def _filter(self, *_, notify=True):
        self._title()
        criterion = self.category.currentData()
        issues = {n for n, (_, _, state, flags) in self._faces.items() if flags and state != "confirmed"}
        self.only.setText(f"要確認 {len(issues)}")
        only = self.only.isChecked()
        self.matches = [n for n in sorted(self._faces)
                        if (not only or n in issues)
                        and (not criterion or criterion in self._faces[n][3])]
        self._matching = set(self.matches)
        self._rows = list(dict.fromkeys((n + 1) // 2 for n in self.matches))
        self.empty.setText("該当する面はありません" if self._faces else
                           "受信待ち" if self.progress else "記録された面がありません")
        self.empty.setVisible(not self.matches)
        self._layout_rows()
        if notify:
            self.filterChanged.emit()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Resize and watched is self.scroll.viewport():
            self.select(self._selected)
        return super().eventFilter(watched, event)

    def _layout_rows(self):
        self.scroll.widget().setMinimumHeight(len(self._rows) * self._row_height)
        self._mount()

    def _new_row(self):
        pair = QFrame(self.scroll.widget())
        pair.setObjectName("sheet")
        self.sheets.append(pair)
        row = QHBoxLayout(pair)
        row.setContentsMargins(2, 0, 0, 0)
        row.setSpacing(0)
        pair.number = label("", "muted")
        pair.number.setFixedWidth(28)
        pair.number.setAlignment(Qt.AlignCenter)
        row.addWidget(pair.number)
        pair.buttons = [_Thumbnail(0), _Thumbnail(0)]
        for thumb in pair.buttons:
            policy = thumb.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            thumb.setSizePolicy(policy)
            thumb.binding = None
            thumb.clicked.connect(lambda _, t=thumb: self._request(t.face))
            row.addWidget(thumb, 1)

    def _mount(self):
        """Reuse a bounded set of paired buttons as the viewport moves."""
        area = self.scroll.viewport()
        self.empty.setGeometry(0, 0, area.width(), 52)
        height = self._row_height
        size = min(len(self._rows), max(20, area.height() // height + 4))
        first = max(0, min(len(self._rows) - size, self.scroll.verticalScrollBar().value() // height - 1))
        while len(self.sheets) < size:
            self._new_row()
        self.thumbs.clear()
        for i, pair in enumerate(self.sheets):
            if i >= size:
                pair.hide()
                continue
            sheet = self._rows[first + i]
            pair.setGeometry(0, (first + i) * height, area.width(), height)
            pair.number.setText(f"{sheet:02}")
            self._highlight(pair, sheet == ((self._selected or 0) + 1) // 2)
            for n, thumb in zip((sheet * 2 - 1, sheet * 2), pair.buttons):
                thumb.setVisible(n in self._faces)
                if n in self._faces:
                    self.thumbs[n] = thumb
                    self._bind(thumb, n)
            pair.show()

    def _bind(self, thumb, n):
        raw, png, state, flags = self._faces[n]
        enabled = n in self._matching and (not self.progress or raw or png)
        thumb.setChecked(n == self._selected)
        binding = n, self._faces[n], enabled, self._icons.get(n)
        if binding == thumb.binding:
            return
        thumb.binding, thumb.face = binding, n
        thumb.setObjectName(f"face{n}")
        thumb.setEnabled(enabled)
        side = "表" if n % 2 else "裏"
        hint = f"{(n+1)//2} 枚目・{side}（転送順） {n}面　{STATES[state]}"
        hint += "　" + "、".join(flags.values()) if flags else ""
        thumb.setAccessibleName(hint)
        thumb.setToolTip(hint)
        thumb.badge = {"confirmed": ("✓", "#0c8055"), "hold": ("Ⅱ", "#885119"),
                       "rescan": ("↻", "#ac3030")}.get(state, ("!", "#c36a05") if flags else "")
        if not raw and not png:
            self._icons.pop(n, None)
        image = self._icons.get(n)
        thumb.setIcon(image or QIcon())
        thumb.setText("未確定" if not raw and not png else "…" if image is None else
                      "読込失敗" if image.isNull() else "")
        thumb.update()

    def has_image(self, n):
        return n in self._icons

    def set_image(self, n, image):
        if n not in self._faces:
            return
        if image is not None and not image.isNull():
            self._icons[n] = QIcon(QPixmap.fromImage(image.scaled(
                200, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation)))
        else:
            self._icons[n] = QIcon()
        self._icons.move_to_end(n)
        while len(self._icons) > max(64, 2 * len(self.thumbs)):
            self._icons.popitem(last=False)
        if n in self.thumbs:
            self._bind(self.thumbs[n], n)

    def visible_faces(self):
        """Read thumbnails for visible rows only, including partial rows."""
        if not self.isVisible():
            return
        area = self.scroll.viewport()
        for n, thumb in self.thumbs.items():
            if thumb.isVisible():
                box = thumb.rect().translated(thumb.mapTo(area, thumb.rect().topLeft()))
                if area.rect().intersects(box):
                    yield n

    @staticmethod
    def _highlight(sheet, selected):
        if selected != bool(sheet.property("selected")):
            sheet.setProperty("selected", selected)
            for widget in (sheet, sheet.layout().itemAt(0).widget()):
                widget.style().unpolish(widget)
                widget.style().polish(widget)
                widget.update()

    def select(self, n):
        self._selected = n
        if n in self._matching:
            top = self._rows.index((n + 1) // 2) * self._row_height
            bar = self.scroll.verticalScrollBar()
            bottom = top + self._row_height - self.scroll.viewport().height()
            bar.setValue(min(top, max(bottom, bar.value())))
        self._mount()
