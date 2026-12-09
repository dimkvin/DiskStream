"""Source-level UI contracts that can be checked without importing PySide6."""

import ast
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
APP_PATH = PROJECT_ROOT / "src" / "diskstream" / "app.py"
SOURCE = APP_PATH.read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)
MAIN_WINDOW = next(
    node for node in TREE.body
    if isinstance(node, ast.ClassDef) and node.name == "MainWindow"
)
METHODS = {
    node.name: node
    for node in MAIN_WINDOW.body
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
}


def test_gui_sets_desktop_file_id_before_qapplication_is_constructed():
    app_main = next(
        node for node in TREE.body
        if isinstance(node, ast.FunctionDef) and node.name == "main"
    )
    main_source = ast.get_source_segment(SOURCE, app_main) or ""
    desktop_id = 'QApplication.setDesktopFileName("diskstream")'
    assert desktop_id in main_source
    assert main_source.index(desktop_id) < main_source.index("QApplication(sys.argv)")


def test_gui_refuses_to_run_as_root_instead_of_silently_skipping_polkit():
    app_main = next(
        node for node in TREE.body
        if isinstance(node, ast.FunctionDef) and node.name == "main"
    )
    main_source = ast.get_source_segment(SOURCE, app_main) or ""
    root_guard = 'os.name != "nt" and os.geteuid() == 0'
    assert root_guard in main_source
    assert "file=sys.stderr" in main_source
    assert "return 1" in main_source
    assert main_source.index(root_guard) < main_source.index("QApplication(sys.argv)")


def self_attributes(node):
    return {
        child.attr
        for child in ast.walk(node)
        if isinstance(child, ast.Attribute)
        and isinstance(child.value, ast.Name)
        and child.value.id == "self"
    }


def test_close_event_stops_the_timer_created_by_main_window():
    assert "privilege_timer" in self_attributes(METHODS["__init__"])
    assert "privilege_timer" in self_attributes(METHODS["closeEvent"])
    assert "privileged_timer" not in self_attributes(METHODS["closeEvent"])


def test_storage_group_is_open_first_and_operation_starts_collapsed():
    assert 'CollapsibleSection("Хранилище образов", expanded=True)' in SOURCE
    assert 'CollapsibleSection("Операция", expanded=False)' in SOURCE


def test_accordion_header_cannot_collapse_the_active_section():
    method = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "CollapsibleSection"
    )
    clicked = next(node for node in method.body if isinstance(node, ast.FunctionDef) and node.name == "_header_clicked")
    text = ast.get_source_segment(SOURCE, clicked) or ""
    assert "if not checked" in text
    assert "self.header.setChecked(True)" in text
    assert "self.set_expanded(True, notify=False)" in text


def test_disk_map_keeps_real_sector_coordinates_with_weighted_visual_segments():
    widget = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "DiskMapWidget"
    )
    methods = {
        node.name: node for node in widget.body if isinstance(node, ast.FunctionDef)
    }
    visual = ast.get_source_segment(SOURCE, methods["_visual_segments"]) or ""
    forward = ast.get_source_segment(SOURCE, methods["_lba_to_x"]) or ""
    inverse = ast.get_source_segment(SOURCE, methods["_x_to_lba"]) or ""
    assert "** 0.16" in visual
    assert "part.start_lba" in visual
    assert "part.end_lba_exclusive" in visual
    assert "begin + fraction * (finish - begin)" in inverse
    assert "(lba - begin)" in forward


def test_gpt_metadata_uses_a_separate_right_hand_legend_column():
    assert '"Primary GPT · LBA 1"' in SOURCE
    assert '"Backup GPT · конец"' in SOURCE
    assert '"MBR · LBA 0"' in SOURCE
    widget = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "DiskMapWidget"
    )
    methods = {
        node.name: node for node in widget.body if isinstance(node, ast.FunctionDef)
    }
    legend = ast.get_source_segment(SOURCE, methods["_draw_partition_legend"]) or ""
    assert "meta_x = bar.right() - meta_width + 1" in legend
    assert "partition_right = meta_x - 12" in legend


def test_legend_color_markers_reserve_text_space_instead_of_covering_labels():
    widget = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "DiskMapWidget"
    )
    methods = {
        node.name: node for node in widget.body if isinstance(node, ast.FunctionDef)
    }
    draw_chip = ast.get_source_segment(SOURCE, methods["_draw_chip"]) or ""
    assert "marker_padding = 28 if marker_color is not None else 0" in draw_chip
    assert "text_left = 26" in draw_chip
    assert "rect.adjusted(text_left, 0, -8, 0)" in draw_chip


