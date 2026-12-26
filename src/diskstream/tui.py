"""Linux terminal view. Reuse the Qt form state, validation and operation lifecycle."""

import curses
import textwrap
from dataclasses import replace

from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLineEdit, QMessageBox

from .i18n import tr
from . import _chime
from .app import MainWindow, WINDOW_TITLE
from .holidays import greeting, theme_names
from .settings import THEMES


def _plain(text):
    return "".join(char if char.isprintable() else " " for char in str(text))


class Terminal:
    def __init__(self, screen):
        self.screen = screen
        self.focus = 0
        self.colors = [0, curses.A_BOLD, curses.A_BOLD, curses.A_REVERSE, curses.A_BOLD, curses.A_BOLD]
        if curses.has_colors():
            for index, color in enumerate((curses.COLOR_CYAN, curses.COLOR_MAGENTA,
                                           curses.COLOR_GREEN, curses.COLOR_RED, curses.COLOR_YELLOW), 1):
                curses.init_pair(index, color, curses.COLOR_BLACK)
                self.colors[index] = curses.color_pair(index) | curses.A_BOLD

    def put(self, y, x, text, color=0, width=None, active=False):
        height, columns = self.screen.getmaxyx()
        limit = min(columns - x - 1, width or columns)
        if 0 <= y < height and limit > 0:
            style = self.colors[color] | (curses.A_REVERSE if active else 0)
            try:
                self.screen.addnstr(y, x, _plain(text), limit, style)
            except curses.error:
                pass  # A resize or a double-width glyph reached the last column.

    def key(self, timeout=-1):
        self.screen.timeout(timeout)
        try:
            return self.screen.get_wch()
        except curses.error:
            return None

    def notice(self, title, text, confirm=False):
        offset = 0
        while True:
            height, width = self.screen.getmaxyx()
            lines = [line for paragraph in text.splitlines()
                     for line in (textwrap.wrap(_plain(paragraph), max(1, width - 5)) or [""])]
            page = max(1, height - 5)
            limit = max(0, len(lines) - page)
            offset = min(max(offset, 0), limit)
            self.screen.erase()
            self.put(0, 2, title, 4 if confirm else 1)
            for row, line in enumerate(lines[offset:offset + page], 2):
                self.put(row, 2, line)
            hint = tr("Esc: отмена   Y: подтвердить") if confirm else tr("Enter: закрыть")
            self.put(height - 2, 2, tr("↓ Далее   Esc: закрыть") if offset < limit else hint, 3)
            key = self.key()
            if key in (curses.KEY_DOWN, curses.KEY_NPAGE):
                offset += page
            elif key in (curses.KEY_UP, curses.KEY_PPAGE):
                offset -= page
            elif key in ("\x1b", "\x03", "n", "N", "\n", "\r"):
                return False
            elif confirm and key in ("Y", "y") and offset == limit and height >= 8 and width >= 40:
                return True

    def warning(self, parent, title, text, *buttons):
        accepted = self.notice(title, text, bool(buttons))
        return QMessageBox.StandardButton.Yes if accepted else QMessageBox.StandardButton.No

    information = critical = question = warning

    def edit(self, label, field):
        secret = field.echoMode() == QLineEdit.EchoMode.Password
        value = "" if secret else field.text()
        while True:
            height, width = self.screen.getmaxyx()
            self.screen.erase()
            self.put(1, 2, label, 1)
            display = "*" * len(value) if secret else value
            self.put(3, 2, display[-max(1, width - 6):] + "█", 3)
            self.put(height - 2, 2, tr("Enter: принять   Ctrl+U: очистить   Esc: отмена"), 1)
            key = self.key()
            if key in ("\x1b", "\x03"):
                return
            if key in ("\n", "\r", curses.KEY_ENTER):
                field.setText(value)
                return
            if key in (curses.KEY_BACKSPACE, "\b", "\x7f"):
                value = value[:-1]
            elif key == "\x15":
                value = ""
            elif isinstance(key, str) and key.isprintable():
                value += key

    def choose(self, label, combo):
        index = max(0, combo.currentIndex())
        while combo.count():
            height, _ = self.screen.getmaxyx()
            self.screen.erase()
            self.put(0, 2, label, 1)
            page = max(1, height - 5)
            first = max(0, index - page + 1)
            for pos in range(first, min(first + page, combo.count())):
                self.put(2 + pos - first, 2, combo.itemText(pos), 1, active=pos == index)
            self.put(height - 2, 2, tr("↑↓ Выбор   Enter: принять   Esc: отмена"), 3)
            key = self.key()
            if key in ("\x1b", "\x03"):
                return
            if key in ("\n", "\r", curses.KEY_ENTER):
                combo.setCurrentIndex(index)
                return
            if key in (curses.KEY_UP, curses.KEY_DOWN):
                index = (index + (1 if key == curses.KEY_DOWN else -1)) % combo.count()

    @staticmethod
    def fields(w):
        reading = w.read_button.isChecked()
        disk = [(tr("Источник"), w.read_source)] if reading else []
        if w._using_linux_source():
            if w.scanned_source is None:
                disk += [(tr("Хост"), w.source_host), (tr("Порт"), w.source_port),
                         (tr("Логин"), w.source_user), (tr("Пароль"), w.source_password)]
            disk.append((tr("Заморозить ФС"), w.source_freeze))
        else:
            disk.append((tr("Показать loop"), w.show_loop_checkbox))
        disk += [("", w.refresh_disks_btn), (tr("Диск"), w.disk_combo)]
        image = [(tr("Хранилище"), w.storage_kind)]
        kind = w.storage_kind.currentData()
        if kind == "ssh":
            image += [(tr("Хост"), w.ssh_host), (tr("Порт"), w.ssh_port), (tr("Логин"), w.ssh_user),
                      (tr("Каталог"), w.ssh_directory), ("", w.ssh_test_button)]
        elif kind == "smb":
            image += [(tr("Ресурс"), w.smb_share), (tr("Логин"), w.smb_username), (tr("Пароль"), w.smb_password),
                      (tr("Домен"), w.smb_domain), ("", w.smb_disconnect_button if w.smb_mountpoint else w.smb_connect_button)]
        else:
            image.append((tr("Каталог"), w.local_page[1]))
        image.append((tr("Образ"), w.output_name if reading else w.image_combo))
        if not reading:
            image.append(("", w.refresh_images_btn))
        controls = ([(tr("Начальный LBA"), w.read_start), (tr("Конечный LBA"), w.read_end),
                     (tr("Сжатие"), w.compression_combo)] if reading else
                    [(tr("С начала диска"), w.lba0_checkbox), (tr("Начальный LBA"), w.write_start),
                     (tr("Конечный LBA"), w.write_end)])
        controls.append((tr("Резервная GPT"), w.clone_gpt_checkbox))
        return (disk, image, controls) if reading else (image, disk, controls)

    @staticmethod
    def value(label, widget):
        if isinstance(widget, QLineEdit):
            text = "••••" if widget.echoMode() == QLineEdit.EchoMode.Password and widget.text() else widget.displayText()
        elif isinstance(widget, QComboBox):
            text = widget.currentText() + " ▾"
        elif isinstance(widget, QCheckBox):
            return ("[×] " if widget.isChecked() else "[ ] ") + label
        else:
            return f"< {widget.text()} >"
        return f"{label}: {text}"

    def draw_map(self, m, row, width):
        """Use the Qt map's scale for both partition labels and the range below them."""
        bar = m._bar_rect()
        conflicts = m._write_overlaps()
        self.put(row, 1, "·" * width)
        self.put(row + 1, 1, "─" * width)
        for begin, end, x, span in m._visual_segments():
            left = round((x - bar.left()) * width / bar.width())
            right = round((x + span - bar.left()) * width / bar.width())
            size = right - left
            if size <= 0:
                continue
            index = next((i for i, part in enumerate(m.disk.partitions)
                          if part.start_lba <= begin and end <= part.end_lba_exclusive), None)
            if index is not None:
                name = m.disk.partitions[index].name
                if len(name) + 2 > size:
                    name = f"#{index + 1}" if size >= 4 else ""
                tile = "▌" + name.center(size - 2, "═") + "▐" if size > 1 else "█"
                self.put(row, left + 1, tile, (1, 3, 2)[index % 3], size)
            a, b = max(begin, m.start_lba), min(end, m.end_lba_exclusive)
            if a >= b:
                continue
            start = left + (a - begin) * size // (end - begin)
            stop = left + ((b - begin) * size + end - begin - 1) // (end - begin)
            conflict = index is not None and m.mode == "write"
            color = 4 if conflict else (1 if m.mode == "read" else 2)
            self.put(row + 1, start + 1, ("╳" if conflict else "━") * (stop - start), color)
        names = ", ".join(f"#{i+1} {part.name}" for i, part in enumerate(m.disk.partitions)
                          if not conflicts or i in conflicts)
        caption = tr("Перезапись: ") if conflicts else tr("Разделы: ")
        self.put(row + 2, 1, caption + (names or tr("нет")), 4 if conflicts else 0)

    def draw(self, w):
        self.screen.erase()
        height, width = self.screen.getmaxyx()
        busy = w.active_worker is not None
        if height < 24 or width < 80:
            self.put(0, 0, tr("Нужно 80×24. F10: выход   Esc: отмена операции"), 4)
            return None
        left, right, controls = self.fields(w)
        items = left + right + controls
        self.focus %= len(items)
        reading = w.read_button.isChecked()
        theme = w.settings.theme
        accent = {"neon": 1, "christmas": 5, "new-year": 1}[theme]
        self.put(0, 1, WINDOW_TITLE, accent)
        self.put(0, 54, tr("[F5] Тема") + ": " + theme_names()[theme], accent)
        if theme != "neon":
            pattern = "─●──◆──●──★─" if theme == "christmas" else "· ✧  ❄  ✦  "
            colors = (3, 5, 2, 5) if theme == "christmas" else (1, 2, 1, 5)
            for i, x in enumerate(range(1, width - 1, len(pattern))):
                self.put(1, x, pattern, colors[i % 4])
        self.put(0, 25, tr("[F2] Чтение"), 1, active=reading)
        self.put(0, 40, tr("[F3] Запись"), 2, active=not reading)
        half = width // 2
        heading = 3 if theme != "new-year" else 5
        self.put(2, 1, tr("ОТКУДА · ") + (tr("ДИСК") if reading else tr("ОБРАЗ")), heading)
        self.put(2, half - 2, "──→", 1)
        self.put(2, half + 2, tr("КУДА · ") + (tr("ОБРАЗ") if reading else tr("ДИСК")), heading)
        row = 4 + max(len(left), len(right))
        index = 0
        for group, y, x in ((left, 3, 1), (right, 3, half + 2), (controls, row + 4, 1)):
            for pos, (label, widget) in enumerate(group):
                self.put(y + pos, x, self.value(label, widget), 1 if widget.isEnabled() else 0,
                         half - 3 if group is not controls else width - 3, index == self.focus and not busy)
                index += 1
        disk = w.current_disk()
        if disk:
            self.put(row, 1, f"{disk.path} · {w.route_summary.text()} · {disk.partition_table}", 1)
            self.draw_map(w.disk_map, row + 1, width - 3)
        status = w.privilege_status.text()
        if w.source_scan is not None:
            status = w.source_scan_label.text()
        elif w.scanned_source:
            status = w.source_summary.text()
        if w.storage_kind.currentData() in {"ssh", "smb"} and w.source_scan is None:
            status = (w.ssh_status if w.storage_kind.currentData() == "ssh" else w.smb_status).text()
        if w.privileged_client.state == "failed" and not w._using_linux_source():
            status = w.privilege_status.text()
        self.put(height - 4, 1, w.validation_notice.text() or status, 4 if w.validation_notice.text() else 0)
        self.put(height - 3, 1, tr("{0}%   Esc: остановить", w.progress.value()) if busy else
                 tr("[F9] {0}    [F6] Запросить права", w.start_button.text()), 3 if reading else 2)
        self.put(height - 1, 1, tr("Tab/↑↓: поле  Enter: изменить  F1: инфо  F4: журнал  F7: звук {0}  F10: выход",
                                   "+" if w.settings.sound else "−"), 1)
        return items[self.focus]

    def loop(self, w):
        while True:
            QApplication.processEvents()
            item = self.draw(w)
            key = self.key(120)
            if key is None:
                continue
            if w.active_worker is not None:
                if key in ("\x1b", "\x03"):
                    w.cancel_operation()
                continue
            if key in (curses.KEY_F10, "q", "\x03"):
                if w.ssh_test_worker and w.ssh_test_worker.isRunning():
                    continue
                if w.close():
                    return 0
            elif key == curses.KEY_F1:
                self.notice(tr("О программе"), f"{WINDOW_TITLE}\n\n"
                            "        ▄▄\n"
                            "  ▄▄    ██    ▄\n"
                            "   ▀██▄ ██ ▄██\n"
                            " █▄  ██ ████▀\n"
                            " █▀  ██ ████▄\n"
                            "  ▄███▀ ██ ▀██\n"
                            "  ▀▀    ██    ▀\n"
                            "        ▀\n\n© 2026 dimkvin · MIT\n" + greeting(w.settings.theme))
            elif key == curses.KEY_F4:
                self.notice(tr("Журнал"), w.log.toPlainText() or tr("Нет сообщений"))
            elif key in (curses.KEY_F5, curses.KEY_F7):
                if key == curses.KEY_F7:
                    updated = replace(w.settings, sound=not w.settings.sound)
                    if updated.sound:
                        _chime.play()
                else:
                    theme = THEMES[(THEMES.index(w.settings.theme) + 1) % len(THEMES)]
                    updated = replace(w.settings, theme=theme)
                try:
                    updated.save(w.settings_file, w.settings)
                except (OSError, ValueError) as exc:
                    self.notice(tr("Настройки не сохранены"), str(exc))
                w.settings = updated
            elif item is None:
                continue
            elif key in (curses.KEY_F2, curses.KEY_F3):
                w.set_mode("read" if key == curses.KEY_F2 else "write")
                self.focus = 0
            elif key == curses.KEY_F6:
                w.start_privileged_service()
            elif key == curses.KEY_F9:
                if not w._using_linux_source() and not w.privileged_client.ready:
                    self.notice(tr("Доступ к дискам"), tr("Запроси права через F6 и подтверди запрос Polkit."))
                else:
                    w.start_operation()
            elif key in ("\t", curses.KEY_DOWN, curses.KEY_UP, curses.KEY_BTAB):
                self.focus += -1 if key in (curses.KEY_UP, curses.KEY_BTAB) else 1
            elif key in ("\n", "\r", " ", curses.KEY_ENTER):
                label, widget = item
                if not widget.isEnabled():
                    continue
                if isinstance(widget, QLineEdit):
                    if not widget.isReadOnly():
                        self.edit(label, widget)
                        if widget is w.local_page[1]:
                            w.refresh_images()
                        else:
                            widget.editingFinished.emit()
                elif isinstance(widget, QComboBox):
                    self.choose(label, widget)
                else:
                    widget.click()


def run():
    qt = QApplication(["diskstream", "-platform", "offscreen"])
    qt.setQuitOnLastWindowClosed(False)

    def session(screen):
        curses.raw()
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        terminal = Terminal(screen)

        class Controller(MainWindow):
            messages = terminal

            def _confirm_host_key(self, error):
                return terminal.notice(
                    tr("Новый SSH-ключ хоста"),
                    tr("{0} · {1}\n{2}\nСверь отпечаток с сервером. Добавить ключ в ~/.ssh/known_hosts?", error.host, error.key_type, error.fingerprint),
                    confirm=True,
                )

        controller = Controller()
        return terminal.loop(controller)

    return curses.wrapper(session)
