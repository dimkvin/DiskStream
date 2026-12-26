from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, Signal, QThread, QTimer
from PySide6.QtGui import (
    QBrush, QColor, QFont, QFontDatabase, QFontMetrics, QIcon, QIntValidator, QLinearGradient,
    QPainter, QPen, QPixmap, QPolygon, QShortcut,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QInputDialog,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyleOptionButton,
    QStyleOptionComboBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .i18n import LANGUAGES, set_language, tr
from .logo import SIGNATURE, SVG
from .core import (
    Disk,
    DiskStreamError,
    enumerate_disks,
    format_bytes,
    friendly_device_label,
    path_is_on_disk,
    parse_lba,
    remote_shell_path,
    resolve_command,
    require_commands,
    ssh_target,
    validate_filename,
    validate_range,
    xz_uncompressed_size,
)
from .worker import OperationSpec, OperationWorker
from .privileged import PrivilegedClient
from .remote_linux import LinuxSSHSource, UnknownHostKeyError
from .settings import Settings, settings_path
from .holidays import PALETTES, greeting, ribbon, stylesheet, theme_names
from .windows_tools import dd_version, external_dd, xz_version


from . import __display_name__, __version__, _chime

APP_TITLE = __display_name__
WINDOW_TITLE = f"{APP_TITLE} {__version__}"


class FormComboBox(QComboBox):
    """Draw a legible arrow independently of the platform Qt theme."""

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        option = QStyleOptionComboBox()
        self.initStyleOption(option)
        arrow = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, option, QStyle.SubControl.SC_ComboBoxArrow, self,
        ).center()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = "#c6d9e8" if self.isEnabled() else "#78838f"
        painter.setPen(QPen(QColor(color), 2))
        painter.drawPolyline(QPolygon([arrow + QPoint(-5, -2), arrow + QPoint(0, 3), arrow + QPoint(5, -2)]))


def centered_glyph_icon(glyph: str, size: int, color: str, active_color: str = "") -> QIcon:
    """Turn a text glyph into an icon whose visible ink is centered in the pixmap.

    Text metrics depend on the font and its fallback for symbols, so padding
    guesses never align a glyph reliably. Rendering once and cropping to the
    ink makes the icon independent of fonts and DPI.
    """
    icon = QIcon()
    icon.addPixmap(_centered_glyph_pixmap(glyph, size, color), QIcon.Mode.Normal)
    icon.addPixmap(_centered_glyph_pixmap(glyph, size, active_color or color), QIcon.Mode.Active)
    return icon


def _centered_glyph_pixmap(glyph: str, size: int, color: str) -> QPixmap:
    scale = 4
    canvas = QPixmap(size * scale, size * scale)
    canvas.fill(Qt.GlobalColor.transparent)
    with QPainter(canvas) as painter:
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        font = QFont(painter.font())
        font.setPixelSize(size * scale)
        painter.setFont(font)
        painter.setPen(QColor(color))
        painter.drawText(canvas.rect(), Qt.AlignmentFlag.AlignCenter, glyph)
    image = canvas.toImage()
    left, top, right, bottom = image.width(), image.height(), -1, -1
    for y in range(image.height()):
        for x in range(image.width()):
            if image.pixelColor(x, y).alpha():
                left, top = min(left, x), min(top, y)
                right, bottom = max(right, x), max(bottom, y)
    target = QPixmap(size, size)
    target.fill(Qt.GlobalColor.transparent)
    if right >= left:
        ink = canvas.copy(QRect(left, top, right - left + 1, bottom - top + 1))
        ink = ink.scaled(
            size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation,
        )
        with QPainter(target) as painter:
            painter.drawPixmap((size - ink.width()) // 2, (size - ink.height()) // 2, ink)
    return target


class FormCheckBox(QCheckBox):
    """Keep the empty box and check mark visible with dark form colors.

    Every checkbox in the window must use this class; the regression test
    checks that no plain QCheckBox is created.
    """

    def paintEvent(self, event):  # noqa: N802
        super().paintEvent(event)
        option = QStyleOptionButton()
        self.initStyleOption(option)
        rect = self.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, self)
        checked = self.isChecked()
        if not self.isEnabled():
            border = "#626e7a"
        elif self.hasFocus() or self.underMouse():
            border = "#b9e2ff"
        else:
            border = "#8eb6d5" if checked else "#c2d3e2"
        thickness = 2 if self.isEnabled() and not checked else 1
        fill = "#18232e"
        if self.isEnabled():
            fill = "#264960" if checked else "#263747"
        with QPainter(self) as painter:
            painter.fillRect(rect, QColor(border))
            painter.fillRect(rect.adjusted(thickness, thickness, -thickness, -thickness), QColor(fill))
            if checked:
                center = rect.center()
                painter.setPen(QPen(QColor("#f0f7ff" if self.isEnabled() else "#98a5b1"), 2))
                painter.drawPolyline(QPolygon([center + QPoint(-4, 0), center + QPoint(-1, 3), center + QPoint(5, -3)]))


def neon(widget: QWidget, color: str, radius: int = 14) -> QGraphicsDropShadowEffect:
    glow = QGraphicsDropShadowEffect(widget)
    glow.setOffset(0, 0)
    glow.setBlurRadius(radius)
    glow.setColor(QColor(color))
    widget.setGraphicsEffect(glow)
    return glow


class FormSection(QFrame):
    """Always-visible form with a heading and validation state."""

    STATUS_COLORS = {
        "neutral": "#64eaff",
        "valid": "#81ffb0",
        "invalid": "#ff777f",
    }

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setObjectName("primarySection")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setFrameShadow(QFrame.Shadow.Plain)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 10)
        layout.setSpacing(4)

        self.header = QLabel(title)
        self.glow = neon(self.header, "#22cfff")
        layout.addWidget(self.header)

        self.content = QWidget()
        self.content.setObjectName("sectionContent")
        self.content.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.content_layout = QVBoxLayout(self.content)
        self.content_layout.setContentsMargins(0, 4, 0, 0)
        self.content_layout.setSpacing(8)
        layout.addWidget(self.content)

        self.set_status("neutral")

    def set_status(self, status: str) -> None:
        status = status if status in self.STATUS_COLORS else "neutral"
        self.status = status
        color = self.STATUS_COLORS[status]
        self.glow.setColor(QColor(color))
        border = "#ff557a" if status == "invalid" else "#334873"
        self.setStyleSheet(stylesheet(
            "QFrame#primarySection {"
            f"border: 1px solid {border};"
            "border-radius: 0; background: #090e20;"
            "}", self.property("theme") or "neon"
        ))
        self.header.setStyleSheet(
            f"color: {color}; background: transparent; border: 0; "
            "padding: 3px 0; font-size: 19px; font-weight: 700;"
        )