def test_primary_sections_have_large_bordered_headers():
    section = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "CollapsibleSection"
    )
    assert isinstance(section.bases[0], ast.Name) and section.bases[0].id == "QFrame"
    section_source = ast.get_source_segment(SOURCE, section) or ""
    assert 'self.setObjectName("primarySection")' in section_source
    assert "QFrame.Shape.StyledPanel" in section_source
    assert "self.header.setMinimumHeight(54)" in section_source
    assert 'font-size: 17px; font-weight: 700;' in section_source


def test_description_and_privilege_state_share_a_bordered_header_panel():
    title_bar = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "FramelessTitleBar"
    )
    title_source = ast.get_source_segment(SOURCE, title_bar) or ""
    assert 'self.info_panel.setObjectName("headerInfoPanel")' in title_source
    assert "self.description = QLabel(" in title_source
    assert "self.privilege_status = QLabel(" in title_source
    assert "self.privilege_retry_button = QPushButton(" in title_source
    assert "self.windows_ssh_notice = QLabel(" in title_source
    assert "self.privilege_status = self.title_bar.privilege_status" in SOURCE


def test_program_log_is_hidden_until_the_disclosure_button_is_toggled():
    assert 'self.log_toggle_button.setText("Показать журнал")' in SOURCE
    assert "self.log_toggle_button.toggled.connect(self._toggle_log)" in SOURCE
    assert "self.log.setVisible(False)" in SOURCE
    toggle = METHODS["_toggle_log"]
    toggle_source = ast.get_source_segment(SOURCE, toggle) or ""
    assert "self.log.setVisible(visible)" in toggle_source
    assert '"Скрыть журнал" if visible else "Показать журнал"' in toggle_source


def test_frameless_header_keeps_the_window_draggable_and_closable():
    title_bar = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "FramelessTitleBar"
    )
    methods = {node.name for node in title_bar.body if isinstance(node, ast.FunctionDef)}
    assert {"mousePressEvent", "mouseMoveEvent", "mouseReleaseEvent"} <= methods
    assert 'self.close_button.setText("×")' in SOURCE
    assert "Qt.WindowType.FramelessWindowHint" in SOURCE
    assert "handle.startSystemMove()" in SOURCE
    assert "QSizeGrip(central)" in SOURCE
    assert "self.size_grip.raise_()" in SOURCE


def test_storage_image_selector_is_in_the_storage_group():
    storage_constructor = SOURCE.index('self.storage_group = CollapsibleSection')
    operation_constructor = SOURCE.index('root.addWidget(self.operation_group)')
    image_row = SOURCE.index('image_row = QHBoxLayout()')
    assert storage_constructor < image_row < operation_constructor

def test_storage_form_uses_a_compact_height_for_local_directories():
    storage_changed = METHODS["_storage_changed"]
    text = ast.get_source_segment(SOURCE, storage_changed) or ""
    assert 'self.storage_stack.setFixedHeight({"local": 40, "ssh": 108, "smb": 108}' in text
    assert "self.storage_stack.setFixedHeight(122)" not in SOURCE
    assert 'storage_type_label.setFixedWidth(145)' in SOURCE
    assert 'field_label.setFixedWidth(145)' in SOURCE
    assert 'image_label.setFixedWidth(145)' in SOURCE


def test_text_inputs_have_high_contrast_borders_and_focus_state():
    styles = ast.get_source_segment(SOURCE, METHODS["_apply_styles"]) or ""
    assert "color: #edf3f8" in styles
    assert "background-color: #101923" in styles
    assert "border: 1px solid #536577" in styles
    assert "QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QPlainTextEdit:focus" in styles
    assert "border-color: #69b8f3" in styles
    assert "border: 2px solid #53687c" in styles
    assert "input_widget.setStyleSheet(input_style)" in styles
    assert "input_widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)" in styles


def test_accordion_content_does_not_shadow_input_stylesheets():
    section = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "CollapsibleSection"
    )
    section_source = ast.get_source_segment(SOURCE, section) or ""
    assert 'self.content.setObjectName("sectionContent")' in section_source
    assert 'self.content.setStyleSheet("background: transparent; border: 0;")' not in section_source
    styles = ast.get_source_segment(SOURCE, METHODS["_apply_styles"]) or ""
    assert "QWidget#sectionContent { background: transparent; border: 0; }" in styles


def test_close_button_is_large_again():
    title_bar = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "FramelessTitleBar"
    )
    title_source = ast.get_source_segment(SOURCE, title_bar) or ""
    assert "self.close_button.setFixedSize(44, 44)" in title_source
    assert "font-size: 36px" in title_source

def test_submodule_url_does_not_embed_credentials():
    gitmodules = Path(__file__).resolve().parents[1] / ".gitmodules"
    config = gitmodules.read_text(encoding="utf-8")
    assert "url = https://git.valcom.ru:3000/Dimkvin/pyencase.git" in config
    assert "https://" in config and "@git.valcom.ru" not in config


