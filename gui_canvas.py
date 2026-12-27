"""Native preview of the current sheet. The caller owns I/O and load generations."""
from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QFrame, QGridLayout, QHBoxLayout, QMenu, QSizePolicy, QVBoxLayout, QWidget

from gui_theme import button

_TITLES = {"png": "補正後", "raw": "原画", "both": "比較"}
_LAYOUTS = {"auto": "自動", "single": "1面", "pair": "表裏"}
_ICONS = {
    "layout": "M4 3h16q1 0 1 1v16q0 1-1 1H4q-1 0-1-1V4q0-1 1-1M3 9h18m-12 0v12",
    "minus": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM7.5 12h9",
    "plus": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM7.5 12h9M12 7.5v9",
    "expand": "M8 3H3v5m13-5h5v5M3 16v5h5m8 0h5v-5",
    "restore": "M3 8h5V3m8 0v5h5M3 16h5v5m8 0v-5h5",
}


def _icon(name):
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
           f'<path d="{_ICONS[name]}" fill="none" stroke="#152234" stroke-width="1.75" '
           'stroke-linecap="round" stroke-linejoin="round"/></svg>')
    pixels = QPixmap(40, 40)
    pixels.fill(Qt.transparent)
    painter = QPainter(pixels)
    QSvgRenderer(svg.encode()).render(painter)
    painter.end()
    pixels.setDevicePixelRatio(2)
    return QIcon(pixels)


