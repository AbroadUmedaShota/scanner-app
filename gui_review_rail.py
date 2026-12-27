"""Numbered, paired thumbnails shared by acquisition and offline review."""
from PySide6.QtCore import QRect, Qt, Signal, QSignalBlocker
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QButtonGroup, QFrame, QHBoxLayout, QScrollArea,
                               QSizePolicy, QToolButton, QVBoxLayout, QWidget)

from channel import BATCH
from gui_records import REASONS, STATES
from gui_theme import ComboBox, button, label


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
        self.count = label(f"{BATCH//2} 枚", "muted")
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
        items = QVBoxLayout(container)
        items.setContentsMargins(0, 0, 0, 0)
        items.setSpacing(0)
        self.thumbs, self.sheets = {}, []
        for sheet in range(1, BATCH // 2 + 1):
            pair = QFrame()
            pair.setObjectName("sheet")
            self.sheets.append(pair)
            row = QHBoxLayout(pair)
            row.setContentsMargins(2, 0, 0, 0)
            row.setSpacing(0)
            number = label(f"{sheet:02}", "muted")
            number.setFixedWidth(28)
            number.setAlignment(Qt.AlignCenter)
            row.addWidget(number)
            for n in (sheet * 2 - 1, sheet * 2):
                thumb = self.thumbs[n] = _Thumbnail(n)
                thumb.clicked.connect(lambda _, number=n: self._request(number))
                row.addWidget(thumb, 1)
            items.addWidget(pair)
        self.empty = label("該当する面はありません", "muted")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setFixedHeight(52)
        items.addWidget(self.empty)
        items.addStretch()
        self.scroll.setWidget(container)
        layout.addWidget(self.scroll, 1)
        self.set_compact(False)
        self.reset()
        self.only.toggled.connect(self._filter)
        self.category.currentIndexChanged.connect(self._filter)
        self.all_button.clicked.connect(lambda: self.category.setCurrentIndex(0))

    def set_compact(self, compact):
        self.setFixedWidth(174 if compact else 237)
        self.heading.setFixedHeight(35 if compact else 44)
        self.category.setFixedHeight(35 if compact else 28)
        self.columns.setFixedHeight(28 if compact else 34)
        for sheet in self.sheets:
            sheet.setFixedHeight(70 if compact else 84)
        self._title()

    def _title(self):
        active = bool(self.category.currentData())
        self.count.setVisible(self.progress or not active and self.width() > 190)
        self.heading.setVisible(not (active and self.width() < 190))
        self.category.setFixedWidth(130 if active else 60)
        self.category.setToolTip("指摘の種類　" + (self.category.currentText() if active else "すべて"))

    def reset(self):
        self._faces, self.matches, self._selected = {}, [], None
        with QSignalBlocker(self.only), QSignalBlocker(self.category):
            self.all_button.setChecked(True)
            self.category.setCurrentIndex(0)
        self._title()
        self.only.setText("要確認 0")
        self.empty.hide()
        self.scroll.verticalScrollBar().setValue(0)
        for sheet in self.sheets:
            self._highlight(sheet, False)
            sheet.show()
        for thumb in self.thumbs.values():
            thumb.setIcon(QIcon())
            thumb.setText("未確定" if self.progress else "…")
            thumb.setToolTip("")
            thumb.setAccessibleName("")
            thumb.badge = ""
            thumb.setEnabled(False)
            thumb.setChecked(False)

    def _request(self, n):
        self.thumbs[n].setChecked(n == self._selected)
        self.faceRequested.emit(n)

    def set_faces(self, faces):
        incoming = {f["n"]: (f["raw"], f["png"], f["state"], dict(f["flags"])) for f in faces}
        if incoming == self._faces:
            return
        for n, (raw, png, state, flags) in incoming.items():
            if incoming[n] == self._faces.get(n):
                continue
            thumb = self.thumbs[n]
            sides = "表" if n % 2 else "裏"
            hint = f"{(n+1)//2} 枚目・{sides}（転送順） {n}面　{STATES[state]}"
            hint += "　" + "、".join(flags.values()) if flags else ""
            if not raw and not png:
                thumb.setIcon(QIcon())
                thumb.setText("未確定")
            elif thumb.icon().isNull():
                thumb.setText("…")
            thumb.setAccessibleName(hint)
            thumb.setToolTip(hint)
            thumb.badge = {"confirmed": ("✓", "#0c8055"), "hold": ("Ⅱ", "#885119"),
                           "rescan": ("↻", "#ac3030")}.get(state, ("!", "#c36a05") if flags else "")
            thumb.update()
        self._faces = incoming
        self._filter(notify=False)

    def _filter(self, *_, notify=True):
        self._title()
        criterion = self.category.currentData()
        issues = [n for n, (_, _, state, flags) in self._faces.items() if flags and state != "confirmed"]
        self.only.setText(f"要確認 {len(issues)}")
        self.matches = [n for n in sorted(self._faces)
                        if (not self.only.isChecked() or n in issues)
                        and (not criterion or criterion in self._faces[n][3])]
        for n, thumb in self.thumbs.items():
            thumb.setEnabled(n in self.matches and (not self.progress or any(self._faces[n][:2])))
        for i, sheet in enumerate(self.sheets):
            sheet.setVisible(i * 2 + 1 in self.matches or i * 2 + 2 in self.matches)
        self.empty.setVisible(not self.matches)
        if notify:
            self.filterChanged.emit()

    def set_image(self, n, image):
        thumb = self.thumbs[n]
        if image is not None and not image.isNull():
            thumb.setIcon(QIcon(QPixmap.fromImage(image.scaled(
                200, 200, Qt.KeepAspectRatio, Qt.SmoothTransformation))))
            thumb.setText("")
        else:
            thumb.setIcon(QIcon())
            thumb.setText("読込失敗")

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
        if self._selected in self.thumbs:
            self.thumbs[self._selected].setChecked(False)
            self._highlight(self.sheets[(self._selected - 1) // 2], False)
        self._selected = n
        if n in self.thumbs:
            self.thumbs[n].setChecked(True)
            sheet = self.sheets[(n - 1) // 2]
            self._highlight(sheet, True)
            self.scroll.widget().layout().activate()
            self.scroll.ensureWidgetVisible(sheet, 0, 2)