def test_gui_preflight_does_not_require_blockdev_executable():
    start = ast.get_source_segment(SOURCE, METHODS["start_operation"]) or ""
    assert 'required_tools = ("dd", "xz") if os.name == "nt" else ("dd", "xz", "lsblk")' in start
    assert "blockdev" not in start


def test_gpt_checkbox_describes_automatic_range_extension_and_backup_relocation():
    assert 'self.clone_gpt_checkbox.setChecked(True)' in SOURCE
    assert 'QCheckBox("Резервная GPT в конце образа / диска")' in SOURCE
    assert "DiskStream автоматически увеличит конец диапазона на нужное число секторов" in SOURCE
    assert "размер образа соответственно увеличится" in SOURCE
    assert "setWhatsThis(" in SOURCE
    assert "переносится к последнему сектору целевого диска" in SOURCE
    assert 'clone_gpt=clone_gpt' in SOURCE


def test_windows_startup_uses_uac_instead_of_disabled_backend_placeholder():
    main_window = next(
        node for node in TREE.body
        if isinstance(node, ast.ClassDef) and node.name == "MainWindow"
    )
    constructor = next(
        node for node in main_window.body
        if isinstance(node, ast.FunctionDef) and node.name == "__init__"
    )
    constructor_source = ast.get_source_segment(SOURCE, constructor) or ""
    assert '"UAC: подготовка доступа к физическим дискам…"' in constructor_source
    assert "self.privilege_timer.start()" in constructor_source
    assert "Windows backend дисковых операций пока не реализован" not in constructor_source


def test_windows_disk_refresh_uses_cross_platform_enumerator():
    refresh = ast.get_source_segment(SOURCE, METHODS["refresh_disks"]) or ""
    assert "enumerate_disks(include_loop=self.show_loop_checkbox.isChecked())" in refresh
    assert "Windows backend ещё не реализован" not in refresh


def test_windows_subprocesses_are_started_without_console_windows():
    assert 'creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)' in SOURCE



def test_onefile_vendor_tools_are_resolved_next_to_the_original_executable():
    resolver = ast.get_source_segment(SOURCE, METHODS["resolve_command"]) if "resolve_command" in METHODS else None
    if resolver is None:
        core_source = (PROJECT_ROOT / "src/diskstream/core.py").read_text(encoding="utf-8")
        core_tree = ast.parse(core_source)
        resolver_node = next(
            node for node in core_tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "resolve_command"
        )
        resolver = ast.get_source_segment(core_source, resolver_node) or ""
    assert "Path(sys.argv[0]).absolute().parent" in resolver
    assert 'root / "vendor_tools" / name' in resolver
    assert "containing_dir" in resolver


def test_xz_metadata_probe_suppresses_windows_console_windows():
    core_source = (PROJECT_ROOT / "src/diskstream/core.py").read_text(encoding="utf-8")
    core_tree = ast.parse(core_source)
    size_node = next(
        node for node in core_tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "xz_uncompressed_size"
    )
    size_source = ast.get_source_segment(core_source, size_node) or ""
    assert 'getattr(subprocess, "CREATE_NO_WINDOW", 0)' in size_source



def test_windows_helper_supports_onefile_executable_fallback():
    helper_source = (PROJECT_ROOT / "src/diskstream/windows_privileged.py").read_text(encoding="utf-8")
    helper_tree = ast.parse(helper_source)
    session_class = next(
        node for node in helper_tree.body
        if isinstance(node, ast.ClassDef) and node.name == "WindowsPrivilegedSession"
    )
    helper_target = next(
        node for node in session_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_helper_target"
    )
    method_source = ast.get_source_segment(helper_source, helper_target) or ""
    assert 'Path(sys.argv[0]).suffix.casefold() == ".exe"' in method_source
    assert '"--diskstream-windows-helper"' in method_source


def test_windows_operation_subprocesses_do_not_show_console_windows():
    worker_source = (PROJECT_ROOT / "src/diskstream/worker.py").read_text(encoding="utf-8")
    assert 'self._creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0' in worker_source
    assert "creationflags=self._creationflags" in worker_source


def test_worker_does_not_kill_long_running_xz_after_ten_seconds():
    worker_source = (Path(__file__).resolve().parents[1] / "src" / "diskstream" / "worker.py").read_text(encoding="utf-8")
    wait_body = worker_source.split("    def _wait_process(", 1)[1].split("    def _read_to_local(", 1)[0]
    assert "process.wait(timeout=0.25)" in wait_body
    assert "if not self._cancel.is_set():" in wait_body
    assert "process.kill()" in wait_body
    assert "process.wait(timeout=10)" not in wait_body