class Canvas(QWidget):
    faceRequested = Signal(int)
    focusRequested = Signal(bool)
    interacted = Signal()
    viewChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode, self.layout_mode = "png", "auto"
        self.toolbar = QFrame()
        # A wide toolbar's size hint must not prevent the next compact resize.
        self.toolbar.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.toolbar.setObjectName("imageToolbar")
        self.toolbar.setStyleSheet("""
            #imageToolbar { background: white; border-bottom: 1px solid #d6dee8; }
            #viewSelector { background: #fbfcfe; border: 1px solid #cbd4e2; border-radius: 7px; }
            QPushButton[preview="true"] { padding: 0; font-size: 14px; font-weight: 400;
                border: 1px solid transparent; border-radius: 5px; background: transparent; color: #152234; }
            QPushButton[preview="true"]:hover { background: #edf1f7; }
            QPushButton[preview="true"]:checked { color: #103e9d; font-weight: 600; background: #deebff; }
            QPushButton[preview="true"]:focus { border-color: #1559cc; }
            QPushButton[preview="true"]:disabled { color: #8794a5; }
            QPushButton#displayLayout { padding-right: 10px; }
            QPushButton#displayLayout::menu-indicator {
                subcontrol-origin: padding; subcontrol-position: right center; right: 5px; }
            QMenu { background: white; border: 1px solid #cdd6e1; padding: 5px; }
            QMenu::item { padding: 8px 17px 8px 28px; }
            QMenu::item:selected { background: #e5efff; color: #103e9d; }
        """)
        self.bar = QGridLayout(self.toolbar)
        self.bar.setColumnStretch(0, 1)
        self.bar.setColumnStretch(2, 1)
        self.bar.setSpacing(4)
        self.nav = QHBoxLayout()
        self.nav.setSpacing(2)
        self.bar.addLayout(self.nav, 0, 0, Qt.AlignLeft | Qt.AlignVCenter)
        selector = QFrame()
        selector.setObjectName("viewSelector")
        tabs = QHBoxLayout(selector)
        tabs.setContentsMargins(0, 0, 0, 0)
        tabs.setSpacing(0)
        self.modes = {}
        for key, text in _TITLES.items():
            item = self.modes[key] = self._tool(text, text, lambda k=key: self.set_mode(k))
            item.setObjectName("view_" + key)
            item.setCheckable(True)
            tabs.addWidget(item)
        self.bar.addWidget(selector, 0, 1, Qt.AlignCenter)
        tools = QHBoxLayout()
        tools.setSpacing(1)
        self.bar.addLayout(tools, 0, 2, Qt.AlignRight | Qt.AlignVCenter)
        self.layout_button = self._tool("", "表示枚数を選択")
        self.layout_button.setObjectName("displayLayout")
        menu = QMenu(self.layout_button)
        self.layout_button.setMenu(menu)
        self.choices = {}
        for key, title in _LAYOUTS.items():
            choice = self.choices[key] = menu.addAction(title)
            choice.setCheckable(True)
            choice.triggered.connect(lambda _, k=key: self._operate(lambda: self.set_layout_mode(k)))
        tools.addWidget(self.layout_button)
        self.divider = QFrame()
        self.divider.setFixedSize(1, 23)
        self.divider.setStyleSheet("background: #d0d8e3; margin: 0;")
        tools.addWidget(self.divider)
        self.minus = self._tool("", "縮小  −", lambda: self.zoom(.8), "minus")
        self.fit_button = self._tool("全体", "全体を表示  0", self.fit)
        self.native_button = self._tool("100%", "等倍で表示  1", lambda: self.zoom(0))
        self.native_button.setCheckable(True)
        self.plus = self._tool("", "拡大  ＋", lambda: self.zoom(1.25), "plus")
        self.focus_button = self._tool("", "画像を大きく表示  F", self._focus, "expand")
        self.focus_button.setCheckable(True)
        self.focus_button.toggled.connect(self._focus_icon)
        for item in (self.minus, self.fit_button, self.native_button, self.plus, self.focus_button):
            tools.addWidget(item)
        self.surface = _Surface(self)
        self.setFocusProxy(self.surface)
        layout = QVBoxLayout(self)
        layout.setSpacing(0)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.toolbar)
        layout.addWidget(self.surface, 1)
        self._arrange(720, 360)
        self.begin_face(1)

    def _tool(self, text, hint, action=None, icon=None):
        item = button(text)
        item.setProperty("preview", True)
        item.setFixedHeight(32)
        item.setAccessibleName(hint)
        item.setToolTip(hint)
        item.setIconSize(QSize(20, 20))
        if icon:
            item.setIcon(_icon(icon))
        if action:
            item.clicked.connect(lambda: self._operate(action))
        return item

    def _operate(self, action):
        self.interacted.emit()
        action()
        self.surface.setFocus(Qt.OtherFocusReason)

    def _focus_icon(self, on):
        hint = "元の画面に戻る  Esc" if on else "画像を大きく表示  F"
        self.focus_button.setIcon(_icon("restore" if on else "expand"))
        self.focus_button.setToolTip(hint)
        self.focus_button.setAccessibleName(hint)

    def _focus(self):
        self.focusRequested.emit(self.focus_button.isChecked())

    def _arrange(self, width, height):
        compact = width < 840
        pad = 6 if compact else 12
        self.bar.setContentsMargins(pad, 0, pad, 0)
        self.toolbar.setFixedHeight(45 if height < 500 else 52)
        for item in self.modes.values():
            item.setFixedWidth(56 if compact else min(102, round(width * .08)))
        self.layout_button.setIcon(QIcon() if compact else _icon("layout"))
        self.layout_button.setFixedWidth(56 if compact else 86)
        self.divider.setVisible(not compact)
        self.fit_button.setFixedWidth(40 if compact else 48)
        self.native_button.setFixedWidth(46 if compact else 52)
        for item in (self.minus, self.plus, self.focus_button):
            item.setFixedWidth(29 if compact else 35)

    def resizeEvent(self, event):
        self._arrange(self.width(), self.height())
        super().resizeEvent(event)

    def _sync(self):
        mode = self.surface.kind
        for key, item in self.modes.items():
            item.setChecked(key == mode)
        zoomed = self.surface.scale is not None
        single = mode == "both" or zoomed
        self.layout_button.setEnabled(not single)
        self.layout_button.setText(_LAYOUTS["single" if single else self.layout_mode])
        self.layout_button.setToolTip("比較・拡大中は選択面だけを表示。全体表示で元に戻ります。"
                                      if single else "表示枚数を選択")
        for key, choice in self.choices.items():
            choice.setChecked(key == self.layout_mode)
        self._refresh()

    def _refresh(self, force=False):
        self._zoom_state()
        state = self.surface.pages(), self.surface.kind
        if force or state != self._requested:
            self._requested = state
            self.viewChanged.emit()

    def _zoom_state(self):
        kinds = ("raw", "png") if self.surface.kind == "both" else (self.surface.kind,)
        ready = any((self.face, kind) in self.images for kind in kinds)
        for item in (self.minus, self.plus, self.fit_button, self.native_button):
            item.setEnabled(ready)
        self.native_button.setChecked(ready and self.surface.scale == 1)
        self.surface.update()

    def set_mode(self, key):
        if key not in _TITLES:
            raise ValueError(key)
        self.mode = key
        self.surface.peek = False
        self.surface.split = .5
        self.surface.drag = None
        self._sync()

    def set_layout_mode(self, key):
        if key not in _LAYOUTS:
            raise ValueError(key)
        self.layout_mode = key
        self._sync()

    def begin_face(self, n, raw_message="読込中…", png_message="読込中…"):
        self._requested = None
        self.face = n
        self.partner = n + 1 if n % 2 else n - 1
        self.images = {}
        self.messages = {(n, "raw"): raw_message, (n, "png"): png_message}
        self.surface.peek = False
        self.surface.split = .5
        self.fit()

    def _set(self, face, kind, image, message):
        key = (face, kind)
        if image is None or image.isNull():
            self.images.pop(key, None)
            self.messages[key] = message
        else:
            self.images[key] = QImage(image)
            self.messages.pop(key, None)
        self._refresh()

    def set_image(self, kind, image, message="画像を照合できません"):
        self._set(self.face, kind, image, message)

    def set_partner(self, kind, image, message="読込中…"):
        self._set(self.partner, kind, image, message)

    def fit(self):
        self.surface.drag = None
        self.surface.scale = None
        self.surface.anchor = QPointF(.5, .5)
        self._sync()

    def zoom(self, factor):
        self.surface.zoom(factor)

    def visible_images(self):
        """Full logical image rectangles which intersect their current paint clips."""
        return {key: rect for key, rect, clip in self.surface.layers() if rect.intersects(clip)}

    def pixel_scale(self, kind):
        """Physical display pixels per source pixel on the selected face, or zero if hidden."""
        key = self.face, kind
        rect = self.visible_images().get(key)
        return rect.width() * self.surface.devicePixelRatioF() / self.images[key].width() if rect else 0


