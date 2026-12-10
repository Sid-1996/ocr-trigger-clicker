import base64
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import QMimeData, QObject, QRect, Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QDrag,
    QFont,
    QIcon,
    QImage,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QSystemTrayIcon,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QToolButton,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

if hasattr(sys, "_MEIPASS"):
    _base = Path(sys._MEIPASS)
else:
    _base = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_base))

from _loader import load_sibling
from i18n import T, detect_system_language, get_language, set_language

_here = _base
_GUIDE_URL = "https://sid-1996.github.io/ocr-trigger-clicker/"
# 啟動循環前最小化主視窗時，等候「已離開前景」的最長等待秒數。
# showMinimized() 的前景切換由視窗管理員處理，給它一個上限避免卡住 GUI。
_MINIMIZE_CONFIRM_TIMEOUT_SEC = 2.0

# UX 2B-11：主視窗幾何記憶的合理邊界（Qt logical coordinates；Qt 已處理 DPI 換算）。
_WINDOW_MIN_WIDTH = 320
_WINDOW_MIN_HEIGHT = 240
_WINDOW_MAX_DIMENSION = 16384

from _version import __author__, __github__, __version__  # noqa: E402


def _valid_window_geometry(geo) -> bool:
    """window_geometry 是否為可還原的合法資料（純函式，可獨立測試）。"""
    if not isinstance(geo, dict):
        return False
    if not all(k in geo for k in ("x", "y", "width", "height", "maximized")):
        return False
    if type(geo["maximized"]) is not bool:  # bool 是 int 子類別，必須精確比對
        return False
    for key in ("x", "y", "width", "height"):
        value = geo[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if value != value or value in (float("inf"), float("-inf")):  # NaN / Inf
            return False
    width, height = geo["width"], geo["height"]
    if width <= 0 or height <= 0:
        return False
    if width > _WINDOW_MAX_DIMENSION or height > _WINDOW_MAX_DIMENSION:
        return False
    return True


def _clamp_window_rect(rect: QRect, available: list[QRect]) -> QRect | None:
    """將舊視窗矩形夾制到目前某個可用螢幕（純函式）。

    中心點不在任何可用螢幕 → 回傳 None（呼叫端回退預設置中）。
    中心點在某螢幕但溢出 → 縮小並夾制到該螢幕可用範圍。
    """
    if rect is None or not available:
        return None
    center = rect.center()
    host = next((a for a in available if a.contains(center)), None)
    if host is None:
        return None
    width = max(
        min(_WINDOW_MIN_WIDTH, host.width()),
        min(int(rect.width()), host.width()),
    )
    height = max(
        min(_WINDOW_MIN_HEIGHT, host.height()),
        min(int(rect.height()), host.height()),
    )
    x = min(max(int(rect.x()), host.x()), host.x() + host.width() - width)
    y = min(max(int(rect.y()), host.y()), host.y() + host.height() - height)
    return QRect(x, y, width, height)


def _parse_version(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in v.strip().split("."))


def _current_template_type() -> str:
    return "background" if _get_interaction_mode() != "pynput" else "foreground"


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


# ── Step list helpers ──

# UX 2B-03：自動儲存狀態顯示（僅「已儲存」代表實際 persistence 成功）
_SAVE_STATE_TEXTS = {
    "saved": "status.saved",
    "dirty": "status.unsaved",
    "saving": "status.saving",
    "failed": "status.save_failed",
}
_SAVE_STATE_COLORS = {
    "saved": "#4caf50",
    "dirty": "#b7791f",
    "saving": "#666666",
    "failed": "#c0392b",
}


def _apply_save_state(win, state: str):
    """UX 2B-03：更新儲存狀態指示（文字與顏色）。

    「已儲存」只在實際 persistence 寫入成功後才會出現；
    模組層函式（而非方法）以相容測試用的 fake 視窗（SimpleNamespace，
    經 unbound 呼叫 MainWindow 方法）。
    """
    win._save_state = state
    label = getattr(win, "_saved_label", None)
    if label is None:
        return
    label.setText(T(_SAVE_STATE_TEXTS[state]))
    label.setStyleSheet(f"color: {_SAVE_STATE_COLORS[state]}; font-weight: bold;")


def _refresh_save_label(win):
    """依目前儲存狀態重繪指示（切換規則/任務時不得誤顯示為已儲存）。"""
    _apply_save_state(win, getattr(win, "_save_state", "saved"))


_STEP_TYPE_ICONS = {
    "detect": "🔍",
    "match_image": "🖼",
    "compare": "🔢",
    "sum": "🧮",
    "click": "🖱",
    "key": "⌨",
    "wait": "⏱",
    "jump": "↩",
    "drag": "↗",
    "scroll": "↕",
    "notify": "💬",
}

_STEP_TYPE_LABELS = {
    "detect": "step_form.step_detect",
    "match_image": "step_form.step_match_image",
    "compare": "step_form.step_compare",
    "sum": "step_form.step_sum",
    "click": "step_form.step_click",
    "key": "step_form.step_key",
    "wait": "step_form.step_wait",
    "jump": "step_form.step_jump",
    "drag": "step_form.step_drag",
    "scroll": "step_form.step_scroll",
    "notify": "step_form.step_notify",
}

_STEP_COLORS = {
    "detect": "#4A90D9",
    "click": "#27AE60",
    "key": "#F39C12",
    "wait": "#95A5A6",
    "jump": "#9B59B6",
    "compare": "#1ABC9C",
    "sum": "#8E44AD",
    "match_image": "#E91E63",
    "notify": "#F1C40F",
    "scroll": "#2C3E50",
    "drag": "#E74C3C",
}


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


def _step_summary(step, rules_provider=None) -> str:
    p = step.params
    t = step.type
    if t == "detect":
        text = p.get("text", "")
        roi = p.get("roi", {})
        zero_roi = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        roi_str = T("summary.whole_window") if zero_roi else _fmt_roi(roi)
        mode = p.get("match_mode", "fuzzy")
        th = p.get("fuzzy_threshold", 0.8)
        extra = ""
        if mode == "regex":
            extra = " [" + T("summary.regex") + "]"
        elif mode == "exact":
            extra = " [" + T("summary.exact") + "]"
        elif mode == "contains":
            extra = " [" + T("summary.contains") + "]"
        elif mode == "fuzzy":
            extra = " [" + T("summary.fuzzy") + (f"@{th}" if th != 0.8 else "") + "]"
        text_label = f"「{text}」" if text else T("summary.not_set")
        parts = [text_label + extra]
        parts.append(roi_str)
        of = _of_summary(p.get("on_fail", "stop"), rules_provider)
        if of:
            parts.append(f"| {of}")
        ad = p.get("after_delay_ms", 0) or 0
        if ad > 0:
            parts.append(T("summary.format_after_delay", ms=ad))
        return " ".join(parts)
    if t == "match_image":
        tmpl_data = p.get("template_data", "")
        tmpl = (
            Path(p.get("template", "")).stem or T("summary.embedded")
            if tmpl_data.strip()
            else T("summary.not_set")
        )
        roi = p.get("roi", {})
        zero_roi = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        parts = [f"「{tmpl}」"]
        parts.append(T("summary.whole_window") if zero_roi else _fmt_roi(roi))
        th = p.get("threshold", 0.8)
        parts.append(T("summary.format_threshold", threshold=th))
        if p.get("match_color"):
            parts.append(T("summary.format_color_match", tolerance=p.get("color_tolerance", 100)))
        of = _of_summary(p.get("on_fail", "stop"), rules_provider)
        if of:
            parts.append(f"| {of}")
        ad = p.get("after_delay_ms", 0) or 0
        if ad > 0:
            parts.append(T("summary.format_after_delay", ms=ad))
        return " ".join(parts)
    if t == "compare":
        op = p.get("operator", ">=")
        val = p.get("value", 0.0)
        roi = p.get("roi", {})
        zero_roi = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        # 無效值（None）顯示為「無效」，不可顯示成 0.0（會誤導成可用的門檻）
        val_text = T("summary.value_invalid") if val is None else _fmt_number(val)
        parts = [f"{op} {val_text}"]
        parts.append(T("summary.whole_window") if zero_roi else _fmt_roi(roi))
        of = _of_summary(p.get("on_fail", "stop"), rules_provider)
        if of:
            parts.append(f"| {of}")
        return " ".join(parts)
    if t == "click":
        target = p.get("target", "text_center")
        if target == "text_center":
            parts = [T("summary.click_target")]
        elif target == "custom":
            parts = [T("summary.format_click", point=_fmt_point(p.get("x", 0), p.get("y", 0)))]
        else:
            parts = [T("summary.click_cursor")]
        if p.get("button", "left") != "left":
            parts.append(T("combo.right"))
        hm = p.get("hold_ms", 0) or 0
        if hm > 0:
            parts.append(T("summary.format_hold", ms=hm))
        ad = p.get("after_delay_ms", 0) or 0
        if ad > 0:
            parts.append(T("summary.format_after_delay", ms=ad))
        return " ".join(parts)
    if t == "key":
        parts = [T("summary.format_key_press", key=p.get("key", ""))]
        hm = p.get("hold_ms", 0) or 0
        if hm > 0:
            parts.append(T("summary.format_hold", ms=hm))
        ad = p.get("after_delay_ms", 0) or 0
        if ad > 0:
            parts.append(T("summary.format_after_delay", ms=ad))
        return " ".join(parts)
    if t == "wait":
        return T("summary.format_wait", ms=p.get("ms", 500))
    if t == "jump":
        name = _resolve_rule_name(p.get("rule_id", ""), rules_provider)
        return T("summary.format_jump", name=name)
    if t == "drag":
        target = p.get("target", "text_center")
        base = {
            "text_center": T("summary.click_target"),
            "custom": T("step_form.text_coord"),
        }.get(target, "?")
        # UX3-02：舊版終點（dx/dy）執行期不會被採用 → 清單就要標示需修復，
        # 使用者不必逐一展開步驟才知道哪一條要修（修復入口在步驟表單內）。
        if _drag_needs_repair(p):
            parts = [T("summary.format_drag_needs_repair", base=base)]
        elif p.get("end_x") is not None and p.get("end_y") is not None:
            parts = [
                T(
                    "summary.format_drag_to",
                    base=base,
                    point=_fmt_point(p.get("end_x"), p.get("end_y")),
                )
            ]
        else:
            # 新式終點尚未設定：不顯示實際不存在的 dx/dy 偏移（會誤導成有設定）
            parts = [T("summary.format_drag_unset", base=base)]
        ad = p.get("after_delay_ms", 0) or 0
        if ad > 0:
            parts.append(T("summary.format_after_delay", ms=ad))
        return " ".join(parts)
    if t == "scroll":
        d = p.get("direction", "WheelDown")
        a = p.get("amount", 1)
        dir_label = {
            "WheelDown": T("summary.down"),
            "WheelUp": T("summary.up"),
            "WheelLeft": T("summary.left"),
            "WheelRight": T("summary.right"),
        }.get(d, d)
        parts = [T("summary.format_scroll", direction=dir_label, times=a)]
        ad = p.get("after_delay_ms", 0) or 0
        if ad > 0:
            parts.append(T("summary.format_after_delay", ms=ad))
        return " ".join(parts)
    if t == "notify":
        msg = p.get("message", "")
        return T("summary.format_notify", msg=msg) if msg else T("summary.format_notify_empty")
    if t == "sum":
        roi = p.get("roi", {})
        zero_roi = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        roi_str = T("summary.not_set") if zero_roi else _fmt_roi(roi)
        text = T("summary.sum_roi", roi=roi_str)
        if p.get("gate"):
            label = T(
                _SUM_OP_LABEL_KEYS.get(str(p.get("operator", ">=")), "step_form.sum_op_at_least")
            )
            raw_value = p.get("value")
            value = int(raw_value) if _num_is_finite(raw_value) else "?"
            text += " " + T("summary.sum_gate", cond=f"{label} {value}")
        return text
    return t


def _rule_prefix(background, quiet) -> str:
    return ("👁 " if background else "") + ("🔇 " if quiet else "")


def _rule_tags(rule) -> str:
    """Generate summary tags for rule list, e.g. ' [5步] [失敗]'."""
    steps = rule.steps
    if not steps:
        return " " + T("rule_summary.empty")
    has_fail = False
    needs_drag_repair = False
    for s in steps:
        # UX3-02：舊版 Drag 終點在規則列就要看得出來（不必展開才知道要修復）
        if (
            getattr(s, "type", "") == "drag"
            and isinstance(getattr(s, "params", None), dict)
            and _drag_needs_repair(s.params)
        ):
            needs_drag_repair = True
        of = s.params.get("on_fail")
        if of is None:
            continue
        if isinstance(of, str):
            if of != "stop":
                has_fail = True
        elif isinstance(of, dict):
            action = of.get("action", "stop")
            if action != "stop":
                has_fail = True
            elif action == "stop":
                try:
                    dur = float(of.get("fail_duration_sec", 0) or 0)
                except (TypeError, ValueError):
                    dur = 0.0
                if dur > 0:
                    has_fail = True
    parts = [T("rule_summary.steps", count=len(steps))]
    if has_fail:
        parts.append(T("rule_summary.has_fail"))
    if needs_drag_repair:
        parts.append(T("rule_summary.drag_needs_repair"))
    return " " + " ".join(parts)


def _of_summary(raw: str | dict, rules_provider=None) -> str:
    if isinstance(raw, str):
        return "" if raw == "stop" else T("summary.onfail_press_key")  # bare "key"
    if isinstance(raw, dict):
        action = raw.get("action", "stop")
        try:
            fail_duration = float(raw.get("fail_duration_sec", 0) or 0)
        except (TypeError, ValueError):
            fail_duration = 0.0
        prefix = (
            T("summary.format_fail_duration", seconds=f"{fail_duration:g}")
            if fail_duration > 0
            else ""
        )
        if action == "stop":
            return prefix if prefix else ""
        if action == "key":
            return f"{prefix}{T('summary.onfail_press_key')}{raw.get('key', '')}"
        if action == "skip":
            idx = raw.get("skip_to", -1)
            if idx < 0:
                return f"{prefix}{T('summary.onfail_stop')}"
            return f"{prefix}{T('summary.onfail_step', idx=idx + 1)}"
        if action == "jump":
            name = _resolve_rule_name(raw.get("rule_id", ""), rules_provider)
            return f"{prefix}{T('summary.onfail_rule', name=name)}"
        if action == "notify":
            return f"{prefix}{T('summary.onfail_stop_group')}"
        if action == "advance":
            return f"{prefix}{T('summary.onfail_advance')}"
    return ""


def _test_log_html(log_text: str, dead_lines) -> str:
    """測試預覽 log → HTML：dead 行（本輪不會執行）灰字刪除線，其餘原樣。

    log 混入 OCR/檔名等外部文字，一律 escape（信任邊界）。
    """
    import html as _html

    dead = set(dead_lines or [])
    parts = []
    for i, line in enumerate(log_text.split("\n")):
        esc = _html.escape(line, quote=False)
        if i in dead:
            esc = f'<span style="color:#888888; text-decoration:line-through;">{esc}</span>'
        parts.append(esc)
    return "<br>".join(parts)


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


class _DragHandle(QLabel):
    """⠿ handle that starts a QDrag for step reordering."""

    def __init__(self, idx: int, parent=None):
        super().__init__("⠿", parent)
        self._idx = idx
        self._drag_start = None
        self.setFixedWidth(20)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._drag_start = e.position().toPoint()
        super().mousePressEvent(e)

    def mouseMoveEvent(self, e):
        if not (e.buttons() & Qt.MouseButton.LeftButton):
            return
        if self._drag_start is None:
            return
        if (e.position().toPoint() - self._drag_start).manhattanLength() < 5:
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData("step/index", str(self._idx).encode())
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction)
        self._drag_start = None


# ── StepListWidget ──


