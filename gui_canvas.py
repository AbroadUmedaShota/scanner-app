"""Qt image viewer. Work in source-image coordinates, including at native scale."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import QGraphicsScene, QGraphicsView, QHBoxLayout, QVBoxLayout, QWidget

from gui_theme import button, label


class _ImageView(QGraphicsView):
    zoomRequested = Signal(float)

    def __init__(self):
        super().__init__()
        self.setScene(QGraphicsScene(self))
        self.setStyleSheet("QGraphicsView { background: #E5EBF3; border: 0; border-radius: 6px; }")
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setMinimumSize(90, 96)
        self.caption = label("", "muted", self.viewport())
        self.caption.setAlignment(Qt.AlignCenter)
        self.auto_fit = True

    def show_image(self, image=None, message="読込中…"):
        self.scene().clear()
        self.resetTransform()
        self.auto_fit = True
        if image is not None:
            self.scene().addPixmap(QPixmap.fromImage(image))
        self.setSceneRect(self.scene().itemsBoundingRect())
        self.caption.setText(message if image is None else "")
        self.fit()

    def fit(self):
        self.auto_fit = True
        if not self.sceneRect().isEmpty():
            self.fitInView(self.sceneRect().adjusted(-6, -6, 6, 6), Qt.KeepAspectRatio)

    def zoom(self, factor):
        self.auto_fit = False
        current = self.transform().m11()
        target = (min(8., max(.02, current * factor)) if factor else 1. / self.devicePixelRatioF())
        self.scale(target / current, target / current)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.caption.setGeometry(self.viewport().rect())
        if self.auto_fit:
            self.fit()

    def wheelEvent(self, event):
        self.zoomRequested.emit(1.2 if event.angleDelta().y() > 0 else 1 / 1.2)
        event.accept()


class Canvas(QWidget):
    def __init__(self):
        super().__init__()
        self.views, self.frames, self.modes = {}, {}, {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        tools = QHBoxLayout()
        tools.setSpacing(4)
        for key, title in (("raw", "原画"), ("png", "補正"), ("both", "比較")):
            item = self.modes[key] = button(title)
            item.setObjectName("view_" + key)
            item.setCheckable(True)
            item.clicked.connect(lambda _, k=key: self.set_mode(k))
            tools.addWidget(item)
        tools.addStretch()
        for title, action, hint in (("全体", self.fit, "全体を表示"),
                                    ("100%", lambda: self.zoom(0), "等倍で表示"),
                                    ("−", lambda: self.zoom(.8), "縮小"),
                                    ("＋", lambda: self.zoom(1.25), "拡大")):
            item = button(title)
            item.setAccessibleName(hint)
            item.setToolTip(hint)
            item.clicked.connect(action)
            tools.addWidget(item)
        layout.addLayout(tools)
        panels = QHBoxLayout()
        panels.setSpacing(6)
        for kind, title in (("raw", "原画"), ("png", "補正後")):
            frame = self.frames[kind] = QWidget()
            inside = QVBoxLayout(frame)
            inside.setContentsMargins(0, 0, 0, 0)
            inside.setSpacing(3)
            view = self.views[kind] = _ImageView()
            view.zoomRequested.connect(self.zoom)
            view.setAccessibleName(title)
            inside.addWidget(view, 1)
            name = label(title, "muted")
            name.setAlignment(Qt.AlignCenter)
            inside.addWidget(name)
            panels.addWidget(frame, 1)
        layout.addLayout(panels, 1)
        self.set_mode("png")

    def set_mode(self, key):
        for name, item in self.modes.items():
            item.setChecked(key == name)
        for name, frame in self.frames.items():
            frame.setVisible(key in (name, "both"))
        self.fit()

    def fit(self):
        for view in self.views.values():
            view.fit()

    def zoom(self, factor):
        for view in self.views.values():
            view.zoom(factor)