def _clamp(x, low, high):
    return max(low, min(x, high))


def _centered(rect, viewport):
    """Keep both outside edges reachable, centering when all the paper fits."""
    def offset(lo, hi, bound):
        if hi - lo <= bound:
            return (bound - hi - lo) / 2
        return _clamp(0., bound - hi, -lo)
    return QPointF(offset(rect.left(), rect.right(), viewport.width()),
                   offset(rect.top() - viewport.top(), rect.bottom() - viewport.top(), viewport.height()))


class _Surface(QWidget):
    """A shared normalized viewpoint and a physical pixel scale, independent of fit."""
    def __init__(self, viewer):
        super().__init__(viewer)
        self.viewer = viewer
        self.setAttribute(Qt.WA_OpaquePaintEvent)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setMouseTracking(True)
        self.setAccessibleName("画像プレビュー")
        self.setAccessibleDescription("ホイールで拡大縮小、ドラッグで移動。比較中は左右キーで境界を移動。")

    @property
    def kind(self):
        return "raw" if self.peek else self.viewer.mode

    def showEvent(self, event):
        super().showEvent(event)
        self.viewer._refresh(force=True)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.viewer._refresh()

    def pages(self):
        """Faces needed for this layout, including a partner still to be loaded."""
        return sorted({face for face, _ in self._rects()} or {self.viewer.face})

    def _rects(self):
        v = self.viewer
        comparing = self.kind == "both"
        kinds = ("png", "raw") if comparing else (self.kind,)
        keys = [(v.face, k) for k in kinds if (v.face, k) in v.images]
        if not keys:
            return {}
        viewport = self._viewport()
        small = viewport.height() < 450
        margin = 13 if small else min(32, round(viewport.height() * .052))
        w, h = max(1, viewport.width() - 2 * margin), max(1, viewport.height() - 2 * margin)
        gap = 15 if small else 22
        first = v.images[keys[0]]
        other = v.partner, self.kind
        second = v.images.get(other, first)
        a, b = first.width(), first.height()
        c, d = second.width(), second.height()
        single = min(w / a, h / b)
        across = min((w - gap) / (a + c), (h - (27 if small else 13)) / max(b, d))
        down = min(w / max(a, c), (h - gap - 48) / (b + d))
        best = max(across, down, .0001)
        # Panning a spread could hide the selected face while leaving the
        # opposite face visible above its decision controls.
        pair = self.scale is None and not comparing and (v.layout_mode == "pair" or
               (v.layout_mode == "auto" and best >= single * .91 and best * min(a, c) > 156))
        if pair:
            keys.append(other)

        # In comparison mode each image has its own aspect-preserving fit. At
        # native zoom both must map one source pixel to exactly one screen pixel.
        center = viewport.center()
        dpr = self.devicePixelRatioF()
        pages = {}
        for key in keys:
            image = v.images.get(key, first)
            scale = best if pair else min(w / image.width(), h / image.height())
            if self.scale is not None:
                scale = self.scale / dpr
            width, height = image.width() * scale, image.height() * scale
            rect = QRectF(center.x() - self.anchor.x() * width, center.y() - self.anchor.y() * height,
                          width, height)
            if pair and key == other:
                active = pages[keys[0]]
                sign = 1 if v.face % 2 else -1
                if down > across:
                    rect.moveCenter(active.center() + QPointF(0, sign * ((height + active.height()) / 2 + gap + 28)))
                else:
                    rect.moveCenter(active.center() + QPointF(sign * ((width + active.width()) / 2 + gap), 0))
            pages[key] = rect
        if pair:
            delta = _centered(pages[keys[0]].united(pages[other]), viewport)
            for rect in pages.values():
                rect.translate(delta)
        else:
            for rect in pages.values():
                rect.translate(_centered(rect, viewport))
        if self.scale == 1:
            for rect in pages.values():
                rect.moveTo(round(rect.x() * dpr) / dpr, round(rect.y() * dpr) / dpr)
        return pages

    def _viewport(self):
        area = QRectF(self.rect())
        if self.kind == "both" and any((self.viewer.face, k) not in self.viewer.images
                                       for k in ("raw", "png")):
            area.setTop(29)  # Keep the missing-image notice outside inspectable pixels.
        return area

    def _track(self, pages):
        if self.kind != "both" or len(pages) != 2:
            return QRectF()
        left, right = pages.values()
        return left.united(right).intersected(QRectF(self.rect()))

    def layers(self, pages=None):
        if pages is None:
            pages = self._rects()
        track = self._track(pages)
        for key, rect in pages.items():
            if key not in self.viewer.images:
                continue
            clip = self._viewport()
            if not track.isEmpty():
                x = track.left() + self.split * track.width()
                if key[1] == "raw":
                    clip.setRight(x)
                else:
                    clip.setLeft(x)
            yield key, rect, clip

    def _reference(self, pages, pos):
        # A comparison gesture follows the source under the pointer. The other
        # source tracks the same fractional position even if its crop differs.
        if pos is not None and self.kind == "both":
            for key, rect, clip in self.layers(pages):
                if clip.contains(pos):
                    return key, rect
        return next(iter(pages.items()))

    def zoom(self, factor, pos=None):
        pages = self._rects()
        if not pages:
            return
        key, rect = self._reference(pages, pos)
        if pos is not None and len(pages) > 1 and self.kind != "both" and not rect.contains(pos):
            # Wheel gestures outside the active face zoom its center, never
            # the unselected partner. A click selects that partner explicitly.
            pos = None
        dpr = self.devicePixelRatioF()
        old = rect.width() * dpr / self.viewer.images[key].width()
        new = _clamp(old * factor, .01, 16.) if factor else 1.
        self.scale = new
        self.drag = None
        if pos is not None:
            offset = pos - self._viewport().center()
            point = pos - rect.topLeft() - offset * (old / new)
            self.anchor = QPointF(point.x() / rect.width(), point.y() / rect.height())
        self.viewer._sync()

    def _message(self, key):
        return _TITLES[key[1]] + "　" + self.viewer.messages.get(key, "読込中…")

    def paintEvent(self, event):
        v = self.viewer
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#e1e6ee"))
        painter.setPen(QColor("#435369"))
        pages = self._rects()
        if not pages:
            kinds = ("raw", "png") if self.kind == "both" else (self.kind,)
            text = "\n".join(self._message((v.face, k)) for k in kinds)
            painter.drawText(self.rect(), Qt.AlignCenter | Qt.TextWordWrap, text)
            painter.end()
            return
        pair = len(pages) == 2 and self.kind != "both"
        painter.setRenderHint(QPainter.SmoothPixmapTransform, self.scale != 1)
        for key, rect, clip in self.layers(pages):
            if not rect.intersects(clip):
                continue
            painter.save()
            painter.setClipRect(clip)
            painter.setRenderHint(QPainter.Antialiasing)
            for i in range(12, 0, -1):
                painter.setPen(QPen(QColor(21, 36, 64, 15 - i), 1.5))
                painter.drawRoundedRect(rect.adjusted(-i, -i / 2, i, i * 1.25), i, i)
            painter.setRenderHint(QPainter.Antialiasing, False)
            image = v.images[key]
            painter.fillRect(rect, Qt.white)
            painter.drawImage(rect, image, QRectF(image.rect()))
            painter.restore()
        if pair:
            for key, rect in pages.items():
                n, _ = key
                selected = n == v.face
                if key not in v.images:
                    painter.setPen(QColor("#526175"))
                    painter.drawText(rect, Qt.AlignCenter | Qt.TextWordWrap, self._message(key))
                if selected:
                    painter.setPen(QPen(QColor("#154fdd"), 2))
                    painter.drawRect(rect.adjusted(-3, -3, 3, 3))
                painter.setPen(QColor("#134dbe" if selected else "#435369"))
                font = self.font()
                font.setBold(selected)
                painter.setFont(font)
                label = f"{(n+1)//2}枚目・{'表' if n % 2 else '裏'}　{n}面"
                painter.drawText(QRectF(rect.x(), rect.bottom() + 5, rect.width(), 22), Qt.AlignCenter, label)
        elif self.kind == "both":
            track = self._track(pages)
            if track.isEmpty():
                kind = next(iter(pages))[1]
                missing = "raw" if kind == "png" else "png"
                text = f"{_TITLES[kind]}のみ表示中　｜　" + self._message((v.face, missing))
                area = QRectF(0, 0, self.width(), 29)
                painter.fillRect(area, QColor("#fff2d9"))
                painter.setPen(QColor("#884800"))
                painter.drawText(area, Qt.AlignCenter, text)
            else:
                self._draw_split(painter, track)
        painter.end()

    def _draw_split(self, painter, track):
        x = track.left() + self.split * track.width()
        if track.top() >= 23:
            area = QRectF(track.left(), track.top() - 24, track.width(), 22)
            painter.setPen(QColor("#243850"))
            if self.split > .08:
                painter.drawText(area, Qt.AlignLeft | Qt.AlignVCenter, "原画")
            if self.split < .92:
                painter.drawText(area, Qt.AlignRight | Qt.AlignVCenter, "補正後")
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(QPen(QColor(22, 36, 72, 55), 5))
        painter.drawLine(QPointF(x, track.top()), QPointF(x, track.bottom()))
        painter.setPen(QPen(Qt.white, 2))
        painter.drawLine(QPointF(x, track.top()), QPointF(x, track.bottom()))
        painter.translate(x, track.center().y())
        painter.setPen(QPen(QColor(22, 36, 72, 50), 2))
        painter.setBrush(Qt.white)
        painter.drawEllipse(QPointF(), 18, 18)
        painter.setPen(QPen(QColor("#1143a8"), 1.5))
        for side in (-1, 1):
            painter.drawLine(3 * side, -6, 9 * side, 0)
            painter.drawLine(3 * side, 6, 9 * side, 0)

    def _hit(self, pos):
        pages = self._rects()
        track = self._track(pages)
        if not track.isEmpty() and track.top() <= pos.y() <= track.bottom():
            if abs(pos.x() - track.left() - self.split * track.width()) <= 18:
                return "split"
        for key, rect in pages.items():
            if key in self.viewer.images and rect.contains(pos):
                return key[0]
        return None

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta and self._rects():
            self.viewer.interacted.emit()
            self.zoom(1.2 if delta > 0 else 1 / 1.2, event.position())
            event.accept()
        else:
            event.ignore()

    def mousePressEvent(self, event):
        pages = self._rects()
        if event.button() == Qt.LeftButton and pages:
            self.viewer.interacted.emit()
            _, rect = self._reference(pages, event.position())
            self.drag = self._hit(event.position()), event.position(), rect
            self.moved = False

    def mouseMoveEvent(self, event):
        pos = event.position()
        if not self.drag:
            hit = self._hit(pos)
            cursor = Qt.ArrowCursor if self.scale is None else Qt.OpenHandCursor
            if hit == "split":
                cursor = Qt.SizeHorCursor
            elif hit == self.viewer.partner:
                cursor = Qt.PointingHandCursor
            self.setCursor(cursor)
            return
        hit, start, rect = self.drag
        delta = pos - start
        if hit == "split":
            track = self._track(self._rects())
            if not track.isEmpty():
                self.split = _clamp((pos.x() - track.left()) / track.width(), 0., 1.)
                self.update()
        elif self.moved or delta.manhattanLength() > 4:
            self.moved = True
            if self.scale is not None:
                self.setCursor(Qt.ClosedHandCursor)
                pt = self._viewport().center() - rect.topLeft() - delta
                self.anchor = QPointF(pt.x() / rect.width(), pt.y() / rect.height())
                self.update()

    def mouseReleaseEvent(self, event):
        if self.drag and event.button() == Qt.LeftButton:
            hit = self.drag[0]
            self.drag = None
            self.unsetCursor()
            if hit == self.viewer.partner and not self.moved and self._hit(event.position()) == hit:
                self.viewer.faceRequested.emit(hit)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and self._hit(event.position()) != "split":
            self.viewer.interacted.emit()
            if self.scale is None:
                self.zoom(2., event.position())
            else:
                self.viewer.fit()

    def _split_key(self, event):
        return (event.key() in (Qt.Key_Left, Qt.Key_Right, Qt.Key_Home, Qt.Key_End)
                and not event.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)
                and not self._track(self._rects()).isEmpty())

    def event(self, event):
        if event.type() == QEvent.ShortcutOverride and self._split_key(event):
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        v, key = self.viewer, event.key()
        if event.modifiers() & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier):
            return super().keyPressEvent(event)
        if self._split_key(event):
            v.interacted.emit()
            step = .1 if event.modifiers() & Qt.ShiftModifier else .02
            self.split = _clamp({Qt.Key_Left: self.split - step, Qt.Key_Right: self.split + step,
                                 Qt.Key_Home: 0., Qt.Key_End: 1.}[key], 0., 1.)
            self.update()
        elif key in (Qt.Key_Plus, Qt.Key_Equal, Qt.Key_Minus, Qt.Key_0, Qt.Key_1):
            {Qt.Key_Plus: v.plus, Qt.Key_Equal: v.plus, Qt.Key_Minus: v.minus,
             Qt.Key_0: v.fit_button, Qt.Key_1: v.native_button}[key].click()
        elif key == Qt.Key_F and not event.isAutoRepeat():
            v.focus_button.click()
        elif key == Qt.Key_Escape and v.focus_button.isChecked():
            v.focus_button.click()
        elif key == Qt.Key_Escape and self.scale is not None:
            v.fit_button.click()
        elif key == Qt.Key_Escape and v.mode != "png":
            v.modes["png"].click()
        elif key == Qt.Key_Space and v.mode == "png" and not event.isAutoRepeat():
            v.interacted.emit()
            self.peek = True
            v._sync()
        else:
            super().keyPressEvent(event)

    def keyReleaseEvent(self, event):
        if event.key() == Qt.Key_Space and self.peek and not event.isAutoRepeat():
            self.peek = False
            self.viewer._sync()
        else:
            super().keyReleaseEvent(event)

    def focusOutEvent(self, event):
        self.drag = None
        if self.peek:
            self.peek = False
            self.viewer._sync()
        super().focusOutEvent(event)