class _StepListWidget(QWidget):
    """Step list with inline expandable forms."""

    steps_changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(2)
        self._steps: list = []
        self._rows: list[QWidget] = []
        self._expanded_idx: Optional[int] = None
        self._expanded_form: Optional[QWidget] = None
        self._roi_callback: Optional[callable] = None
        self._capture_callback: Optional[callable] = None
        self._click_pick_callback: Optional[callable] = None
        self._rules_provider: Optional[callable] = None  # () -> list[Rule]
        self._groups_provider: Optional[callable] = None  # () -> list[RuleGroup]
        self._window_title_cb: Optional[callable] = None  # () -> str
        self._task_path_cb: Optional[callable] = None  # () -> str
        self._rule_id: str = ""
        self._expand_policy_provider: Optional[callable] = None  # () -> (enabled, depth)
        self._drag_indicator_idx: int = -1
        QShortcut(
            QKeySequence("Delete"),
            self,
            self._delete_selected_step,
            context=Qt.ShortcutContext.WidgetShortcut,
        )

    def set_roi_callback(self, cb):
        self._roi_callback = cb

    def set_capture_callback(self, cb):
        self._capture_callback = cb

    def set_click_pick_callback(self, cb):
        self._click_pick_callback = cb

    def set_rules_provider(self, cb):
        self._rules_provider = cb

    def set_groups_provider(self, cb):
        self._groups_provider = cb

    def set_window_title_callback(self, cb):
        self._window_title_cb = cb

    def set_task_path_callback(self, cb):
        self._task_path_cb = cb

    def set_expand_policy_provider(self, cb):
        """提供 (自動展開是否啟用, 展開層級)；每次展開表單時即時讀取設定。"""
        self._expand_policy_provider = cb

    def set_rule_id(self, rule_id: str):
        self._rule_id = rule_id

    def set_steps(self, steps: list) -> bool:
        """替換步驟清單；展開中的表單拒絕保存時不替換並回傳 False。"""
        if not self.commit_pending():
            return False
        self._steps = list(steps)
        return self._rebuild()

    def _save_expanded(self) -> bool:
        """保存目前展開的表單；回傳 False 代表表單拒絕保存（例如半套終點）。"""
        if self._expanded_form and hasattr(self._expanded_form, "save"):
            return self._expanded_form.save() is not False
        return True

    def commit_pending(self) -> bool:
        """提交展開中的表單；被拒絕時保留表單與使用者輸入並提示，回傳 False。"""
        if self._save_expanded():
            return True
        notify = getattr(self._expanded_form, "notify_blocked", None)
        if notify:
            notify()
        return False

    def get_steps(self) -> list:
        self._save_expanded()
        return list(self._steps)

    def _rebuild(self) -> bool:
        """重建步驟列；展開中的表單拒絕保存時不動任何狀態並回傳 False。"""
        if not self._save_expanded():
            return False
        self._expanded_idx = None
        self._expanded_form = None
        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget()
            if w:
                w.deleteLater()
        self._rows.clear()

        for i, step in enumerate(self._steps):
            row = self._build_row(i, step)
            self._rows.append(row)
            self._layout.addWidget(row)
        self._layout.addStretch()
        return True

    def _build_row(self, idx: int, step) -> QWidget:
        row = QFrame()
        row.setFrameShape(QFrame.Shape.StyledPanel)
        row.setFixedHeight(32)
        hl = QHBoxLayout(row)
        hl.setContentsMargins(6, 2, 6, 2)

        handle = _DragHandle(idx)
        hl.addWidget(handle)

        num = QLabel(str(idx + 1))
        num.setFixedWidth(20)
        num.setStyleSheet("font-weight:bold;")
        hl.addWidget(num)

        icon = QLabel(_STEP_TYPE_ICONS.get(step.type, "?"))
        _color = _STEP_COLORS.get(step.type)
        if _color:
            icon.setStyleSheet(f"color: {_color};")
        hl.addWidget(icon)

        key = _STEP_TYPE_LABELS.get(step.type)
        label = T(key) if key else step.type
        tl = QLabel(label)
        tl.setStyleSheet("font-weight:bold;")
        tl.setFixedWidth(60)
        hl.addWidget(tl)

        summary = _step_summary(step, self._rules_provider)
        sl = QLabel(summary)
        if getattr(step, "type", "") == "drag" and _drag_needs_repair(step.params):
            # UX3-02：需要修復的舊版終點在清單上直接看得出來（紅字＋⚠ 文案）
            sl.setStyleSheet("font-size:11px; color:#c0392b;")
        else:
            sl.setStyleSheet("font-size:11px;")
        hl.addWidget(sl, 1)

        btn_up = QPushButton("↑")
        btn_up.setFixedWidth(24)
        btn_up.setFixedHeight(22)
        btn_up.setStyleSheet("QPushButton { border: none; padding: 2px; }")
        btn_up.setToolTip(T("tooltip.up"))
        btn_up.clicked.connect(lambda checked, i=idx: self._move_up(i))
        hl.addWidget(btn_up)

        btn_dn = QPushButton("↓")
        btn_dn.setFixedWidth(24)
        btn_dn.setFixedHeight(22)
        btn_dn.setStyleSheet("QPushButton { border: none; padding: 2px; }")
        btn_dn.setToolTip(T("tooltip.down"))
        btn_dn.clicked.connect(lambda checked, i=idx: self._move_down(i))
        hl.addWidget(btn_dn)

        btn_edit = QPushButton(T("step_form.edit_btn"))
        btn_edit.setFixedWidth(24)
        btn_edit.setFixedHeight(22)
        btn_edit.setStyleSheet("QPushButton { border: none; padding: 2px; }")
        btn_edit.setToolTip(T("tooltip.edit"))
        btn_edit.clicked.connect(lambda checked, i=idx: self._toggle_expand(i))
        hl.addWidget(btn_edit)

        btn_del = QPushButton(T("step_form.del_btn"))
        btn_del.setFixedWidth(24)
        btn_del.setFixedHeight(22)
        btn_del.setStyleSheet("QPushButton { border: none; padding: 2px; }")
        btn_del.setToolTip(T("tooltip.del"))
        btn_del.clicked.connect(lambda checked, i=idx: self._delete_step(i))
        hl.addWidget(btn_del)

        row.mousePressEvent = lambda e, i=idx: self._toggle_expand(i)
        return row

    @staticmethod
    def _set_expanded(widget, flag_attr: str, container_attr: str, *btn_attrs: str):
        """只展開呈現：不改資料、不發 signal、不切換 checkbox。"""
        if hasattr(widget, flag_attr):
            setattr(widget, flag_attr, True)
        container = getattr(widget, container_attr, None)
        if container is None:
            return
        container.setVisible(True)
        for attr in btn_attrs:
            btn = getattr(widget, attr, None)
            if btn is not None:
                text = btn.text()
                if "▶" in text:
                    btn.setText(text.replace("▶", "▼"))
                break

    def _expand_advanced(self, form):
        provider = self._expand_policy_provider
        enabled, depth = provider() if provider else (False, "1")
        if enabled:
            # 實際 UI 階層：1=表單進階區；2=失敗處理子分類；3=驗證設定；4=驗證進階。
            level = 4 if depth == "all" else int(depth) if depth in ("1", "2", "3") else 0
            if level >= 1:
                self._set_expanded(
                    form, "_adv_expanded", "_adv_container", "_adv_toggle_btn", "_toggle_btn"
                )
            if level >= 2:
                self._set_expanded(form, "_on_fail_expanded", "_on_fail_container", "_toggle_btn")
            verify = getattr(form, "_verify", None) if level >= 3 else None
            if (
                verify is not None
                and getattr(verify, "_enable", None) is not None
                and verify._enable.isChecked()
            ):
                # 未啟用驗證時不展開（也不代為勾選）：展開不得改寫 verify 資料。
                self._set_expanded(verify, "_verify_expanded", "_container", "_verify_toggle_btn")
                verify._update_verify_visible()
                if level >= 4:
                    self._set_expanded(
                        verify, "_vf_adv_expanded", "_vf_adv_container", "_vf_adv_btn"
                    )
            return
        # UX-C1：Detect / MatchImage 的 on_fail 預設收合（使用者主動展開），
        # 不在打開表單時強制攤開；其他類型維持既有展開行為。
        step = getattr(form, "_step", None)
        if step is not None and getattr(step, "type", None) in ("detect", "match_image"):
            return
        if hasattr(form, "_on_fail_expanded"):
            form._on_fail_expanded = True
            form._on_fail_container.setVisible(True)
            if hasattr(form, "_toggle_btn"):
                text = form._toggle_btn.text()
                form._toggle_btn.setText(text.replace("▶", "▼"))

    def _toggle_expand(self, idx: int):
        if self._expanded_idx == idx:
            self._collapse()
            return
        if not self._collapse():
            return
        form = self._build_form(idx, self._steps[idx])
        if form:
            self._expanded_idx = idx
            self._expanded_form = form
            self._layout.insertWidget(self._rows.index(self._rows[idx]) + 1, form)
            self._expand_advanced(form)

    def _collapse(self) -> bool:
        """收合目前表單；表單拒絕保存時保留表單與使用者輸入並回傳 False。"""
        if self._expanded_form:
            if not self.commit_pending():
                return False
            self._layout.removeWidget(self._expanded_form)
            self._expanded_form.deleteLater()
            self._expanded_form = None
            self._expanded_idx = None
            self._rebuild()
        return True

    def _move_up(self, idx: int):
        if idx <= 0:
            return
        if not self.commit_pending():
            return
        self._steps[idx], self._steps[idx - 1] = self._steps[idx - 1], self._steps[idx]
        self._rebuild()
        self.steps_changed.emit()

    def _move_down(self, idx: int):
        if idx >= len(self._steps) - 1:
            return
        if not self.commit_pending():
            return
        self._steps[idx], self._steps[idx + 1] = self._steps[idx + 1], self._steps[idx]
        self._rebuild()
        self.steps_changed.emit()

    def _delete_step(self, idx: int):
        if not self.commit_pending():
            return
        if (
            QMessageBox.question(
                self,
                T("ui.delete_step"),
                T("dialog.delete_step_confirm", idx=idx + 1),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self._steps.pop(idx)
        self._rebuild()
        self.steps_changed.emit()

    def _delete_selected_step(self):
        if self._expanded_idx is not None and 0 <= self._expanded_idx < len(self._steps):
            self._delete_step(self._expanded_idx)

    # drag-drop reorder with insertion indicator
    def dragEnterEvent(self, e):
        if e.mimeData().hasFormat("step/index"):
            e.acceptProposedAction()

    def _row_geometry(self, idx: int):
        """步驟列的真實幾何（相對於本 widget）；展開表單後由 QVBoxLayout 自動更新。"""
        if 0 <= idx < len(self._rows):
            geom = self._rows[idx].geometry()
            if geom.isValid() and geom.height() > 0:
                return geom
        return None

    def _drop_index_at(self, y: float) -> int:
        """以各列中線決定插入索引 0..len(rows)，不再用固定列高推算。"""
        for i in range(len(self._rows)):
            geom = self._row_geometry(i)
            if geom is not None and y < geom.top() + geom.height() / 2:
                return i
        return len(self._rows)

    def _indicator_y(self, idx: int) -> int:
        """插入線落在外觀上的插入邊界（目標列上緣；尾端為最後一列下緣）。"""
        geom = self._row_geometry(idx)
        if geom is not None:
            return geom.top()
        geom = self._row_geometry(len(self._rows) - 1)
        if geom is not None:
            return geom.bottom() + 1
        return 0

    def dragMoveEvent(self, e):
        e.acceptProposedAction()
        idx = self._drop_index_at(e.position().y())
        if self._drag_indicator_idx != idx:
            self._drag_indicator_idx = idx
            self.update()

    def dragLeaveEvent(self, e):
        self._drag_indicator_idx = -1
        self.update()
        super().dragLeaveEvent(e)

    def dropEvent(self, e):
        src = int(e.mimeData().data("step/index").data().decode())
        if not self._collapse():
            return
        target = self._drag_indicator_idx
        self._drag_indicator_idx = -1
        if target < 0 or target > len(self._steps):
            return
        adjusted = target if target < src else target - 1
        if src == adjusted:
            return
        self._steps.insert(adjusted, self._steps.pop(src))
        self._rebuild()
        self.steps_changed.emit()

    def paintEvent(self, e):
        super().paintEvent(e)
        if self._drag_indicator_idx < 0:
            return
        y_pos = self._indicator_y(self._drag_indicator_idx)
        painter = QPainter(self)
        pen = QPen(QColor("#4a90d9"))
        pen.setWidth(2)
        painter.setPen(pen)
        painter.drawLine(0, y_pos, self.width(), y_pos)
        painter.end()

    def _build_form(self, idx: int, step) -> Optional[QWidget]:
        t = step.type
        if t == "detect":
            return _DetectStepForm(
                self,
                step,
                idx,
                self._roi_callback,
                self._rules_provider,
                self._rule_id,
                groups_provider=self._groups_provider,
                step_count=len(self._steps),
            )
        if t == "click":
            return _ClickStepForm(
                self,
                step,
                idx,
                self._click_pick_callback,
                self._roi_callback,
                self._capture_callback,
                self._window_title_cb,
                self._groups_provider,
                self._rules_provider,
                self._task_path_cb,
                self._rule_id,
                step_count=len(self._steps),
            )
        if t == "key":
            return _KeyStepForm(
                self,
                step,
                idx,
                self._roi_callback,
                self._capture_callback,
                self._window_title_cb,
                self._groups_provider,
                self._rules_provider,
                self._task_path_cb,
                self._rule_id,
                step_count=len(self._steps),
            )
        if t == "match_image":
            return _MatchImageStepForm(
                self,
                step,
                idx,
                self._roi_callback,
                self._capture_callback,
                self._rules_provider,
                self._rule_id,
                step_count=len(self._steps),
                window_title_cb=self._window_title_cb,
                groups_provider=self._groups_provider,
                task_path_cb=self._task_path_cb,
            )
        if t == "drag":
            return _DragStepForm(
                self,
                step,
                idx,
                self._click_pick_callback,
                self._roi_callback,
                self._capture_callback,
                self._window_title_cb,
                self._groups_provider,
                self._rules_provider,
                self._task_path_cb,
                self._rule_id,
                step_count=len(self._steps),
            )
        if t == "scroll":
            return _ScrollStepForm(
                self,
                step,
                idx,
                self._roi_callback,
                self._capture_callback,
                self._window_title_cb,
                self._groups_provider,
                self._rules_provider,
                self._task_path_cb,
                self._rule_id,
                step_count=len(self._steps),
            )
        if t == "compare":
            return _CompareStepForm(
                self,
                step,
                idx,
                self._roi_callback,
                self._rules_provider,
                self._rule_id,
                step_count=len(self._steps),
                groups_provider=self._groups_provider,
            )
        if t == "sum":
            return _SumStepForm(self, step, idx, self._roi_callback)
        if t == "notify":
            return _NotifyStepForm(self, step, idx)
        if t == "wait":
            return _WaitStepForm(self, step, idx)
        if t == "jump":
            return _JumpStepForm(
                self,
                step,
                idx,
                self._rules_provider,
                self._groups_provider,
                self._rule_id,
            )
        return None


# ── Step inline forms ──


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


_main_loop_mod = load_sibling("main_loop", "core/05_main_loop.py")
MainLoop = _main_loop_mod.MainLoop

Rule = _main_loop_mod.Rule
list_windows = _main_loop_mod.list_windows
load_rules = _main_loop_mod.load_rules
save_rules = _main_loop_mod.save_rules
activate_window = _main_loop_mod.activate_window
activate_window_bg = getattr(_main_loop_mod, "activate_window_bg", lambda title: False)
get_window_rect = _main_loop_mod.get_window_rect
get_window_client_offset = getattr(_main_loop_mod, "get_window_client_offset", lambda title: None)
get_window_client_size = getattr(_main_loop_mod, "get_window_client_size", lambda title: None)
get_client_rect_for_image = getattr(
    _main_loop_mod, "get_client_rect_for_image", lambda title, img_w, img_h: None
)
recognize = _main_loop_mod.recognize
find_text = _main_loop_mod.find_text
crop_roi = _main_loop_mod.crop_roi
get_window_hwnd = getattr(_main_loop_mod, "get_window_hwnd_orig", lambda title: None)
_capture_pipeline = load_sibling("capture_pipeline", "core/17_capture_pipeline.py")
capture_frame = _capture_pipeline.capture_frame

_pw_mod = load_sibling("print_window", "core/15_print_window.py")
is_black_capture = _pw_mod.is_black_capture
is_admin = _pw_mod.is_admin

_rule_mod = load_sibling("rule_engine", "core/04_rule_engine.py")
list_tasks = _rule_mod.list_tasks
load_task = _rule_mod.load_task
save_task = _rule_mod.save_task
delete_task = _rule_mod.delete_task
get_task_window = _rule_mod.get_task_window
set_task_window = _rule_mod.set_task_window
_get_interaction_mode = _rule_mod.get_config_interaction_mode
get_task_interaction_mode = _rule_mod.get_task_interaction_mode
set_task_interaction_mode = _rule_mod.set_task_interaction_mode
rename_task = _rule_mod.rename_task
export_task = _rule_mod.export_task
import_task = _rule_mod.import_task
preview_import_task = _rule_mod.preview_import_task
ImportPreview = _rule_mod.ImportPreview
RuleFileError = _rule_mod.RuleFileError
migrate_old_rules = _rule_mod.migrate_old_rules
Step = _rule_mod.Step
RuleGroup = _rule_mod.RuleGroup
load_groups = _rule_mod.load_groups
save_groups = _rule_mod.save_groups
save_task_with_groups = _rule_mod.save_task_with_groups
_STEP_DEFAULTS = _rule_mod._STEP_DEFAULTS
_MAX_IMPORT_SIZE = _rule_mod._MAX_IMPORT_SIZE

_ocr_debug_mod = load_sibling("ocr_debug", "gui/09_ocr_debug.py")
OcrDebugPanel = _ocr_debug_mod.OcrDebugPanel

_log_viewer_mod = load_sibling("log_viewer", "gui/12_log_viewer.py")
LogViewer = _log_viewer_mod.LogViewer

_execution_log_mod = load_sibling("execution_log_widget", "gui/execution_log_widget.py")
ExecutionLogWidget = _execution_log_mod.ExecutionLogWidget

_start_check_mod = load_sibling("start_check_dialog", "gui/start_check_dialog.py")
StartCheckDialog = _start_check_mod.StartCheckDialog

_preflight_mod = load_sibling("rule_preflight", "core/rule_preflight.py")

# UX3-02（Drag 舊格式修復）：判定一律以 core 為唯一來源，GUI 不自寫 legacy 狀態機。
_rule_migration_mod = load_sibling("rule_migration", "core/rule_migration.py")
_validate_drag_endpoint = _rule_migration_mod.validate_drag_endpoint
_has_legacy_drag_offset = _rule_migration_mod.has_legacy_drag_offset

_rule_tree_mod = load_sibling("rule_tree_widget", "gui/rule_tree_widget.py")
_RuleTreeWidget = _rule_tree_mod.RuleTreeWidget

_stop_groups_mod = load_sibling("stop_groups_picker", "gui/stop_groups_picker.py")
_StopGroupsPicker = _stop_groups_mod.StopGroupsPicker

_notification_mod = load_sibling("notification_stack", "gui/notification_stack.py")
NotificationStack = _notification_mod.NotificationStack

_sum_overlay_mod = load_sibling("sum_overlay", "gui/sum_overlay.py")
SumOverlay = _sum_overlay_mod.SumOverlay

_group_settings_mod = load_sibling("group_settings_controller", "gui/group_settings_controller.py")
GroupSettingsController = _group_settings_mod.GroupSettingsController

_group_selection_mod = load_sibling(
    "group_selection_controller", "gui/group_selection_controller.py"
)
GroupSelectionController = _group_selection_mod.GroupSelectionController

_screenshot_mod = load_sibling("screenshot_controller", "gui/screenshot_controller.py")
ScreenshotController = _screenshot_mod.ScreenshotController

_rule_config_mod = load_sibling("rule_config_controller", "gui/rule_config_controller.py")
RuleConfigController = _rule_config_mod.RuleConfigController

_test_run_mod = load_sibling("run_controller", "gui/run_controller.py")
TestRunController = _test_run_mod.TestRunController

_ocr_mod = load_sibling("ocr_engine", "core/02_ocr_engine.py")
_input_mod = load_sibling("pynput_input", "core/03_pynput_input.py")
_perf_mod = load_sibling("performance_monitor", "core/10_performance_monitor.py")
_tmpl_mod = load_sibling("template_matching", "core/11_template_matching.py")

_template_crop_mod = load_sibling("template_crop", "gui/15_template_crop.py")
trim_template_dialog = _template_crop_mod.trim_template_dialog

_template_picker_mod = load_sibling("template_picker", "gui/16_template_picker.py")
_template_color_mask_mod = load_sibling("template_color_mask", "gui/17_template_color_mask.py")
pick_template_dialog = _template_picker_mod.pick_template_dialog

_updater_mod = load_sibling("updater", "core/12_updater.py")

_hk_mod = load_sibling("global_hotkey", "core/00_global_hotkey.py")
_hk_register = _hk_mod.register
_hk_unregister = _hk_mod.unregister
_hk_handle_native = _hk_mod.handle_native_event

_recorder_mod = load_sibling("recorder", "core/19_recorder.py")
Recorder = _recorder_mod.Recorder

_recorder_convert_mod = load_sibling("recorder_convert", "core/20_recorder_convert.py")
convert_recorded_sessions = _recorder_convert_mod.convert_sessions
merge_rule_entries = _recorder_convert_mod.merge_rule_entries

# ── Helpers ──


def _get_images_dir() -> Path:
    from core._paths import _bundle_root, _is_frozen, get_data_path

    if _is_frozen():
        return Path(get_data_path("images"))
    return _bundle_root() / "images"


class _RecorderSignals(QObject):
    """錄製 hook 執行緒 → GUI 執行緒的訊號橋。"""

    count_changed = pyqtSignal(int)
    error = pyqtSignal(str)


class RecordConvertWorker(QThread):
    """背景執行 session→規則轉換（OCR 分析可能耗時，避免凍結 UI）。"""

    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, session_dirs, defaults: dict | None = None, parent=None):
        super().__init__(parent)
        self._session_dirs = session_dirs
        self._defaults = defaults

    def run(self):
        try:
            result = convert_recorded_sessions(self._session_dirs, self._defaults)
        except Exception as e:
            logging.exception("錄製轉換失敗")
            self.failed.emit(str(e))
            return
        self.finished_ok.emit(result)


class WorkerSignals(QObject):
    error_signal = pyqtSignal(str)
    warning_signal = pyqtSignal(str)
    resource_warning_signal = pyqtSignal(str)
    info_signal = pyqtSignal(str)
    window_lost_signal = pyqtSignal()
    bg_fail_signal = pyqtSignal()
    black_fail_signal = pyqtSignal()
    window_recovered_signal = pyqtSignal()
    test_done_signal = pyqtSignal(dict)
    sum_signal = pyqtSignal(int, int, int, int, int, int)
    sum_hide_signal = pyqtSignal()
    finished = pyqtSignal(bool, str)


class InitWorker(QThread):
    finished = pyqtSignal(bool, str)

    def __init__(
        self,
        rules_path: str,
        window_title: str,
        signals: WorkerSignals,
        verbose: bool = True,
        active_group_ids: Optional[list[str]] = None,
        config_path: str = "",
    ):
        super().__init__()
        self._rules_path = rules_path
        self._window_title = window_title
        self._signals = signals
        self._verbose = verbose
        self._active_group_ids = active_group_ids or []
        self._config_path = config_path
        self._rule_config_ctrl = RuleConfigController()
        self.loop: Optional[MainLoop] = None

    def run(self):
        try:
            loop = MainLoop(
                self._rules_path,
                self._window_title,
                verbose=self._verbose,
                max_cps=self._rule_config_ctrl.get_setting(self, "max_cps"),
                config_path=self._config_path,
            )
            if self._active_group_ids:
                loop.set_active_groups(self._active_group_ids)
            loop.on_error = lambda msg: self._signals.error_signal.emit(msg)
            loop.on_warning = lambda msg: self._signals.warning_signal.emit(msg)
            loop.on_bg_fail = lambda: self._signals.bg_fail_signal.emit()
            loop.on_black_fail = lambda: self._signals.black_fail_signal.emit()
            loop.on_window_recovered = lambda: self._signals.window_recovered_signal.emit()
            loop.on_resource_warning = lambda msg: self._signals.resource_warning_signal.emit(msg)
            loop.on_info = lambda msg: self._signals.info_signal.emit(msg)
            loop.on_window_lost = lambda: self._signals.window_lost_signal.emit()
            loop.on_finished = lambda: self._signals.finished.emit(True, "")
            loop.on_sum = lambda x, y, w, h, total, count: self._signals.sum_signal.emit(
                x, y, w, h, total, count
            )
            loop.on_sum_hide = lambda: self._signals.sum_hide_signal.emit()
            loop.start()
            self.loop = loop
            self.finished.emit(True, "")
        except Exception as e:
            self.finished.emit(False, str(e))


def _pixels_to_ratio_expanded(
    px: int, py: int, pw: int, ph: int, ww: int, wh: int, margin: float = 0.2
) -> dict:
    margin_w = max(pw * margin, ww * 0.01)
    margin_h = max(ph * margin, wh * 0.01)
    return {
        "x": max(0.0, min(1.0, (px - margin_w) / ww)),
        "y": max(0.0, min(1.0, (py - margin_h) / wh)),
        "w": max(0.0, min(1.0, (pw + 2 * margin_w) / ww)),
        "h": max(0.0, min(1.0, (ph + 2 * margin_h) / wh)),
    }


def _commit_config_and_task_mode(
    win, *, old_config, config, new_mode, task_path="", old_task_mode=None
) -> tuple[bool, str]:
    """寫入全域 config 並同步目前任務的 interaction_mode；任務寫入失敗時回滾全域。

    設定視窗（SettingsDialog._on_accept）與狀態列模式按鈕共用此 helper；
    只負責資料寫入，錯誤訊息／對話框呈現由呼叫端決定。回傳 (ok, stage)：
    - (True, "ok")：全域與任務皆寫入成功
    - (False, "config")：全域寫入失敗，未動任務
    - (False, "task")：任務寫入失敗，已回滾全域
    - (False, "rollback")：任務寫入失敗且回滾也失敗（需呼叫端強提示）
    """
    if not win._save_config(config):
        return False, "config"
    if task_path and new_mode != old_task_mode:
        if not set_task_interaction_mode(task_path, new_mode):
            logging.error(f"settings task mode write failed: {task_path} (mode={new_mode})")
            if not win._save_config(old_config):
                logging.error(
                    "settings rollback failed after task mode write failure: "
                    f"config={getattr(win, '_config_path', '')} task={task_path}"
                )
                return False, "rollback"
            return False, "task"
    return True, "ok"


class SettingsDialog(QDialog):
    def __init__(self, win, parent=None):
        super().__init__(parent)
        self._win = win
        self._ctrl = RuleConfigController()
        self._save_blocked = False
        self.setWindowTitle(T("settings.title"))
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)

        # ── 一般分頁 ──
        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self._max_cps = QSpinBox()
        self._max_cps.setRange(1, 20)
        self._max_cps.setValue(self._ctrl.get_setting(win, "max_cps"))
        self._max_cps.setToolTip(T("settings.max_cps.tooltip"))
        form.addRow(T("settings.max_cps"), self._max_cps)

        self._scan_interval = QSpinBox()
        self._scan_interval.setRange(100, 2000)
        self._scan_interval.setSingleStep(50)
        self._scan_interval.setSuffix(" ms")
        self._scan_interval.setValue(self._ctrl.get_setting(win, "scan_interval_ms"))
        self._scan_interval.setToolTip(T("settings.scan_interval.tooltip"))
        form.addRow(T("settings.scan_interval"), self._scan_interval)

        from i18n import get_language

        self._language = QComboBox()
        self._language.addItem("繁體中文", "zh_TW")
        self._language.addItem("English", "en")
        self._language.addItem("日本語", "ja")
        lang_idx = self._language.findData(get_language())
        self._language.setCurrentIndex(max(0, lang_idx))
        self._language.setToolTip(T("settings.language.tooltip"))
        form.addRow(T("settings.language"), self._language)

        self._match_mode = QComboBox()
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
        idx = self._match_mode.findData(self._ctrl.get_setting(win, "default_match_mode"))
        self._match_mode.setCurrentIndex(max(0, idx))
        self._match_mode.setToolTip(T("settings.default_match_mode.tooltip"))
        form.addRow(T("settings.default_match_mode"), self._match_mode)

        self._close_behavior = QComboBox()
        self._close_behavior.addItem(T("combo.tray"), "tray")
        self._close_behavior.addItem(T("combo.quit"), "quit")
        idx = self._close_behavior.findData(self._ctrl.get_setting(win, "close_behavior"))
        self._close_behavior.setCurrentIndex(max(0, idx))
        self._close_behavior.setToolTip(T("settings.close_behavior.tooltip"))
        form.addRow(T("settings.close_behavior"), self._close_behavior)

        self._show_close_confirm = QCheckBox(T("settings.show_close_confirm"))
        self._show_close_confirm.setChecked(self._ctrl.get_setting(win, "show_close_confirm"))
        self._show_close_confirm.setToolTip(T("settings.show_close_confirm.tooltip"))
        form.addRow("", self._show_close_confirm)

        self._notify_resource_warn = QCheckBox(T("settings.notify_resource_warn"))
        self._notify_resource_warn.setChecked(
            self._ctrl.get_setting(win, "notify_resource_warn", True)
        )
        self._notify_resource_warn.setToolTip(T("settings.notify_resource_warn.tooltip"))
        form.addRow("", self._notify_resource_warn)

        self._power_save = QCheckBox(T("settings.power_save"))
        self._power_save.setChecked(self._ctrl.get_setting(win, "power_save_mode", False))
        self._power_save.setToolTip(T("settings.power_save.tooltip"))
        form.addRow("", self._power_save)

        self._auto_update = QCheckBox(T("settings.auto_update"))
        self._auto_update.setChecked(not self._ctrl.get_setting(win, "skip_update_check"))
        self._auto_update.setToolTip(T("settings.auto_update.tooltip"))
        form.addRow("", self._auto_update)

        self._ask_group = QCheckBox(T("settings.ask_group_selection"))
        self._ask_group.setChecked(self._ctrl.get_setting(win, "ask_group_selection", True))
        self._ask_group.setToolTip(T("settings.ask_group_selection.tooltip"))
        form.addRow("", self._ask_group)

        self._auto_expand = QCheckBox(T("settings.auto_expand_advanced"))
        self._auto_expand.setChecked(
            bool(self._ctrl.get_setting(win, "auto_expand_advanced", False))
        )
        self._auto_expand.setToolTip(T("settings.auto_expand_advanced.tooltip"))
        self._auto_expand.toggled.connect(self._on_auto_expand_toggled)
        form.addRow("", self._auto_expand)

        self._auto_expand_depth = QComboBox()
        for label, data in (
            (T("settings.auto_expand_depth.level1"), "1"),
            (T("settings.auto_expand_depth.level2"), "2"),
            (T("settings.auto_expand_depth.level3"), "3"),
            (T("settings.auto_expand_depth.all"), "all"),
        ):
            self._auto_expand_depth.addItem(label, data)
        _depth_idx = self._auto_expand_depth.findData(
            str(self._ctrl.get_setting(win, "auto_expand_depth", "1"))
        )
        self._auto_expand_depth.setCurrentIndex(max(0, _depth_idx))
        self._auto_expand_depth.setToolTip(T("settings.auto_expand_depth.tooltip"))
        self._auto_expand_depth.setEnabled(self._auto_expand.isChecked())
        form.addRow(T("settings.auto_expand_depth"), self._auto_expand_depth)

        # ── 自動化 / 辨識分頁 ──
        auto = QWidget()
        aform = QFormLayout(auto)
        aform.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self._interaction_mode = QComboBox()
        self._interaction_mode.addItem(T("combo.interaction_fg"), "pynput")
        self._interaction_mode.addItem(T("combo.interaction_bg_frida"), "frida")
        self._interaction_mode.addItem(T("combo.interaction_hybrid"), "hybrid")
        idx = self._interaction_mode.findData(self._ctrl.get_setting(win, "interaction_mode"))
        self._interaction_mode.setCurrentIndex(max(0, idx))
        self._interaction_mode.setToolTip(T("settings.interaction_mode.tooltip"))
        aform.addRow(T("settings.interaction_mode"), self._interaction_mode)

        self._mouse_btn = QComboBox()
        self._mouse_btn.addItem(T("combo.left"), "left")
        self._mouse_btn.addItem(T("combo.right"), "right")
        self._mouse_btn.addItem(T("combo.middle"), "middle")
        idx = self._mouse_btn.findData(self._ctrl.get_setting(win, "default_mouse_button"))
        self._mouse_btn.setCurrentIndex(max(0, idx))
        self._mouse_btn.setToolTip(T("settings.default_mouse_button.tooltip"))
        aform.addRow(T("settings.default_mouse_button"), self._mouse_btn)

        self._random_offset = QSpinBox()
        self._random_offset.setRange(0, 10)
        self._random_offset.setSuffix(" px")
        self._random_offset.setValue(self._ctrl.get_setting(win, "default_random_offset"))
        self._random_offset.setToolTip(T("settings.default_random_offset.tooltip"))
        aform.addRow(T("settings.default_random_offset"), self._random_offset)

        self._default_wait_ms = QSpinBox()
        self._default_wait_ms.setRange(0, 60000)
        self._default_wait_ms.setSingleStep(100)
        self._default_wait_ms.setSuffix(" ms")
        self._default_wait_ms.setValue(self._ctrl.get_setting(win, "default_wait_ms"))
        self._default_wait_ms.setToolTip(T("settings.default_wait_ms.tooltip"))
        aform.addRow(T("settings.default_wait_ms"), self._default_wait_ms)

        self._default_after_delay = QSpinBox()
        self._default_after_delay.setRange(0, 60000)
        self._default_after_delay.setSingleStep(100)
        self._default_after_delay.setSuffix(" ms")
        self._default_after_delay.setValue(self._ctrl.get_setting(win, "default_after_delay_ms"))
        self._default_after_delay.setToolTip(T("settings.default_after_delay.tooltip"))
        aform.addRow(T("settings.default_after_delay"), self._default_after_delay)

        self._default_detect_after_delay = QSpinBox()
        self._default_detect_after_delay.setRange(0, 60000)
        self._default_detect_after_delay.setSingleStep(100)
        self._default_detect_after_delay.setSuffix(" ms")
        self._default_detect_after_delay.setValue(
            self._ctrl.get_setting(win, "default_detect_after_delay_ms")
        )
        self._default_detect_after_delay.setToolTip(
            T("settings.default_detect_after_delay.tooltip")
        )
        aform.addRow(T("settings.default_detect_after_delay"), self._default_detect_after_delay)

        # ── 錄製操作設定（與全域延時分離，穩定性優先；見 docs/adr/0002）──
        self._record_after_delay = QSpinBox()
        self._record_after_delay.setRange(0, 60000)
        self._record_after_delay.setSingleStep(100)
        self._record_after_delay.setSuffix(" ms")
        self._record_after_delay.setValue(self._ctrl.get_setting(win, "record_after_delay_ms"))
        self._record_after_delay.setToolTip(T("settings.record_after_delay.tooltip"))
        aform.addRow(T("settings.record_after_delay"), self._record_after_delay)

        self._record_detect_after_delay = QSpinBox()
        self._record_detect_after_delay.setRange(0, 60000)
        self._record_detect_after_delay.setSingleStep(100)
        self._record_detect_after_delay.setSuffix(" ms")
        self._record_detect_after_delay.setValue(
            self._ctrl.get_setting(win, "record_detect_after_delay_ms")
        )
        self._record_detect_after_delay.setToolTip(T("settings.record_detect_after_delay.tooltip"))
        aform.addRow(T("settings.record_detect_after_delay"), self._record_detect_after_delay)

        self._fuzzy_th = QDoubleSpinBox()
        self._fuzzy_th.setRange(50.0, 95.0)
        self._fuzzy_th.setSingleStep(5.0)
        # UX-C3：百分比顯示；1 位小數與 Step 表單對齊。範圍維持 50–95%
        # （與步驟表單 0–100% 不同，此為「預設值」的合理區間，語意不變）。
        self._fuzzy_th.setDecimals(1)
        self._fuzzy_th.setSuffix("%")
        self._fuzzy_th.setValue(
            round(self._ctrl.get_setting(win, "default_fuzzy_threshold") * 100, 1)
        )
        self._fuzzy_th.setToolTip(T("settings.default_fuzzy_threshold.tooltip"))
        aform.addRow(T("settings.default_fuzzy_threshold"), self._fuzzy_th)

        self._template_th = QDoubleSpinBox()
        self._template_th.setRange(0.6, 0.98)
        self._template_th.setSingleStep(0.05)
        self._template_th.setDecimals(2)
        self._template_th.setValue(self._ctrl.get_setting(win, "default_template_threshold"))
        self._template_th.setToolTip(T("settings.default_template_threshold.tooltip"))
        aform.addRow(T("settings.default_template_threshold"), self._template_th)

        self._color_tol = QSpinBox()
        self._color_tol.setRange(0, 50)
        self._color_tol.setValue(self._ctrl.get_setting(win, "default_color_tolerance"))
        self._color_tol.setToolTip(T("settings.default_color_tolerance.tooltip"))
        aform.addRow(T("settings.default_color_tolerance"), self._color_tol)

        tabs = QTabWidget()
        general = QWidget()
        general.setLayout(form)
        tabs.addTab(general, T("settings.tab_general"))
        tabs.addTab(auto, T("settings.tab_auto"))
        layout.addWidget(tabs)

        # 底部按鈕
        self._buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self._buttons.accepted.connect(self._on_accept)
        self._buttons.rejected.connect(self.reject)
        layout.addWidget(self._buttons)

    def _on_auto_expand_toggled(self, checked: bool):
        self._auto_expand_depth.setEnabled(checked)

    def _block_save(self):
        self._save_blocked = True
        buttons = getattr(self, "_buttons", None)
        if buttons is not None:
            ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
            if ok_button is not None:
                ok_button.setEnabled(False)

    def _on_accept(self):
        if getattr(self, "_save_blocked", False):
            QMessageBox.critical(
                self,
                T("dialog.warning"),
                T("notif.settings_reopen_required"),
            )
            return
        if not self._win._task_load_failed and not self._win._flush_save():
            self._win._report_task_save_failed()
            return
        old_lang = get_language()
        old_power_save = self._ctrl.get_setting(self._win, "power_save_mode", False)
        new_lang = self._language.currentData()
        new_mode = self._interaction_mode.currentData()
        task_path = ""
        old_task_mode = None
        if getattr(self._win, "_current_task", ""):
            task_path = str(_rule_mod.get_tasks_dir() / f"{self._win._current_task}.json")
            old_task_mode = get_task_interaction_mode(task_path)

        old_config = dict(self._ctrl.load_config(self._win))
        config = dict(old_config)
        config.update(
            {
                "max_cps": self._max_cps.value(),
                "scan_interval_ms": self._scan_interval.value(),
                "default_match_mode": self._match_mode.currentData(),
                "close_behavior": self._close_behavior.currentData(),
                "show_close_confirm": self._show_close_confirm.isChecked(),
                "notify_resource_warn": self._notify_resource_warn.isChecked(),
                "power_save_mode": self._power_save.isChecked(),
                "skip_update_check": not self._auto_update.isChecked(),
                "ask_group_selection": self._ask_group.isChecked(),
                "auto_expand_advanced": self._auto_expand.isChecked(),
                "auto_expand_depth": self._auto_expand_depth.currentData(),
                "interaction_mode": new_mode,
                "default_mouse_button": self._mouse_btn.currentData(),
                "default_random_offset": self._random_offset.value(),
                "default_wait_ms": self._default_wait_ms.value(),
                "default_after_delay_ms": self._default_after_delay.value(),
                "default_detect_after_delay_ms": self._default_detect_after_delay.value(),
                "record_after_delay_ms": self._record_after_delay.value(),
                "record_detect_after_delay_ms": self._record_detect_after_delay.value(),
                "default_fuzzy_threshold": round(self._fuzzy_th.value() / 100, 3),
                "default_template_threshold": self._template_th.value(),
                "default_color_tolerance": self._color_tol.value(),
                "language": new_lang,
            }
        )
        config_path = str(getattr(self._win, "_config_path", ""))
        ok, stage = _commit_config_and_task_mode(
            self._win,
            old_config=old_config,
            config=config,
            new_mode=new_mode,
            task_path=task_path,
            old_task_mode=old_task_mode,
        )
        if not ok:
            if stage != "config":
                if stage == "rollback":
                    self._block_save()
                    message = T(
                        "notif.settings_rollback_failed",
                        config_path=config_path,
                        task_path=task_path,
                    )
                    conflict_ctrl = getattr(self._win, "_rule_config_ctrl", self._ctrl)
                    get_conflict = getattr(conflict_ctrl, "get_save_conflict", None)
                    conflict = get_conflict() if get_conflict is not None else None
                    if conflict is not None:
                        message += "\n\n" + T(
                            "dialog.config_external_change_msg",
                            path=getattr(conflict, "path", config_path),
                            error=getattr(conflict, "reason", str(conflict)),
                        )
                    QMessageBox.critical(self, T("dialog.warning"), message)
                    return
                QMessageBox.critical(
                    self,
                    T("dialog.warning"),
                    f"{T('dialog.cannot_write')}\n{task_path}",
                )
                return
            error_ctrl = getattr(self._win, "_rule_config_ctrl", self._ctrl)
            get_save_conflict = getattr(error_ctrl, "get_save_conflict", None)
            save_conflict = get_save_conflict() if get_save_conflict is not None else None
            if save_conflict is not None:
                self._block_save()
                path = getattr(save_conflict, "path", config_path)
                reason = getattr(save_conflict, "reason", str(save_conflict))
                logging.error(f"settings save blocked by external config change: {path}: {reason}")
                message = T("dialog.config_external_change_msg", path=path, error=reason)
                message += "\n\n" + T("notif.settings_reopen_required")
                QMessageBox.critical(self, T("dialog.config_external_change"), message)
                return
            get_load_error = getattr(error_ctrl, "get_load_error", None)
            load_error = get_load_error() if get_load_error is not None else None
            if load_error is not None:
                self._block_save()
                path = getattr(load_error, "path", config_path)
                reason = getattr(load_error, "reason", str(load_error))
                logging.error(f"settings save blocked by config load error: {path}: {reason}")
                message = T("dialog.config_load_failed_msg", path=path, error=reason)
                message += "\n\n" + T("notif.settings_reopen_required")
                QMessageBox.critical(self, T("dialog.config_load_failed"), message)
            else:
                QMessageBox.critical(
                    self,
                    T("dialog.warning"),
                    T("notif.settings_save_failed", path=config_path),
                )
            return
        if bool(old_power_save) != self._power_save.isChecked():
            # 節電模式變更：即時重置 OCR 引擎，下一個任務依新設定進入引擎（延遲載入）
            from _loader import load_sibling

            _ocr_mod = load_sibling("ocr_engine", "core/02_ocr_engine.py")
            _ocr_mod.reset_engine()
        if old_lang != new_lang:
            answer = QMessageBox.question(
                self,
                T("settings.title"),
                T("settings.language_restart"),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                if not self._win._task_load_failed and not self._win._flush_save():
                    self._win._report_task_save_failed()
                    return
                if getattr(sys, "frozen", False):
                    _launch_args: list[str] = []
                    _launch_cwd = str(Path(sys.executable).parent)
                else:
                    _launch_args = ["gui/06_gui_main.py"]
                    if "--debug" in sys.argv:
                        _launch_args.append("--debug")
                    _launch_cwd = str(Path(__file__).resolve().parent.parent)
                # 先啟動 relaunch：新程式等待舊程式退出後再初始化，避免經過 updater.exe
                if not _relaunch_detached(_launch_args, _launch_cwd):
                    logging.error("無法啟動語言切換重啟程式，將直接退出由使用者手動重新開啟")
                # watchdog：下一個 _quit_app 會嘗試取得 _rules_lock，3 秒後強制結束，
                # 避免新程式的 --wait-exit-pid 永久卡住。
                watchdog_stop = threading.Event()
                threading.Thread(
                    target=lambda: watchdog_stop.wait(3) or os._exit(1),
                    daemon=True,
                ).start()
                try:
                    quit_ok = self._win._quit_app()
                except Exception:
                    logging.exception("語言切換退出時發生例外")
                    quit_ok = False
                if not quit_ok:
                    watchdog_stop.set()
                    return
                self.accept()
                # os._exit 跳過 Qt 的事件迴圈 shutdown，確保舊程式立即讓位
                # 給新程式啟動。
                os._exit(0)
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"OCR Trigger Clicker v{__version__}")
        self.resize(900, 650)
        self._centered_once = False
        # UX 2B-11 追修：本會話最近一次正常狀態矩形 + normalGeometry 的
        # frame 偏移（normalGeometry 為 frame 座標，與 geometry()/move()
        # 基準差標題列高；未校正直接存會每輪最大化位移 +31px，見 _save）。
        self._last_normal_rect: dict | None = None
        self._normal_frame_offset = (0, 0)

        from core._paths import _bundle_root, get_data_path

        self._config_path = get_data_path("config.json")
        legacy = _bundle_root() / "config.json"
        if not os.path.exists(self._config_path) and legacy.exists():
            # 一次性遷移：舊版開發模式把設定寫在專案根目錄，統一後改以 %APPDATA% 為準
            shutil.copy2(legacy, self._config_path)

        try:
            migrate_old_rules()

            self._signals = WorkerSignals()
            self._loop: Optional[MainLoop] = None
            self._selected_rule_id: Optional[str] = None
            # UX3-01：執行中點擊日誌的 pending 定位目標 (task, rule_id, step_idx, rule_name)
            self._pending_locate: tuple | None = None
            # B4：規則測試在途（on_test_rule → 結果達陣之間）；與正式執行狀態分離
            self._is_testing = False
            self._window_lost = False
            self._current_task: str = ""
            self._task_load_failed = False
            self._task_load_error: Optional[RuleFileError] = None
            self._task_load_failed_notified = False
            self._groups: list[RuleGroup] = []
            self._rules: list[Rule] = []
            self._collapsed_groups: set[str] = set()
            self._suppress_collapse = False
            # UX 2B-04：搜尋前群組展開快照（None 表示未在搜尋中）
            self._search_saved_expanded: dict[str, bool] | None = None
            self._is_starting = False
            # UX 2B-03：自動儲存狀態 + 世代計數（寫入期間再次修改時，
            # 舊一輪寫入成功不得清除新一輪的 dirty 狀態）。
            self._save_state = "saved"
            self._save_gen = 0
            # hybrid 啟動前會最小化主視窗（見 _minimize_for_loop_start）；
            # 啟動失敗時需依此旗標把視窗還原，避免使用者找不到工具。
            self._minimized_for_loop = False
            self._notif_stack = NotificationStack()
            self._sum_overlay = SumOverlay()
            self._updating = False
            self._downloading = False
            self._pending_update_ver = ""

            self._group_settings_ctrl = GroupSettingsController()
            self._group_selection_ctrl = GroupSelectionController()
            self._screenshot_ctrl = ScreenshotController(self)
            self._rule_config_ctrl = RuleConfigController()
            self._test_ctrl = TestRunController(self, _of_summary, _resolve_rule_name)
            self._applying_task_window = False
            self._setup_ui()
            self._debug_panel = OcrDebugPanel("", self)
            self._debug_panel.bg_inject_fail.connect(self._on_debug_bg_fail)
            self._debug_panel.rule_requested.connect(self._on_debug_rule_requested)
            self._debug_panel.step_requested.connect(self._on_debug_step_requested)
            self._debug_panel.template_requested.connect(self._on_debug_template_requested)
            self._debug_panel.template_step_requested.connect(
                self._on_debug_template_step_requested
            )
            self._debug_page_layout.addWidget(self._debug_panel, 1)
            self._connect_signals()
            self._setup_shortcuts()

            _ocr_mod.set_ocr_health_callback(self._on_ocr_health)

            self._restore_window_geometry()
            QTimer.singleShot(0, self._deferred_init)
        except Exception as e:
            QMessageBox.critical(
                self, T("dialog.startup_failed"), T("dialog.startup_failed_msg", error=e)
            )
            raise

        # ── 系統托盤 ──
        _icon_path = Path(__file__).resolve().parent.parent / "icons" / "app.ico"
        _app_icon = QIcon(str(_icon_path)) if _icon_path.exists() else QIcon()
        self.setWindowIcon(_app_icon)
        self._tray = QSystemTrayIcon(self)
        self._tray.setIcon(_app_icon)
        self._tray.setToolTip("OCR Trigger Clicker")
        _tray_menu = QMenu(self)
        _tray_menu.addAction(T("tray.show"), self._restore_window)
        _tray_menu.addAction(T("tray.settings"), self._open_settings)
        _tray_menu.addAction(T("tray.check_update"), lambda: self._check_version(force=True))
        _tray_menu.addSeparator()
        _tray_menu.addAction(T("tray.quit"), self._quit_app)
        self._tray.setContextMenu(_tray_menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.show()

        # ── Global hotkeys ──
        hk_results = _hk_register(int(self.winId()))
        # 註冊失敗（熱鍵被其他程式占用）不可沉默：使用者按 F8 沒反應會誤以為工具壞了
        hk_names = {1: "F8", 2: "F9"}
        for hid, ok in hk_results.items():
            if not ok:
                self._notif_stack.push(T("hotkey.taken", key=hk_names.get(hid, str(hid))))

    def _load_config(self) -> dict:
        return self._rule_config_ctrl.load_config(self)

    def _save_config(self, data: dict) -> bool:
        return self._rule_config_ctrl.save_config(self, data)

    # ── UX 2B-11：主視窗幾何記憶 ──
    def _observe_normal_rect(self) -> None:
        """在正常狀態下記住一般視窗矩形與 normalGeometry 的 frame 偏移。

        normalGeometry() 回傳 frame 座標；geometry()/move() 為另一基準
        （Windows 差標題列高約 31px）。保存最大化狀態時須先扣除此偏移，
        否則重啟還原的位置會逐輪下移。僅正常狀態下可觀測，隱藏/最大化
        時呼叫無作用。
        """
        try:
            if self.isMaximized() or self.isMinimized():
                return
            rect = {
                "x": self.x(),
                "y": self.y(),
                "width": self.width(),
                "height": self.height(),
            }
            self._last_normal_rect = rect
            normal = self.normalGeometry()
            if normal.isValid():
                self._normal_frame_offset = (
                    normal.x() - rect["x"],
                    normal.y() - rect["y"],
                )
        except Exception:
            logging.debug("observe normal rect failed", exc_info=True)

    def _save_window_geometry(self) -> None:
        """保存全域 window_geometry；失敗靜默降級（不得阻止退出/關窗）。

        最小化時保留舊資料（hybrid 啟動的最小化不可污染正常幾何）；
        最大化時一般尺寸取 Qt 的 normalGeometry()（geometry() 此時是
        最大化後矩形，不可當一般尺寸存），並扣除正常狀態下觀測到的
        frame 偏移。normalGeometry() 無效（剛以最大化還原）時回退
        本會話記住的正常矩形，再回退舊磁碟值、目前 geometry()。
        """
        try:
            if self.isMinimized():
                return
            config = self._load_config()
            maximized = self.isMaximized()
            if maximized:
                normal = self.normalGeometry()
                if normal.isValid() and normal.width() > 0 and normal.height() > 0:
                    dx, dy = getattr(self, "_normal_frame_offset", (0, 0))
                    rect = {
                        "x": normal.x() - dx,
                        "y": normal.y() - dy,
                        "width": normal.width(),
                        "height": normal.height(),
                    }
                elif getattr(self, "_last_normal_rect", None):
                    rect = dict(self._last_normal_rect)
                else:
                    old = config.get("window_geometry")
                    if _valid_window_geometry(old):
                        rect = {k: old[k] for k in ("x", "y", "width", "height")}
                    else:
                        rect = {
                            "x": self.x(),
                            "y": self.y(),
                            "width": self.width(),
                            "height": self.height(),
                        }
            else:
                rect = {
                    "x": self.x(),
                    "y": self.y(),
                    "width": self.width(),
                    "height": self.height(),
                }
                self._last_normal_rect = dict(rect)
            config["window_geometry"] = {**rect, "maximized": bool(maximized)}
            self._save_config(config)
        except Exception:
            logging.debug("save window geometry failed", exc_info=True)

    def _restore_window_geometry(self) -> None:
        """還原全域 window_geometry（在第一次顯示前呼叫）。

        無有效舊資料 → 維持 __init__ 的 900x650 + showEvent 置中。
        成功還原 → 設 _centered_once，避免 showEvent 再次置中覆蓋。
        """
        try:
            geo = self._load_config().get("window_geometry")
            if not _valid_window_geometry(geo):
                return
            available = [s.availableGeometry() for s in QApplication.screens()]
            rect = QRect(int(geo["x"]), int(geo["y"]), int(geo["width"]), int(geo["height"]))
            clamped = _clamp_window_rect(rect, available)
            if clamped is None:
                return  # 中心點不在任何可用螢幕 → 預設置中
            self._centered_once = True
            self.move(clamped.x(), clamped.y())
            self.resize(clamped.width(), clamped.height())
            self._last_normal_rect = {
                "x": clamped.x(),
                "y": clamped.y(),
                "width": clamped.width(),
                "height": clamped.height(),
            }
            if geo["maximized"]:
                self.showMaximized()
        except Exception:
            logging.debug("restore window geometry failed", exc_info=True)

    def _deferred_init(self):
        try:
            self._status_bar.showMessage(T("status.loading_windows"))
            self._refresh_window_list()

            self._status_bar.showMessage(T("status.loading_task"))
            self._refresh_task_list()

            config_error = self._rule_config_ctrl.get_load_error()
            if config_error:
                msg = T(
                    "dialog.config_load_failed_msg",
                    path=config_error.path,
                    error=config_error.reason,
                )
                _main_loop_mod.log_main(msg)
                self._status_bar.showMessage(msg)
                QMessageBox.warning(self, T("dialog.config_load_failed"), msg)

            self._restore_last_state()
            self._maybe_show_startup_guide()

            self._update_interaction_mode_label()

            config = self._load_config()
            updated_ver = config.pop("just_updated", None)
            if updated_ver:
                self._save_config(config)
                QTimer.singleShot(
                    4000,
                    lambda v=updated_ver: (
                        self._status_bar.showMessage(T("status.update_complete", v=v), 8000),
                        self._notif_stack.push(T("step_form.update_toast", v=v)),
                    ),
                )

            # 清掃上次更新遺留的 TEMP 暫存（updater.exe 自身影像鎖會留下 ~450MB 殘骸）
            try:
                _updater_mod.clean_stale_temp_dirs()
            except Exception:
                logging.debug("clean_stale_temp_dirs failed", exc_info=True)

            QTimer.singleShot(3000, lambda: self._check_version(force=False))

            QTimer.singleShot(100, self._init_input_async)
        except Exception as e:
            logging.exception("deferred init failed")
            self._status_bar.showMessage(T("status.partial_init_error", e=e))

    def _init_input_async(self):
        self._update_input_status(True)
        self._status_bar.showMessage("✔ Input 已就緒", 3000)

    def _maybe_show_startup_guide(self):
        config = self._load_config()
        if config.get("hide_startup_guide", False):
            return
        config["hide_startup_guide"] = True
        self._save_config(config)
        self._notif_stack.push(T("ui.start_guide"))

    def _restore_last_state(self):
        config = self._load_config()

        last_win = config.get("last_window", "")
        if last_win:
            combo = self._window_combo
            idx = combo.findText(last_win)
            was_blocked = combo.blockSignals(True)
            try:
                if idx >= 0:
                    self._applying_task_window = True
                    try:
                        combo.setCurrentIndex(idx)
                    finally:
                        self._applying_task_window = False
                else:
                    # 上次視窗已不存在：保持未選取，placeholder 說明原因
                    combo.setCurrentIndex(-1)
                    combo.setPlaceholderText(T("status.last_window_not_found", title=last_win))
                    self._status_bar.showMessage(T("status.last_window_not_found", title=last_win))
            finally:
                combo.blockSignals(was_blocked)
        last_task = config.get("last_task", "")
        if last_task:
            idx = self._task_combo.findText(last_task)
            if idx >= 0:
                self._task_combo.setCurrentIndex(idx)

    def _setup_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(6, 6, 6, 6)

        # === Top toolbar ===
        toolbar = QHBoxLayout()

        # -- Window section --
        self._window_combo = _WindowCombo(self._refresh_window_list)
        self._window_combo.setMinimumWidth(250)
        self._window_combo.setPlaceholderText(T("status.select_window"))
        toolbar.addWidget(QLabel(T("main.window")))
        toolbar.addWidget(self._window_combo)

        toolbar.addSpacing(8)
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.VLine)
        sep.setFrameShadow(QFrame.Shadow.Sunken)
        toolbar.addWidget(sep)
        toolbar.addSpacing(8)

        # -- Task section --
        self._task_combo = _NoWheelCombo()
        self._task_combo.setMinimumWidth(160)
        self._task_combo.setToolTip(T("tooltip.task_combo"))
        self._task_new_btn = QPushButton("＋")
        self._task_new_btn.setFixedWidth(28)
        self._task_new_btn.setToolTip(T("tooltip.task_new"))
        self._task_rename_btn = QPushButton("✏️")
        self._task_rename_btn.setFixedWidth(28)
        self._task_rename_btn.setToolTip(T("tooltip.task_rename"))
        self._task_del_btn = QPushButton("🗑")
        self._task_del_btn.setFixedWidth(28)
        self._task_del_btn.setToolTip(T("tooltip.task_delete"))
        self._task_import_btn = QPushButton(T("main.import_task"))
        self._task_import_btn.setToolTip(T("tooltip.task_import"))
        self._task_export_btn = QPushButton(T("main.export_task"))
        self._task_export_btn.setToolTip(T("tooltip.task_export"))
        toolbar.addWidget(QLabel(T("main.task")))
        toolbar.addWidget(self._task_combo)
        toolbar.addWidget(self._task_new_btn)
        toolbar.addWidget(self._task_rename_btn)
        toolbar.addWidget(self._task_del_btn)
        # UX 2B-10：匯入／匯出／分享收納至「任務管理」選單（低頻任務管理操作）；
        # 原按鈕物件保留（文字/tooltip/handler/enabled 條件不變），選單項目經
        # QAction 轉發到原按鈕的 click()，仍走同一條 handler 連接。
        self._task_share_btn = QPushButton("🌐 " + T("main.share_task"))
        self._task_share_btn.setToolTip(T("tooltip.task_share"))
        _share_menu = QMenu(self)
        _share_menu.setTitle("🌐 " + T("main.share_task"))
        _share_menu.addAction(T("share.open_folder"), self._open_tasks_folder)
        _share_menu.addAction(T("share.go_website"), self._open_share_website)
        self._task_menu = QMenu(self)
        self._task_import_action = self._task_menu.addAction(
            self._task_import_btn.text(), self._task_import_btn.click
        )
        self._task_export_action = self._task_menu.addAction(
            self._task_export_btn.text(), self._task_export_btn.click
        )
        self._task_menu.addSeparator()
        self._task_menu.addMenu(_share_menu)
        self._task_menu_btn = QPushButton(T("main.task_menu"))
        self._task_menu_btn.setMenu(self._task_menu)
        toolbar.addWidget(self._task_menu_btn)

        # -- Action section --
        self._btn_toggle = QPushButton(T("step_form.start_btn"))
        self._btn_toggle.setMinimumWidth(80)
        self._btn_toggle.setToolTip(T("tooltip.toggle"))
        self._debug_btn = QPushButton(T("main.ocr_debug"))
        self._debug_btn.setToolTip(T("tooltip.debug"))
        self._record_btn = QPushButton(T("record.start"))
        self._record_btn.setToolTip(T("record.tooltip"))
        toolbar.addWidget(self._btn_toggle)
        toolbar.addWidget(self._debug_btn)
        toolbar.addWidget(self._record_btn)
        toolbar.addStretch()
        self._sponsor_btn = QPushButton(T("main.sponsor"))
        self._sponsor_btn.setToolTip(T("tooltip.sponsor"))
        self._sponsor_btn.clicked.connect(self._open_sponsor)
        self._settings_btn = QPushButton(T("main.settings"))
        self._settings_btn.setToolTip(T("tooltip.settings"))
        self._settings_btn.clicked.connect(self._open_settings)
        self._about_btn = QPushButton(T("main.about"))
        self._about_btn.setToolTip(T("tooltip.about", version=__version__, author=__author__))
        self._about_btn.clicked.connect(self._show_about)
        self._guide_btn = QPushButton(T("main.guide"))
        self._guide_btn.setToolTip(T("tooltip.guide"))
        self._guide_btn.clicked.connect(self._open_guide)
        self._update_btn = QPushButton(T("main.update"))
        self._update_btn.setToolTip(T("tooltip.update"))
        self._update_btn.clicked.connect(lambda: self._check_version(force=True))
        # UX 2B-10：贊助／設定／關於／指南／更新收納至「更多」選單（低頻資訊操作）；
        # 原按鈕物件保留，選單項目經 QAction 轉發到原按鈕的 click()。
        self._more_menu = QMenu(self)
        self._sponsor_action = self._more_menu.addAction(
            self._sponsor_btn.text(), self._sponsor_btn.click
        )
        self._settings_action = self._more_menu.addAction(
            self._settings_btn.text(), self._settings_btn.click
        )
        self._about_action = self._more_menu.addAction(
            self._about_btn.text(), self._about_btn.click
        )
        self._guide_action = self._more_menu.addAction(
            self._guide_btn.text(), self._guide_btn.click
        )
        self._update_action = self._more_menu.addAction(
            self._update_btn.text(), self._update_btn.click
        )
        self._more_menu_btn = QPushButton(T("main.more_menu"))
        self._more_menu_btn.setMenu(self._more_menu)
        toolbar.addWidget(self._more_menu_btn)
        layout.addLayout(toolbar)

        # === Middle: stacked pages (rules / OCR debug) ===
        self._main_stack = QStackedWidget()

        # -- Page 0: rules --
        rules_page = QWidget()
        outer_layout = QVBoxLayout(rules_page)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        rules_layout = QHBoxLayout()
        rules_layout.setContentsMargins(0, 0, 0, 0)

        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.addWidget(QLabel(T("main.rule_list")))

        # UX 2B-04：規則樹搜尋（即時過濾，僅隱藏/顯示節點，不改底層資料）
        self._rule_search_edit = QLineEdit()
        self._rule_search_edit.setPlaceholderText(T("ui.rule_search_placeholder"))
        self._rule_search_edit.setClearButtonEnabled(True)
        left_layout.addWidget(self._rule_search_edit)

        self._rule_list = _RuleTreeWidget()
        self._rule_list.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._rule_list.setMinimumWidth(180)
        self._rule_list.setHeaderHidden(True)
        self._rule_list.setAnimated(True)
        self._rule_list.setIndentation(20)
        self._rule_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self._rule_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._rule_list.setMouseTracking(True)
        self._rule_list.setColumnCount(2)
        hdr = self._rule_list.header()
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self._rule_list.customContextMenuRequested.connect(self._on_rule_context_menu)
        left_layout.addWidget(self._rule_list)

        self._rule_hint = QLabel(T("ui.add_first_rule"))
        self._rule_hint.setStyleSheet("color: #888; font-size: 11px;")
        left_layout.addWidget(self._rule_hint)

        self._rule_search_empty = QLabel("")
        self._rule_search_empty.setStyleSheet("color: #888; font-size: 11px;")
        self._rule_search_empty.setWordWrap(True)
        self._rule_search_empty.setVisible(False)
        left_layout.addWidget(self._rule_search_empty)

        rule_btn_bar = QHBoxLayout()
        self._add_group_btn = QPushButton(T("main.add_group"))
        self._add_group_btn.setToolTip(T("tooltip.add_group"))
        self._add_rule_btn = QPushButton(T("main.add_rule"))
        self._add_rule_btn.setToolTip(T("tooltip.add_rule"))
        self._del_rule_btn = QPushButton(T("main.delete"))
        self._del_rule_btn.setToolTip(T("tooltip.delete_rule"))
        self._toggle_all_btn = QPushButton(T("main.toggle_all_on"))
        self._toggle_all_btn.setToolTip(T("tooltip.toggle_all_groups"))
        self._toggle_all_btn.clicked.connect(self._toggle_all_groups)
        rule_btn_bar.addWidget(self._add_group_btn)
        rule_btn_bar.addWidget(self._add_rule_btn)
        rule_btn_bar.addWidget(self._del_rule_btn)
        rule_btn_bar.addWidget(self._toggle_all_btn)
        left_layout.addLayout(rule_btn_bar)

        rules_layout.addWidget(left_widget, 1)

        # Right: stacked edit panel (guide / form)
        self._edit_stack = QStackedWidget()

        # -- Page 0: guide --
        guide_page = QWidget()
        guide_layout = QVBoxLayout(guide_page)
        guide_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        guide_label = QLabel(
            T("guide.usage")
            + T("guide.step1")
            + T("guide.step2")
            + T("guide.step3")
            + T("guide.step4")
            + T("guide.step5")
            + T("step_form.detect_hint")
            + "▸ "
            + T("guide.advanced")
            + T("guide.advanced2")
            + T("guide.advanced3")
        )
        guide_label.setStyleSheet("color: #666; font-size: 13px;")
        guide_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        guide_layout.addWidget(guide_label)
        self._edit_stack.addWidget(guide_page)

        # -- Page 1: step-based edit form --
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self._edit_panel = QWidget()
        edit_layout = QVBoxLayout(self._edit_panel)
        edit_layout.setContentsMargins(4, 4, 4, 4)

        # Name + enabled header
        name_row = QHBoxLayout()
        name_row.addWidget(QLabel(T("main.name")))
        self._edit_name = QLineEdit()
        name_row.addWidget(self._edit_name, 1)
        name_row.addWidget(QLabel(T("main.enabled")))
        self._edit_enabled = QCheckBox()
        name_row.addWidget(self._edit_enabled)
        name_row.addWidget(QLabel(T("main.background")))
        self._edit_background = QCheckBox(T("ui.background_monitor"))
        self._edit_background.setToolTip(T("ui.background_monitor_hint"))
        name_row.addWidget(self._edit_background)
        self._edit_quiet = QCheckBox(T("main.quiet_log"))
        self._edit_quiet.setToolTip(T("main.quiet_log_hint"))
        name_row.addWidget(self._edit_quiet)
        edit_layout.addLayout(name_row)

        notes_row = QVBoxLayout()
        notes_row.addWidget(QLabel(T("main.notes")))
        self._edit_notes = QPlainTextEdit()
        self._edit_notes.setPlaceholderText(T("format.notes"))
        self._edit_notes.setMinimumHeight(60)
        self._edit_notes.textChanged.connect(self._auto_size_notes)
        notes_row.addWidget(self._edit_notes, 1)
        edit_layout.addLayout(notes_row)
        self._auto_size_notes()

        edit_layout.addWidget(QLabel(T("main.step_list")))

        self._step_list = _StepListWidget()
        self._step_list.set_roi_callback(self._screenshot_ctrl.open_roi_selector)
        self._step_list.set_capture_callback(self._screenshot_ctrl.open_capture_region)
        self._step_list.set_click_pick_callback(self._on_pick_coord)
        self._step_list.set_rules_provider(lambda: list(self._rules))
        self._step_list.set_groups_provider(lambda: self._groups)
        self._step_list.set_window_title_callback(lambda: self._window_combo.currentText())
        self._step_list.set_task_path_callback(
            lambda: (
                str(_rule_mod.get_tasks_dir() / f"{self._current_task}.json")
                if self._current_task
                else ""
            )
        )
        self._step_list.set_expand_policy_provider(
            lambda: (
                bool(self._rule_config_ctrl.get_setting(self, "auto_expand_advanced", False)),
                str(self._rule_config_ctrl.get_setting(self, "auto_expand_depth", "1")),
            )
        )
        edit_layout.addWidget(self._step_list, 1)

        # Add step dropdown
        add_dropdown = QPushButton(T("ui.add_step"))
        add_dropdown.setToolTip(T("tooltip.add_step"))
        add_menu = QMenu(self)
        step_types = [
            ("detect", T("step.detect_label"), T("step_form.step_detect_desc")),
            ("match_image", T("step.match_image_label"), T("step_form.step_match_image_desc")),
            ("compare", T("step.compare_label"), T("step_form.step_compare_desc")),
            ("sum", T("step.sum_label"), T("step_form.step_sum_desc")),
            ("click", T("step.click_label"), T("step_form.step_click_desc")),
            ("key", T("step.key_label"), T("step_form.step_key_desc")),
            ("drag", T("step.drag_label"), T("step_form.step_drag_desc")),
            ("scroll", T("step.scroll_label"), T("step_form.step_scroll_desc")),
            ("wait", T("step.wait_label"), T("step_form.step_wait_desc")),
            ("jump", T("step.jump_label"), T("step_form.step_jump_desc")),
            ("notify", T("step.notify_label"), T("step_form.step_notify_desc")),
        ]
        for st, label, tip in step_types:
            action = add_menu.addAction(label)
            action.setData(st)
            action.setToolTip(tip)
            action.triggered.connect(lambda checked, t=st: self._add_step(t))
        add_dropdown.setMenu(add_menu)
        edit_layout.addWidget(add_dropdown)

        # Save indicator + Test
        self._saved_label = QLabel(T("status.saved"))
        self._saved_label.setStyleSheet("color: #4caf50; font-weight: bold;")
        self._saved_label.setVisible(False)
        self._edit_test_btn = QPushButton(T("ui.test"))
        self._edit_test_btn.setEnabled(False)
        self._edit_test_btn.setVisible(False)
        # B4：測試進行中的取消鈕（預設隱藏；只在 _set_test_running(True) 顯示）。
        # 取消在 dry-run 步驟之間生效，不會打斷進行中的單一 OCR。
        self._edit_test_cancel_btn = QPushButton(T("test.cancel_btn"))
        self._edit_test_cancel_btn.setVisible(False)
        self._edit_test_cancel_btn.setToolTip(T("test.cancel_tooltip"))
        self._open_log_btn = QPushButton(T("main.log"))
        self._open_log_btn.setToolTip(T("tooltip.open_log"))
        self._open_log_btn.setStyleSheet("color: #888888;")
        self._open_log_btn.clicked.connect(self._open_log_viewer)
        btn_row = QWidget()
        btn_layout = QHBoxLayout(btn_row)
        btn_layout.setContentsMargins(0, 0, 0, 0)
        btn_layout.addWidget(self._saved_label)
        btn_layout.addWidget(self._edit_test_btn)
        btn_layout.addWidget(self._edit_test_cancel_btn)
        btn_layout.addStretch()
        btn_layout.addWidget(self._open_log_btn)
        edit_layout.addWidget(btn_row)

        scroll.setWidget(self._edit_panel)
        self._edit_stack.addWidget(scroll)
        self._edit_stack.setCurrentIndex(0)
        rules_layout.addWidget(self._edit_stack, 2)

        outer_layout.addLayout(rules_layout, 1)

        self._exec_log_toggle = QPushButton(T("exec_log.toggle"))
        self._exec_log_toggle.setStyleSheet(
            "text-align: left; padding: 2px 8px; font-size: 11px; border: none; color: #666;"
        )
        self._exec_log_toggle.clicked.connect(self._on_exec_log_toggle)
        outer_layout.addWidget(self._exec_log_toggle)

        self._exec_log_widget = ExecutionLogWidget()
        self._exec_log_widget._on_clear = lambda: (
            self._loop.clear_execution_log() if getattr(self, "_loop", None) else None
        )
        self._exec_log_widget.locate_requested.connect(self._on_exec_log_locate)
        self._exec_log_widget.setVisible(False)
        outer_layout.addWidget(self._exec_log_widget)

        self._main_stack.addWidget(rules_page)

        # -- Page 1: OCR debug --
        self._debug_page = QWidget()
        debug_page_layout = QVBoxLayout(self._debug_page)
        debug_page_layout.setContentsMargins(0, 0, 0, 0)
        debug_top_bar = QHBoxLayout()
        self._debug_back_btn = QPushButton(T("ui.back_to_rules"))
        debug_top_bar.addWidget(self._debug_back_btn)
        debug_top_bar.addStretch()
        debug_page_layout.addLayout(debug_top_bar)
        self._debug_page_layout = debug_page_layout

        self._main_stack.addWidget(self._debug_page)
        self._main_stack.setCurrentIndex(0)
        layout.addWidget(self._main_stack)

        # === Status bar ===
        self._status_bar = QStatusBar()
        self._status_bar.showMessage(T("main.ready"))
        # UX3-07：執行目標（群組／規則／步驟）——讓使用者一眼看出「現在在跑什麼」。
        # permanent widget 不受 showMessage 影響；內容由 _update_exec_target_label 更新。
        self._exec_target_label = QLabel("")
        self._exec_target_label.setStyleSheet(
            "color: #4fc3f7; font-size: 11px; padding-right: 8px;"
        )
        self._exec_target_label.setToolTip(T("status.exec_target.tooltip"))
        self._status_bar.addPermanentWidget(self._exec_target_label)
        self._perf_label = QLabel(T("fps.idle"))
        self._perf_label.setStyleSheet("color: #888; font-size: 11px; padding-right: 8px;")
        self._perf_label.setToolTip(T("fps.tooltip"))
        self._status_bar.addPermanentWidget(self._perf_label)
        self._input_status_label = QLabel("🟢 Input")
        self._input_status_label.setStyleSheet(
            "color: #27AE60; font-size: 11px; padding-right: 8px;"
        )
        self._status_bar.addPermanentWidget(self._input_status_label)
        # 狀態列互動方法按鈕：點擊 InstantPopup 選單切換，文字/勾選由
        # _update_interaction_mode_label() 同步；permanent widget 不受 showMessage 影響。
        self._interaction_mode_label = QToolButton()
        self._interaction_mode_label.setStyleSheet(
            "color: #888; font-size: 11px; padding-right: 8px;"
        )
        self._interaction_mode_label.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self._interaction_mode_label.setToolTip(
            T("settings.interaction_mode.tooltip") + "\n" + T("status.mode_switch.records_task")
        )
        _mode_menu = QMenu(self)
        self._interaction_mode_actions: dict[str, object] = {}
        for _key, _mode in (
            ("combo.interaction_fg", "pynput"),
            ("combo.interaction_bg_frida", "frida"),
            ("combo.interaction_hybrid", "hybrid"),
        ):
            _act = _mode_menu.addAction(T(_key))
            _act.setCheckable(True)
            _act.triggered.connect(lambda _checked=False, m=_mode: self._on_status_mode_selected(m))
            self._interaction_mode_actions[_mode] = _act
        self._interaction_mode_label.setMenu(_mode_menu)
        self._status_bar.addPermanentWidget(self._interaction_mode_label)
        self._perf_timer = QTimer()
        self._perf_timer.timeout.connect(self._update_perf_display)
        self._perf_timer.start(1000)
        self._bg_perf = _perf_mod.PerformanceMonitor(max_cps=999)
        self._bg_perf.start()
        self._status_timer = QTimer()
        self._status_timer.timeout.connect(self._update_rule_status)
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(500)
        self._save_timer.timeout.connect(self._do_debounced_save)
        self.setStatusBar(self._status_bar)
        QTimer.singleShot(3000, self._check_version)

    def _connect_signals(self):
        self._window_combo.currentTextChanged.connect(self._on_window_changed)
        self._window_combo.currentTextChanged.connect(self._on_window_selected)
        self._btn_toggle.clicked.connect(self._toggle_start)
        self._add_group_btn.clicked.connect(self._add_group)
        self._add_rule_btn.clicked.connect(self._add_rule)
        self._del_rule_btn.clicked.connect(self._delete_rule)
        self._rule_search_edit.textChanged.connect(self._on_rule_search_changed)
        self._rule_list.currentItemChanged.connect(self._on_rule_selected)
        self._rule_list.itemCollapsed.connect(self._on_rule_item_collapsed)
        self._rule_list.itemExpanded.connect(self._on_rule_item_expanded)
        self._rule_list.itemDoubleClicked.connect(self._on_item_double_clicked)

        self._rule_list.reordered.connect(self._on_rules_reordered)
        self._edit_name.editingFinished.connect(self._on_name_changed)
        self._edit_test_btn.clicked.connect(self._test_ctrl.on_test_rule)
        self._edit_test_cancel_btn.clicked.connect(self._test_ctrl.cancel)
        self._edit_enabled.stateChanged.connect(self._on_enabled_changed)
        self._edit_background.stateChanged.connect(self._on_background_changed)
        self._edit_quiet.stateChanged.connect(self._on_quiet_changed)
        self._edit_notes.textChanged.connect(self._on_notes_changed)
        self._debug_btn.clicked.connect(self._switch_to_debug)
        self._debug_back_btn.clicked.connect(self._switch_to_rules)
        self._record_btn.clicked.connect(self._on_record_clicked)
        self._task_combo.currentTextChanged.connect(self._on_task_changed)
        self._task_new_btn.clicked.connect(self._on_task_new)
        self._task_rename_btn.clicked.connect(self._on_task_rename)
        self._task_del_btn.clicked.connect(self._on_task_delete)
        self._task_import_btn.clicked.connect(self._on_task_import)
        self._task_export_btn.clicked.connect(self._on_task_export)

        self._step_list.steps_changed.connect(self._on_steps_changed)
        self._signals.window_lost_signal.connect(self._on_window_lost_from_thread)
        self._signals.test_done_signal.connect(self._show_test_result)
        self._signals.sum_signal.connect(self._on_sum_result)
        self._signals.sum_hide_signal.connect(self._sum_overlay.fade_out)
        self._signals.info_signal.connect(lambda msg: self._status_bar.showMessage(msg, 3000))
        self._signals.warning_signal.connect(
            lambda msg: self._status_bar.showMessage(f"⚠ {msg}", 5000)
        )
        self._signals.warning_signal.connect(self._notif_stack.push)
        self._signals.resource_warning_signal.connect(self._on_resource_warning)
        self._signals.bg_fail_signal.connect(self._on_bg_fail)
        self._signals.black_fail_signal.connect(self._on_black_fail)
        self._signals.window_recovered_signal.connect(self._on_window_recovered)
        self._signals.error_signal.connect(
            lambda msg: QMessageBox.warning(self, T("dialog.engine_error"), msg)
        )
        self._signals.finished.connect(self._on_loop_finished)

    def _setup_shortcuts(self):
        QShortcut(QKeySequence("Ctrl+N"), self, self._add_rule)
        QShortcut(QKeySequence("Delete"), self, self._delete_rule)

    def _on_ocr_health(self, msg: str):
        self._status_bar.showMessage(f"⚠ {msg}", 8000)

    def _on_sum_result(self, x: int, y: int, w: int, h: int, total: int, count: int):
        hwnd = getattr(self._loop, "_window_hwnd", None) if self._loop else None
        self._sum_overlay.show_sum(
            x, y, w, h, T("sum_overlay.text", total=total, count=count), hwnd
        )

    def _on_resource_warning(self, msg: str):
        self._status_bar.showMessage(f"⚠ {msg}", 5000)
        if self._rule_config_ctrl.get_setting(self, "notify_resource_warn"):
            self._notif_stack.push(msg)

    def _update_input_status(self, connected: bool):
        if connected:
            self._input_status_label.setText("🟢 Input")
            self._input_status_label.setStyleSheet(
                "color: #27AE60; font-size: 11px; padding-right: 8px;"
            )
        else:
            self._input_status_label.setText("🔴 Input")
            self._input_status_label.setStyleSheet(
                "color: #E74C3C; font-size: 11px; padding-right: 8px;"
            )

    # === Window list ===
    def _on_window_selected(self, title: str):
        if title and self._current_task:
            task_path = str(_rule_mod.get_tasks_dir() / f"{self._current_task}.json")
            set_task_window(task_path, title)
            if not self._applying_task_window:
                set_task_interaction_mode(
                    task_path,
                    self._rule_config_ctrl.get_setting(self, "interaction_mode", "pynput"),
                )

    def _refresh_window_list(self):
        combo = self._window_combo
        previous = combo.currentText()
        # clear()/addItem() 會自動改 currentIndex 並發 currentTextChanged；
        # 那兩個訊號會寫 last_window 與任務綁定，刷新清單時必須完全靜默。
        was_blocked = combo.blockSignals(True)
        try:
            combo.clear()
            windows = list_windows()
            if not windows:
                combo.setPlaceholderText(T("status.window_not_found"))
            else:
                combo.setPlaceholderText(T("main.window") + " " + T("status.no_window"))
                for w in windows:
                    combo.addItem(w)
            if previous and previous in windows:
                combo.setCurrentIndex(combo.findText(previous))
            else:
                # 原視窗消失（或本來就沒選）：不自動選第一個
                combo.setCurrentIndex(-1)
                if previous:
                    combo.setPlaceholderText(T("status.last_window_not_found", title=previous))
        finally:
            combo.blockSignals(was_blocked)

    # === Last window ===
    def _on_window_changed(self, title: str):
        if not title:
            return
        config = self._load_config()
        config["last_window"] = title
        self._save_config(config)
        if hasattr(self, "_debug_panel") and self._debug_panel is not None:
            self._debug_panel._window_title = title
            self._debug_panel.clear_results()

    def _update_perf_display(self):
        if self._loop is None:
            stats = self._bg_perf.get_stats()
            text = T(
                "fps.active",
                fps="--",
                cpu=f"{stats['cpu_pct']:.0f}",
                sys=f"{stats['sys_cpu_pct']:.0f}",
                mem=f"{stats['memory_mb']:.0f}",
                click_rate="--",
            )
            self._perf_label.setText(text)
            self._perf_label.setStyleSheet("color: #888; font-size: 11px; padding-right: 8px;")
            return
        stats = self._loop.get_perf_stats()
        fps = stats["fps"]
        cpu = stats["cpu_pct"]
        mem = stats["memory_mb"]
        click_rate = stats["click_rate"]
        text = T(
            "fps.active",
            fps=f"{fps:.1f}",
            cpu=f"{cpu:.0f}",
            sys=f"{stats.get('sys_cpu_pct', 0.0):.0f}",
            mem=f"{mem:.0f}",
            click_rate=f"{click_rate:.0f}",
        )
        if cpu > 80:
            text += " " + T("fps.warn_cpu")
            self._perf_label.setStyleSheet("color: #e67e22; font-size: 11px; padding-right: 8px;")
        elif mem > 500:
            text += " " + T("fps.warn_mem")
            self._perf_label.setStyleSheet("color: #e67e22; font-size: 11px; padding-right: 8px;")
        else:
            self._perf_label.setStyleSheet("color: #888; font-size: 11px; padding-right: 8px;")
        self._perf_label.setText(text)

    def _update_exec_target_label(self) -> None:
        """UX3-07：狀態列顯示「現在在跑什麼」（群組／規則／步驟）。

        由既有的 1 秒 _status_timer 觸發（不新增高頻 timer）；只在文字變化時
        setText，符合效能紅線（每 tick 工作量與新增資料成正比）。

        顯示的是「本幀實際評估到的規則」，不是「最後觸發的規則」——條件尚未
        成立的規則不會觸發，但程式仍在評估它，只看樹上的藍色標示會失真。
        """
        target = None
        loop = self._loop
        if loop is not None and getattr(loop, "is_running", False):
            getter = getattr(loop, "get_execution_target", None)
            if getter is not None:
                target = getter()
        text = ""
        if target:
            text = T(
                "status.exec_target",
                group=target.get("group_name") or "",
                rule=target.get("rule_name") or "",
            )
            total = target.get("step_total") or 0
            if total > 0:
                text += T(
                    "status.exec_target.step",
                    step=(target.get("step_idx") or 0) + 1,
                    total=total,
                )
        if self._exec_target_label.text() != text:
            self._exec_target_label.setText(text)

    def _update_interaction_mode_label(self):
        """Update the interaction mode button text + menu check in the status bar."""
        mode = self._rule_config_ctrl.get_setting(self, "interaction_mode")
        mode_map = {
            "pynput": f"🟢 {T('combo.interaction_fg')}",
            "frida": f"🟣 {T('combo.interaction_bg_frida')}",
            "hybrid": f"🟠 {T('combo.interaction_hybrid')}",
        }
        effective = mode if mode in mode_map else "pynput"
        self._interaction_mode_label.setText(mode_map[effective])
        for m, act in getattr(self, "_interaction_mode_actions", {}).items():
            act.blockSignals(True)
            try:
                act.setChecked(m == effective)
            finally:
                act.blockSignals(False)

    def _on_status_mode_selected(self, mode: str) -> None:
        """狀態列按鈕切換互動方法：與設定視窗共用雙寫/回滾 helper。

        成功後與 _open_settings() 相同地 reset GUI 與 MainLoop 兩份快取，
        執行中 MainLoop 下一幀/下一動作即採用新模式（不重建 loop/backend）。
        失敗時不更新按鈕顯示，避免 UI 與實際設定不一致。
        """
        if mode not in ("pynput", "frida", "hybrid"):
            return
        if mode == self._rule_config_ctrl.get_setting(self, "interaction_mode", "pynput"):
            return
        task_path = ""
        old_task_mode = None
        if getattr(self, "_current_task", ""):
            task_path = str(_rule_mod.get_tasks_dir() / f"{self._current_task}.json")
            old_task_mode = get_task_interaction_mode(task_path)
        old_config = dict(self._load_config())
        config = dict(old_config)
        config["interaction_mode"] = mode
        ok, stage = _commit_config_and_task_mode(
            self,
            old_config=old_config,
            config=config,
            new_mode=mode,
            task_path=task_path,
            old_task_mode=old_task_mode,
        )
        if not ok:
            self._report_status_mode_failed(stage, task_path)
            return
        self._rule_config_ctrl.reset_cache()
        if self._loop:
            self._loop._config_store.reset_cache()
        self._update_interaction_mode_label()

    def _report_status_mode_failed(self, stage: str, task_path: str) -> None:
        """狀態列切換失敗的提示：訊息與設定視窗一致（無對話框可 block）。"""
        config_path = str(getattr(self, "_config_path", ""))
        if stage == "rollback":
            message = T(
                "notif.settings_rollback_failed",
                config_path=config_path,
                task_path=task_path,
            )
            get_conflict = getattr(self._rule_config_ctrl, "get_save_conflict", None)
            conflict = get_conflict() if get_conflict is not None else None
            if conflict is not None:
                message += "\n\n" + T(
                    "dialog.config_external_change_msg",
                    path=getattr(conflict, "path", config_path),
                    error=getattr(conflict, "reason", str(conflict)),
                )
            QMessageBox.critical(self, T("dialog.warning"), message)
            return
        if stage == "task":
            QMessageBox.critical(
                self,
                T("dialog.warning"),
                f"{T('dialog.cannot_write')}\n{task_path}",
            )
            return
        error_ctrl = self._rule_config_ctrl
        get_save_conflict = getattr(error_ctrl, "get_save_conflict", None)
        save_conflict = get_save_conflict() if get_save_conflict is not None else None
        if save_conflict is not None:
            path = getattr(save_conflict, "path", config_path)
            reason = getattr(save_conflict, "reason", str(save_conflict))
            message = T("dialog.config_external_change_msg", path=path, error=reason)
            message += "\n\n" + T("notif.settings_reopen_required")
            QMessageBox.critical(self, T("dialog.config_external_change"), message)
            return
        get_load_error = getattr(error_ctrl, "get_load_error", None)
        load_error = get_load_error() if get_load_error is not None else None
        if load_error is not None:
            path = getattr(load_error, "path", config_path)
            reason = getattr(load_error, "reason", str(load_error))
            message = T("dialog.config_load_failed_msg", path=path, error=reason)
            message += "\n\n" + T("notif.settings_reopen_required")
            QMessageBox.critical(self, T("dialog.config_load_failed"), message)
            return
        QMessageBox.critical(
            self,
            T("dialog.warning"),
            T("notif.settings_save_failed", path=config_path),
        )

    def _is_bg_mode(self) -> bool:
        """Check if background mode is active."""
        return self._rule_config_ctrl.get_setting(self, "interaction_mode") != "pynput"

    # === Task list ===
    def _refresh_task_list(self):
        self._rule_config_ctrl.refresh_task_list(self)

    def _notify_drag_legacy_steps(self) -> int:
        """任務載入後提示有幾條拖曳步驟需要修復終點（UX3-02）。

        判定一律以 core `validate_drag_endpoint` 為準；回傳需要修復的步驟數。
        """
        count = 0
        for rule in getattr(self, "_rules", []) or []:
            for step in getattr(rule, "steps", []) or []:
                if getattr(step, "type", "") != "drag":
                    continue
                params = getattr(step, "params", None)
                if _validate_drag_endpoint(params).get("status") == "needs_repair":
                    count += 1
        if count:
            self._notif_stack.push(T("notif.drag_legacy_steps", count=count))
        return count

    def _task_load_failed_message(self) -> str:
        err = self._task_load_error
        if err is None:
            return T("dialog.task_load_failed")
        return T("dialog.task_load_failed_msg", path=err.path, error=err.reason)

    def _report_task_save_failed(self, path: str | None = None) -> None:
        if path is None:
            path = str(_rule_mod.get_tasks_dir() / f"{self._current_task}.json")
        QMessageBox.critical(
            self,
            T("dialog.warning"),
            T("notif.task_save_failed", path=path),
        )

    def _restore_task_selection(self) -> None:
        self._task_combo.blockSignals(True)
        try:
            idx = self._task_combo.findText(self._current_task)
            if idx >= 0:
                self._task_combo.setCurrentIndex(idx)
        finally:
            self._task_combo.blockSignals(False)

    def _on_task_changed(self, name: str):
        if self._task_load_failed:
            if self._save_timer.isActive():
                self._save_timer.stop()
        else:
            if not (self._loop and self._loop.is_running) and self._save_timer.isActive():
                self._save_timer.stop()
                self._save_current_rule()
            if not self._flush_save():
                self._restore_task_selection()
                self._report_task_save_failed()
                return
        # UX 2B-04：切換任務不殘留上一個任務的搜尋文字／展開快照／錯誤選取。
        # 用 getattr 守門：fake 測試替身（SimpleNamespace）沒有搜尋 widget 時跳過。
        _search_edit = getattr(self, "_rule_search_edit", None)
        if _search_edit is not None and _search_edit.text():
            _search_edit.blockSignals(True)
            try:
                _search_edit.clear()
            finally:
                _search_edit.blockSignals(False)
        self._search_saved_expanded = None
        self._selected_rule_id = None
        if not name:
            logging.debug("[task changed] rules=0")
            self._rules = []
            self._current_task = ""
            self._task_load_failed = False
            self._task_load_error = None
            self._task_load_failed_notified = False
            self._refresh_rule_list()
            self._save_gen = 0
            _apply_save_state(self, "saved")
            return
        self._current_task = name
        self._task_load_failed = False
        self._task_load_error = None
        self._task_load_failed_notified = False
        task_path = str(_rule_mod.get_tasks_dir() / f"{name}.json")
        try:
            rules = load_task(name)
            groups = load_groups(task_path)
        except RuleFileError as e:
            self._task_load_failed = True
            self._task_load_error = e
            self._rules = []
            self._groups = []
            self._selected_rule_id = None
            self._refresh_rule_list()
            self._update_edit_enabled(not (self._loop and self._loop.is_running))
            msg = T("dialog.task_load_failed_msg", path=e.path, error=e.reason)
            _main_loop_mod.log_main(msg)
            self._status_bar.showMessage(msg)
            QMessageBox.critical(self, T("dialog.task_load_failed"), msg)
            return
        self._rules = rules
        _main_loop_mod.log_main(T("notif.task_loaded", name=name, count=len(self._rules)))
        self._notify_drag_legacy_steps()
        self._groups = groups
        # safety net: remove from uncategorized any rule also in a normal group
        uncat = next((g for g in self._groups if g.id == "__uncategorized__"), None)
        if uncat and uncat.rule_ids:
            normal_ids = set()
            for g in self._groups:
                if g.id != "__uncategorized__":
                    normal_ids.update(g.rule_ids)
            dupes = [rid for rid in uncat.rule_ids if rid in normal_ids]
            for rid in dupes:
                uncat.rule_ids.remove(rid)
            if dupes:
                _main_loop_mod.log_main(
                    T("notif.duplicates_removed", count=len(dupes), names=", ".join(dupes))
                )
        # load collapsed state from task file
        self._collapsed_groups = set()
        try:
            p = Path(task_path)
            if p.exists():
                with open(p, encoding="utf-8") as f:
                    data = json.load(f)
                self._collapsed_groups = set(data.get("_collapsed_groups", []))
        except Exception:
            pass
        config = self._load_config()
        config["last_task"] = name
        self._save_config(config)
        self._refresh_rule_list()
        # UX 2B-03：新任務載入完成：無待儲存變更（前一任務的未存資料已於上方 flush）。
        self._save_gen = 0
        _apply_save_state(self, "saved")
        self._update_edit_enabled(not (self._loop and self._loop.is_running))
        if hasattr(self, "_debug_panel") and self._debug_panel is not None:
            self._debug_panel.clear_results()
        self._status_bar.showMessage(T("format.task_rules", name=name, count=len(self._rules)))
        # 套用任務綁定的互動模式（若有紀錄）
        task_mode = get_task_interaction_mode(task_path)
        if task_mode and self._rule_config_ctrl.get_setting(self, "interaction_mode") != task_mode:
            self._rule_config_ctrl.set_setting(self, "interaction_mode", task_mode)
            self._update_interaction_mode_label()
        # 自動選取任務綁定的視窗（guard 避免覆寫任務模式紀錄）
        saved_window = get_task_window(task_path)
        if saved_window:
            idx = self._window_combo.findText(saved_window)
            if idx >= 0:
                self._applying_task_window = True
                try:
                    self._window_combo.setCurrentIndex(idx)
                finally:
                    self._applying_task_window = False

    def _on_task_new(self):
        from PyQt6.QtWidgets import QInputDialog

        name, ok = QInputDialog.getText(
            self, T("dialog.new_task"), T("dialog.new_task_hint"), text=""
        )
        if not ok or not name.strip():
            return
        name = name.strip()
        existing = list_tasks()
        if name in existing:
            QMessageBox.warning(
                self, T("dialog.task_exists"), T("dialog.task_exists_msg", name=name)
            )
            return
        task_path = str(_rule_mod.get_tasks_dir() / f"{name}.json")
        new_groups = [RuleGroup(id="__default__", name=T("ui.all_rules"))]
        if not save_task_with_groups([], new_groups, task_path):
            QMessageBox.critical(
                self, T("dialog.new_task"), T("notif.task_save_failed", path=task_path)
            )
            return
        self._refresh_task_list()
        idx = self._task_combo.findText(name)
        if idx < 0:
            QMessageBox.warning(self, T("dialog.new_task"), T("dialog.cannot_open"))
            return
        self._task_combo.setCurrentIndex(idx)
        self._status_bar.showMessage(T("notif.task_created", name=name))

    # === 示範錄製 ===

    def _recordings_dir(self) -> Path:
        from core._paths import get_data_path

        return Path(get_data_path("recordings"))

    def _on_record_clicked(self):
        if getattr(self, "_recorder", None) and self._recorder.is_recording:
            self._stop_recording()
        else:
            self._start_recording()

    def _start_recording(self):
        title = self._window_combo.currentText()
        if not title:
            QMessageBox.warning(self, T("dialog.warning"), T("status.no_window"))
            return
        if self._loop and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.warning"), T("record.stop_loop_first"))
            return
        hwnd = get_window_hwnd(title)
        if not hwnd:
            QMessageBox.warning(self, T("dialog.warning"), T("record.no_window_hwnd"))
            return
        if not hasattr(self, "_record_signals"):
            self._record_signals = _RecorderSignals()
            self._record_signals.count_changed.connect(self._on_record_count_changed)
            self._record_signals.error.connect(self._on_record_error)
        ts = time.strftime("session-%Y%m%d-%H%M%S")
        session_dir = self._recordings_dir() / ts
        session_dir.mkdir(parents=True, exist_ok=True)
        self._last_session_dir = session_dir
        if not hasattr(self, "_recorder") or self._recorder is None:
            self._recorder = Recorder()
        ok = self._recorder.start(
            title,
            hwnd,
            str(session_dir),
            on_event=lambda n: self._record_signals.count_changed.emit(n),
            on_error=lambda msg: self._record_signals.error.emit(msg),
            interaction_mode=_get_interaction_mode(),
        )
        if not ok:
            QMessageBox.warning(self, T("dialog.warning"), T("record.start_failed"))
            return
        # 錄製前主動把目標視窗帶到前景，使用者可直接開始操作
        activate_window(title)
        self._record_btn.setText(T("record.stop"))
        self._record_btn.setStyleSheet("color: #E74C3C; font-weight: bold;")
        self._status_bar.showMessage(T("record.recording", title=title), 5000)

    def _stop_recording(self):
        rec = getattr(self, "_recorder", None)
        if rec is None:
            return
        rec.stop()
        self._record_btn.setText(T("record.start"))
        self._record_btn.setStyleSheet("")
        # 與開始時 activate_window(title) 對稱：停止後把工具視窗帶回前景
        self._restore_window()
        n = rec.event_count
        sessions = sorted(p for p in self._recordings_dir().glob("session-*") if p.is_dir())
        if n <= 0:
            empty = getattr(self, "_last_session_dir", None)
            if empty:
                shutil.rmtree(empty, ignore_errors=True)
            self._status_bar.showMessage(T("record.no_events"), 6000)
            return
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(T("record.done_title"))
        box.setText(T("record.done_msg", n=n, m=len(sessions)))
        convert_btn = box.addButton(T("record.btn_convert"), QMessageBox.ButtonRole.AcceptRole)
        keep_btn = box.addButton(T("record.btn_keep"), QMessageBox.ButtonRole.RejectRole)
        discard_btn = box.addButton(T("record.btn_discard"), QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(convert_btn)
        box.setEscapeButton(keep_btn)
        box.exec()
        clicked = box.clickedButton()
        if clicked is convert_btn:
            self._convert_recording_to_task(sessions)
        elif clicked is discard_btn:
            confirm = QMessageBox(self)
            confirm.setIcon(QMessageBox.Icon.Warning)
            confirm.setWindowTitle(T("record.discard_confirm_title"))
            confirm.setText(T("record.discard_confirm_msg", n=n))
            confirm_discard = confirm.addButton(
                T("record.btn_discard"), QMessageBox.ButtonRole.DestructiveRole
            )
            confirm_cancel = confirm.addButton(T("ui.cancel"), QMessageBox.ButtonRole.RejectRole)
            confirm.setDefaultButton(confirm_cancel)
            confirm.setEscapeButton(confirm_cancel)
            confirm.exec()
            if confirm.clickedButton() is confirm_discard:
                last = getattr(self, "_last_session_dir", None)
                if last:
                    shutil.rmtree(last, ignore_errors=True)
                self._last_session_dir = None
                self._status_bar.showMessage(T("record.discarded"), 8000)
        else:
            self._status_bar.showMessage(T("record.keep_sessions"), 8000)

    def _on_record_count_changed(self, n: int):
        self._status_bar.showMessage(T("record.count", n=n))

    def _on_record_error(self, msg: str):
        self._record_btn.setText(T("record.start"))
        self._record_btn.setStyleSheet("")
        QMessageBox.warning(self, T("dialog.warning"), msg)

    def _convert_recording_to_task(self, sessions):
        if not sessions:
            return
        if getattr(self, "_convert_worker", None) and self._convert_worker.isRunning():
            self._status_bar.showMessage(T("record.converting"))
            return
        from PyQt6.QtWidgets import QInputDialog

        existing = list_tasks()
        choice, ok = QInputDialog.getItem(
            self,
            T("record.convert_title"),
            T("record.choose_target"),
            [T("record.new_task_option")] + existing,
            0,
            False,
        )
        if not ok:
            self._status_bar.showMessage(T("record.convert_cancelled"), 6000)
            return
        if choice == T("record.new_task_option"):
            name, ok = QInputDialog.getText(
                self,
                T("record.convert_title"),
                T("record.convert_hint"),
                text=T("record.default_name"),
            )
            if not ok or not name.strip():
                self._status_bar.showMessage(T("record.convert_cancelled"), 6000)
                return
            name = name.strip()
            if name in list_tasks():
                reply = QMessageBox.question(
                    self,
                    T("record.overwrite_title"),
                    T("record.overwrite_msg", name=name),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply != QMessageBox.StandardButton.Yes:
                    return
            self._pending_merge_into = ""
        else:
            name = choice
            self._pending_merge_into = name
        self._pending_task_name = name
        self._pending_session_dirs = list(sessions)
        self._status_bar.showMessage(T("record.converting"))
        defaults = {
            "fuzzy_threshold": self._rule_config_ctrl.get_setting(self, "default_fuzzy_threshold"),
            "template_threshold": self._rule_config_ctrl.get_setting(
                self, "default_template_threshold"
            ),
            "color_tolerance": self._rule_config_ctrl.get_setting(self, "default_color_tolerance"),
            "random_offset": self._rule_config_ctrl.get_setting(self, "default_random_offset"),
            # 錄製轉換延時用「錄製操作」專屬設定，與全域延時預設分離（docs/adr/0002）
            "after_delay_ms": self._rule_config_ctrl.get_setting(self, "record_after_delay_ms"),
            "detect_after_delay_ms": self._rule_config_ctrl.get_setting(
                self, "record_detect_after_delay_ms"
            ),
        }
        worker = RecordConvertWorker(sessions, defaults)
        self._convert_worker = worker  # 防 GC
        worker.finished_ok.connect(self._on_convert_done)
        worker.failed.connect(self._on_convert_failed)
        worker.start()

    def _on_convert_done(self, result):
        rules = result.get("rules", [])
        groups = result.get("groups", [])
        stats = result.get("stats", {})
        # 只清理「本次實際帶進轉換」的 session；先快照再清空，避免後續對話框／
        # 重新載入期間新增的錄製被誤刪。失敗路徑一律不清理。
        pending = list(getattr(self, "_pending_session_dirs", []) or [])
        self._pending_session_dirs = []
        if not rules:
            QMessageBox.warning(self, T("dialog.warning"), T("record.no_rules_converted"))
            return
        name = self._pending_task_name
        merge_into = getattr(self, "_pending_merge_into", "") or ""
        tasks_dir = _rule_mod.get_tasks_dir()
        if merge_into:
            # 加入既有任務成群組。先把 merged 寫檔，並在「合併目標＝當前任務」時
            # 同步記憶體狀態，避免 _refresh_task_list 內部的 debounced save 用舊狀態
            # 覆寫剛合併的檔案；目標為其他任務時則保留現狀（flush 仍寫回原當前任務）。
            if merge_into == getattr(self, "_current_task", ""):
                # 合併目標就是目前開啟的任務：先把 GUI 記憶體中的編輯資料完整落地，
                # 否則下面 load_task() 讀到的是磁碟舊版，會蓋掉尚未存檔的修改
                # （含展開中 Step 表單尚未觸發 editingFinished 的欄位值）。
                # _flush_save() 內含 _commit_open_step_form()（提交展開中的表單），
                # 且會先 stop() 掉 pending 的 debounce timer，因此合併完成後
                # 不會有舊的 pending save 反向覆寫剛合併的結果。
                # 保存失敗必須中止合併：不可拿磁碟舊版繼續合併，否則仍會遺失資料。
                if not self._flush_save():
                    if not self._task_load_failed:
                        self._report_task_save_failed()
                    return
            try:
                existing_rules = load_task(merge_into)
                existing_groups = load_groups(str(tasks_dir / f"{merge_into}.json"))
            except RuleFileError as e:
                msg = T("dialog.task_load_failed_msg", path=e.path, error=e.reason)
                _main_loop_mod.log_main(msg)
                QMessageBox.critical(self, T("dialog.task_load_failed"), msg)
                return
            merged_rules, merged_groups = merge_rule_entries(
                existing_rules, existing_groups, rules, groups
            )
            ok = save_task_with_groups(
                merged_rules, merged_groups, str(tasks_dir / f"{merge_into}.json")
            )
            if getattr(self, "_current_task", "") == merge_into:
                self._rules, self._groups = merged_rules, merged_groups
            target = merge_into
        else:
            # 新任務才套用錄製來源綁定；合併既有任務時上面刻意不傳 metadata，
            # 避免把既有任務的視窗／互動模式改成 session 的 metadata。
            ok = save_task_with_groups(
                rules,
                groups,
                str(tasks_dir / f"{name}.json"),
                metadata=result.get("task_binding") or {},
            )
            target = name
        if not ok:
            self._status_bar.showMessage(T("record.save_failed"), 8000)
            return
        self._refresh_task_list()
        idx = self._task_combo.findText(target)
        if idx >= 0:
            self._task_combo.setCurrentIndex(idx)
        msg_key = "record.added_to_task" if merge_into else "record.converted"
        self._status_bar.showMessage(
            T(
                msg_key,
                name=target,
                rules=len(rules),
                anchored=stats.get("anchored", 0),
                template=stats.get("template", 0),
                timing=stats.get("timing", 0),
            ),
            10000,
        )
        self._cleanup_converted_sessions(pending)

    def _cleanup_converted_sessions(self, session_dirs) -> None:
        """成功儲存後才問是否刪除原始錄製；預設保留，只刪本次快照內的合法 session。"""
        if not session_dirs:
            return
        reply = QMessageBox.question(
            self,
            T("record.cleanup_title"),
            T("record.cleanup_msg", n=len(session_dirs)),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            self._status_bar.showMessage(T("record.sessions_kept"), 8000)
            return
        deleted, failed = _recorder_mod.cleanup_sessions(session_dirs, self._recordings_dir())
        if failed:
            for path, reason in failed:
                logging.warning("錄製 session 清理失敗 (%s): %s", reason, path)
            QMessageBox.warning(
                self,
                T("dialog.warning"),
                T("record.cleanup_failed", n=len(failed)),
            )
        if deleted:
            self._status_bar.showMessage(T("record.cleanup_done", n=len(deleted)), 8000)

    def _on_convert_failed(self, msg: str):
        QMessageBox.warning(self, T("dialog.warning"), T("record.convert_failed", error=msg))

    def _on_task_rename(self):
        if not self._current_task:
            return
        from PyQt6.QtWidgets import QInputDialog

        old_name = self._current_task
        name, ok = QInputDialog.getText(
            self, T("dialog.rename_task"), T("dialog.rename_task_hint"), text=old_name
        )
        if not ok or not name.strip():
            return
        name = name.strip()
        if name == old_name:
            return
        existing = list_tasks()
        if name in existing:
            QMessageBox.warning(
                self, T("dialog.task_exists"), T("dialog.task_exists_msg", name=name)
            )
            return
        if not self._task_load_failed and not self._flush_save():
            self._report_task_save_failed()
            return
        if not rename_task(old_name, name):
            QMessageBox.warning(self, T("dialog.cannot_rename"), T("dialog.cannot_rename"))
            return
        self._current_task = name
        self._refresh_task_list()
        idx = self._task_combo.findText(name)
        if idx >= 0:
            self._task_combo.setCurrentIndex(idx)
        self._status_bar.showMessage(T("notif.task_renamed", old_name=old_name, name=name))

    def _on_task_delete(self):
        if not self._current_task:
            return
        if self._loop and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.notice"), T("status.stop_first_delete_task"))
            return
        tasks = list_tasks()
        if len(tasks) <= 1:
            QMessageBox.warning(self, T("dialog.cannot_delete"), T("dialog.at_least_one_task"))
            return
        if (
            QMessageBox.question(
                self,
                T("dialog.delete_task"),
                T("dialog.delete_task_msg", name=self._current_task),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        if not self._task_load_failed and not self._flush_save():
            if (
                QMessageBox.question(
                    self,
                    T("dialog.delete_task_discard_unsaved_title"),
                    T("dialog.delete_task_discard_unsaved_msg", name=self._current_task),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                )
                != QMessageBox.StandardButton.Yes
            ):
                return
        if not delete_task(self._current_task):
            QMessageBox.warning(self, T("dialog.cannot_delete"), T("dialog.cannot_delete"))
            return
        self._current_task = ""
        self._rules = []
        self._groups = []
        self._selected_rule_id = None
        self._task_load_failed = False
        self._task_load_error = None
        self._task_load_failed_notified = False
        self._refresh_task_list()

    def _show_import_preview_dialog(self, preview: ImportPreview) -> tuple[bool, bool]:
        """Show import preview dialog. Returns (accepted, regenerate_uuids)."""
        dialog = QDialog(self)
        dialog.setWindowTitle(T("dialog.import_task_preview"))
        dialog.setMinimumWidth(480)
        layout = QVBoxLayout(dialog)

        meta = preview.meta
        meta_lines = []
        if meta.get("description"):
            meta_lines.append(T("format.description", description=meta["description"]))
        if meta.get("author"):
            meta_lines.append(T("format.author", author=meta["author"]))
        if meta.get("game"):
            meta_lines.append(T("format.game", game=meta["game"]))
        if meta.get("app_version"):
            meta_lines.append(T("format.app_version", version=meta["app_version"]))
        if meta_lines:
            layout.addWidget(QLabel(T("format.task_info")))
            meta_label = QLabel("\n".join(meta_lines))
            meta_label.setWordWrap(True)
            layout.addWidget(meta_label)

        layout.addWidget(QLabel(T("format.import_preview", count=preview.rule_count)))
        names_text = "\n".join(f"  • {n}" for n in preview.rule_names[:20])
        if preview.rule_count > 20:
            names_text += "\n  " + T("format.import_overflow", count=preview.rule_count - 20)
        names_label = QLabel(names_text)
        names_label.setWordWrap(True)
        layout.addWidget(names_label)

        if preview.warnings:
            layout.addWidget(QLabel(f"▸ {T('format.warnings_title')}"))
            warn_label = QLabel("\n".join(f"  ⚠ {w}" for w in preview.warnings))
            warn_label.setWordWrap(True)
            warn_label.setStyleSheet("color: #cc8800;")
            layout.addWidget(warn_label)

        cb = QCheckBox(T("ui.regenerate_ids"))
        cb.setChecked(False)
        layout.addWidget(cb)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(T("dialog.import_task"))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)

        result = dialog.exec()
        return result == QDialog.DialogCode.Accepted, cb.isChecked()

    def _on_task_import(self):
        path, _ = QFileDialog.getOpenFileName(
            self, T("dialog.import_task"), str(_here), "JSON (*.json)"
        )
        if not path:
            return
        try:
            if Path(path).stat().st_size > _MAX_IMPORT_SIZE:
                QMessageBox.warning(
                    self, T("dialog.import_task"), T("dialog.import_task_too_large")
                )
                return
        except OSError:
            pass
        preview = preview_import_task(path)
        if preview is None or preview.rule_count == 0:
            QMessageBox.warning(self, T("dialog.import_task"), T("dialog.import_task_invalid"))
            return
        accepted, regen = self._show_import_preview_dialog(preview)
        if not accepted:
            return
        imported_name = import_task(path, regenerate_uuids=regen)
        if imported_name is None:
            QMessageBox.warning(self, T("dialog.import_task"), T("dialog.cannot_write"))
            return
        self._refresh_task_list()
        idx = self._task_combo.findText(imported_name)
        if idx >= 0:
            self._task_combo.setCurrentIndex(idx)
        msg = T("notif.task_imported", name=imported_name)
        if preview.warnings:
            msg += T("notif.task_import_warnings", count=len(preview.warnings))
        self._status_bar.showMessage(msg, 8000)
        if preview.warnings:
            QMessageBox.information(
                self,
                T("dialog.import_task"),
                T(
                    "notif.task_imported_with_warnings",
                    name=imported_name,
                    count=len(preview.warnings),
                )
                + "\n".join(preview.warnings),
            )

    def _on_task_export(self):
        if not self._current_task:
            return
        if not (self._loop and self._loop.is_running):
            self._save_current_rule()
        if not self._flush_save():
            self._report_task_save_failed()
            return
        path, _ = QFileDialog.getSaveFileName(
            self,
            T("dialog.export_task"),
            str(_here / f"{self._current_task}.json"),
            "JSON (*.json)",
        )
        if not path:
            return
        if export_task(self._current_task, path):
            self._status_bar.showMessage(T("notif.task_exported", name=self._current_task))
        else:
            QMessageBox.warning(self, T("dialog.export_task"), T("dialog.cannot_write"))

    # === Rule list ===
    @staticmethod
    def _make_circle_icon(color: tuple[int, int, int], size: int = 12) -> QIcon:
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(*color))
        p.setPen(QPen(QColor(*color), 1))
        p.drawEllipse(1, 1, size - 2, size - 2)
        p.end()
        return QIcon(pix)

    @staticmethod
    def _make_mode_icon(g) -> QIcon:
        """群組執行模式徽章：彩色圓 + 白色符號（once=1 / repeat=N / loop=↻ / 停用=空）。"""
        size = 16
        if not g.enabled:
            return MainWindow._make_circle_icon((160, 160, 160), size)
        color = {"once": (74, 144, 217), "repeat": (243, 156, 18), "loop": (39, 174, 96)}.get(
            g.mode, (39, 174, 96)
        )
        symbol = {"once": "1", "repeat": "N", "loop": "↻"}.get(g.mode, "↻")
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        p = QPainter(pix)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setBrush(QColor(*color))
        p.setPen(QPen(QColor(*color), 1))
        p.drawEllipse(1, 1, size - 2, size - 2)
        font = p.font()
        font.setPointSizeF(9.0)
        font.setBold(True)
        p.setFont(font)
        p.setPen(QColor(255, 255, 255))
        p.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, symbol)
        p.end()
        return QIcon(pix)

    def _group_tooltip(self, g) -> str:
        """群組列 tooltip：執行模式摘要 + 通用操作提示。"""
        mode = {
            "once": T("group_settings.mode_once"),
            "repeat": T("group_settings.mode_repeat"),
        }.get(g.mode, T("group_settings.mode_loop"))
        parts = [mode]
        if g.mode == "repeat":
            parts.append(f"{T('group_settings.repeat_times')}: {g.repeat_times}")
        if g.mode == "repeat" and g.between_rounds_sec:
            parts.append(f"{T('group_settings.interval')}: {g.between_rounds_sec}")
        if g.order == "parallel":
            parts.append(T("group_settings.order_parallel"))
        return "、".join(parts) + "\n" + T("tooltip.group_item")

    # === 規則樹搜尋（UX 2B-04）===
    def _rule_search_query(self) -> str:
        edit = getattr(self, "_rule_search_edit", None)
        if edit is None:
            return ""
        return edit.text().strip().casefold()

    def _on_rule_search_changed(self, _text: str):
        self._apply_rule_search()

    def _apply_rule_search(self):
        """即時過濾：只 setHidden，不重建樹、不改 _rules/_groups、不觸發選取。

        - 規則名部分字串（不分大小寫）命中，或群組名命中（群組命中時顯示其全部規則）
        - 有可見子規則的群組保持階層；無命中子規則且群組未命中時隱藏群組
        - 搜尋期間自動展開有命中的群組（不寫 _collapsed_groups），清除時恢復快照
        - 選取中的規則被隱藏時 currentItem 與右側編輯器保持不變
        """
        query = self._rule_search_query()
        searching = bool(query)
        rule_list = getattr(self, "_rule_list", None)
        if rule_list is None:
            return
        if searching and getattr(self, "_search_saved_expanded", None) is None:
            snapshot: dict[str, bool] = {}
            for i in range(rule_list.topLevelItemCount()):
                item = rule_list.topLevelItem(i)
                data = item.data(0, Qt.ItemDataRole.UserRole)
                if data and data[0] in ("group", "bg_group"):
                    snapshot[data[1]] = item.isExpanded()
            self._search_saved_expanded = snapshot
        rule_map = {r.id: r for r in self._rules}
        group_map = {g.id: g for g in self._groups}
        visible_count = 0
        prev_suppress = self._suppress_collapse
        self._suppress_collapse = True
        try:
            for i in range(rule_list.topLevelItemCount()):
                top = rule_list.topLevelItem(i)
                data = top.data(0, Qt.ItemDataRole.UserRole)
                if not data or data[0] not in ("group", "bg_group"):
                    continue
                gid = data[1]
                if data[0] == "bg_group":
                    group_name = T("ui.background_monitor")
                else:
                    group_obj = group_map.get(gid)
                    group_name = group_display_name(group_obj) if group_obj is not None else ""
                group_match = searching and query in group_name.casefold()
                any_visible = False
                for j in range(top.childCount()):
                    child = top.child(j)
                    cdata = child.data(0, Qt.ItemDataRole.UserRole)
                    rid = cdata[1] if cdata and len(cdata) > 1 else None
                    rule_obj = rule_map.get(rid)
                    rule_name = rule_obj.name if rule_obj is not None else child.text(0)
                    visible = (not searching) or group_match or query in rule_name.casefold()
                    child.setHidden(not visible)
                    if visible:
                        any_visible = True
                        visible_count += 1
                top.setHidden(searching and not (group_match or any_visible))
                if searching:
                    if group_match or any_visible:
                        top.setExpanded(True)
                else:
                    snapshot = getattr(self, "_search_saved_expanded", None)
                    if snapshot is not None and gid in snapshot:
                        top.setExpanded(snapshot[gid])
        finally:
            self._suppress_collapse = prev_suppress
        if not searching:
            self._search_saved_expanded = None
        empty_label = getattr(self, "_rule_search_empty", None)
        if empty_label is not None:
            show_empty = searching and visible_count == 0 and len(self._rules) > 0
            if show_empty:
                empty_label.setText(T("ui.rule_search_no_results", query=query))
            empty_label.setVisible(show_empty)
        # 搜尋期間停用拖曳排序，避免隱藏節點讓 reorder 判斷錯位
        rule_list.setDragDropMode(
            QAbstractItemView.DragDropMode.NoDragDrop
            if searching
            else QAbstractItemView.DragDropMode.InternalMove
        )

    def _refresh_rule_list(self, _expand_gid: str | None = None):
        parent = self._rule_list.parentWidget()
        if parent:
            parent.setUpdatesEnabled(False)
        self._rule_list.setUpdatesEnabled(False)
        self._rule_list.blockSignals(True)
        self._rule_list.clear()
        rule_map = {r.id: r for r in self._rules}

        if not self._groups:
            all_ids = [r.id for r in self._rules]
            if all_ids:
                default = RuleGroup(
                    id="__default__", name=T("ui.all_rules"), rule_ids=list(all_ids)
                )
                self._groups = [default]
            else:
                self._groups = [RuleGroup(id="__default__", name=T("ui.all_rules"))]

        selected_item = None
        for g in self._groups:
            group_item = QTreeWidgetItem()
            if g.enabled:
                order_tag = "∥" if g.order == "parallel" else ""
                text = f"{order_tag} {group_display_name(g)}".strip()
            else:
                text = group_display_name(g)
                group_item.setForeground(0, QColor("#888888"))
            group_item.setText(0, text)
            group_item.setData(0, Qt.ItemDataRole.UserRole, ("group", g.id))
            group_item.setFlags(group_item.flags() | Qt.ItemFlag.ItemIsDropEnabled)
            group_item.setIcon(0, self._make_mode_icon(g))
            group_item.setToolTip(0, self._group_tooltip(g))
            for rid in g.rule_ids:
                r = rule_map.get(rid)
                if r is None:
                    continue
                child = QTreeWidgetItem()
                prefix = _rule_prefix(r.background, r.quiet)
                text = f"{prefix}[{'✓' if r.enabled else '✗'}] {r.name}"
                child.setText(0, text)
                tags = _rule_tags(r).lstrip()
                if tags:
                    child.setText(1, tags)
                    child.setTextAlignment(
                        1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                child.setData(0, Qt.ItemDataRole.UserRole, ("rule", r.id))
                child.setIcon(
                    0, self._make_circle_icon((0, 180, 0) if r.enabled else (160, 160, 160))
                )
                child.setToolTip(0, T("tooltip.rule_item"))
                group_item.addChild(child)
                if r.id == self._selected_rule_id:
                    selected_item = child
            self._rule_list.addTopLevelItem(group_item)
            self._rule_list.setItemWidget(group_item, 1, self._make_group_buttons(g.id))

        # 常駐監控固定節點
        bg_rules = [r for r in self._rules if r.background]
        if bg_rules:
            bg_item = QTreeWidgetItem()
            bg_item.setText(0, T("ui.background_monitor"))
            bg_item.setData(0, Qt.ItemDataRole.UserRole, ("bg_group", "__background__"))
            bg_item.setFlags(
                bg_item.flags() & ~Qt.ItemFlag.ItemIsDropEnabled & ~Qt.ItemFlag.ItemIsEditable
            )
            bg_item.setForeground(0, QColor("#aaaaaa"))
            for r in bg_rules:
                child = QTreeWidgetItem()
                prefix = _rule_prefix(r.background, r.quiet)
                text = f"{prefix}[{'✓' if r.enabled else '✗'}] {r.name}"
                child.setText(0, text)
                tags = _rule_tags(r).lstrip()
                if tags:
                    child.setText(1, tags)
                    child.setTextAlignment(
                        1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
                    )
                child.setData(0, Qt.ItemDataRole.UserRole, ("rule", r.id))
                child.setIcon(
                    0, self._make_circle_icon((0, 180, 0) if r.enabled else (160, 160, 160))
                )
                child.setToolTip(0, T("tooltip.rule_item"))
                bg_item.addChild(child)
                if r.id == self._selected_rule_id:
                    selected_item = child
            self._rule_list.addTopLevelItem(bg_item)
            bg_item.setExpanded("__background__" not in self._collapsed_groups)

        # 設定各群組展開/折疊狀態，跳過 expandAll 避免抖動
        # 此時仍在 blockSignals(True) 保護下，itemExpanded/itemCollapsed 不會誤觸
        for i in range(self._rule_list.topLevelItemCount()):
            item = self._rule_list.topLevelItem(i)
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] in ("group", "bg_group"):
                gid = data[1]
                if gid == _expand_gid:
                    item.setExpanded(True)
                else:
                    item.setExpanded(gid not in self._collapsed_groups)
        self._rule_list.blockSignals(False)
        self._rule_hint.setVisible(len(self._rules) == 0)

        # UX 2B-04：依目前搜尋文字隱藏/顯示節點（新增/刪除/改名後結果同步最新資料）
        self._apply_rule_search()
        _search_query = self._rule_search_query()

        self._suppress_collapse = True
        try:
            if selected_item:
                _parent_hidden = (
                    selected_item.parent() is not None and selected_item.parent().isHidden()
                )
                if selected_item.isHidden() or _parent_hidden:
                    # 選取規則被搜尋隱藏：不改選、不清編輯器；僅以阻擋訊號方式
                    # 恢復 currentItem，並直接同步編輯器到該規則（隱藏項目不保證
                    # setCurrentItem 會發出 currentItemChanged）。
                    self._rule_list.blockSignals(True)
                    try:
                        self._rule_list.setCurrentItem(selected_item)
                    finally:
                        self._rule_list.blockSignals(False)
                    _sel_rule = next(
                        (r for r in self._rules if r.id == self._selected_rule_id), None
                    )
                    if _sel_rule is not None:
                        self._show_rule_detail(_sel_rule)
                else:
                    self._rule_list.setCurrentItem(selected_item)
            elif _search_query:
                # 搜尋中無已選項目：只自動選取第一個「可見」規則，不選隱藏節點；
                # 無可見結果時不得誤選 hidden 規則或無謂清空編輯器。
                _first_visible = None
                for _i in range(self._rule_list.topLevelItemCount()):
                    _top = self._rule_list.topLevelItem(_i)
                    if _top.isHidden():
                        continue
                    for _j in range(_top.childCount()):
                        if not _top.child(_j).isHidden():
                            _first_visible = _top.child(_j)
                            break
                    if _first_visible is not None:
                        break
                if _first_visible is not None:
                    self._rule_list.setCurrentItem(_first_visible)
                elif self._get_current_rule() is None:
                    self._selected_rule_id = None
                    self._show_rule_detail(None)
            elif self._rule_list.topLevelItemCount() > 0:
                first_item = self._rule_list.topLevelItem(0)
                if first_item.childCount() > 0:
                    self._rule_list.setCurrentItem(first_item.child(0))
                else:
                    self._rule_list.setCurrentItem(first_item)
            else:
                self._selected_rule_id = None
                self._show_rule_detail(None)
        finally:
            self._suppress_collapse = False

        # 搜尋中不以 _collapsed_groups 重設展開（_apply_rule_search 已展開命中群組，
        # 且不得把搜尋自動展開寫回 _collapsed_groups）
        if not _search_query:
            self._rule_list.blockSignals(True)
            try:
                for i in range(self._rule_list.topLevelItemCount()):
                    item = self._rule_list.topLevelItem(i)
                    data = item.data(0, Qt.ItemDataRole.UserRole)
                    if data and data[0] in ("group", "bg_group"):
                        gid = data[1]
                        if gid != _expand_gid:
                            item.setExpanded(gid not in self._collapsed_groups)
            finally:
                self._rule_list.blockSignals(False)

        has_enabled = any(g.enabled for g in self._groups if g.id != "__uncategorized__")
        self._toggle_all_btn.setText(
            T("main.toggle_all_off") if has_enabled else T("main.toggle_all_on")
        )
        self._rule_list.setUpdatesEnabled(True)
        if parent:
            parent.setUpdatesEnabled(True)

    def _update_rule_status(self):
        # UX3-07：同步狀態列的執行目標（停止時自動清空）。
        self._update_exec_target_label()
        if not self._loop or not self._loop.is_running:
            if self._loop is not None:
                self._stop_loop()
                return
            parent = self._rule_list.parentWidget()
            if parent:
                parent.setUpdatesEnabled(False)
            self._rule_list.setUpdatesEnabled(False)
            self._rule_list.blockSignals(True)
            try:
                for i in range(self._rule_list.topLevelItemCount()):
                    item = self._rule_list.topLevelItem(i)
                    item.setForeground(0, QColor())
                    for j in range(item.childCount()):
                        item.child(j).setForeground(0, QColor())
            finally:
                self._rule_list.blockSignals(False)
            self._refresh_rule_list()
            self._rule_list.setUpdatesEnabled(True)
            if parent:
                parent.setUpdatesEnabled(True)
            return
        statuses = self._loop.get_rules_status()
        status_map = {s["id"]: s for s in statuses}
        rule_lookup = {r.id: r for r in self._rules}
        pointer_id = next((s["id"] for s in statuses if s.get("pointer")), None)

        def _set_text(item):
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "group":
                return
            sid = data[1] if data else None
            st = status_map.get(sid)
            if st is None:
                return
            enabled = st["enabled"]
            if st.get("failed"):
                icon_color = (220, 50, 50)
            elif st.get("group_done"):
                icon_color = (30, 100, 180)
            elif enabled:
                icon_color = (0, 180, 0)
            else:
                icon_color = (160, 160, 160)
            base = (
                f"{_rule_prefix(st.get('background'), st.get('quiet'))}"
                f"[{'✓' if enabled else '✗'}] {st['name']}"
            )
            if item.text(0) != base:
                item.setText(0, base)
            r = rule_lookup.get(sid)
            tag_str = (_rule_tags(r) if r else "").lstrip()
            if item.text(1) != tag_str:
                item.setText(1, tag_str)
            item.setIcon(0, self._make_circle_icon(icon_color))
            if sid == pointer_id:
                item.setForeground(0, QColor("#4fc3f7"))
            else:
                item.setForeground(0, QColor())

        def _walk(item):
            _set_text(item)
            for j in range(item.childCount()):
                _walk(item.child(j))

        for i in range(self._rule_list.topLevelItemCount()):
            _walk(self._rule_list.topLevelItem(i))

    def _on_rule_item_collapsed(self, item):
        if self._suppress_collapse:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and data[0] == "group":
            self._collapsed_groups.add(data[1])
            self._persist_collapsed()
            # 搜尋期間使用者手動收合：同步快照，清除搜尋時不被舊快照覆寫
            _snap = getattr(self, "_search_saved_expanded", None)
            if _snap is not None:
                _snap[data[1]] = False

    def _on_rule_item_expanded(self, item):
        if self._suppress_collapse:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and data[0] == "group":
            self._collapsed_groups.discard(data[1])
            self._persist_collapsed()
            _snap = getattr(self, "_search_saved_expanded", None)
            if _snap is not None:
                _snap[data[1]] = True

    def _persist_collapsed(self):
        if not self._current_task or self._task_load_failed:
            return
        try:
            task_path = _rule_mod.get_tasks_dir() / f"{self._current_task}.json"
            if task_path.exists():
                with open(task_path, encoding="utf-8") as f:
                    data = json.load(f)
            else:
                data = {}
            data["_collapsed_groups"] = list(self._collapsed_groups)
            tmp = task_path.with_suffix(".tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
            tmp.replace(task_path)
        except Exception:
            pass

    def _get_current_rule(self) -> Optional[Rule]:
        for r in self._rules:
            if r.id == self._selected_rule_id:
                return r
        return None

    def _on_rule_selected(self, current: QTreeWidgetItem, previous: QTreeWidgetItem):
        if previous:
            prev_data = previous.data(0, Qt.ItemDataRole.UserRole)
            if prev_data and prev_data[0] == "rule":
                if not self._ensure_steps_committed():
                    # 未完成的輸入無法提交：維持原規則與原表單，把選取復原
                    self._rule_list.blockSignals(True)
                    try:
                        self._rule_list.setCurrentItem(previous)
                    finally:
                        self._rule_list.blockSignals(False)
                    return
                prev_id = prev_data[1]
                prev_rule = next((r for r in self._rules if r.id == prev_id), None)
                if prev_rule:
                    prev_rule.name = self._edit_name.text()
                    prev_rule.enabled = self._edit_enabled.isChecked()
                    prev_rule.background = self._edit_background.isChecked()
                    prev_rule.quiet = self._edit_quiet.isChecked()
                    prev_rule.notes = self._edit_notes.toPlainText()
                    prev_rule.steps = self._step_list.get_steps()
                    self._flush_save()
                    prefix = _rule_prefix(prev_rule.background, prev_rule.quiet)
                    status = "✓" if prev_rule.enabled else "✗"
                    previous.setText(0, f"{prefix}[{status}] {prev_rule.name}")
                    tags = _rule_tags(prev_rule).lstrip()
                    if tags:
                        previous.setText(1, tags)
                    if self._loop:
                        self._loop.reload_rules()
        if current:
            data = current.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "rule":
                rule_id = data[1]
                rule = next((r for r in self._rules if r.id == rule_id), None)
                if rule:
                    self._selected_rule_id = rule.id
                    self._show_rule_detail(rule)
                    return
        self._selected_rule_id = None
        self._show_rule_detail(None)

    def _on_rules_reordered(self):
        new_order = []
        seen = set()
        new_group_ids = []
        rule_orig_group = {}
        for g in self._groups:
            for rid in list(g.rule_ids):
                rule_orig_group[rid] = g.id

        for i in range(self._rule_list.topLevelItemCount()):
            group_item = self._rule_list.topLevelItem(i)
            gdata = group_item.data(0, Qt.ItemDataRole.UserRole)
            if not gdata:
                continue
            if gdata[0] == "bg_group":
                gid = gdata[1]
                new_group_ids.append(gid)
                for j in range(group_item.childCount()):
                    child = group_item.child(j)
                    cdata = child.data(0, Qt.ItemDataRole.UserRole)
                    if cdata and cdata[0] == "rule" and cdata[1] not in seen:
                        seen.add(cdata[1])
                        rule = next((r for r in self._rules if r.id == cdata[1]), None)
                        if rule:
                            new_order.append(rule)
                continue
            if gdata[0] != "group":
                if gdata and gdata[0] == "rule" and self._groups:
                    rid = gdata[1]
                    if rid not in seen:
                        seen.add(rid)
                        orig_gid = rule_orig_group.get(rid)
                        orig = next((g for g in self._groups if g.id == orig_gid), self._groups[0])
                        orig.rule_ids.append(rid)
                        rule = next((r for r in self._rules if r.id == rid), None)
                        if rule:
                            new_order.append(rule)
                continue
            gid = gdata[1]
            new_group_ids.append(gid)
            group = next((g for g in self._groups if g.id == gid), None)
            if group:
                group.rule_ids = []
                for j in range(group_item.childCount()):
                    child = group_item.child(j)
                    cdata = child.data(0, Qt.ItemDataRole.UserRole)
                    if cdata and cdata[0] == "rule":
                        rid = cdata[1]
                        if rid not in seen:
                            seen.add(rid)
                            group.rule_ids.append(rid)
                            rule = next((r for r in self._rules if r.id == rid), None)
                            if rule:
                                new_order.append(rule)
        group_map = {g.id: g for g in self._groups}
        self._groups = [group_map[gid] for gid in new_group_ids if gid in group_map]
        self._rules = new_order
        self._flush_save()
        self._reapply_group_buttons()

    def _show_rule_detail(self, rule: Optional[Rule]):
        if rule is None:
            self._edit_stack.setCurrentIndex(0)
            self._saved_label.setVisible(False)
            self._edit_test_btn.setVisible(False)
            self._debug_panel.set_has_active_rule(False)
            return
        self._edit_stack.setCurrentIndex(1)
        self._saved_label.setVisible(True)
        _refresh_save_label(self)
        self._edit_test_btn.setVisible(True)
        # B4：測試進行中不得重新啟用測試鈕（切換規則會走這裡）
        self._edit_test_btn.setEnabled(not self._is_testing)
        self._debug_panel.set_has_active_rule(True, rule.name)
        self._edit_name.setEnabled(True)
        self._edit_enabled.setEnabled(True)
        self._edit_name.setText(rule.name)
        self._edit_enabled.blockSignals(True)
        self._edit_enabled.setChecked(rule.enabled)
        self._edit_enabled.blockSignals(False)
        self._edit_background.blockSignals(True)
        self._edit_background.setChecked(getattr(rule, "background", False))
        self._edit_background.blockSignals(False)
        self._edit_quiet.blockSignals(True)
        self._edit_quiet.setChecked(getattr(rule, "quiet", False))
        self._edit_quiet.blockSignals(False)
        self._edit_notes.blockSignals(True)
        self._edit_notes.setPlainText(getattr(rule, "notes", ""))
        self._edit_notes.blockSignals(False)
        self._auto_size_notes()
        self._step_list.setVisible(True)
        self._step_list.set_rule_id(rule.id)
        self._step_list.set_steps(rule.steps)

    def _on_enabled_changed(self, state):
        rule = self._get_current_rule()
        if rule is None:
            return
        rule.enabled = state == 2
        self._flush_save()
        item = self._rule_list.currentItem()
        if item:
            prefix = _rule_prefix(rule.background, rule.quiet)
            text = f"{prefix}[{'✓' if rule.enabled else '✗'}] {rule.name}"
            item.setText(0, text)
            tags = _rule_tags(rule).lstrip()
            if tags:
                item.setText(1, tags)

    def _on_quiet_changed(self, state):
        rule = self._get_current_rule()
        if rule is None:
            return
        rule.quiet = bool(state)
        self._schedule_save()
        item = self._rule_list.currentItem()
        if item:
            prefix = _rule_prefix(rule.background, rule.quiet)
            text = f"{prefix}[{'✓' if rule.enabled else '✗'}] {rule.name}"
            item.setText(0, text)

    def _on_background_changed(self, state):
        rule = self._get_current_rule()
        if rule is None:
            return
        rule.background = bool(state)
        if rule.background:
            for g in self._groups:
                if rule.id in g.rule_ids:
                    g.rule_ids.remove(rule.id)
        else:
            target = next((g for g in self._groups if g.id == "__uncategorized__"), None)
            if target is None:
                target = RuleGroup(
                    id="__uncategorized__", name=T("ui.uncategorized"), enabled=False
                )
                self._groups.append(target)
            if rule.id not in target.rule_ids:
                target.rule_ids.append(rule.id)
            if self._groups[-1].id != "__uncategorized__":
                self._groups.remove(target)
                self._groups.append(target)
            self._status_bar.showMessage(
                T("notif.rule_removed_from_uncategorized", name=rule.name), 4000
            )
        self._flush_save()
        if self._loop:
            self._loop.reload_rules()
        self._refresh_rule_list()

    def _auto_size_notes(self):
        doc_h = _notes_doc_height(self._edit_notes.document()) + 12
        self._edit_notes.setFixedHeight(_notes_height(doc_h))

    def _on_notes_changed(self):
        rule = self._get_current_rule()
        if rule is None:
            return
        rule.notes = self._edit_notes.toPlainText()
        self._schedule_save()

    def _clear_uncategorized(self):
        target = next((g for g in self._groups if g.id == "__uncategorized__"), None)
        if target is None or not target.rule_ids:
            return
        count = len(target.rule_ids)
        reply = QMessageBox.question(
            self,
            T("ui.clear_uncategorized"),
            T("dialog.delete_uncategorized_confirm", count=count),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        removed = [r for r in self._rules if r.id in target.rule_ids]
        self._rules = [r for r in self._rules if r.id not in target.rule_ids]
        target.rule_ids.clear()
        logging.debug("[clear uncategorized] removed=%d", len(removed))
        self._selected_rule_id = None
        self._flush_save()
        self._refresh_rule_list()

    def _make_group_buttons(self, gid: str) -> QWidget:
        w = QWidget()
        layout = QHBoxLayout(w)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(2)
        layout.addStretch()
        group = next((g for g in self._groups if g.id == gid), None)
        if group and group.id == "__uncategorized__":
            return w
        enabled = group.enabled if group else True
        toggle = QPushButton("✓" if enabled else "■")
        toggle.setFixedSize(26, 26)
        toggle.setToolTip(T("tooltip.disable_group") if enabled else T("tooltip.enable_group"))
        toggle.setStyleSheet("color: #4a4;" if enabled else "color: #888;")
        toggle.clicked.connect(lambda: self._toggle_group(gid))
        layout.addWidget(toggle)
        up = QPushButton("▲")
        up.setFixedSize(26, 26)
        up.setToolTip(T("tooltip.up_group"))
        up.clicked.connect(lambda: self._move_group_up(gid))
        down = QPushButton("▼")
        down.setFixedSize(26, 26)
        down.setToolTip(T("tooltip.down_group"))
        down.clicked.connect(lambda: self._move_group_down(gid))
        layout.addWidget(up)
        layout.addWidget(down)
        return w

    def _add_group(self):
        import uuid

        g = RuleGroup(id=f"group_{uuid.uuid4().hex[:8]}", name=T("ui.new_group"))
        self._groups.append(g)
        self._flush_save()
        self._refresh_rule_list()
        # find and select the new group item, start editing
        for i in range(self._rule_list.topLevelItemCount()):
            item = self._rule_list.topLevelItem(i)
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "group" and data[1] == g.id:
                self._rule_list.setCurrentItem(item)
                self._rule_list.editItem(item)
                break

    def _move_group_up(self, gid: str):
        if gid == "__uncategorized__":
            return
        idx = next((i for i, g in enumerate(self._groups) if g.id == gid), None)
        if idx is None or idx == 0:
            return
        self._groups[idx], self._groups[idx - 1] = self._groups[idx - 1], self._groups[idx]
        self._refresh_rule_list()
        self._flush_save()

    def _move_group_down(self, gid: str):
        if gid == "__uncategorized__":
            return
        idx = next((i for i, g in enumerate(self._groups) if g.id == gid), None)
        if idx is None or idx == len(self._groups) - 1:
            return
        self._groups[idx], self._groups[idx + 1] = self._groups[idx + 1], self._groups[idx]
        self._refresh_rule_list()
        self._flush_save()

    def _toggle_group(self, gid: str):
        group = next((g for g in self._groups if g.id == gid), None)
        if group is None or group.id == "__uncategorized__":
            return
        group.enabled = not group.enabled
        self._refresh_rule_list()
        self._flush_save()

    def _toggle_all_groups(self):
        has_enabled = any(g.enabled for g in self._groups if g.id != "__uncategorized__")
        new_state = not has_enabled
        for g in self._groups:
            if g.id != "__uncategorized__":
                g.enabled = new_state
        self._refresh_rule_list()
        self._flush_save()

    def _reapply_group_buttons(self):
        for i in range(self._rule_list.topLevelItemCount()):
            item = self._rule_list.topLevelItem(i)
            gdata = item.data(0, Qt.ItemDataRole.UserRole)
            if gdata and gdata[0] == "group":
                old = self._rule_list.itemWidget(item, 1)
                self._rule_list.removeItemWidget(item, 1)
                if old:
                    old.deleteLater()
                self._rule_list.setItemWidget(item, 1, self._make_group_buttons(gdata[1]))

    def _delete_group(self):
        if self._loop and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.notice"), T("status.stop_first_delete_group"))
            return
        item = self._rule_list.currentItem()
        if item is None:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data or data[0] != "group":
            return
        gid = data[1]
        group = next((g for g in self._groups if g.id == gid), None)
        if group is None:
            return
        if group.id == "__uncategorized__":
            QMessageBox.warning(
                self,
                T("dialog.cannot_delete"),
                T("dialog.uncategorized_system"),
            )
            return
        rule_count = len([rid for rid in group.rule_ids if any(r.id == rid for r in self._rules)])
        if not self._ensure_steps_committed():
            return
        msg = T("dialog.delete_group_confirm", name=group.name)
        if rule_count > 0:
            msg += T("dialog.delete_group_has_rules", count=rule_count)
        if (
            QMessageBox.question(
                self,
                T("ui.delete_group"),
                msg,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        # remove rules in this group
        removed = [r for r in self._rules if r.id in group.rule_ids]
        self._rules = [r for r in self._rules if r.id not in group.rule_ids]
        self._groups = [g for g in self._groups if g.id != gid]
        logging.debug('[delete group] "%s" removed=%d', group.name, len(removed))
        self._flush_save()
        self._selected_rule_id = None
        self._refresh_rule_list()

    def _rename_group(self, item):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data or data[0] != "group":
            return
        gid = data[1]
        group = next((g for g in self._groups if g.id == gid), None)
        if not group:
            return
        if group.id == "__uncategorized__":
            return
        from PyQt6.QtWidgets import QInputDialog

        new_name, ok = QInputDialog.getText(
            self, T("step_form.rename_group"), T("format.new_group_name"), text=group.name
        )
        if ok and new_name.strip():
            group.name = new_name.strip()
            self._refresh_rule_list()
            self._flush_save()

    def _show_group_settings(self):
        self._group_settings_ctrl.show(self)

    def _on_item_double_clicked(self, item, column):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and data[0] == "group":
            gid = data[1]
            if gid == "__uncategorized__":
                return
            self._rename_group(item)

    def _add_rule(self):
        if self._task_load_failed:
            QMessageBox.warning(
                self, T("dialog.task_load_failed"), self._task_load_failed_message()
            )
            return
        if self._loop and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.notice"), T("status.stop_first_add_rule"))
            return
        cur = self._get_current_rule()
        if cur is not None:
            if not self._ensure_steps_committed():
                return
            cur.steps = self._step_list.get_steps()

        # find target group from current selection
        target_group = None
        item = self._rule_list.currentItem()
        if item:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data:
                if data[0] == "group":
                    gid = data[1]
                else:
                    parent = item.parent()
                    if parent:
                        pdata = parent.data(0, Qt.ItemDataRole.UserRole)
                        gid = pdata[1] if pdata and pdata[0] == "group" else None
                    else:
                        gid = None
                if gid:
                    target_group = next((g for g in self._groups if g.id == gid), None)
        if target_group is None and self._groups:
            # fallback 不得落入未歸類（該群組規則啟動時不會執行）
            target_group = next((g for g in self._groups if g.id != "__uncategorized__"), None)

        import uuid

        cfg = self._rule_config_ctrl.load_config(self)
        rule = Rule(
            id=f"rule_{uuid.uuid4().hex[:8]}",
            name=T("ui.new_rule"),
            enabled=True,
            steps=[
                Step(
                    type="detect",
                    params={
                        "text": "",
                        "roi": {"x": 0, "y": 0, "w": 0, "h": 0},
                        "match_mode": cfg.get("default_match_mode", "fuzzy"),
                        "fuzzy_threshold": cfg.get("default_fuzzy_threshold", 0.8),
                    },
                )
            ],
        )
        self._rules.append(rule)
        logging.debug(
            '[add rule] "%s" id=%s bg=%s',
            rule.name,
            rule.id,
            rule.background,
        )
        if target_group:
            target_group.rule_ids.append(rule.id)
        self._flush_save()
        self._selected_rule_id = rule.id
        self._refresh_rule_list(target_group.id if target_group else None)
        if self._loop:
            self._loop.reload_rules()

    def _add_step(self, step_type: str):
        default_params = deepcopy(_STEP_DEFAULTS.get(step_type, {}))
        if step_type in ("detect", "compare", "match_image"):
            default_params.setdefault(
                "match_mode", self._rule_config_ctrl.get_setting(self, "default_match_mode")
            )
        if step_type in ("detect",):
            default_params.setdefault(
                "fuzzy_threshold",
                self._rule_config_ctrl.get_setting(self, "default_fuzzy_threshold"),
            )
        if step_type in ("match_image",):
            default_params.setdefault(
                "threshold", self._rule_config_ctrl.get_setting(self, "default_template_threshold")
            )
            default_params.setdefault(
                "color_tolerance",
                self._rule_config_ctrl.get_setting(self, "default_color_tolerance"),
            )
        if step_type in ("click", "drag"):
            default_params.setdefault(
                "button", self._rule_config_ctrl.get_setting(self, "default_mouse_button")
            )
            default_params.setdefault(
                "random_offset", self._rule_config_ctrl.get_setting(self, "default_random_offset")
            )
        if step_type == "wait":
            default_params["ms"] = self._rule_config_ctrl.get_setting(self, "default_wait_ms", 500)
        if step_type in ("click", "key", "drag", "scroll"):
            default_params["after_delay_ms"] = self._rule_config_ctrl.get_setting(
                self, "default_after_delay_ms", 0
            )
        if step_type in ("detect", "match_image"):
            default_params["after_delay_ms"] = self._rule_config_ctrl.get_setting(
                self, "default_detect_after_delay_ms", 0
            )
        step = Step(type=step_type, params=default_params)
        rule = self._get_current_rule()
        if rule is None:
            return
        if not self._ensure_steps_committed():
            return
        rule.steps.append(step)
        self._step_list.set_steps(rule.steps)
        self._save_current_rule()
        self._refresh_rule_list()
        # UX 2B-05：新增後自動展開剛新增的步驟（必須在 _refresh_rule_list 之後，
        # 否則 _show_rule_detail 的 set_steps 重建會吃掉展開狀態）。
        self._step_list._toggle_expand(len(rule.steps) - 1)

    def _on_steps_changed(self):
        self._save_current_rule()
        self._refresh_rule_list()

    def _delete_rule(self):
        if self._loop and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.notice"), T("status.stop_first_delete_rule"))
            return
        item = self._rule_list.currentItem()
        if item:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data and data[0] == "group":
                self._delete_group()
                return
        rule = self._get_current_rule()
        if rule is None:
            return
        if not self._ensure_steps_committed():
            return

        # 檢查是否有其他規則參照此規則
        def _refs_to(rid: str) -> list[str]:
            result = []
            for r in self._rules:
                if r.id == rid:
                    continue
                for s in r.steps:
                    if s.type == "jump" and s.params.get("rule_id", "") == rid:
                        result.append(r.name)
                        break
                    of = s.params.get("on_fail", {})
                    if (
                        isinstance(of, dict)
                        and of.get("action") == "jump"
                        and of.get("rule_id", "") == rid
                    ):
                        if r.name not in result:
                            result.append(r.name)
            return result

        refs = _refs_to(rule.id)
        msg = T("dialog.delete_rule_confirm", name=rule.name)
        if refs:
            msg += "\n\n" + T("dialog.dependency_warning") + "\n".join(f"  • {n}" for n in refs)
        if (
            QMessageBox.question(
                self,
                T("ui.delete_rule"),
                msg,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self._rules = [r for r in self._rules if r.id != rule.id]
        _main_loop_mod.log_main(T("log.deleted_rule", name=rule.name, id=rule.id))
        for g in self._groups:
            g.rule_ids = [rid for rid in g.rule_ids if rid != rule.id]
        # 清理被刪規則的孤兒範本圖片（僅限舊版檔案路徑殘留）
        images_dir = _get_images_dir()
        for step in rule.steps:
            if step.type == "match_image":
                tmpl_path = step.params.get("template", "")
                if tmpl_path:
                    tmpl = Path(tmpl_path)
                    if tmpl.exists() and tmpl.parent.resolve() == images_dir.resolve():
                        still_used = any(
                            s.params.get("template", "") == tmpl_path
                            for r in self._rules
                            for s in r.steps
                            if s.type == "match_image"
                        )
                        if not still_used:
                            tmpl.unlink(missing_ok=True)
        # 自動清理其他規則指向被刪規則的參照（含 on_fail: jump）
        for r in self._rules:
            for s in r.steps:
                if s.type == "jump" and s.params.get("rule_id", "") == rule.id:
                    s.params["rule_id"] = ""
                of = s.params.get("on_fail", {})
                if (
                    isinstance(of, dict)
                    and of.get("action") == "jump"
                    and of.get("rule_id", "") == rule.id
                ):
                    of["rule_id"] = ""
        self._flush_save()
        self._refresh_rule_list()
        cur = self._get_current_rule()
        if cur is not None:
            self._step_list.set_steps(cur.steps)

    def _on_rule_context_menu(self, pos):
        item = self._rule_list.itemAt(pos)
        if item is None:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        menu = QMenu(self)
        if data and data[0] == "rule":
            act = menu.addAction(T("ui.copy_rule"))
            act.triggered.connect(self._duplicate_rule)
            copy_to_menu = menu.addMenu(T("ui.copy_to_group"))
            normal_groups = [g for g in self._groups if not g.id.startswith("__")]
            if normal_groups:
                for g in normal_groups:
                    group_act = copy_to_menu.addAction(group_display_name(g))
                    group_act.setData(g.id)
                    group_act.triggered.connect(
                        lambda checked, gid=g.id: self._duplicate_rule_to_group(gid)
                    )
            else:
                copy_to_menu.setEnabled(False)
            move_to_menu = menu.addMenu(T("ui.move_to_group"))
            if normal_groups:
                for g in normal_groups:
                    group_act = move_to_menu.addAction(group_display_name(g))
                    group_act.setData(g.id)
                    group_act.triggered.connect(
                        lambda checked, gid=g.id: self._move_rule_to_group(gid)
                    )
            else:
                move_to_menu.setEnabled(False)
        elif data and data[0] == "group":
            self._rule_list.setCurrentItem(item)
            gid = data[1]
            group = next((g for g in self._groups if g.id == gid), None)
            is_uncat = group and group.id == "__uncategorized__"
            if is_uncat:
                act = menu.addAction(T("ui.clear_uncategorized"))
                act.triggered.connect(self._clear_uncategorized)
                menu.addSeparator()
            else:
                act = menu.addAction(T("ui.rename"))
                act.triggered.connect(lambda: self._rename_group(item))
                act = menu.addAction(T("ui.group_settings"))
                act.triggered.connect(self._show_group_settings)
                menu.addSeparator()
            act = menu.addAction(T("ui.move_up"))
            act.triggered.connect(lambda checked, gid=gid: self._move_group_up(gid))
            act = menu.addAction(T("ui.move_down"))
            act.triggered.connect(lambda checked, gid=gid: self._move_group_down(gid))
            menu.addSeparator()
            act = menu.addAction(T("ui.delete_group"))
            act.triggered.connect(self._delete_group)
        menu.exec(self._rule_list.viewport().mapToGlobal(pos))

    def _next_duplicate_name(self, src_name: str) -> str:

        base = re.sub(r"\s+\(\d+\)$", "", src_name)
        existing = {r.name for r in self._rules}
        n = 2
        while f"{base} ({n})" in existing:
            n += 1
        return f"{base} ({n})"

    def _duplicate_rule(self):
        if self._loop and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.notice"), T("status.stop_first_copy_rule"))
            return
        cur = self._get_current_rule()
        if cur is not None:
            if not self._ensure_steps_committed():
                return
            cur.steps = self._step_list.get_steps()
        src = self._get_current_rule()
        if src is None:
            return
        import uuid

        new = deepcopy(src)
        new.id = f"rule_{uuid.uuid4().hex[:8]}"
        new.name = self._next_duplicate_name(src.name)
        self._rules.append(new)
        _main_loop_mod.log_main(
            T("notif.rule_copied", new_name=new.name, src_name=src.name, new_id=new.id)
        )
        dup_gid = None
        for g in self._groups:
            if src.id in g.rule_ids:
                g.rule_ids.append(new.id)
                dup_gid = g.id
                break
        self._flush_save()
        self._selected_rule_id = new.id
        self._refresh_rule_list(dup_gid)
        if self._loop:
            self._loop.reload_rules()

    def _duplicate_rule_to_group(self, target_gid: str):
        """Copy the current rule to the specified group."""
        if self._loop and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.notice"), T("status.stop_first_copy_rule"))
            return
        cur = self._get_current_rule()
        if cur is not None:
            if not self._ensure_steps_committed():
                return
            cur.steps = self._step_list.get_steps()
        src_rule = self._get_current_rule()
        if src_rule is None:
            return
        target_group = next((g for g in self._groups if g.id == target_gid), None)
        if target_group is None:
            return
        import uuid

        new_rule = deepcopy(src_rule)
        new_rule.id = "rule_" + uuid.uuid4().hex[:8]
        new_rule.name = self._next_duplicate_name(src_rule.name)
        self._rules.append(new_rule)
        logging.debug(
            '[dup rule] "%s" id=%s <- %s',
            new_rule.name,
            new_rule.id,
            src_rule.id,
        )
        target_group.rule_ids.append(new_rule.id)
        self._flush_save()
        self._selected_rule_id = new_rule.id
        self._refresh_rule_list(target_group.id)
        self._status_bar.showMessage(
            T(
                "notif.rule_copied",
                new_name=new_rule.name,
                src_name=src_rule.name,
                new_id=new_rule.id,
            ),
            4000,
        )
        if self._loop:
            self._loop.reload_rules()

    def _move_rule_to_group(self, target_gid: str):
        if self._loop and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.notice"), T("status.stop_first_move_rule"))
            return
        src_rule = self._get_current_rule()
        if src_rule is None:
            return
        if not self._ensure_steps_committed():
            return
        src_rule.steps = self._step_list.get_steps()
        if any(src_rule.id in g.rule_ids for g in self._groups if g.id == target_gid):
            return
        target_group = next((g for g in self._groups if g.id == target_gid), None)
        if target_group is None:
            return
        for g in self._groups:
            if src_rule.id in g.rule_ids:
                g.rule_ids.remove(src_rule.id)
        target_group.rule_ids.append(src_rule.id)
        self._flush_save()
        self._refresh_rule_list()
        self._status_bar.showMessage(
            T(
                "notif.rule_moved",
                rule_name=src_rule.name,
                group_name=group_display_name(target_group),
            ),
            4000,
        )
        if self._loop:
            self._loop.reload_rules()

    def _on_name_changed(self):
        rule = self._get_current_rule()
        if rule is None:
            return
        rule.name = self._edit_name.text()
        self._schedule_save()
        self._refresh_rule_list()

    def _set_save_state(self, state: str):
        _apply_save_state(self, state)

    def _refresh_save_label(self):
        _refresh_save_label(self)

    def _schedule_save(self):
        self._save_gen = getattr(self, "_save_gen", 0) + 1
        _apply_save_state(self, "dirty")
        self._save_timer.start()

    def _ensure_steps_committed(self) -> bool:
        """preflight：展開中的 Step 表單若無法提交就中止呼叫端。

        使用者可能只填了 Drag 終點的一軸；此時 Step 表單的 save() 會拒絕並保留
        表單。任何會寫檔、切換規則/任務或重建表單的操作都必須先經過這裡，
        否則未完成的輸入會被靜默丟棄。
        """
        step_list = getattr(self, "_step_list", None)
        if step_list is None:
            return True
        return step_list.commit_pending()

    def _commit_open_step_form(self) -> bool:
        """把目前展開的 Step 表單的最新值寫回 Step.params。

        使用者可能在輸入框尚未失去焦點（未觸發 editingFinished）時就觸發存檔，
        此時輸入值只存在於 Qt widget；不先提交就會把舊值寫進磁碟。

        只呼叫 Step 表單既有的 save()（經由 get_steps → _save_expanded）：
          * 不重建表單、不改變展開狀態
          * 不發 steps_changed、不觸發重複保存
          * 不改變 Step 順序、不動到其他規則
        回傳 False 表示提交失敗，此時呼叫端不得覆寫原檔。
        """
        step_list = getattr(self, "_step_list", None)
        if step_list is None:
            return True
        try:
            if not step_list.commit_pending():
                return False
        except RuntimeError as exc:
            if "has been deleted" in str(exc):
                # 表單已被 Qt 銷毀：已無可提交的內容，仍要保存其餘資料，但必須留下紀錄。
                logging.warning("展開中的 Step 表單已被銷毀，略過提交後繼續存檔")
                return True
            logging.exception("提交展開中的 Step 表單失敗，保留原檔不覆蓋")
            self._notif_stack.push(T("notif.task_save_failed_short"))
            return False
        except Exception:
            logging.exception("提交展開中的 Step 表單失敗，保留原檔不覆蓋")
            self._notif_stack.push(T("notif.task_save_failed_short"))
            return False
        return True

    def _do_debounced_save(self) -> bool:
        if not self._current_task:
            return False
        if self._task_load_failed:
            logging.warning("[_do_debounced_save] blocked: task load failed")
            if not self._task_load_failed_notified:
                self._task_load_failed_notified = True
                self._notif_stack.push(T("dialog.task_load_failed"))
            return False
        # 寫入磁碟前先提交目前展開的 Step 表單：
        # 使用者可能尚未讓輸入框失去焦點（未觸發 editingFinished），
        # 最新值只在 widget 裡，不提交就會把舊值寫回磁碟。
        # 提交失敗（例如 Drag 半套終點）尚未嘗試 persistence：維持 dirty，不誤報。
        if not self._commit_open_step_form():
            return False
        # UX 2B-03：只有實際寫入成功才顯示「已儲存」；寫入期間再次修改時
        # （_save_gen 已變），舊一輪成功不得清除新一輪的 dirty 狀態。
        gen = getattr(self, "_save_gen", 0)
        _apply_save_state(self, "saving")
        task_path = str(_rule_mod.get_tasks_dir() / f"{self._current_task}.json")
        logging.debug(
            "[_do_debounced_save] rules=%d groups=%d", len(self._rules), len(self._groups)
        )
        try:
            if self._loop:
                with self._loop._rules_lock:
                    ok = save_task_with_groups(self._rules, self._groups, task_path)
                    if ok:
                        self._loop._load_rules()
            else:
                ok = save_task_with_groups(self._rules, self._groups, task_path)
        except Exception:
            _apply_save_state(self, "failed")
            raise
        if ok:
            _apply_save_state(self, "saved" if getattr(self, "_save_gen", 0) == gen else "dirty")
            return True
        _apply_save_state(self, "failed")
        msg = T("notif.task_save_failed", path=task_path)
        _main_loop_mod.log_main(msg)
        self._notif_stack.push(T("notif.task_save_failed_short"))
        return False

    def _flush_save(self) -> bool:
        if not self._current_task:
            return True
        bg_ids = [r.id for r in self._rules if r.background]
        logging.debug("[save] _flush_save: rules=%d, background=%s", len(self._rules), bg_ids)
        self._save_timer.stop()
        if not self._do_debounced_save():
            return False
        _main_loop_mod.log_main(T("status.task_saved", count=len(self._rules)))
        return True

    def _rule_preflight_issues(self, rule) -> list[dict]:
        """這條規則的檢核問題（含定位資訊）。

        每筆：{key, step_idx, severity, text}
          severity：blocked＝會擋住執行；warning＝只提醒、不擋。
          step_idx：0-based 步驟位置；None＝整條規則層級的問題。
        來源是 core preflight（UX3-03：與執行期 BLOCKED 同一份判定），外加既有硬擋
        「自訂點擊 (0,0)」（preflight 只警告，GUI 維持舊的硬擋行為，不放寬驗證）。
        """
        issues: list[dict] = []
        steps = getattr(rule, "steps", None)
        if not isinstance(steps, list):
            steps = []
        pre = None
        try:
            pre = _preflight_mod.rule_preflight(rule)
        except Exception:
            logging.exception("rule_preflight failed; falling back to legacy checks")
        if pre is not None:
            raw = getattr(pre, "issues", None)
            if raw:
                for it in raw:
                    key = it.get("key", "")
                    if key == "custom_click_at_origin":
                        # 以 GUI 既有硬擋版本取代（同一問題不顯示兩次）
                        continue
                    issues.append(
                        {
                            "key": key,
                            "step_idx": it.get("step_idx"),
                            "severity": it.get("severity", "blocked"),
                            "text": T(f"exec_log.reason.{key}"),
                        }
                    )
            else:
                # 沒有步驟資訊的 preflight（舊版或測試替身）：仍要擋，定位停在規則層級
                for key in pre.problems or []:
                    issues.append(
                        {
                            "key": key,
                            "step_idx": None,
                            "severity": "blocked",
                            "text": T(f"exec_log.reason.{key}"),
                        }
                    )
                for key in pre.warnings or []:
                    if key == "custom_click_at_origin":
                        continue
                    issues.append(
                        {
                            "key": key,
                            "step_idx": None,
                            "severity": "warning",
                            "text": T(f"exec_log.reason.{key}"),
                        }
                    )
        else:
            for i, s in enumerate(steps):
                if s.type == "detect" and not str(s.params.get("text", "")).strip():
                    issues.append(
                        {
                            "key": "empty_detect_text",
                            "step_idx": i,
                            "severity": "blocked",
                            "text": T("notif.rule_validation_empty_text", idx=i + 1),
                        }
                    )
        for i, s in enumerate(steps):
            if s.type == "click" and s.params.get("target", "") == "custom":
                x, y = s.params.get("x", 0), s.params.get("y", 0)
                if x == 0 and y == 0:
                    issues.append(
                        {
                            "key": "custom_click_at_origin",
                            "step_idx": i,
                            "severity": "blocked",
                            "text": T("notif.rule_validation_zero_click", idx=i + 1),
                        }
                    )
        return issues

    def _rule_hard_problems(self, rule) -> list[str]:
        """真正執行前須攔截的問題（純文字）：以 core preflight 為準（UX3-03：與執行期
        BLOCKED 同一來源，不再自寫子集），外加 preflight 只警告的自訂點擊 (0,0)
        硬擋（舊行為保留，避免放寬驗證）。"""
        return [
            it["text"] for it in self._rule_preflight_issues(rule) if it["severity"] == "blocked"
        ]

    def _rule_for_check(self, rule):
        """檢核用的規則：目前正在編輯的那條改用編輯器裡的步驟。

        使用者可能改壞一步驟還沒存檔就按「開始」；若檢核只看最後存檔的狀態，
        會漏掉剛改壞的那一步，使用者要到執行期才看到 BLOCKED。
        """
        if getattr(self, "_selected_rule_id", None) != rule.id:
            return rule
        step_list = getattr(self, "_step_list", None)
        if step_list is None:
            return rule
        steps = step_list.get_steps()  # 展開中的表單會先嘗試提交
        if steps == rule.steps:
            return rule
        return replace(rule, steps=list(steps))

    def _collect_start_check_issues(self, group_ids) -> list[dict]:
        """啟動前檢核：本次會跑的規則有什麼問題。

        範圍＝所選群組內的規則 ＋ 背景監控規則（背景規則不在任何群組，
        但每幀都會評估 → 問題同樣要在開始前讓使用者知道）。
        """
        scope: list[str] = []
        seen: set[str] = set()
        for g in self._groups:
            if g.id not in group_ids:
                continue
            for rid in g.rule_ids:
                if rid not in seen:
                    seen.add(rid)
                    scope.append(rid)
        for r in self._rules:
            if getattr(r, "background", False) and r.id not in seen:
                seen.add(r.id)
                scope.append(r.id)
        rules_by_id = {r.id: r for r in self._rules}
        out: list[dict] = []
        for rid in scope:
            r = rules_by_id.get(rid)
            if r is None or not r.enabled:
                continue
            for it in self._rule_preflight_issues(self._rule_for_check(r)):
                out.append(
                    {
                        **it,
                        "rule_id": r.id,
                        "rule_name": r.name,
                        "background": bool(getattr(r, "background", False)),
                    }
                )
        return out

    def _save_current_rule(self):
        if self._task_load_failed:
            logging.warning("[_save_current_rule] blocked: task load failed")
            return
        if self._loop and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.notice"), T("status.stop_first_save"))
            return
        rule = self._get_current_rule()
        if rule is None:
            return
        if not self._ensure_steps_committed():
            return
        rule.name = self._edit_name.text()
        rule.enabled = self._edit_enabled.isChecked()
        rule.notes = self._edit_notes.toPlainText()
        rule.steps = self._step_list.get_steps()
        valid_ids = {r.id for r in self._rules}
        warnings = self._rule_hard_problems(rule)
        for i, s in enumerate(rule.steps):
            if s.type == "jump":
                tid = s.params.get("rule_id", "")
                if tid and tid not in valid_ids:
                    warnings.append(T("notif.rule_validation_missing_rule", idx=i + 1))
            elif (
                s.type == "match_image"
                and not s.params.get("template", "").strip()
                and not s.params.get("template_data", "").strip()
            ):
                warnings.append(T("notif.rule_validation_no_image", idx=i + 1))
            elif s.type == "notify" and not s.params.get("message", "").strip():
                warnings.append(T("notif.rule_validation_empty_notify", idx=i + 1))
            elif s.type == "compare" and not s.params.get("pattern", "").strip():
                warnings.append(T("notif.rule_validation_empty_regex", idx=i + 1))
        if warnings:
            self._status_bar.showMessage("⚠ " + "；".join(warnings), 8000)
        self._schedule_save()
        item = self._rule_list.currentItem()
        if item:
            prefix = _rule_prefix(rule.background, rule.quiet)
            item.setText(0, f"{prefix}[{'✓' if rule.enabled else '✗'}] {rule.name}")
            tags = _rule_tags(rule).lstrip()
            if tags:
                item.setText(1, tags)

    # === Click coordinate picker ===
    def _on_pick_coord(self):
        """Open click picker overlay, return client-relative ratio (x, y) or None."""
        title = self._window_combo.currentText()
        if title:
            activate_window(title)
        mod = load_sibling("click_picker", "gui/13_gui_click_picker.py")
        result = mod.pick_click_position(parent_window=self)
        if result is None:
            return None
        wr = get_window_rect(title) if title else None
        if wr:
            result = (result[0] - wr["x"], result[1] - wr["y"])
        self._edit_stack.setCurrentIndex(1)
        self._status_bar.showMessage(T("notif.coordinate_selected", x=result[0], y=result[1]))
        # Convert to ratio before storing
        if wr and wr["w"] > 0 and wr["h"] > 0:
            chrome = get_window_client_offset(title) or (0, 0)
            cx, cy = chrome
            client = get_window_client_size(title)
            client_w, client_h = client if client else (wr["w"] - 2 * cx, wr["h"] - 2 * cy)
            if client_w > 0 and client_h > 0:
                result = (
                    max(0.0, (result[0] - cx) / client_w),
                    max(0.0, (result[1] - cy) / client_h),
                )
            else:
                result = (result[0] / wr["w"], result[1] / wr["h"])
        return result

    # === ROI selector ===
    def _open_roi_selector(self):
        return self._screenshot_ctrl.open_roi_selector()

    def _open_capture_region(self):
        return self._screenshot_ctrl.open_capture_region()

    # === Test rule (delegated to TestRunController) ===

    def _set_test_running(self, running: bool):
        """B4：測試生命週期旗標。True＝dry-run 在途：停用測試鈕、顯示取消鈕。

        只代表「模擬預覽在途」，與正式執行（_loop.is_running）完全分離。
        """
        self._is_testing = bool(running)
        self._edit_test_cancel_btn.setVisible(running)

    def _restore_test_btn(self):
        """B4：測試結束（成功／失敗／例外／取消／截圖失敗）一律由此恢復 UI 狀態。"""
        self._is_testing = False
        self._edit_test_cancel_btn.setVisible(False)
        self._edit_test_btn.setEnabled(self._loop is None or not self._loop.is_running)
        self._edit_test_btn.setText(T("ui.test"))

    def _locate_from_test(self, ctx: dict, dialog) -> None:
        """B1：從測試結果定位回問題規則（重用 Phase 3A locate_rule_target，
        不另建定位機制）。定位失敗時由 locate_rule_target 顯示具體原因。"""
        dialog.close()
        self.locate_rule_target(
            ctx.get("task", ""), ctx.get("rule_id", ""), None, ctx.get("rule_name", "")
        )

    def _show_test_result(self, result: dict):
        ctx = result.get("locate") or {}
        if "seq" in ctx and ctx["seq"] != self._test_ctrl._run_seq:
            # B4：過期結果不得覆蓋新測試，也不得動到 UI 狀態
            self._status_bar.showMessage(T("test.stale_result"), 6000)
            return
        self._restore_test_btn()
        if result.get("cancelled"):
            # B4：取消是明確狀態：只顯示訊息，不開結果視窗、不算失敗
            self._status_bar.showMessage(T("test.cancelled_note"), 8000)
            return
        if "error" in result:
            QMessageBox.warning(self, T("dialog.test_result"), result["error"])
            return
        img = result["image"]
        log_text = result["log"]

        h, w = img.shape[:2]
        import cv2

        rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
        bytes_per_line = 3 * w
        qt_img = QImage(rgb.data, w, h, bytes_per_line, QImage.Format.Format_RGB888)
        pixmap = QPixmap.fromImage(qt_img)

        dialog = QDialog(self)
        dialog.setWindowTitle(T("dialog.test_result"))
        dialog.resize(min(960, w + 40), min(850, h + 200))
        layout = QVBoxLayout(dialog)

        title_lbl = QLabel(log_text.split("\n", 1)[0])
        title_lbl.setStyleSheet("font-weight: bold; font-size: 14px;")
        layout.addWidget(title_lbl)

        scroll = QScrollArea()
        img_label = QLabel()
        pixmap_scaled = pixmap.scaled(
            min(920, w),
            min(650, h),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        img_label.setPixmap(pixmap_scaled)
        scroll.setWidget(img_label)
        scroll.setWidgetResizable(True)
        scroll.setMinimumHeight(300)
        layout.addWidget(scroll)

        log_edit = QTextEdit()
        log_edit.setReadOnly(True)
        log_edit.setHtml(_test_log_html(log_text, result.get("log_dead") or []))
        log_edit.setMaximumHeight(150)
        layout.addWidget(log_edit)

        btn_box = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close_btn = btn_box.button(QDialogButtonBox.StandardButton.Close)
        close_btn.setText(T("dialog.close"))
        if ctx.get("rule_id"):
            # B1：以啟動時保存的 rule_id 定位；同名規則不會錯位
            locate_btn = btn_box.addButton(
                T("dialog.locate_problem"), QDialogButtonBox.ButtonRole.ActionRole
            )
            locate_btn.clicked.connect(lambda: self._locate_from_test(ctx, dialog))
        else:
            # B1：沒有有效 rule_id 時提示原因，絕不以規則名稱猜測定位
            hint_lbl = QLabel(T("test.no_locate_info"))
            hint_lbl.setStyleSheet("color: #caa900; font-size: 12px;")
            layout.addWidget(hint_lbl)
        btn_box.rejected.connect(dialog.close)
        layout.addWidget(btn_box)

        dialog.exec()

    # === OCR diagnostic ===
    def _switch_to_debug(self):
        title = self._window_combo.currentText()
        if not title:
            QMessageBox.warning(self, T("dialog.warning"), T("status.no_window"))
            return
        if self._loop is not None and self._loop.is_running:
            QMessageBox.warning(self, T("dialog.cannot_open"), T("status.stop_first_debug"))
            return
        self._debug_panel._window_title = title
        self._main_stack.setCurrentIndex(1)
        self._status_bar.showMessage(T("status.detecting", title=title))

    def _switch_to_rules(self):
        self._main_stack.setCurrentIndex(0)
        self._status_bar.showMessage(T("main.ready"))

    def _on_debug_rule_requested(self, rule_data: dict):
        import uuid

        if not self._ensure_steps_committed():
            # B2：中止建立並保留展開中的半填表單；明確告知原因，不靜默無反應
            self._status_bar.showMessage(T("debug.commit_blocked"), 8000)
            return
        cfg = self._rule_config_ctrl.load_config(self)
        rule = Rule(
            id=f"rule_{uuid.uuid4().hex[:8]}",
            name=rule_data["target_text"],
            enabled=True,
            steps=[
                Step(
                    type="detect",
                    params={
                        "text": str(rule_data["target_text"]).strip()
                        or T("step_form.enter_text_placeholder"),
                        "roi": rule_data.get("roi", {"x": 0, "y": 0, "w": 0, "h": 0}),
                        "match_mode": cfg.get("default_match_mode", "fuzzy"),
                        "fuzzy_threshold": cfg.get("default_fuzzy_threshold", 0.8),
                        "after_delay_ms": cfg.get("default_detect_after_delay_ms", 0),
                    },
                ),
                Step(
                    type="click",
                    params={
                        "target": "text_center",
                        "button": cfg.get("default_mouse_button", "left"),
                        "random_offset": cfg.get("default_random_offset", 3),
                        "x": 0,
                        "y": 0,
                        "after_delay_ms": cfg.get("default_after_delay_ms", 0),
                    },
                ),
            ],
        )
        self._rules.append(rule)
        _main_loop_mod.log_main(T("notif.rule_from_debug", name=rule.name, id=rule.id))
        target_group = None
        item = self._rule_list.currentItem()
        if item:
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if data:
                if data[0] == "group":
                    gid = data[1]
                else:
                    parent = item.parent()
                    if parent:
                        pdata = parent.data(0, Qt.ItemDataRole.UserRole)
                        gid = pdata[1] if pdata and pdata[0] == "group" else None
                    else:
                        gid = None
                if gid:
                    target_group = next((g for g in self._groups if g.id == gid), None)
        if target_group is None and self._groups:
            # fallback 不得落入未歸類（該群組規則啟動時不會執行）
            target_group = next((g for g in self._groups if g.id != "__uncategorized__"), None)
        if target_group:
            target_group.rule_ids.append(rule.id)
        self._flush_save()
        self._selected_rule_id = rule.id
        self._refresh_rule_list(target_group.id if target_group else None)
        self._main_stack.setCurrentIndex(0)
        self._debug_btn.setText(T("main.ocr_debug"))
        self._show_rule_detail(rule)
        self._status_bar.showMessage(
            T("notif.rule_added_from_debug", text=rule_data["target_text"])
        )

    def _on_debug_step_requested(self, data: dict):
        rule = self._get_current_rule()
        if rule is None:
            # B2：沒有目標規則時不靜默吞掉——提供「改為建立新規則」的出走，或明確取消
            if self._ask_debug_create_new_rule():
                self._on_debug_rule_requested(data)
            else:
                self._status_bar.showMessage(T("debug.step_cancelled"), 8000)
            return
        if not self._ensure_steps_committed():
            # B2：中止追加並保留展開中的半填表單（Drag 等未提交輸入不會遺失）
            self._status_bar.showMessage(T("debug.commit_blocked"), 8000)
            return
        cfg = self._rule_config_ctrl.load_config(self)
        rule.steps.append(
            Step(
                type="detect",
                params={
                    "text": str(data.get("target_text", "")).strip()
                    or T("step_form.enter_text_placeholder"),
                    "roi": data.get("roi", {"x": 0, "y": 0, "w": 0, "h": 0}),
                    "match_mode": cfg.get("default_match_mode", "fuzzy"),
                    "fuzzy_threshold": cfg.get("default_fuzzy_threshold", 0.8),
                    "after_delay_ms": cfg.get("default_detect_after_delay_ms", 0),
                },
            )
        )
        self._flush_save()
        self._step_list.set_steps(rule.steps)
        self._main_stack.setCurrentIndex(0)
        self._debug_btn.setText(T("main.ocr_debug"))
        _main_loop_mod.log_main(
            T(
                "notif.rule_from_debug_detect",
                name=rule.name,
                text=data.get("target_text", ""),
                id=rule.id,
            )
        )
        self._status_bar.showMessage(
            T("notif.step_added_from_debug", text=data.get("target_text", ""))
        )

    def _on_debug_template_requested(self, data: dict):
        import uuid

        if not self._ensure_steps_committed():
            # B2：中止建立並保留展開中的半填表單；明確告知原因，不靜默無反應
            self._status_bar.showMessage(T("debug.commit_blocked"), 8000)
            return
        cfg = self._rule_config_ctrl.load_config(self)
        rule = Rule(
            id=f"rule_{uuid.uuid4().hex[:8]}",
            name=data.get("name", T("step_form.template_rule_name")),
            enabled=True,
            steps=[
                Step(
                    type="match_image",
                    params={
                        "template_data": data.get("template_data", ""),
                        "template_source": _current_template_type(),
                        "capture_size": data.get("capture_size"),
                        "roi": data.get("roi", {"x": 0, "y": 0, "w": 0, "h": 0}),
                        "threshold": cfg.get("default_template_threshold", 0.85),
                        "match_color": False,
                        "color_tolerance": cfg.get("default_color_tolerance", 10),
                        "after_delay_ms": cfg.get("default_detect_after_delay_ms", 0),
                    },
                ),
                Step(
                    type="click",
                    params={
                        "target": "text_center",
                        "button": cfg.get("default_mouse_button", "left"),
                        "random_offset": cfg.get("default_random_offset", 3),
                        "x": 0,
                        "y": 0,
                        "after_delay_ms": cfg.get("default_after_delay_ms", 0),
                    },
                ),
            ],
        )
        self._rules.append(rule)
        _main_loop_mod.log_main(T("notif.rule_from_debug_new_template", name=rule.name, id=rule.id))
        target_group = None
        item = self._rule_list.currentItem()
        if item:
            item_data = item.data(0, Qt.ItemDataRole.UserRole)
            if item_data:
                if item_data[0] == "group":
                    gid = item_data[1]
                else:
                    parent = item.parent()
                    if parent:
                        pdata = parent.data(0, Qt.ItemDataRole.UserRole)
                        gid = pdata[1] if pdata and pdata[0] == "group" else None
                    else:
                        gid = None
                if gid:
                    target_group = next((g for g in self._groups if g.id == gid), None)
        if target_group is None and self._groups:
            # fallback 不得落入未歸類（該群組規則啟動時不會執行）
            target_group = next((g for g in self._groups if g.id != "__uncategorized__"), None)
        if target_group:
            target_group.rule_ids.append(rule.id)
        self._flush_save()
        self._selected_rule_id = rule.id
        self._refresh_rule_list(target_group.id if target_group else None)
        self._main_stack.setCurrentIndex(0)
        self._debug_btn.setText(T("main.ocr_debug"))
        self._show_rule_detail(rule)
        self._status_bar.showMessage(
            T("notif.template_rule_added_from_debug", name=data.get("name", ""))
        )

    def _ask_debug_create_new_rule(self) -> bool:
        """B2：目前沒有選取規則；問使用者是否改為建立新規則。

        回傳 True＝使用者選擇改走「建立新規則」；False＝取消，不異動任何規則。
        """
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(T("dialog.notice"))
        box.setText(T("debug.no_current_rule_ask"))
        create_btn = box.addButton(T("debug.create_new_rule"), QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        return box.clickedButton() is create_btn

    def _on_debug_template_step_requested(self, data: dict):
        rule = self._get_current_rule()
        if rule is None:
            # B2：沒有目標規則時不靜默吞掉——提供「改為建立新規則」的出走，或明確取消
            if self._ask_debug_create_new_rule():
                self._on_debug_template_requested(data)
            else:
                self._status_bar.showMessage(T("debug.step_cancelled"), 8000)
            return
        if not self._ensure_steps_committed():
            # B2：中止追加並保留展開中的半填表單；明確告知原因，不靜默無反應
            self._status_bar.showMessage(T("debug.commit_blocked"), 8000)
            return
        cfg = self._rule_config_ctrl.load_config(self)
        rule.steps.append(
            Step(
                type="match_image",
                params={
                    "template_data": data.get("template_data", ""),
                    "template_source": _current_template_type(),
                    "capture_size": data.get("capture_size"),
                    "roi": data.get("roi", {"x": 0, "y": 0, "w": 0, "h": 0}),
                    "threshold": cfg.get("default_template_threshold", 0.85),
                    "match_color": False,
                    "color_tolerance": cfg.get("default_color_tolerance", 10),
                    "after_delay_ms": cfg.get("default_detect_after_delay_ms", 0),
                },
            )
        )
        self._flush_save()
        self._step_list.set_steps(rule.steps)
        self._main_stack.setCurrentIndex(0)
        self._debug_btn.setText(T("main.ocr_debug"))
        _main_loop_mod.log_main(T("notif.rule_from_debug_template", name=rule.name, id=rule.id))
        self._status_bar.showMessage(
            T("notif.template_step_added_from_debug", name=data.get("name", ""))
        )

    # === Start / Pause ===
    def _show_group_selection_dialog(self) -> Optional[list[str]]:
        return self._group_selection_ctrl.show(self)

    def nativeEvent(self, eventType, message):
        handled, result, hid = _hk_handle_native(eventType, message)
        if hid is not None:
            self._on_hotkey(hid)
        return handled, result

    def _on_hotkey(self, hid: int):
        if hid == 2:
            # F9：開始/停止示範錄製（不搶焦點，遊戲保持前景）
            self._on_record_clicked()
            return
        if hid == 1:
            if self.isHidden() or self.isMinimized():
                self._restore_window()
            else:
                self.activateWindow()
            self._toggle_start()

    def _toggle_start(self):
        if self._is_starting:
            return
        if self._window_lost:
            self._stop_loop()
        elif self._loop is not None and self._loop.is_running:
            if self._loop.is_paused:
                self._loop.resume()
                self._btn_toggle.setText(T("main.stop"))
            else:
                self._stop_loop()
        else:
            self._start_loop()

    def _start_loop(self, group_ids: Optional[list[str]] = None):
        if self._task_load_failed:
            QMessageBox.critical(
                self, T("dialog.task_load_failed"), self._task_load_failed_message()
            )
            return
        if getattr(self, "_is_testing", False):
            # B4：規則測試進行中暫不開跑；測試（模擬預覽）與正式執行不得同時疊加
            QMessageBox.warning(self, T("dialog.warning"), T("status.stop_test_first"))
            return
        self._window_lost = False
        self._bg_fail_dialog_shown = False
        self._black_fail_dialog_shown = False
        title = self._window_combo.currentText()
        if not title:
            QMessageBox.warning(self, T("dialog.warning"), T("status.no_window"))
            return
        if getattr(self, "_recorder", None) and self._recorder.is_recording:
            QMessageBox.warning(self, T("dialog.warning"), T("record.stop_recording_first"))
            return
        if not self._rules:
            QMessageBox.warning(self, T("dialog.warning"), T("status.rule_list_empty"))
            return
        empty_steps = [r.name for r in self._rules if r.enabled and not r.steps]
        if empty_steps:
            names = "\n".join(f"  • {n}" for n in empty_steps[:5])
            suffix = (
                f"\n  {T('format.import_overflow', count=len(empty_steps) - 5)}"
                if len(empty_steps) > 5
                else ""
            )
            QMessageBox.warning(
                self,
                T("dialog.warning"),
                T("notif.steps_empty", names=names, suffix=suffix),
            )
            return
        if group_ids is None:
            group_ids = self._show_group_selection_dialog()
            if group_ids is None:
                return
        if not group_ids:
            QMessageBox.warning(self, T("dialog.warning"), T("status.at_least_one_group"))
            return
        # 單一啟用群組任務不彈群組確認窗 → 未歸類警告改走狀態列（非阻塞）
        if len([g for g in self._groups if g.enabled]) <= 1:
            uncat_count = self._group_selection_ctrl.uncat_enabled_count(self)
            if uncat_count:
                self._status_bar.showMessage(T("dialog.uncat_skip_hint", count=uncat_count), 8000)
        # 防呆：檢查本次會跑的規則（含背景監控）有沒有 preflight 問題
        # （UX3-03：與執行期 BLOCKED 同一來源），執行前硬性攔截；
        # 清單逐項可定位到對應規則／步驟。
        issues = self._collect_start_check_issues(group_ids)
        blocked = [it for it in issues if it["severity"] == "blocked"]
        if blocked:
            dialog = StartCheckDialog(
                self, blocked, [it for it in issues if it["severity"] != "blocked"]
            )
            dialog.exec()
            target = dialog.selected_target
            if target:
                self.locate_rule_target(self._current_task, target[0], target[1], target[2])
            return
        # 後台模式：啟動前先截一張測試幀，全黑 + 非系統管理員 → 彈窗（關鍵防線）
        if self._is_bg_mode():
            # 非系統管理員 → session 內只提醒一次（不阻斷）
            if not is_admin() and not getattr(self, "_admin_warned", False):
                self._admin_warned = True
                QMessageBox.warning(self, T("bg_capture.admin_title"), T("bg_capture.admin_warn"))
            _hwnd = get_window_hwnd(title)
            _test_img = capture_frame("frida", title, hwnd=_hwnd)
            if _test_img is not None and is_black_capture(_test_img) and not is_admin():
                resp2 = QMessageBox.warning(
                    self,
                    T("bg_capture.black_admin_title"),
                    T("bg_capture.black_admin_warn"),
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if resp2 != QMessageBox.StandardButton.Yes:
                    return
        # 提交未存編輯並同步寫入磁碟，確保主迴圈讀到的是最新規則
        task_path = str(_rule_mod.get_tasks_dir() / f"{self._current_task}.json")
        self._save_current_rule()
        if not self._flush_save():
            QMessageBox.critical(
                self,
                T("dialog.warning"),
                T("notif.task_save_failed", path=task_path),
            )
            return
        self._is_starting = True
        if self._is_bg_mode():
            activate_window_bg(title)
        else:
            activate_window(title)
        self._btn_toggle.setEnabled(False)
        self._btn_toggle.setText(T("status.initializing"))
        self._status_bar.showMessage(T("status.initializing_ocr"))
        self._init_worker = InitWorker(
            task_path,
            title,
            self._signals,
            active_group_ids=group_ids,
            config_path=self._config_path,
        )
        self._init_worker.finished.connect(self._on_init_finished)
        # R-5：MainLoop 真正開始執行（InitWorker.run() 內的 loop.start()）之前，
        # 先讓 OCR Debug 的驗證 worker 看見「主循環執行中」閘門。
        # 否則 loop.start() 到 GUI 收到 finished 訊號之間存在窗口，
        # 該窗口內先前的驗證 worker 仍會送出按鍵，與主循環重疊操作後台輸入。
        # 這裡只關 OCR Debug 的輸入測試閘門，不動編輯區的啟用狀態。
        self._set_debug_run_active(True)
        self._window_combo.setEnabled(False)
        # Hybrid：主視窗留在前景時，MainLoop._is_tool_foreground() 會擋掉所有
        # 輸入動作（click/key/drag/scroll 皆回 stop，規則本回合結束、下一幀重試）。
        # 啟動前先最小化主視窗，讓第一次循環不必等使用者手動切換視窗。
        # 只影響 hybrid：frida 不依賴前景；pynput 由 activate_window 交棒前景。
        # Focus Guard 本身完全不動 —— 使用者把 GUI 切回前景時保護照舊生效。
        if str(self._rule_config_ctrl.get_setting(self, "interaction_mode", "pynput")) == "hybrid":
            self._minimized_for_loop = self._minimize_for_loop_start()
        try:
            self._init_worker.start()
        except Exception:
            # 連執行緒都起不來 → 清除初始化狀態並恢復 Debug 閘門與目標視窗選單，
            # 否則兩者會永久停用（例外照原樣往外拋，語意不變）。
            self._is_starting = False
            self._set_debug_run_active(False)
            self._window_combo.setEnabled(True)
            self._restore_window_if_minimized_for_loop()
            raise

    def _minimize_for_loop_start(self) -> bool:
        """啟動循環前最小化主視窗，並確認真的已離開前景。

        ``showMinimized()`` 只是提出狀態變更；Windows 的前景切換由視窗管理員在
        訊息迴圈中處理，呼叫後不會立刻完成 → 不可假設前景狀態已同步，
        必須消化事件並輪詢確認，否則會出現「已呼叫最小化、第一次循環仍被擋下」
        的競態。回傳是否已成功最小化並離開前景。
        """
        try:
            # 記住最大化狀態，啟動失敗還原時要回到原本的版面。
            self._was_maxed = self.isMaximized()
            self.showMinimized()
        except Exception:
            return False
        deadline = time.monotonic() + _MINIMIZE_CONFIRM_TIMEOUT_SEC
        while time.monotonic() < deadline:
            QApplication.processEvents()
            if self.isMinimized() and not self._is_foreground_window():
                return True
            time.sleep(0.02)
        return self.isMinimized()

    def _is_foreground_window(self) -> bool:
        """主視窗自身是否為前景視窗（判準與 MainLoop._is_tool_foreground 相同）。"""
        try:
            import ctypes

            return ctypes.windll.user32.GetForegroundWindow() == int(self.winId())
        except Exception:
            return False

    def _restore_window_if_minimized_for_loop(self) -> None:
        """啟動失敗時把主視窗還原，避免使用者找不到工具或看不到錯誤對話框。"""
        if not getattr(self, "_minimized_for_loop", False):
            return
        self._minimized_for_loop = False
        self._restore_window()

    def _on_init_finished(self, success: bool, error_msg: str):
        self._btn_toggle.setEnabled(True)
        self._is_starting = False
        if success:
            self._loop = self._init_worker.loop
            self._loop.set_tool_hwnd(int(self.winId()))
            if self._current_task:
                # 執行事實綁定：以實際成功執行的視窗+模式校正任務紀錄
                task_path = str(_rule_mod.get_tasks_dir() / f"{self._current_task}.json")
                set_task_window(task_path, self._window_combo.currentText())
                set_task_interaction_mode(
                    task_path,
                    self._rule_config_ctrl.get_setting(self, "interaction_mode", "pynput"),
                )
            self._btn_toggle.setText(T("main.stop"))
            self._update_edit_enabled(False)
            self._status_bar.showMessage(
                T("status.detecting", title=self._window_combo.currentText())
            )
            self._status_timer.start(1000)
            self._exec_log_timer = QTimer()
            self._exec_log_timer.timeout.connect(self._update_exec_log)
            self._exec_log_timer.start(500)
            self._exec_log_widget.setVisible(True)
            self._exec_log_toggle.setText(T("exec_log.hide"))
        else:
            # 啟動失敗 → 恢復 OCR Debug 閘門與目標視窗選單（啟動前已先關上），
            # 否則兩者會永久停用。
            self._set_debug_run_active(False)
            self._window_combo.setEnabled(True)
            # 啟動前有最小化主視窗 → 先還原，否則錯誤對話框會跟著最小化，
            # 使用者會找不到工具也看不到錯誤。
            self._restore_window_if_minimized_for_loop()
            QMessageBox.critical(
                self, T("dialog.init_failed"), T("dialog.loop_start_failed", error=error_msg)
            )
            self._btn_toggle.setText(T("main.start"))
            self._status_bar.showMessage(T("status.init_error", error_msg=error_msg))

    def _stop_loop(self):
        self._is_starting = False
        self._status_timer.stop()
        self._sum_overlay.hide_now()
        if hasattr(self, "_exec_log_timer"):
            self._exec_log_timer.stop()
        if self._loop:
            entries = self._loop.get_execution_log()
            self._exec_log_widget._populate(entries)
            self._loop.stop()
            self._loop = None
        self._window_lost = False
        self._btn_toggle.setText(T("main.start"))
        self._update_edit_enabled(True)
        self._status_bar.showMessage(T("status.stopped"))
        self._update_rule_status()
        # UX3-01：執行中點擊日誌記下的 pending 定位，停止後自動執行
        pending = getattr(self, "_pending_locate", None)
        if pending is not None:
            self._pending_locate = None
            self.locate_rule_target(*pending)

    def _on_loop_finished(self, success: bool, msg: str):
        if self._loop is not None:
            self._stop_loop()

    def _on_bg_fail(self):
        """後台注入失敗：本輪執行第一次彈「診斷＋行動」對話框，之後降級為狀態列訊息。"""
        if getattr(self, "_bg_fail_dialog_shown", False):
            self._status_bar.showMessage(f"⚠ {T('dialog.bg_fail_status')}", 5000)
            return
        self._bg_fail_dialog_shown = True
        if not is_admin():
            text = T("dialog.bg_fail_not_admin")
        else:
            text = T("dialog.bg_fail_admin")
        self._show_bg_recover_dialog("dialog.bg_fail_title", text)

    def _on_black_fail(self):
        """後台截圖連續全黑：同 bg_fail 的「診斷＋行動」對話框模式。"""
        if getattr(self, "_black_fail_dialog_shown", False):
            self._status_bar.showMessage(f"⚠ {T('dialog.black_status')}", 5000)
            return
        self._black_fail_dialog_shown = True
        if not is_admin():
            text = T("dialog.black_not_admin")
        else:
            text = T("dialog.black_admin")
        self._show_bg_recover_dialog("dialog.black_title", text)

    def _show_bg_recover_dialog(
        self,
        title_key: str,
        text: str,
        switch_btn_key: str = "dialog.bg_fail_switch_fg",
        on_switch: Optional[Callable[[], None]] = None,
    ) -> None:
        """後台故障共通對話框：依管理員狀態給管理員重啟／前景切換建議，使用者保留選擇權。

        on_switch 可指定前景切換行為（診斷面板傳入不重啟任務的版本）。
        """
        box = QMessageBox(QMessageBox.Icon.Warning, T(title_key), "", parent=self)
        admin_btn = None
        if not is_admin() and getattr(sys, "frozen", False):
            admin_btn = box.addButton(
                T("dialog.bg_fail_relaunch_admin"), QMessageBox.ButtonRole.ActionRole
            )
        box.setText(text)
        switch_btn = box.addButton(T(switch_btn_key), QMessageBox.ButtonRole.ActionRole)
        box.addButton(T("dialog.bg_fail_keep_bg"), QMessageBox.ButtonRole.RejectRole)
        box.exec()
        clicked = box.clickedButton()
        if admin_btn is not None and clicked is admin_btn:
            self._relaunch_as_admin()
        elif clicked is switch_btn:
            if on_switch is not None:
                on_switch()
            else:
                self._switch_to_fg_and_restart()

    def _on_debug_bg_fail(self):
        """診斷面板點擊/按鍵測試後台失敗：專屬對話框（測試語境，切前景不動執行中任務）。

        測試是反覆操作，每 App 生命週期只彈一次；之後由面板紅色橫幅持續提供細節。
        """
        if getattr(self, "_debug_bg_fail_shown", False):
            return
        self._debug_bg_fail_shown = True
        text = T("dialog.debug_bg_fail_admin" if is_admin() else "dialog.debug_bg_fail_not_admin")
        self._show_bg_recover_dialog(
            "dialog.debug_bg_fail_title",
            text,
            switch_btn_key="dialog.debug_bg_fail_switch_fg",
            on_switch=self._switch_to_fg_only,
        )

    def _switch_to_fg_only(self):
        """診斷面板用：只切換前景設定，不停止/重啟執行中的任務。"""
        self._rule_config_ctrl.set_setting(self, "interaction_mode", "pynput")
        if self._current_task:
            task_path = str(_rule_mod.get_tasks_dir() / f"{self._current_task}.json")
            set_task_interaction_mode(task_path, "pynput")
        self._update_interaction_mode_label()
        self._status_bar.showMessage(T("dialog.debug_switched_fg"), 5000)

    def _switch_to_fg_and_restart(self):
        """切回前景模式並以剩餘群組重新開始。

        截圖源與輸入法綁定在 MainLoop 內，切模式必須重建 loop——once/repeat 群組
        進度會歸零重跑，這是架構上限，文案已如實標示「重新開始」。
        """
        ids = self._loop.get_active_group_ids() if self._loop else []
        self._stop_loop()
        self._rule_config_ctrl.set_setting(self, "interaction_mode", "pynput")
        if self._current_task:
            task_path = str(_rule_mod.get_tasks_dir() / f"{self._current_task}.json")
            set_task_interaction_mode(task_path, "pynput")
        self._update_interaction_mode_label()
        if not ids:
            self._status_bar.showMessage(T("dialog.bg_fail_no_groups"), 5000)
            return
        # 延遲啟動：讓舊 loop 排入佇列的 finished 先被處理（此時 _loop=None，no-op），
        # 否則遺言訊號會把剛建立的新 loop 誤殺（_on_loop_finished 無身份檢查）
        QTimer.singleShot(0, lambda: self._start_loop(group_ids=ids))

    def _relaunch_as_admin(self):
        """以系統管理員重新啟動（僅打包版按鈕可達）；UAC 取消則不動作。"""
        import ctypes

        ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, None, None, 1)
        if ret > 32:
            self._stop_loop()
            QApplication.quit()
        else:
            # UAC 被取消或非管理者帳戶：給回饋，不做任何變動
            self._status_bar.showMessage(T("dialog.admin_cancelled"), 5000)

    def _on_exec_log_toggle(self):
        visible = not self._exec_log_widget.isVisible()
        self._exec_log_widget.setVisible(visible)
        self._exec_log_toggle.setText(T("exec_log.hide") if visible else T("exec_log.toggle"))
        # 隱藏時停止輪詢，避免白花 GIL；顯示時恢復
        if hasattr(self, "_exec_log_timer"):
            if visible:
                if not self._exec_log_timer.isActive():
                    self._exec_log_timer.start(500)
            else:
                self._exec_log_timer.stop()

    def _update_exec_log(self):
        if not self._loop or not self._loop.is_running:
            return
        try:
            entries = self._loop.get_execution_log()
            self._exec_log_widget._populate(entries)
        except Exception as e:
            import logging

            logging.getLogger("gui").debug("exec log populate failed: %s", e)

    # === UX3-01/03 共用定位入口：從執行日誌或啟動檢核跳到規則／步驟 ===

    def _on_exec_log_locate(self, task: str, rule_id: str, step_idx: int, rule_name: str):
        """ExecutionLogWidget.locate_requested 的接收端。"""
        self.locate_rule_target(task, rule_id, step_idx, rule_name)

    def locate_rule_target(
        self, task_name: str, rule_id: str, step_idx: int | None = None, rule_name: str = ""
    ) -> bool:
        """把使用者定位到指定任務／規則／步驟（UX3-01 日誌、UX3-03 啟動檢核共用）。

        - 只以 rule_id 比對，絕不以規則名猜測（同名規則不會定位錯誤）。
        - step_idx 為步驟位置（Step 無 id）；<0 或 None 表示只定位規則。
        - 執行中不切換任務／編輯區：記 pending，停止後由 _stop_loop 自動執行。
        - 切換前先提交展開中的 Step 表單；提交被拒（半套終點）時中止定位，
          不丟棄使用者輸入。既有 dirty/save 流程（_on_task_changed /
          _on_rule_selected 內建 flush）負責落盤，本函式不另行寫檔。
        - 規則／步驟已刪除或任務不存在時顯示訊息，不靜默失敗。
        回傳 True 表示成功定位。
        """
        if self._loop and self._loop.is_running:
            self._pending_locate = (task_name, rule_id, step_idx, rule_name)
            self._status_bar.showMessage(
                T("locate.pending_after_stop", name=rule_name or rule_id), 8000
            )
            return False
        if not rule_id:
            self._status_bar.showMessage(T("locate.old_log_no_id"), 8000)
            return False
        if not self._ensure_steps_committed():
            self._status_bar.showMessage(T("locate.commit_blocked"), 8000)
            return False
        # 跨任務：先確認任務存在，再走既有任務切換流程（含 flush-save）
        if task_name and task_name != self._current_task:
            combo = getattr(self, "_task_combo", None)
            idx = combo.findText(task_name) if combo is not None else -1
            if idx < 0:
                self._status_bar.showMessage(T("locate.task_not_found", name=task_name), 8000)
                return False
            combo.setCurrentIndex(idx)
            if getattr(self, "_task_load_failed", False) or self._current_task != task_name:
                self._status_bar.showMessage(T("locate.task_switch_failed", name=task_name), 8000)
                return False
        rule = next((r for r in self._rules if r.id == rule_id), None)
        if rule is None:
            self._status_bar.showMessage(
                T("locate.rule_not_found", name=rule_name or rule_id), 8000
            )
            return False
        # 搜尋過濾會隱藏目標列：先清除搜尋，恢復完整樹
        search_edit = getattr(self, "_rule_search_edit", None)
        if search_edit is not None and search_edit.text():
            search_edit.clear()
        item = self._find_rule_tree_item(rule_id)
        if item is None:
            self._status_bar.showMessage(
                T("locate.rule_not_found", name=rule_name or rule_id), 8000
            )
            return False
        parent = item.parent()
        if parent is not None:
            parent.setExpanded(True)
        # setCurrentItem 觸發既有 _on_rule_selected：存檔上一條規則並顯示編輯區
        self._rule_list.setCurrentItem(item)
        if self._selected_rule_id != rule_id:
            # 選取被 _on_rule_selected 還原（展開表單拒絕提交）：不假裝成功
            self._status_bar.showMessage(T("locate.commit_blocked"), 8000)
            return False
        if step_idx is not None and step_idx >= 0:
            if step_idx < len(rule.steps):
                step_list = self._step_list
                if getattr(step_list, "_expanded_idx", None) != step_idx:
                    step_list._toggle_expand(step_idx)
                rows = getattr(step_list, "_rows", [])
                if step_idx < len(rows):
                    # 捲動到目標步驟列（找到祖先 QScrollArea；找不到就略過）
                    _w = rows[step_idx]
                    while _w is not None and not hasattr(_w, "ensureWidgetVisible"):
                        _w = _w.parentWidget()
                    if _w is not None:
                        _w.ensureWidgetVisible(rows[step_idx])
                self._status_bar.showMessage(
                    T("locate.located_step", name=rule.name, n=step_idx + 1), 8000
                )
            else:
                # 步驟被刪除／重排後位置已不存在：停在規則層級，不猜測指向別步
                self._status_bar.showMessage(T("locate.step_gone", name=rule.name), 8000)
        else:
            self._status_bar.showMessage(T("locate.located_rule", name=rule.name), 8000)
        return True

    def _find_rule_tree_item(self, rule_id: str):
        """在規則樹中以 rule_id 查找 QTreeWidgetItem（群組與常駐節點皆含）。"""
        rule_list = getattr(self, "_rule_list", None)
        if rule_list is None:
            return None
        for i in range(rule_list.topLevelItemCount()):
            top = rule_list.topLevelItem(i)
            for j in range(top.childCount()):
                child = top.child(j)
                cdata = child.data(0, Qt.ItemDataRole.UserRole)
                if cdata and len(cdata) > 1 and cdata[0] == "rule" and cdata[1] == rule_id:
                    return child
        return None

    def _update_edit_enabled(self, enabled: bool):
        editing = enabled and not self._task_load_failed
        self._rule_list.setEnabled(editing)
        if editing:
            self._rule_list.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
            self._rule_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        else:
            self._rule_list.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
            self._rule_list.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self._add_group_btn.setEnabled(editing)
        self._add_rule_btn.setEnabled(editing)
        self._del_rule_btn.setEnabled(editing)
        self._debug_btn.setEnabled(editing)

        # 目標視窗在 InitWorker 啟動當下就已綁定給截圖／輸入後端；
        # _loop 要等 InitWorker 成功才建立，故初始化期間 (_is_starting) 也必須擋。
        self._window_combo.setEnabled(
            enabled and not self._is_starting and not (self._loop and self._loop.is_running)
        )
        self._task_combo.setEnabled(enabled)
        self._task_new_btn.setEnabled(enabled)
        self._task_del_btn.setEnabled(enabled)
        self._task_import_btn.setEnabled(enabled)
        self._task_export_btn.setEnabled(enabled)
        # UX 2B-10：選單項目與原按鈕同步啟用狀態（fake 替身沒有 action 時跳過）
        _import_action = getattr(self, "_task_import_action", None)
        if _import_action is not None:
            _import_action.setEnabled(enabled)
        _export_action = getattr(self, "_task_export_action", None)
        if _export_action is not None:
            _export_action.setEnabled(enabled)
        # B4：測試進行中不得透過任意 callers 重新啟用測試鈕
        self._edit_test_btn.setEnabled(editing and not self._is_testing)
        self._edit_name.setEnabled(editing)
        self._edit_enabled.setEnabled(editing)
        self._edit_background.setEnabled(editing)
        self._edit_quiet.setEnabled(editing)
        self._step_list.setEnabled(editing)

        # 主循環執行期間停用 OCR Debug 的輸入測試按鈕。
        # enabled 的語意在所有呼叫點都是「循環未執行」（_start/_stop/任務載入皆同），因此 not enabled 即「循環執行中」。
        # 測試鈕會直接操作後台輸入（frida 模式），與執行中的主循環共用同一組
        # 後端狀態 → 兩邊同時送輸入會互相干擾。
        # 面板尚未建立或已關閉時安全略過（不直接操作面板內部 widget）。
        self._set_debug_run_active(not enabled)

        if editing:
            self._show_rule_detail(self._get_current_rule())

    def _set_debug_run_active(self, active: bool) -> None:
        """只同步 OCR Debug 面板的「主循環執行中」狀態。

        與 _update_edit_enabled 分開的原因：啟動流程需要在 MainLoop 真正開始
        執行之前先關上 Debug 的輸入測試閘門（R-5），但不能連帶把編輯區也
        停用（啟動流程的既有語意不變）。

        面板尚未建立或已關閉時安全略過。
        """
        panel = getattr(self, "_debug_panel", None)
        if panel is not None:
            panel.set_run_active(active)

    # === Thread-safe callbacks ===
    def _on_window_lost_from_thread(self):
        self._window_lost = True
        self._btn_toggle.setText(T("main.continue"))
        # 兩段式引導（上）：遺失當下明確告知下一步——重啟遊戲；恢復時另有通知。
        # 已知行為：輪詢期間手動暫停再恢復可能重複推送，低頻可接受
        self._notif_stack.push(T("main.window_lost_guidance"))

    def _on_window_recovered(self):
        """自動恢復後同步 GUI 狀態：loop 已在跑，按鈕應顯示「停止」而非「繼續」，
        否則使用者按「繼續」會經 _window_lost 分支誤停剛恢復的循環。"""
        self._window_lost = False
        if self._loop is not None and self._loop.is_running:
            self._btn_toggle.setText(T("main.stop"))
        self._notif_stack.push(T("main.window_recovered"))

    # === OCR Health ===

    # === Sponsor ===
    def _open_sponsor(self):
        import webbrowser

        from PyQt6.QtCore import QPoint

        menu = QMenu(self)
        ecpay_icon = self._make_circle_icon((0, 166, 81))
        paypal_icon = self._make_circle_icon((0, 112, 186))
        afdian_icon = self._make_circle_icon((231, 76, 60))
        menu.addAction(ecpay_icon, "ECPAY").triggered.connect(
            lambda: webbrowser.open("https://p.ecpay.com.tw/E0E3A")
        )
        menu.addAction(paypal_icon, "PayPal").triggered.connect(
            lambda: webbrowser.open("https://www.paypal.com/ncp/payment/9TGC4B3MYM9A6")
        )
        menu.addAction(afdian_icon, T("step_form.love_fadian")).triggered.connect(
            lambda: webbrowser.open("https://afdian.com/a/sid-1996")
        )
        menu.exec(self._sponsor_btn.mapToGlobal(QPoint(0, self._sponsor_btn.height())))

    def _open_log_viewer(self):
        if not hasattr(self, "_log_viewer") or self._log_viewer is None:
            self._log_viewer = LogViewer(self)
        self._log_viewer.show()
        self._log_viewer.raise_()
        self._log_viewer.activateWindow()

    # === About & Version ===
    def _show_about(self):
        QMessageBox.about(
            self,
            T("dialog.about"),
            f"<h3>OCR Trigger Clicker v{__version__}</h3>"
            + T("about.author", author=__author__)
            + T("about.project", url=__github__)
            + T("about.guide", url=_GUIDE_URL),
        )

    def _show_update_dialog(self, info, notes=None):
        dialog = _UpdateInfoDialog(info, notes, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._start_download(info)

    def _open_guide(self):
        import webbrowser

        webbrowser.open(_GUIDE_URL)

    def _open_tasks_folder(self):
        import os

        os.startfile(str(_rule_mod.get_tasks_dir()))

    def _open_share_website(self):
        import webbrowser

        webbrowser.open(
            "https://github.com/Sid-1996/ocr-trigger-clicker/discussions/categories/"
            "%E4%BB%BB%E5%8B%99%E6%AA%94%E6%A1%88%E5%88%86%E4%BA%AB"
        )

    def _check_version(self, force: bool = False):
        if self._updating:
            return
        if not force:
            config = self._load_config()
            if config.get("skip_update_check", False):
                return

        self._updating = True
        self._status_bar.showMessage(T("status.checking_update"))

        class _CheckWorker(QThread):
            result = pyqtSignal(object, object)  # (UpdateInfo | None, notes str | None)
            error = pyqtSignal(str, bool)  # (msg, forced)

            def __init__(self, forced):
                super().__init__()
                self.forced = forced

            def run(self):
                try:
                    info = _updater_mod.check_for_update(__version__)
                    notes = info.release_notes if info else None
                    self.result.emit(info, notes)
                except Exception as e:
                    self.error.emit(str(e), self.forced)

        self._check_worker = _CheckWorker(forced=force)
        self._check_worker.result.connect(self._on_update_checked)
        self._check_worker.error.connect(self._on_update_error)
        self._check_worker.start()

    def _on_update_checked(self, info, notes=None):
        self._updating = False
        if info is None:
            self._status_bar.showMessage(T("status.latest_version"), 3000)
            return

        self._status_bar.showMessage(T("status.update_found", version=info.version), 0)
        self._pending_update_ver = info.version
        orig_press = self._status_bar.mousePressEvent

        def _on_click(e):
            self._status_bar.mousePressEvent = orig_press
            self._status_bar.showMessage("")
            self._show_update_dialog(info, notes)

        self._status_bar.mousePressEvent = _on_click
        self._show_update_dialog(info, notes)

    def _on_update_error(self, msg, forced=False):
        self._updating = False
        self._status_bar.showMessage("")
        if forced:
            QMessageBox.warning(
                self,
                T("dialog.update_failed"),
                T("update.check_failed", msg=msg),
            )
        else:
            logging.warning(T("log.update_failed_bg", msg=msg))

    def _start_download(self, info):
        if self._downloading:
            return
        self._downloading = True

        # Velopack 下載不支援中途取消：進度窗僅回報，不提供取消
        self._progress = QProgressDialog(T("update.downloading"), "", 0, 0, self)
        self._progress.setCancelButton(None)
        self._progress.setWindowTitle(T("update.download_version", version=info.version))
        self._progress.setWindowModality(Qt.WindowModality.WindowModal)
        self._progress.setMinimumDuration(0)

        class _ApplyWorker(QThread):
            finished = pyqtSignal()
            error = pyqtSignal(str)
            progress = pyqtSignal(object)

            def run(self):
                try:
                    _updater_mod.download_and_apply(
                        info,
                        progress_cb=lambda *a: self.progress.emit(a[0] if a else None),
                    )
                    self.finished.emit()
                except Exception as e:
                    self.error.emit(str(e))

        self._dl_worker = _ApplyWorker()
        self._dl_worker.setParent(self)
        self._dl_worker.progress.connect(self._on_download_progress)
        self._dl_worker.finished.connect(self._on_download_finished)
        self._dl_worker.error.connect(self._on_download_error)
        self._dl_worker.start()

    def _on_download_progress(self, value):
        # 框架進度值格式不承諾：是 0~100 整數就顯示百分比，其餘維持脈動視窗
        if isinstance(value, int) and not isinstance(value, bool) and 0 < value <= 100:
            self._progress.setLabelText(f"{T('update.downloading')} {value}%")

    def _on_download_finished(self):
        if not self._task_load_failed and not self._flush_save():
            if getattr(self, "_progress", None) is not None:
                self._progress.close()
            self._downloading = False
            self._report_task_save_failed()
            return
        # download_and_apply 已排定 Update.exe 換目錄並重啟：立刻讓位退出
        config = self._load_config()
        config["just_updated"] = getattr(self, "_pending_update_ver", "")
        self._save_config(config)
        self._downloading = False
        QApplication.quit()
        os._exit(0)

    def _on_download_error(self, msg):
        self._progress.close()
        self._downloading = False
        QMessageBox.critical(
            self,
            T("dialog.download_failed"),
            T("update.download_error", msg=msg),
        )

    def _open_settings(self):
        SettingsDialog(self).exec()
        self._rule_config_ctrl.reset_cache()
        if self._loop:
            # 主循環持有獨立的 ConfigStore 快取，一併失效才能讓 scan_interval 等設定即時生效
            self._loop._config_store.reset_cache()
        self._update_interaction_mode_label()

    def closeEvent(self, event):
        self._save_window_geometry()
        self._rule_config_ctrl.reset_cache()
        config = self._load_config()
        behavior = config.get("close_behavior", "tray")
        show_confirm = config.get("show_close_confirm", True)

        if show_confirm:
            title = T("dialog.close_confirm.title")
            msg = (
                T("dialog.close_confirm.msg")
                if behavior == "quit"
                else T("dialog.close_confirm.tray_msg")
            )
            box = QMessageBox(self)
            box.setWindowTitle(title)
            box.setIcon(QMessageBox.Icon.Question)
            box.setText(msg)
            box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            box.setDefaultButton(QMessageBox.StandardButton.No)
            cb = QCheckBox(T("dialog.close_confirm.dont_show"))
            box.setCheckBox(cb)
            if box.exec() != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            if cb.isChecked():
                config["show_close_confirm"] = False
                self._save_config(config)

        if behavior == "quit":
            if not self._quit_app():
                event.ignore()
                return
            event.accept()
        else:
            event.ignore()
            self._was_maxed = self.isMaximized()
            self.hide()
            self._tray.showMessage(
                "OCR Trigger Clicker",
                T("dialog.close_confirm.background_msg"),
                QSystemTrayIcon.MessageIcon.Information,
                2000,
            )

    def _restore_window(self):
        if self.isHidden():
            self.show()
        # 統一還原：先前最小化到匣記住的最大化，或目前仍可見且最大化的狀態都保留
        if getattr(self, "_was_maxed", False) or self.isMaximized():
            self.showMaximized()
        else:
            self.showNormal()
        self.raise_()
        self.activateWindow()

    def showEvent(self, event):
        super().showEvent(event)
        if not self._centered_once:
            self._centered_once = True
            self._center_on_screen()
        self._observe_normal_rect()

    def _center_on_screen(self):
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        ag = screen.availableGeometry()
        self.move(
            ag.x() + (ag.width() - self.width()) // 2,
            ag.y() + (ag.height() - self.height()) // 2,
        )

    def _quit_app(self) -> bool:
        self._save_window_geometry()
        if not self._task_load_failed and not self._flush_save():
            self._report_task_save_failed()
            return False
        if getattr(self, "_debug_panel", None) is not None:
            self._debug_panel.cancel_active_tests()
        _hk_unregister(int(self.winId()))
        if getattr(self, "_recorder", None) and self._recorder.is_recording:
            try:
                self._recorder.stop()
            except Exception:
                logging.exception("退出時停止錄製失敗")
        self._status_timer.stop()
        if self._loop:
            self._loop.stop()
        self._perf_timer.stop()
        QApplication.quit()
        return True

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._restore_window()


class _UpdateInfoDialog(QDialog):
    def __init__(self, info, notes=None, parent=None):
        super().__init__(parent)
        self._info = info
        self.setWindowTitle(T("update.dialog.title", version=info.version))
        self.setMinimumSize(480, 380)
        self.resize(560, 500)

        layout = QVBoxLayout(self)

        header = QLabel(T("update.dialog.header", version=info.version))
        header.setWordWrap(True)
        header.setStyleSheet("font-size: 14px; font-weight: bold; margin-bottom: 8px;")
        layout.addWidget(header)

        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        if notes:
            browser.setMarkdown(notes)
        else:
            browser.setPlainText(T("update.dialog.no_notes"))
        layout.addWidget(browser)

        btn_layout = QHBoxLayout()
        auto_btn = QPushButton(T("update.dialog.auto"))
        auto_btn.clicked.connect(self.accept)

        manual_btn = QPushButton(T("update.dialog.manual"))
        manual_btn.clicked.connect(self._open_release)

        cancel_btn = QPushButton(T("ui.cancel"))
        cancel_btn.clicked.connect(self.reject)

        btn_layout.addWidget(auto_btn)
        btn_layout.addWidget(manual_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

    def _open_release(self):
        import webbrowser

        webbrowser.open(self._info.release_url)
        self.reject()


def _wait_exit_pid_arg(timeout_s: float = 20.0) -> None:
    """啟動參數含 --wait-exit-pid=N 時，等該 PID 退出後才繼續（內建 relaunch）。

    取代已移除的 updater.exe --mode=relaunch：新舊程序不重疊，
    單一實例防護才不會把重啟的新程序誤擋下。
    """
    import ctypes

    keep: list[str] = []
    pid: int | None = None
    for a in sys.argv[1:]:
        if a.startswith("--wait-exit-pid="):
            try:
                pid = int(a.split("=", 1)[1])
            except ValueError:
                pid = None
        else:
            keep.append(a)
    sys.argv[1:] = keep
    if pid is None:
        return
    process_synchronize = 0x00100000
    wait_timeout = 0x00000102
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(process_synchronize, False, pid)
    if not handle:
        return
    try:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if kernel32.WaitForSingleObject(handle, 500) != wait_timeout:
                break
    finally:
        kernel32.CloseHandle(handle)


def _relaunch_detached(launch_args: list[str], cwd: str | None) -> bool:
    """分離程序重啟自己；新程序等本程序退出後才初始化（見 _wait_exit_pid_arg）。"""
    cmd = [sys.executable, *launch_args, f"--wait-exit-pid={os.getpid()}"]
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    for extra in (breakaway, 0):
        try:
            subprocess.Popen(cmd, creationflags=flags | extra, close_fds=True, cwd=cwd)
            return True
        except OSError:
            continue
    return False


if __name__ == "__main__":
    import sys
    import traceback
    from pathlib import Path

    from _loader import load_sibling

    _log_cfg = load_sibling("logging_config", "core/00_logging_config.py")

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    _log_cfg.get_logger("gui")  # ensure root handler is set up
    if "--debug" in sys.argv:
        _log_cfg.enable_debug()
    # 內建 relaunch：帶 --wait-exit-pid=N 時先等舊程序退出並從 argv 移除
    _wait_exit_pid_arg()

    # 自癒：移除自身執行檔上的「以系統管理員身分執行」相容性層級。
    # 否則 Velopack 以非提權 CreateProcess 啟動 --veloapp-install hook 會被
    # Windows 拒絕（Win32 740 / os error -2147024156），安裝與更新都會失敗。
    try:
        load_sibling("appcompat", "core/13_appcompat.py").heal()
    except Exception:
        logging.debug("appcompat 自癒不可用", exc_info=True)

    # Velopack 安裝／更新 hook：必須在任何 UI 建立前執行（開發模式為 no-op）
    try:
        from velopack import App

        App().set_auto_apply_on_startup(True).run()
    except Exception:
        logging.debug("velopack App.run 不可用（開發模式）", exc_info=True)

    _log_cfg.cleanup_stale_logs()

    # 防禦：原生崩潰（access violation 等）與未捕獲例外都留下可讀痕跡，
    # 不再「app 無訊息直接關閉」。
    import faulthandler

    if sys.stderr is not None:
        faulthandler.enable()
    else:
        # windowed 打包（無 console）下 sys.stderr 為 None，faulthandler 須
        # 明確指向檔案，否則 enable() 本身拋 RuntimeError 導致啟動失敗。
        _faulthandler_fh = open(_log_cfg.get_log_dir() / "faulthandler.log", "a", encoding="utf-8")
        faulthandler.enable(file=_faulthandler_fh, all_threads=True)

    def _excepthook(exc_type, exc_value, exc_tb):
        logging.getLogger("gui").error(
            "未捕獲例外，已記錄並提示使用者", exc_info=(exc_type, exc_value, exc_tb)
        )
        try:
            app = QApplication.instance()
            if app is not None:
                from PyQt6.QtWidgets import QMessageBox

                box = QMessageBox()
                box.setWindowTitle("發生未預期的錯誤")
                box.setText(str(exc_value) or exc_type.__name__)
                box.setDetailedText(
                    "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
                )
                box.exec()
        except Exception:
            pass

    sys.excepthook = _excepthook

    # Read language preference before creating any GUI
    from core._paths import get_data_path

    # 統一以 %APPDATA% config 為準（與 MainWindow._config_path 一致），
    # 避免 dev 模式寫 APPDATA、啟動卻讀專案根 config 導致語系永不生效。
    # 使用者存過的 language 優先；沒存 → 依系統語言（中文→繁中、其他→英文）。
    _cfg_path = Path(get_data_path("config.json"))
    _detected_lang = detect_system_language()
    try:
        _app_cfg = json.loads(_cfg_path.read_text(encoding="utf-8"))
        set_language(_app_cfg.get("language") or _detected_lang)
    except (FileNotFoundError, json.JSONDecodeError, KeyError):
        set_language(_detected_lang)

    # 單一實例防護：第二份程式提示後退出（雙開會鎖死安裝目錄、妨礙日後更新）
    import ctypes

    _single_instance_mutex = ctypes.windll.kernel32.CreateMutexW(
        None, False, "Local\\OCRTriggerClicker.SingleInstance"
    )
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        QMessageBox(
            QMessageBox.Icon.Warning,
            T("dialog.already_running.title"),
            T("dialog.already_running.msg"),
        ).exec()
        sys.exit(0)

    try:
        app = QApplication(sys.argv)
        app.setQuitOnLastWindowClosed(False)
        win = MainWindow()
        win.show()
        sys.exit(app.exec())
    except Exception:
        with open(_log_cfg.get_log_dir() / "startup_error.log", "w", encoding="utf-8") as f:
            traceback.print_exc(file=f)
        raise