class FramelessTitleBar(QWidget):
    """Draggable app header with identity, privilege status, and a close control."""

    def __init__(self, window: QMainWindow, parent=None):
        super().__init__(parent or window)
        self._window = window
        self._drag_offset: QPoint | None = None
        self._system_move_started = False
        self.setMinimumHeight(46)
        self.setCursor(Qt.CursorShape.SizeAllCursor)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(2, 0, 0, 0)
        layout.setSpacing(12)

        self.about_button = mark = QToolButton()
        pixmap = QPixmap(128, 128)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            QSvgRenderer(SVG).render(painter)
        window.setWindowIcon(QIcon(pixmap))
        mark.setIcon(window.windowIcon())
        mark.setIconSize(QSize(40, 40))
        mark.setFixedSize(44, 44)
        mark.setToolTip(tr("О программе") + " (F1)")
        mark.setAccessibleName(tr("О программе"))
        mark.setCursor(Qt.CursorShape.PointingHandCursor)
        mark.setStyleSheet("QToolButton { border: 0; padding: 0; background: transparent; }"
                           "QToolButton:hover, QToolButton:focus { border: 1px solid #38f3dc; border-radius: 9px; }")
        layout.addWidget(mark)
        self.title = title = QLabel(WINDOW_TITLE)
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        identity = QVBoxLayout()
        identity.setSpacing(0)
        identity.addWidget(title)
        self.ribbon = QLabel()
        self.ribbon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.ribbon.setFixedSize(180, 14)
        self.ribbon.hide()
        identity.addWidget(self.ribbon)
        layout.addLayout(identity)

        self.info_panel = QFrame(self)
        self.info_panel.setObjectName("headerInfoPanel")
        self.info_panel.setFrameShape(QFrame.Shape.StyledPanel)
        self.info_panel.setFrameShadow(QFrame.Shadow.Plain)
        self.info_panel.setStyleSheet(
            "QFrame#headerInfoPanel { background: transparent; border: 0; }"
        )
        info_layout = QVBoxLayout(self.info_panel)
        info_layout.setContentsMargins(10, 5, 10, 5)
        info_layout.setSpacing(2)

        privilege_row = QHBoxLayout()
        privilege_row.setContentsMargins(0, 0, 0, 0)
        privilege_row.setSpacing(8)
        self.privilege_status = QLabel(tr("Ожидание графического запроса Polkit…"))
        self.privilege_status.setWordWrap(True)
        self.privilege_status.setMinimumHeight(22)
        self.privilege_status.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.set_privilege_color("#e0b35c")
        privilege_row.addWidget(self.privilege_status, 1)
        self.privilege_retry_button = QPushButton(tr("Повторить запрос прав"))
        self.privilege_retry_button.setVisible(False)
        self.privilege_retry_button.setStyleSheet("font-size: 13px; padding: 4px 8px;")
        privilege_row.addWidget(self.privilege_retry_button)
        info_layout.addLayout(privilege_row)

        self.windows_ssh_notice = QLabel("")
        self.windows_ssh_notice.setWordWrap(True)
        self.windows_ssh_notice.setStyleSheet("color: #e0b35c; font-size: 13px; font-weight: 600; background: transparent; border: 0;")
        self.windows_ssh_notice.setVisible(False)
        info_layout.addWidget(self.windows_ssh_notice)
        layout.addWidget(self.info_panel, 1)

        self.settings_button = QToolButton()
        self.settings_button.setIcon(centered_glyph_icon("⚙", 24, "#cbd5df", "#ffffff"))
        self.settings_button.setIconSize(QSize(24, 24))
        self.settings_button.setToolTip(tr("Настройки"))
        self.settings_button.setAccessibleName(tr("Настройки DiskStream"))
        self.settings_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.settings_button.setFixedSize(44, 44)
        self.settings_button.setStyleSheet(
            "QToolButton { border: 0; border-radius: 7px; background: transparent; padding: 0; }"
            "QToolButton:hover { background: #35495c; }"
        )
        layout.addWidget(self.settings_button)

        self.close_button = QToolButton()
        self.close_button.setText("×")
        self.close_button.setToolTip(tr("Закрыть DiskStream"))
        self.close_button.setAccessibleName(tr("Закрыть DiskStream"))
        self.close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.close_button.setFixedSize(44, 44)
        self.close_button.setStyleSheet(
            "QToolButton { color: #cbd5df; background: transparent; border: 0; "
            "border-radius: 7px; font-size: 36px; font-weight: 400; padding: 0 0 3px 0; }"
            "QToolButton:hover { color: #ffffff; background: #a63d49; }"
            "QToolButton:pressed { background: #7e2933; }"
        )
        self.close_button.clicked.connect(window.close)
        layout.addWidget(self.close_button)

    def set_privilege_color(self, color: str) -> None:
        self.privilege_status.setStyleSheet(
            f"color: {color}; font-size: 13px; background: transparent; border: 0;"
        )

    def mouseDoubleClickEvent(self, event):  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            if self._window.isMaximized():
                self._window.showNormal()
            else:
                self._window.showMaximized()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event):  # noqa: N802 - Qt API
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self._window.windowHandle()
            self._system_move_started = bool(handle and handle.startSystemMove())
            if not self._system_move_started and not self._window.isMaximized():
                self._drag_offset = (
                    event.globalPosition().toPoint() - self._window.frameGeometry().topLeft()
                )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802 - Qt API
        if (
            self._drag_offset is not None
            and not self._system_move_started
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            self._window.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802 - Qt API
        self._drag_offset = None
        self._system_move_started = False
        super().mouseReleaseEvent(event)


class DiskMapWidget(QWidget):
    rangeChanged = Signal(object, object)  # Python ints: preserve >32-bit LBAs

    PART_COLORS = [
        QColor("#36ceff"),
        QColor("#44ffb3"),
        QColor("#bf80ff"),
        QColor("#ffcf51"),
        QColor("#00f9ec"),
        QColor("#ff78cd"),
    ]

    def __init__(self, parent=None):
        super().__init__(parent)
        self.disk: Disk | None = None
        self.mode = "read"
        self.start_lba = 0
        self.end_lba_exclusive = 1
        self.write_locked_at_zero = False
        self.read_locked = False
        self._drag_mode: str | None = None
        self._drag_anchor = 0
        self._drag_start = 0
        self._drag_end = 1
        self._hover_position: QPoint | None = None
        self._hovered_partition: int | None = None
        self._partition_hits: list[tuple[int, QRect]] = []
        self.setMinimumHeight(252)
        self.setMaximumHeight(292)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)
        self.setToolTip(tr("Карта разделов — визуальная подсказка. Данные читаются и записываются только по выбранному диапазону LBA."))

    def set_disk(self, disk: Disk | None) -> None:
        self.disk = disk
        self._hovered_partition = None
        self._partition_hits.clear()
        if disk:
            self.start_lba = 0
            self.end_lba_exclusive = max(1, disk.sectors)
        else:
            self.start_lba = 0
            self.end_lba_exclusive = 1
        self.update()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._drag_mode = None
        self.update()

    def set_write_locked(self, locked: bool) -> None:
        self.write_locked_at_zero = locked
        if self.mode == "write" and locked:
            self.start_lba = 0
        self.update()

    def set_range(self, start_lba: int, end_lba_inclusive: int, emit: bool = False) -> None:
        if not self.disk:
            return
        total = max(1, self.disk.sectors)
        start = max(0, min(int(start_lba), total - 1))
        end_exclusive = max(start + 1, min(int(end_lba_inclusive) + 1, total))
        self.start_lba = start
        self.end_lba_exclusive = end_exclusive
        self.update()
        if emit:
            self.rangeChanged.emit(self.start_lba, self.end_lba_exclusive - 1)

    def set_write_range(self, start_lba: int, sectors: int) -> None:
        if not self.disk:
            return
        total = self.disk.sectors
        length = max(0, int(sectors))
        start = max(0, min(int(start_lba), total - 1))
        if self.write_locked_at_zero:
            start = 0
        self.start_lba = start
        self.end_lba_exclusive = start + length
        self.update()

    def _bar_rect(self):
        # Reserve space for two partition rows and the metadata below.
        height = max(58, self.height() - 194)
        return QRect(26, 84, max(1, self.width() - 52), height)

    def _visual_segments(self):
        """Return a nonlinear visual layout while keeping exact LBA coordinates.

        Small partitions deliberately receive more screen space than their
        physical proportion would suggest, like a disk-management overview.
        Each segment is mapped linearly *inside its own visual width*, so the
        non-linear overview remains invertible and all operations still use real LBAs.
        """
        if not self.disk or self.disk.sectors <= 0:
            return []
        total = self.disk.sectors
        bar = self._bar_rect()
        bounds = {0, total}
        valid_parts = []
        for part in self.disk.partitions:
            begin = max(0, min(part.start_lba, total))
            finish = max(begin, min(part.end_lba_exclusive, total))
            if finish <= begin:
                continue
            bounds.add(begin)
            bounds.add(finish)
            valid_parts.append((begin, finish))
        ordered = sorted(bounds)
        raw = []
        for begin, finish in zip(ordered, ordered[1:]):
            if finish <= begin:
                continue
            is_partition = any(p_start <= begin and p_end >= finish for p_start, p_end in valid_parts)
            raw.append((begin, finish, is_partition))
        if not raw:
            return [(0, total, float(bar.left()), float(bar.width()))]

        # Partitions get a substantial minimum width; unallocated gaps remain
        # visible but intentionally modest. If there are many partitions, the
        # minimums scale together rather than letting the map overflow.
        floors = [66.0 if is_partition else 13.0 for _, _, is_partition in raw]
        floor_sum = sum(floors)
        floor_budget = min(float(bar.width()) * 0.66, floor_sum)
        floor_scale = floor_budget / floor_sum if floor_sum else 0.0
        bases = [value * floor_scale for value in floors]
        remaining_px = max(0.0, float(bar.width()) - sum(bases))
        # A very shallow power curve intentionally exaggerates small partitions.
        # Free space is slightly de-emphasized. Mapping within each segment is
        # still linear and uses exact sector boundaries.
        weights = [
            ((finish - begin) / total) ** 0.16 * (1.25 if is_partition else 0.72)
            for begin, finish, is_partition in raw
        ]
        weight_sum = sum(weights) or 1.0

        result = []
        x = float(bar.left())
        for (begin, finish, _), base, weight in zip(raw, bases, weights):
            width = base + remaining_px * weight / weight_sum
            result.append((begin, finish, x, width))
            x += width
        # Avoid a one-pixel accumulation gap at the far edge.
        if result:
            begin, finish, x0, width = result[-1]
            result[-1] = (begin, finish, x0, max(1.0, float(bar.left() + bar.width()) - x0))
        return result

    def _lba_to_x(self, lba: int) -> float:
        if not self.disk or self.disk.sectors <= 0:
            return 22.0
        total = self.disk.sectors
        lba = max(0, min(int(lba), total))
        segments = self._visual_segments()
        if not segments:
            return float(self._bar_rect().left())
        for begin, finish, x0, width in segments:
            if lba <= finish:
                fraction = (lba - begin) / max(1, finish - begin)
                return x0 + max(0.0, min(1.0, fraction)) * width
        begin, finish, x0, width = segments[-1]
        return x0 + width

    def _x_to_lba(self, x: float) -> int:
        if not self.disk or self.disk.sectors <= 0:
            return 0
        segments = self._visual_segments()
        if not segments:
            return 0
        for begin, finish, x0, width in segments:
            if x <= x0 + width:
                fraction = (x - x0) / max(1.0, width)
                fraction = max(0.0, min(1.0, fraction))
                return max(begin, min(finish, int(round(begin + fraction * (finish - begin)))))
        return self.disk.sectors

    def _snap_lba(self, lba: int) -> int:
        """Snap to partition edges by screen distance, not global LBA scale."""
        if not self.disk:
            return lba
        candidates = {0, self.disk.sectors}
        for part in self.disk.partitions:
            candidates.add(part.start_lba)
            candidates.add(part.end_lba_exclusive)
        closest = min(candidates, key=lambda value: abs(self._lba_to_x(value) - self._lba_to_x(lba)))
        return closest if abs(self._lba_to_x(closest) - self._lba_to_x(lba)) <= 9 else lba

    def _snap_moving_range(self, proposed_start: int, length: int) -> int:
        """Preserve LBA length while snapping either image edge to a partition edge."""
        if not self.disk:
            return proposed_start
        total = self.disk.sectors
        max_start = max(0, total - length)
        proposed_start = max(0, min(max_start, proposed_start))
        candidates = {0, max_start}
        for part in self.disk.partitions:
            candidates.add(max(0, min(max_start, part.start_lba)))
            candidates.add(max(0, min(max_start, part.end_lba_exclusive)))
            candidates.add(max(0, min(max_start, part.start_lba - length)))
            candidates.add(max(0, min(max_start, part.end_lba_exclusive - length)))
        closest = min(candidates, key=lambda value: abs(self._lba_to_x(value) - self._lba_to_x(proposed_start)))
        return closest if abs(self._lba_to_x(closest) - self._lba_to_x(proposed_start)) <= 9 else proposed_start

    @staticmethod
    def _draw_chip(
        painter: QPainter,
        x: int,
        y: int,
        text: str,
        *,
        foreground: QColor | str = "#dce5ed",
        background: QColor | str = "#263341",
        marker_color: QColor | str | None = None,
        max_width: int = 300,
        height: int = 26,
        font_size: int = 11,
        font_family: str = "Sans Serif",
    ) -> int:
        font = QFont(font_family, font_size, QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)
        marker_padding = 28 if marker_color is not None else 0
        width = min(max_width, max(64, metrics.horizontalAdvance(text) + 22 + marker_padding))
        rect = QRect(x, y, width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(background))
        painter.drawRect(rect)
        text_left = 10
        if marker_color is not None:
            painter.setBrush(QColor(marker_color))
            marker_size = min(10, max(7, height - 12))
            painter.drawRoundedRect(
                QRect(x + 8, y + (height - marker_size) // 2, marker_size, marker_size), 2, 2
            )
            text_left = 26
        painter.setFont(font)
        painter.setPen(QColor(foreground))
        painter.drawText(
            rect.adjusted(text_left, 0, -8, 0),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            metrics.elidedText(text, Qt.TextElideMode.ElideRight, width - text_left - 8),
        )
        return width

    def _write_overlaps(self) -> dict[int, tuple[int, int]]:
        """Only sectors shared by the image and an existing partition are conflicts."""
        overlaps = {}
        if self.mode == "write":
            for index, part in enumerate(self.disk.partitions):
                start = max(0, self.start_lba, part.start_lba)
                end = min(self.disk.sectors, self.end_lba_exclusive, part.end_lba_exclusive)
                if start < end:
                    overlaps[index] = (start, end)
        return overlaps

    def _draw_partition_legend(self, painter: QPainter, bar: QRect, overlaps: dict[int, tuple[int, int]]) -> None:
        """Partition labels wrap above a full-width metadata row."""
        left = bar.left()
        right = bar.right() + 1
        gap = 8
        row_height = 30
        x = left
        y = bar.bottom() + 11
        row = 0
        partitions = self.disk.partitions
        font = QFont("Sans Serif", 10, QFont.Weight.DemiBold)
        metrics = QFontMetrics(font)

        for index, part in enumerate(partitions):
            fs = part.filesystem or tr("без ФС")
            detail = f"{part.name} · {fs} · {format_bytes(part.size_bytes)}"
            width_hint = min(bar.width(), 360, max(118, metrics.horizontalAdvance(detail) + 50))
            if row == 0 and x > left and x + width_hint > right:
                row = 1
                x = left
                y += row_height
            remaining = len(partitions) - index
            overflow = tr("ещё {0}…", remaining)
            overflow_width = max(64, metrics.horizontalAdvance(overflow) + 22)
            reserve = gap + overflow_width if remaining > 1 else 0
            if row == 1 and x + width_hint + reserve > right:
                self._draw_chip(
                    painter, x, y, overflow,
                    foreground="#dce5ed", background="#394653",
                    max_width=right - x, height=26, font_size=10,
                )
                break

            color = self.PART_COLORS[index % len(self.PART_COLORS)]
            hovered = index == self._hovered_partition
            background = "#402631" if index in overlaps else "#263341"
            chip_width = self._draw_chip(
                painter, x, y, detail, max_width=width_hint,
                background=QColor(background).lighter(145 if hovered else 100),
                marker_color=color.lighter(155 if hovered else 100), height=26, font_size=10,
            )
            self._partition_hits.append((index, QRect(x, y, chip_width, 26)))
            x += chip_width + gap

        table = self.disk.partition_table.lower()
        if table == "gpt":
            metadata = [
                (tr("Защитный MBR · LBA 0"), "#d28b36", 0),
                (tr("Основная GPT · LBA 1"), "#e0a13c", 1),
                (tr("Резервная GPT · конец диска"), "#e0a13c", max(0, self.disk.sectors - 1)),
            ]
        elif table in {"dos", "msdos", "mbr"}:
            metadata = [(tr("MBR · таблица разделов"), "#d28b36", 0)]
        else:
            metadata = [(tr("Таблица: {0}", self.disk.partition_table or tr("не определена")), "#778391", None)]

        if partitions:
            y += row_height + 5
        slot = (bar.width() - gap * (len(metadata) - 1)) // len(metadata)
        for index, (label, color, lba) in enumerate(metadata):
            if slot < 40:
                break
            width = min(slot, max(64, metrics.horizontalAdvance(label) + 50))
            x = left + index * (slot + gap)
            if index == 2:
                x = right - width
            island = QRect(x, y, width, 26)
            hovered = self._hover_position is not None and island.contains(self._hover_position)
            if lba is not None:
                self._draw_metadata_link(painter, bar, island, lba, color, index, hovered)
            self._draw_chip(
                painter, x, y, label,
                foreground="#ffe7bc" if hovered else "#e2cdab",
                background="#51412d" if hovered else "#302b22",
                marker_color=color, max_width=width, height=26, font_size=10,
            )

    def _draw_metadata_link(self, painter, bar, island, lba, color, index, hovered):
        source_x = min(bar.right(), max(bar.left(), int(self._lba_to_x(lba))))
        rail = bar.right() + 10 if index == 2 else bar.left() - 12 + index * 5
        edge = bar.bottom() + (5 if index == 1 else 2)
        bend = max(edge, island.top() - (8 if index == 1 else 3))
        center = island.center().x()
        accent = QColor(color)
        accent.setAlpha(220 if hovered else 90)
        line = QPolygon([
            QPoint(source_x, bar.bottom()), QPoint(source_x, edge), QPoint(rail, edge),
            QPoint(rail, bend), QPoint(center, bend), QPoint(center, island.top()),
        ])
        if hovered:
            painter.setPen(QPen(QColor(255, 171, 53, 56), 6))
            painter.drawPolyline(line)
        painter.setPen(QPen(accent, 2 if hovered else 1))
        painter.drawPolyline(line)
        painter.fillRect(QRect(source_x - 1, bar.bottom() - 3, 3, 4), QColor(color))

    def paintEvent(self, event):  # noqa: N802 - Qt API
        painter = QPainter(self)
        self._partition_hits.clear()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.fillRect(self.rect(), QColor("#090e20"))
        muted = QColor("#aeb9c5")
        if not self.disk:
            painter.setPen(muted)
            painter.setFont(QFont("Sans Serif", 10, QFont.Weight.DemiBold))
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, tr("Выберите физический диск"))
            painter.end()
            return

        name = self.disk.model or self.disk.name or tr("Физический диск")
        header_text = tr("Устройство: {0} · {1}", name, format_bytes(self.disk.size_bytes))
        available = self.width() - 32
        range_width = int(available * 0.55)
        self._draw_chip(
            painter, 16, 10, header_text, foreground="#edf3f8",
            background="#2b3948", max_width=max(1, available - range_width - 12), font_size=12, height=32,
        )
        operation = tr("чтения") if self.mode == "read" else tr("записи")
        has_range = self.end_lba_exclusive > self.start_lba
        overlaps = self._write_overlaps()
        end_lba = max(self.start_lba, self.end_lba_exclusive - 1)
        range_text = (
            f"LBA {self.start_lba:,} – {end_lba:,}".replace(",", " ")
            if has_range else tr("выберите образ")
        )
        fixed_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont).family()
        self._draw_chip(
            painter, self.width() - range_width - 16, 10,
            tr("Диапазон {0}: {1}", operation, range_text), foreground="#c6d9e8", background="#263341",
            max_width=max(1, range_width), font_size=11, height=32, font_family=fixed_font,
        )
        details = tr("{0} · {1} Б/сектор", self.disk.path, self.disk.logical_sector_size)
        if self.disk.serial:
            details += f" · {self.disk.serial}"
        self._draw_chip(
            painter, 16, 45, details, foreground="#b9c7d3",
            background="#202b37", max_width=max(1, available - range_width - 12) if overlaps else available,
            font_size=11, height=29,
        )
        if overlaps:
            self._draw_chip(
                painter, self.width() - range_width - 16, 45, tr("Перезапись разделов: {0}", len(overlaps)),
                foreground="#ffd7de", background="#402631", marker_color="#ee8296",
                max_width=max(1, range_width), font_size=11, height=29,
            )
        bar = self._bar_rect()
        painter.setPen(QPen(QColor("#56616e"), 1))
        painter.setBrush(QColor("#111820"))
        painter.drawRoundedRect(bar, 5, 5)

        total = max(1, self.disk.sectors)
        for idx, part in enumerate(self.disk.partitions):
            p_start = max(0, min(part.start_lba, total))
            p_end = max(p_start, min(part.end_lba_exclusive, total))
            if p_end <= p_start:
                continue
            x1 = self._lba_to_x(p_start)
            x2 = self._lba_to_x(p_end)
            width = max(1.0, x2 - x1)
            color = self.PART_COLORS[idx % len(self.PART_COLORS)]
            rect = bar.adjusted(0, 0, 0, 0)
            rect.setLeft(int(x1))
            rect.setWidth(max(1, int(x2) - int(x1)))
            face = QLinearGradient(0, rect.top(), 0, rect.bottom())
            face.setColorAt(0, color.darker(155))
            face.setColorAt(0.35, color.darker(245))
            face.setColorAt(0.92, color.darker(360))
            face.setColorAt(1, color.darker(210))
            painter.setPen(QPen(color, 1))
            painter.setBrush(face)
            painter.drawRect(rect)
            painter.fillRect(rect.left(), rect.top(), rect.width(), 3, color)

            if idx in overlaps:
                overlap_start, overlap_end = overlaps[idx]
                ox1 = self._lba_to_x(overlap_start)
                ox2 = self._lba_to_x(overlap_end)
                overlap_rect = QRectF(ox1, bar.top(), ox2 - ox1, bar.height())
                painter.fillRect(overlap_rect, QColor("#743946"))
                painter.fillRect(overlap_rect, QBrush(QColor("#c77586"), Qt.BrushStyle.BDiagPattern))

            if rect.width() >= 5:
                edge = QColor("#ff8395") if idx in overlaps and overlaps[idx][0] == p_start else color
                painter.fillRect(rect.left(), rect.top(), 1, rect.height(), QColor("#090e20"))
                painter.fillRect(rect.left() + 1, rect.top(), 1, rect.height(), edge)

            self._partition_hits.append((idx, rect))
            hovered = idx == self._hovered_partition
            if hovered and rect.width() > 2:
                painter.fillRect(rect, QColor(172, 210, 255, 40))
                halo = QColor("#ff6885") if idx in overlaps else QColor(color)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                for stroke, alpha in ((10, 25), (6, 55)):
                    halo.setAlpha(alpha)
                    painter.setPen(QPen(halo, stroke))
                    painter.drawRect(rect)
                painter.setPen(QPen(QColor("#f4e3e7") if idx in overlaps else color.lighter(180), 2))
                painter.drawRect(rect.adjusted(1, 1, -1, -1))

            if width >= 70:
                label_font = QFont("Sans Serif", 12, QFont.Weight.DemiBold)
                chip_text = QFontMetrics(label_font).elidedText(
                    part.name, Qt.TextElideMode.ElideRight, int(width) - 28
                )
                chip_width = min(int(width) - 10, max(56, QFontMetrics(label_font).horizontalAdvance(chip_text) + 18))
                chip_rect = QRect(
                    int(x1 + (width - chip_width) / 2),
                    int(bar.center().y() - 16), chip_width, 32,
                )
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(13, 22, 31, 235 if hovered else 195))
                painter.drawRoundedRect(chip_rect, 6, 6)
                painter.setPen(QColor("#ffffff"))
                painter.setFont(QFont("Sans Serif", 12, QFont.Weight.DemiBold))
                painter.drawText(chip_rect.adjusted(6, 0, -6, 0), Qt.AlignmentFlag.AlignCenter, chip_text)

        # A fine top rail shows write extent even over free space. Only conflicts get a fill.
        visible_start = max(0, min(self.start_lba, total))
        visible_end = max(visible_start, min(self.end_lba_exclusive, total))
        sx1 = self._lba_to_x(visible_start)
        sx2 = self._lba_to_x(visible_end)
        if self.mode == "read":
            accent = QColor("#24f4dc")
            if has_range:
                painter.fillRect(QRectF(sx1, bar.top(), sx2 - sx1, bar.height()), QColor(42, 139, 218, 28))
        else:
            accent = QColor("#ff63ce")
            if has_range:
                painter.setPen(QPen(accent, 2))
                painter.drawLine(int(sx1), bar.top(), int(sx2), bar.top())

        # Thin edge rails and small pointer handles sit above the map and barely enter it.
        marker_positions = (sx1, sx2) if has_range else ()
        for stroke, alpha in ((10, 28), (5, 65), (2, 245)):
            painter.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), alpha), stroke))
            for marker_x in marker_positions:
                painter.drawLine(int(marker_x), bar.top() + 4, int(marker_x), bar.bottom() - 3)
        painter.setPen(QPen(QColor("#f7fbff"), 1))
        painter.setBrush(accent)
        for marker_x in marker_positions:
            triangle = QPolygon([
                QPoint(int(marker_x) - 7, bar.top() - 8),
                QPoint(int(marker_x) + 7, bar.top() - 8),
                QPoint(int(marker_x), bar.top() + 7),
            ])
            painter.drawPolygon(triangle)

        self._draw_partition_legend(painter, bar, overlaps)
        painter.setPen(muted)
        painter.setFont(QFont("Sans Serif", 9))
        if not self.disk.partitions:
            painter.setFont(QFont("Sans Serif", 12, QFont.Weight.DemiBold))
            painter.setPen(QColor("#aeb9c5"))
            painter.drawText(
                bar.adjusted(12, 0, -12, 0),
                Qt.AlignmentFlag.AlignCenter,
                tr("Разделов нет — показан диапазон LBA"),
            )
        painter.end()

    def mousePressEvent(self, event):  # noqa: N802
        if not self.disk or event.button() != Qt.MouseButton.LeftButton:
            return
        if self.mode == "read" and self.read_locked:
            return
        if self.end_lba_exclusive <= self.start_lba:
            return
        x = event.position().x()
        y = event.position().y()
        active_rect = self._bar_rect().adjusted(-10, -16, 10, 10)
        if not active_rect.contains(int(x), int(y)):
            return
        left_x = self._lba_to_x(self.start_lba)
        right_x = self._lba_to_x(self.end_lba_exclusive)
        self._drag_anchor = self._x_to_lba(x)
        self._drag_start = self.start_lba
        self._drag_end = self.end_lba_exclusive
        if self.mode == "read":
            if abs(x - left_x) <= 12:
                self._drag_mode = "left"
            elif abs(x - right_x) <= 12:
                self._drag_mode = "right"
            elif self.start_lba == 0 and self.end_lba_exclusive >= self.disk.sectors:
                self._drag_mode = "left" if x < (left_x + right_x) / 2 else "right"
            elif left_x < x < right_x:
                self._drag_mode = "move"
            else:
                self._drag_mode = "left" if abs(x - left_x) < abs(x - right_x) else "right"
        else:
            if self.write_locked_at_zero:
                self._drag_mode = None
            elif left_x - 8 <= x <= right_x + 8:
                self._drag_mode = "move"
            else:
                self._drag_mode = "move"
                self._drag_start = self._x_to_lba(x) - (self.end_lba_exclusive - self.start_lba) // 2
                self._drag_end = self._drag_start + (self.end_lba_exclusive - self.start_lba)
                self._drag_anchor = self._x_to_lba(x)
        if self._drag_mode:
            self._hovered_partition = None
            self.update()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event):  # noqa: N802
        if not self.disk:
            return
        x = event.position().x()
        if not self._drag_mode:
            position = event.position().toPoint()
            bar = self._bar_rect()
            hover = position if position.y() > bar.bottom() + 10 else None
            partition = next((index for index, rect in self._partition_hits if rect.contains(position)), None)
            if hover != self._hover_position or partition != self._hovered_partition:
                self._hover_position = hover
                self._hovered_partition = partition
                self.update()
            if (
                not bar.adjusted(-10, -16, 10, 10).contains(position)
                or self.end_lba_exclusive <= self.start_lba
                or (self.mode == "write" and self.write_locked_at_zero)
                or (self.mode == "read" and self.read_locked)
            ):
                self.unsetCursor()
                return
            left_x = self._lba_to_x(self.start_lba)
            right_x = self._lba_to_x(self.end_lba_exclusive)
            if self.mode == "read" and (abs(x - left_x) <= 12 or abs(x - right_x) <= 12):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
            elif left_x < x < right_x:
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        lba = self._x_to_lba(x)
        total = self.disk.sectors
        if self.mode == "read":
            if self._drag_mode == "left":
                snapped = self._snap_lba(lba)
                start = min(snapped, self.end_lba_exclusive - 1)
                self.start_lba = max(0, start)
            elif self._drag_mode == "right":
                snapped = self._snap_lba(lba)
                end = max(self.start_lba + 1, min(total, snapped))
                self.end_lba_exclusive = end
            elif self._drag_mode == "move":
                length = self._drag_end - self._drag_start
                delta = lba - self._drag_anchor
                proposed = self._drag_start + delta
                start = self._snap_moving_range(proposed, length)
                self.start_lba = start
                self.end_lba_exclusive = start + length
        else:
            length = self._drag_end - self._drag_start
            delta = lba - self._drag_anchor
            proposed = self._drag_start + delta
            start = self._snap_moving_range(proposed, length)
            self.start_lba = start
            self.end_lba_exclusive = start + length
        self.update()
        self.rangeChanged.emit(self.start_lba, self.end_lba_exclusive - 1)

    def leaveEvent(self, event):  # noqa: N802
        self._hover_position = None
        self._hovered_partition = None
        self.update()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        self._drag_mode = None
        self.setCursor(Qt.CursorShape.ArrowCursor)


