import base64
import logging
import math
import re
import sys
import time
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QFont,
    QImage,
    QPainter,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

if hasattr(sys, "_MEIPASS"):
    _base = Path(sys._MEIPASS)
else:
    _base = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(_base))

from _loader import load_sibling
from i18n import T

_main_loop_mod = load_sibling("main_loop", "core/05_main_loop.py")
activate_window = _main_loop_mod.activate_window
get_window_hwnd = getattr(_main_loop_mod, "get_window_hwnd_orig", lambda title: None)
get_window_rect = _main_loop_mod.get_window_rect
get_window_client_size = getattr(_main_loop_mod, "get_window_client_size", lambda title: None)
get_window_client_offset = getattr(_main_loop_mod, "get_window_client_offset", lambda title: None)
get_client_rect_for_image = getattr(
    _main_loop_mod, "get_client_rect_for_image", lambda title, img_w, img_h: None
)
recognize = _main_loop_mod.recognize
find_text = _main_loop_mod.find_text
crop_roi = _main_loop_mod.crop_roi
_capture_pipeline = load_sibling("capture_pipeline", "core/17_capture_pipeline.py")
capture_frame = _capture_pipeline.capture_frame

_pw_mod = load_sibling("print_window", "core/15_print_window.py")
is_black_capture = _pw_mod.is_black_capture
is_admin = _pw_mod.is_admin

_rule_mod = load_sibling("rule_engine", "core/04_rule_engine.py")
_get_interaction_mode = _rule_mod.get_config_interaction_mode
Step = _rule_mod.Step
RuleGroup = _rule_mod.RuleGroup
_STEP_DEFAULTS = _rule_mod._STEP_DEFAULTS

_rule_migration_mod = load_sibling("rule_migration", "core/rule_migration.py")
_validate_drag_endpoint = _rule_migration_mod.validate_drag_endpoint
_has_legacy_drag_offset = _rule_migration_mod.has_legacy_drag_offset
_ocr_mod = load_sibling("ocr_engine", "core/02_ocr_engine.py")
_input_mod = load_sibling("pynput_input", "core/03_pynput_input.py")
_tmpl_mod = load_sibling("template_matching", "core/11_template_matching.py")
_template_crop_mod = load_sibling("template_crop", "gui/15_template_crop.py")
trim_template_dialog = _template_crop_mod.trim_template_dialog
_template_picker_mod = load_sibling("template_picker", "gui/16_template_picker.py")
pick_template_dialog = _template_picker_mod.pick_template_dialog
_template_color_mask_mod = load_sibling("template_color_mask", "gui/17_template_color_mask.py")
_color_eyedropper_mod = load_sibling("color_eyedropper", "gui/18_color_eyedropper.py")
_roi_color_pick_mod = load_sibling("roi_color_pick", "gui/19_roi_color_pick.py")
_stop_groups_mod = load_sibling("stop_groups_picker", "gui/stop_groups_picker.py")
_StopGroupsPicker = _stop_groups_mod.StopGroupsPicker


class _NoWheelCombo(QComboBox):
    def wheelEvent(self, e):
        e.ignore()


class _WindowCombo(_NoWheelCombo):
    def __init__(self, refresh_fn, parent=None):
        super().__init__(parent)
        self._refresh_fn = refresh_fn

    def showPopup(self):
        self._refresh_fn()
        super().showPopup()


class _KeyCombo(_NoWheelCombo):
    def keyPressEvent(self, event):
        text = event.text()
        if (
            text
            and len(text) == 1
            and text.isprintable()
            and event.modifiers()
            in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier)
        ):
            key = text.lower()
            count = self.count()
            if count == 0:
                return
            start = self.currentIndex() + 1
            for i in range(count):
                idx = (start + i) % count
                item = self.itemText(idx)
                if item and item.lower().startswith(key):
                    self.setCurrentIndex(idx)
                    if not self.view().isVisible():
                        self.showPopup()
                    return
        super().keyPressEvent(event)


class _NoWheelSpin(QSpinBox):
    def wheelEvent(self, e):
        e.ignore()


class _NoWheelDoubleSpin(QDoubleSpinBox):
    def wheelEvent(self, e):
        e.ignore()


class _TrimDoubleSpin(_NoWheelDoubleSpin):
    """顯示層去掉無意義的尾隨零（55.000… → 55、55.500… → 55.5）。

    只覆寫 Qt 的顯示轉換，不呼叫 setText（不會動到編輯中的游標），也不改
    decimals／value，故內部精度與資料庫存值完全不變。用 locale 格式化，
    避免小數分隔符非「.」的地區把顯示文字解讀成別的值。
    """

    def textFromValue(self, value):  # Qt override
        loc = self.locale()
        # QDoubleSpinBox 內部已把值四捨五入到 decimals 位；repr() 給出最短可逆
        # 表示（不會像 %.15f 把 55.1234 印成 55.123399999999997）。
        text = repr(round(float(value), self.decimals()))
        if text.endswith(".0"):
            text = text[:-2]
        if text in ("-0", "0"):
            return "0"
        sep = loc.decimalPoint()
        return text.replace(".", sep) if sep != "." else text


def _num_to_int(raw, default):
    """轉成 QSpinBox 可接受的 int；無法轉換時回 default。"""
    try:
        return int(raw)
    except (TypeError, ValueError, OverflowError):
        return default


def _num_is_finite(raw) -> bool:
    """是否為有限數值（None／NaN／±Infinity／非數值皆 False）。"""
    try:
        return math.isfinite(float(raw))
    except (TypeError, ValueError, OverflowError):
        return False


def _num_to_finite_float(raw, default):
    """轉成有限浮點數；None／NaN／±Infinity／非數值皆回 default。"""
    return float(raw) if _num_is_finite(raw) else default


def _notes_height(doc_h) -> int:
    """備註框高度：短備註維持 60px，隨內容長高但最多 240px（約 10 行）。"""
    return max(60, min(240, int(doc_h) + 10))


def _notes_doc_height(doc) -> float:
    """備註內容的實際像素高（含長句折行），不用文件回傳的行數。"""
    layout = doc.documentLayout()
    height = 0.0
    block = doc.begin()
    while block.isValid():
        height += layout.blockBoundingRect(block).height()
        block = block.next()
    return height


class _RawValue:
    """數值欄位的「原始值保全」：使用者沒改過就寫回原始值。

    既有任務 JSON 的數值可能超出 widget 可表示範圍（wait.ms=120000 而 GUI
    上限 60000）、精度被 widget 截斷（fuzzy_threshold=0.8555 而小數位 3），
    或值本身無效（compare.value=null）。直接寫回 widget 的值，等於在使用者
    完全沒動過的情況下靜默改寫既有資料。

    這裡記住原始值與「使用者是否真的改過」：未編輯時保存原值，使用者主動
    改過才保存 widget 的新值。原始值只存在於 Step.params，表單重建後仍可恢復。
    """

    def __init__(self, widget, raw):
        self._widget = widget
        self._raw = raw
        self._dirty = False
        self._initial = widget.value()
        # 在初始 setValue 之後才綁定 → 初始化不會被當成使用者修改
        widget.valueChanged.connect(self._on_changed)

    def _on_changed(self, *_args):
        if self._widget.value() != self._initial:
            self._dirty = True

    @property
    def dirty(self) -> bool:
        return self._dirty

    def value(self):
        """保存時應寫入的值。"""
        return self._widget.value() if self._dirty else self._raw


def _bind_raw_value(widget, raw, shown):
    """回填數值欄位並回傳 _RawValue 保管物件（未編輯時保存 raw）。

    shown 是 widget 實際顯示的值；raw 無法被 widget 表示時（超出範圍或精度）
    由呼叫端給暫存安全值，這裡額外附上提示讓使用者知道原始值被保留。
    """
    widget.setValue(shown)
    keeper = _RawValue(widget, raw)
    if raw is not None and widget.value() != raw:
        old = widget.toolTip()
        note = T("step_form.value_kept", value=raw)
        widget.setToolTip(f"{old}\n{note}" if old else note)
    return keeper


def _rule_own_group_id(rule_id: str, groups_provider) -> Optional[str]:
    """回傳包含該規則的群組 id（支援 dict 與 RuleGroup 物件）；找不到回 None。"""
    if not rule_id or not groups_provider:
        return None
    for g in groups_provider() or []:
        gid = g.get("id", "") if isinstance(g, dict) else g.id
        rids = g.get("rule_ids", []) if isinstance(g, dict) else g.rule_ids
        if rule_id in (rids or []):
            return gid
    return None


def _set_form_row_visible(form_layout, field_widget, show: bool):
    """QFormLayout 整行顯示/隱藏：label 與 field 分屬兩個 item，只藏 field 會
    殘留標籤（verify 通知行曾因此留下空標籤）。找不到標籤時只處理 field。"""
    field_widget.setVisible(show)
    try:
        label = form_layout.labelForField(field_widget)
    except Exception:
        label = None
    if label is not None:
        label.setVisible(show)


_group_models = load_sibling("rule_models", "core/rule_models.py")
group_display_name = _group_models.group_display_name


def _group_name_for_id(gid: str, groups_provider) -> str:
    """群組 id → 名稱（支援 dict 或 RuleGroup 物件）；找不到回原 id。"""
    if not gid or not groups_provider:
        return gid or ""
    for g in groups_provider() or []:
        g_id = g.get("id", "") if isinstance(g, dict) else g.id
        if g_id == gid:
            return group_display_name(g) or gid
    return gid


def _default_notify_preview(
    rule_id: str, rules_provider, groups_provider, other_stop_groups: list[str]
) -> str:
    """on_fail notify 空訊息的灰字預覽（規則名 + 停止群組名；無群組用 fallback 模板）。

    僅供參考：實際執行時以使用者另選的 stop_groups 與執行端解讀為準。
    """
    rule_name = _resolve_rule_name(rule_id, rules_provider)
    stop_ids = list(other_stop_groups or [])
    if not stop_ids:
        own = _rule_own_group_id(rule_id, groups_provider)
        if own:
            stop_ids = [own]
    if stop_ids:
        names = T("notify.group_sep").join(
            _group_name_for_id(gid, groups_provider) for gid in stop_ids
        )
        return T("notify.fail_default", rule=rule_name, group=names)
    return T("notify.fail_default_nostop", rule=rule_name)


def _resolve_rule_name(rule_id: str, rules_provider=None) -> str:
    if not rule_id or not rules_provider:
        return rule_id
    for r in rules_provider():
        if r.id == rule_id:
            return r.name
    return rule_id


def _populate_rule_combo(combo, rules, groups=None, exclude_rule_id=""):
    """依「群組 › 規則」階層填入跳轉目標下拉選單；未分群規則平鋪在最後。"""
    combo.clear()
    rule_map = {r.id: r for r in rules}
    seen = set()
    for g in groups or []:
        for rid in g.rule_ids:
            r = rule_map.get(rid)
            if r is None or r.id == exclude_rule_id:
                continue
            combo.addItem(f"{group_display_name(g)} › {r.name}", r.id)
            seen.add(r.id)
    for r in rules:
        if r.id in seen or r.id == exclude_rule_id:
            continue
        combo.addItem(r.name, r.id)


def _select_combo_keep_unknown(combo, value) -> bool:
    """在 ComboBox 中選取 value；清單沒有這個值時保留原值，不得靜默換成第一項。

    找不到時補一個顯示為「(未知: value)」的項目並選中，
    儲存時 combo.currentData() 就會寫回原值 → 未知值不會被第一個選項覆蓋。

    與 `_JumpStepForm` 及 on_fail 跳轉下拉的既有做法一致。
    """
    idx = combo.findData(value)
    if idx >= 0:
        combo.setCurrentIndex(idx)
        return True
    if value:
        combo.addItem(T("step_form.unknown_rule", id=value), value)
        combo.setCurrentIndex(combo.count() - 1)
        return True
    return False


# 加總閘門的判斷方式：operator → 白話標籤 key。表單與步驟摘要共用同一份，
# 避免兩處各寫一次而漂移。
_SUM_OP_LABEL_KEYS = {
    ">=": "step_form.sum_op_at_least",
    ">": "step_form.sum_op_more_than",
    "<=": "step_form.sum_op_at_most",
    "<": "step_form.sum_op_less_than",
    "==": "step_form.sum_op_exactly",
    "!=": "step_form.sum_op_not",
}


def _fmt_roi(roi: dict) -> str:
    x, y, w, h = roi.get("x", 0), roi.get("y", 0), roi.get("w", 0), roi.get("h", 0)
    if w <= 1.0 and h <= 1.0 and not (x == 0 and y == 0 and w == 0 and h == 0):
        return f"({x:.0%},{y:.0%}) {w:.0%}×{h:.0%}"
    return f"({int(x)},{int(y)}) {int(w)}×{int(h)}"


def _fmt_capture_size(capture_size) -> str | None:
    if not isinstance(capture_size, (list, tuple)) or len(capture_size) != 2:
        return None
    try:
        w, h = int(capture_size[0]), int(capture_size[1])
    except (TypeError, ValueError):
        return None
    return f"{w}×{h}" if w > 0 and h > 0 else None


def _fmt_point(px, py) -> str:
    """座標顯示：兩軸皆為比例（且至少一軸是浮點）時用百分比，否則用像素整數。

    非法值（字串、NaN/Infinity、巨整數）原樣顯示，不猜測也不改寫。
    """
    try:
        if (isinstance(px, float) or isinstance(py, float)) and px <= 1.0 and py <= 1.0:
            return f"({px:.0%},{py:.0%})"
        return f"({int(px)},{int(py)})"
    except (TypeError, ValueError, OverflowError):
        return f"({px},{py})"


def _fmt_number(value) -> str:
    """顯示用數字：去掉無意義尾隨零（55.0 → 55、55.5 → 55.5），保留有效位數。

    repr() 是 Python 最短可逆表示，不會像 %.10f 那樣補零或截掉精度；
    僅用於顯示，不影響儲存值與比較結果。
    """
    try:
        text = repr(float(value))
    except (TypeError, ValueError, OverflowError):
        return str(value)
    return text[:-2] if text.endswith(".0") else text


def _drag_end_state(x, y) -> str:
    """Drag 終點資料狀態：unset / incomplete / invalid / ratio / pixel。"""
    if x is None and y is None:
        return "unset"
    if x is None or y is None:
        return "incomplete"
    if isinstance(x, bool) or isinstance(y, bool):
        return "invalid"
    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        return "invalid"
    try:
        xf, yf = float(x), float(y)
    except (OverflowError, ValueError):
        return "invalid"
    if not math.isfinite(xf) or not math.isfinite(yf):
        return "invalid"
    # 與 core resolve_drag_end → _resolve_point 同一判斷：兩軸都 <=1 才是比例
    return "ratio" if xf <= 1.0 and yf <= 1.0 else "pixel"


def _drag_needs_repair(params) -> bool:
    """此 Drag 參數是否需要修復舊版終點。

    判定一律取自 core `validate_drag_endpoint`（唯一事實來源）；GUI 只負責
    顯示與導引，不重寫 legacy 狀態機。
    """
    return _validate_drag_endpoint(params).get("status") == "needs_repair"


def _end_spin_value(value):
    """終點軸在 0..1 SpinBox 裡可顯示的值；不可表示時回 None（不夾值）。"""
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        v = float(value)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(v) or v < 0.0 or v > 1.0:
        return None
    return v


def _core_key_names() -> tuple[str, ...]:
    """Core（core/03_pynput_input.py）真正能解析的按鍵名稱。

    Core 是按鍵支援的事實來源：GUI 不另外維護一份按鍵清單，
    只補上「Core 支援、但既有 GUI 清單未提供」的鍵。
    """
    names = set(getattr(_input_mod, "_KEY_MAP", {}) or {})
    names |= set(getattr(_input_mod, "_NUMPAD_VK", {}) or {})
    return tuple(sorted(names))


def _make_key_combo(parent=None):
    cb = _KeyCombo(parent)
    for group in [
        [(T("summary.format_key", i=i), str(i)) for i in range(10)],
        [
            "Enter",
            "Escape",
            "Space",
            "Tab",
            "Backspace",
            "Delete",
            "Insert",
            "Home",
            "End",
            "PgUp",
            "PgDn",
        ],
        ["Up", "Down", "Left", "Right"],
        [f"F{i}" for i in range(1, 13)],
        [chr(c) for c in range(ord("a"), ord("z") + 1)],
        {
            t: v
            for t, v in zip(
                [
                    "Ctrl+C",
                    "Ctrl+V",
                    "Ctrl+X",
                    "Ctrl+A",
                    "Ctrl+S",
                    "Ctrl+Z",
                    "Ctrl+Y",
                    "Ctrl+F",
                    "Ctrl+D",
                    "Ctrl+W",
                    "Ctrl+T",
                    "Ctrl+N",
                    "Ctrl+O",
                    "Ctrl+P",
                    "Ctrl+R",
                ],
                [
                    "^c",
                    "^v",
                    "^x",
                    "^a",
                    "^s",
                    "^z",
                    "^y",
                    "^f",
                    "^d",
                    "^w",
                    "^t",
                    "^n",
                    "^o",
                    "^p",
                    "^r",
                ],
            )
        }.items(),
        [
            "Numpad0",
            "Numpad1",
            "Numpad2",
            "Numpad3",
            "Numpad4",
            "Numpad5",
            "Numpad6",
            "Numpad7",
            "Numpad8",
            "Numpad9",
            "NumpadAdd",
            "NumpadSub",
            "NumpadMult",
            "NumpadDiv",
            "NumpadEnter",
            "NumpadDel",
        ],
    ]:
        cb.insertSeparator(cb.count())
        for item in group:
            if isinstance(item, tuple):
                text, data = item
            else:
                text = data = item
            cb.addItem(text, data)
    # Core 支援、但上面清單未提供的鍵自動補齊（以小寫比較）。
    # 少了這一步，合法按鍵（例如 capslock / win / lshift）不在下拉中，
    # 載入既有任務時會找不到項目而落到第一項，存檔時就把原值清空（D-1）。
    existing = {
        cb.itemData(i).lower() for i in range(cb.count()) if isinstance(cb.itemData(i), str)
    }
    extra = [(n.capitalize(), n) for n in _core_key_names() if n.lower() not in existing]
    if extra:
        cb.insertSeparator(cb.count())
        for text, data in extra:
            cb.addItem(text, data)
    cb.setCurrentIndex(0)
    return cb


# ── DragHandle ──