class SshTestWorker(QThread):
    result = Signal(bool, str)

    def __init__(self, host: str, user: str, port: int, directory: str, parent=None):
        super().__init__(parent)
        self.host = host
        self.user = user
        self.port = port
        self.directory = directory

    def run(self):
        target = f"{self.user}@{self.host}" if self.user else self.host
        command = f"test -d {remote_shell_path(self.directory)} && test -w {remote_shell_path(self.directory)}"
        try:
            proc = subprocess.run(
                [resolve_command("ssh") or "ssh", "-p", str(self.port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=10", target, command],
                capture_output=True,
                text=True,
                timeout=14,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if proc.returncode == 0:
                self.result.emit(True, tr("SSH подключение работает; каталог доступен для записи."))
            else:
                self.result.emit(False, proc.stderr.strip() or tr("SSH-проверка не пройдена. Проверь ключи, хост и каталог."))
        except Exception as exc:
            self.result.emit(False, str(exc))


class SmbWorker(QThread):
    result = Signal(bool, str, str)

    def __init__(self, client: PrivilegedClient, action: str, *, share: str = "", username: str = "", password: str = "", domain: str = "", parent=None):
        super().__init__(parent)
        self.client = client
        self.action = action
        self.share = share
        self.username = username
        self.password = password
        self.domain = domain

    def run(self):
        try:
            if self.action == "mount":
                mountpoint = self.client.mount_smb(self.share, self.username, self.password, self.domain)
                self.result.emit(True, mountpoint, tr("SMB-ресурс подключён."))
            else:
                self.client.unmount_smb()
                self.result.emit(True, "", tr("SMB-ресурс отключён."))
        except Exception as exc:
            self.result.emit(False, "", str(exc))
        finally:
            # Do not keep a password in a reusable QThread object.
            self.password = ""


class SourceDiskScan(QThread):
    """Connect to the SSH source once and enumerate its disks on that session."""

    def __init__(self, source: LinuxSSHSource, parent=None):
        super().__init__(parent)
        self.source = source
        self.disks: list[Disk] = []
        self.error = ""
        self.host_key_error: UnknownHostKeyError | None = None
        self.client = None

    def run(self):
        try:
            if self.source.password:
                self.client = self.source.connect()
                self.disks = self.source.disks(client=self.client)
            else:
                self.disks = self.source.disks()
        except UnknownHostKeyError as error:
            self.error = str(error)
            self.host_key_error = error
            if self.client is not None:
                self.client.close()
                self.client = None
        except Exception as error:
            self.error = str(error)
            if self.client is not None:
                self.client.close()
                self.client = None


class MainWindow(QMainWindow):
    messages = QMessageBox

    def __init__(self):
        super().__init__()
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowTitle(WINDOW_TITLE)
        self.resize(1120, 800)
        self.setMinimumSize(780, 590)
        self.disks: list[Disk] = []
        self.active_worker: OperationWorker | None = None
        self.source_scan: SourceDiskScan | None = None
        self.scanned_source: LinuxSSHSource | None = None
        self.source_client = None
        self.privileged_client = PrivilegedClient()
        self._privilege_prompt_started = False
        self.ssh_test_worker: SshTestWorker | None = None
        self.smb_worker: SmbWorker | None = None
        self.smb_mountpoint: str | None = None
        self.smb_directory: str | None = None
        self.ssh_connection_ok = False
        self.image_uncompressed_bytes: int | None = None
        self.image_sectors: int | None = None
        self._updating_range = False
        self._validation_attempted = {"storage": False, "operation": False}
        self._storage_conflict_error: str | None = None
        self.settings_file = settings_path()
        self.settings = Settings()
        settings_error = ""
        try:
            self.settings = Settings.load(self.settings_file)
        except (OSError, ValueError) as exc:
            settings_error = str(exc)

        central = QWidget()
        self.setCentralWidget(central)
        self.size_grip = QSizeGrip(central)
        self.size_grip.setFixedSize(16, 16)
        root = QVBoxLayout(central)
        root.setContentsMargins(14, 8, 14, 12)
        root.setSpacing(8)

        self.title_bar = FramelessTitleBar(self)
        self.title_bar.about_button.clicked.connect(self._open_about)
        QShortcut("F1", self, activated=self.title_bar.about_button.click)
        self.title_bar.settings_button.clicked.connect(self._open_settings)
        root.addWidget(self.title_bar)
        self.privilege_status = self.title_bar.privilege_status
        self.privilege_retry_button = self.title_bar.privilege_retry_button
        self.windows_ssh_notice = self.title_bar.windows_ssh_notice
        self.privilege_retry_button.clicked.connect(self.start_privileged_service)

        self.privilege_timer = QTimer(self)
        self.privilege_timer.setInterval(250)
        self.privilege_timer.timeout.connect(self._update_privilege_status)
        if os.name == "nt":
            self.privilege_status.setText(tr("UAC: подготовка доступа к физическим дискам…"))
            self.privilege_retry_button.setVisible(False)
        self.privilege_timer.start()

        self.mode_switch = QWidget()
        mode_row = QHBoxLayout(self.mode_switch)
        mode_row.setContentsMargins(0, 0, 0, 0)
        self.read_button = QPushButton(tr("[F2]  Чтение"))
        self.write_button = QPushButton(tr("[F3]  Запись"))
        self.write_button.setObjectName("writeMode")
        for button in (self.read_button, self.write_button):
            button.setCheckable(True)
            button.setMinimumHeight(38)
            button.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            button.setStyleSheet("font-size: 17px; font-weight: 700;")
            mode_row.addWidget(button)
        self.read_button.clicked.connect(lambda: self.set_mode("read"))
        self.write_button.clicked.connect(lambda: self.set_mode("write"))
        for key, button in (("F2", self.read_button), ("F3", self.write_button)):
            QShortcut(key, button, activated=button.click)
            button.setToolTip(key)
        root.addWidget(self.mode_switch)

        self.forms_scroll = QScrollArea()
        self.forms_scroll.setObjectName("formsScroll")
        self.forms_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.forms_scroll.setWidgetResizable(True)
        self.forms_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        forms = QWidget()
        forms_layout = QVBoxLayout(forms)
        forms_layout.setContentsMargins(0, 0, 6, 0)
        forms_layout.setSpacing(10)
        self.forms_scroll.setWidget(forms)
        root.addWidget(self.forms_scroll, 1)

        self.storage_group = FormSection("")
        self.operation_group = FormSection("")
        self.route = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self.route_arrow = QLabel("→")
        self.route_arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        neon(self.route_arrow, "#00ffcc")
        self.route.addWidget(self.operation_group, 1, Qt.AlignmentFlag.AlignTop)
        self.route.addWidget(self.route_arrow)
        self.route.addWidget(self.storage_group, 1, Qt.AlignmentFlag.AlignTop)
        forms_layout.addLayout(self.route)

        storage_layout = self.storage_group.content_layout
        storage_layout.setSpacing(4)
        top_storage = QHBoxLayout()
        top_storage.setContentsMargins(0, 0, 0, 0)
        top_storage.setSpacing(8)
        storage_type_label = QLabel(tr("Хранилище:"))
        storage_type_label.setFixedWidth(124)
        top_storage.addWidget(storage_type_label)
        self.storage_kind = FormComboBox()
        self.storage_kind.addItem(tr("Локальная папка"), "local")
        self.storage_kind.addItem(tr("SSH-сервер"), "ssh")
        self.storage_kind.addItem(tr("SMB-сервер"), "smb")
        self.storage_kind.setItemData(0, tr("Уже доступная папка в файловой системе, включая внешние и заранее смонтированные ресурсы."), Qt.ItemDataRole.ToolTipRole)
        self.storage_kind.setItemData(1, tr("Удалённый каталог по SSH. Используется системный SSH-клиент и настройки текущего пользователя."), Qt.ItemDataRole.ToolTipRole)
        self.storage_kind.setItemData(2, tr("Подключить //сервер/ресурс прямо здесь; потребуются логин, пароль и при необходимости домен."), Qt.ItemDataRole.ToolTipRole)
        self.storage_kind.currentIndexChanged.connect(self._storage_changed)
        self.storage_kind.setMinimumWidth(230)
        top_storage.addWidget(self.storage_kind, 1)
        storage_layout.addLayout(top_storage)

        self.storage_stack = QStackedWidget()
        self.storage_stack.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self.local_page = self._make_directory_page(tr("Каталог:"))
        self.smb_page = self._make_smb_page()
        self.ssh_page = self._make_ssh_page()
        for page in (self.local_page[0], self.ssh_page, self.smb_page):
            page.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.storage_stack.addWidget(page)
        storage_layout.addWidget(self.storage_stack)

        image_row = QHBoxLayout()
        image_row.setContentsMargins(0, 0, 0, 0)
        image_row.setSpacing(8)
        self.image_label = QLabel(tr("Новый образ:"))
        self.image_label.setFixedWidth(124)
        image_row.addWidget(self.image_label)
        self.image_selection_stack = QStackedWidget()
        self.image_selection_stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        image_row.addWidget(self.image_selection_stack, 1)

        read_image_page = QWidget()
        read_image_row = QHBoxLayout(read_image_page)
        read_image_row.setContentsMargins(0, 0, 0, 0)
        self.output_name = QLineEdit("disk-image.img.xz")
        self.output_name.setPlaceholderText(tr("Имя нового образа .img.xz"))
        read_image_row.addWidget(self.output_name, 1)
        self.choose_read_image_btn = QPushButton(tr("Выбрать…"))
        self.choose_read_image_btn.clicked.connect(self._choose_image_for_read)
        read_image_row.addWidget(self.choose_read_image_btn)
        self.image_selection_stack.addWidget(read_image_page)

        write_image_page = QWidget()
        write_image_row = QHBoxLayout(write_image_page)
        write_image_row.setContentsMargins(0, 0, 0, 0)
        self.image_combo = FormComboBox()
        self.image_combo.setMinimumWidth(100)
        self.image_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.image_combo.currentIndexChanged.connect(self._image_selected)
        write_image_row.addWidget(self.image_combo, 1)
        self.choose_write_image_btn = QPushButton(tr("Выбрать…"))
        self.choose_write_image_btn.clicked.connect(self._choose_image_for_write)
        write_image_row.addWidget(self.choose_write_image_btn)
        self.refresh_images_btn = QPushButton(tr("Обновить"))
        self.refresh_images_btn.clicked.connect(self.refresh_images)
        write_image_row.addWidget(self.refresh_images_btn)
        self.image_selection_stack.addWidget(write_image_page)
        storage_layout.addLayout(image_row)

        operation_layout = self.operation_group.content_layout
        operation_layout.setSpacing(4)
        self.source_row = QWidget()
        source_row = QHBoxLayout(self.source_row)
        source_row.setContentsMargins(0, 0, 0, 0)
        source_label = QLabel(tr("Источник:"))
        source_label.setFixedWidth(100)
        source_row.addWidget(source_label)
        self.read_source = FormComboBox()
        self.read_source.addItem(tr("Локальный диск"), "local")
        self.read_source.addItem(tr("Linux по SSH"), "linux-ssh")
        source_row.addWidget(self.read_source, 1)
        operation_layout.addWidget(self.source_row)
        self.write_target = QLabel(tr("Локальный диск · данные в диапазоне будут заменены"))
        self.write_target.setWordWrap(True)
        self.write_target.setMinimumHeight(36)
        self.write_target.setStyleSheet("color: #ff9add;")
        operation_layout.addWidget(self.write_target)

        self.source_fields = QWidget()
        source_fields = QGridLayout(self.source_fields)
        source_fields.setContentsMargins(0, 0, 0, 0)
        self.source_host = QLineEdit()
        self.source_host.setPlaceholderText(tr("IP-адрес, имя хоста или SSH-псевдоним"))
        source_fields.addWidget(QLabel(tr("Хост:")), 0, 0)
        source_fields.addWidget(self.source_host, 0, 1)
        self.source_user = QLineEdit()
        self.source_user.setPlaceholderText(tr("Пользователь (необязательно)"))
        source_fields.addWidget(QLabel(tr("Логин:")), 1, 0)
        source_fields.addWidget(self.source_user, 1, 1)
        self.source_port = QLineEdit("22")
        self.source_port.setValidator(QIntValidator(1, 65535, self))
        self.source_port.setFixedWidth(100)
        self.source_port.setPlaceholderText("22")
        source_fields.addWidget(QLabel(tr("SSH-порт:")), 0, 2)
        source_fields.addWidget(self.source_port, 0, 3)
        self.source_password = QLineEdit()
        self.source_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.source_password.setPlaceholderText(tr("Пусто — вход по ключу"))
        self.source_password.setToolTip(
            tr("Пароль SSH не сохраняется. При первом подключении DiskStream покажет отпечаток ключа хоста "
            "и после подтверждения добавит его в ~/.ssh/known_hosts.")
        )
        source_fields.addWidget(QLabel(tr("Пароль SSH:")), 1, 2)
        source_fields.addWidget(self.source_password, 1, 3, 1, 2)
        self.source_freeze = FormCheckBox(tr("Заморозить ФС на время чтения (fsfreeze)"))
        self.source_freeze.setToolTip(
            tr("Временно замораживает запись на смонтированные файловые системы источника на время чтения "
            "и размораживает после. Нужен sudo (пароль SSH или sudo без пароля) и util-linux с fsfreeze.")
        )
        source_fields.setColumnStretch(1, 2)
        source_fields.setColumnStretch(4, 1)
        QWidget.setTabOrder(self.source_host, self.source_port)
        QWidget.setTabOrder(self.source_port, self.source_user)
        QWidget.setTabOrder(self.source_user, self.source_password)
        self.source_fields.hide()
        operation_layout.addWidget(self.source_fields)
        self.source_summary = QLabel()
        self.source_summary.setTextFormat(Qt.TextFormat.PlainText)
        self.source_summary.setWordWrap(True)
        self.source_summary.setStyleSheet("color: #81ffb0;")
        self.source_summary.hide()
        operation_layout.addWidget(self.source_summary)
        self.source_freeze.hide()
        operation_layout.addWidget(self.source_freeze)
        QWidget.setTabOrder(self.source_password, self.source_freeze)

        self.disk_map = DiskMapWidget()
        self.disk_map.rangeChanged.connect(self._map_range_changed)

        disk_row = QHBoxLayout()
        disk_label = QLabel(tr("Диск:"))
        disk_label.setFixedWidth(100)
        disk_row.addWidget(disk_label)
        self.disk_combo = FormComboBox()
        self.disk_combo.setMinimumWidth(140)
        self.disk_combo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.disk_combo.currentIndexChanged.connect(self._disk_changed)
        disk_row.addWidget(self.disk_combo, 1)
        self.refresh_disks_btn = QPushButton(tr("Обновить диски"))
        self.refresh_disks_btn.clicked.connect(self.refresh_disks)
        disk_row.addWidget(self.refresh_disks_btn)
        self.source_scan_status = QWidget()
        scan_row = QHBoxLayout(self.source_scan_status)
        scan_row.setContentsMargins(0, 0, 0, 0)
        scan_progress = QProgressBar()
        scan_progress.setObjectName("sourceScanProgress")
        scan_progress.setRange(0, 0)
        scan_progress.setTextVisible(False)
        scan_progress.setFixedSize(72, 10)
        scan_row.addWidget(scan_progress)
        self.source_scan_label = QLabel()
        self.source_scan_label.setWordWrap(True)
        scan_row.addWidget(self.source_scan_label, 1)
        self.source_scan_status.hide()
        self.show_loop_checkbox = FormCheckBox(tr("Показывать loop-устройства"))
        self.show_loop_checkbox.setVisible(os.name != "nt")
        self.show_loop_checkbox.setToolTip(
            tr("Показывать /dev/loop* в списке. Linux создаёт такие устройства для Snap, "
            "контейнеров, образов и других системных задач; обычно они не нужны для "
            "выбора физического диска и скрыты по умолчанию. Включай для тестов образов.")
        )
        self.show_loop_checkbox.toggled.connect(self.refresh_disks)
        operation_layout.addLayout(disk_row)
        operation_layout.addWidget(self.source_scan_status)
        self.disk_details = QLabel()
        self.disk_details.setTextFormat(Qt.TextFormat.PlainText)
        self.disk_details.setMinimumHeight(36)
        self.disk_details.setWordWrap(True)
        self.disk_details.setStyleSheet("color: #b2a1ff;")
        neon(self.disk_details, "#7f48ff", 9)
        operation_layout.addWidget(self.disk_details)
        self.map_panel = FormSection(tr("КАРТА ДИСКА"))
        forms_layout.addWidget(self.map_panel)
        forms_layout.addStretch(1)
        operation_layout = self.map_panel.content_layout
        operation_layout.addWidget(self.disk_map, 1)

        self.clone_gpt_checkbox = FormCheckBox(tr("Резервная GPT в конце образа / диска"))
        self.clone_gpt_checkbox.setChecked(True)
        self.clone_gpt_checkbox.setToolTip(
            tr("ЧТЕНИЕ: работает при начале с LBA 0. Первичная GPT используется для создания резервной GPT "
            "в самом конце образа. Если выбранный диапазон не оставляет места после последнего раздела, "
            "DiskStream автоматически увеличит конец диапазона на нужное число секторов. Последний раздел "
            "не обрезается; размер образа соответственно увеличится.\n"
            "ЗАПИСЬ: при начале с LBA 0 резервная GPT переносится к последнему сектору целевого диска, "
            "а контрольные суммы пересчитываются.\n"
            "Для диапазона с ненулевого LBA и дисков без корректной GPT опция не применяется.")
        )
        self.clone_gpt_checkbox.setWhatsThis(
            tr("При чтении DiskStream проверяет первичную GPT и при необходимости автоматически "
            "увеличивает выбранный диапазон так, чтобы после последнего раздела поместились "
            "массив записей и резервный заголовок GPT. При записи резервная GPT переносится "
            "в последний логический сектор физического целевого диска. В обоих случаях "
            "пересчитываются CRC заголовков. Флажок действует только для диапазона с LBA 0.")
        )
        self.clone_gpt_checkbox.toggled.connect(self._refresh_section_statuses)
        disk_options = QHBoxLayout()
        disk_options.addWidget(self.clone_gpt_checkbox)
        disk_options.addStretch()
        disk_options.addWidget(self.show_loop_checkbox)
        operation_layout.addLayout(disk_options)

        # Size for both pages so switching modes does not move the map.
        self.mode_controls = QStackedWidget()
        self.mode_controls.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

        self.read_controls = QWidget()
        read_form = QGridLayout(self.read_controls)
        read_form.setContentsMargins(0, 3, 0, 3)
        read_form.setHorizontalSpacing(10)
        read_form.setVerticalSpacing(5)
        read_form.addWidget(QLabel(tr("Начальный LBA:")), 0, 0)
        self.read_start = QLineEdit("0")
        read_form.addWidget(self.read_start, 0, 1)
        read_form.addWidget(QLabel(tr("Конечный LBA (вкл.):")), 0, 2)
        self.read_end = QLineEdit("0")
        read_form.addWidget(self.read_end, 0, 3)
        read_form.addWidget(QLabel(tr("Сжатие:")), 2, 0)
        self.compression_combo = FormComboBox()
        self.compression_combo.addItem(tr("Быстрее · -1"), 1)
        self.compression_combo.addItem(tr("Баланс · -3"), 3)
        self.compression_combo.addItem(tr("Плотнее · -6"), 6)
        self.compression_combo.setCurrentIndex(1)
        self.compression_combo.setMaximumWidth(190)
        read_form.addWidget(self.compression_combo, 2, 1)
        self.read_hint = QLabel(tr("Разделы на карте — только визуальные ориентиры; в чтении доступны обе границы диапазона."))
        self.read_hint.setWordWrap(True)
        self.read_hint.setStyleSheet("color: #aab4bf; font-size: 13px;")
        read_form.addWidget(self.read_hint, 2, 2, 1, 2)
        read_form.setColumnStretch(1, 1)
        read_form.setColumnStretch(3, 1)
        self.read_start.editingFinished.connect(self._read_fields_changed)
        self.read_end.editingFinished.connect(self._read_fields_changed)
        self.read_start.textChanged.connect(self._refresh_section_statuses)
        self.read_end.textChanged.connect(self._refresh_section_statuses)
        self.output_name.textChanged.connect(self._refresh_section_statuses)
        self.mode_controls.addWidget(self.read_controls)

        self.write_controls = QWidget()
        write_form = QGridLayout(self.write_controls)
        write_form.setContentsMargins(0, 3, 0, 3)
        write_form.setHorizontalSpacing(10)
        write_form.setVerticalSpacing(5)
        self.lba0_checkbox = FormCheckBox(tr("Начало образа — LBA 0 (запись с начала диска)"))
        self.lba0_checkbox.setChecked(True)
        self.lba0_checkbox.toggled.connect(self._lba0_toggled)
        write_form.addWidget(self.lba0_checkbox, 0, 0, 1, 4)
        write_form.addWidget(QLabel(tr("Начальный LBA:")), 1, 0)
        self.write_start = QLineEdit("0")
        self.write_start.setReadOnly(True)
        self.write_start.editingFinished.connect(self._write_start_changed)
        write_form.addWidget(self.write_start, 1, 1)
        write_form.addWidget(QLabel(tr("Конечный LBA (вкл.):")), 1, 2)
        self.write_end = QLineEdit("0")
        self.write_end.setReadOnly(True)
        write_form.addWidget(self.write_end, 1, 3)
        self.write_hint = QLabel(tr("При снятой галочке образ перемещается целиком; его длина фиксирована."))
        self.write_hint.setWordWrap(True)
        self.write_hint.setStyleSheet("color: #aab4bf; font-size: 13px;")
        write_form.addWidget(self.write_hint, 2, 0, 1, 4)
        write_form.setColumnStretch(1, 1)
        write_form.setColumnStretch(3, 1)
        self.write_start.textChanged.connect(self._refresh_section_statuses)
        self.mode_controls.addWidget(self.write_controls)
        operation_layout.addWidget(self.mode_controls)

        self.validation_notice = QLabel("")
        self.validation_notice.setFixedHeight(22)
        self.validation_notice.setStyleSheet("color: #ff777f; font-weight: 600; padding-left: 4px;")
        root.addWidget(self.validation_notice)

        action_row = QHBoxLayout()
        self.route_summary = QLabel()
        self.route_summary.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.route_summary.setStyleSheet("color: #a4dcd7; padding-left: 6px;")
        action_row.addWidget(self.route_summary, 1)
        self.start_button = QPushButton(tr("Создать образ"))
        self.start_button.setMinimumHeight(46)
        self.start_glow = neon(self.start_button, "#05ffdf")
        self.start_button.clicked.connect(self.start_operation)
        self.start_button.setEnabled(False)
        action_row.addWidget(self.start_button)
        self.cancel_button = QPushButton(tr("Отмена"))
        self.cancel_button.setMinimumHeight(46)
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_operation)
        action_row.addWidget(self.cancel_button)
        root.addLayout(action_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedHeight(21)
        root.addWidget(self.progress)
        self.log_toggle_button = QToolButton()
        self.log_toggle_button.setCheckable(True)
        self.log_toggle_button.setChecked(False)
        self.log_toggle_button.setArrowType(Qt.ArrowType.RightArrow)
        self.log_toggle_button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.log_toggle_button.setText(tr("Показать журнал"))
        self.log_toggle_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.log_toggle_button.setMinimumHeight(30)
        self.log_toggle_button.setStyleSheet(
            "QToolButton { color: #aeb9c5; background: transparent; border: 0; "
            "padding: 4px 8px; font-size: 13px; font-weight: 600; text-align: left; }"
            "QToolButton:hover { color: #e6edf3; background: #222c38; border-radius: 5px; }"
        )
        self.log_toggle_button.toggled.connect(self._toggle_log)
        QShortcut("F4", self, activated=self.log_toggle_button.click)
        self.log_toggle_button.setToolTip("F4")
        root.addWidget(self.log_toggle_button)

        self.log_frame = QWidget()
        log_layout = QHBoxLayout(self.log_frame)
        log_layout.setContentsMargins(0, 0, 0, 0)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.document().setMaximumBlockCount(1000)
        self.log.setPlaceholderText(tr("Здесь появятся сообщения о ходе операции."))
        log_layout.addWidget(self.log, 1)
        self.log_copy_button = QToolButton(self.log_frame)
        self.log_copy_button.setText(tr("Копировать"))
        self.log_copy_button.setToolTip(tr("Скопировать весь журнал в буфер обмена"))
        self.log_copy_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.log_copy_button.setStyleSheet(
            "QToolButton { color: #8fa3b5; background: transparent; border: 0; "
            "padding: 3px 8px; font-size: 12px; font-weight: 600; }"
            "QToolButton:hover { color: #e6edf3; background: rgba(34, 44, 56, 180); border-radius: 4px; }"
        )
        self.log_copy_button.clicked.connect(self._copy_log)
        log_layout.addWidget(self.log_copy_button, 0, Qt.AlignmentFlag.AlignTop)
        self.log_frame.setFixedHeight(122)
        self.log_frame.setVisible(False)
        self.log.setVisible(False)
        root.addWidget(self.log_frame)

        self.local_page[1].textChanged.connect(self._storage_settings_changed)
        self.read_source.currentIndexChanged.connect(self._source_mode_changed)
        for endpoint_changed in (self.source_host.textChanged, self.source_user.textChanged, self.source_port.textChanged):
            endpoint_changed.connect(self.source_password.clear)
            endpoint_changed.connect(self._source_address_changed)
        self.source_password.textChanged.connect(self._source_address_changed)
        self.storage_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._apply_styles()
        self.set_mode("read")
        self.refresh_disks()
        self._storage_changed()
        self._update_image_selection()
        if os.name == "nt" and not resolve_command("ssh"):
            self.windows_ssh_notice.setText(
                tr("Для подключения по SSH включи «Клиент OpenSSH» в дополнительных компонентах Windows.")
            )
            self.windows_ssh_notice.setVisible(self.storage_kind.currentData() == "ssh")
        self._refresh_section_statuses()
        if settings_error:
            self._log(tr("Настройки не загружены: {0}", settings_error))

    def _open_about(self):
        if self.active_worker is not None:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("О программе"))
        dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dialog.setStyleSheet(stylesheet("QDialog { background: #090e20; } QLabel { color: #dfeaff; }", self.settings.theme))
        layout = QVBoxLayout(dialog)
        layout.setContentsMargins(40, 24, 40, 24)
        layout.setSpacing(14)
        title = QLabel(WINDOW_TITLE)
        title.setStyleSheet("color: #38f3dc; font-size: 20px; font-weight: bold;")
        layout.addWidget(title, alignment=Qt.AlignmentFlag.AlignCenter)
        mark = QLabel()
        mark.setAccessibleName("DK")
        pixmap = QPixmap(144, 144)
        pixmap.fill(Qt.GlobalColor.transparent)
        with QPainter(pixmap) as painter:
            QSvgRenderer(SIGNATURE).render(painter)
        pixmap.setDevicePixelRatio(2)
        mark.setPixmap(pixmap)
        layout.addWidget(mark, alignment=Qt.AlignmentFlag.AlignCenter)
        if message := greeting(self.settings.theme):
            wishes = QLabel(message)
            wishes.setStyleSheet("color: #ffd67b; font-weight: bold;")
            layout.addWidget(wishes, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(QLabel("© 2026 dimkvin · MIT"), alignment=Qt.AlignmentFlag.AlignCenter)
        close = QPushButton(tr("Закрыть"))
        close.clicked.connect(dialog.accept)
        layout.addWidget(close)
        dialog.open()

    def _open_settings(self):
        if self.active_worker and self.active_worker.isRunning():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(tr("Настройки DiskStream"))
        layout = QVBoxLayout(dialog)
        tool_settings = self._windows_tool_settings(dialog, layout) if os.name == "nt" else None
        save = FormCheckBox(tr("Сохранять настройки в DiskStream.ini рядом с программой"))
        save.setObjectName("saveSettings")
        save.setChecked(self.settings.persistent)
        language = FormComboBox()
        for code, name in LANGUAGES.items():
            language.addItem(name, code)
        language.setCurrentIndex(language.findData(self.settings.language))
        layout.addWidget(QLabel(tr("Язык после перезапуска / Language after restart")))
        layout.addWidget(language)
        theme = FormComboBox()
        theme.setObjectName("themePicker")
        theme.setAccessibleName(tr("Оформление"))
        for code, name in theme_names().items():
            theme.addItem(name, code)
        theme.setCurrentIndex(theme.findData(self.settings.theme))
        layout.addWidget(QLabel(tr("Оформление")))
        layout.addWidget(theme)
        sound = FormCheckBox(tr("Тихий звук при успешном завершении"))
        sound.setObjectName("sound")
        sound.setChecked(self.settings.sound)
        sound.toggled.connect(lambda enabled: _chime.play() if enabled else None)
        layout.addWidget(sound)
        def reset_language(checked):
            if not checked:
                language.setCurrentIndex(language.findData("ru"))

        language.activated.connect(lambda _: save.setChecked(True))
        save.toggled.connect(reset_language)
        layout.addWidget(save)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText(tr("Отмена"))
        layout.addWidget(buttons)
        buttons.rejected.connect(dialog.reject)

        def apply_settings():
            try:
                if tool_settings is None:
                    updated = replace(self.settings, persistent=save.isChecked())
                else:
                    updated = tool_settings(save.isChecked())
                    updated.xz_path(self.settings_file.parent)
                updated = replace(updated, language=language.currentData(), theme=theme.currentData(),
                                  sound=sound.isChecked())
                if updated != self.settings:
                    updated.save(self.settings_file, self.settings)
            except (DiskStreamError, OSError, ValueError) as exc:
                QMessageBox.warning(dialog, tr("Настройки не сохранены"), str(exc))
                return
            changed_theme = updated.theme != self.settings.theme
            changed_tools = (updated.xz_folder != self.settings.xz_folder or
                             updated.windows_tools_folder != self.settings.windows_tools_folder)
            self.settings = updated
            dialog.accept()
            if changed_theme:
                self._apply_styles()
            if changed_tools:
                self._image_selected()

        buttons.accepted.connect(apply_settings)
        dialog.exec()

    def _windows_tool_settings(self, dialog: QDialog, layout: QVBoxLayout):
        dialog.setMinimumWidth(560)
        layout.addWidget(QLabel(tr("Одна папка с dd.exe и xz.exe:")))
        folder = QLineEdit(self.settings.windows_tools_folder)
        folder.setReadOnly(True)
        folder.setPlaceholderText(tr("Программы DiskStream или системный XZ"))
        layout.addWidget(folder)
        controls = QHBoxLayout()
        choose = QPushButton(tr("Выбрать папку…"))
        reset = QPushButton(tr("По умолчанию"))
        controls.addWidget(choose)
        controls.addWidget(reset)
        layout.addLayout(controls)
        versions = QLabel()
        versions.setWordWrap(True)
        versions.setTextFormat(Qt.TextFormat.PlainText)
        versions.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        versions.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        layout.addWidget(versions)
        notice = QLabel(tr("Windows попросит подтвердить запуск внешнего DD с правами администратора перед каждой операцией."))
        notice.setWordWrap(True)
        layout.addWidget(notice)
        legacy_xz = self.settings.xz_folder

        def candidate(persistent=False):
            return replace(self.settings, xz_folder=legacy_xz, persistent=persistent, windows_tools_folder=folder.text())

        def show_versions():
            lines = []
            settings = candidate()
            for name, label, version in (("dd", "DD", dd_version), ("xz", "XZ", xz_version)):
                try:
                    if name == "xz":
                        path = Path(self._xz_command(settings))
                    elif settings.windows_tools_folder:
                        path = (Path(settings.windows_tools_folder) / "dd.exe").resolve()
                    else:
                        command = resolve_command("dd")
                        if not command:
                            raise DiskStreamError(tr("dd.exe не найден"))
                        path = Path(command)
                except (DiskStreamError, OSError, ValueError) as exc:
                    lines.append(str(exc))
                    continue
                try:
                    details = version(path)
                except (DiskStreamError, OSError, ValueError) as exc:
                    details = str(exc)
                lines.append(tr("Путь к {0}: {1}\n{2}", label, path, details))
            versions.setText("\n\n".join(lines))
            if dialog.isVisible():
                dialog.adjustSize()

        def select_folder():
            selected = QFileDialog.getExistingDirectory(dialog, tr("Папка с DD и XZ"), folder.text())
            if selected:
                folder.setText(str(Path(selected)))
                folder.setCursorPosition(0)
                show_versions()

        def reset_folder():
            nonlocal legacy_xz
            legacy_xz = ""
            folder.clear()
            show_versions()

        def validated_settings(persistent):
            settings = candidate(persistent)
            if settings.windows_tools_folder:
                external_dd(settings.windows_tools_folder)
                xz_version(settings.xz_path(self.settings_file.parent))
            return settings

        choose.clicked.connect(select_folder)
        reset.clicked.connect(reset_folder)
        show_versions()
        return validated_settings

    def _xz_command(self, settings: Settings | None = None) -> str:
        custom = (settings or self.settings).xz_path(self.settings_file.parent)
        command = str(custom) if custom is not None else resolve_command("xz")
        if command is None:
            if os.name == "nt":
                raise DiskStreamError(tr("Не найден XZ. Проверь установку или выбери папку с DD и XZ в настройках."))
            raise DiskStreamError(tr("Не найден системный XZ. Установи пакет xz-utils (или xz в твоём дистрибутиве)."))
        return str(Path(command).absolute())

    def _storage_settings_changed(self, *_):
        self._storage_conflict_error = None
        self._refresh_section_statuses()

    def _storage_validation_error(self) -> str | None:
        if self._storage_conflict_error:
            return self._storage_conflict_error

        kind = self.storage_kind.currentData()
        reading = self.read_button.isChecked()

        if kind == "ssh":
            if not resolve_command("ssh"):
                return tr("Не найден системный SSH-клиент. Установи OpenSSH Client и повтори.")
            if not self.ssh_host.text().strip() or not self.ssh_directory.text().strip():
                return tr("Сначала укажите SSH-сервер и каталог хранилища.")
            if not self.ssh_connection_ok:
                return tr("Сначала проверьте SSH-хранилище кнопкой «Проверить SSH».")
            if reading:
                try:
                    validate_filename(self.output_name.text())
                except DiskStreamError as exc:
                    return str(exc)
            elif not self.image_combo.currentData():
                return tr("Сначала выберите существующий образ на SSH-сервере.")
        else:
            if kind == "smb" and not self.smb_mountpoint:
                return tr("Сначала подключите SMB-ресурс: укажите адрес, логин и пароль.")
            directory_text = self.storage_directory()
            directory = Path(directory_text).expanduser() if directory_text else None
            if directory is None or not directory.is_dir():
                return tr("Сначала выберите или подключите каталог хранилища образов.")
            if reading:
                try:
                    validate_filename(self.output_name.text())
                except DiskStreamError as exc:
                    return str(exc)
                if not os.access(directory, os.W_OK):
                    return tr("У выбранного каталога нет прав на запись. Выберите другое хранилище.")
            else:
                name = self.image_combo.currentData()
                if not name:
                    return tr("Сначала выберите существующий образ в хранилище.")
                image_path = directory / name
                if not image_path.is_file() or not os.access(image_path, os.R_OK):
                    return tr("Выбранный образ недоступен для чтения. Обновите список образов.")

        if not reading and not self.image_uncompressed_bytes:
            return tr("Не удалось определить распакованный размер образа. Выберите другой образ.")
        return None

    def _operation_validation_error(self) -> str | None:
        if self._using_linux_source():
            if not 1 <= self._linux_source().port <= 65535:
                return tr("Некорректный SSH-порт (1–65535).")
            if self.scanned_source != self._linux_source() or not self._source_session_alive():
                self._update_source_scan_status()
                return tr("Подключите источник кнопкой «Подключить».")
        disk = self.current_disk()
        if not disk:
            return tr("Сначала выберите диск или блочное устройство.")
        try:
            if self.read_button.isChecked():
                start = parse_lba(self.read_start.text(), tr("Начальный LBA"))
                end = parse_lba(self.read_end.text(), tr("Конечный LBA"))
                validate_range(start, end, disk)
            else:
                if not self.image_uncompressed_bytes:
                    return tr("Сначала выберите образ в хранилище.")
                if self.image_uncompressed_bytes % disk.logical_sector_size:
                    return tr("Размер образа не кратен размеру логического сектора диска.")
                start = 0 if self.lba0_checkbox.isChecked() else parse_lba(self.write_start.text(), tr("Начальный LBA"))
                sectors = self.image_uncompressed_bytes // disk.logical_sector_size
                if start < 0 or start + sectors > disk.sectors:
                    return tr("Образ не помещается в выбранном положении на целевом диске.")
                if disk.has_mounted_partitions and os.name != "nt":
                    return tr("На целевом диске есть смонтированные разделы — сначала размонтируйте их.")
                if disk.active_swaps:
                    return tr("На целевом диске есть активный swap — сначала отключите его.")
                if disk.read_only:
                    return tr("Целевой диск доступен только для чтения.")
                if os.name == "nt" and (disk.is_boot or disk.is_system):
                    role = tr("загрузочный") if disk.is_boot else tr("системный")
                    return tr("Запись на {0} диск Windows запрещена. Выбери отдельный накопитель.", role)
        except DiskStreamError as exc:
            return str(exc)
        return None

    def _refresh_section_statuses(self, *_):
        disk = self.current_disk()
        count = self.disk_map.end_lba_exclusive - self.disk_map.start_lba
        if disk and count > 0:
            extent = tr("весь диск") if count == disk.sectors and not self.disk_map.start_lba else tr("диапазон")
            self.route_summary.setText(f"{format_bytes(count * disk.logical_sector_size)} · {extent}")
        else:
            self.route_summary.clear()
        errors = {
            "storage": self._storage_validation_error(),
            "operation": self._operation_validation_error(),
        }
        sections = {"storage": self.storage_group, "operation": self.operation_group}
        for name, section in sections.items():
            if errors[name] is None:
                section.set_status("valid")
            elif self._validation_attempted[name]:
                section.set_status("invalid")
            else:
                section.set_status("neutral")
        if any(self._validation_attempted.values()) and any(errors.values()):
            self.validation_notice.setText(errors["storage"] or errors["operation"] or "")
        elif not any(errors.values()):
            self.validation_notice.clear()

    def _validate_before_start(self) -> bool:
        self._validation_attempted["storage"] = True
        self._validation_attempted["operation"] = True
        storage_error = self._storage_validation_error()
        operation_error = self._operation_validation_error()
        self._refresh_section_statuses()
        if storage_error:
            self.validation_notice.setText(storage_error)
            self.forms_scroll.ensureWidgetVisible(self.storage_group.header)
            self._log(tr("Проверка не пройдена: {0}", storage_error))
            return False
        if operation_error:
            self.validation_notice.setText(operation_error)
            self.forms_scroll.ensureWidgetVisible(self.operation_group.header)
            self._log(tr("Проверка не пройдена: {0}", operation_error))
            return False
        self.validation_notice.clear()
        return True

    def _apply_styles(self):
        mono = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        self.setFont(mono)
        window_style = """
            QMainWindow, QWidget { background: #090e20; color: #dfeaff; font-size: 14px; font-family: "__mono__"; }
            QLabel, QCheckBox { background: transparent; }
            QWidget#sectionContent { background: transparent; border: 0; }
            QPushButton {
                background: #171b3b; border: 1px solid #485683; border-left-width: 3px; border-radius: 0;
                padding: 4px 10px; min-height: 25px;
            }
            QPushButton:hover { background: #302358; border-color: #c493ff; color: #f3edff; }
            QPushButton:checked { background: #24f4dc; color: #021b26; border-color: #6afff0; }
            QPushButton#writeMode:checked { background: #ff63ce; color: #270622; border-color: #ff9add; }
            QPushButton:disabled { color: #78838f; background: #222a33; }
            QPushButton:focus { border-color: #ecf8ff; }
            QCheckBox { spacing: 8px; }
            QCheckBox::indicator { width: 18px; height: 18px; }
            QScrollBar:vertical { width: 11px; background: #1b2530; border-radius: 5px; }
            QScrollBar::handle:vertical { background: #66798c; border-radius: 5px; min-height: 28px; }
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
            QProgressBar { border: 1px solid #415987; text-align: center; background: #10152d; min-height: 20px; }
            QProgressBar::chunk { background: #6440b5; border-right: 2px solid #72fffa; }
            QProgressBar#sourceScanProgress { min-height: 8px; max-height: 8px; border-radius: 4px; }
            QProgressBar#sourceScanProgress::chunk { border-radius: 3px; }
            QToolButton { text-align: left; }
        """.replace("__mono__", mono.family())

        # Apply the input palette directly to each editor as well as the window.
        # A stylesheet attached to the section content QWidget used to shadow
        # the parent rules on some Qt platform styles; direct rules avoid that.
        input_style = """
            QLineEdit, QComboBox, QSpinBox, QPlainTextEdit {
                color: #edf3f8; background-color: #101923;
                border: 1px solid #394b5b; border-left-width: 3px; border-radius: 0;
                padding: 4px 7px; min-height: 26px;
                selection-background-color: #3478ad; selection-color: #ffffff;
            }
            QLineEdit:hover, QComboBox:hover, QSpinBox:hover, QPlainTextEdit:hover {
                border-color: #b087ff;
            }
            QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus {
                border-color: #16ffe6; border-left-color: #16ffe6; background-color: #102d3a;
            }
            QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QPlainTextEdit:disabled {
                color: #8593a1; background-color: #1b242e; border-color: #3d4a57;
            }
            QComboBox::drop-down {
                subcontrol-origin: padding; subcontrol-position: top right;
                width: 30px;
            }
            QComboBox::down-arrow { image: none; }
            QComboBox QAbstractItemView {
                color: #edf3f8; background: #1b2530;
                selection-background-color: #245c86; border: 1px solid #536577;
            }
        """
        theme = self.settings.theme
        window_style = stylesheet(window_style, theme)
        input_style = stylesheet(input_style, theme)
        self.setStyleSheet(window_style + input_style)
        for section in self.findChildren(FormSection):
            section.setProperty("theme", theme)
            section.set_status(section.status)
        bar = self.title_bar
        bar.ribbon.setVisible(theme != "neon")
        tint = ""
        if theme != "neon":
            tint = f"color: {PALETTES[theme].focus};"
            pixmap = QPixmap(360, 28)
            pixmap.fill(Qt.GlobalColor.transparent)
            with QPainter(pixmap) as painter:
                QSvgRenderer(ribbon(theme)).render(painter)
            pixmap.setDevicePixelRatio(2)
            bar.ribbon.setPixmap(pixmap)
        bar.title.setStyleSheet("font-size: 23px; font-weight: 700; background: transparent;" + tint)
        bar.title.ensurePolished()
        bar.title.setMinimumWidth(bar.title.sizeHint().width())
        input_widgets = (
            *self.findChildren(QLineEdit),
            *self.findChildren(QComboBox),
            *self.findChildren(QPlainTextEdit),
        )
        for input_widget in input_widgets:
            input_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            input_widget.setStyleSheet(input_style)

    def _make_directory_page(self, label: str):
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        field_label = QLabel(label)
        field_label.setFixedWidth(124)
        layout.addWidget(field_label)
        edit = QLineEdit(str(Path.home()))
        layout.addWidget(edit, 1)
        button = QPushButton(tr("Выбрать…"))
        button.clicked.connect(lambda _=False, e=edit: self._choose_directory(e))
        layout.addWidget(button)
        return page, edit

    def _make_smb_page(self):
        page = QWidget()
        layout = QGridLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(4)

        self.smb_share = QLineEdit()
        self.smb_share.setPlaceholderText("//server/share")
        self.smb_username = QLineEdit()
        self.smb_username.setPlaceholderText(tr("логин"))
        self.smb_password = QLineEdit()
        self.smb_password.setPlaceholderText(tr("пароль"))
        self.smb_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.smb_domain = QLineEdit()
        self.smb_domain.setPlaceholderText(tr("домен (необязательно)"))

        layout.addWidget(QLabel(tr("Ресурс:")), 0, 0)
        layout.addWidget(self.smb_share, 0, 1, 1, 2)
        layout.addWidget(QLabel(tr("Логин:")), 0, 3)
        layout.addWidget(self.smb_username, 0, 4, 1, 2)
        layout.addWidget(QLabel(tr("Пароль:")), 1, 0)
        layout.addWidget(self.smb_password, 1, 1, 1, 2)
        layout.addWidget(QLabel(tr("Домен:")), 1, 3)
        layout.addWidget(self.smb_domain, 1, 4)

        self.smb_connect_button = QPushButton(tr("Подключить"))
        self.smb_connect_button.clicked.connect(self.mount_smb)
        layout.addWidget(self.smb_connect_button, 1, 5)

        self.smb_status = QLabel(tr("SMB — сетевой каталог с отдельной авторизацией. Пароль используется только для подключения и не сохраняется."))
        self.smb_status.setWordWrap(True)
        self.smb_status.setStyleSheet("color: #aab4bf;")
        layout.addWidget(self.smb_status, 2, 0, 1, 4)
        self.smb_directory_button = QPushButton(tr("Папка…"))
        self.smb_directory_button.setEnabled(False)
        self.smb_directory_button.clicked.connect(self._choose_smb_directory)
        layout.addWidget(self.smb_directory_button, 2, 4)
        self.smb_disconnect_button = QPushButton(tr("Отключить"))
        self.smb_disconnect_button.setEnabled(False)
        self.smb_disconnect_button.clicked.connect(self.unmount_smb)
        layout.addWidget(self.smb_disconnect_button, 2, 5)

        return page

    def _make_ssh_page(self):
        page = QWidget()
        layout = QGridLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(5)
        self.ssh_host = QLineEdit()
        self.ssh_host.setPlaceholderText(tr("backup.example.net или IP"))
        self.ssh_user = QLineEdit()
        self.ssh_user.setPlaceholderText(tr("пользователь"))
        self.ssh_port = QLineEdit("22")
        self.ssh_port.setValidator(QIntValidator(1, 65535, self))
        self.ssh_port.setFixedWidth(70)
        self.ssh_directory = QLineEdit("/backup")
        self.ssh_directory.setPlaceholderText(tr("/путь/к/каталогу"))
        layout.addWidget(QLabel(tr("Хост:")), 0, 0)
        layout.addWidget(self.ssh_host, 0, 1)
        layout.addWidget(QLabel(tr("Логин:")), 0, 2)
        layout.addWidget(self.ssh_user, 0, 3)
        layout.addWidget(QLabel(tr("Порт:")), 0, 4)
        layout.addWidget(self.ssh_port, 0, 5)
        layout.addWidget(QLabel(tr("Каталог:")), 1, 0)
        layout.addWidget(self.ssh_directory, 1, 1, 1, 4)
        self.ssh_test_button = QPushButton(tr("Проверить SSH"))
        self.ssh_test_button.clicked.connect(self.test_ssh)
        layout.addWidget(self.ssh_test_button, 1, 5)
        self.ssh_status = QLabel(tr("Для доступа к хранилищу нужен SSH-ключ."))
        self.ssh_status.setWordWrap(True)
        self.ssh_status.setStyleSheet("color: #aab4bf;")
        layout.addWidget(self.ssh_status, 2, 0, 1, 6)
        self.ssh_host.textChanged.connect(self._ssh_settings_changed)
        self.ssh_user.textChanged.connect(self._ssh_settings_changed)
        self.ssh_port.textChanged.connect(self._ssh_settings_changed)
        self.ssh_directory.textChanged.connect(self._ssh_settings_changed)
        return page

    def _ssh_settings_changed(self, *_):
        self.ssh_connection_ok = False
        self.ssh_status.setStyleSheet("color: #aab4bf;")
        if self.ssh_host.text().strip() and self.ssh_directory.text().strip():
            self.ssh_status.setText(tr("Настройки изменены. Проверьте подключение заново."))
        self._refresh_section_statuses()

    def _choose_directory(self, edit: QLineEdit):
        directory = QFileDialog.getExistingDirectory(
            self, tr("Выбрать каталог образов"), edit.text() or str(Path.home())
        )
        if directory:
            edit.setText(directory)
            self.refresh_images()

    def _update_image_selection(self):
        is_read = self.read_button.isChecked()
        self.image_selection_stack.setCurrentIndex(0 if is_read else 1)
        kind = self.storage_kind.currentData()
        local_browse = kind in {"local", "smb"}
        self.choose_write_image_btn.setVisible(local_browse)
        self.choose_read_image_btn.setText(tr("Выбрать…") if local_browse else tr("Имя на сервере…"))
        self.choose_read_image_btn.setToolTip(
            tr("Открыть системный диалог сохранения образа") if local_browse
            else tr("Указать имя файла в удалённом каталоге SSH")
        )

    def _storage_changed(self, *_):
        self._storage_conflict_error = None
        kind = self.storage_kind.currentData()
        index = {"local": 0, "ssh": 1, "smb": 2}.get(kind, 0)
        self.storage_stack.setCurrentIndex(index)
        self.windows_ssh_notice.setVisible(kind == "ssh" and bool(self.windows_ssh_notice.text()))
        self._fit_storage_page()
        self._update_image_selection()
        self.refresh_images()
        self._refresh_section_statuses()

    def _fit_storage_page(self):
        layout = self.storage_stack.currentWidget().layout()
        width = self.storage_stack.width()
        height = layout.totalHeightForWidth(width) if layout.hasHeightForWidth() else layout.totalSizeHint().height()
        self.storage_stack.setFixedHeight(max(36, height))

    def storage_directory(self) -> str:
        kind = self.storage_kind.currentData()
        if kind == "ssh":
            return self.ssh_directory.text().strip()
        if kind == "smb":
            return self.smb_directory or self.smb_mountpoint or ""
        return self.local_page[1].text().strip()

    def _set_storage_directory_from_file(self, directory: Path) -> bool:
        """Change the active local directory; SMB paths must stay inside the share."""
        directory = directory.expanduser().resolve()
        kind = self.storage_kind.currentData()
        if kind == "local":
            self.local_page[1].setText(str(directory))
            return True
        if kind == "smb":
            if not self.smb_mountpoint:
                QMessageBox.warning(self, "SMB", tr("Сначала подключи SMB-ресурс."))
                return False
            mount_root = Path(self.smb_mountpoint).resolve()
            try:
                directory.relative_to(mount_root)
            except ValueError:
                QMessageBox.warning(self, "SMB", tr("Выбранная папка находится за пределами подключённого SMB-ресурса."))
                return False
            self.smb_directory = str(directory)
            self.smb_status.setText(tr("Подключено: {0} · {1}", self.smb_share.text().strip(), directory))
            self.refresh_images()
            return True
        return False

    def _choose_image_for_read(self):
        kind = self.storage_kind.currentData()
        if kind == "ssh":
            current = self.output_name.text().strip() or "disk-image.img.xz"
            name, accepted = QInputDialog.getText(
                self, tr("Имя удалённого образа"), tr("Имя файла в каталоге SSH:"), text=current
            )
            if accepted and name.strip():
                try:
                    self.output_name.setText(validate_filename(name.strip()))
                except DiskStreamError as exc:
                    QMessageBox.warning(self, tr("Имя образа"), str(exc))
            return

        start_dir = self.storage_directory() or str(Path.home())
        default_path = str(Path(start_dir) / (self.output_name.text().strip() or "disk-image.img.xz"))
        filename, _ = QFileDialog.getSaveFileName(
            self,
            tr("Куда сохранить образ"),
            default_path,
            tr("DiskStream image (*.img.xz);;Все файлы (*)"),
            options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not filename:
            return
        path = Path(filename).expanduser()
        if not path.name.endswith(".img.xz"):
            path = path.with_name(path.name + ".img.xz")
        if not self._set_storage_directory_from_file(path.parent):
            return
        self.output_name.setText(path.name)
        self._refresh_section_statuses()

    def _choose_image_for_write(self):
        kind = self.storage_kind.currentData()
        if kind == "ssh":
            QMessageBox.information(
                self, tr("SSH-хранилище"), tr("Для SSH выбери образ из списка удалённого каталога выше.")
            )
            return
        if kind == "smb" and not self.smb_mountpoint:
            QMessageBox.warning(self, "SMB", tr("Сначала подключи SMB-ресурс."))
            return
        start_dir = self.storage_directory() or str(Path.home())
        filename, _ = QFileDialog.getOpenFileName(
            self,
            tr("Выбрать образ для записи"),
            start_dir,
            tr("DiskStream image (*.img.xz);;XZ-файлы (*.xz);;Все файлы (*)"),
        )
        if not filename:
            return
        path = Path(filename).expanduser()
        if not path.name.endswith(".img.xz"):
            QMessageBox.warning(self, tr("Формат образа"), tr("Выбери файл с расширением .img.xz."))
            return
        if not self._set_storage_directory_from_file(path.parent):
            return
        self.refresh_images()
        index = self.image_combo.findData(path.name)
        if index >= 0:
            self.image_combo.setCurrentIndex(index)
        self._refresh_section_statuses()

    def _choose_smb_directory(self):
        if not self.smb_mountpoint:
            return
        directory = QFileDialog.getExistingDirectory(
            self, tr("Папка внутри SMB-ресурса"), self.smb_directory or self.smb_mountpoint
        )
        if directory:
            self._set_storage_directory_from_file(Path(directory))

    def mount_smb(self):
        if self.smb_worker and self.smb_worker.isRunning():
            return
        share = self.smb_share.text().strip()
        username = self.smb_username.text().strip()
        password = self.smb_password.text()
        domain = self.smb_domain.text().strip()
        if not share or not username or not password:
            self.messages.warning(self, "SMB", tr("Укажи сетевой ресурс, логин и пароль."))
            return
        if not share.startswith("//") or share.count("/") < 3 or any(ch.isspace() for ch in share):
            self.messages.warning(self, "SMB", tr("Адрес ресурса должен выглядеть как //server/share."))
            return
        if os.name != "nt" and not self.privileged_client.ready:
            self.start_privileged_service()
            self.messages.information(self, "SMB", tr("Сначала подтверди запрос Polkit, затем нажми «Подключить» ещё раз."))
            return
        self.smb_connect_button.setEnabled(False)
        self.smb_status.setText(tr("Подключаю SMB-ресурс…"))
        self.smb_status.setStyleSheet("color: #e0b35c;")
        self.smb_worker = SmbWorker(
            self.privileged_client, "mount", share=share, username=username,
            password=password, domain=domain, parent=self,
        )
        self.smb_worker.result.connect(self._smb_result)
        self.smb_worker.start()
        self.smb_password.clear()

    def unmount_smb(self):
        if not self.smb_mountpoint:
            return
        if self.smb_worker and self.smb_worker.isRunning():
            return
        if self.active_worker and self.active_worker.isRunning():
            self.messages.warning(self, "SMB", tr("Сначала заверши дисковую операцию."))
            return
        self.smb_disconnect_button.setEnabled(False)
        self.smb_status.setText(tr("Отключаю SMB-ресурс…"))
        self.smb_worker = SmbWorker(self.privileged_client, "unmount", parent=self)
        self.smb_worker.result.connect(self._smb_result)
        self.smb_worker.start()

    def _smb_result(self, ok: bool, value: str, message: str):
        if ok and value:
            self.smb_mountpoint = value
            self.smb_directory = value
            self.smb_share.setEnabled(False)
            self.smb_username.setEnabled(False)
            self.smb_password.setEnabled(False)
            self.smb_domain.setEnabled(False)
            self.smb_connect_button.setEnabled(False)
            self.smb_disconnect_button.setEnabled(True)
            self.smb_directory_button.setEnabled(True)
            self.smb_status.setText(tr("Подключено: {0} · {1}", self.smb_share.text().strip(), value))
            self.smb_status.setStyleSheet("color: #72d49b;")
            self.refresh_images()
        elif ok:
            self.smb_mountpoint = None
            self.smb_directory = None
            self.smb_share.setEnabled(True)
            self.smb_username.setEnabled(True)
            self.smb_password.setEnabled(True)
            self.smb_domain.setEnabled(True)
            self.smb_connect_button.setEnabled(True)
            self.smb_disconnect_button.setEnabled(False)
            self.smb_directory_button.setEnabled(False)
            self.smb_status.setText(message)
            self.smb_status.setStyleSheet("color: #aab4bf;")
            self.refresh_images()
        else:
            self.smb_connect_button.setEnabled(not bool(self.smb_mountpoint))
            self.smb_disconnect_button.setEnabled(bool(self.smb_mountpoint))
            self.smb_status.setText(message)
            self.smb_status.setStyleSheet("color: #ff8e8e;")
        self._refresh_section_statuses()

    def _ssh_args(self):
        host = self.ssh_host.text().strip()
        user = self.ssh_user.text().strip()
        port = int(self.ssh_port.text()) if self.ssh_port.text().isdigit() else 0
        directory = self.ssh_directory.text().strip()
        if not host or not directory:
            raise DiskStreamError(tr("Для SSH укажи хост и каталог."))
        if not 1 <= port <= 65535:
            raise DiskStreamError(tr("Некорректный SSH-порт (1–65535)."))
        target = ssh_target(host, user)
        return host, user, port, directory, target

    def test_ssh(self):
        if not resolve_command("ssh"):
            self.messages.warning(self, tr("SSH-клиент не найден"), tr("Установи системный клиент OpenSSH и повтори."))
            return
        try:
            host, user, port, directory, _ = self._ssh_args()
        except DiskStreamError as exc:
            self.messages.warning(self, "SSH", str(exc))
            return
        if self.ssh_test_worker and self.ssh_test_worker.isRunning():
            return
        self.ssh_status.setText(tr("Проверяю подключение…"))
        self.ssh_test_button.setEnabled(False)
        self.ssh_test_worker = SshTestWorker(host, user, port, directory, self)
        self.ssh_test_worker.result.connect(self._ssh_test_result)
        self.ssh_test_worker.finished.connect(lambda: self.ssh_test_button.setEnabled(True))
        self.ssh_test_worker.start()

    def _ssh_test_result(self, ok: bool, message: str):
        self.ssh_connection_ok = ok
        self.ssh_status.setText(message)
        self.ssh_status.setStyleSheet("color: #72d49b;" if ok else "color: #ff8e8e;")
        if ok:
            self.refresh_images()
        self._refresh_section_statuses()

    def refresh_images(self):
        self.image_combo.blockSignals(True)
        self.image_combo.clear()
        kind = self.storage_kind.currentData()
        try:
            if kind in {"local", "smb"}:
                directory_text = self.storage_directory()
                directory = Path(directory_text).expanduser() if directory_text else None
                if kind == "smb" and not self.smb_mountpoint:
                    self.image_combo.addItem(tr("(сначала подключите SMB)"), "")
                    names = None
                elif directory is not None and directory.is_dir():
                    names = sorted(p.name for p in directory.iterdir() if p.is_file() and p.name.endswith(".img.xz"))
                else:
                    names = []
            else:
                host, user, port, directory, target = self._ssh_args()
                command = f"find {remote_shell_path(directory)} -maxdepth 1 -type f -name '*.img.xz' 2>/dev/null"
                proc = subprocess.run(
                    [resolve_command("ssh") or "ssh", "-p", str(port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", target, command],
                    capture_output=True,
                    text=True,
                    timeout=7,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                names = [Path(line.strip()).name for line in proc.stdout.splitlines() if line.strip()] if proc.returncode == 0 else []
            for name in names or []:
                self.image_combo.addItem(name, name)
            if names == []:
                self.image_combo.addItem(tr("(образов не найдено)"), "")
        except Exception:
            self.image_combo.addItem(tr("(не удалось получить список)"), "")
        self.image_combo.blockSignals(False)
        self._image_selected()
        self._refresh_section_statuses()

    def _image_selected(self, *_):
        self.image_uncompressed_bytes = None
        self.image_sectors = None
        name = self.image_combo.currentData()
        if not name:
            if self.write_button.isChecked():
                self._update_write_range()
            return
        kind = self.storage_kind.currentData()
        try:
            if kind in {"local", "smb"}:
                path = str(Path(self.storage_directory()).expanduser() / name)
                size = xz_uncompressed_size(path, xz_command=self._xz_command())
            else:
                host, user, port, directory, target = self._ssh_args()
                remote_path = directory.rstrip("/") + "/" + name
                command = f"xz --robot --list {remote_shell_path(remote_path)}"
                proc = subprocess.run(
                    [resolve_command("ssh") or "ssh", "-p", str(port), "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", target, command],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if proc.returncode != 0:
                    raise DiskStreamError(proc.stderr.strip() or tr("Не удалось прочитать метаданные удалённого образа."))
                size = 0
                for line in proc.stdout.splitlines():
                    fields = line.split("\t")
                    if fields and fields[0] == "file" and len(fields) >= 5:
                        try:
                            size = int(fields[4])
                        except ValueError:
                            pass
                        break
                if size <= 0:
                    raise DiskStreamError(tr("Удалённый xz не сообщил размер образа."))
            self.image_uncompressed_bytes = size
            disk = self.current_disk()
            if disk and size % disk.logical_sector_size == 0:
                self.image_sectors = size // disk.logical_sector_size
            else:
                self.image_sectors = None
            self._log(tr("Образ {0}: распакованный размер {1}.", name, format_bytes(size)))
        except Exception as exc:
            self._log(tr("Не удалось прочитать размер образа: {0}", exc))
        if self.write_button.isChecked():
            self._update_write_range()
        self._refresh_section_statuses()

    def _using_linux_source(self) -> bool:
        return self.read_button.isChecked() and self.read_source.currentData() == "linux-ssh"

    def _linux_source(self) -> LinuxSSHSource:
        port = int(self.source_port.text()) if self.source_port.text().isdigit() else 0
        return LinuxSSHSource(
            self.source_host.text().strip(), self.source_user.text().strip(),
            port, self.source_password.text(),
        )

    def _close_source_client(self):
        client, self.source_client = self.source_client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                pass

    def _source_session_alive(self) -> bool:
        if not self._using_linux_source() or self.scanned_source != self._linux_source():
            return False
        if self.source_client is not None:
            transport = self.source_client.get_transport()
            if transport is None or not transport.is_active():
                self._close_source_client()
                self.scanned_source = None
                return False
        return True

    def _disconnect_source(self, *, log: bool = True):
        target = self.scanned_source.target if self.scanned_source is not None else ""
        self._close_source_client()
        was_connected = self.scanned_source is not None
        self.scanned_source = None
        if was_connected:
            self._set_disks([])
        self._update_source_scan_status()
        if log and was_connected:
            self._log(tr("SSH-соединение с источником {0} закрыто.", target))

    def _confirm_disconnect_source(self):
        if not self.scanned_source:
            self._update_source_scan_status()
            return
        answer = self.messages.question(
            self,
            tr("Отключить источник по SSH"),
            tr("Отключиться от источника {0}?\n\nОткрытое SSH-соединение будет закрыто, список дисков очищен.", self.scanned_source.target),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            self._disconnect_source()
        else:
            self._update_source_scan_status()

    def _source_address_changed(self, *_):
        self._close_source_client()
        self.scanned_source = None
        if self._using_linux_source():
            self._set_disks([])
        self._update_source_scan_status()

    def _update_source_scan_status(self):
        scan = self.source_scan
        remote = self._using_linux_source()
        busy = remote and scan is not None
        self.source_scan_status.setVisible(busy)
        self.refresh_disks_btn.setEnabled(not busy)
        if remote:
            connected = self._source_session_alive()
            self.source_fields.setVisible(not connected)
            self.source_summary.setVisible(connected)
            if connected:
                self.source_summary.setText(f"SSH · {self.scanned_source.target} : {self.scanned_source.port}")
            self.refresh_disks_btn.setCheckable(True)
            self.refresh_disks_btn.setChecked(connected)
            self.refresh_disks_btn.setText(
                tr("Подключение…") if busy else (tr("Подключено") if connected else tr("Подключить"))
            )
        else:
            self.source_summary.hide()
            self.refresh_disks_btn.setCheckable(False)
            self.refresh_disks_btn.setChecked(False)
            self.refresh_disks_btn.setText(tr("Обновить диски"))
        if busy:
            self.source_scan_label.setText(tr("Подключаюсь и ищу диски: {0}…", scan.source.target))

    def _source_mode_changed(self, *_):
        remote = self._using_linux_source()
        self.source_freeze.setVisible(remote)
        self.source_fields.setVisible(remote)
        self.show_loop_checkbox.setVisible(not remote and os.name != "nt")
        self.read_start.setReadOnly(remote)
        self.read_end.setReadOnly(remote)
        self.disk_map.read_locked = remote
        self.read_hint.setText(
            tr("Читается весь удалённый диск; GPT не изменяется. Живой снимок может быть несогласованным.")
            if remote else tr("Разделы на карте — только визуальные ориентиры; в чтении доступны обе границы диапазона.")
        )
        self._source_address_changed()
        if not remote:
            self._set_disks([])
            self.refresh_disks()
        self._update_privilege_status()

    def refresh_disks(self, *_):
        if self._using_linux_source():
            if self.source_scan is not None:
                return
            if self._source_session_alive():
                self._confirm_disconnect_source()
                return
            source = self._linux_source()
            try:
                source.target
            except DiskStreamError as error:
                self.validation_notice.setText(str(error))
                self._update_source_scan_status()
                return
            if not 1 <= source.port <= 65535:
                self.validation_notice.setText(tr("Некорректный SSH-порт (1–65535)."))
                self._update_source_scan_status()
                return
            self._close_source_client()
            self.scanned_source = None
            self._set_disks([])
            self.source_scan = SourceDiskScan(source, self)
            self.source_scan.finished.connect(self._source_scan_finished)
            self._update_source_scan_status()
            self._log(tr("Подключаюсь к источнику {0} и ищу диски…", source.target))
            self.source_scan.start()
            return
        try:
            disks = enumerate_disks(include_loop=self.show_loop_checkbox.isChecked())
        except Exception as exc:
            self.messages.critical(self, tr("Список дисков"), str(exc))
            return
        self._set_disks(disks)
        self._log(tr("Найдено блочных устройств: {0}.", len(disks)))

    def _confirm_host_key(self, error: UnknownHostKeyError) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle(tr("Новый SSH-ключ хоста"))
        box.setText(tr("Хост {0} предъявил неизвестный ключ.", error.host))
        box.setInformativeText(
            tr("Сверьте отпечаток с платой перед принятием. После принятия ключ будет добавлен в ~/.ssh/known_hosts.\n\nТип ключа: {0}\nОтпечаток: {1}\n\nПринять ключ и подключиться?", error.key_type, error.fingerprint)
        )
        accept = box.addButton(tr("Принять и подключиться"), QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton(tr("Отмена"), QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is accept

    def _handle_unknown_host_key(self, source: LinuxSSHSource, error: UnknownHostKeyError):
        if not self._confirm_host_key(error):
            self._log(tr("Ключ хоста {0} не принят; подключение отменено.", error.host))
            return
        try:
            source.remember_host_key(error)
        except OSError as exc:
            self._log(tr("Не удалось сохранить ключ хоста: {0}", exc))
            self.messages.warning(
                self, tr("SSH-ключ хоста"),
                tr("Не удалось сохранить ключ в ~/.ssh/known_hosts:\n{0}", exc),
            )
            return
        self._log(
            tr("Ключ хоста {0} принят ({1}) и добавлен в known_hosts.", error.host, error.fingerprint)
        )
        self.refresh_disks()

    def _source_scan_finished(self):
        scan = self.source_scan
        assert scan is not None
        self.source_scan = None
        current = self._using_linux_source() and self._linux_source() == scan.source
        if not current or scan.error:
            if scan.client is not None:
                try:
                    scan.client.close()
                except Exception:
                    pass
                scan.client = None
        scan.deleteLater()
        if not current:
            self._update_source_scan_status()
            return
        if scan.error:
            self._close_source_client()
            self.scanned_source = None
            self._set_disks([])
            self._log(scan.error)
            self._update_source_scan_status()
            if scan.host_key_error is not None:
                self._handle_unknown_host_key(scan.source, scan.host_key_error)
            else:
                self.messages.warning(self, tr("Диски источника Linux по SSH"), scan.error)
        else:
            self._close_source_client()
            self.source_client = scan.client
            scan.client = None
            self.scanned_source = scan.source
            self._set_disks(scan.disks)
            self._update_source_scan_status()
            self._log(tr("Подключено к источнику {0}; найдено дисков: {1}.", scan.source.target, len(scan.disks)))

    def _set_disks(self, disks: list[Disk]):
        current = self.disk_combo.currentData()
        self.disks = disks
        self.disk_combo.blockSignals(True)
        self.disk_combo.clear()
        for disk in self.disks:
            self.disk_combo.addItem(f"{disk.path} · {format_bytes(disk.size_bytes)}", disk.path)
            self.disk_combo.setItemData(self.disk_combo.count() - 1, friendly_device_label(disk), Qt.ItemDataRole.ToolTipRole)
        if current:
            idx = self.disk_combo.findData(current)
            if idx >= 0:
                self.disk_combo.setCurrentIndex(idx)
        self.disk_combo.blockSignals(False)
        self._disk_changed()

    def current_disk(self) -> Disk | None:
        path = self.disk_combo.currentData()
        return next((d for d in self.disks if d.path == path), None)

    def _update_gpt_checkbox_state(self) -> None:
        disk = self.current_disk()
        if self.read_button.isChecked():
            try:
                starts_at_zero = parse_lba(self.read_start.text(), tr("Начальный LBA")) == 0
            except DiskStreamError:
                starts_at_zero = False
            supported = bool(disk and disk.partition_table.lower() == "gpt" and starts_at_zero)
        else:
            supported = bool(self.lba0_checkbox.isChecked())
        remote = self._using_linux_source()
        self.clone_gpt_checkbox.setEnabled(supported and not remote)
        if remote:
            self.clone_gpt_checkbox.setToolTip(tr("При чтении по SSH таблица GPT сохраняется без изменений."))
            return
        self.clone_gpt_checkbox.setToolTip(
            tr("ЧТЕНИЕ: работает при начале с LBA 0. Первичная GPT используется для создания резервной GPT "
            "в самом конце образа. Если выбранный диапазон не оставляет места после последнего раздела, "
            "DiskStream автоматически увеличит конец диапазона на нужное число секторов. Последний раздел "
            "не обрезается; размер образа соответственно увеличится.\n"
            "ЗАПИСЬ: при начале с LBA 0 резервная GPT переносится к последнему сектору целевого диска, "
            "а контрольные суммы пересчитываются.\n"
            "Для диапазона с ненулевого LBA и дисков без корректной GPT опция не применяется.")
            if supported else
            tr("Опция доступна только при работе с началом диска (LBA 0). Для чтения также требуется GPT-разметка.")
        )

    def _disk_changed(self, *_):
        self._storage_conflict_error = None
        disk = self.current_disk()
        self.disk_map.set_disk(disk)
        if not disk:
            self.read_start.clear()
            self.read_end.clear()
            self.write_end.setText("—")
        self.disk_combo.setToolTip(friendly_device_label(disk) if disk else "")
        self.disk_details.setText(
            " · ".join(filter(None, (disk.model, disk.serial, format_bytes(disk.size_bytes),
                                    tr("есть смонтированные разделы") if disk.has_mounted_partitions else "")))
            if disk else tr("Диск не выбран")
        )
        if disk:
            self.read_start.setText("0")
            self.read_end.setText(str(max(0, disk.sectors - 1)))
            self.write_start.setText("0")
            self.disk_map.set_mode("read" if self.read_button.isChecked() else "write")
            if self.image_uncompressed_bytes is not None and self.image_uncompressed_bytes % disk.logical_sector_size == 0:
                self.image_sectors = self.image_uncompressed_bytes // disk.logical_sector_size
            else:
                self.image_sectors = None
            if self.read_button.isChecked():
                self.disk_map.set_range(0, max(0, disk.sectors - 1))
                self._map_range_changed(0, max(0, disk.sectors - 1))
            else:
                self._update_write_range()
        self._update_gpt_checkbox_state()
        self._refresh_section_statuses()

    def _arrange_route(self):
        reading = self.read_button.isChecked()
        first, last = (self.operation_group, self.storage_group) if reading else (self.storage_group, self.operation_group)
        first.header.setText(tr("ОТКУДА · ") + (tr("ДИСК") if reading else tr("ОБРАЗ")))
        last.header.setText(tr("КУДА · ") + (tr("ОБРАЗ") if reading else tr("ДИСК")))
        if self.route.indexOf(first) != 0:
            self.route.removeWidget(first)
            self.route.removeWidget(last)
            self.route.insertWidget(0, first, 1, Qt.AlignmentFlag.AlignTop)
            self.route.addWidget(last, 1, Qt.AlignmentFlag.AlignTop)
        wide = self.width() >= 1100
        self.route.setDirection(QBoxLayout.Direction.LeftToRight if wide else QBoxLayout.Direction.TopToBottom)
        self.route_arrow.setText("→" if wide else "↓")
        QTimer.singleShot(0, self._fit_storage_page)

    def set_mode(self, mode: str):
        was_remote = self._using_linux_source()
        is_read = mode == "read"
        self.read_button.setChecked(is_read)
        self.write_button.setChecked(not is_read)
        highlight = "#24f4dc" if is_read else "#ff63ce"
        self.start_glow.setColor(QColor(highlight))
        self.route_arrow.graphicsEffect().setColor(QColor(highlight))
        self.route_arrow.setStyleSheet(f"color: {highlight}; font-size: 24px; font-weight: bold;")
        self.start_button.setStyleSheet(
            "QPushButton { font-size: 16px; font-weight: 700; padding: 5px 22px; }"
            f"QPushButton:enabled {{ color: {highlight}; border: 2px solid {highlight}; }}"
            f"QPushButton:hover:enabled, QPushButton:focus:enabled {{ background: {highlight}; color: #080c19; }}"
        )
        self._arrange_route()
        self.source_row.setVisible(is_read)
        self.write_target.setVisible(not is_read)
        if self._using_linux_source() != was_remote:
            self._source_mode_changed()
        self.mode_controls.setCurrentIndex(0 if is_read else 1)
        self.image_selection_stack.setCurrentIndex(0 if is_read else 1)
        self._update_image_selection()
        self.start_button.setText(tr("Создать образ") if is_read else tr("Записать образ на диск"))
        self.image_label.setText(tr("Новый образ:") if is_read else tr("Готовый образ:"))
        self.disk_map.set_mode(mode)
        if not is_read:
            self._update_write_range()
        else:
            self._read_fields_changed()
        self._update_gpt_checkbox_state()
        self._refresh_section_statuses()

    def _map_range_changed(self, start: int, end: int):
        if self._updating_range:
            return
        self._updating_range = True
        if self.read_button.isChecked():
            self.read_start.setText(str(start))
            self.read_end.setText(str(end))
        else:
            self.write_start.setText(str(start))
            self.write_end.setText(str(end))
        self._updating_range = False
        self._update_gpt_checkbox_state()
        self._refresh_section_statuses()

    def _read_fields_changed(self):
        if self._updating_range:
            return
        disk = self.current_disk()
        if not disk:
            return
        try:
            start = parse_lba(self.read_start.text(), tr("Начальный LBA"))
            end = parse_lba(self.read_end.text(), tr("Конечный LBA"))
            validate_range(start, end, disk)
        except DiskStreamError as exc:
            self.messages.warning(self, tr("Диапазон LBA"), str(exc))
            return
        self.disk_map.set_range(start, end)
        self._update_gpt_checkbox_state()
        self._refresh_section_statuses()

    def _lba0_toggled(self, checked: bool):
        self.disk_map.set_write_locked(checked)
        self.write_start.setReadOnly(checked)
        if checked:
            self.write_start.setText("0")
        self._update_gpt_checkbox_state()
        self._update_write_range()

    def _write_start_changed(self):
        if self._updating_range or self.lba0_checkbox.isChecked():
            return
        self._update_write_range()

    def _update_write_range(self):
        if not self.write_button.isChecked():
            return
        disk = self.current_disk()
        if not disk:
            return
        sectors = self.image_sectors
        if not sectors:
            self.write_end.setText("—")
            self.disk_map.set_write_range(0, 0)
            return
        try:
            start = 0 if self.lba0_checkbox.isChecked() else parse_lba(self.write_start.text(), tr("Начальный LBA"))
        except DiskStreamError as exc:
            self.write_end.setText(tr("ошибка LBA"))
            return
        if start + sectors > disk.sectors:
            self.write_end.setText(tr("ВНЕ ДИСКА"))
            self.disk_map.set_write_range(max(0, min(start, disk.sectors - 1)), sectors)
            self._refresh_section_statuses()
            return
        end = start + sectors - 1
        self.write_start.setText(str(start))
        self.write_end.setText(str(end))
        self.disk_map.set_write_locked(self.lba0_checkbox.isChecked())
        self.disk_map.set_write_range(start, sectors)
        self._refresh_section_statuses()

    def _storage_and_filename(self):
        kind = self.storage_kind.currentData()
        if kind == "ssh":
            host, user, port, directory, target = self._ssh_args()
            return kind, directory, host, user, port
        directory = self.storage_directory()
        if not directory or not Path(directory).expanduser().is_dir():
            raise DiskStreamError(tr("Выбери существующий каталог хранилища."))
        return kind, str(Path(directory).expanduser().resolve()), "", "", 22

    def start_privileged_service(self):
        if self.privileged_client.ready:
            self._update_privilege_status()
            return
        try:
            self.privileged_client.start()
            self._privilege_prompt_started = True
            auth_name = "UAC" if os.name == "nt" else "Polkit"
            self.privilege_status.setText(tr("Ожидается подтверждение {0}…", auth_name))
            self.title_bar.set_privilege_color("#e0b35c")
            self.privilege_retry_button.setVisible(False)
        except Exception as exc:
            self.privilege_status.setText(str(exc))
            self.title_bar.set_privilege_color("#ff8e8e")
            self.privilege_retry_button.setVisible(True)
            self.start_button.setEnabled(False)

    def _update_privilege_status(self):
        state = self.privileged_client.state
        auth_name = "UAC" if os.name == "nt" else "Polkit"
        if state == "ready":
            self.privilege_status.setText(tr("{0}: доступ к дискам получен.", auth_name))
            self.title_bar.set_privilege_color("#72d49b")
            self.privilege_retry_button.setVisible(False)
        elif state == "failed":
            self.privilege_status.setText(self.privileged_client.error or tr("{0}: помощник остановлен.", auth_name))
            self.title_bar.set_privilege_color("#ff8e8e")
            self.privilege_retry_button.setVisible(True)
        elif state == "starting":
            self.privilege_status.setText(tr("Ожидается графическое подтверждение {0}…", auth_name))
            self.title_bar.set_privilege_color("#e0b35c")
            self.privilege_retry_button.setVisible(False)
        else:
            self.privilege_status.setText(tr("{0}: помощник не запущен.", auth_name))
            self.title_bar.set_privilege_color("#e0b35c")
            self.privilege_retry_button.setVisible(True)
        busy = self.active_worker is not None and self.active_worker.isRunning()
        self.start_button.setEnabled(not busy and (state == "ready" or self._using_linux_source()))

    def start_operation(self):
        if self.active_worker and self.active_worker.isRunning():
            return
        if not self._validate_before_start():
            return
        try:
            source = self._linux_source() if self._using_linux_source() else None
            custom_tools = self.settings.windows_tools_folder if os.name == "nt" and source is None else ""
            if source is not None and not source.password:
                require_commands("ssh")
            elif source is None:
                if os.name != "nt":
                    require_commands("dd", "lsblk")
                elif not custom_tools:
                    require_commands("dd")
            xz_command = self._xz_command()
            if source is None and not self.privileged_client.ready:
                auth_name = "UAC" if os.name == "nt" else "Polkit"
                raise DiskStreamError(self.privileged_client.error or tr("Ожидается {0}-аутентификация. Запроси права повторно.", auth_name))
            disk = self.current_disk()
            if not disk:
                raise DiskStreamError(tr("Не выбран физический диск."))
            kind, directory, host, user, port = self._storage_and_filename()
            if kind == "ssh":
                require_commands("ssh")
            clone_gpt = False
            if self.read_button.isChecked():
                start = parse_lba(self.read_start.text(), tr("Начальный LBA"))
                end = parse_lba(self.read_end.text(), tr("Конечный LBA"))
                validate_range(start, end, disk)
                if source is None and self.clone_gpt_checkbox.isChecked() and start == 0 and disk.partition_table.lower() == "gpt":
                    gpt_info = self.privileged_client.read_gpt_info(disk)
                    if not gpt_info.get("valid"):
                        raise DiskStreamError(str(gpt_info.get("message") or tr("Не удалось прочитать первичную GPT.")))
                    minimum_sectors = int(gpt_info.get("minimum_image_sectors") or 0)
                    selected_sectors = end + 1
                    if minimum_sectors <= 0 or minimum_sectors > disk.sectors:
                        raise DiskStreamError(
                            tr("Не удалось разместить резервную GPT в пределах исходного диска после последнего раздела.")
                        )
                    if selected_sectors < minimum_sectors:
                        end = minimum_sectors - 1
                        self._updating_range = True
                        self.read_end.setText(str(end))
                        self.disk_map.set_range(start, end)
                        self._updating_range = False
                        self._log(
                            tr("Диапазон автоматически увеличен до LBA {0}: добавлено {1} секторов для резервной GPT.", end, minimum_sectors - selected_sectors)
                        )
                    clone_gpt = True
                filename = validate_filename(self.output_name.text())
                if source is None and kind in {"local", "smb"} and os.name != "nt":
                    require_commands("findmnt")
                if source is None and kind in {"local", "smb"} and path_is_on_disk(directory, disk):
                    raise DiskStreamError(
                        tr("Каталог назначения находится на том же физическом диске, который выбран для чтения.\n"
                        "Выбери другое устройство или SSH-хранилище, иначе создание образа будет менять исходный диск во время чтения.")
                    )
                if kind in {"local", "smb"}:
                    target_path = Path(directory) / filename
                    if target_path.exists():
                        answer = self.messages.question(
                            self,
                            tr("Перезаписать образ?"),
                            tr("Файл уже существует:\n{0}\n\nСтарый образ будет заменён только после успешного создания нового. Если чтение или передача завершится ошибкой, старый файл останется. Продолжить?", target_path),
                            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                            QMessageBox.StandardButton.No,
                        )
                        if answer != QMessageBox.StandardButton.Yes:
                            return
                else:
                    # Confirm remote replacement only if the remote path exists.
                    remote_path = directory.rstrip("/") + "/" + filename
                    command = f"test -e {remote_shell_path(remote_path)}"
                    target = f"{user}@{host}" if user else host
                    remote_check = subprocess.run(
                        [resolve_command("ssh") or "ssh", "-p", str(port), "-o", "BatchMode=yes", target, command],
                        capture_output=True, text=True, timeout=8, check=False,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if remote_check.returncode == 0:
                        answer = self.messages.question(
                            self, tr("Перезаписать образ?"),
                            tr("На сервере уже существует:\n{0}\n\nСтарый образ будет заменён только после успешной передачи. Продолжить?", remote_path),
                            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                            QMessageBox.StandardButton.No,
                        )
                        if answer != QMessageBox.StandardButton.Yes:
                            return
                    elif remote_check.returncode != 1:
                        raise DiskStreamError(
                            remote_check.stderr.strip() or tr("Не удалось проверить наличие файла на SSH-сервере.")
                        )
                if source is not None or disk.has_mounted_partitions or disk.active_swaps:
                    points = list(disk.mounted_points) + list(disk.active_swaps)
                    details = "\n".join(points)
                    if source is not None:
                        details = tr("Источник: {0}, {1}.\n{2}\n\nХранилище должно быть вне исходного диска.", source.target, disk.path, details)
                    if source is not None and self.source_freeze.isChecked():
                        warning = (
                            tr("\n\nНа время чтения файловые системы источника будут заморожены через fsfreeze. "
                            "Если чтение прервётся, разморозка выполнится при завершении команды; "
                            "при обрыве связи плату может потребоваться перезагрузить.")
                        )
                    else:
                        warning = (
                            tr("\n\nПоблочное чтение работающего диска может дать несогласованный образ. "
                            "Продолжить только для экспериментального снимка?")
                        )
                    answer = self.messages.warning(
                        self,
                        tr("Диск используется системой"),
                        details + warning,
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    if answer != QMessageBox.StandardButton.Yes:
                        return
                spec = OperationSpec(
                    direction="read",
                    disk_path=disk.path,
                    sector_size=disk.logical_sector_size,
                    disk_size_bytes=disk.size_bytes,
                    start_lba=start,
                    end_lba_inclusive=end,
                    storage_kind=kind,
                    directory=directory,
                    filename=filename,
                    ssh_host=host,
                    ssh_user=user,
                    ssh_port=port,
                    compression_level=int(self.compression_combo.currentData()),
                    disk_major_minor=disk.major_minor,
                    disk_serial=disk.serial,
                    disk_wwn=disk.wwn,
                    clone_gpt=clone_gpt,
                    xz_command=xz_command,
                    linux_source=source,
                    source_client=self.source_client if source is not None else None,
                    freeze_source=self.source_freeze.isChecked() if source is not None else False,
                )
                self._log(tr("Подготовлено чтение: {0}, LBA {1}–{2}.", disk.path, start, end))
            else:
                name = self.image_combo.currentData()
                if not name:
                    raise DiskStreamError(tr("Выбери существующий .img.xz в хранилище."))
                filename = name
                if not self.image_uncompressed_bytes:
                    self._image_selected()
                if not self.image_uncompressed_bytes:
                    raise DiskStreamError(tr("Не удалось определить распакованный размер образа."))
                start = 0 if self.lba0_checkbox.isChecked() else parse_lba(self.write_start.text(), tr("Начальный LBA"))
                clone_gpt = self.clone_gpt_checkbox.isChecked() and start == 0
                if self.image_uncompressed_bytes % disk.logical_sector_size:
                    raise DiskStreamError(tr("Размер образа не кратен размеру логического сектора целевого диска."))
                sectors = self.image_uncompressed_bytes // disk.logical_sector_size
                end = start + sectors - 1
                if end >= disk.sectors:
                    raise DiskStreamError(tr("Образ не помещается на диск. Последний требуемый LBA: {0}; последний доступный: {1}.", end, disk.sectors - 1))
                if disk.has_mounted_partitions and os.name != "nt":
                    raise DiskStreamError(
                        tr("На целевом диске есть смонтированные разделы:\n")
                        + "\n".join(disk.mounted_points)
                        + tr("\n\nРазмонтируй их перед записью.")
                    )
                if disk.active_swaps:
                    raise DiskStreamError(
                        tr("Разделы целевого диска используются как swap:\n")
                        + "\n".join(disk.active_swaps)
                        + tr("\n\nОтключи swap перед записью.")
                    )
                if disk.read_only:
                    raise DiskStreamError(tr("Целевой диск доступен только для чтения."))
                if os.name == "nt" and (disk.is_boot or disk.is_system):
                    role = tr("загрузочный") if disk.is_boot else tr("системный")
                    raise DiskStreamError(
                        tr("Запись на {0} диск Windows запрещена. Выбери отдельный накопитель.", role)
                    )
                answer = self.messages.warning(
                    self,
                    tr("Подтверждение записи на физический диск"),
                    tr("Сейчас будет выполнена ПОБЛОЧНАЯ ЗАПИСЬ.\n\n"
                       "Целевой диск: {0}\nМодель: {1}\nСерийный номер: {2}\n"
                       "Размер диска: {3}\nОбраз: {4}\nРаспакованный размер: {5}\n"
                       "Диапазон: LBA {6}–{7}\n",
                       disk.path, disk.model or tr("не определена"),
                       disk.serial or disk.wwn or tr("не определён"), format_bytes(disk.size_bytes),
                       filename, format_bytes(self.image_uncompressed_bytes), start, end)
                    + (tr("Резервная GPT будет перенесена в конец целевого диска.\n") if clone_gpt else "")
                    + (tr("Windows временно заблокирует и размонтирует тома этого диска на время записи. "
                       "Если том занят открытыми файлами, операция будет отменена.\n") if os.name == "nt" and disk.has_mounted_partitions else "")
                    + tr("\nСодержимое целевого диапазона будет безвозвратно заменено. "
                    "При LBA 0 могут быть перезаписаны MBR и первичная GPT. "
                    "Уже существующие разделы целевого диска не сохраняются в пересекающейся области.\n\n"
                    "Продолжить?"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
                spec = OperationSpec(
                    direction="write",
                    disk_path=disk.path,
                    sector_size=disk.logical_sector_size,
                    disk_size_bytes=disk.size_bytes,
                    start_lba=start,
                    end_lba_inclusive=end,
                    storage_kind=kind,
                    directory=directory,
                    filename=filename,
                    ssh_host=host,
                    ssh_user=user,
                    ssh_port=port,
                    compression_level=3,
                    disk_major_minor=disk.major_minor,
                    disk_serial=disk.serial,
                    disk_wwn=disk.wwn,
                    clone_gpt=clone_gpt,
                    xz_command=xz_command,
                )
                self._log(tr("Подготовлена запись: {0} → {1}, начальный LBA {2}.", filename, disk.path, start))

            if custom_tools:
                path, digest, version = external_dd(custom_tools)
                xz_version(Path(xz_command))
                spec.external_dd = (str(path), digest)
                self._log(tr("Внешний DD: {0} · {1}. Подтверди запуск в отдельном окне Windows.", path, version))
            self._start_worker(spec)
        except Exception as exc:
            message = str(exc)
            if tr("Каталог назначения находится на том же физическом диске") in message:
                self._storage_conflict_error = message.splitlines()[0]
                self._validation_attempted["storage"] = True
                self._refresh_section_statuses()
                self.forms_scroll.ensureWidgetVisible(self.storage_group.header)
            self.validation_notice.setText(message.splitlines()[0])
            self.messages.critical(self, tr("Не удалось запустить операцию"), str(exc))

    def _start_worker(self, spec: OperationSpec):
        self.progress.setValue(0)
        self.start_button.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.mode_switch.setEnabled(False)
        self.storage_group.setEnabled(False)
        self.operation_group.setEnabled(False)
        self.map_panel.setEnabled(False)
        self.refresh_disks_btn.setEnabled(False)
        self.refresh_images_btn.setEnabled(False)
        self.active_worker = OperationWorker(spec, self.privileged_client, self)
        self.active_worker.log.connect(self._log)
        self.active_worker.progress.connect(self.progress.setValue)
        self.active_worker.finished.connect(self._operation_completed)
        self.active_worker.start()

    def cancel_operation(self):
        if self.active_worker and self.active_worker.isRunning():
            answer = self.messages.warning(
                self,
                tr("Отмена операции"),
                tr("Прервать поток? При записи на диск часть целевого диапазона уже может быть перезаписана. Продолжить отмену?"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                self.active_worker.request_cancel()
                self.cancel_button.setEnabled(False)

    def _operation_completed(self):
        worker = self.active_worker
        if worker is None:
            return
        success = worker.success
        message = worker.message
        if self._using_linux_source() and self.scanned_source is not None:
            target = self.scanned_source.target
            if not self._source_session_alive():
                self._log(tr("SSH-соединение с источником {0} потеряно.", target))
                self._set_disks([])
        self.start_button.setEnabled(self.privileged_client.ready or self._using_linux_source())
        self.cancel_button.setEnabled(False)
        self.mode_switch.setEnabled(True)
        self.storage_group.setEnabled(True)
        self.operation_group.setEnabled(True)
        self.map_panel.setEnabled(True)
        self.refresh_disks_btn.setEnabled(True)
        self.refresh_images_btn.setEnabled(True)
        self._update_source_scan_status()
        self._log(message)
        if success:
            if self.settings.sound:
                _chime.play()
            self.messages.information(self, "DiskStream", message)
            self.refresh_images()
        else:
            self.messages.critical(self, tr("Ошибка операции"), message)
        self.active_worker = None
        self._refresh_section_statuses()

    def _log(self, message: str):
        self.log.appendPlainText(message)

    def _copy_log(self):
        QApplication.clipboard().setText(self.log.toPlainText())

    def _toggle_log(self, visible: bool) -> None:
        self.log_frame.setVisible(visible)
        self.log.setVisible(visible)
        self.log_toggle_button.setArrowType(
            Qt.ArrowType.DownArrow if visible else Qt.ArrowType.RightArrow
        )
        self.log_toggle_button.setText(tr("Скрыть журнал") if visible else tr("Показать журнал"))

    def resizeEvent(self, event):  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if hasattr(self, "storage_stack"):
            self._arrange_route()
        if hasattr(self, "size_grip"):
            central = self.centralWidget()
            self.size_grip.move(
                central.width() - self.size_grip.width(),
                central.height() - self.size_grip.height(),
            )
            self.size_grip.raise_()

    def closeEvent(self, event):  # noqa: N802
        if self.active_worker and self.active_worker.isRunning():
            self.messages.warning(self, tr("Операция выполняется"), tr("Сначала дождись завершения или отмени текущую операцию."))
            event.ignore()
            return
        if self.smb_worker and self.smb_worker.isRunning():
            self.messages.warning(self, tr("SMB-подключение выполняется"), tr("Дождись завершения подключения или отключения SMB."))
            event.ignore()
            return
        if self.source_scan is not None and self.source_scan.isRunning():
            self.messages.warning(self, tr("Поиск дисков"), tr("Дождись завершения поиска дисков по SSH."))
            event.ignore()
            return
        self.privilege_timer.stop()
        self.privileged_client.close()
        self._close_source_client()
        event.accept()


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--lang", choices=LANGUAGES, help="Язык / Interface language")
    parser.add_argument("--tui", action="store_true", help="Терминал / Linux terminal")
    args, _ = parser.parse_known_args()
    try:
        set_language(args.lang or Settings.load(settings_path()).language)
    except (ValueError, OSError):
        # MainWindow reports settings errors in the log.
        set_language("ru")
    # DiskStream's GUI must remain unprivileged; only the narrow helper is
    # started through pkexec. Running the whole GUI with sudo skips the Polkit
    # prompt and breaks desktop/portal integration.
    if os.name != "nt" and os.geteuid() == 0:
        print(
            tr("Не запускай DiskStream через sudo. Запусти его обычным пользователем "
            "из меню приложений или командой /usr/bin/diskstream: права на дисковые "
            "операции приложение запросит самостоятельно через Polkit."),
            file=sys.stderr,
        )
        return 1

    if args.tui:
        if not sys.platform.startswith("linux") or not sys.stdin.isatty() or not sys.stdout.isatty():
            print(tr("Для --tui нужен интерактивный терминал Linux."), file=sys.stderr)
            return 1
        from .tui import run

        return run()

    # The basename must match /usr/share/applications/diskstream.desktop.
    # Set it before QApplication construction so Qt's portal registration
    # receives a real desktop application ID instead of an empty string.
    QApplication.setDesktopFileName("diskstream")
    app = QApplication(sys.argv)
    app.setApplicationName(APP_TITLE)
    app.setApplicationVersion(__version__)
    window = MainWindow()
    window.showMaximized()
    # Запрашиваем root-сервис уже после показа окна. GUI остаётся обычным
    # пользовательским процессом — повышенные права получает только DD helper.
    QTimer.singleShot(350, window.start_privileged_service)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