class _MatchImageStepForm(QWidget):
    def __init__(
        self,
        parent_list,
        step,
        idx,
        roi_cb,
        capture_cb=None,
        rules_provider=None,
        exclude_rule_id="",
        step_count=0,
        window_title_cb=None,
        groups_provider=None,
        task_path_cb=None,
    ):
        super().__init__()
        self._list = parent_list
        self._step = step
        self._idx = idx
        self._roi_cb = roi_cb
        self._capture_cb = capture_cb
        self._rules_provider = rules_provider
        self._exclude_rule_id = exclude_rule_id
        self._step_count = step_count
        self._window_title_cb = window_title_cb
        self._groups_provider = groups_provider
        self._task_path_cb = task_path_cb
        p = step.params
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        # Template file + test button
        tmpl_row = QWidget()
        tmpl_layout = QHBoxLayout(tmpl_row)
        tmpl_layout.setContentsMargins(0, 0, 0, 0)
        self._thumb = QLabel()
        self._thumb.setFixedSize(64, 64)
        self._thumb.setStyleSheet(
            "border: 1px solid #888; border-radius: 4px; background: #2a2a2a;"
        )
        self._thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        tmpl_layout.addWidget(self._thumb)
        tmpl_path = p.get("template") or ""
        tmpl_data = p.get("template_data") or ""
        label_text = (
            Path(tmpl_path).stem
            if tmpl_path.strip()
            else (T("step_form.embedded_image") if tmpl_data.strip() else T("ui.no_group"))
        )
        self._tmpl_label = QLabel(label_text)
        self._source_label = QLabel("")
        self._source_label.setStyleSheet("color:#888; font-size:11px;")
        self._source_label.setVisible(False)
        name_col = QWidget()
        name_layout = QVBoxLayout(name_col)
        name_layout.setContentsMargins(0, 0, 0, 0)
        name_layout.setSpacing(0)
        name_layout.addWidget(self._tmpl_label)
        name_layout.addWidget(self._source_label)
        self._capture_btn = QPushButton(T("step_form.capture_region"))
        self._capture_btn.clicked.connect(self._capture_template)
        self._pick_btn = QPushButton(T("step_form.pick_existing_image"))
        self._pick_btn.setToolTip(T("step_form.pick_existing_image.tooltip"))
        self._pick_btn.clicked.connect(self._pick_existing_template)
        self._trim_btn = QPushButton(T("step_form.trim_template"))
        self._trim_btn.clicked.connect(self._trim_template)
        self._img_compare_btn = QPushButton(T("step_form.compare_image"))
        self._img_compare_btn.clicked.connect(self._img_compare_match)
        self._img_compare_result = QLabel("")
        self._img_compare_result.setWordWrap(True)
        self._img_compare_result.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
        )
        self._img_compare_result.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._img_compare_result.setContentsMargins(0, 4, 0, 0)
        self._img_compare_result.setVisible(False)
        tmpl_layout.addWidget(name_col, 1)
        tmpl_layout.addWidget(self._capture_btn)
        tmpl_layout.addWidget(self._pick_btn)
        tmpl_layout.addWidget(self._trim_btn)
        tmpl_layout.addWidget(self._img_compare_btn)
        form.addRow(T("step_form.template_image"), tmpl_row)
        form.addRow("", self._img_compare_result)
        self._update_thumbnail()

        # ROI
        roi = p.get("roi", {})
        z = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        self._roi_label = QLabel(T("summary.whole_window") if z else _fmt_roi(roi))
        self._roi_btn = QPushButton(T("step_form.search_roi"))
        self._roi_btn.setToolTip(T("tooltip.roi"))
        self._roi_btn.clicked.connect(self._pick_roi)
        roi_row = QWidget()
        rr_layout = QHBoxLayout(roi_row)
        rr_layout.setContentsMargins(0, 0, 0, 0)

        rr_layout.addWidget(self._roi_label)
        rr_layout.addWidget(self._roi_btn)
        form.addRow(T("step_form.search_region"), roi_row)

        # Threshold（基本：主要調整旋鈕，留在基本區）
        self._threshold = _NoWheelDoubleSpin()
        self._threshold.setRange(0.01, 1.0)
        self._threshold.setDecimals(2)
        self._threshold.setSingleStep(0.05)
        self._threshold.setValue(p.get("threshold", 0.8))
        form.addRow(T("step_form.threshold"), self._threshold)

        # UX 2B-07：進階設定（顏色比對/延遲等 refinements）預設收合，
        # 減少基本區資訊密度；on_fail 另有獨立開關（維持原狀）。
        self._adv_expanded = False
        self._adv_toggle_btn = QPushButton(T("step_form.toggle_image_adv_collapsed"))
        self._adv_toggle_btn.setFlat(True)
        self._adv_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._adv_toggle_btn.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._adv_toggle_btn.clicked.connect(self._toggle_advanced)
        form.addRow(self._adv_toggle_btn)

        self._adv_container = QWidget()
        self._adv_container.setVisible(False)
        adv_form = QFormLayout(self._adv_container)
        adv_form.setContentsMargins(0, 0, 0, 0)
        form.addRow(self._adv_container)

        self._match_color = QCheckBox(T("step_form.match_color"))
        self._match_color.setChecked(p.get("match_color", False))
        self._match_color.setToolTip(T("tooltip.match_color"))
        adv_form.addRow("", self._match_color)

        self._color_tolerance = _NoWheelSpin()
        self._color_tolerance.setRange(0, 255)
        self._color_tolerance.setValue(p.get("color_tolerance", 100))
        self._color_tolerance.setSuffix(T("step_form.color_suffix_short"))
        self._color_tolerance.setToolTip(T("tooltip.color_tolerance"))
        adv_form.addRow("", self._color_tolerance)

        self._color_mask = p.get("color_mask")
        self._color_mask_btn = QPushButton(T("step_form.color_mask_edit"))
        self._color_mask_btn.setToolTip(T("tooltip.color_mask"))
        self._color_mask_btn.clicked.connect(self._edit_color_mask)
        self._color_mask_status = QLabel("")
        self._color_mask_status.setWordWrap(True)
        color_mask_row = QWidget()
        cm_layout = QHBoxLayout(color_mask_row)
        cm_layout.setContentsMargins(0, 0, 0, 0)
        cm_layout.addWidget(self._color_mask_btn)
        cm_layout.addWidget(self._color_mask_status, 1)
        adv_form.addRow(T("step_form.color_mask"), color_mask_row)

        def _on_match_color_toggled(checked):
            self._color_tolerance.setEnabled(checked)
            self._update_color_mask_status()

        self._match_color.toggled.connect(_on_match_color_toggled)
        self._color_tolerance.valueChanged.connect(self._update_color_mask_status)
        _on_match_color_toggled(self._match_color.isChecked())

        self._after_delay = _NoWheelSpin()
        self._after_delay.setRange(0, 60000)
        self._after_delay.setSingleStep(100)
        self._after_delay.setSuffix(" ms")
        # 超出 GUI 上限但 Core 合法的既有值（after_delay_ms=120000）：未編輯時保留原值
        _raw_after_delay = p.get("after_delay_ms", 0)
        self._after_delay_raw = _bind_raw_value(
            self._after_delay, _raw_after_delay, _num_to_int(_raw_after_delay, 0)
        )
        self._after_delay.setToolTip(T("tooltip.detect_after_delay"))
        adv_form.addRow(T("step_form.detect_after_delay_label"), self._after_delay)
        # Verify 已收斂至動作四類（ADR-0005），圖片比對不再提供驗證入口

        # ── on_fail collapsible section ──
        self._on_fail_expanded = False
        self._toggle_btn = QPushButton(T("step_form.toggle_image_collapsed"))
        self._toggle_btn.setFlat(True)
        self._toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_btn.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._toggle_btn.clicked.connect(self._toggle_on_fail)
        form.addRow(self._toggle_btn)

        self._on_fail_container = QWidget()
        self._on_fail_container.setVisible(False)
        of_form = QFormLayout(self._on_fail_container)
        of_form.setContentsMargins(0, 0, 0, 0)
        self._of_form = of_form

        self._of_action = _NoWheelCombo()
        self._of_action.addItem(T("step_form.of_skip_once"), "stop")
        self._of_action.addItem(T("step_form.of_skip_rule"), "advance")
        self._of_action.addItem(T("step_form.of_jump_step"), "skip")
        self._of_action.addItem(T("step_form.of_jump_rule"), "jump")
        self._of_action.addItem(T("step_form.of_key_continue"), "key")
        self._of_action.addItem(T("step_form.of_notify_stop"), "notify")
        self._of_action.setItemData(0, T("step_form.of_skip_once_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(1, T("step_form.of_skip_rule_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(2, T("step_form.of_jump_step_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(3, T("step_form.of_jump_rule_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(
            4, T("step_form.of_key_continue_tip"), Qt.ItemDataRole.ToolTipRole
        )
        self._of_action.setItemData(
            5, T("step_form.of_notify_stop_tip"), Qt.ItemDataRole.ToolTipRole
        )
        raw_of = p.get("on_fail", "stop")
        default_notify_msg = ""
        default_notify_groups: list[str] = []
        if isinstance(raw_of, dict):
            of_act = raw_of.get("action", "stop")
            if raw_of.get("action") == "notify":
                default_notify_msg = raw_of.get("message", "")
                default_notify_groups = raw_of.get("stop_groups", [])
        else:
            of_act = raw_of
        # 智能預設：未存過 stop_groups 時，先勾選本規則所在的群組
        if not default_notify_groups:
            own = _rule_own_group_id(self._exclude_rule_id, self._groups_provider)
            if own:
                default_notify_groups = [own]
        idx_of = self._of_action.findData(of_act)
        if idx_of >= 0:
            self._of_action.setCurrentIndex(idx_of)
        self._of_action.currentIndexChanged.connect(self._on_of_action_changed)
        of_form.addRow(T("step_form.action"), self._of_action)

        self._of_fail_duration = _NoWheelDoubleSpin()
        self._of_fail_duration.setRange(0.0, 30.0)
        self._of_fail_duration.setSingleStep(0.5)
        self._of_fail_duration.setSuffix(T("step_form.of_skip_suffix"))
        self._of_fail_duration.setDecimals(1)
        default_duration = raw_of.get("fail_duration_sec", 0.0) if isinstance(raw_of, dict) else 0.0
        try:
            default_duration = float(default_duration)
        except (TypeError, ValueError):
            default_duration = 0.0
        self._of_fail_duration.setValue(default_duration)
        of_form.addRow(T("step_form.fail_duration"), self._of_fail_duration)

        # skip row (jump to step)
        self._of_skip_row = QWidget()
        sf = QHBoxLayout(self._of_skip_row)
        sf.setContentsMargins(0, 0, 0, 0)
        self._of_skip_combo = _NoWheelCombo()
        self._populate_skip_combo(raw_of.get("skip_to", -1) if isinstance(raw_of, dict) else -1)
        sf.addWidget(QLabel(T("step_form.skip_to")))
        sf.addWidget(self._of_skip_combo)
        sf.addStretch()
        of_form.addRow("", self._of_skip_row)

        # jump row (jump to rule)
        self._of_jump_row = QWidget()
        jf = QHBoxLayout(self._of_jump_row)
        jf.setContentsMargins(0, 0, 0, 0)
        self._of_jump_combo = _NoWheelCombo()
        _populate_rule_combo(
            self._of_jump_combo,
            rules_provider() if rules_provider else [],
            groups_provider() if groups_provider else [],
            self._exclude_rule_id,
        )
        if isinstance(raw_of, dict) and raw_of.get("action") == "jump":
            target_id = raw_of.get("rule_id", "")
            j_idx = self._of_jump_combo.findData(target_id)
            if j_idx < 0 and target_id:
                # keep unknown by adding placeholder; jump combo will show it
                self._of_jump_combo.addItem(T("step_form.unknown_rule", id=target_id), target_id)
                j_idx = self._of_jump_combo.count() - 1
            self._of_jump_combo.setCurrentIndex(max(j_idx, 0))
        jf.addWidget(QLabel(T("step_form.skip_to")))
        jf.addWidget(self._of_jump_combo)
        jf.addStretch()
        of_form.addRow("", self._of_jump_row)

        # key row
        self._of_key = _make_key_combo()
        if isinstance(raw_of, dict) and raw_of.get("action") == "key":
            kv = raw_of.get("key", "")
            k_idx = self._of_key.findData(kv)
            if k_idx >= 0:
                self._of_key.setCurrentIndex(k_idx)
        self._of_key_row = QWidget()
        kf = QHBoxLayout(self._of_key_row)
        kf.setContentsMargins(0, 0, 0, 0)
        kf.addWidget(QLabel(T("step_form.press_key")))
        kf.addWidget(self._of_key)
        kf.addWidget(QLabel(T("step_form.then_continue")))
        kf.addStretch()
        of_form.addRow("", self._of_key_row)

        # notify widgets
        self._of_notify_msg = QLineEdit()
        self._of_notify_msg.setPlaceholderText(
            _default_notify_preview(
                self._exclude_rule_id,
                self._rules_provider,
                self._groups_provider,
                default_notify_groups,
            )
        )
        of_form.addRow(T("step_form.notify_message"), self._of_notify_msg)
        self._of_notify_msg.setText(default_notify_msg)
        self._of_notify_groups = _StopGroupsPicker(
            groups_provider=groups_provider,
            selected=default_notify_groups,
        )
        of_form.addRow(T("step_form.stop_groups"), self._of_notify_groups)

        form.addRow(self._on_fail_container)
        self._on_of_action_changed()

    def _populate_skip_combo(self, current_skip_to):
        self._of_skip_combo.clear()
        self._of_skip_combo.addItem(T("step_form.this_rule_end"), self._step_count)
        start = self._idx + 2  # 1-based, after current
        for i in range(start, self._step_count + 1):
            self._of_skip_combo.addItem(T("step_form.step_n", i=i), i - 1)
        if current_skip_to >= 0:
            idx_s = self._of_skip_combo.findData(current_skip_to)
            if idx_s >= 0:
                self._of_skip_combo.setCurrentIndex(idx_s)

    def _update_thumbnail(self):
        has_image = False
        data = self._step.params.get("template_data") or ""
        if data.strip():
            pix = QPixmap()
            if pix.loadFromData(base64.b64decode(data)):
                self._thumb.setPixmap(
                    pix.scaled(
                        64,
                        64,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
                has_image = True
        if not has_image:
            path = self._step.params.get("template") or ""
            if path and Path(path).exists():
                pix = QPixmap(path)
                if not pix.isNull():
                    self._thumb.setPixmap(
                        pix.scaled(
                            64,
                            64,
                            Qt.AspectRatioMode.KeepAspectRatio,
                            Qt.TransformationMode.SmoothTransformation,
                        )
                    )
                    has_image = True
        if not has_image:
            self._thumb.clear()
        self._update_source_label(has_image)

    def _update_source_label(self, has_image: bool):
        if not has_image:
            self._source_label.clear()
            self._source_label.setVisible(False)
            return
        size = _fmt_capture_size(self._step.params.get("capture_size"))
        self._source_label.setVisible(True)
        if size:
            self._source_label.setText(T("step_form.template_source", size=size))
            self._source_label.setStyleSheet("color:#888; font-size:11px;")
            self._source_label.setToolTip(T("step_form.template_source_tip"))
        else:
            self._source_label.setText(T("step_form.template_source_missing"))
            self._source_label.setStyleSheet("color:#e67e22; font-size:11px;")
            self._source_label.setToolTip(T("step_form.template_source_missing_tip"))

    def _update_color_mask_status(self):
        self._color_mask_btn.setEnabled(self._match_color.isChecked())
        if not self._match_color.isChecked():
            self._color_mask_status.setText(T("step_form.color_mask_needs_color"))
            self._color_mask_status.setStyleSheet("color:#888;")
            return
        if self._color_tolerance.value() <= 0:
            self._color_mask_status.setText(T("step_form.color_mask_zero_tolerance"))
            self._color_mask_status.setStyleSheet("color:#e67e22;")
            return
        mask = self._color_mask
        if not isinstance(mask, dict) or not mask.get("colors"):
            self._color_mask_status.setText(T("step_form.color_mask_none"))
            self._color_mask_status.setStyleSheet("color:#888;")
            return
        mode = "keep" if mask.get("mode") == "keep" else "ignore"
        status_key = (
            "step_form.color_mask_status_keep"
            if mode == "keep"
            else "step_form.color_mask_status_ignore"
        )
        text = T(status_key, n=len(mask.get("colors") or []))
        pct = None
        b64 = self._step.params.get("template_data", "")
        if b64:
            try:
                mask_arr = _tmpl_mod.build_color_mask(_tmpl_mod.b64_to_img(b64), mask)
            except Exception:
                mask_arr = None
            if mask_arr is None:
                self._color_mask_status.setText(T("step_form.color_mask_invalid"))
                self._color_mask_status.setStyleSheet("color:#e67e22;")
                return
            pct = int(round(float(mask_arr.mean()) * 100))
            text += " · " + T("step_form.color_mask_check_pct", pct=pct)
        self._color_mask_status.setText(text)
        self._color_mask_status.setStyleSheet(
            "color:#4caf50;" if pct is None or pct >= 5 else "color:#e67e22;"
        )

    def _edit_color_mask(self):
        b64 = self._step.params.get("template_data", "")
        if not b64:
            self._color_mask_status.setText(T("step_form.color_mask_no_template"))
            self._color_mask_status.setStyleSheet("color:#e67e22;")
            return
        try:
            result = _template_color_mask_mod.color_mask_dialog(
                self, b64=b64, current=self._color_mask
            )
        except Exception:
            logging.exception("color_mask_dialog failed")
            return
        if result is None:
            return
        self._color_mask = result or None
        self._update_color_mask_status()

    def _clear_color_mask(self):
        self._color_mask = None
        self._step.params.pop("color_mask", None)
        self._update_color_mask_status()

    def _show_compare_result(self, text: str, style: str):
        self._img_compare_result.setText(text)
        self._img_compare_result.setStyleSheet(style)
        self._img_compare_result.setVisible(True)

    def _img_compare_match(self):
        title = self._window_title_cb() if self._window_title_cb else ""
        if not title:
            self._show_compare_result(
                T("img_compare.no_window"), "color: #e67e22; font-weight: bold;"
            )
            return
        tmpl_data = self._step.params.get("template_data", "")
        tmpl_path = self._step.params.get("template", "")
        if not tmpl_data.strip() and not tmpl_path.strip():
            self._show_compare_result(
                T("img_compare.no_template"), "color: #e67e22; font-weight: bold;"
            )
            return
        roi = self._step.params.get("roi", {})
        threshold = self._threshold.value()
        match_color = self._match_color.isChecked()
        color_tolerance = self._color_tolerance.value()
        color_mask = self._color_mask if match_color and color_tolerance > 0 else None
        mode = _get_interaction_mode()
        hwnd = get_window_hwnd(title) if title else None
        _mode_warn = ""
        if mode == "pynput":
            # 前景模式：先縮小主視窗→激活目標→再 mss 截圖，避免主視窗蓋住目標畫面；finally 確保復原
            win = self.window()
            _minimized = False
            if isinstance(win, QMainWindow):
                was_maxed = win.isMaximized()
                win.showMinimized()
                QApplication.processEvents()
                time.sleep(0.08)
                activate_window(title)
                time.sleep(0.12)
                _minimized = True
            try:
                img = capture_frame(mode, title, hwnd=hwnd)
            finally:
                if _minimized and isinstance(win, QMainWindow):
                    if was_maxed:
                        win.showMaximized()
                    else:
                        win.showNormal()
                    win.activateWindow()
        else:
            img = capture_frame(mode, title, hwnd=hwnd)
        if img is None:
            self._show_compare_result(
                T("img_compare.capture_failed"), "color: #e67e22; font-weight: bold;"
            )
            return
        # 後台模式截圖全黑 + 非系統管理員 → 併入靜默警告
        if mode != "pynput" and is_black_capture(img) and not is_admin():
            _black_warn = T("bg_capture.black_admin_warn")
            _mode_warn = f"{_mode_warn}\n{_black_warn}" if _mode_warn else _black_warn
        h, w = img.shape[:2]
        logging.debug(
            "img_compare: mode=%s %dx%d thresh=%.2f match_color=%s tol=%d",
            mode,
            w,
            h,
            threshold,
            match_color,
            color_tolerance,
        )
        wr = get_window_rect(title)
        client_rect = get_client_rect_for_image(title, w, h) if title else None
        if client_rect:
            cx, cy, client_w, client_h = client_rect
        else:
            chrome = get_window_client_offset(title) or (0, 0)
            cx, cy = chrome
            client_w = (wr["w"] - 2 * cx) if wr else w
            client_h = (wr["h"] - 2 * cy) if wr else h
        if roi and any(isinstance(v, float) for v in roi.values()):
            if roi.get("roi_coord") == "client":
                roi = {
                    "x": int(round(roi.get("x", 0) * client_w)) + cx,
                    "y": int(round(roi.get("y", 0) * client_h)) + cy,
                    "w": max(1, int(round(roi.get("w", 0) * client_w))),
                    "h": max(1, int(round(roi.get("h", 0) * client_h))),
                }
            else:
                roi = {
                    "x": int(round(roi.get("x", 0) * w))
                    if isinstance(roi.get("x"), float)
                    else int(roi.get("x", 0)),
                    "y": int(round(roi.get("y", 0) * h))
                    if isinstance(roi.get("y"), float)
                    else int(roi.get("y", 0)),
                    "w": max(1, int(round(roi.get("w", 0) * w)))
                    if isinstance(roi.get("w"), float)
                    else int(roi.get("w", 0)),
                    "h": max(1, int(round(roi.get("h", 0) * h)))
                    if isinstance(roi.get("h"), float)
                    else int(roi.get("h", 0)),
                }
        current_size = [client_w, client_h] if wr else None
        task_path = self._task_path_cb() if self._task_path_cb else ""
        capture_size = _rule_mod.get_effective_capture_size(self._step.params, task_path or "")
        results = _tmpl_mod.match_template(
            img,
            tmpl_path,
            roi,
            threshold,
            template_data=tmpl_data or None,
            capture_size=capture_size,
            current_size=current_size,
            match_color=match_color,
            color_tolerance=color_tolerance,
            color_mask=color_mask,
        )
        if results:
            best = results[0]
            pct = round(best.confidence * 100)
            logging.debug(
                "img_compare: hit conf=%.3f (%d%%)",
                best.confidence,
                pct,
            )
            self._show_compare_result(
                T("img_compare.hit", pct=pct) + (f"\n{_mode_warn}" if _mode_warn else ""),
                "color: #e67e22; font-weight: bold;"
                if _mode_warn
                else "color: #4caf50; font-weight: bold;",
            )
        else:
            fallback = _tmpl_mod.match_template(
                img,
                tmpl_path,
                roi,
                0.01,
                template_data=tmpl_data or None,
                capture_size=capture_size,
                current_size=current_size,
                match_color=match_color,
                color_tolerance=0 if color_mask else color_tolerance,
                color_mask=None,
            )
            top = max(m.confidence for m in fallback) if fallback else 0.0
            top_pct = round(top * 100)
            color_note = ""
            if color_mask and top >= threshold:
                color_note = "\n" + T("img_compare.color_mask_rejected", pct=top_pct)
            logging.debug("img_compare: miss top=%.3f", top)
            scales = _tmpl_mod.scale_candidates(capture_size, current_size, w)
            source_text = (
                f"{capture_size[0]}×{capture_size[1]}"
                if capture_size
                else T("img_compare.source_unknown")
            )
            current_text = f"{current_size[0]}×{current_size[1]}" if current_size else f"{w}×{h}"
            if scales:
                scale_text = (
                    ", ".join(f"{s:.2f}" for s in scales)
                    if capture_size
                    else f"{scales[0]:.2f}~{scales[-1]:.2f}"
                )
            else:
                scale_text = "-"
            hint = (
                T("img_compare.scale_hint")
                if capture_size and not any(abs(s - 1.0) < 1e-6 for s in scales)
                else ""
            )
            diag = T(
                "img_compare.scale_diag",
                source=source_text,
                current=current_text,
                scales=scale_text,
                hint=hint,
            )
            self._show_compare_result(
                T("img_compare.miss", top_pct=top_pct)
                + color_note
                + (f"\n{_mode_warn}" if _mode_warn else "")
                + f"\n{diag}",
                "color: #e67e22; font-weight: bold;"
                if _mode_warn
                else "color: #e53935; font-weight: bold;",
            )

    def _capture_template(self):
        if not self._capture_cb:
            return
        data = self._capture_cb()
        if isinstance(data, dict):
            self._step.params["template_data"] = data.get("b64", "")
            self._step.params["template_source"] = data.get("template_source", "")
            self._step.params.pop("template", None)
            if data.get("roi"):
                self._step.params["roi"] = data["roi"]
            if data.get("capture_size"):
                self._step.params["capture_size"] = data["capture_size"]
            else:
                self._step.params.pop("capture_size", None)
            self._tmpl_label.setText(T("format.embedded_image"))
            self._update_thumbnail()
            self._clear_color_mask()
            self._list.steps_changed.emit()
        elif data:
            self._step.params["template_data"] = data
            self._step.params.pop("template", None)
            self._step.params.pop("capture_size", None)
            self._tmpl_label.setText(T("format.embedded_image"))
            self._update_thumbnail()
            self._clear_color_mask()
            self._list.steps_changed.emit()

    def _trim_template(self):
        tmpl_data = self._step.params.get("template_data", "")
        if not tmpl_data.strip():
            self._show_compare_result(
                T("template_crop.no_template"), "color: #e67e22; font-weight: bold;"
            )
            return
        result = trim_template_dialog(self, tmpl_data)
        if result is None:
            return
        self._step.params["template_data"] = result
        self._step.params.pop("template", None)
        self._tmpl_label.setText(T("format.embedded_image"))
        self._update_thumbnail()
        self._clear_color_mask()
        self._list.steps_changed.emit()

    def _pick_existing_template(self):
        task_name = ""
        if self._task_path_cb:
            task_path = self._task_path_cb()
            if task_path:
                task_name = Path(task_path).stem
        result = pick_template_dialog(
            self,
            live_rules=self._rules_provider() if self._rules_provider else None,
            live_task_name=task_name,
            exclude=(self._exclude_rule_id, self._idx),
            return_item=True,
        )
        if not result or not isinstance(result, dict):
            return
        self._step.params["template_data"] = result.get("b64", "")
        self._step.params.pop("template", None)
        self._step.params.pop("template_source", None)
        if result.get("capture_size"):
            self._step.params["capture_size"] = result["capture_size"]
        else:
            self._step.params.pop("capture_size", None)
        self._tmpl_label.setText(T("format.embedded_image"))
        self._update_thumbnail()
        self._clear_color_mask()
        self._list.steps_changed.emit()

    def _pick_roi(self):
        if self._roi_cb:
            result = self._roi_cb()
            if result:
                self._step.params["roi"] = result
                z = all(result.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
                self._roi_label.setText(T("summary.whole_window") if z else _fmt_roi(result))
                self.save()
                self._list.steps_changed.emit()

    def _toggle_advanced(self):
        self._adv_expanded = not self._adv_expanded
        self._adv_container.setVisible(self._adv_expanded)
        self._adv_toggle_btn.setText(
            T("step_form.toggle_image_adv_expanded")
            if self._adv_expanded
            else T("step_form.toggle_image_adv_collapsed")
        )

    def _toggle_on_fail(self):
        self._on_fail_expanded = not self._on_fail_expanded
        self._on_fail_container.setVisible(self._on_fail_expanded)
        self._toggle_btn.setText(
            T("step_form.toggle_image_expanded")
            if self._on_fail_expanded
            else T("step_form.toggle_image_collapsed")
        )

    def _on_of_action_changed(self, idx=None):
        action = self._of_action.currentData()
        self._of_skip_row.setVisible(action == "skip")
        self._of_jump_row.setVisible(action == "jump")
        self._of_key_row.setVisible(action == "key")
        is_notify = action == "notify"
        _set_form_row_visible(self._of_form, self._of_notify_msg, is_notify)
        _set_form_row_visible(self._of_form, self._of_notify_groups, is_notify)

    def save(self):
        p = self._step.params
        p["threshold"] = self._threshold.value()
        p["match_color"] = self._match_color.isChecked()
        p["color_tolerance"] = self._color_tolerance.value()
        if isinstance(self._color_mask, dict) and self._color_mask.get("colors"):
            p["color_mask"] = self._color_mask
        else:
            p.pop("color_mask", None)
        p["after_delay_ms"] = self._after_delay.value()
        # Verify 已收斂至動作四類（ADR-0005），圖片比對不再處理 verify
        action = self._of_action.currentData()
        fail_duration = self._of_fail_duration.value()
        if action == "stop":
            if fail_duration > 0:
                p["on_fail"] = {"action": "stop", "fail_duration_sec": fail_duration}
            else:
                p["on_fail"] = "stop"
        elif action == "skip":
            p["on_fail"] = {
                "action": "skip",
                "skip_to": self._of_skip_combo.currentData() or 0,
                "fail_duration_sec": fail_duration,
            }
        elif action == "jump":
            p["on_fail"] = {
                "action": "jump",
                "rule_id": self._of_jump_combo.currentData() or "",
                "fail_duration_sec": fail_duration,
            }
        elif action == "key":
            p["on_fail"] = {
                "action": "key",
                "key": self._of_key.currentData() or self._of_key.currentText(),
                "fail_duration_sec": fail_duration,
            }
        elif action == "advance":
            p["on_fail"] = {
                "action": "advance",
                "fail_duration_sec": fail_duration,
            }
        elif action == "notify":
            selected_ids = self._of_notify_groups.selected_ids()
            p["on_fail"] = {
                "action": "notify",
                "message": self._of_notify_msg.text().strip(),
                "stop_groups": selected_ids,
                "fail_duration_sec": fail_duration,
            }
        if p.get("template"):
            self._tmpl_label.setText(Path(p["template"]).stem)
            self._update_thumbnail()


class _DetectStepForm(QWidget):
    def __init__(
        self,
        parent_list,
        step,
        idx,
        roi_cb,
        rules_provider=None,
        exclude_rule_id="",
        groups_provider=None,
        step_count=0,
    ):
        super().__init__(parent_list)
        self._step = step
        self._idx = idx
        self._step_count = step_count
        self._roi_cb = roi_cb
        self._rules_provider = rules_provider
        self._exclude_rule_id = exclude_rule_id
        self._groups_provider = groups_provider
        self._list = parent_list
        p = step.params
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        self._text = QLineEdit(p.get("text", ""))
        self._text.editingFinished.connect(self._validate_text)
        form.addRow(T("step_form.target_text"), self._text)

        self._advanced_container = QWidget()
        adv_form = QFormLayout(self._advanced_container)
        adv_form.setContentsMargins(0, 0, 0, 0)

        roi = p.get("roi", {})
        zero = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        self._roi_label = QLabel(T("summary.whole_window") if zero else _fmt_roi(roi))
        self._roi_btn = QPushButton(T("step_form.detect_roi"))
        self._roi_btn.setToolTip(T("tooltip.roi"))
        if roi_cb:
            self._roi_btn.clicked.connect(self._pick_roi)
        # UX-C1：偵測區域是基本設定（影響速度與準確度），放在基本區而非進階區。
        form.addRow(T("step_form.detect_region"), self._roi_label)
        form.addRow("", self._roi_btn)

        self._match_mode = _NoWheelCombo()
        self._match_mode.addItem(T("combo.contains"), "contains")
        self._match_mode.addItem(T("combo.exact"), "exact")
        self._match_mode.addItem(T("combo.fuzzy"), "fuzzy")
        self._match_mode.addItem(T("combo.regex"), "regex")
        _tt = [
            T("combo.exact.tooltip"),
            T("combo.contains.tooltip"),
            T("combo.fuzzy.tooltip"),
            T("combo.regex.tooltip"),
        ]
        for i in range(self._match_mode.count()):
            self._match_mode.setItemData(i, _tt[i], Qt.ItemDataRole.ToolTipRole)
        # 未知比對模式保留原值，不得靜默換成第一項（D-3）
        _select_combo_keep_unknown(self._match_mode, p.get("match_mode", "fuzzy"))
        self._match_mode.currentIndexChanged.connect(self._on_match_mode_changed)
        adv_form.addRow(T("step_form.compare_mode"), self._match_mode)

        self._fuzzy_th = _NoWheelDoubleSpin()
        self._fuzzy_th.setRange(0.0, 100.0)
        self._fuzzy_th.setDecimals(1)
        self._fuzzy_th.setSingleStep(5.0)
        self._fuzzy_th.setSuffix("%")
        # UX-C3：百分比顯示。內部儲存仍為 float 0–1（存檔格式不變）；
        # 1 位小數百分比與 3 位小數 float 一一對應（0.833 ↔ 83.3%）。
        # 未編輯時由 _RawValue 保存原始值，開啟後直接儲存不改變數值。
        _raw_fuzzy_th = p.get("fuzzy_threshold", 0.8)
        _shown_pct = round(_num_to_finite_float(_raw_fuzzy_th, 0.8) * 100, 1)
        self._fuzzy_th.setValue(_shown_pct)
        self._fuzzy_th_raw = _RawValue(self._fuzzy_th, _raw_fuzzy_th)
        self._fuzzy_th.setToolTip(T("settings.default_fuzzy_threshold.tooltip"))
        if (
            _num_is_finite(_raw_fuzzy_th)
            and abs(self._fuzzy_th.value() / 100 - float(_raw_fuzzy_th)) > 1e-9
        ):
            # 原始值無法以 0.1% 精度表示（超過 3 位小數）→ 提示未編輯時保留原值
            note = T("step_form.value_kept", value=_raw_fuzzy_th)
            old_tip = self._fuzzy_th.toolTip()
            self._fuzzy_th.setToolTip(f"{old_tip}\n{note}" if old_tip else note)
        self._fuzzy_th.setVisible(self._match_mode.currentData() == "fuzzy")
        adv_form.addRow(T("step_form.accuracy"), self._fuzzy_th)

        self._after_delay = _NoWheelSpin()
        self._after_delay.setRange(0, 60000)
        self._after_delay.setSingleStep(100)
        self._after_delay.setSuffix(" ms")
        # 超出 GUI 上限但 Core 合法的既有值（after_delay_ms=120000）：未編輯時保留原值
        _raw_after_delay = p.get("after_delay_ms", 0)
        self._after_delay_raw = _bind_raw_value(
            self._after_delay, _raw_after_delay, _num_to_int(_raw_after_delay, 0)
        )
        self._after_delay.setToolTip(T("tooltip.detect_after_delay"))
        adv_form.addRow(T("step_form.detect_after_delay_label"), self._after_delay)

        # ── template helper toolbar ──
        self._template_helper = QWidget()
        th_layout = QHBoxLayout(self._template_helper)
        th_layout.setContentsMargins(0, 2, 0, 2)
        th_layout.setSpacing(4)
        th_layout.addWidget(QLabel(T("template_helper.insert")))
        for label, token in [
            ("template_helper.digit", r"\d+"),
            ("template_helper.letter", r"[A-Za-z]+"),
            ("template_helper.any", r".+"),
            ("template_helper.space", r"\s+"),
        ]:
            btn = QPushButton(T(label))
            btn.setFixedHeight(22)
            btn.clicked.connect(lambda checked, t=token: self._insert_template_token(t))
            th_layout.addWidget(btn)
        th_layout.addStretch()
        self._template_helper.setVisible(self._match_mode.currentData() == "regex")
        form.addRow("", self._template_helper)

        # ── on_fail collapsible section (in advanced) ──
        self._on_fail_expanded = False
        self._toggle_btn = QPushButton(T("step_form.toggle_detect_collapsed"))
        self._toggle_btn.setFlat(True)
        self._toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_btn.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._toggle_btn.clicked.connect(self._toggle_on_fail)
        adv_form.addRow(self._toggle_btn)

        self._on_fail_container = QWidget()
        self._on_fail_container.setVisible(False)
        of_form = QFormLayout(self._on_fail_container)
        of_form.setContentsMargins(0, 0, 0, 0)
        self._of_form = of_form

        self._of_action = _NoWheelCombo()

        form.addRow(self._advanced_container)

        # C4: canonical order stop/advance/skip/jump/key/notify (same as
        # match_image/compare); detect gains the missing skip entry.
        self._of_action.addItem(T("step_form.of_skip_once"), "stop")
        self._of_action.addItem(T("step_form.of_skip_rule"), "advance")
        self._of_action.addItem(T("step_form.of_jump_step"), "skip")
        self._of_action.addItem(T("step_form.of_jump_rule"), "jump")
        self._of_action.addItem(T("step_form.of_key_continue"), "key")
        self._of_action.addItem(T("step_form.of_notify_stop"), "notify")
        self._of_action.setItemData(0, T("step_form.of_skip_once_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(1, T("step_form.of_skip_rule_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(2, T("step_form.of_jump_step_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(3, T("step_form.of_jump_rule_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(
            4, T("step_form.of_key_continue_tip"), Qt.ItemDataRole.ToolTipRole
        )
        self._of_action.setItemData(
            5, T("step_form.of_notify_stop_tip"), Qt.ItemDataRole.ToolTipRole
        )
        raw = p.get("on_fail", "stop")
        default_notify_msg = ""
        default_notify_groups: list[str] = []
        if isinstance(raw, dict):
            act = raw.get("action", "stop")
            if raw.get("action") == "notify":
                default_notify_msg = raw.get("message", "")
                default_notify_groups = raw.get("stop_groups", [])
        else:
            act = raw
        # 智能預設：未存過 stop_groups 時，先勾選本規則所在的群組
        if not default_notify_groups:
            own = _rule_own_group_id(self._exclude_rule_id, self._groups_provider)
            if own:
                default_notify_groups = [own]
        idx_of = self._of_action.findData(act)
        if idx_of >= 0:
            self._of_action.setCurrentIndex(idx_of)
        self._of_action.currentIndexChanged.connect(self._on_of_action_changed)
        of_form.addRow(T("step_form.action"), self._of_action)

        self._of_fail_duration = _NoWheelDoubleSpin()
        self._of_fail_duration.setRange(0.0, 30.0)
        self._of_fail_duration.setSingleStep(0.5)
        self._of_fail_duration.setSuffix(T("step_form.of_skip_suffix"))
        self._of_fail_duration.setDecimals(1)
        default_duration = raw.get("fail_duration_sec", 0.0) if isinstance(raw, dict) else 0.0
        try:
            default_duration = float(default_duration)
        except (TypeError, ValueError):
            default_duration = 0.0
        self._of_fail_duration.setValue(default_duration)
        of_form.addRow(T("step_form.fail_duration"), self._of_fail_duration)

        # skip row (jump to step, forward-only) — same as match_image
        self._of_skip_row = QWidget()
        sf = QHBoxLayout(self._of_skip_row)
        sf.setContentsMargins(0, 0, 0, 0)
        self._of_skip_combo = _NoWheelCombo()
        self._populate_skip_combo(raw.get("skip_to", -1) if isinstance(raw, dict) else -1)
        sf.addWidget(QLabel(T("step_form.skip_to")))
        sf.addWidget(self._of_skip_combo)
        sf.addStretch()
        of_form.addRow("", self._of_skip_row)

        # jump row (jump to rule)
        self._of_jump_row = QWidget()
        jf = QHBoxLayout(self._of_jump_row)
        jf.setContentsMargins(0, 0, 0, 0)
        self._of_jump_combo = _NoWheelCombo()
        _populate_rule_combo(
            self._of_jump_combo,
            self._rules_provider() if self._rules_provider else [],
            self._groups_provider() if self._groups_provider else [],
            self._exclude_rule_id,
        )
        if isinstance(raw, dict) and raw.get("action") == "jump":
            target_id = raw.get("rule_id", "")
            j_idx = self._of_jump_combo.findData(target_id)
            if j_idx < 0 and target_id:
                self._of_jump_combo.addItem(T("step_form.unknown_rule", id=target_id), target_id)
                j_idx = self._of_jump_combo.count() - 1
            self._of_jump_combo.setCurrentIndex(max(j_idx, 0))
        jf.addWidget(QLabel(T("step_form.skip_to")))
        jf.addWidget(self._of_jump_combo)
        jf.addStretch()
        of_form.addRow("", self._of_jump_row)

        # key row
        self._of_key = _make_key_combo()
        if isinstance(raw, dict) and raw.get("action") == "key":
            kv = raw.get("key", "")
            k_idx = self._of_key.findData(kv)
            if k_idx >= 0:
                self._of_key.setCurrentIndex(k_idx)
        self._of_key_row = QWidget()
        kf = QHBoxLayout(self._of_key_row)
        kf.setContentsMargins(0, 0, 0, 0)
        kf.addWidget(QLabel(T("step_form.press_key")))
        kf.addWidget(self._of_key)
        kf.addWidget(QLabel(T("step_form.then_continue")))
        kf.addStretch()
        of_form.addRow("", self._of_key_row)

        # notify widgets
        self._of_notify_msg = QLineEdit()
        self._of_notify_msg.setPlaceholderText(
            _default_notify_preview(
                self._exclude_rule_id,
                self._rules_provider,
                self._groups_provider,
                default_notify_groups,
            )
        )
        of_form.addRow(T("step_form.notify_message"), self._of_notify_msg)
        self._of_notify_msg.setText(default_notify_msg)
        self._of_notify_groups = _StopGroupsPicker(
            groups_provider=self._groups_provider,
            selected=default_notify_groups,
        )
        of_form.addRow(T("step_form.stop_groups"), self._of_notify_groups)

        form.addRow(self._on_fail_container)
        self._on_of_action_changed()

    def _on_match_mode_changed(self, idx):
        mode = self._match_mode.itemData(idx)
        self._fuzzy_th.setVisible(mode == "fuzzy")
        self._template_helper.setVisible(mode == "regex")

    def _insert_template_token(self, token: str):
        self._text.setFocus()
        self._text.insert(token)

    def _validate_text(self):
        if not self._text.text().strip():
            self._text.setStyleSheet("border: 1px solid #E74C3C;")
            self._text.setToolTip(T("tooltip.target_text_empty"))
        else:
            self._text.setStyleSheet("")
            self._text.setToolTip("")

    def _toggle_on_fail(self):
        self._on_fail_expanded = not self._on_fail_expanded
        self._on_fail_container.setVisible(self._on_fail_expanded)
        self._toggle_btn.setText(
            T("step_form.toggle_detect_expanded")
            if self._on_fail_expanded
            else T("step_form.toggle_detect_collapsed")
        )

    def _populate_skip_combo(self, current_skip_to):
        self._of_skip_combo.clear()
        self._of_skip_combo.addItem(T("step_form.this_rule_end"), self._step_count)
        start = self._idx + 2  # 1-based, after current
        for i in range(start, self._step_count + 1):
            self._of_skip_combo.addItem(T("step_form.step_n", i=i), i - 1)
        if current_skip_to >= 0:
            idx_s = self._of_skip_combo.findData(current_skip_to)
            if idx_s >= 0:
                self._of_skip_combo.setCurrentIndex(idx_s)

    def _on_of_action_changed(self, idx=None):
        action = self._of_action.currentData()
        self._of_skip_row.setVisible(action == "skip")
        self._of_jump_row.setVisible(action == "jump")
        self._of_key_row.setVisible(action == "key")
        is_notify = action == "notify"
        _set_form_row_visible(self._of_form, self._of_notify_msg, is_notify)
        _set_form_row_visible(self._of_form, self._of_notify_groups, is_notify)

    def _pick_roi(self):
        if self._roi_cb:
            result = self._roi_cb()
            if result:
                self._step.params["roi"] = result
                z = all(result.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
                self._roi_label.setText(T("summary.whole_window") if z else _fmt_roi(result))
                self.save()
                self._list.steps_changed.emit()

    def save(self):
        self._step.params["text"] = self._text.text().strip()
        self._step.params["match_mode"] = self._match_mode.currentData()
        # UX-C3：使用者改過百分比才換算（round 到 3 位小數，與舊 float 精度一致）；
        # 未編輯保存原始值（_RawValue.value() 回傳原始 float），開啟後儲存不改變數值。
        _th = self._fuzzy_th_raw.value()
        self._step.params["fuzzy_threshold"] = (
            round(_th / 100, 3) if self._fuzzy_th_raw.dirty else _th
        )
        self._step.params["after_delay_ms"] = self._after_delay_raw.value()
        action = self._of_action.currentData()
        fail_duration = self._of_fail_duration.value()
        if action == "stop":
            if fail_duration > 0:
                self._step.params["on_fail"] = {
                    "action": "stop",
                    "fail_duration_sec": fail_duration,
                }
            else:
                self._step.params["on_fail"] = "stop"
        elif action == "skip":
            self._step.params["on_fail"] = {
                "action": "skip",
                "skip_to": self._of_skip_combo.currentData() or 0,
                "fail_duration_sec": fail_duration,
            }
        elif action == "jump":
            self._step.params["on_fail"] = {
                "action": "jump",
                "rule_id": self._of_jump_combo.currentData() or "",
                "fail_duration_sec": fail_duration,
            }
        elif action == "key":
            self._step.params["on_fail"] = {
                "action": "key",
                "key": self._of_key.currentData() or self._of_key.currentText(),
                "fail_duration_sec": fail_duration,
            }
        elif action == "notify":
            selected_ids = self._of_notify_groups.selected_ids()
            self._step.params["on_fail"] = {
                "action": "notify",
                "message": self._of_notify_msg.text().strip(),
                "stop_groups": selected_ids,
                "fail_duration_sec": fail_duration,
            }
        elif action == "advance":
            self._step.params["on_fail"] = {
                "action": "advance",
                "fail_duration_sec": fail_duration,
            }


class _VerifyPickImageLabel(QLabel):
    """Clickable image label for verify pick dialog (reuses diagnostic visual)."""

    clicked = pyqtSignal(int, int)
    resized = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setScaledContents(False)
        self.setStyleSheet("background-color: #1e1e1e; color: #888; font-size: 14px;")
        self.setMinimumSize(560, 420)

    def mousePressEvent(self, event):
        self.clicked.emit(int(event.position().x()), int(event.position().y()))
        super().mousePressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.resized.emit()


class _VerifyTextPickDialog(QDialog):
    """Visual OCR picker for verify text — reuses diagnostic screenshot visuals."""

    def __init__(self, parent, raw_img, ocr_results):
        super().__init__(parent)
        self._raw = raw_img
        self._results = list(ocr_results or [])
        self._selected_idx = -1
        self._selected_text = ""
        self.setWindowTitle(T("verify.pick_text.title"))
        self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowMaximizeButtonHint)
        # screen-relative size (never smaller than the old 820x560 floor):
        # the annotated pixmap is full-res, so a bigger window is sharper free.
        _ag = None
        try:
            _scr = QApplication.primaryScreen()
            _ag = _scr.availableGeometry() if _scr is not None else None
        except Exception:
            _ag = None
        if _ag is not None:
            _w = max(820, int(_ag.width() * 0.8))
            _h = max(560, int(_ag.height() * 0.85))
        else:
            _w, _h = 820, 560
        self.resize(_w, _h)
        layout = QVBoxLayout(self)
        splitter = QSplitter(Qt.Orientation.Horizontal)

        self._image_label = _VerifyPickImageLabel()
        self._image_label.clicked.connect(self._on_image_clicked)
        # label (not dialog) is what actually grows via the splitter — re-render on it
        self._image_label.resized.connect(self._update_image_display)
        splitter.addWidget(self._image_label)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.setSpacing(6)

        self._table = QTableWidget()
        self._table.setColumnCount(3)
        self._table.setHorizontalHeaderLabels(
            [T("ocr_debug.col_index"), T("ocr_debug.col_text"), T("ocr_debug.col_confidence")]
        )
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(0, 40)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(2, 70)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._populate_table()
        self._table.itemSelectionChanged.connect(self._on_table_selection)
        self._table.doubleClicked.connect(lambda _: self._accept_selected())
        rl.addWidget(self._table, 1)

        self._detail = QLabel(T("ocr_debug.selected_none"))
        self._detail.setWordWrap(True)
        self._detail.setMinimumHeight(70)
        self._detail.setStyleSheet(
            "QLabel { background: #101215; color: #d8d8d8; border: 1px solid #2a2d33; border-radius: 8px; padding: 6px; }"
        )
        rl.addWidget(self._detail)

        splitter.addWidget(right)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setSizes([int(_w * 0.6), int(_w * 0.4)])
        layout.addWidget(splitter, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self._ok_btn = QPushButton(T("ui.confirm"))
        self._ok_btn.setEnabled(False)
        self._ok_btn.clicked.connect(self._accept_selected)
        cancel_btn = QPushButton(T("ui.cancel"))
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(self._ok_btn)
        btn_row.addWidget(cancel_btn)
        layout.addLayout(btn_row)

        self._annotated: QPixmap | None = None
        self._rebuild_annotated()
        self._update_image_display()

    def selected_text(self) -> str:
        return self._selected_text

    def _populate_table(self):
        self._table.blockSignals(True)
        self._table.setRowCount(len(self._results))
        for i, r in enumerate(self._results):
            self._table.setItem(i, 0, QTableWidgetItem(str(i + 1)))
            self._table.setItem(i, 1, QTableWidgetItem(r.text))
            pct = QTableWidgetItem(f"{int(r.confidence * 100)}%")
            pct.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if r.confidence >= 0.8:
                pct.setBackground(QColor(220, 255, 220))
            elif r.confidence >= 0.5:
                pct.setBackground(QColor(255, 250, 200))
            else:
                pct.setBackground(QColor(255, 220, 220))
            pct.setForeground(QColor(30, 30, 30))
            self._table.setItem(i, 2, pct)
        self._table.blockSignals(False)

    def _on_table_selection(self):
        rows = self._table.selectedIndexes()
        if rows:
            self._selected_idx = rows[0].row()
            r = self._results[self._selected_idx]
            self._selected_text = r.text
            self._ok_btn.setEnabled(True)
            self._detail.setText(
                T(
                    "ocr_debug.detail_text",
                    n=self._selected_idx + 1,
                    text=r.text,
                    x=r.x,
                    y=r.y,
                    w=r.w,
                    h=r.h,
                    conf=int(r.confidence * 100),
                )
            )
        else:
            self._selected_idx = -1
            self._selected_text = ""
            self._ok_btn.setEnabled(False)
            self._detail.setText(T("ocr_debug.selected_none"))
        self._rebuild_annotated()
        self._update_image_display()

    def _on_image_clicked(self, lx: int, ly: int):
        if self._raw is None or not self._results:
            return
        h, w = self._raw.shape[:2]
        pix = self._image_label.pixmap()
        if pix is None or pix.isNull():
            return
        sw, sh = pix.width(), pix.height()
        ox = max(0, (self._image_label.width() - sw) // 2)
        oy = max(0, (self._image_label.height() - sh) // 2)
        ix, iy = lx - ox, ly - oy
        if ix < 0 or iy < 0 or ix >= sw or iy >= sh:
            return
        rx = int(ix / sw * w)
        ry = int(iy / sh * h)
        for idx, r in enumerate(self._results):
            if r.x <= rx <= r.x + r.w and r.y <= ry <= r.y + r.h:
                self._table.selectRow(idx)
                return

    def _accept_selected(self):
        if self._selected_idx < 0 or self._selected_idx >= len(self._results):
            return
        self.accept()

    def _rebuild_annotated(self):
        try:
            if self._raw is None:
                self._annotated = None
                return
            h, w = self._raw.shape[:2]
            if h < 1 or w < 1:
                self._annotated = None
                return
            import numpy as np  # noqa: F401

            img = np.ascontiguousarray(self._raw)
            qimg = QImage(img.tobytes(), w, h, 3 * w, QImage.Format.Format_RGB888)
            pix = QPixmap.fromImage(qimg)
            if pix.isNull():
                self._annotated = None
                return
            painter = QPainter(pix)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            font = QFont("Consolas", 9)
            painter.setFont(font)
            fm = painter.fontMetrics()
            th = fm.height()
            for i, r in enumerate(self._results):
                if i == self._selected_idx:
                    painter.setPen(QPen(QColor(255, 220, 0), 4))
                elif r.confidence >= 0.5:
                    painter.setPen(QPen(QColor(0, 220, 255), 2))
                else:
                    painter.setPen(QPen(QColor(255, 80, 80), 2))
                painter.drawRect(r.x, r.y, r.w, r.h)
                label = f"{i + 1} {r.text} {int(r.confidence * 100)}%"
                tw = fm.horizontalAdvance(label)
                lx, ly = r.x, r.y - 4
                bg_y = ly - th - 2
                if bg_y < 0:
                    ly = r.y + th + 4
                    bg_y = r.y
                painter.fillRect(lx - 2, bg_y - 2, tw + 8, th + 6, QColor(0, 0, 0, 180))
                painter.setPen(
                    QColor(255, 255, 255) if r.confidence >= 0.5 else QColor(255, 180, 180)
                )
                painter.drawText(lx + 2, ly, label)
            painter.end()
            self._annotated = pix
        except Exception:
            logging.exception("verify pick rebuild annotated failed")
            self._annotated = None

    def _update_image_display(self):
        if getattr(self, "_annotated", None) is None:
            if hasattr(self, "_image_label"):
                self._image_label.setText(T("ocr_debug.no_preview"))
            return
        target = self._image_label.contentsRect().size()
        if target.width() < 10 or target.height() < 10:
            target = self._image_label.size()
        # skip redundant re-renders (label resize storms while dragging dialog):
        # compare KeepAspectRatio math instead of scaling twice.
        cur = self._image_label.pixmap()
        aw, ah = self._annotated.width(), self._annotated.height()
        tw, th = target.width(), target.height()
        if cur is not None and not cur.isNull() and min(aw, ah, tw, th) > 0:
            s = min(tw / aw, th / ah)
            if abs(cur.width() - aw * s) < 2 and abs(cur.height() - ah * s) < 2:
                return
        scaled = self._annotated.scaled(
            target, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        )
        self._image_label.setPixmap(scaled)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_image_display()


class _VerifyWidget(QWidget):
    """Minimal verify editor for action steps — JSON-only backend, folded by default."""

    def __init__(
        self,
        parent_list,
        step,
        roi_cb=None,
        capture_cb=None,
        window_title_cb=None,
        groups_provider=None,
        rules_provider=None,
        task_path_cb=None,
        exclude_rule_id="",
        step_idx=-1,
        step_count=0,
    ):
        super().__init__()
        self._list = parent_list
        self._step = step
        self._step_idx = step_idx
        self._step_count = step_count
        self._roi_cb = roi_cb
        self._capture_cb = capture_cb
        self._window_title_cb = window_title_cb
        self._groups_provider = groups_provider
        self._rules_provider = rules_provider
        self._task_path_cb = task_path_cb
        self._exclude_rule_id = exclude_rule_id
        p = step.params
        v = p.get("verify") if isinstance(p.get("verify"), dict) else {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 8, 0, 0)
        outer.setSpacing(4)
        self._enable = QCheckBox(T("verify.enable", default="動作後驗證（進階）"))
        self._enable.setChecked(isinstance(p.get("verify"), dict))
        self._enable.setEnabled(True)
        self._enable.setToolTip(
            T("verify.enable.tooltip", default="點擊後等待畫面切到預期狀態才算成功，否則走逾時處理")
        )
        # UX 2B-08：驗證設定區塊預設收合（即使已有 verify 設定值）；
        # 欄位照常建立並載入，收合只影響呈現。勾選啟用時自動展開。
        self._verify_expanded = False
        _verify_header = QWidget()
        _verify_header_layout = QHBoxLayout(_verify_header)
        _verify_header_layout.setContentsMargins(0, 0, 0, 0)
        _verify_header_layout.setSpacing(4)
        _verify_header_layout.addWidget(self._enable)
        self._verify_toggle_btn = QPushButton(T("verify.settings_collapsed", default="▶ 驗證設定"))
        self._verify_toggle_btn.setFlat(True)
        self._verify_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._verify_toggle_btn.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._verify_toggle_btn.clicked.connect(self._toggle_verify)
        _verify_header_layout.addWidget(self._verify_toggle_btn)
        _verify_header_layout.addStretch()
        outer.addWidget(_verify_header)
        self._container = QWidget()
        self._container.setVisible(False)
        self._enable.toggled.connect(self._on_enable_toggled)
        self._enable.toggled.connect(self._on_verify_toggled)
        outer.addWidget(self._container)
        self._update_verify_visible()
        form = QFormLayout(self._container)
        self._vf_form = form
        form.setContentsMargins(0, 6, 0, 0)
        # type
        self._type = _NoWheelCombo()
        self._type.addItem(T("verify.type_detect", default="文字"), "detect")
        self._type.addItem(T("verify.type_image", default="圖片"), "match_image")
        cur_type = v.get("type", "detect") if isinstance(v, dict) else "detect"
        idx_t = self._type.findData(cur_type)
        if idx_t >= 0:
            self._type.setCurrentIndex(idx_t)
        form.addRow(T("verify.type", default="驗證方式"), self._type)
        # detect text
        self._text = QLineEdit()
        self._text.setPlaceholderText(T("verify.text.placeholder", default="例如：戰鬥"))
        self._text.setText(v.get("text", "") if isinstance(v, dict) else "")
        self._pick_text_btn = QPushButton(T("verify.pick_text", default="◎ 選字"))
        self._pick_text_btn.setToolTip(
            T(
                "verify.pick_text.tooltip",
                default="截圖並以 OCR 視覺選取文字（同診斷頁面），點圖或點表選字，選完即填入",
            )
        )
        self._pick_text_btn.setFixedWidth(72)
        self._pick_text_btn.setStyleSheet(
            "QPushButton { border: 1px solid #4a90d9; border-radius: 4px; padding: 2px 6px; }"
        )
        self._pick_text_btn.clicked.connect(self._pick_verify_text)
        self._text_row = QWidget()
        th = QHBoxLayout(self._text_row)
        th.setContentsMargins(0, 0, 0, 0)
        th.addWidget(self._text, 1)
        th.addWidget(self._pick_text_btn)
        form.addRow(T("verify.text", default="目標文字"), self._text_row)
        # text_hint moved to tooltip to reduce clutter
        self._text.setToolTip(T("verify.text_hint", default="多個文字用逗號分隔，任一出現即成功"))
        self._pick_text_btn.setToolTip(
            T("verify.text_hint", default="多個文字用逗號分隔，任一出現即成功")
            + "\n"
            + T(
                "verify.pick_text.tooltip",
                default="截圖並以 OCR 視覺選取文字（同診斷頁面），點圖或點表選字，選完即填入",
            )
        )
        # template for match_image
        self._thumb = QLabel()
        self._thumb.setFixedSize(48, 48)
        self._thumb.setStyleSheet("border:1px solid #888; border-radius:4px; background:#2a2a2a;")
        self._thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._tmpl_label = QLabel(T("verify.no_template", default="(未設定)"))
        self._cap_btn = QPushButton(T("verify.capture", default="截取"))
        self._cap_btn.clicked.connect(self._capture_verify_template)
        self._pick_btn = QPushButton(T("verify.pick", default="選擇現有"))
        self._pick_btn.clicked.connect(self._pick_verify_template)
        tmpl_row = QWidget()
        tl = QHBoxLayout(tmpl_row)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(self._thumb)
        tl.addWidget(self._tmpl_label, 1)
        tl.addWidget(self._cap_btn)
        tl.addWidget(self._pick_btn)
        self._tmpl_row = tmpl_row
        form.addRow(T("verify.template", default="圖片"), self._tmpl_row)
        # C2: live empty-input hint — draft is kept on save (normalize drops it
        # on load), so an empty verify must be visible instead of silently lost.
        self._err_hint = QLabel()
        self._err_hint.setWordWrap(True)
        self._err_hint.setStyleSheet("color:#c0392b; font-size:11px;")
        self._err_hint.setVisible(False)
        form.addRow("", self._err_hint)
        self._threshold = _NoWheelDoubleSpin()
        self._threshold.setRange(0.01, 1.0)
        self._threshold.setDecimals(2)
        self._threshold.setSingleStep(0.05)
        self._threshold.setValue(v.get("threshold", 0.8) if isinstance(v, dict) else 0.8)
        # roi — independent from parent detect ROI (Q2+Q6: independent badge + client scaling hint)
        self._roi_label = QLabel()
        self._roi_badge = QLabel(T("verify.roi_independent", default="獨立"))
        self._roi_badge.setStyleSheet(
            "background:#22395a; color:#6ea8ff; border:1px solid #3a5a8a; border-radius:3px; padding:1px 4px; font-size:10px;"
        )
        self._roi_badge.setToolTip(T("verify.roi_hint"))
        self._roi_btn = QPushButton(T("verify.roi", default="框選區域"))
        if roi_cb:
            self._roi_btn.clicked.connect(self._pick_roi)
        roi_row = QWidget()
        rl = QHBoxLayout(roi_row)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(self._roi_label)
        rl.addWidget(self._roi_badge)
        rl.addWidget(self._roi_btn)
        rl.addStretch()
        form.addRow(T("verify.roi_label", default="驗證區域"), roi_row)
        self._update_roi_label()
        # roi_hint moved to tooltip (badge already has it, add to button)
        self._roi_btn.setToolTip(T("verify.roi_hint"))
        # preset — ordinary user sees short/medium/long (2s/5s/10s)
        self._preset = _NoWheelCombo()
        self._preset.addItem(T("verify.preset_short", default="短 (2秒)"), "short")
        self._preset.addItem(T("verify.preset_medium", default="中 (5秒)"), "medium")
        self._preset.addItem(T("verify.preset_long", default="長 (10秒)"), "long")
        _pv = v.get("preset", "") if isinstance(v, dict) else ""
        if _pv not in ("short", "medium", "long"):
            _tm = (
                int(v.get("timeout_ms", 5000))
                if isinstance(v, dict) and isinstance(v.get("timeout_ms"), (int, float))
                else 5000
            )
            if _tm <= 2500:
                _pv = "short"
            elif _tm >= 8000:
                _pv = "long"
            else:
                _pv = "medium"
        idx_p = self._preset.findData(_pv)
        if idx_p >= 0:
            self._preset.setCurrentIndex(idx_p)
        # C1: remember applied preset so _on_preset_changed can tell a hand-tuned
        # timeout/poll apart from a preset default (don't clobber user values).
        self._last_preset = _pv
        self._preset.setToolTip(
            T(
                "verify.preset.tooltip",
                default="短/中/長已自動匹配輪詢頻率（100/300/500ms），進階可手調逾時與輪詢",
            )
        )
        self._preset.currentIndexChanged.connect(self._on_preset_changed)
        form.addRow(T("verify.preset", default="等待時長"), self._preset)
        # retries hint — visible current status (fixes hidden default retry)
        self._retries_hint = QLabel()
        self._retries_hint.setWordWrap(True)
        self._retries_hint.setStyleSheet("color:#888; font-size:11px;")
        form.addRow("", self._retries_hint)
        # loop-group long-verify hint — config-time soft guardrail for novices (Q1),
        # same rule as MainLoop.should_warn_loop_verify, shown before pressing start.
        self._loop_hint = QLabel()
        self._loop_hint.setWordWrap(True)
        self._loop_hint.setStyleSheet("color:#b78a3a; font-size:11px;")
        form.addRow("", self._loop_hint)
        # visual grouping separator — between strategy and condition
        _sep1 = QFrame()
        _sep1.setFrameShape(QFrame.Shape.HLine)
        _sep1.setStyleSheet("color:#2a2d33;")
        _sep1.setFixedHeight(1)
        form.addRow(_sep1)
        # expect present/absent — ordinary visible
        self._expect = _NoWheelCombo()
        self._expect.addItem(T("verify.expect_present", default="出現才算成功"), "present")
        self._expect.addItem(T("verify.expect_absent", default="消失才算成功"), "absent")
        _ev = v.get("expect", "present") if isinstance(v, dict) else "present"
        if _ev not in ("present", "absent"):
            _ev = "present"
        idx_e = self._expect.findData(_ev)
        if idx_e >= 0:
            self._expect.setCurrentIndex(idx_e)
        form.addRow(T("verify.expect", default="成功條件"), self._expect)
        # timeout kept for compat but moved to advanced; ordinary user uses preset
        self._timeout = _NoWheelSpin()
        self._timeout.setRange(0, 30000)
        self._timeout.setSingleStep(100)
        self._timeout.setSuffix(" ms")
        self._timeout.setValue(v.get("timeout_ms", 5000) if isinstance(v, dict) else 5000)
        self._timeout.setToolTip(T("verify.timeout_hint"))
        # advanced: poll / delay / threshold (default collapsed, not for ordinary user)
        self._vf_adv_expanded = False
        self._vf_adv_btn = QPushButton(T("verify.advanced", default="進階設定 ▶"))
        self._vf_adv_btn.setFlat(True)
        self._vf_adv_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._vf_adv_btn.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._vf_adv_btn.setToolTip(T("verify.advanced_hint"))
        self._vf_adv_btn.clicked.connect(self._toggle_vf_adv)
        form.addRow(self._vf_adv_btn)
        self._vf_adv_container = QWidget()
        self._vf_adv_container.setVisible(False)
        adv_form = QFormLayout(self._vf_adv_container)
        self._vf_adv_form = adv_form
        adv_form.setContentsMargins(0, 0, 0, 0)
        adv_form.addRow(T("verify.timeout", default="逾時"), self._timeout)
        self._poll = _NoWheelSpin()
        self._poll.setRange(50, 2000)
        self._poll.setSingleStep(50)
        self._poll.setSuffix(" ms")
        self._poll.setValue(v.get("poll_interval_ms", 300) if isinstance(v, dict) else 300)
        adv_form.addRow(T("verify.poll", default="輪詢"), self._poll)
        self._delay = _NoWheelSpin()
        self._delay.setRange(0, 5000)
        self._delay.setSingleStep(100)
        self._delay.setSuffix(" ms")
        self._delay.setValue(v.get("delay_before_ms", 0) if isinstance(v, dict) else 0)
        adv_form.addRow(T("verify.delay", default="驗證前等待"), self._delay)
        self._retries = _NoWheelSpin()
        self._retries.setRange(0, 3)
        self._retries.setValue(
            int(v.get("retries", 1))
            if isinstance(v, dict) and isinstance(v.get("retries"), (int, float))
            else 1
        )
        self._retries.setToolTip(T("verify.retries.tooltip", default="逾時後重試次數，0=不重試"))
        adv_form.addRow(T("verify.retries", default="重試次數"), self._retries)
        self._retry_delay = _NoWheelSpin()
        self._retry_delay.setRange(0, 5000)
        self._retry_delay.setSingleStep(100)
        self._retry_delay.setSuffix(" ms")
        self._retry_delay.setValue(
            int(v.get("retry_delay_ms", 500))
            if isinstance(v, dict) and isinstance(v.get("retry_delay_ms"), (int, float))
            else 500
        )
        adv_form.addRow(T("verify.retry_delay", default="重試間隔"), self._retry_delay)
        # detect match_mode / fuzzy_threshold — also advanced, only for detect+fuzzy
        self._vf_match_mode = _NoWheelCombo()
        self._vf_match_mode.addItem(T("combo.fuzzy", default="近似比對"), "fuzzy")
        self._vf_match_mode.addItem(T("combo.exact", default="完全符合"), "exact")
        _vf_mm = v.get("match_mode", "fuzzy") if isinstance(v, dict) else "fuzzy"
        if _vf_mm not in ("fuzzy", "exact"):
            _vf_mm = "fuzzy"
        idx_mm = self._vf_match_mode.findData(_vf_mm)
        if idx_mm >= 0:
            self._vf_match_mode.setCurrentIndex(idx_mm)
        self._vf_match_row = QWidget()
        _mml = QHBoxLayout(self._vf_match_row)
        _mml.setContentsMargins(0, 0, 0, 0)
        _mml.addWidget(QLabel(T("verify.match_mode", default="比對方式")))
        _mml.addWidget(self._vf_match_mode)
        _mml.addStretch()
        adv_form.addRow("", self._vf_match_row)
        self._vf_fuzzy = _NoWheelDoubleSpin()
        self._vf_fuzzy.setRange(0.0, 1.0)
        self._vf_fuzzy.setDecimals(2)
        self._vf_fuzzy.setSingleStep(0.05)
        self._vf_fuzzy.setValue(
            float(v.get("fuzzy_threshold", 0.8)) if isinstance(v, dict) else 0.8
        )
        self._vf_fuzzy_row = QWidget()
        _fl = QHBoxLayout(self._vf_fuzzy_row)
        _fl.setContentsMargins(0, 0, 0, 0)
        _fl.addWidget(QLabel(T("verify.fuzzy_threshold", default="相似度")))
        _fl.addWidget(self._vf_fuzzy)
        _fl.addStretch()
        adv_form.addRow("", self._vf_fuzzy_row)
        self._th_row = QWidget()
        thl = QHBoxLayout(self._th_row)
        thl.setContentsMargins(0, 0, 0, 0)
        thl.addWidget(QLabel(T("verify.threshold", default="閾值")))
        thl.addWidget(self._threshold)
        thl.addStretch()
        adv_form.addRow("", self._th_row)
        form.addRow(self._vf_adv_container)
        # separator before on_fail group
        _sep2 = QFrame()
        _sep2.setFrameShape(QFrame.Shape.HLine)
        _sep2.setStyleSheet("color:#2a2d33;")
        _sep2.setFixedHeight(1)
        form.addRow(_sep2)
        # on_fail for verify (no stop) — canonical order minus stop
        self._on_fail = _NoWheelCombo()
        self._on_fail.addItem(T("step_form.of_skip_rule", default="換下一條規則"), "advance")
        self._on_fail.addItem(T("step_form.of_jump_step", default="跳到指定步驟"), "skip")
        self._on_fail.addItem(T("step_form.of_jump_rule", default="跳到指定規則"), "jump")
        self._on_fail.addItem(T("step_form.of_key_continue", default="按鍵後繼續"), "key")
        self._on_fail.addItem(T("step_form.of_notify_stop", default="通知並停止群組"), "notify")
        raw_vf = v.get("on_fail") if isinstance(v, dict) else None
        # C3: default advance (skip rule, gentle) instead of notify (stops groups)
        vf_act = raw_vf.get("action", "advance") if isinstance(raw_vf, dict) else "advance"
        idx_vf = self._on_fail.findData(vf_act)
        if idx_vf >= 0:
            self._on_fail.setCurrentIndex(idx_vf)
        self._on_fail.setToolTip(
            T(
                "verify.on_fail_hint",
                default="驗證逾時處理（與上方「找不到文字/圖片時」為不同層級）",
            )
        )
        form.addRow(T("verify.on_fail", default="驗證逾時處理"), self._on_fail)
        # on_fail_hint moved to tooltip on _on_fail to reduce clutter
        self._on_fail_retry_hint = QLabel()
        self._on_fail_retry_hint.setWordWrap(True)
        self._on_fail_retry_hint.setStyleSheet("color:#aaa; font-size:11px;")
        form.addRow("", self._on_fail_retry_hint)
        # notify extras for verify — main (2 主選常顯)
        self._vf_notify_msg = QLineEdit()
        self._vf_notify_msg.setPlaceholderText(
            T("verify.notify.placeholder", default="例如：點擊後未進入戰鬥")
        )
        if isinstance(raw_vf, dict) and raw_vf.get("action") == "notify":
            self._vf_notify_msg.setText(raw_vf.get("message", ""))
        form.addRow(T("verify.notify_msg", default="通知文字"), self._vf_notify_msg)
        self._vf_notify_groups = _StopGroupsPicker(
            groups_provider=groups_provider,
            selected=raw_vf.get("stop_groups", []) if isinstance(raw_vf, dict) else [],
        )
        form.addRow(T("verify.notify_groups", default="停止群組"), self._vf_notify_groups)
        # jump/key/skip — 進階才見（工具聰明、使用者簡單）
        self._vf_jump_combo = _NoWheelCombo()
        _populate_rule_combo(
            self._vf_jump_combo,
            rules_provider() if rules_provider else [],
            groups_provider() if groups_provider else [],
            self._exclude_rule_id,
        )
        if isinstance(raw_vf, dict) and raw_vf.get("action") == "jump":
            jid = raw_vf.get("rule_id", "")
            jidx = self._vf_jump_combo.findData(jid)
            if jidx >= 0:
                self._vf_jump_combo.setCurrentIndex(jidx)
        adv_form.addRow(T("verify.jump", default="跳轉目標"), self._vf_jump_combo)
        self._vf_key = _make_key_combo()
        if isinstance(raw_vf, dict) and raw_vf.get("action") == "key":
            kidx = self._vf_key.findData(raw_vf.get("key", ""))
            if kidx >= 0:
                self._vf_key.setCurrentIndex(kidx)
        adv_form.addRow(T("verify.key", default="按鍵"), self._vf_key)
        # C5: skip target dropdown (forward-only, same as match_image) instead of
        # hardcoded rule end; old 9999 falls back to this_rule_end (same behavior).
        self._vf_skip_combo = _NoWheelCombo()
        cur_skip = raw_vf.get("skip_to", -1) if isinstance(raw_vf, dict) else -1
        self._populate_vf_skip_combo(cur_skip)
        adv_form.addRow(T("verify.skip", default="跳至"), self._vf_skip_combo)
        self._type.currentIndexChanged.connect(self._update_type_vis)
        self._type.currentIndexChanged.connect(lambda _: self._validate_verify_input())
        self._text.textChanged.connect(lambda _: self._validate_verify_input())
        self._vf_match_mode.currentIndexChanged.connect(self._update_type_vis)
        self._on_fail.currentIndexChanged.connect(self._update_vf_vis)
        self._update_type_vis()
        self._update_vf_vis()
        self._update_thumb()
        # retries hint — visible status, hidden when verify disabled
        if hasattr(self, "_retries_hint"):
            self._enable.toggled.connect(self._retries_hint.setVisible)
            self._enable.toggled.connect(self._on_fail_retry_hint.setVisible)
            self._enable.toggled.connect(lambda _: self._sync_loop_hint())
            self._retries.valueChanged.connect(lambda _: self._sync_retries_hint())
            self._retry_delay.valueChanged.connect(lambda _: self._sync_retries_hint())
            self._sync_retries_hint()
            self._retries_hint.setVisible(self._enable.isChecked())
            self._on_fail_retry_hint.setVisible(self._enable.isChecked())
        if hasattr(self, "_loop_hint"):
            self._preset.currentIndexChanged.connect(lambda _: self._sync_loop_hint())
            self._timeout.valueChanged.connect(lambda _: self._sync_loop_hint())
            self._enable.toggled.connect(lambda _: self._validate_verify_input())
            self._sync_loop_hint()
            self._loop_hint.setVisible(self._enable.isChecked() and bool(self._loop_hint.text()))
        if hasattr(self, "_err_hint"):
            self._validate_verify_input()

    def _update_type_vis(self):
        is_detect = self._type.currentData() == "detect"
        is_fuzzy = (
            getattr(self, "_vf_match_mode", None) and self._vf_match_mode.currentData() == "fuzzy"
        )
        self._text_row.setVisible(is_detect)
        if hasattr(self, "_text_hint"):
            self._text_hint.setVisible(is_detect)
        self._tmpl_row.setVisible(not is_detect)
        self._th_row.setVisible(not is_detect)
        if hasattr(self, "_vf_match_row"):
            self._vf_match_row.setVisible(is_detect)
        if hasattr(self, "_vf_fuzzy_row"):
            self._vf_fuzzy_row.setVisible(is_detect and bool(is_fuzzy))

    def _toggle_vf_adv(self):
        self._vf_adv_expanded = not self._vf_adv_expanded
        self._vf_adv_container.setVisible(self._vf_adv_expanded)
        self._vf_adv_btn.setText(
            T("verify.advanced_expanded", default="進階設定 ▼")
            if self._vf_adv_expanded
            else T("verify.advanced", default="進階設定 ▶")
        )

    def _update_vf_vis(self):
        act = self._on_fail.currentData()
        is_notify = act == "notify"
        _set_form_row_visible(self._vf_form, self._vf_notify_msg, is_notify)
        _set_form_row_visible(self._vf_form, self._vf_notify_groups, is_notify)
        # 進階動作自動展開進階區，避免選了看不到目標
        if act in ("jump", "key", "skip") and not self._vf_adv_container.isVisible():
            self._toggle_vf_adv()
        _set_form_row_visible(self._vf_adv_form, self._vf_jump_combo, act == "jump")
        _set_form_row_visible(self._vf_adv_form, self._vf_key, act == "key")
        _set_form_row_visible(self._vf_adv_form, self._vf_skip_combo, act == "skip")

    def _sync_retries_hint(self):
        try:
            n = int(self._retries.value())
            delay = int(self._retry_delay.value())
            self._retries_hint.setText(T("verify.retries_hint", n=n, delay=delay))
            self._on_fail_retry_hint.setText("↻ " + T("verify.on_fail_retry_hint", n=n))
        except Exception:
            self._retries_hint.setText(T("verify.retries_hint", n=1, delay=500))
            self._on_fail_retry_hint.setText("↻ " + T("verify.on_fail_retry_hint", n=1))

    def _sync_loop_hint(self):
        """循環群組＋長驗證即時提示（配置時軟護欄，與主循環同一判定）。"""
        try:
            gid = _rule_own_group_id(self._exclude_rule_id, self._groups_provider)
            mode = ""
            if gid and self._groups_provider:
                for g in self._groups_provider() or []:
                    g_id = g.get("id", "") if isinstance(g, dict) else g.id
                    if g_id == gid:
                        mode = g.get("mode", "") if isinstance(g, dict) else g.mode
                        break
            fn = getattr(_main_loop_mod, "should_warn_loop_verify", None)
            preset = self._preset.currentData() or "medium"
            try:
                timeout = int(self._timeout.value())
            except Exception:
                timeout = 0
            try:
                retries = int(self._retries.value())
                retry_delay = int(self._retry_delay.value())
            except Exception:
                retries, retry_delay = 1, 500
            show = bool(fn(mode, timeout, preset, retries, retry_delay)) if fn else False
            if show:
                secs = (timeout * (retries + 1) + retry_delay * retries) // 1000 or 10
                self._loop_hint.setText("⚠ " + T("verify.loop_long_hint", secs=secs))
            else:
                self._loop_hint.setText("")
            self._loop_hint.setVisible(self._enable.isChecked() and show)
        except Exception:
            self._loop_hint.setText("")
            self._loop_hint.setVisible(False)

    def _populate_vf_skip_combo(self, current_skip_to):
        self._vf_skip_combo.clear()
        self._vf_skip_combo.addItem(T("step_form.this_rule_end"), self._step_count)
        if self._step_idx >= 0 and self._step_count > 0:
            start = self._step_idx + 2  # 1-based, after current
            for i in range(start, self._step_count + 1):
                self._vf_skip_combo.addItem(T("step_form.step_n", i=i), i - 1)
        if isinstance(current_skip_to, (int, float)) and current_skip_to >= 0:
            idx_s = self._vf_skip_combo.findData(int(current_skip_to))
            if idx_s >= 0:
                self._vf_skip_combo.setCurrentIndex(idx_s)

    def _validate_verify_input(self):
        """Live empty-input check: red hint while editing; save() keeps the draft
        (normalize drops it on load), so nothing is silently lost."""
        try:
            is_detect = self._type.currentData() == "detect"
            if is_detect:
                bad = not self._text.text().strip()
                msg = T("verify.empty_text") if bad else ""
            else:
                cur = self._step.params.get("verify")
                td = cur.get("template_data", "") if isinstance(cur, dict) else ""
                bad = not td.strip()
                msg = T("verify.empty_template") if bad else ""
            show = bad and self._enable.isChecked()
            self._err_hint.setText("⚠ " + msg if show else "")
            self._err_hint.setVisible(show)
            return not bad
        except Exception:
            return True

    def _update_roi_label(self):
        v = (
            self._step.params.get("verify")
            if isinstance(self._step.params.get("verify"), dict)
            else {}
        )
        roi = v.get("roi", {}) if isinstance(v, dict) else {}
        z = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        self._roi_label.setText(T("summary.whole_window") if z else _fmt_roi(roi))

    def _update_thumb(self):
        v = (
            self._step.params.get("verify")
            if isinstance(self._step.params.get("verify"), dict)
            else {}
        )
        data = v.get("template_data", "") if isinstance(v, dict) else ""
        if data.strip():
            try:
                raw = base64.b64decode(data)
            except Exception as e:
                logging.getLogger("gui_main").warning("verify _update_thumb invalid base64: %s", e)
                raw = None
            if raw is not None:
                try:
                    pix = QPixmap()
                    if pix.loadFromData(raw):
                        self._thumb.setPixmap(
                            pix.scaled(
                                48,
                                48,
                                Qt.AspectRatioMode.KeepAspectRatio,
                                Qt.TransformationMode.SmoothTransformation,
                            )
                        )
                        self._tmpl_label.setText(T("format.embedded_image"))
                        return
                except Exception as e:
                    logging.getLogger("gui_main").warning(
                        "verify _update_thumb pix load failed: %s", e
                    )
        self._thumb.clear()
        self._tmpl_label.setText(T("verify.no_template", default="(未設定)"))

    def _pick_roi(self):
        if not self._roi_cb:
            return
        res = self._roi_cb()
        if not res:
            return
        if isinstance(res, dict):
            roi = res
            if "roi_coord" not in roi:
                roi = {**roi, "roi_coord": "client"}
        else:
            try:
                x, y, w, h = res
            except Exception as e:
                logging.getLogger("gui_main").warning(
                    "_pick_roi unexpected ROI format: %r (%s)", res, e
                )
                return
            roi = {
                "x": float(x),
                "y": float(y),
                "w": float(w),
                "h": float(h),
                "roi_coord": "client",
            }
        # ensure verify dict exists in step for display
        v = self._step.params.get("verify")
        if not isinstance(v, dict):
            v = {}
            self._step.params["verify"] = v
        v["roi"] = roi
        self._update_roi_label()

    def _capture_verify_template(self):
        if not self._capture_cb:
            return
        data = self._capture_cb()
        if isinstance(data, dict):
            v = self._step.params.get("verify")
            if not isinstance(v, dict):
                v = {}
                self._step.params["verify"] = v
            v["template_data"] = data.get("b64", "")
            v.pop("template", None)
            if data.get("capture_size"):
                v["capture_size"] = data["capture_size"]
            else:
                v.pop("capture_size", None)
            self._update_thumb()
            self._validate_verify_input()
        elif data:
            v = self._step.params.get("verify")
            if not isinstance(v, dict):
                v = {}
                self._step.params["verify"] = v
            v["template_data"] = data
            v.pop("capture_size", None)
            self._update_thumb()
            self._validate_verify_input()

    def _pick_verify_template(self):
        try:
            _tp = load_sibling("template_picker", "gui/16_template_picker.py")
            pick_template_dialog = _tp.pick_template_dialog
        except Exception as e:
            logging.getLogger("gui_main").warning("verify pick_template load failed: %s", e)
            return
        try:
            sel = pick_template_dialog(self, return_item=True)
        except Exception as e:
            logging.getLogger("gui_main").warning("verify pick_template_dialog failed: %s", e)
            return
        if isinstance(sel, dict) and sel.get("b64"):
            v = self._step.params.get("verify")
            if not isinstance(v, dict):
                v = {}
                self._step.params["verify"] = v
            v["template_data"] = sel["b64"]
            v.pop("template", None)
            if sel.get("capture_size"):
                v["capture_size"] = sel["capture_size"]
            else:
                v.pop("capture_size", None)
            self._update_thumb()
            self._validate_verify_input()

    def _pick_verify_text(self):
        # Visual OCR picker reusing diagnostic visuals — capture → OCR → pick dialog
        title = ""
        try:
            if self._window_title_cb:
                title = str(self._window_title_cb() or "").strip()
        except Exception:
            title = ""
        if not title:
            QMessageBox.information(self, T("dialog.notice"), T("verify.pick_text.no_window"))
            return
        orig_text = self._pick_text_btn.text()
        self._pick_text_btn.setEnabled(False)
        self._pick_text_btn.setText(T("verify.pick_text.capturing"))
        QApplication.processEvents()
        try:
            # capture via unified pipeline (reuse screenshot + ocr siblings)
            try:
                _ss = load_sibling("screenshot", "core/01_screenshot.py")
                _ocr_mod = load_sibling("ocr_engine", "core/02_ocr_engine.py")
                _cap_mod = load_sibling("capture_pipeline", "core/17_capture_pipeline.py")
                _pw_mod = load_sibling("print_window", "core/15_print_window.py")
                _rule_mod_local = load_sibling("rule_engine", "core/04_rule_engine.py")
            except Exception as e:
                logging.getLogger("gui_main").warning("verify pick load siblings failed: %s", e)
                return
            capture_frame_fn = getattr(_cap_mod, "capture_frame", None)
            recognize_fn = getattr(_ocr_mod, "recognize", None)
            is_black = getattr(_pw_mod, "is_black_capture", lambda _: False)
            get_mode = getattr(_rule_mod_local, "get_config_interaction_mode", lambda: "pynput")
            if capture_frame_fn is None or recognize_fn is None:
                return
            mode = get_mode()
            hwnd = None
            try:
                hwnd = _ss.get_window_hwnd(title)
            except Exception:
                hwnd = None
            img = None
            black_warn = ""
            # foreground dance: minimize self + parent, activate target, capture
            if mode == "pynput":
                # reuse diagnostic dance: minimize parent chain briefly
                parent_win = self.window()
                was_maxed_self = False
                was_maxed_parent = False
                try:
                    was_maxed_self = self.isMaximized()
                except Exception:
                    pass
                try:
                    p = parent_win if isinstance(parent_win, QMainWindow) else None
                    if p:
                        was_maxed_parent = p.isMaximized()
                        p.showMinimized()
                    self.showMinimized()
                    QApplication.processEvents()
                    time.sleep(0.08)
                    _ss.activate_window(title)
                    QApplication.processEvents()
                    time.sleep(0.12)
                    img = capture_frame_fn(mode, title, hwnd=hwnd)
                finally:
                    try:
                        if isinstance(parent_win, QMainWindow) and parent_win.isMinimized():
                            if was_maxed_parent:
                                parent_win.showMaximized()
                            else:
                                parent_win.showNormal()
                            parent_win.activateWindow()
                        if self.isMinimized():
                            if was_maxed_self:
                                self.showMaximized()
                            else:
                                self.showNormal()
                    except Exception:
                        pass
            else:
                img = capture_frame_fn(mode, title, hwnd=hwnd)
                if img is not None and is_black(img):
                    try:
                        from core.print_window import is_admin as _is_admin

                        if not _is_admin():
                            black_warn = T("bg_capture.black_admin_warn")
                    except Exception:
                        pass
            if img is None:
                QMessageBox.warning(
                    self, T("dialog.warning"), T("ocr_debug.capture_failed", title=title)
                )
                return
            if img is not None and isinstance(img, type(img)) and getattr(img, "size", 0) == 0:
                QMessageBox.warning(
                    self, T("dialog.warning"), T("ocr_debug.capture_failed", title=title)
                )
                return
            # OCR
            # capture_frame returns BGR; diagnostic does img[:,:,::-1] -> RGB before recognize
            # recognize expects RGB; ensure copy
            try:
                rgb = img[:, :, ::-1].copy() if img is not None else None
            except Exception:
                rgb = img
            if rgb is None:
                QMessageBox.warning(
                    self, T("dialog.warning"), T("ocr_debug.capture_failed", title=title)
                )
                return
            results = recognize_fn(rgb, preprocess=False, max_side_len=0, min_confidence=0.25)
            if not results:
                QMessageBox.information(self, T("dialog.notice"), T("verify.pick_text.empty"))
                return
            dlg = _VerifyTextPickDialog(self, rgb, results)
            if black_warn:
                dlg.setWindowTitle(f"{T('verify.pick_text.title')} — {black_warn}")
            if dlg.exec() == QDialog.DialogCode.Accepted:
                txt = dlg.selected_text().strip()
                if txt:
                    self._text.setText(txt)
                    # switch type to detect if not already
                    try:
                        idx = self._type.findData("detect")
                        if idx >= 0:
                            self._type.setCurrentIndex(idx)
                    except Exception:
                        pass
        finally:
            self._pick_text_btn.setEnabled(True)
            self._pick_text_btn.setText(orig_text)

    def _toggle_verify(self):
        self._verify_expanded = not self._verify_expanded
        self._update_verify_visible()

    def _update_verify_visible(self):
        self._container.setVisible(self._enable.isChecked() and self._verify_expanded)
        self._verify_toggle_btn.setText(
            T("verify.settings_expanded", default="▼ 驗證設定")
            if self._verify_expanded
            else T("verify.settings_collapsed", default="▶ 驗證設定")
        )
        self._verify_toggle_btn.setEnabled(self._enable.isChecked())

    def _on_enable_toggled(self, checked: bool):
        if checked:
            self._verify_expanded = True
        self._update_verify_visible()

    def _on_verify_toggled(self, checked: bool):
        # keep form open — do NOT emit steps_changed (would trigger _refresh_rule_list -> _show_rule_detail -> _rebuild collapse)
        if checked:
            if not isinstance(self._step.params.get("verify"), dict):
                self._step.params["verify"] = {"type": self._type.currentData() or "detect"}

    def _on_preset_changed(self, _idx):
        mapping = {"short": 2000, "medium": 5000, "long": 10000}
        poll_map = {"short": 100, "medium": 300, "long": 500}
        preset = self._preset.currentData()
        old = getattr(self, "_last_preset", None)
        if preset in mapping:
            # only follow the preset when the value still equals the old preset's
            # default — a differing value means the user hand-tuned it, keep it.
            if old in mapping:
                if self._timeout.value() == mapping[old]:
                    self._timeout.setValue(mapping[preset])
                if self._poll.value() == poll_map[old]:
                    self._poll.setValue(poll_map[preset])
            else:
                self._timeout.setValue(mapping[preset])
                self._poll.setValue(poll_map[preset])
            self._last_preset = preset
        if hasattr(self, "_loop_hint"):
            self._sync_loop_hint()

    def save(self):
        if not self._enable.isChecked():
            self._step.params.pop("verify", None)
            return
        vtype = self._type.currentData()
        roi = {}
        # keep existing roi if any, else whole window
        cur = self._step.params.get("verify")
        if isinstance(cur, dict) and isinstance(cur.get("roi"), dict):
            roi = cur.get("roi")
        verify = {
            "type": vtype,
            "preset": self._preset.currentData() or "medium",
            "expect": self._expect.currentData() or "present",
            "roi": roi,
            "timeout_ms": int(self._timeout.value()),
            "poll_interval_ms": int(self._poll.value()),
            "delay_before_ms": int(self._delay.value()),
            "retries": int(self._retries.value()),
            "retry_delay_ms": int(self._retry_delay.value()),
        }
        if vtype == "detect":
            # C2: keep the draft even when empty (live red hint already warns);
            # normalize drops invalid verify on load, so nothing rots on disk.
            txt = self._text.text().strip()
            verify["text"] = txt
            mm = self._vf_match_mode.currentData() or "fuzzy"
            verify["match_mode"] = str(mm)
            if mm == "fuzzy":
                verify["fuzzy_threshold"] = float(self._vf_fuzzy.value())
        else:
            cur2 = (
                self._step.params.get("verify")
                if isinstance(self._step.params.get("verify"), dict)
                else {}
            )
            td = cur2.get("template_data", "") if isinstance(cur2, dict) else ""
            verify["template_data"] = td
            verify["threshold"] = float(self._threshold.value())
        act = self._on_fail.currentData()
        if act == "advance":
            verify["on_fail"] = {"action": "advance"}
        elif act == "notify":
            verify["on_fail"] = {
                "action": "notify",
                "message": self._vf_notify_msg.text().strip(),
                "stop_groups": self._vf_notify_groups.selected_ids(),
            }
        elif act == "jump":
            verify["on_fail"] = {
                "action": "jump",
                "rule_id": self._vf_jump_combo.currentData() or "",
            }
        elif act == "key":
            verify["on_fail"] = {
                "action": "key",
                "key": self._vf_key.currentData() or self._vf_key.currentText(),
            }
        elif act == "skip":
            _skip_to = self._vf_skip_combo.currentData()
            if not isinstance(_skip_to, (int, float)):
                _skip_to = self._step_count
            verify["on_fail"] = {"action": "skip", "skip_to": int(_skip_to)}
        # GUI 沒有編輯介面的欄位必須原樣帶回：上方是「整份重建」verify，
        # 只放 GUI 管理的欄位，其餘（capture_size / template / match_color /
        # color_tolerance / color_mask…）會被刪掉。少了 capture_size 會讓跨解析度
        # 比對退回任務級尺寸而失準；少了 legacy template 路徑會讓重載時
        # verify 被判定無效而整個消失。已存在於 GUI 管理的欄位一律不覆蓋。
        if isinstance(cur, dict):
            for _k, _v in cur.items():
                if _k not in verify:
                    verify[_k] = _v
        self._step.params["verify"] = verify


class _ClickStepForm(QWidget):
    def __init__(
        self,
        parent_list,
        step,
        idx,
        pick_cb,
        roi_cb=None,
        capture_cb=None,
        window_title_cb=None,
        groups_provider=None,
        rules_provider=None,
        task_path_cb=None,
        exclude_rule_id="",
        step_count=0,
    ):
        super().__init__()
        self._list = parent_list
        self._step = step
        self._idx = idx
        self._step_count = step_count
        self._pick_cb = pick_cb
        p = step.params
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        self._target = _NoWheelCombo()
        self._target.addItem(T("summary.click_target"), "text_center")
        self._target.addItem(T("step_form.text_coord"), "custom")
        self._target.addItem(T("step_form.click_target_cursor"), "cursor")
        self._target.setItemData(
            0, T("step_form.target_text_center_tip"), Qt.ItemDataRole.ToolTipRole
        )
        self._target.setItemData(1, T("step_form.target_custom_tip"), Qt.ItemDataRole.ToolTipRole)
        self._target.setItemData(2, T("step_form.target_cursor_tip"), Qt.ItemDataRole.ToolTipRole)
        # 未知目標保留原值，不得靜默換成第一項（D-3）
        _select_combo_keep_unknown(self._target, p.get("target", "text_center"))
        self._target.currentIndexChanged.connect(self._on_target_changed)
        form.addRow(T("step_form.click_target"), self._target)

        self._coord_label = QLabel(_fmt_point(p.get("x", 0), p.get("y", 0)))
        self._pick_btn = QPushButton(T("step_form.pick_coord"))
        if pick_cb:
            self._pick_btn.clicked.connect(self._pick_coord)
        self._coord_row = QWidget()
        cl = QHBoxLayout(self._coord_row)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.addWidget(self._coord_label)
        cl.addWidget(self._pick_btn)
        self._coord_row.setVisible(p.get("target", "") == "custom")
        form.addRow(T("step_form.click_coord"), self._coord_row)

        # P2-3：自訂座標尚未選取時提示（只改善可理解性，不改變保存行為）。
        self._coord_hint = QLabel(T("step_form.click_coord_unset_hint"))
        self._coord_hint.setStyleSheet("color:#c0392b; font-size:11px;")
        form.addRow("", self._coord_hint)
        self._update_coord_hint()

        # UX 2B-08：進階設定預設收合（與 MatchImage 2B-07 同模式）；
        # 欄位照常建立並載入既有值，收合只影響呈現。
        self._adv_expanded = False
        self._adv_toggle_btn = QPushButton(T("step_form.toggle_click_adv_collapsed"))
        self._adv_toggle_btn.setFlat(True)
        self._adv_toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._adv_toggle_btn.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._adv_toggle_btn.clicked.connect(self._toggle_advanced)
        form.addRow(self._adv_toggle_btn)

        self._adv_container = QWidget()
        self._adv_container.setVisible(False)
        adv_form = QFormLayout(self._adv_container)
        adv_form.setContentsMargins(0, 0, 0, 0)

        self._button = _NoWheelCombo()
        self._button.addItem(T("combo.left"), "left")
        self._button.addItem(T("combo.right"), "right")
        b_idx = self._button.findData(p.get("button", "left"))
        if b_idx >= 0:
            self._button.setCurrentIndex(b_idx)
        adv_form.addRow(T("format.mouse_button"), self._button)

        self._offset = _NoWheelSpin()
        self._offset.setRange(0, 100)
        self._offset.setSuffix(" px")
        # P2-1：cursor 目標在引擎端強制把抖動歸零（core/05_main_loop.py _handle_click）
        # → 該目標下停用控制項，避免使用者以為抖動有效。值仍保留，切回即恢復。
        self._offset.setEnabled(self._target.currentData() != "cursor")
        # 超出 GUI 上限但 Core 合法的既有值（random_offset=150）：未編輯時保留原值
        _raw_offset = p.get("random_offset", 3)
        self._offset_raw = _bind_raw_value(self._offset, _raw_offset, _num_to_int(_raw_offset, 3))
        adv_form.addRow(T("format.random_jitter"), self._offset)

        self._hold_ms = _NoWheelSpin()
        self._hold_ms.setRange(0, 60000)
        self._hold_ms.setSuffix(" ms")
        self._hold_ms.setValue(p.get("hold_ms", 0))
        self._hold_ms.setToolTip(T("tooltip.hold_ms"))
        adv_form.addRow(T("step_form.hold_label"), self._hold_ms)

        self._after_delay = _NoWheelSpin()
        self._after_delay.setRange(0, 60000)
        self._after_delay.setSuffix(" ms")
        # 超出 GUI 上限但 Core 合法的既有值（after_delay_ms=120000）：未編輯時保留原值
        _raw_after_delay = p.get("after_delay_ms", 0)
        self._after_delay_raw = _bind_raw_value(
            self._after_delay, _raw_after_delay, _num_to_int(_raw_after_delay, 0)
        )
        self._after_delay.setToolTip(T("tooltip.after_delay"))
        adv_form.addRow(T("step_form.after_delay_label"), self._after_delay)

        form.addRow(self._adv_container)
        self._verify = _VerifyWidget(
            self._list,
            self._step,
            roi_cb=roi_cb,
            capture_cb=capture_cb,
            window_title_cb=window_title_cb,
            groups_provider=groups_provider,
            rules_provider=rules_provider,
            task_path_cb=task_path_cb,
            exclude_rule_id=exclude_rule_id,
            step_idx=self._idx,
            step_count=self._step_count,
        )
        form.addRow(self._verify)

    def _on_target_changed(self, idx):
        t = self._target.currentData()
        self._coord_row.setVisible(t == "custom")
        # P2-1：cursor 目標不套用抖動 → 停用控制項（值保留，切回即恢復）。
        offset = getattr(self, "_offset", None)
        if offset is not None:
            offset.setEnabled(t != "cursor")
        self._update_coord_hint()

    def _update_coord_hint(self):
        """自訂座標仍是 (0,0)＝尚未選取時顯示提示。

        純顯示：不阻擋保存、不改動資料（既有 (0,0) 仍照原樣保存，
        啟動前檢核既有提示維持不變）。
        """
        hint = getattr(self, "_coord_hint", None)
        if hint is None:
            return
        p = self._step.params
        x = p.get("x", 0)
        y = p.get("y", 0)
        unset = not x and not y
        hint.setVisible(self._target.currentData() == "custom" and unset)

    def _toggle_advanced(self):
        self._adv_expanded = not self._adv_expanded
        self._adv_container.setVisible(self._adv_expanded)
        self._adv_toggle_btn.setText(
            T("step_form.toggle_click_adv_expanded")
            if self._adv_expanded
            else T("step_form.toggle_click_adv_collapsed")
        )

    def _pick_coord(self):
        if self._pick_cb:
            result = self._pick_cb()
            if result:
                self._step.params["x"], self._step.params["y"] = result
                self._step.params["target"] = "custom"
                self._step.params["roi_coord"] = "client"
                self._coord_label.setText(_fmt_point(result[0], result[1]))
                self._target.setCurrentIndex(self._target.findData("custom"))
                # 目標本來就是 custom 時 setCurrentIndex 不會發出 currentIndexChanged
                # → 明確更新提示（已選到座標就不再顯示「尚未選取」）。
                self._update_coord_hint()
                self.save()
                self._list.steps_changed.emit()

    def save(self):
        self._step.params["target"] = self._target.currentData()
        self._step.params["button"] = self._button.currentData()
        self._step.params["random_offset"] = self._offset_raw.value()
        self._step.params["hold_ms"] = self._hold_ms.value()
        self._step.params["after_delay_ms"] = self._after_delay_raw.value()
        try:
            self._verify.save()
        except Exception:
            pass


class _DragStepForm(QWidget):
    def __init__(
        self,
        parent_list,
        step,
        idx,
        pick_cb,
        roi_cb=None,
        capture_cb=None,
        window_title_cb=None,
        groups_provider=None,
        rules_provider=None,
        task_path_cb=None,
        exclude_rule_id="",
        step_count=0,
    ):
        super().__init__()
        self._list = parent_list
        self._step = step
        self._idx = idx
        self._step_count = step_count
        self._pick_cb = pick_cb
        p = step.params
        self._end_x = p.get("end_x")
        self._end_y = p.get("end_y")
        # 開啟表單時終點是否已有資料（決定手動輸入要走哪個座標系）
        self._end_was_set = self._end_x is not None or self._end_y is not None
        # dx/dy 僅在「舊資料本來就有」或「使用者實際改過」時才寫回；
        # 新式 endpoint drag 一律不新增 dx/dy（避免 reload 後被誤判 legacy/mixed）。
        self._dx_was_set = "dx" in p
        self._dy_was_set = "dy" in p
        self._dx_dirty = False
        self._dy_dirty = False
        # UX3-02：舊版 PX offset（dx/dy）與修復狀態一律取自 core
        # （has_legacy_drag_offset / validate_drag_endpoint），GUI 不自寫第三套判定。
        self._has_legacy_offset = _has_legacy_drag_offset(p)
        self._repair = _validate_drag_endpoint(p)
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        # 修復 banner 只在 core 判定 needs_repair 時出現（其他步驟／其他規則不會出現）
        self._repair_banner = self._build_repair_banner()
        if self._repair_banner is not None:
            form.insertRow(0, self._repair_banner)

        self._target = _NoWheelCombo()
        # UX3-06：拖曳有自己的文案（原本沿用 Click 的「點擊…」用詞，易被誤讀）。
        self._target.addItem(T("step_form.drag_target_text_center"), "text_center")
        self._target.addItem(T("step_form.drag_target_custom"), "custom")
        self._target.setItemData(
            0, T("step_form.drag_target_text_center_tip"), Qt.ItemDataRole.ToolTipRole
        )
        self._target.setItemData(
            1, T("step_form.drag_target_custom_tip"), Qt.ItemDataRole.ToolTipRole
        )
        # 拖曳不支援 cursor 目標（引擎 _handle_drag 無此分支）→ 明確說明。
        self._target.setToolTip(T("step_form.drag_target_cursor_note"))
        # 未知目標保留原值，不得靜默換成第一項（D-3）
        _select_combo_keep_unknown(self._target, p.get("target", "text_center"))
        self._target.currentIndexChanged.connect(self._on_target_changed)
        form.addRow(T("step_form.drag_start"), self._target)

        self._coord_label = QLabel(_fmt_point(p.get("x", 0), p.get("y", 0)))
        self._pick_btn = QPushButton(T("step_form.pick_coord_short"))
        if pick_cb:
            self._pick_btn.clicked.connect(self._pick_coord)
        self._coord_row = QWidget()
        cl = QHBoxLayout(self._coord_row)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.addWidget(self._coord_label)
        cl.addWidget(self._pick_btn)
        self._coord_row.setVisible(p.get("target", "") == "custom")
        form.addRow(T("step_form.start_coord"), self._coord_row)

        state = _drag_end_state(self._end_x, self._end_y)
        self._end_label = QLabel(self._end_display_text())
        self._end_pick_btn = QPushButton(T("step_form.pick_end"))
        if pick_cb:
            self._end_pick_btn.clicked.connect(self._pick_end)
        self._end_clear_btn = QPushButton(T("step_form.end_clear"))
        self._end_clear_btn.clicked.connect(self._clear_end)
        self._end_row = QWidget()
        el = QHBoxLayout(self._end_row)
        el.setContentsMargins(0, 0, 0, 0)
        el.addWidget(self._end_label)
        el.addWidget(self._end_pick_btn)
        el.addWidget(self._end_clear_btn)
        form.addRow(T("step_form.end_coord"), self._end_row)

        self._end_hint = QLabel(T("step_form.end_incomplete_hint"))
        self._end_hint.setStyleSheet("color:#c0392b; font-size:11px;")
        self._end_hint.setVisible(state == "incomplete")
        form.addRow("", self._end_hint)

        # 只有 unset / ratio / incomplete 能在 0..1 SpinBox 正確呈現；
        # pixel 與 invalid 一律唯讀，避免夾值後與實際資料不一致。
        spin_ok = state in ("unset", "ratio", "incomplete")
        self._end_x_spin = _NoWheelDoubleSpin()
        self._end_x_spin.setRange(0.0, 1.0)
        self._end_x_spin.setDecimals(4)
        self._end_y_spin = _NoWheelDoubleSpin()
        self._end_y_spin.setRange(0.0, 1.0)
        self._end_y_spin.setDecimals(4)
        for spin, val in ((self._end_x_spin, self._end_x), (self._end_y_spin, self._end_y)):
            shown = _end_spin_value(val)
            spin.setValue(shown if shown is not None else 0.0)
            spin.setEnabled(spin_ok and (shown is not None or val is None))
        self._end_x_spin.valueChanged.connect(lambda v: self._set_end_value(0, float(v)))
        self._end_y_spin.valueChanged.connect(lambda v: self._set_end_value(1, float(v)))

        # dx/dy 是「舊格式相容」欄位：執行期只認 end_x/end_y，舊值不被採用。
        # 只有真的帶舊欄位的步驟才顯示，且唯讀——不可讓使用者改出不生效的 dx/dy。
        # 新式 endpoint drag 完全不顯示這兩列，也不會因而被寫入 dx/dy。
        self._dx = _NoWheelSpin()
        self._dx.setRange(-9999, 9999)
        self._dx.setSuffix(" px")
        self._dx.blockSignals(True)
        self._dx.setValue(_num_to_int(p.get("dx"), 0))
        self._dx.blockSignals(False)
        self._dx.valueChanged.connect(self._mark_dx_dirty)

        self._dy = _NoWheelSpin()
        self._dy.setRange(-9999, 9999)
        self._dy.setSuffix(" px")
        self._dy.blockSignals(True)
        self._dy.setValue(_num_to_int(p.get("dy"), 0))
        self._dy.blockSignals(False)
        self._dy.valueChanged.connect(self._mark_dy_dirty)

        self._legacy_row_widgets = []
        if self._has_legacy_offset:
            self._dx.setEnabled(False)
            self._dy.setEnabled(False)
            legacy_tip = T("step_form.drag_legacy_offset_tip")
            self._dx.setToolTip(legacy_tip)
            self._dy.setToolTip(legacy_tip)
            lbl_x = QLabel(T("format.horizontal_offset"))
            lbl_y = QLabel(T("format.vertical_offset"))
            form.addRow(lbl_x, self._dx)
            form.addRow(lbl_y, self._dy)
            self._legacy_row_widgets = [lbl_x, self._dx, lbl_y, self._dy]

        self._button = _NoWheelCombo()
        self._button.addItem(T("combo.left"), "left")
        self._button.addItem(T("combo.right"), "right")
        b_idx = self._button.findData(p.get("button", "left"))
        if b_idx >= 0:
            self._button.setCurrentIndex(b_idx)
        form.addRow(T("format.mouse_button"), self._button)

        self._after_delay = _NoWheelSpin()
        self._after_delay.setRange(0, 60000)
        self._after_delay.setSuffix(" ms")
        # 超出 GUI 上限但 Core 合法的既有值（after_delay_ms=120000）：未編輯時保留原值
        _raw_after_delay = p.get("after_delay_ms", 0)
        self._after_delay_raw = _bind_raw_value(
            self._after_delay, _raw_after_delay, _num_to_int(_raw_after_delay, 0)
        )
        self._after_delay.setToolTip(T("tooltip.after_delay"))
        form.addRow(T("step_form.after_delay_label"), self._after_delay)
        self._verify = _VerifyWidget(
            self._list,
            self._step,
            roi_cb=roi_cb,
            capture_cb=capture_cb,
            window_title_cb=window_title_cb,
            groups_provider=groups_provider,
            rules_provider=rules_provider,
            task_path_cb=task_path_cb,
            exclude_rule_id=exclude_rule_id,
            step_idx=self._idx,
            step_count=self._step_count,
        )
        form.addRow(self._verify)

    def _on_target_changed(self, idx):
        t = self._target.currentData()
        self._coord_row.setVisible(t == "custom")

    def _pick_coord(self):
        if self._pick_cb:
            result = self._pick_cb()
            if result:
                self._step.params["x"], self._step.params["y"] = result
                self._step.params["roi_coord"] = "client"
                self._coord_label.setText(_fmt_point(result[0], result[1]))
                self._target.setCurrentIndex(self._target.findData("custom"))
                self.save()
                self._list.steps_changed.emit()

    def _update_end_label(self):
        self._end_label.setText(self._end_display_text())
        self._end_hint.setVisible(_drag_end_state(self._end_x, self._end_y) == "incomplete")

    def _end_display_text(self) -> str:
        state = _drag_end_state(self._end_x, self._end_y)
        if state == "unset":
            return T("step_form.end_unset")
        if state == "incomplete":
            return T("step_form.end_incomplete")
        if state == "invalid":
            return T("step_form.end_invalid")
        if state == "pixel":
            return T("step_form.end_pixel", point=_fmt_point(self._end_x, self._end_y))
        return _fmt_point(self._end_x, self._end_y)

    def _set_end_spins(self, x, y, enabled=True):
        for spin, val in ((self._end_x_spin, x), (self._end_y_spin, y)):
            spin.blockSignals(True)
            spin.setValue(_end_spin_value(val) or 0.0)
            spin.setEnabled(enabled)
            spin.blockSignals(False)

    def _pick_end(self):
        if self._pick_cb:
            result = self._pick_cb()
            if result:
                # 拾取器回傳 client 比例：終點自帶座標系，不動起點的 roi_coord
                self._end_x = float(result[0])
                self._end_y = float(result[1])
                self._end_was_set = True
                self._step.params["end_roi_coord"] = "client"
                self._set_end_spins(self._end_x, self._end_y, enabled=True)
                self._update_end_label()
                self.save()
                self._refresh_repair()
                self._list.steps_changed.emit()

    def _clear_end(self):
        self._end_x = None
        self._end_y = None
        self._end_was_set = False
        self._step.params.pop("end_roi_coord", None)
        self._set_end_spins(None, None, enabled=True)
        self._update_end_label()
        self.save()
        self._refresh_repair()
        self._list.steps_changed.emit()

    def _mark_dx_dirty(self, _value):
        self._dx_dirty = True

    def _mark_dy_dirty(self, _value):
        self._dy_dirty = True

    def _build_repair_banner(self):
        """需要修復的舊版 Drag 才顯示 banner。

        判定一律取自 core `validate_drag_endpoint`（status=needs_repair）：
        其他步驟類型與其他規則不會出現這個 banner。
        """
        if self._repair.get("status") != "needs_repair":
            return None
        box = QWidget()
        lay = QVBoxLayout(box)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(4)
        self._repair_title = QLabel()
        self._repair_title.setStyleSheet("color:#c0392b; font-weight:bold;")
        self._repair_body = QLabel()
        self._repair_body.setWordWrap(True)
        self._repair_body.setStyleSheet("color:#444;")
        lay.addWidget(self._repair_title)
        lay.addWidget(self._repair_body)
        btn_row = QWidget()
        bl = QHBoxLayout(btn_row)
        bl.setContentsMargins(0, 0, 0, 0)
        self._repair_pick_btn = QPushButton(T("step_form.drag_legacy_pick"))
        self._repair_pick_btn.setEnabled(bool(self._pick_cb))
        self._repair_pick_btn.clicked.connect(self._on_repair_pick)
        self._repair_clear_btn = QPushButton(T("step_form.drag_legacy_clear"))
        self._repair_clear_btn.clicked.connect(self._on_repair_clear)
        bl.addWidget(self._repair_pick_btn)
        bl.addWidget(self._repair_clear_btn)
        bl.addStretch(1)
        lay.addWidget(btn_row)
        box.setStyleSheet("background:#fdf4e6; border:1px solid #e0a458; border-radius:6px;")
        self._refresh_repair()
        return box

    def _refresh_repair(self):
        """依 core 判定更新 banner：是否仍需修復、能否移除舊的像素偏移設定。"""
        status = _validate_drag_endpoint(self._step.params)
        self._repair = status
        needs = status.get("status") == "needs_repair"
        banner = getattr(self, "_repair_banner", None)
        if banner is not None:
            banner.setVisible(needs)
        if not needs:
            return
        has_end = _drag_end_state(self._end_x, self._end_y) == "ratio"
        if has_end:
            self._repair_title.setText(T("step_form.drag_legacy_title_picked"))
            self._repair_body.setText(T("step_form.drag_legacy_body_picked"))
        else:
            self._repair_title.setText(T("step_form.drag_legacy_title"))
            self._repair_body.setText(T("step_form.drag_legacy_body"))
        self._repair_clear_btn.setEnabled(has_end)

    def _on_repair_pick(self):
        """修復第一步：沿用既有拾取流程指定新的終點座標（客戶區比例）。"""
        if not self._pick_cb:
            return
        self._pick_end()

    def _on_repair_clear(self):
        """經使用者確認後才移除舊的 dx/dy 與 _migration marker。

        不自動清洗既有 marker（產品決策 keep）；終點尚未有效時一律拒絕，
        避免使用者無意間丟失原始資料。
        """
        if _drag_end_state(self._end_x, self._end_y) != "ratio":
            self._repair_body.setText(T("step_form.drag_legacy_need_end"))
            return
        reply = QMessageBox.question(
            self,
            T("dialog.notice"),
            T("step_form.drag_legacy_confirm_msg"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._step.params.pop("dx", None)
        self._step.params.pop("dy", None)
        self._step.params.pop("_migration", None)
        self._has_legacy_offset = False
        self._dx_was_set = False
        self._dy_was_set = False
        self._dx_dirty = False
        self._dy_dirty = False
        for w in self._legacy_row_widgets:
            w.setVisible(False)
        self.save()
        self._refresh_repair()
        self._list.steps_changed.emit()

    def _set_end_value(self, idx, val):
        if idx == 0:
            self._end_x = val
        else:
            self._end_y = val
        self._update_end_label()
        self.save()
        self._refresh_repair()

    def notify_blocked(self):
        """保存/收合被拒時，把焦點移到缺少的那一軸。"""
        if self._end_x is None:
            self._end_x_spin.setFocus()
        elif self._end_y is None:
            self._end_y_spin.setFocus()

    def save(self) -> bool:
        state = _drag_end_state(self._end_x, self._end_y)
        if state == "incomplete":
            # 半套終點：整筆不寫入（不覆蓋原資料），保留輸入讓使用者補齊或清除
            self._update_end_label()
            return False
        self._step.params["target"] = self._target.currentData()
        # dx/dy 只在使用者實際改過時才寫回：未編輯時保留原值（含小數），
        # 不可用 QSpinBox 的整數顯示值覆寫使用者資料。
        if self._dx_dirty:
            self._step.params["dx"] = self._dx.value()
        if self._dy_dirty:
            self._step.params["dy"] = self._dy.value()
        self._step.params["button"] = self._button.currentData()
        self._step.params["after_delay_ms"] = self._after_delay_raw.value()
        if state == "unset":
            # 終點未設定 → 明確寫 None（既有資料契約；core 以 None 代表「未設定」）
            self._step.params["end_x"] = None
            self._step.params["end_y"] = None
            self._step.params.pop("end_roi_coord", None)
        elif state == "ratio":
            self._step.params["end_x"] = self._end_x
            self._step.params["end_y"] = self._end_y
            if not self._end_was_set:
                # 原本未設定 → GUI 手動輸入與拾取同為 client 比例
                self._step.params["end_roi_coord"] = "client"
        # pixel / invalid：保留原始資料不動，不得靜默改成合法值
        self._update_end_label()
        try:
            self._verify.save()
        except Exception:
            pass
        return True


class _ScrollStepForm(QWidget):
    def __init__(
        self,
        parent_list,
        step,
        idx,
        roi_cb=None,
        capture_cb=None,
        window_title_cb=None,
        groups_provider=None,
        rules_provider=None,
        task_path_cb=None,
        exclude_rule_id="",
        step_count=0,
    ):
        super().__init__()
        self._list = parent_list
        self._step = step
        self._idx = idx
        self._step_count = step_count
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)
        p = step.params

        self._direction = _NoWheelCombo()
        self._direction.addItem(T("summary.down"), "WheelDown")
        self._direction.addItem(T("summary.up"), "WheelUp")
        self._direction.addItem(T("summary.left"), "WheelLeft")
        self._direction.addItem(T("summary.right"), "WheelRight")
        # 未知方向保留原值，不得靜默換成第一項（D-3）
        _select_combo_keep_unknown(self._direction, p.get("direction", "WheelDown"))
        form.addRow(T("step_form.direction"), self._direction)

        self._amount = _NoWheelSpin()
        self._amount.setRange(1, 99)
        # 超出 GUI 上限但 Core 合法的既有值（amount=100）：未編輯時保留原值
        _raw_amount = p.get("amount", 1)
        self._amount_raw = _bind_raw_value(self._amount, _raw_amount, _num_to_int(_raw_amount, 1))
        form.addRow(T("step_form.times"), self._amount)

        self._delay = _NoWheelSpin()
        self._delay.setRange(0, 1000)
        self._delay.setSuffix(" ms")
        self._delay.setValue(p.get("delay_ms", 30))
        self._delay.setToolTip(T("tooltip.scroll_interval"))
        form.addRow(T("step_form.interval"), self._delay)

        self._after_delay = _NoWheelSpin()
        self._after_delay.setRange(0, 60000)
        self._after_delay.setSuffix(" ms")
        # 超出 GUI 上限但 Core 合法的既有值（after_delay_ms=120000）：未編輯時保留原值
        _raw_after_delay = p.get("after_delay_ms", 0)
        self._after_delay_raw = _bind_raw_value(
            self._after_delay, _raw_after_delay, _num_to_int(_raw_after_delay, 0)
        )
        self._after_delay.setToolTip(T("tooltip.after_delay"))
        form.addRow(T("step_form.after_delay_label"), self._after_delay)
        self._verify = _VerifyWidget(
            self._list,
            self._step,
            roi_cb=roi_cb,
            capture_cb=capture_cb,
            window_title_cb=window_title_cb,
            groups_provider=groups_provider,
            rules_provider=rules_provider,
            task_path_cb=task_path_cb,
            exclude_rule_id=exclude_rule_id,
            step_idx=self._idx,
            step_count=self._step_count,
        )
        form.addRow(self._verify)

    def save(self):
        self._step.params["direction"] = self._direction.currentData()
        self._step.params["amount"] = self._amount_raw.value()
        self._step.params["delay_ms"] = self._delay.value()
        self._step.params["after_delay_ms"] = self._after_delay_raw.value()
        try:
            self._verify.save()
        except Exception:
            pass


# 數字比對的「數字格式」選項：(data, 白話標籤 key, 正規表達式, 說明 key)。
# 「一般數字」的字串必須與 core 預設 pattern 完全相同（core/05_main_loop.py 的
# params.get("pattern", r"-?\d+\.?\d*")），否則舊規則載入後會被看成自訂格式，
# 且選單一按就改寫既有比對語意。None 代表自訂：使用者自己輸入。
COMPARE_NUMBER_FORMATS = (
    ("auto", "step_form.number_format_auto", r"-?\d+\.?\d*", "step_form.number_format_hint_auto"),
    ("int", "step_form.number_format_int", r"-?\d+", "step_form.number_format_hint_int"),
    (
        "decimal",
        "step_form.number_format_decimal",
        r"-?\d+\.\d+",
        "step_form.number_format_hint_decimal",
    ),
    ("custom", "step_form.number_format_custom", None, "step_form.number_format_hint_custom"),
)
COMPARE_DEFAULT_PATTERN = r"-?\d+\.?\d*"
_COMPARE_FORMAT_REGEX = {data: regex for data, _label, regex, _hint in COMPARE_NUMBER_FORMATS}
_COMPARE_FORMAT_HINTS = {data: hint for data, _label, _re, hint in COMPARE_NUMBER_FORMATS}


def _compare_format_for_pattern(pattern) -> str:
    """由既有 pattern 回推選單選項；只有字串完全相同才算預設格式。"""
    for data, _label, regex, _hint in COMPARE_NUMBER_FORMATS:
        if regex is not None and pattern == regex:
            return data
    return "custom"


class _CompareStepForm(QWidget):
    def __init__(
        self,
        parent_list,
        step,
        idx,
        roi_cb,
        rules_provider=None,
        exclude_rule_id="",
        step_count=0,
        groups_provider=None,
    ):
        super().__init__()
        self._list = parent_list
        self._step = step
        self._idx = idx
        self._roi_cb = roi_cb
        self._rules_provider = rules_provider
        self._exclude_rule_id = exclude_rule_id
        self._groups_provider = groups_provider
        self._step_count = step_count
        self._on_fail_expanded = False
        p = step.params
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        # ROI
        roi = p.get("roi", {})
        self._roi = {
            "x": roi.get("x", 0),
            "y": roi.get("y", 0),
            "w": roi.get("w", 0),
            "h": roi.get("h", 0),
        }
        if "roi_coord" in roi:
            self._roi["roi_coord"] = roi["roi_coord"]
        z = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        self._roi_label = QLabel(T("summary.whole_window") if z else _fmt_roi(roi))
        self._roi_btn = QPushButton(T("step_form.detect_roi"))
        self._roi_btn.setToolTip(T("tooltip.roi_compare"))
        self._roi_btn.clicked.connect(self._pick_roi)
        roi_row = QWidget()
        rr = QHBoxLayout(roi_row)
        rr.setContentsMargins(0, 0, 0, 0)
        rr.addWidget(self._roi_label)
        rr.addWidget(self._roi_btn)
        form.addRow(T("step_form.detect_region"), roi_row)

        # Operator
        self._operator = _NoWheelCombo()
        for op in (">", "<", ">=", "<=", "==", "!="):
            self._operator.addItem(op, op)
        # 未知運算子保留原值，不得靜默換成第一項（D-3）
        _select_combo_keep_unknown(self._operator, p.get("operator", ">="))
        form.addRow(T("step_form.compare_mode"), self._operator)

        # Value
        self._value = _TrimDoubleSpin()
        self._value.setRange(-999999.0, 999999.0)
        # 15 位小數：Core 的比較是精確浮點比較，3 位會讓 1.23456 被四捨五入成
        # 1.235，使 "==" 運算子的判定結果改變（原本成立變成不成立）。
        self._value.setDecimals(15)
        # 無效值（null / NaN / ±Infinity）→ 顯示暫存安全值，但保存時保留 None，
        # 不可在此把 None 轉成 0.0（0.0 在 >= / > / != 之下會讓條件恆成立）。
        _raw_value = p.get("value", 0.0)
        _value_invalid = not _num_is_finite(_raw_value)
        self._value.setValue(0.0 if _value_invalid else float(_raw_value))
        self._value_raw = _RawValue(self._value, _raw_value)
        self._value_hint = QLabel(T("step_form.value_invalid"))
        self._value_hint.setStyleSheet("color: #e67e22;")
        self._value_hint.setVisible(_value_invalid)
        self._value.valueChanged.connect(self._on_value_changed)
        _value_row = QWidget()
        _vr = QHBoxLayout(_value_row)
        _vr.setContentsMargins(0, 0, 0, 0)
        _vr.addWidget(self._value)
        _vr.addWidget(self._value_hint)
        _vr.addStretch(1)
        form.addRow(T("step_form.value"), _value_row)

        # 數字格式（白話選項；自訂正規表達式收在進階區）
        self._number_format = _NoWheelCombo()
        for data, label_key, _regex, _hint_key in COMPARE_NUMBER_FORMATS:
            self._number_format.addItem(T(label_key), data)
        self._number_format.setToolTip(T("tooltip.number_format"))
        form.addRow(T("step_form.number_format"), self._number_format)

        self._fmt_hint = QLabel()
        self._fmt_hint.setWordWrap(True)
        self._fmt_hint.setStyleSheet("color: #888; font-size: 11px;")
        form.addRow(self._fmt_hint)

        # ── Advanced collapsible section ──
        self._toggle_btn = QPushButton(T("step_form.toggle_compare_collapsed"))
        self._toggle_btn.setFlat(True)
        self._toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_btn.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._toggle_btn.clicked.connect(self._toggle_advanced)
        form.addRow(self._toggle_btn)

        self._adv_container = QWidget()
        self._adv_container.setVisible(False)
        adv = QFormLayout(self._adv_container)
        adv.setContentsMargins(0, 0, 0, 0)
        self._of_form = adv

        self._pattern = QLineEdit()
        _raw_pattern = p.get("pattern", COMPARE_DEFAULT_PATTERN)
        # 舊規則的自訂正規表達式必須原樣保留（含空白）；非字串等異常值才回退預設。
        self._pattern.setText(
            _raw_pattern if isinstance(_raw_pattern, str) else COMPARE_DEFAULT_PATTERN
        )
        self._pattern.editingFinished.connect(self._validate_pattern)
        self._pattern.textEdited.connect(self._on_pattern_edited)
        self._pattern.setToolTip(T("step_form.regex_pattern_tooltip"))
        self._custom_edited = False
        self._custom_draft = ""
        self._pattern_error = QLabel(T("step_form.regex_invalid_hint"))
        self._pattern_error.setWordWrap(True)
        self._pattern_error.setStyleSheet("color: #E74C3C; font-size: 11px;")
        self._pattern_error.setVisible(False)
        adv.addRow(T("step_form.custom_regex"), self._pattern)
        adv.addRow("", self._pattern_error)

        # on_fail section (same as detect/match_image)
        self._of_action = _NoWheelCombo()
        self._of_action.addItem(T("step_form.of_skip_once"), "stop")
        self._of_action.addItem(T("step_form.of_skip_rule"), "advance")
        self._of_action.addItem(T("step_form.of_jump_step"), "skip")
        self._of_action.addItem(T("step_form.of_jump_rule"), "jump")
        self._of_action.addItem(T("step_form.of_key_continue"), "key")
        self._of_action.addItem(T("step_form.of_notify_stop"), "notify")
        self._of_action.setItemData(0, T("step_form.of_skip_once_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(1, T("step_form.of_skip_rule_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(2, T("step_form.of_jump_step_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(3, T("step_form.of_jump_rule_tip"), Qt.ItemDataRole.ToolTipRole)
        self._of_action.setItemData(
            4, T("step_form.of_key_continue_tip"), Qt.ItemDataRole.ToolTipRole
        )
        self._of_action.setItemData(
            5, T("step_form.of_notify_stop_tip"), Qt.ItemDataRole.ToolTipRole
        )
        raw_of = p.get("on_fail", "stop")
        default_notify_msg = ""
        default_notify_groups: list[str] = []
        of_act = raw_of.get("action", "stop") if isinstance(raw_of, dict) else raw_of
        if isinstance(raw_of, dict) and raw_of.get("action") == "notify":
            default_notify_msg = raw_of.get("message", "")
            default_notify_groups = raw_of.get("stop_groups", [])
        # 智能預設：未存過 stop_groups 時，先勾選本規則所在的群組
        if not default_notify_groups:
            own = _rule_own_group_id(self._exclude_rule_id, self._groups_provider)
            if own:
                default_notify_groups = [own]
        of_idx = self._of_action.findData(of_act)
        if of_idx >= 0:
            self._of_action.setCurrentIndex(of_idx)
        self._of_action.currentIndexChanged.connect(self._on_of_action_changed)
        adv.addRow(T("step_form.action"), self._of_action)

        self._of_fail_duration = _NoWheelDoubleSpin()
        self._of_fail_duration.setRange(0.0, 30.0)
        self._of_fail_duration.setSingleStep(0.5)
        self._of_fail_duration.setSuffix(T("step_form.of_skip_suffix"))
        self._of_fail_duration.setDecimals(1)
        default_duration = raw_of.get("fail_duration_sec", 0.0) if isinstance(raw_of, dict) else 0.0
        try:
            default_duration = float(default_duration)
        except (TypeError, ValueError):
            default_duration = 0.0
        self._of_fail_duration.setValue(default_duration)
        self._of_fail_duration.setToolTip(T("tooltip.fail_duration"))
        adv.addRow(T("step_form.fail_duration"), self._of_fail_duration)

        self._of_jump_combo = _NoWheelCombo()
        self._of_jump_combo.setMinimumWidth(200)
        target_id = raw_of.get("rule_id", "") if isinstance(raw_of, dict) else ""
        _populate_rule_combo(
            self._of_jump_combo,
            rules_provider() if rules_provider else [],
            groups_provider() if groups_provider else [],
            exclude_rule_id,
        )
        j_idx = self._of_jump_combo.findData(target_id)
        if j_idx >= 0:
            self._of_jump_combo.setCurrentIndex(j_idx)
        elif target_id:
            self._of_jump_combo.addItem(T("step_form.missing_rule", id=target_id), target_id)
            j_idx = self._of_jump_combo.count() - 1
            self._of_jump_combo.setCurrentIndex(max(j_idx, 0))
        jf = QWidget()
        jl = QHBoxLayout(jf)
        jl.setContentsMargins(0, 0, 0, 0)
        jl.addWidget(self._of_jump_combo)
        self._of_jump_row = jf
        adv.addRow("", self._of_jump_row)

        skip_to = (
            raw_of.get("skip_to", self._step_count)
            if isinstance(raw_of, dict)
            else self._step_count
        )
        self._of_skip_combo = _NoWheelCombo()
        self._populate_skip_combo(skip_to)
        self._of_skip_row = QWidget()
        skf = QHBoxLayout(self._of_skip_row)
        skf.setContentsMargins(0, 0, 0, 0)
        skf.addWidget(QLabel(T("step_form.skip_to")))
        skf.addWidget(self._of_skip_combo)
        skf.addStretch()
        adv.addRow("", self._of_skip_row)

        self._of_key = _make_key_combo()
        kv = raw_of.get("key", "") if isinstance(raw_of, dict) else ""
        k_idx = self._of_key.findData(kv)
        if k_idx >= 0:
            self._of_key.setCurrentIndex(k_idx)
        self._of_key_row = QWidget()
        kf = QHBoxLayout(self._of_key_row)
        kf.setContentsMargins(0, 0, 0, 0)
        kf.addWidget(self._of_key)
        adv.addRow("", self._of_key_row)

        # notify widgets
        self._of_notify_msg = QLineEdit()
        self._of_notify_msg.setPlaceholderText(
            _default_notify_preview(
                self._exclude_rule_id,
                self._rules_provider,
                self._groups_provider,
                default_notify_groups,
            )
        )
        adv.addRow(T("step_form.notify_message"), self._of_notify_msg)
        self._of_notify_msg.setText(default_notify_msg)
        self._of_notify_groups = _StopGroupsPicker(
            groups_provider=groups_provider,
            selected=default_notify_groups,
        )
        adv.addRow(T("step_form.stop_groups"), self._of_notify_groups)

        form.addRow(self._adv_container)

        self._on_of_action_changed()
        self._on_fail_container = self._adv_container
        # 由既有 pattern 回推選單選項；先設好再連線，初始化不會覆寫舊規則的值。
        _fmt_data = _compare_format_for_pattern(self._pattern.text())
        _fmt_idx = self._number_format.findData(_fmt_data)
        self._number_format.setCurrentIndex(_fmt_idx if _fmt_idx >= 0 else 0)
        self._number_format.currentIndexChanged.connect(self._on_number_format_changed)
        self._apply_number_format(expand=False)
        self._validate_pattern()

    def _on_pattern_edited(self, text):
        """手動編輯自訂格式 → 記住草稿，切換選項再切回來不會遺失。"""
        self._custom_edited = True
        self._custom_draft = text
        self._validate_pattern()

    def _on_number_format_changed(self, _idx=None):
        self._apply_number_format(expand=True)

    def _apply_number_format(self, *, expand: bool):
        data = self._number_format.currentData()
        preset = _COMPARE_FORMAT_REGEX.get(data)
        if preset is None:
            # 切回自訂：有手動編輯過的內容就還原，否則沿用目前欄位（上一個格式）
            if self._custom_edited and self._pattern.text() != self._custom_draft:
                self._pattern.setText(self._custom_draft)
        elif self._pattern.text() != preset:
            # 選常用格式＝明確把該格式的規則寫進欄位（可見、可再切回自訂微調）
            self._pattern.setText(preset)
        is_custom = preset is None
        _set_form_row_visible(self._of_form, self._pattern, is_custom)
        if is_custom:
            self._validate_pattern()
            if expand and not self._adv_container.isVisible():
                self._toggle_advanced()
        else:
            self._pattern.setStyleSheet("")
            self._pattern.setToolTip(T("step_form.regex_pattern_tooltip"))
            self._pattern_error.setVisible(False)
        self._fmt_hint.setText(T(_COMPARE_FORMAT_HINTS[data]))

    def _populate_skip_combo(self, current_skip_to: int):
        self._of_skip_combo.clear()
        self._of_skip_combo.addItem(T("step_form.this_rule_end"), self._step_count)
        start = self._idx + 2
        for i in range(start, self._step_count + 1):
            self._of_skip_combo.addItem(T("step_form.step_n", i=i), i - 1)
        if current_skip_to >= 0:
            idx_s = self._of_skip_combo.findData(current_skip_to)
            if idx_s >= 0:
                self._of_skip_combo.setCurrentIndex(idx_s)

    def save(self):
        self._step.params["roi"] = {
            "x": self._roi.get("x", 0),
            "y": self._roi.get("y", 0),
            "w": self._roi.get("w", 0),
            "h": self._roi.get("h", 0),
        }
        if "roi_coord" in self._roi:
            self._step.params["roi"]["roi_coord"] = self._roi["roi_coord"]
        self._step.params["operator"] = self._operator.currentData()
        self._step.params["value"] = self._value_raw.value()
        # 原樣寫回（含空白）：舊規則的自訂正規表達式不得因開表單／存檔被改寫。
        self._step.params["pattern"] = self._pattern.text()
        action = self._of_action.currentData()
        fail_duration = self._of_fail_duration.value()
        if action == "stop":
            if fail_duration > 0:
                self._step.params["on_fail"] = {
                    "action": "stop",
                    "fail_duration_sec": fail_duration,
                }
            else:
                self._step.params["on_fail"] = "stop"
        elif action == "skip":
            self._step.params["on_fail"] = {
                "action": "skip",
                "skip_to": self._of_skip_combo.currentData() or 0,
                "fail_duration_sec": fail_duration,
            }
        elif action == "jump":
            self._step.params["on_fail"] = {
                "action": "jump",
                "rule_id": self._of_jump_combo.currentData() or "",
                "fail_duration_sec": fail_duration,
            }
        elif action == "key":
            self._step.params["on_fail"] = {
                "action": "key",
                "key": self._of_key.currentData() or self._of_key.currentText(),
                "fail_duration_sec": fail_duration,
            }
        elif action == "notify":
            selected_ids = self._of_notify_groups.selected_ids()
            self._step.params["on_fail"] = {
                "action": "notify",
                "message": self._of_notify_msg.text().strip(),
                "stop_groups": selected_ids,
                "fail_duration_sec": fail_duration,
            }
        elif action == "advance":
            self._step.params["on_fail"] = {
                "action": "advance",
                "fail_duration_sec": fail_duration,
            }

    def _pick_roi(self):
        if not self._roi_cb:
            return
        result = self._roi_cb()
        if result:
            self._roi = dict(result)
            z = all(v == 0 for v in self._roi.values())
            self._roi_label.setText(T("summary.whole_window") if z else _fmt_roi(self._roi))
            self.save()
            self._list.steps_changed.emit()

    def _toggle_advanced(self):
        expanded = self._adv_container.isVisible()
        self._adv_container.setVisible(not expanded)
        self._toggle_btn.setText(
            T("step_form.toggle_compare_expanded")
            if not expanded
            else T("step_form.toggle_compare_collapsed")
        )

    def _validate_pattern(self):
        """自訂格式即時驗證：紅框＋白話錯誤；不擋存檔、不改寫使用者輸入。"""
        import re as _re

        try:
            _re.compile(self._pattern.text())
            valid = True
        except _re.error:
            valid = False
        self._pattern.setStyleSheet("" if valid else "border: 1px solid #E74C3C;")
        self._pattern.setToolTip(
            T("step_form.regex_pattern_tooltip") if valid else T("tooltip.invalid_regex")
        )
        self._pattern_error.setVisible(not valid and self._number_format.currentData() == "custom")

    def _on_of_action_changed(self, idx=None):
        action = self._of_action.currentData()
        self._of_skip_row.setVisible(action == "skip")
        self._of_jump_row.setVisible(action == "jump")
        self._of_key_row.setVisible(action == "key")
        is_notify = action == "notify"
        _set_form_row_visible(self._of_form, self._of_notify_msg, is_notify)
        _set_form_row_visible(self._of_form, self._of_notify_groups, is_notify)

    def _on_value_changed(self, *_args):
        """使用者主動改過比較數值 → 隱藏「數值無效」提示。"""
        if self._value_raw.dirty:
            self._value_hint.setVisible(False)


class _SumStepForm(QWidget):
    def __init__(self, parent_list, step, idx, roi_cb):
        super().__init__()
        self._list = parent_list
        self._step = step
        self._idx = idx
        self._roi_cb = roi_cb
        p = step.params
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        # ── 1. 加總區域 ──
        roi = p.get("roi", {})
        self._roi = {
            "x": roi.get("x", 0),
            "y": roi.get("y", 0),
            "w": roi.get("w", 0),
            "h": roi.get("h", 0),
        }
        if "roi_coord" in roi:
            self._roi["roi_coord"] = roi["roi_coord"]
        roi_empty = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        self._roi_label = QLabel(T("summary.not_set") if roi_empty else _fmt_roi(roi))
        self._roi_btn = QPushButton(T("step_form.detect_roi"))
        self._roi_btn.setToolTip(T("tooltip.sum_roi"))
        self._roi_btn.clicked.connect(self._pick_roi)
        roi_row = QWidget()
        rr = QHBoxLayout(roi_row)
        rr.setContentsMargins(0, 0, 0, 0)
        rr.addWidget(self._roi_label)
        rr.addWidget(self._roi_btn)
        form.addRow(T("step_form.sum_region"), roi_row)

        self._roi_warn = QLabel(T("step_form.sum_roi_warn"))
        self._roi_warn.setWordWrap(True)
        self._roi_warn.setStyleSheet("color: #e67e22;")
        self._roi_warn.setVisible(roi_empty)
        form.addRow(self._roi_warn)

        hint = QLabel(T("step_form.sum_hint"))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888; font-size: 11px;")
        form.addRow(hint)

        # ── 2. 閘門開關 ──
        self._gate = QCheckBox(T("step_form.sum_gate_toggle"))
        self._gate.setChecked(bool(p.get("gate")))
        form.addRow(self._gate)
        self._gate_hint = QLabel()
        self._gate_hint.setWordWrap(True)
        self._gate_hint.setStyleSheet("color: #888; font-size: 11px;")
        form.addRow(self._gate_hint)

        # ── 3~5. 閘門設定（只在開啟時顯示）──
        self._gate_box = QWidget()
        gf = QFormLayout(self._gate_box)
        gf.setContentsMargins(0, 0, 0, 0)

        self._op = _NoWheelCombo()
        for op_key, label_key in _SUM_OP_LABEL_KEYS.items():
            self._op.addItem(T(label_key), op_key)
        cur_op = str(p.get("operator", ">="))
        op_idx = self._op.findData(cur_op)
        if op_idx < 0:
            # 未知運算子保留原值，不靜默換成第一項（與 compare 一致）
            self._op.addItem(cur_op, cur_op)
            op_idx = self._op.count() - 1
        self._op.setCurrentIndex(op_idx)

        self._value = _NoWheelSpin()
        self._value.setRange(0, 999_999_999)
        self._value.setGroupSeparatorShown(True)
        raw_value = p.get("value", 100)
        self._value.setValue(int(raw_value) if _num_is_finite(raw_value) else 100)
        cond_row = QWidget()
        ch = QHBoxLayout(cond_row)
        ch.setContentsMargins(0, 0, 0, 0)
        ch.addWidget(self._op)
        ch.addWidget(self._value)
        ch.addStretch(1)
        gf.addRow(T("step_form.sum_gate_condition"), cond_row)

        self._wait = _NoWheelCombo()
        for sec, label_key in (
            (2, "step_form.sum_wait_short"),
            (5, "step_form.sum_wait_medium"),
            (10, "step_form.sum_wait_long"),
        ):
            self._wait.addItem(T(label_key), sec)
        raw_wait = p.get("gate_timeout_sec", 5)
        try:
            raw_wait = float(raw_wait)
        except (TypeError, ValueError):
            raw_wait = 5.0
        nearest = min((2, 5, 10), key=lambda s: abs(s - raw_wait))
        self._wait.setCurrentIndex(self._wait.findData(nearest))
        gf.addRow(T("step_form.sum_wait"), self._wait)

        self._fail = _NoWheelCombo()
        self._fail.addItem(T("step_form.sum_fail_stop"), "stop")
        self._fail.addItem(T("step_form.sum_fail_advance"), "advance")
        self._fail.addItem(T("step_form.sum_fail_notify"), "notify")
        raw_of = p.get("on_fail", "stop")
        cur_action = raw_of.get("action", "stop") if isinstance(raw_of, dict) else raw_of
        fail_idx = self._fail.findData(cur_action)
        self._fail.setCurrentIndex(fail_idx if fail_idx >= 0 else 0)
        gf.addRow(T("step_form.sum_fail"), self._fail)

        gate_hint = QLabel(T("step_form.sum_gate_hint"))
        gate_hint.setWordWrap(True)
        gate_hint.setStyleSheet("color: #888; font-size: 11px;")
        gf.addRow(gate_hint)
        neg_hint = QLabel(T("step_form.sum_neg_hint"))
        neg_hint.setWordWrap(True)
        neg_hint.setStyleSheet("color: #888; font-size: 11px;")
        gf.addRow(neg_hint)

        form.addRow(self._gate_box)
        self._gate.toggled.connect(self._on_gate_toggled)
        self._on_gate_toggled(self._gate.isChecked(), save=False)

    def _on_gate_toggled(self, checked, save=True):
        self._gate_box.setVisible(bool(checked))
        self._gate_hint.setText(
            T("step_form.sum_gate_on_hint") if checked else T("step_form.sum_gate_off_hint")
        )
        if save:
            self.save()

    def _pick_roi(self):
        if not self._roi_cb:
            return
        result = self._roi_cb()
        if result:
            self._roi = dict(result)
            z = all(v == 0 for v in self._roi.values())
            self._roi_label.setText(T("summary.not_set") if z else _fmt_roi(self._roi))
            self._roi_warn.setVisible(z)
            self.save()
            self._list.steps_changed.emit()

    def save(self):
        self._step.params["roi"] = {
            "x": self._roi.get("x", 0),
            "y": self._roi.get("y", 0),
            "w": self._roi.get("w", 0),
            "h": self._roi.get("h", 0),
        }
        if "roi_coord" in self._roi:
            self._step.params["roi"]["roi_coord"] = self._roi["roi_coord"]
        if not self._gate.isChecked():
            # 閘門關閉：移除所有閘門參數，維持 ADR-0006 的相容形狀
            for key in ("gate", "operator", "value", "gate_timeout_sec", "on_fail"):
                self._step.params.pop(key, None)
            return
        self._step.params["gate"] = True
        self._step.params["operator"] = self._op.currentData()
        self._step.params["value"] = float(self._value.value())
        self._step.params["gate_timeout_sec"] = float(self._wait.currentData())
        action = self._fail.currentData()
        if action == "notify":
            self._step.params["on_fail"] = {
                "action": "notify",
                "message": "",
                "stop_groups": [],
            }
        elif action == "advance":
            self._step.params["on_fail"] = {"action": "advance"}
        else:
            self._step.params["on_fail"] = "stop"


class _KeyStepForm(QWidget):
    def __init__(
        self,
        parent_list,
        step,
        idx,
        roi_cb=None,
        capture_cb=None,
        window_title_cb=None,
        groups_provider=None,
        rules_provider=None,
        task_path_cb=None,
        exclude_rule_id="",
        step_count=0,
    ):
        super().__init__()
        self._list = parent_list
        self._step = step
        self._idx = idx
        self._step_count = step_count
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        self._key = _make_key_combo()
        k = step.params.get("key", "")
        self._orig_key = k
        k_idx = self._key.findData(k)
        if k_idx < 0 and isinstance(k, str) and k:
            # 大小寫不同的同一個鍵（例如既有資料 "numpad5" 對應下拉的 "Numpad5"）：
            # 必須選中對應項目，否則會落到第一項，存檔時原值就被清空（D-1）。
            for i in range(self._key.count()):
                data = self._key.itemData(i)
                if isinstance(data, str) and data.lower() == k.lower():
                    k_idx = i
                    break
        if k_idx >= 0:
            self._key.setCurrentIndex(k_idx)
        form.addRow(T("step_form.key_label"), self._key)

        self._hold_ms = _NoWheelSpin()
        self._hold_ms.setRange(0, 60000)
        self._hold_ms.setSuffix(" ms")
        self._hold_ms.setValue(step.params.get("hold_ms", 0))
        self._hold_ms.setToolTip(T("tooltip.hold_ms"))
        form.addRow(T("step_form.hold_label"), self._hold_ms)

        self._after_delay = _NoWheelSpin()
        self._after_delay.setRange(0, 60000)
        self._after_delay.setSuffix(" ms")
        # 超出 GUI 上限但 Core 合法的既有值（after_delay_ms=120000）：未編輯時保留原值
        _raw_after_delay = step.params.get("after_delay_ms", 0)
        self._after_delay_raw = _bind_raw_value(
            self._after_delay, _raw_after_delay, _num_to_int(_raw_after_delay, 0)
        )
        self._after_delay.setToolTip(T("tooltip.after_delay"))
        form.addRow(T("step_form.after_delay_label"), self._after_delay)
        self._verify = _VerifyWidget(
            self._list,
            self._step,
            roi_cb=roi_cb,
            capture_cb=capture_cb,
            window_title_cb=window_title_cb,
            groups_provider=groups_provider,
            rules_provider=rules_provider,
            task_path_cb=task_path_cb,
            exclude_rule_id=exclude_rule_id,
            step_idx=self._idx,
            step_count=self._step_count,
        )
        form.addRow(self._verify)

    def save(self):
        cur = self._key.currentData() or self._key.currentText()
        orig = self._orig_key
        # 只是大小寫不同、其實是同一個鍵 → 保留使用者原本的寫法，不改動既有資料。
        if (
            isinstance(cur, str)
            and isinstance(orig, str)
            and orig
            and cur != orig
            and cur.lower() == orig.lower()
        ):
            cur = orig
        self._step.params["key"] = cur
        self._step.params["hold_ms"] = self._hold_ms.value()
        self._step.params["after_delay_ms"] = self._after_delay_raw.value()
        try:
            self._verify.save()
        except Exception:
            pass


class _TypeTextStepForm(QWidget):
    def __init__(
        self,
        parent_list,
        step,
        idx,
        roi_cb=None,
        capture_cb=None,
        window_title_cb=None,
        groups_provider=None,
        rules_provider=None,
        task_path_cb=None,
        exclude_rule_id="",
        step_count=0,
    ):
        super().__init__()
        self._list = parent_list
        self._step = step
        self._idx = idx
        self._step_count = step_count
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        self._text = QLineEdit()
        _raw_text = step.params.get("text", "")
        self._text.setText(_raw_text if isinstance(_raw_text, str) else "")
        self._text.setToolTip(T("step_form.type_text_hint"))
        form.addRow(T("step_form.type_text_label"), self._text)

        self._after_delay = _NoWheelSpin()
        self._after_delay.setRange(0, 60000)
        self._after_delay.setSuffix(" ms")
        _raw_after_delay = step.params.get("after_delay_ms", 0)
        self._after_delay_raw = _bind_raw_value(
            self._after_delay, _raw_after_delay, _num_to_int(_raw_after_delay, 0)
        )
        self._after_delay.setToolTip(T("tooltip.after_delay"))
        form.addRow(T("step_form.after_delay_label"), self._after_delay)

        self._verify = _VerifyWidget(
            self._list,
            self._step,
            roi_cb=roi_cb,
            capture_cb=capture_cb,
            window_title_cb=window_title_cb,
            groups_provider=groups_provider,
            rules_provider=rules_provider,
            task_path_cb=task_path_cb,
            exclude_rule_id=exclude_rule_id,
            step_idx=self._idx,
            step_count=self._step_count,
        )
        form.addRow(self._verify)

    def save(self):
        self._step.params["text"] = self._text.text()
        self._step.params["after_delay_ms"] = self._after_delay_raw.value()
        try:
            self._verify.save()
        except Exception:
            pass


_COLOR_LEVEL_PRESETS = (15.0, 55.0, 90.0)


class _OnFailEditor(QWidget):
    """共用「不符合時做什麼（on_fail）」編輯器：可收合，save() 寫回 params["on_fail"]。

    選項與存檔格式和圖片比對／文字偵測的 on_fail 區塊一致（stop/advance/skip/jump/key/notify）。
    """

    def __init__(
        self,
        step,
        idx,
        step_count,
        rules_provider=None,
        exclude_rule_id="",
        groups_provider=None,
        parent=None,
    ):
        super().__init__(parent)
        self._step = step
        self._idx = idx
        self._step_count = step_count
        self._rules_provider = rules_provider
        self._exclude_rule_id = exclude_rule_id
        self._groups_provider = groups_provider
        p = step.params

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(4)

        self._expanded = False
        self._toggle_btn = QPushButton(T("step_form.toggle_fail_collapsed"))
        self._toggle_btn.setFlat(True)
        self._toggle_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle_btn.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._toggle_btn.clicked.connect(self._toggle)
        outer.addWidget(self._toggle_btn)

        self._container = QWidget()
        self._container.setVisible(False)
        of_form = QFormLayout(self._container)
        of_form.setContentsMargins(0, 0, 0, 0)
        self._form = of_form
        outer.addWidget(self._container)

        self._action = _NoWheelCombo()
        self._action.addItem(T("step_form.of_skip_once"), "stop")
        self._action.addItem(T("step_form.of_skip_rule"), "advance")
        self._action.addItem(T("step_form.of_jump_step"), "skip")
        self._action.addItem(T("step_form.of_jump_rule"), "jump")
        self._action.addItem(T("step_form.of_key_continue"), "key")
        self._action.addItem(T("step_form.of_notify_stop"), "notify")
        for _i, _tip_key in enumerate(
            (
                "step_form.of_skip_once_tip",
                "step_form.of_skip_rule_tip",
                "step_form.of_jump_step_tip",
                "step_form.of_jump_rule_tip",
                "step_form.of_key_continue_tip",
                "step_form.of_notify_stop_tip",
            )
        ):
            self._action.setItemData(_i, T(_tip_key), Qt.ItemDataRole.ToolTipRole)

        raw_of = p.get("on_fail", "stop")
        default_notify_msg = ""
        default_notify_groups: list[str] = []
        if isinstance(raw_of, dict):
            of_act = raw_of.get("action", "stop")
            if of_act == "notify":
                default_notify_msg = raw_of.get("message", "")
                default_notify_groups = raw_of.get("stop_groups", [])
        else:
            of_act = raw_of
        if not default_notify_groups:
            own = _rule_own_group_id(self._exclude_rule_id, self._groups_provider)
            if own:
                default_notify_groups = [own]
        idx_of = self._action.findData(of_act)
        if idx_of >= 0:
            self._action.setCurrentIndex(idx_of)
        self._action.currentIndexChanged.connect(self._on_action_changed)
        of_form.addRow(T("step_form.action"), self._action)

        self._fail_duration = _NoWheelDoubleSpin()
        self._fail_duration.setRange(0.0, 30.0)
        self._fail_duration.setSingleStep(0.5)
        self._fail_duration.setSuffix(T("step_form.of_skip_suffix"))
        self._fail_duration.setDecimals(1)
        default_duration = raw_of.get("fail_duration_sec", 0.0) if isinstance(raw_of, dict) else 0.0
        try:
            default_duration = float(default_duration)
        except (TypeError, ValueError):
            default_duration = 0.0
        self._fail_duration.setValue(default_duration)
        of_form.addRow(T("step_form.fail_duration"), self._fail_duration)

        self._skip_row = QWidget()
        sf = QHBoxLayout(self._skip_row)
        sf.setContentsMargins(0, 0, 0, 0)
        self._skip_combo = _NoWheelCombo()
        self._skip_combo.addItem(T("step_form.this_rule_end"), self._step_count)
        start = self._idx + 2  # 1-based, after current
        for i in range(start, self._step_count + 1):
            self._skip_combo.addItem(T("step_form.step_n", i=i), i - 1)
        if isinstance(raw_of, dict) and raw_of.get("skip_to", -1) >= 0:
            idx_s = self._skip_combo.findData(raw_of.get("skip_to"))
            if idx_s >= 0:
                self._skip_combo.setCurrentIndex(idx_s)
        sf.addWidget(QLabel(T("step_form.skip_to")))
        sf.addWidget(self._skip_combo)
        sf.addStretch()
        of_form.addRow("", self._skip_row)

        self._jump_row = QWidget()
        jf = QHBoxLayout(self._jump_row)
        jf.setContentsMargins(0, 0, 0, 0)
        self._jump_combo = _NoWheelCombo()
        _populate_rule_combo(
            self._jump_combo,
            rules_provider() if rules_provider else [],
            groups_provider() if groups_provider else [],
            self._exclude_rule_id,
        )
        if isinstance(raw_of, dict) and raw_of.get("action") == "jump":
            target_id = raw_of.get("rule_id", "")
            j_idx = self._jump_combo.findData(target_id)
            if j_idx < 0 and target_id:
                self._jump_combo.addItem(T("step_form.unknown_rule", id=target_id), target_id)
                j_idx = self._jump_combo.count() - 1
            self._jump_combo.setCurrentIndex(max(j_idx, 0))
        jf.addWidget(QLabel(T("step_form.skip_to")))
        jf.addWidget(self._jump_combo)
        jf.addStretch()
        of_form.addRow("", self._jump_row)

        self._key = _make_key_combo()
        if isinstance(raw_of, dict) and raw_of.get("action") == "key":
            k_idx = self._key.findData(raw_of.get("key", ""))
            if k_idx >= 0:
                self._key.setCurrentIndex(k_idx)
        self._key_row = QWidget()
        kf = QHBoxLayout(self._key_row)
        kf.setContentsMargins(0, 0, 0, 0)
        kf.addWidget(QLabel(T("step_form.press_key")))
        kf.addWidget(self._key)
        kf.addWidget(QLabel(T("step_form.then_continue")))
        kf.addStretch()
        of_form.addRow("", self._key_row)

        self._notify_msg = QLineEdit()
        self._notify_msg.setPlaceholderText(
            _default_notify_preview(
                self._exclude_rule_id,
                self._rules_provider,
                self._groups_provider,
                default_notify_groups,
            )
        )
        self._notify_msg.setText(default_notify_msg)
        of_form.addRow(T("step_form.notify_message"), self._notify_msg)
        self._notify_groups = _StopGroupsPicker(
            groups_provider=groups_provider,
            selected=default_notify_groups,
        )
        of_form.addRow(T("step_form.stop_groups"), self._notify_groups)
        self._on_action_changed()

    def _toggle(self):
        self._expanded = not self._expanded
        self._container.setVisible(self._expanded)
        self._toggle_btn.setText(
            T("step_form.toggle_fail_expanded")
            if self._expanded
            else T("step_form.toggle_fail_collapsed")
        )

    def _on_action_changed(self, _idx=None):
        action = self._action.currentData()
        self._skip_row.setVisible(action == "skip")
        self._jump_row.setVisible(action == "jump")
        self._key_row.setVisible(action == "key")
        is_notify = action == "notify"
        _set_form_row_visible(self._form, self._notify_msg, is_notify)
        _set_form_row_visible(self._form, self._notify_groups, is_notify)

    def save(self):
        p = self._step.params
        action = self._action.currentData()
        fail_duration = self._fail_duration.value()
        if action == "stop":
            if fail_duration > 0:
                p["on_fail"] = {"action": "stop", "fail_duration_sec": fail_duration}
            else:
                p["on_fail"] = "stop"
        elif action == "skip":
            p["on_fail"] = {
                "action": "skip",
                "skip_to": self._skip_combo.currentData() or 0,
                "fail_duration_sec": fail_duration,
            }
        elif action == "jump":
            p["on_fail"] = {
                "action": "jump",
                "rule_id": self._jump_combo.currentData() or "",
                "fail_duration_sec": fail_duration,
            }
        elif action == "key":
            p["on_fail"] = {
                "action": "key",
                "key": self._key.currentData() or self._key.currentText(),
                "fail_duration_sec": fail_duration,
            }
        elif action == "advance":
            p["on_fail"] = {"action": "advance", "fail_duration_sec": fail_duration}
        elif action == "notify":
            p["on_fail"] = {
                "action": "notify",
                "message": self._notify_msg.text().strip(),
                "stop_groups": self._notify_groups.selected_ids(),
                "fail_duration_sec": fail_duration,
            }


class _ColorDetectStepForm(QWidget):
    """顏色偵測表單（區域／單點 × 正向／反向條件），含「不符合時做什麼」編輯器。"""

    def __init__(
        self,
        parent_list,
        step,
        idx,
        roi_cb,
        rules_provider=None,
        exclude_rule_id="",
        groups_provider=None,
        step_count=0,
    ):
        super().__init__(parent_list)
        self._list = parent_list
        self._step = step
        self._idx = idx
        self._step_count = step_count
        self._roi_cb = roi_cb
        self._rules_provider = rules_provider
        self._exclude_rule_id = exclude_rule_id
        self._groups_provider = groups_provider
        p = step.params
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        self._mode = p.get("mode", "region")
        if self._mode not in ("region", "point"):
            self._mode = "region"
        _point = p.get("point") if isinstance(p.get("point"), dict) else {}
        self._point = {"x": _point.get("x", 0), "y": _point.get("y", 0)}
        if "roi_coord" in _point:
            self._point["roi_coord"] = _point["roi_coord"]

        self._mode_combo = _NoWheelCombo()
        self._mode_combo.addItem(T("step_form.color_mode_region"), "region")
        self._mode_combo.addItem(T("step_form.color_mode_point"), "point")
        _idx = self._mode_combo.findData(self._mode)
        self._mode_combo.setCurrentIndex(_idx if _idx >= 0 else 0)
        form.addRow(T("step_form.color_detect_mode"), self._mode_combo)

        roi = p.get("roi", {}) if isinstance(p.get("roi", {}), dict) else {}
        self._roi = {
            "x": roi.get("x", 0),
            "y": roi.get("y", 0),
            "w": roi.get("w", 0),
            "h": roi.get("h", 0),
        }
        if "roi_coord" in roi:
            self._roi["roi_coord"] = roi["roi_coord"]
        zero = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        self._roi_label = QLabel(T("summary.whole_window") if zero else _fmt_roi(roi))
        self._roi_btn = QPushButton(T("step_form.detect_roi"))
        self._roi_btn.setToolTip(T("tooltip.roi"))
        if roi_cb:
            self._roi_btn.clicked.connect(self._pick_roi)
        roi_row = QWidget()
        rr = QHBoxLayout(roi_row)
        rr.setContentsMargins(0, 0, 0, 0)
        rr.addWidget(self._roi_label)
        rr.addWidget(self._roi_btn)
        form.addRow(T("step_form.detect_region"), roi_row)
        self._roi_row = roi_row
        self._roi_row_label = form.labelForField(roi_row)

        _raw_color = p.get("color", "#FF0000")
        self._color_edit = QLineEdit(_raw_color if isinstance(_raw_color, str) else "")
        self._color_edit.setToolTip(T("step_form.color_detect_hint"))
        self._color_edit.textChanged.connect(self._apply_color_preview)
        # 手動輸入色碼也要存檔（只靠選色流程存檔會漏掉手打/貼上的情境）
        self._color_edit.editingFinished.connect(self._on_color_edited)
        self._swatch = QPushButton()
        self._swatch.setFixedWidth(36)
        self._swatch.setToolTip(T("step_form.color_detect_pick"))
        self._swatch.clicked.connect(self._pick_color)
        self._screen_pick_btn = QPushButton(T("step_form.color_detect_pick_screen"))
        self._screen_pick_btn.setToolTip(T("step_form.color_detect_pick_screen.tooltip"))
        self._screen_pick_btn.clicked.connect(self._pick_color_from_screen)
        color_row = QWidget()
        cr = QHBoxLayout(color_row)
        cr.setContentsMargins(0, 0, 0, 0)
        cr.addWidget(self._swatch)
        cr.addWidget(self._color_edit)
        cr.addWidget(self._screen_pick_btn)
        form.addRow(T("step_form.color_detect_color"), color_row)
        self._apply_color_preview()

        # 條件方向：正向（看到顏色就通過）／反向（顏色不足或消失才通過）
        self._expect = p.get("expect", "present")
        if self._expect not in ("present", "absent"):
            self._expect = "present"
        self._expect_combo = _NoWheelCombo()
        self._expect_combo.addItem(T("step_form.color_expect_present"), "present")
        self._expect_combo.addItem(T("step_form.color_expect_absent"), "absent")
        self._expect_combo.setCurrentIndex(1 if self._expect == "absent" else 0)
        self._expect_combo.setToolTip(T("step_form.color_expect_tooltip"))
        form.addRow(T("step_form.color_expect_label"), self._expect_combo)

        self._tolerance = _NoWheelSpin()
        self._tolerance.setRange(0, 255)
        try:
            self._tolerance.setValue(int(p.get("tolerance", 40)))
        except (TypeError, ValueError):
            self._tolerance.setValue(40)
        self._tolerance.setToolTip(T("step_form.color_tolerance_example"))
        self._tolerance.editingFinished.connect(self._on_tolerance_edited)

        # 門檻只有一個入口：白話程度下拉（每項自帶數字）＋選「自訂」才出現的數字框。
        # 不再另設獨立的數字欄位，避免兩個入口各改各的、顯示互相矛盾。
        self._min_percent = _NoWheelDoubleSpin()
        self._min_percent.setRange(0.0, 100.0)
        self._min_percent.setDecimals(1)
        self._min_percent.setSuffix("%")
        try:
            self._min_percent.setValue(float(p.get("min_percent", 50)))
        except (TypeError, ValueError):
            self._min_percent.setValue(50.0)
        self._min_percent.setToolTip(T("step_form.color_custom_tooltip"))
        self._min_percent.editingFinished.connect(self._on_custom_percent_edited)

        self._level_combo = _NoWheelCombo()
        for _preset in _COLOR_LEVEL_PRESETS:
            self._level_combo.addItem("", _preset)
        self._level_combo.addItem("", "custom")
        self._level_row = QWidget()
        _lr = QHBoxLayout(self._level_row)
        _lr.setContentsMargins(0, 0, 0, 0)
        _lr.addWidget(self._level_combo, 1)
        _lr.addWidget(self._min_percent)
        form.addRow(T("step_form.color_level_label"), self._level_row)
        self._level_combo_label = form.labelForField(self._level_row)

        # 微調（只剩容差）預設收合：普通使用者不需要懂
        self._tuning_expanded = False
        self._tuning_toggle = QPushButton(T("step_form.color_detect_tuning"))
        self._tuning_toggle.setFlat(True)
        self._tuning_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._tuning_toggle.setStyleSheet(
            "QPushButton { text-align: left; border: none; color: #888; }"
        )
        self._tuning_toggle.clicked.connect(self._toggle_tuning)
        form.addRow(self._tuning_toggle)
        self._tuning_box = QWidget()
        self._tuning_box.setVisible(False)
        tuning_form = QFormLayout(self._tuning_box)
        tuning_form.setContentsMargins(0, 0, 0, 0)
        tuning_form.addRow(T("step_form.color_tolerance"), self._tolerance)
        form.addRow(self._tuning_box)

        self._point_label = QLabel(self._fmt_point_label())
        form.addRow(T("step_form.color_detect_point"), self._point_label)
        self._point_row_label = form.labelForField(self._point_label)

        self._after_delay = _NoWheelSpin()
        self._after_delay.setRange(0, 60000)
        self._after_delay.setSingleStep(100)
        self._after_delay.setSuffix(" ms")
        _raw_after_delay = p.get("after_delay_ms", 0)
        self._after_delay_raw = _bind_raw_value(
            self._after_delay, _raw_after_delay, _num_to_int(_raw_after_delay, 0)
        )
        self._after_delay.setToolTip(T("tooltip.detect_after_delay"))
        form.addRow(T("step_form.detect_after_delay_label"), self._after_delay)

        self._on_fail_editor = _OnFailEditor(
            step,
            idx,
            step_count,
            rules_provider=rules_provider,
            exclude_rule_id=exclude_rule_id,
            groups_provider=groups_provider,
        )
        form.addRow(self._on_fail_editor)

        hint = QLabel(T("step_form.color_detect_hint"))
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #888; font-size: 11px;")
        form.addRow(hint)
        self._relabel_levels()
        self._apply_mode_visibility()
        self._mode_combo.currentIndexChanged.connect(self._on_mode_changed)
        self._level_combo.currentIndexChanged.connect(self._on_level_changed)
        self._expect_combo.currentIndexChanged.connect(self._on_expect_changed)

    def _valid_color_text(self) -> str:
        t = self._color_edit.text().strip()
        return t if re.fullmatch(r"#[0-9A-Fa-f]{6}", t) else ""

    def _apply_color_preview(self):
        valid = self._valid_color_text()
        self._swatch.setStyleSheet(f"background: {valid if valid else '#888888'};")

    def _on_color_edited(self):
        """手動輸入/貼上色碼後存檔並刷新步驟摘要。"""
        self.save()
        self._list.steps_changed.emit()

    def _pick_color(self):
        from PyQt6.QtWidgets import QColorDialog

        current = QColor(self._valid_color_text() or "#FF0000")
        chosen = QColorDialog.getColor(current, self, T("step_form.color_detect_color"))
        if chosen.isValid():
            self._color_edit.setText(chosen.name().upper())
            self._apply_color_preview()

    def _pick_color_from_screen(self):
        win = self.window()
        combo = getattr(win, "_window_combo", None)
        title = combo.currentText() if combo else ""
        status = getattr(win, "_status_bar", None)

        def _msg(text):
            if status is not None:
                status.showMessage(text, 6000)

        if self._mode == "point" and not title:
            _msg(T("step_form.color_detect_point_needs_window"))
            return
        if title:
            img = self._capture_snapshot(title)
            if img is not None and img.size != 0:
                result = self._open_dialog(img, title)
                if result is None:
                    return  # 使用者取消：不動作、不另開視窗
                self._apply_pick_result(result, title, img.shape[1], img.shape[0])
                return
            _msg(T("step_form.color_detect_capture_failed"))
            if self._mode == "point":
                return
        # 區域模式且沒選視窗/擷取失敗 → 全螢幕取色器
        rect = self._roi_screen_rect()
        rgb = _color_eyedropper_mod.pick_color_from_screen(
            self.window(), roi_screen_rect=rect, tolerance=self._tolerance.value()
        )
        if rgb:
            self._color_edit.setText(_color_eyedropper_mod.to_hex(rgb))
            self._apply_color_preview()
            self.save()
            self._list.steps_changed.emit()

    def _open_dialog(self, img, title: str):
        h, w = img.shape[:2]
        roi_px = self._roi_image_rect(title, w, h) if self._mode == "region" else None
        return _roi_color_pick_mod.pick_roi_color_dialog(
            self.window(),
            img,
            roi_px,
            tolerance=self._tolerance.value(),
            color_hex=self._valid_color_text(),
            min_percent=self._min_percent.value(),
            mode=self._mode,
            recapture_cb=lambda: self._capture_snapshot(title),
            expect=self._expect,
        )

    def _apply_pick_result(self, result: dict, title: str, img_w: int, img_h: int):
        self._color_edit.setText(result["color"])
        self._tolerance.setValue(int(result["tolerance"]))
        if self._mode == "point":
            px, py = result["point_px"]
            self._point = self._point_to_ratio(title, px, py, img_w, img_h)
            self._point_label.setText(self._fmt_point_label())
        else:
            self._min_percent.setValue(float(result["min_percent"]))
        self._apply_color_preview()
        self.save()
        self._list.steps_changed.emit()

    def _point_to_ratio(self, title: str, px: int, py: int, img_w: int, img_h: int) -> dict:
        """快照像素座標 → 視窗比例座標（client 優先，失敗退全視窗比例）。"""
        client_rect = get_client_rect_for_image(title, img_w, img_h) if title else None
        if client_rect:
            cx, cy, client_w, client_h = client_rect
        else:
            chrome = get_window_client_offset(title) or (0, 0)
            cx, cy = chrome
            wr = get_window_rect(title)
            client_w = (wr["w"] - 2 * cx) if wr else img_w
            client_h = (wr["h"] - 2 * cy) if wr else img_h
        if client_w <= 0 or client_h <= 0:
            return {"x": px / max(1, img_w), "y": py / max(1, img_h)}
        return {
            "x": max(0.0, min(1.0, (px - cx) / client_w)),
            "y": max(0.0, min(1.0, (py - cy) / client_h)),
            "roi_coord": "client",
        }

    def _fmt_point_label(self) -> str:
        x, y = self._point.get("x", 0), self._point.get("y", 0)
        if not x and not y:
            return T("step_form.color_detect_point_none")
        return f"({x * 100:.1f}%, {y * 100:.1f}%)"

    def _apply_mode_visibility(self):
        region = self._mode == "region"
        self._roi_row.setVisible(region)
        if self._roi_row_label is not None:
            self._roi_row_label.setVisible(region)
        self._level_row.setVisible(region)
        if self._level_combo_label is not None:
            self._level_combo_label.setVisible(region)
        self._tuning_toggle.setVisible(region)
        self._tuning_box.setVisible(region and self._tuning_expanded)
        self._point_label.setVisible(not region)
        if self._point_row_label is not None:
            self._point_row_label.setVisible(not region)

    def _toggle_tuning(self):
        self._tuning_expanded = not self._tuning_expanded
        self._tuning_box.setVisible(self._tuning_expanded)

    def _refresh_custom_text(self):
        absent = self._expect == "absent"
        key = "step_form.color_level_custom_absent" if absent else "step_form.color_level_custom"
        self._level_combo.setItemText(3, T(key, percent=("%g" % self._min_percent.value())))

    def _relabel_levels(self):
        """依條件方向與目前數值刷新下拉文字，選取項對齊實際數值（非預設檔顯示「自訂（xx%）」）。"""
        absent = self._expect == "absent"
        keys = (
            ("step_form.color_level_appear", "step_form.color_level_appear_absent"),
            ("step_form.color_level_majority", "step_form.color_level_majority_absent"),
            ("step_form.color_level_entire", "step_form.color_level_entire_absent"),
        )
        for i, (present_key, absent_key) in enumerate(keys):
            self._level_combo.setItemText(i, T(absent_key if absent else present_key))
        self._refresh_custom_text()
        val = self._min_percent.value()
        idx = 3  # 自訂
        for i, preset in enumerate(_COLOR_LEVEL_PRESETS):
            if abs(val - preset) < 0.05:
                idx = i
                break
        self._level_combo.blockSignals(True)
        self._level_combo.setCurrentIndex(idx)
        self._level_combo.blockSignals(False)
        self._min_percent.setVisible(idx == 3)
        if self._level_combo_label is not None:
            self._level_combo_label.setText(
                T("step_form.color_level_label_absent" if absent else "step_form.color_level_label")
            )

    def _on_expect_changed(self, _idx):
        self._expect = self._expect_combo.currentData()
        self._relabel_levels()
        self.save()
        self._list.steps_changed.emit()

    def _on_level_changed(self, _idx):
        value = self._level_combo.currentData()
        if value == "custom":
            # 自訂：沿用目前數值，讓使用者直接改旁邊出現的數字框
            self._min_percent.setVisible(True)
            self._refresh_custom_text()
            self.save()
            self._list.steps_changed.emit()
            return
        if value is not None:
            self._min_percent.blockSignals(True)
            self._min_percent.setValue(float(value))
            self._min_percent.blockSignals(False)
            self._relabel_levels()
        self.save()
        self._list.steps_changed.emit()

    def _on_custom_percent_edited(self):
        """自訂數字改完：對齊下拉（數字落在預設檔就跳回該檔）、存檔、刷新摘要。"""
        self._relabel_levels()
        self.save()
        self._list.steps_changed.emit()

    def _on_tolerance_edited(self):
        self.save()
        self._list.steps_changed.emit()

    def _on_mode_changed(self, _idx):
        self._mode = self._mode_combo.currentData()
        self._apply_mode_visibility()
        self.save()
        self._list.steps_changed.emit()

    def _capture_snapshot(self, title: str):
        """目標視窗快照（前景模式會先縮小主視窗再復原）；失敗回 None。"""
        mode = _get_interaction_mode()
        hwnd = get_window_hwnd(title) if title else None
        if mode != "pynput":
            return capture_frame(mode, title, hwnd=hwnd)
        win = self.window()
        from PyQt6.QtWidgets import QMainWindow

        _minimized = False
        was_maxed = win.isMaximized() if isinstance(win, QMainWindow) else False
        if isinstance(win, QMainWindow):
            win.showMinimized()
            QApplication.processEvents()
            time.sleep(0.08)
            activate_window(title)
            time.sleep(0.12)
            _minimized = True
        try:
            return capture_frame(mode, title, hwnd=hwnd)
        finally:
            if _minimized and isinstance(win, QMainWindow):
                if was_maxed:
                    win.showMaximized()
                else:
                    win.showNormal()
                win.activateWindow()

    def _roi_image_rect(self, title: str, img_w: int, img_h: int):
        """偵測區域在快照影像內的像素矩形；無 ROI 回 None。"""
        roi = self._roi
        if roi.get("w", 0) <= 0 or roi.get("h", 0) <= 0:
            return None
        if roi.get("roi_coord") == "client":
            wr = get_window_rect(title)
            client_rect = get_client_rect_for_image(title, img_w, img_h) if title else None
            if client_rect:
                cx, cy, client_w, client_h = client_rect
            else:
                chrome = get_window_client_offset(title) or (0, 0)
                cx, cy = chrome
                client_w = (wr["w"] - 2 * cx) if wr else img_w
                client_h = (wr["h"] - 2 * cy) if wr else img_h
        else:  # 舊任務：全視窗比例
            cx, cy = 0, 0
            client_w, client_h = img_w, img_h
        if client_w <= 0 or client_h <= 0:
            return None
        return {
            "x": int(round(cx + roi["x"] * client_w)),
            "y": int(round(cy + roi["y"] * client_h)),
            "w": max(1, int(round(roi["w"] * client_w))),
            "h": max(1, int(round(roi["h"] * client_h))),
        }

    def _roi_screen_rect(self):
        """偵測區域的螢幕絕對像素矩形；無視窗/無 ROI/換算失敗回 None。"""
        roi = self._roi
        if roi.get("w", 0) <= 0 or roi.get("h", 0) <= 0:
            return None
        win = self.window()
        combo = getattr(win, "_window_combo", None)
        title = combo.currentText() if combo else ""
        wr = get_window_rect(title) if title else None
        if not wr or wr["w"] <= 0 or wr["h"] <= 0:
            return None
        if roi.get("roi_coord") == "client":
            chrome = get_window_client_offset(title) or (0, 0)
            client = get_window_client_size(title)
            client_w, client_h = (
                client if client else (wr["w"] - 2 * chrome[0], wr["h"] - 2 * chrome[1])
            )
            cx, cy = chrome
        else:  # 舊任務：全視窗比例
            cx, cy = 0, 0
            client_w, client_h = wr["w"], wr["h"]
        if client_w <= 0 or client_h <= 0:
            return None
        return (
            int(round(wr["x"] + cx + roi["x"] * client_w)),
            int(round(wr["y"] + cy + roi["y"] * client_h)),
            max(1, int(round(roi["w"] * client_w))),
            max(1, int(round(roi["h"] * client_h))),
        )

    def _pick_roi(self):
        if self._roi_cb:
            result = self._roi_cb()
            if result:
                self._roi = dict(result)
                self._step.params["roi"] = result
                z = all(result.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
                self._roi_label.setText(T("summary.whole_window") if z else _fmt_roi(result))
                self.save()
                self._list.steps_changed.emit()

    def save(self):
        self._step.params["mode"] = self._mode
        self._step.params["roi"] = dict(self._roi)
        self._step.params["point"] = dict(self._point)
        self._step.params["color"] = self._color_edit.text().strip()
        self._step.params["expect"] = self._expect
        self._step.params["tolerance"] = self._tolerance.value()
        self._step.params["min_percent"] = self._min_percent.value()
        self._step.params["after_delay_ms"] = self._after_delay_raw.value()
        self._on_fail_editor.save()


class _WaitStepForm(QWidget):
    def __init__(self, parent_list, step, idx):
        super().__init__()
        self._list = parent_list
        self._step = step
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        self._ms = _NoWheelSpin()
        self._ms.setRange(0, 60000)
        self._ms.setSuffix(" ms")
        self._ms.setToolTip(T("tooltip.wait_ms"))
        # 超出 GUI 上限但 Core 合法的既有值（wait.ms=120000）：未編輯時保留原值，
        # 使用者主動改過才寫入 widget 的新值（避免靜默截斷既有資料）。
        _raw_ms = step.params.get("ms", 500)
        self._ms_raw = _bind_raw_value(self._ms, _raw_ms, _num_to_int(_raw_ms, 500))
        self._ms.editingFinished.connect(lambda: self._list.steps_changed.emit())
        form.addRow(T("step_form.milliseconds"), self._ms)

    def save(self):
        self._step.params["ms"] = self._ms_raw.value()


class _JumpStepForm(QWidget):
    def __init__(
        self, parent_list, step, idx, rules_provider=None, groups_provider=None, exclude_rule_id=""
    ):
        super().__init__()
        self._list = parent_list
        self._step = step
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        self._combo = _NoWheelCombo()
        current_id = step.params.get("rule_id", "") or ""
        _populate_rule_combo(
            self._combo,
            rules_provider() if rules_provider else [],
            groups_provider() if groups_provider else [],
            exclude_rule_id,
        )
        # 永遠提供「未設定目標」選項：
        # 1. 空 rule_id 開啟表單時不會停在第一條規則（否則存檔會靜默改寫資料）；
        # 2. 使用者可以把已設定的目標清回未設定。
        self._combo.insertItem(0, T("step_form.unset_rule"), "")
        idx_r = self._combo.findData(current_id)
        if idx_r >= 0:
            self._combo.setCurrentIndex(idx_r)
        elif current_id:
            # 目標已不存在：保留原值，不得靜默換成其他規則
            self._combo.addItem(T("step_form.unknown_rule", id=current_id), current_id)
            self._combo.setCurrentIndex(self._combo.count() - 1)
        else:
            self._combo.setCurrentIndex(0)
        form.addRow(T("step_form.jump_to_rule"), self._combo)

    def save(self):
        self._step.params["rule_id"] = self._combo.currentData() or ""


class _NotifyStepForm(QWidget):
    def __init__(self, parent_list, step, idx):
        super().__init__()
        self._list = parent_list
        self._step = step
        form = QFormLayout(self)
        form.setContentsMargins(12, 6, 12, 6)

        self._msg = QLineEdit()
        self._msg.setText(step.params.get("message", ""))
        self._msg.setPlaceholderText(T("step_form.enter_text"))
        self._msg.editingFinished.connect(self._validate_msg)
        form.addRow(T("step_form.message_text"), self._msg)

    def _validate_msg(self):
        if not self._msg.text().strip():
            self._msg.setStyleSheet("border: 1px solid #E74C3C;")
            self._msg.setToolTip(T("tooltip.notify_msg_empty"))
        else:
            self._msg.setStyleSheet("")
            self._msg.setToolTip("")
        self._list.steps_changed.emit()

    def save(self):
        self._step.params["message"] = self._msg.text()


class _InlineActionEditor(QWidget):
    changed = pyqtSignal()

    def __init__(self, action: dict, pick_cb=None):
        super().__init__()
        self._pick_cb = pick_cb
        action = action if isinstance(action, dict) else {}
        self._x = int(action.get("x", 0) or 0)
        self._y = int(action.get("y", 0) or 0)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._type = _NoWheelCombo()
        self._type.addItem(T("step_form.step_key"), "key")
        self._type.addItem(T("step_form.step_click"), "click")
        idx = self._type.findData(action.get("type", "key"))
        if idx >= 0:
            self._type.setCurrentIndex(idx)
        self._type.currentIndexChanged.connect(self._sync_visible)
        layout.addWidget(self._type)

        self._key = _make_key_combo()
        key = action.get("key", "")
        key_idx = self._key.findData(key)
        if key_idx >= 0:
            self._key.setCurrentIndex(key_idx)
        layout.addWidget(self._key)

        self._click_row = QWidget()
        click_layout = QHBoxLayout(self._click_row)
        click_layout.setContentsMargins(0, 0, 0, 0)
        self._coord_label = QLabel(self._coord_text())
        self._pick_btn = QPushButton(T("step_form.pick_coord_short"))
        self._pick_btn.setEnabled(bool(pick_cb))
        self._pick_btn.clicked.connect(self._pick_coord)
        self._button = _NoWheelCombo()
        self._button.addItem(T("combo.left"), "left")
        self._button.addItem(T("combo.right"), "right")
        btn_idx = self._button.findData(action.get("button", "left"))
        if btn_idx >= 0:
            self._button.setCurrentIndex(btn_idx)
        click_layout.addWidget(self._coord_label)
        click_layout.addWidget(self._pick_btn)
        click_layout.addWidget(self._button)
        layout.addWidget(self._click_row)
        self._sync_visible()

    def _coord_text(self) -> str:
        return f"X: {self._x}, Y: {self._y}"

    def _sync_visible(self):
        is_key = self._type.currentData() == "key"
        self._key.setVisible(is_key)
        self._click_row.setVisible(not is_key)

    def _pick_coord(self):
        if not self._pick_cb:
            return
        result = self._pick_cb()
        if result:
            self._x, self._y = result
            self._coord_label.setText(self._coord_text())
            self._type.setCurrentIndex(self._type.findData("click"))
            self.changed.emit()

    def value(self) -> dict:
        if self._type.currentData() == "click":
            return {
                "type": "click",
                "x": self._x,
                "y": self._y,
                "button": self._button.currentData() or "left",
            }
        return {"type": "key", "key": self._key.currentData() or self._key.currentText()}


# ── Helpers ──


def _get_images_dir() -> Path:
    from core._paths import _bundle_root, _is_frozen, get_data_path

    if _is_frozen():
        return Path(get_data_path("images"))
    return _bundle_root() / "images"
