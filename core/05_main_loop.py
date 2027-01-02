import contextlib
import hashlib
import logging
import math
import os
import random
import re
import sys as _sys
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from ctypes import wintypes
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np

_sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _loader import load_sibling  # noqa: E402
from _version import __version__  # noqa: E402
from i18n import T  # noqa: E402

_screenshot = load_sibling("screenshot", "core/01_screenshot.py")
_ocr = load_sibling("ocr_engine", "core/02_ocr_engine.py")
_input_mod = load_sibling("pynput_input", "core/03_pynput_input.py")
_bg_input = load_sibling("bg_input", "core/16_bg_input.py")
_hybrid = load_sibling("hybrid_input", "core/19_hybrid_input.py")
_rule = load_sibling("rule_engine", "core/04_rule_engine.py")
_preflight_mod = load_sibling("rule_preflight", "core/rule_preflight.py")
PreflightResult = _preflight_mod.PreflightResult
group_display_name = load_sibling("rule_models", "core/rule_models.py").group_display_name
_perf = load_sibling("performance_monitor", "core/10_performance_monitor.py")
PerformanceMonitor = _perf.PerformanceMonitor
_config_store = load_sibling("config_store", "core/config_store.py")
ConfigStore = _config_store.ConfigStore
get_window_hwnd_orig = getattr(_screenshot, "get_window_hwnd", lambda title: None)

_MIN_INTERVAL_SEC = 0.1
_MAX_CPS = 5
_CPS_WINDOW_SEC = 1.0
_BLACK_VERIFY_SEC = 5.0  # 後台全黑持續這麼久才做螢幕交叉驗證（避開黑幕過場）
# 數字加總需連續穩定這麼久才顯示，避免畫面切換／數字動畫中的中途總和一閃而過
_SUM_CONFIRM_SEC = 0.35

list_windows = _screenshot.list_windows
get_window_rect = _screenshot.get_window_rect
get_window_rect_hwnd = getattr(_screenshot, "get_window_rect_hwnd", lambda hwnd: None)
get_dpi_scaling_factor = getattr(_screenshot, "get_dpi_scaling_factor", lambda hwnd: 1.0)
capture = _screenshot.capture
capture_window_content = getattr(_screenshot, "capture_window_content", lambda title: None)
_capture_pipeline = load_sibling("capture_pipeline", "core/17_capture_pipeline.py")
capture_frame = _capture_pipeline.capture_frame
_pw = load_sibling("print_window", "core/15_print_window.py")
is_black_capture = _pw.is_black_capture
is_admin = _pw.is_admin
activate_window = _screenshot.activate_window
get_window_client_offset = getattr(_screenshot, "get_window_client_offset", lambda title: None)
get_window_client_size = getattr(_screenshot, "get_window_client_size", lambda title: None)
get_window_client_rect = getattr(_screenshot, "get_window_client_rect", lambda title: None)
get_client_rect_for_image = getattr(
    _screenshot, "get_client_rect_for_image", lambda title, img_w, img_h: None
)
get_client_size_hwnd = getattr(_screenshot, "get_client_size_hwnd", lambda hwnd: None)
is_window_foreground = _perf.is_window_foreground
is_window_minimized = _perf.is_window_minimized
OcrResult = _ocr.OcrResult
recognize = _ocr.recognize
find_text = _ocr.find_text
init_engine = _ocr.init_engine


def _is_finite_number(value) -> bool:
    """value 是否為有限數值。

    None、NaN、±Infinity、非數值型別皆回 False。
    巨整數（10**400）轉 float 會 OverflowError，也視為非有限。
    """
    if not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def resolve_drag_end(params: dict, start: tuple, resolve_point) -> tuple:
    """Drag 終點解析：僅接受明確的 end_x/end_y，兩者必須完整且合法。

    終點座標系由 `end_roi_coord` 決定（GUI 拾取固定寫 "client"）；舊資料沒有
    此欄位時沿用 `roi_coord`，與加欄位前的解讀完全相同。

    未設定終點時不再推算 start + dx/dy，直接由呼叫方以 stop 結束步驟，
    避免將舊 PX offset 靜默當作新終點。
    """
    end_x = params.get("end_x")
    end_y = params.get("end_y")
    if end_x is None or end_y is None:
        raise ValueError("drag_end_incomplete")
    if isinstance(end_x, bool) or isinstance(end_y, bool):
        raise ValueError("drag_end_invalid_type")
    if not _is_finite_number(end_x) or not _is_finite_number(end_y):
        raise ValueError("drag_end_invalid_value")
    end_x_f, end_y_f = float(end_x), float(end_y)
    end_coord = params.get("end_roi_coord")
    if end_coord is None:
        end_coord = params.get("roi_coord")
    return resolve_point(end_x_f, end_y_f, end_coord)


Rule = _rule.Rule
RuleGroup = _rule.RuleGroup
# Step 取自同一個 rule_models 模組實例（_rule 內部以 load_sibling("rule_models", ...) 載入），
# 因此與正式載入路徑（rule_serialization.load_rules、GUI 建構）產生的 Step 是同一個
# class object，可安全用 isinstance 判斷，不需以 __class__.__name__ 猜測。
Step = _rule.Step
load_rules = _rule.load_rules
load_groups = _rule.load_groups
save_rules = _rule.save_rules
RuleFileError = _rule.RuleFileError
get_effective_capture_size = _rule.get_effective_capture_size
_tmpl = load_sibling("template_matching", "core/11_template_matching.py")
MatchResult = _tmpl.MatchResult
match_template = _tmpl.match_template
scale_candidates = _tmpl.scale_candidates
img_to_b64 = _tmpl.img_to_b64
_logging_config = load_sibling("logging_config", "core/00_logging_config.py")
_obs_mod = load_sibling("observation", "core/observation.py")
_number_sum = load_sibling("number_sum", "core/21_number_sum.py")
sum_numbers = _number_sum.sum_numbers


def _ensure_main_logger() -> logging.Logger:
    return _logging_config.get_logger("main_loop")


def log_main(msg: str):
    _ensure_main_logger().info(msg)


def crop_roi(img: np.ndarray, roi: dict) -> np.ndarray | None:
    h, w = img.shape[:2]
    x1 = max(0, int(roi["x"]))
    y1 = max(0, int(roi["y"]))
    x2 = min(w, int(roi["x"]) + int(roi["w"]))
    y2 = min(h, int(roi["y"]) + int(roi["h"]))
    if x2 <= x1 or y2 <= y1:
        return None
    return img[y1:y2, x1:x2]


class RuleRunOutcome(Enum):
    """單條規則一次執行的結果。

    BLOCKED 代表 Preflight 判定此規則目前不可執行（規則結構或步驟參數有問題）；
    呼叫端據此推進 group pointer 或略過本輪，不得用 ctx.force_advance 偽裝。
    """

    COMPLETED = "completed"
    BLOCKED = "blocked"
    STOPPED = "stopped"
    PENDING = "pending"


@dataclass
class StepContext:
    img: np.ndarray
    rect: dict
    matched_text: Optional[OcrResult] = None
    matched_box: Optional[dict] = None
    triggered: bool = False
    force_advance: bool = False
    on_fail_fired: bool = False
    # ponytail: 跳轉旗標——_handle_jump / _handle_on_fail(jump) 設為 True 後，
    # _process_rules 不再呼叫 _advance_rule_in_group()，避免覆蓋跳轉目標 ptr。
    # 否則當前一步是 click/key/drag/scroll（設 triggered=True）的規則執行 jump 時，
    # 下一幀 _advance_rule_in_group() 會把 ptr 再 +1 蓋掉跳轉目標，導致目標規則從未執行。
    jumped: bool = False
    # 群組被 notify 移除時設 True。語意不同於 jumped（跳轉）：_process_rules
    # 不得再推進 pointer，否則會對「下一個群組」多做一次 +1，跳過其第一條規則。
    group_removed: bool = False
    step_idx: int = -1
    best_confidence: float = -1.0
    ocr_elapsed_ms: float = 0
    ocr_cache_hit: bool = False
    matched_ns: int = 0
    prematch: Optional[dict] = None
    sum_total: int = 0
    sum_count: int = 0
    sum_stable: bool = False
    sum_foreground: bool = False


@dataclass
class StepResult:
    action: str  # "continue" | "stop" | "jump_step"
    step_index: int = -1
    detail: str = ""


def _prematch_pure(
    img: np.ndarray,
    template_path: str,
    roi: dict | None,
    threshold: float,
    template_data: str | None,
    capture_size,
    current_size,
    match_color: bool,
    color_tolerance,
    color_mask=None,
):
    """執行緒池純計算函式：只跑 match_template，不碰任何執行個體狀態、不讀檔、
    不呼叫 Win32。capture_size/current_size/roi 皆由主執行緒預算後傳入，避免
    N 次/幀的重複 I/O（變慢元兇）。回傳 match_template(return_best=True) 原始結果。
    """
    return match_template(
        img,
        template_path,
        roi,
        threshold,
        template_data=template_data,
        capture_size=capture_size,
        current_size=current_size,
        match_color=match_color,
        color_tolerance=color_tolerance,
        color_mask=color_mask,
        return_best=True,
    )


def _parse_hex_color(value) -> tuple[int, int, int] | None:
    """'#RRGGBB' → (R, G, B)；格式錯誤回 None。"""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if len(s) != 7 or not s.startswith("#"):
        return None
    try:
        return int(s[1:3], 16), int(s[3:5], 16), int(s[5:7], 16)
    except ValueError:
        return None


def _color_match_fraction(
    region_bgr: np.ndarray, rgb: tuple[int, int, int], tolerance: int
) -> float:
    """ROI 內每個通道與目標色差 ≤ tolerance 的像素比例（0.0–1.0）。

    影像是 OpenCV BGR，目標色以 RGB 存，比較時把目標反轉成 BGR。
    """
    if region_bgr is None or region_bgr.size == 0 or region_bgr.ndim != 3:
        return 0.0
    target = np.array([rgb[2], rgb[1], rgb[0]], dtype=np.int16)
    tol = max(0, min(255, int(tolerance)))
    lower = np.clip(target - tol, 0, 255).astype(np.uint8)
    upper = np.clip(target + tol, 0, 255).astype(np.uint8)
    matched = cv2.inRange(region_bgr, lower, upper)
    return float(np.count_nonzero(matched)) / matched.size


def _crop_hash(crop: np.ndarray) -> bytes:
    """ROI 裁切內容指紋（blake2b-16B）。RapidOCR 對相同輸入 deterministic，
    故逐位元相同的裁切可直接複用上次辨識結果而不需重跑 OCR。"""
    return hashlib.blake2b(np.ascontiguousarray(crop).tobytes(), digest_size=16).digest()


def _color_mask_key(color_mask) -> tuple | None:
    """把 color_mask 正規化成可 hash 的 cache key；無效時回 None（舊行為）。"""
    if not isinstance(color_mask, dict):
        return None
    colors = color_mask.get("colors")
    if not isinstance(colors, (list, tuple)) or not colors:
        return None
    try:
        tolerance = max(0, min(255, int(color_mask.get("tolerance", 0))))
    except (TypeError, ValueError):
        return None
    color_key = []
    for color in colors[:8]:
        if not isinstance(color, (list, tuple)) or len(color) != 3:
            continue
        try:
            color_key.append(tuple(max(0, min(255, int(v))) for v in color))
        except (TypeError, ValueError):
            continue
    if not color_key:
        return None
    mode = str(color_mask.get("mode", "ignore")).strip().lower()
    if mode not in ("ignore", "keep"):
        return None
    return (tuple(color_key), tolerance, mode)


def _client_center_offset(
    window_rect: dict, client_origin_screen: tuple[int, int], client_size: tuple[int, int]
) -> tuple[int, int]:
    """客戶區中心相對於整個視窗左上角的位置。"""
    return (
        client_origin_screen[0] - window_rect["x"] + client_size[0] // 2,
        client_origin_screen[1] - window_rect["y"] + client_size[1] // 2,
    )


_VERIFY_LOOP_WARN_SEC = (
    8  # 循環群組長驗證警告閾值（秒）：與 GUI preset 反推一致（>=8000ms 視為 long）
)


def should_warn_loop_verify(
    group_mode: str = "",
    timeout_ms=None,
    preset: str = "",
    retries: int = 1,
    retry_delay_ms: int = 500,
) -> bool:
    """循環群組＋長驗證是否該警告（純函式，無副作用，GUI 與主循環共用同一判定）。

    看有效總預算而非單次 timeout：(retries+1)*timeout + retries*retry_delay。
    預設重試 1 次的中驗證（5s×2+0.5s≈10.5s）即達標——同組其他規則會被卡住這麼久。
    timeout_ms 為數字且 >0 時以它為準，否則回退 preset 對照（long=10s）。
    非 loop 群組一律 False。
    """
    if str(group_mode or "") != "loop":
        return False
    secs = 0.0
    try:
        if timeout_ms is not None and float(timeout_ms) > 0:
            secs = float(timeout_ms) / 1000.0
    except (TypeError, ValueError):
        secs = 0.0
    if secs <= 0:
        secs = {"short": 2.0, "medium": 5.0, "long": 10.0}.get(str(preset or "").strip(), 0.0)
    try:
        n = max(0, min(3, int(retries)))
    except (TypeError, ValueError):
        n = 1
    try:
        d = max(0, min(5000, int(retry_delay_ms)))
    except (TypeError, ValueError):
        d = 500
    return secs * (n + 1) + (d / 1000.0) * n >= _VERIFY_LOOP_WARN_SEC


class MainLoop:
    def __init__(
        self,
        rules_path: str,
        window_title: str,
        interval_ms: int = 500,
        max_cps: int = 5,
        verbose: bool = True,
        config_path: str = "",
    ):
        self._rules_path = rules_path
        self._window_title = window_title
        self._frame_chrome: tuple[int, int] | None = None
        self._frame_client_size: tuple[int, int] | None = None
        self._config_path = config_path
        self._interval = max(interval_ms / 1000.0, _MIN_INTERVAL_SEC)
        self._max_cps = max_cps
        self._verbose = verbose
        self._started_at = 0.0
        self._window_hwnd = get_window_hwnd_orig(window_title)
        self._dpi_scale = get_dpi_scaling_factor(self._window_hwnd)

        self._rules_lock = threading.RLock()
        self._window_lock = threading.RLock()
        self._foreground_only = True
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._prev_frame: Optional[np.ndarray] = None
        self._frame_diff_ratio: float = 0.0
        self._has_detect_rules: bool = False
        self._frame_ocr_cache: dict = {}
        self._ocr_cache_hits: int = 0
        self._frame_ocr_profile = {
            "calls": 0,
            "ms": 0.0,
            "pixels": 0,
            "max_pixels": 0,
            "max_rect": None,
        }
        self._frame_prewarm_ms: float = 0.0
        self._frame_count = 0  # 本輪實際處理的幀數（停止摘要用；效能 A/B 的硬指標）
        # 逐幀階段耗時累加器（每 _PERF_LOG_SEC 輸出一次，見 _flush_perf_phases）
        self._phase_sums: dict[str, float] = dict.fromkeys(
            (
                "iter",
                "cpu",
                "cpu_thr",
                "capture",
                "pre",
                "pre_cpu",
                "pre_thr",
                "pre_set",
                "pre_lock",
                "pre_minz",
                "pre_rect",
                "pre_fg",
                "mid",
                "total",
                "prewarm",
                "background",
                "groups",
            ),
            0.0,
        )
        self._phase_frames = 0
        self._phase_since = 0.0
        self._notified_conditions: set[str] = set()
        self._frame_cache_hits_before: int = 0
        # ponytail: 跨幀內容快取——ROI 裁切逐位元相同 → 直接複用上次 OCR 結果。
        # key=(x,y,w,h) value=(crop_hash, results)；有界 LRU，視窗縮放會因 rect 不同自動 miss。
        self._xframe_ocr_cache: OrderedDict = OrderedDict()
        self._xframe_ocr_cache_max = 64

        # ponytail: match_image 搜尋區跨幀快取——搜尋區像素＋模板＋參數皆同 → 比對結果必同
        # （matchTemplate deterministic），直接複用。key 詳見 _handle_match_image。
        self._tmpl_cache: OrderedDict = OrderedDict()
        self._tmpl_cache_max = 64

        self._rule_pointer: int = 0
        self._groups: list[RuleGroup] = []
        self._active_group_ids: list[str] = []
        self._group_queue_idx: int = 0
        self._rule_in_group_ptr: int = 0
        self._rule_map: dict[str, Rule] = {}
        self._group_rounds_completed: dict[str, int] = {}
        self._process_counter: int = 0
        self._match_image_warn_counter: dict[str, int] = {}
        self._detect_warn_counter: dict[str, int] = {}
        self._sum_warn_counter: dict[str, int] = {}
        # 加總浮層狀態：candidate = (rule_id, step_idx) → (total, count, 首次看到時間)；
        # active_rule = 目前浮層顯示中的規則；seen 記錄上一幀有評估加總的規則
        self._sum_candidate: dict[tuple[str, int], tuple[int, int, float]] = {}
        self._last_sum_report: dict[str, dict[int, tuple[int, int]]] = {}
        self._sum_active_rule: str | None = None
        self._sum_seen: set[str] | None = None
        # 加總閘門等待計時：(rule_id, step_idx) → (起始時間, 最後評估幀)。
        # 最後評估幀不是上一幀就重新計時，避免規則輪替後帶著過期等待直接逾時。
        self._sum_gate_wait: dict[tuple[str, int], tuple[float, int]] = {}
        self._verify_warn_counter: dict[str, int] = {}
        self._slow_loop_warned: bool = False
        # 本幀「刻意等待」時間（wait 步驟＋動作後延遲，不含驗證輪詢），由 _loop 重置、
        # _handle_wait/_run_rule 累加；過慢判定需扣除，避免長等待被誤判為偵測過慢
        self._frame_waited_ms: float = 0.0
        # 本幀驗證阻塞時間（_poll_verify 全程，含截圖/OCR/等待），由 _loop 重置、
        # _poll_verify 累加；過慢判定需扣除——驗證等待是故意的，只記錄不告警
        self._verify_blocked_ms: float = 0.0
        # 後台全黑偵測：持續全黑達門檻後以螢幕畫面交叉驗證，每黑幕期只警告一次
        self._black_since: float | None = None
        self._black_next_verify: float = 0.0
        self._black_warned: bool = False
        self._black_logged: bool = False
        self._fail_since: dict[
            str, float
        ] = {}  # key=f"{rule_id}:{step_idx}" → first-fail monotonic timestamp
        # Preflight cache 狀態：統一由 _init_preflight_state() 建立，
        # 測試 fixture（tests/conftest.py）也走同一入口，避免兩邊欄位漂移。
        self._init_preflight_state()
        self._last_active_rule_id: str | None = None
        # UX3-07：本幀實際評估到的規則與步驟（rule_id, step_idx）。
        # 與 _last_active_rule_id（最後觸發的規則）不同：等待條件的規則不會觸發，
        # 只看 pointer 會誤以為「沒在跑」。整個 tuple 單次賦值，讀取不會看到半套狀態。
        self._current_target: tuple[str, int] | None = None
        self._execution_log: deque = deque(maxlen=100)
        self._quiet_names: set[str] = set()
        self._last_exec_log: dict[str, tuple] = {}
        self._rule_completed: set[str] = set()
        self._last_completed_log: dict[str, float] = {}
        self._action_log_ts: dict[str, float] = {}
        self._last_frida_err_ts: float = 0.0
        self._FRIDA_ERR_THROTTLE_SEC: float = 30.0

        self._tracking_hwnd: Optional[int] = self._window_hwnd
        self._tool_hwnd: Optional[int] = None

        self.on_error: Optional[Callable[[str], None]] = None
        self.on_warning: Optional[Callable[[str], None]] = None
        # 後台（frida）注入失敗通知：GUI 依管理員狀態呈現診斷＋行動按鈕（30s 節流）
        self.on_bg_fail: Optional[Callable[[], None]] = None
        # 後台截圖連續全黑通知：同上，呈現由 GUI 層決定（每幕期一次）
        self.on_black_fail: Optional[Callable[[], None]] = None
        self.on_resource_warning: Optional[Callable[[str], None]] = None
        self.on_info: Optional[Callable[[str], None]] = None
        self.on_window_lost: Optional[Callable[[], None]] = None
        # 自動恢復完成通知：GUI 需同步按鈕狀態並告知使用者「已恢復」
        self.on_window_recovered: Optional[Callable[[], None]] = None
        self.on_finished: Optional[Callable[[], None]] = None
        # 數字加總結果通知（區域螢幕座標 x, y, w, h, 總和, 個數）；GUI 負責顯示浮層
        self.on_sum: Optional[Callable[[int, int, int, int, int, int], None]] = None
        # 加總浮層該淡出（前置條件失效／數字改動中）；GUI 負責淡出動畫
        self.on_sum_hide: Optional[Callable[[], None]] = None

        self._config_store = ConfigStore(config_path)

        self._perf = PerformanceMonitor(max_cps=self._max_cps)
        self._perf.on_rate_limit_exceeded = self._on_rate_limit_exceeded
        self._perf.on_cpu_warn = self._on_cpu_warn
        self._perf.on_memory_warn = self._on_memory_warn
        self._perf.start()

        # 平行預算執行緒池：供並行群組平行計算各規則的 match_image 結果。
        # ponytail: 只在此類群組真正需要時才建立，避免背景全部開一條 pool。
        self._prematch_pool: Optional[ThreadPoolExecutor] = None
        # 後台截圖 worker：PrintWindow 偶發卡 2–10 秒，不能讓主循環一起等。
        self._capture_worker = None
        self._last_capture_timeout_log = 0.0

        self._rules: list[Rule] = []
        self._logger = _ensure_main_logger()
        # Shadow Observation stats (debug only, aggregated)
        self._obs_mismatch_total: int = 0
        self._obs_checked_total: int = 0
        self._obs_last_diff_log: dict[str, float] = {}
        self._load_rules()
        init_engine()
        log_main(
            f"應用啟動 v{__version__}，目標視窗「{window_title}」，載入 {len(self._rules)} 條規則"
        )

    def _is_obs_shadow_enabled(self) -> bool:
        try:
            return bool(self._config_store.get("observation_shadow_enabled", False))
        except Exception:
            return False

    def _shadow_check_ocr(self, results: list, roi: dict, rule: Rule, step_idx: int) -> None:
        if not self._is_obs_shadow_enabled():
            return
        if not self._logger.isEnabledFor(logging.DEBUG):
            return
        try:
            self._obs_checked_total += 1
            obs = _obs_mod.ocr_to_observations(results, roi)
            cmp = _obs_mod.compare_ocr_observations(results, obs)
            if cmp.get("mismatch") is not None:
                self._obs_mismatch_total += 1
                key = f"{rule.id}:{step_idx}:{cmp.get('mismatch')}"
                now = time.monotonic()
                last = self._obs_last_diff_log.get(key, 0)
                if now - last < 5.0:
                    return
                self._obs_last_diff_log[key] = now
                self._logger.debug(
                    "obs shadow mismatch rule=%s step=%s type=ocr %s (checked=%s mism=%s)",
                    rule.name,
                    step_idx,
                    cmp,
                    self._obs_checked_total,
                    self._obs_mismatch_total,
                )
        except Exception:
            return

    def _shadow_check_template(self, results: list, roi: dict, rule: Rule, step_idx: int) -> None:
        if not self._is_obs_shadow_enabled():
            return
        if not self._logger.isEnabledFor(logging.DEBUG):
            return
        try:
            self._obs_checked_total += 1
            obs = _obs_mod.template_to_observations(results, roi)
            cmp = _obs_mod.compare_template_observations(results, obs)
            if cmp.get("mismatch") is not None:
                self._obs_mismatch_total += 1
                key = f"{rule.id}:{step_idx}:{cmp.get('mismatch')}"
                now = time.monotonic()
                last = self._obs_last_diff_log.get(key, 0)
                if now - last < 5.0:
                    return
                self._obs_last_diff_log[key] = now
                self._logger.debug(
                    "obs shadow mismatch rule=%s step=%s type=template %s (checked=%s mism=%s)",
                    rule.name,
                    step_idx,
                    cmp,
                    self._obs_checked_total,
                    self._obs_mismatch_total,
                )
        except Exception:
            return

    _ACTION_LOG_WINDOW = 1.0

    def _log(self, msg: str, dedup_key: str | None = None):
        # 滑動窗速率限制：同一 dedup_key（分類）每秒最多一筆，首筆立即印出、窗內重複丟棄，
        # 純丟棄不累計、無 pending 狀態 → 不會有「尾段爆量次數遺失」的 bug。
        if dedup_key is not None:
            now = time.monotonic()
            last = self._action_log_ts.get(dedup_key)
            if last is not None and now - last < self._ACTION_LOG_WINDOW:
                return
            self._action_log_ts[dedup_key] = now
        self._logger.info(msg)

    _DETECT_STEP_TYPES = frozenset({"detect", "compare", "match_image", "color_detect"})

    @classmethod
    def _is_detect_step(cls, step) -> bool:
        """閘門開啟的 sum 具偵測語意（matched_ns／notify 去重）；關閉時不算。"""
        if step.type in cls._DETECT_STEP_TYPES:
            return True
        params = getattr(step, "params", None)
        return step.type == "sum" and isinstance(params, dict) and bool(params.get("gate"))

    def _log_exec(
        self,
        rule_name: str,
        step_idx: int,
        step_type: str,
        result: str,
        detail: str = "",
        rule_id: str = "",
    ):
        if result in ("ok", "triggered", "completed") and rule_name in self._quiet_names:
            return
        # 去重鍵以 rule_id 優先：同名不同規則不得互相抑制日誌；
        # 未傳 rule_id 的舊呼叫維持以名稱為鍵（向下相容）。
        _key_id = rule_id or rule_name
        if result == "completed":
            now = time.monotonic()
            last = self._last_completed_log.get(rule_name, 0.0)
            if now - last < 1.0:
                return
            self._last_completed_log[rule_name] = now
            key = f"{_key_id}:{step_idx}"
            self._last_exec_log.pop(key, None)
        else:
            key = f"{_key_id}:{step_idx}"
        # 首幀抑制：循環剛啟動時每條規則都尚未命中，全部回 stop，會洗版。
        # 只在第一幀丟棄 stop 的印出與面板紀錄，但保留 dedup 狀態，讓第二幀起的
        # 相同 stop 被既有 dedup 機制正常抑制；ok/triggered/completed 仍記錄。
        if result == "stop" and getattr(self, "_frame_count", 0) == 1:
            self._last_exec_log[key] = ("stop", detail)
            return
        entry = (result, detail)
        if self._last_exec_log.get(key) == entry:
            return
        self._last_exec_log[key] = entry
        self._execution_log.append(
            {
                "ts": time.strftime("%H:%M:%S") + f".{int((time.time() % 1) * 1000):03d}",
                "rule_name": rule_name,
                # 定位識別（唯執行期日誌，不進任務 JSON）：
                # rule_id 區分同名規則；task 為任務檔名 stem（跨任務定位用）；
                # step 僅靠 step_idx 位置識別（Step 無 id），改名/刪步驟後以範圍檢查兜底。
                "rule_id": rule_id,
                "task": Path(self._rules_path).stem if self._rules_path else "",
                "step_idx": step_idx,
                "step_type": step_type,
                "result": result,
                "detail": detail,
            }
        )
        self._logger.info(
            "[exec] rule=%s step=%s type=%s result=%s detail=%s",
            rule_name,
            step_idx,
            step_type,
            result,
            detail,
        )

    def clear_execution_log(self) -> None:
        with self._rules_lock:
            self._execution_log.clear()
            self._last_exec_log.clear()
            self._last_completed_log.clear()

    def get_execution_log(self) -> list[dict]:
        with self._rules_lock:
            return list(self._execution_log)

    def _load_rules(self):
        error_msg = ""
        with self._rules_lock:
            # 重置 Preflight cache：規則檔重載後舊的 fingerprint 一律失效。
            # 走 _init_preflight_state() 也能讓未經 __init__ 建立的實例（例如
            # sim_task.py / devtools 工具）安全呼叫本方法。
            self._init_preflight_state()
            # reload 邊界同時重設「執行日誌去重」：讓 save/reload 後
            # 同一問題可再記錄一列（且 completed 的 1 秒節流一併重置）。
            # execution_log deque（歷史紀錄）刻意保留不清。
            self._last_exec_log.clear()
            self._last_completed_log.clear()
            # reload 邊界同時重設「通知去重鎖存」：規則重載後是新的觀察期，
            # 舊的「已通知」記錄不得抑制重載後的首次命中——舊記錄可能屬於
            # 已被移除、或即將以相同 id 重新加入的規則。
            self._notified_conditions.clear()
            try:
                rules = load_rules(self._rules_path)
                groups = load_groups(self._rules_path)
            except RuleFileError as e:
                error_msg = f"規則檔案載入失敗，保留目前規則：{e}"
            else:
                self._rules = rules
                self._rule_map = {r.id: r for r in self._rules}
                self._quiet_names = {r.name for r in self._rules if r.quiet}
                self._groups = groups
                self._rule_pointer = 0
                self._group_rounds_completed.clear()
                self._match_image_warn_counter.clear()
                self._detect_warn_counter.clear()
                self._sum_warn_counter.clear()
                self._sum_candidate.clear()
                self._last_sum_report.clear()
                self._sum_active_rule = None
                self._sum_seen = None
                self._sum_gate_wait.clear()
                self._xframe_ocr_cache.clear()
                self._tmpl_cache.clear()
                self._fail_since.clear()
                self._last_active_rule_id = None
                # UX3-07-F1：規則集被替換後，舊的執行目標可能指向已不存在的規則，
                # 或指向步驟數已改變的規則（會顯示不可能的 step_idx，例如「步驟 5/2」）。
                # 清除後由下一幀的 _run_rule 重新設定。純顯示狀態，不影響排程與輸入。
                # 只在「規則真的被替換」時清除：載入失敗路徑保留原規則，舊目標仍有效。
                self._current_target = None
                self._update_has_detect()
        if error_msg:
            log_main(error_msg)
            if self.on_warning:
                try:
                    self.on_warning(error_msg)
                except Exception:
                    logging.exception("規則載入失敗通知回呼錯誤")

    def _current_group(self) -> RuleGroup | None:
        if not self._active_group_ids or self._group_queue_idx >= len(self._active_group_ids):
            return None
        # ponytail: skip over loop+parallel groups — they run in the preamble
        idx = self._group_queue_idx
        while idx < len(self._active_group_ids):
            gid = self._active_group_ids[idx]
            g = next((g for g in self._groups if g.id == gid), None)
            if g is not None and not (g.mode == "loop" and g.order == "parallel"):
                return g
            idx += 1
        return None

    def _send_click(self, x: int, y: int, button: str, hold_ms: int = 0) -> bool:
        mode = self._config_store.get("interaction_mode")
        if mode == "frida" and self._window_hwnd:
            _bg_input.set_method(mode)
            import ctypes

            user32 = ctypes.windll.user32
            pt = wintypes.POINT(x, y)
            user32.ScreenToClient(self._window_hwnd, ctypes.byref(pt))
            return _bg_input.click(self._window_hwnd, pt.x, pt.y, button, hold_ms, self._stop_event)
        return _input_mod.send_click(x, y, button, hold_ms, self._stop_event)

    def _send_key(self, key: str) -> bool:
        mode = self._config_store.get("interaction_mode")
        if mode == "frida" and self._window_hwnd:
            _bg_input.set_method(mode)
            return _bg_input.send_key(self._window_hwnd, key, self._stop_event)
        return _input_mod.send_key(key, self._stop_event)

    def _send_type_text(self, text: str) -> bool:
        mode = self._config_store.get("interaction_mode")
        if mode == "frida" and self._window_hwnd:
            _bg_input.set_method(mode)
            return _bg_input.send_text(self._window_hwnd, text, self._stop_event)
        return _input_mod.send_text(text, self._stop_event)

    def _send_scroll(self, direction: str) -> bool:
        mode = self._config_store.get("interaction_mode")
        if mode == "frida" and self._window_hwnd:
            _bg_input.set_method(mode)
            # 後台 scroll(): 正值 = 上/右，負值 = 下/左（見 bg_input.scroll docstring）
            horizontal = direction in ("WheelLeft", "WheelRight")
            if horizontal:
                amount = 1 if direction == "WheelRight" else -1
            else:
                amount = -1 if direction == "WheelDown" else 1
            return _bg_input.scroll(self._window_hwnd, 0, 0, amount, horizontal, self._stop_event)
        return _input_mod.send_scroll(1, direction, self._stop_event)

    def _activate_window(self) -> bool:
        """Activate window using the appropriate method based on interaction mode."""
        mode = self._config_store.get("interaction_mode")
        # 已在前景就免再激活：pynput 模式下這個檢查原本只在前景之外的模式生效，
        # 導致每次動作都白呼叫 activate_window（列舉視窗＋搶焦點）。
        if self._window_hwnd and is_window_foreground(self._window_hwnd):
            return True
        if mode and mode != "pynput":
            return _screenshot.activate_window_bg(self._window_title)
        return _screenshot.activate_window(self._window_title)

    def _focus_guard(self):
        """hybrid 模式動作區間：存/還原使用者前景＋滑鼠；其他模式 no-op。"""
        mode = self._config_store.get("interaction_mode")
        if mode == "hybrid":
            return _hybrid.focus_guard(
                self._window_title, _screenshot.activate_window, self._window_hwnd
            )
        return contextlib.nullcontext(True)

    def _report_bg_failure(self) -> None:
        """後台（frida）輸入失敗的統一回報：寫 log ＋ 30s 節流後通知 GUI。

        呈現（診斷對話框／前景切換建議）由 GUI 層決定，core 只負責偵測與節流。

        節流只作用於 GUI 通知（on_bg_fail）：每一次後台輸入失敗都要寫 log，
        否則 30 秒內的後續失敗在診斷紀錄中會完全消失（使用者只看到第一次）。
        """
        err = _bg_input.last_error()
        if not err:
            return
        now = time.monotonic()
        self._log(f"後台輸入失敗：{err}")
        if now - self._last_frida_err_ts <= self._FRIDA_ERR_THROTTLE_SEC:
            return
        self._last_frida_err_ts = now
        if self.on_bg_fail:
            self.on_bg_fail()

    def _to_screen_coords(self, rect: dict, x: int, y: int) -> tuple[int, int]:
        return (int(round(rect["x"] + x)), int(round(rect["y"] + y)))

    def _client_center_offset(self, rect: dict) -> tuple[int, int] | None:
        """Return the client-area center relative to the outer window's top-left."""
        if not self._window_hwnd:
            return None
        try:
            import ctypes

            user32 = ctypes.windll.user32
            client = wintypes.RECT()
            if not user32.GetClientRect(self._window_hwnd, ctypes.byref(client)):
                return None
            origin = wintypes.POINT(0, 0)
            if not user32.ClientToScreen(self._window_hwnd, ctypes.byref(origin)):
                return None
            return _client_center_offset(
                rect,
                (origin.x, origin.y),
                (client.right - client.left, client.bottom - client.top),
            )
        except Exception:
            return None

    def _can_perform_action(self) -> bool:
        mode = self._config_store.get("interaction_mode")
        if (
            mode == "hybrid"
            and self._window_hwnd
            and is_window_foreground(self._window_hwnd)
            and not is_window_minimized(self._window_hwnd)
        ):
            delay = self._perf.click_interval_delay()
            if delay > 0:
                t0 = time.monotonic()
                interrupted = self._stop_event.wait(delay)
                self._frame_waited_ms += (time.monotonic() - t0) * 1000.0
                if interrupted:
                    return False
        return self._perf.check_rate_limit()

    def _stop_gate(self) -> StepResult | None:
        """Handler 入口的停止閘：全域停止已送出時不得開始新的輸入。

        回傳 None 代表可以繼續執行；回傳 StepResult("stop") 代表已中止。
        已送出的 DOWN 不受此閘影響——必要的 UP / Release 一律照常送出。
        """
        if not self._stop_event.is_set():
            return None
        return StepResult("stop", detail=T("exec_log.detail.interrupted"))

    def _update_has_detect(self):
        self._has_detect_rules = any(
            r.enabled and any(self._is_detect_step(s) for s in r.steps) for r in self._rules
        )

    def _should_process_static_frame(self) -> bool:
        return self._has_detect_rules

    def _reset_black_state(self) -> None:
        self._black_since = None
        self._black_next_verify = 0.0
        self._black_warned = False
        self._black_logged = False

    def _check_black_frame(self, img: np.ndarray, is_bg: bool) -> bool:
        """後台 PrintWindow 權限失敗會回全黑圖（真實畫面再暗也有非零像素）。

        回傳 True = 本幀視同截圖失敗，呼叫端應跳過規則處理（全黑不可能有可偵測內容，
        省下每幀白跑的 OCR）。持續全黑 _BLACK_VERIFY_SEC 秒後，以螢幕上同視窗的
        可見畫面交叉驗證：螢幕有畫面才警告（真不支援後台截圖），螢幕也黑則視為
        遊戲黑幕過場，不警告並稍後重試。黑幕期內只警告一次，出現正常幀即歸零。
        """
        if not is_bg or not is_black_capture(img):
            self._reset_black_state()
            return False
        now = time.monotonic()
        if self._black_since is None:
            self._black_since = now
            self._black_next_verify = now + _BLACK_VERIFY_SEC
            return True
        if self._black_warned or now < self._black_next_verify:
            return True
        self._black_next_verify = now + _BLACK_VERIFY_SEC
        verified = _capture_pipeline.screen_has_content(self._window_title, self._window_hwnd)
        if verified is True:
            self._black_warned = True
            black_sec = now - self._black_since
            self._log(f"後台截圖全黑（{black_sec:.0f} 秒）但螢幕畫面正常，判定不支援後台截圖")
            if self.on_black_fail:
                # 呈現（診斷＋行動對話框／降級狀態列）由 GUI 層決定
                self.on_black_fail()
        elif not self._black_logged:
            self._black_logged = True
            self._logger.info(
                "後台截圖全黑但螢幕交叉驗證未通過（%s），視為黑幕過場或無法判定",
                "無可見畫面" if verified is False else "無法判定",
            )
        return True

    def _ocr_region(self, img: np.ndarray, roi: dict | None) -> list:
        is_full = roi is None or all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        if is_full:
            cache_key = ("__full__",)
            cached = self._frame_ocr_cache.get(cache_key)
            if cached is not None:
                self._ocr_cache_hits += 1
                return cached
            # 跨幀快取：靜止畫面（逐位元相同）免重跑全窗 det+rec
            ch = _crop_hash(img)
            entry = self._xframe_ocr_cache.get(cache_key)
            if entry is not None and entry[0] == ch:
                self._ocr_cache_hits += 1
                self._frame_ocr_cache[cache_key] = entry[1]
                return entry[1]
            results = self._profiled_recognize(img, (0, 0, img.shape[1], img.shape[0]))
            self._frame_ocr_cache[cache_key] = results
            self._xframe_ocr_cache[cache_key] = (ch, results)
            self._xframe_ocr_cache.move_to_end(cache_key)
            while len(self._xframe_ocr_cache) > self._xframe_ocr_cache_max:
                self._xframe_ocr_cache.popitem(last=False)
            return results

        h, w = img.shape[:2]
        x1 = max(0, int(roi["x"]))
        y1 = max(0, int(roi["y"]))
        x2 = min(w, int(roi["x"]) + int(roi["w"]))
        y2 = min(h, int(roi["y"]) + int(roi["h"]))
        if x2 <= x1 or y2 <= y1:
            return []
        rect = (x1, y1, x2 - x1, y2 - y1)

        cached = self._frame_ocr_cache.get(rect)
        if cached is not None:
            self._ocr_cache_hits += 1
            return cached

        # 1) Superset reuse: if an already-OCR'd rect fully contains this one,
        #    reuse its results filtered to this rect (no extra OCR call).
        for key, res in list(self._frame_ocr_cache.items()):
            if not isinstance(key, tuple) or len(key) != 4:
                continue
            cx1, cy1, cw, ch = key
            if cx1 <= x1 and cy1 <= y1 and cx1 + cw >= x2 and cy1 + ch >= y2:
                self._ocr_cache_hits += 1
                return [
                    r
                    for r in res
                    if not (r.x + r.w <= x1 or r.y + r.h <= y1 or r.x >= x2 or r.y >= y2)
                ]

        # 2) Overlapping cached rect: expand to the union and OCR the union once,
        #    then filter to this rect. Overlapping small ROIs → one OCR call.
        for key in list(self._frame_ocr_cache.keys()):
            if not isinstance(key, tuple) or len(key) != 4:
                continue
            cx1, cy1, cw, ch = key
            if cx1 < x2 and cy1 < y2 and cx1 + cw > x1 and cy1 + ch > y1:
                ux, uy = min(cx1, x1), min(cy1, y1)
                ux2, uy2 = max(cx1 + cw, x2), max(cy1 + ch, y2)
                urect = (ux, uy, ux2 - ux, uy2 - uy)
                if urect == rect:
                    continue
                results = self._ocr_crop(img, ux, uy, ux2, uy2)
                return [
                    r
                    for r in results
                    if not (r.x + r.w <= x1 or r.y + r.h <= y1 or r.x >= x2 or r.y >= y2)
                ]

        return self._ocr_crop(img, x1, y1, x2, y2)

    def _ocr_crop(self, img: np.ndarray, x1: int, y1: int, x2: int, y2: int) -> list:
        """對像素區域做 OCR，帶跨幀內容快取（方案 A）。

        裁切逐位元相同 → 引擎 deterministic → 直接複用上次結果，逐位元等價。
        key 含 rect，視窗縮放會因像素座標不同而自動 miss，不會誤用舊結果。
        """
        rect = (x1, y1, x2 - x1, y2 - y1)
        cached = self._frame_ocr_cache.get(rect)
        if cached is not None:
            self._ocr_cache_hits += 1
            return cached
        crop = img[y1:y2, x1:x2]
        ch = _crop_hash(crop)
        entry = self._xframe_ocr_cache.get(rect)
        if entry is not None and entry[0] == ch:
            self._ocr_cache_hits += 1
            self._frame_ocr_cache[rect] = entry[1]
            return entry[1]
        results = self._profiled_recognize(crop, rect)
        for r in results:
            r.x += x1
            r.y += y1
            r.center_x = r.x + r.w // 2
            r.center_y = r.y + r.h // 2
        self._frame_ocr_cache[rect] = results
        self._xframe_ocr_cache[rect] = (ch, results)
        self._xframe_ocr_cache.move_to_end(rect)
        while len(self._xframe_ocr_cache) > self._xframe_ocr_cache_max:
            self._xframe_ocr_cache.popitem(last=False)
        return results

    def _profiled_recognize(self, crop: np.ndarray, rect: tuple[int, int, int, int]) -> list:
        started = time.monotonic()
        try:
            return recognize(crop, preprocess=False, max_side_len=0, min_confidence=0.25)
        finally:
            profile = getattr(self, "_frame_ocr_profile", None)
            if profile is not None:
                elapsed_ms = (time.monotonic() - started) * 1000
                pixels = int(crop.shape[0]) * int(crop.shape[1])
                profile["calls"] += 1
                profile["ms"] += elapsed_ms
                profile["pixels"] += pixels
                if pixels > profile["max_pixels"]:
                    profile["max_pixels"] = pixels
                    profile["max_rect"] = rect

    def _chrome(self) -> tuple[int, int]:
        """每幀只查一次客戶區 offset（列舉視窗約 1ms，逐規則查會吃掉 2 成幀耗時）。"""
        if self._frame_chrome is None:
            self._frame_chrome = get_window_client_offset(self._window_title) or (0, 0)
        return self._frame_chrome

    def _client_size(self, rect: dict) -> tuple[int, int]:
        """客戶區尺寸：優先問作業系統，避免把左上 offset 當成雙邊框總寬。"""
        size = getattr(self, "_frame_client_size", None)
        hwnd = getattr(self, "_window_hwnd", None)
        if size is None and hwnd:
            size = get_client_size_hwnd(hwnd)
            self._frame_client_size = size
        if size is None and getattr(self, "_window_title", ""):
            size = get_window_client_size(self._window_title)
            self._frame_client_size = size
        if size:
            return size
        cx, cy = self._chrome() or (0, 0)
        return max(1, rect["w"] - 2 * cx), max(1, rect["h"] - 2 * cy)

    def _resolve_roi(self, roi: dict, rect: dict, chrome: tuple | None = None) -> dict:
        x, y, w, h = roi.get("x", 0), roi.get("y", 0), roi.get("w", 0), roi.get("h", 0)
        if x == 0 and y == 0 and w == 0 and h == 0:
            return roi
        W, H = rect["w"], rect["h"]
        if W <= 0 or H <= 0:
            return roi
        if x <= 1.0 and y <= 1.0 and w <= 1.0 and h <= 1.0:
            if roi.get("roi_coord") == "client":
                # ponytail: chrome 可由呼叫端預算後傳入，避免平行預算時 N 次重複 Win32 呼叫
                if chrome is None:
                    chrome = self._chrome() or (0, 0)
                cx, cy = chrome
                client_w, client_h = self._client_size(rect)
                if client_w > 0 and client_h > 0:
                    result = {
                        "x": int(round(x * client_w)) + cx,
                        "y": int(round(y * client_h)) + cy,
                        "w": int(round(w * client_w)),
                        "h": int(round(h * client_h)),
                    }
                    return result
            return {
                "x": int(round(x * W)),
                "y": int(round(y * H)),
                "w": int(round(w * W)),
                "h": int(round(h * H)),
            }
        return roi

    def _resolve_point(
        self, px: float, py: float, rect: dict, roi_coord: str | None = None
    ) -> tuple[int, int]:
        W, H = rect["w"], rect["h"]
        if W <= 0 or H <= 0:
            return int(px), int(py)
        # 兩值皆 ≤1.0 視為比例座標（刻意設計，見 docs/dev/ARCHITECTURE.md）；
        # 限制：舊任務的絕對像素 (0/1, 0/1) 無法與比例區分，會落在視窗角落。
        if px <= 1.0 and py <= 1.0:
            if roi_coord == "client":
                chrome = self._chrome() or (0, 0)
                cx, cy = chrome
                client_w, client_h = self._client_size(rect)
                if client_w > 0 and client_h > 0:
                    return int(round(px * client_w)) + cx, int(round(py * client_h)) + cy
            return int(round(px * W)), int(round(py * H))
        return int(px), int(py)

    # ── Step handlers ──

    def _handle_detect(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        text = params.get("text", "")
        if not text.strip():
            return StepResult("stop", detail=T("exec_log.detail.detect_empty"))

        roi = self._resolve_roi(params.get("roi", {}), ctx.rect)
        roi_is_empty = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        if roi_is_empty and ctx.img.shape[1] > 800:
            last = self._detect_warn_counter.get(rule.id, 0)
            self._detect_warn_counter[rule.id] = last + 1
            if last % 30 == 0:
                self._log("⚠ 偵測文字未設定搜尋區域，大尺寸畫面會嚴重影響效能，建議框選搜尋區域")
                if self.on_warning:
                    self.on_warning(
                        "偵測文字未設定搜尋區域，效能會嚴重下降，建議在步驟中框選搜尋區域"
                    )
        t_ocr = time.monotonic()
        hits_before = self._ocr_cache_hits
        results = self._ocr_region(ctx.img, roi)
        ctx.ocr_cache_hit = self._ocr_cache_hits > hits_before
        if roi_is_empty and ctx.img.shape[1] > 800:
            ctx.ocr_elapsed_ms = (time.monotonic() - t_ocr) * 1000
        # Shadow: pure translation check (zero impact on StepResult)
        self._shadow_check_ocr(results, roi, rule, ctx.step_idx)
        if not results:
            return self._handle_on_fail(params, ctx, rule)

        matches = find_text(
            results, text, params.get("match_mode", "fuzzy"), params.get("fuzzy_threshold", 0.8)
        )
        if not matches:
            return self._handle_on_fail(params, ctx, rule)

        self._fail_since.pop(f"{rule.id}:{ctx.step_idx}", None)
        ctx.matched_text = matches[0]
        return StepResult("continue")

    def _handle_match_image(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        template_data = params.get("template_data", "")
        template_path = params.get("template", "")
        if not template_data.strip() and not template_path.strip():
            return StepResult("stop", detail=T("exec_log.detail.template_empty"))

        capture_size = get_effective_capture_size(params, self._rules_path)
        current_size = list(self._client_size(ctx.rect))
        roi = self._resolve_roi(params.get("roi", {}), ctx.rect)
        roi_is_empty = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        if roi_is_empty and ctx.img.shape[1] > 800:
            warn_key = rule.id
            last = self._match_image_warn_counter.get(warn_key, 0)
            self._match_image_warn_counter[warn_key] = last + 1
            if last % 30 == 0:
                self._log(
                    "⚠ match_image 未設定搜尋區域，大尺寸畫面會嚴重影響效能，建議框選搜尋區域"
                )
                if self.on_warning:
                    self.on_warning(
                        "圖示辨識未設定搜尋區域，效能會嚴重下降，建議在步驟中框選搜尋區域"
                    )
        threshold = params.get("threshold", 0.8)
        match_color = params.get("match_color", False)
        color_tolerance = params.get("color_tolerance", 100)
        color_mask = params.get("color_mask")
        # 若並行群組已為本 step（index 0）平行預算好 match_template，直接消費，
        # 省去重複的找圖計算；步進>0或無預算時一律照舊即時計算。
        # prematch 只對應第 0 步（並行群組預算的結果），非第 0 步或已消費後一律
        # 即時計算，避免後續 match_image 步驟誤用第 0 步的 ROI/範本比對結果。
        if ctx.step_idx == 0 and ctx.prematch and 0 in ctx.prematch:
            results, best_below = ctx.prematch[0]
            ctx.prematch = None
        else:
            # 跨幀快取：搜尋區像素＋模板＋比對參數皆同 → 結果必同（matchTemplate deterministic）
            h_img, w_img = ctx.img.shape[:2]
            if any(roi.get(k, 0) != 0 for k in ("w", "h")):
                rx1, ry1 = max(0, int(roi["x"])), max(0, int(roi["y"]))
                rx2 = min(w_img, int(roi["x"]) + int(roi["w"]))
                ry2 = min(h_img, int(roi["y"]) + int(roi["h"]))
                region = ctx.img[ry1:ry2, rx1:rx2] if rx2 > rx1 and ry2 > ry1 else ctx.img
            else:
                region = ctx.img
            cache_key = (
                "mi",
                _crop_hash(region),
                template_data or template_path,
                threshold,
                match_color,
                color_tolerance,
                _color_mask_key(color_mask),
                tuple(capture_size) if capture_size else None,
                tuple(current_size),
            )
            cached = self._tmpl_cache.get(cache_key)
            if cached is not None:
                self._tmpl_cache.move_to_end(cache_key)
                self._ocr_cache_hits += 1
                results, best_below = cached
            else:
                results = match_template(
                    ctx.img,
                    template_path,
                    roi,
                    threshold,
                    template_data=template_data or None,
                    capture_size=capture_size,
                    current_size=current_size,
                    match_color=match_color,
                    color_tolerance=color_tolerance,
                    color_mask=color_mask,
                    return_best=True,
                )
                best_below = -1.0
                if isinstance(results, tuple):
                    results, best_below = results
                self._tmpl_cache[cache_key] = (results, best_below)
                self._tmpl_cache.move_to_end(cache_key)
                while len(self._tmpl_cache) > self._tmpl_cache_max:
                    self._tmpl_cache.popitem(last=False)
        if not results:
            ctx.best_confidence = best_below
            return self._handle_on_fail(params, ctx, rule)

        # Shadow: compare template results (pure translation)
        self._shadow_check_template(results, roi, rule, ctx.step_idx)
        self._fail_since.pop(f"{rule.id}:{ctx.step_idx}", None)
        ctx.matched_text = results[0]
        return StepResult("continue")

    def _handle_color_detect(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        rgb = _parse_hex_color(params.get("color", ""))
        if rgb is None:
            return StepResult("stop", detail=T("exec_log.detail.color_invalid"))
        try:
            tolerance = max(0, min(255, int(params.get("tolerance", 40))))
        except (TypeError, ValueError):
            tolerance = 40
        try:
            min_percent = max(0.0, min(100.0, float(params.get("min_percent", 50))))
        except (TypeError, ValueError):
            min_percent = 50.0
        # expect="absent"：反向條件——顏色不足/不符才算通過（用來做「低體力提醒」這類 if-not）
        is_absent = params.get("expect", "present") == "absent"

        if params.get("mode", "region") == "point":
            # 單點辨識：只檢查一個像素（比例座標），顏色差 ≤ 容差即通過
            point = params.get("point") if isinstance(params.get("point"), dict) else {}
            try:
                px_f = float(point.get("x", -1.0))
                py_f = float(point.get("y", -1.0))
            except (TypeError, ValueError):
                return StepResult("stop", detail=T("exec_log.detail.color_point_invalid"))
            if px_f == 0 and py_f == 0:
                # (0,0) 是「尚未選點」哨兵值，不是合法座標
                return StepResult("stop", detail=T("exec_log.detail.color_point_invalid"))
            px, py = self._resolve_point(px_f, py_f, ctx.rect, point.get("roi_coord"))
            h_img, w_img = ctx.img.shape[:2]
            if not (0 <= px < w_img and 0 <= py < h_img):
                return StepResult("stop", detail=T("exec_log.detail.color_point_invalid"))
            b, g, r = (int(v) for v in ctx.img[py, px])
            matched = all(abs(a - t) <= tolerance for a, t in zip((r, g, b), rgb))
            if (not matched) if is_absent else matched:
                self._fail_since.pop(f"{rule.id}:{ctx.step_idx}", None)
                return StepResult("continue")
            result = self._handle_on_fail(params, ctx, rule)
            actual = "#{:02X}{:02X}{:02X}".format(r, g, b)
            target = "#{:02X}{:02X}{:02X}".format(*rgb)
            # 實測顏色比籠統的「失敗停止」更有診斷價值，一律覆寫
            detail_key = (
                "exec_log.detail.color_point_still_match"
                if is_absent
                else "exec_log.detail.color_point_miss"
            )
            result.detail = T(detail_key, actual=actual, target=target)
            return result

        roi = self._resolve_roi(params.get("roi", {}), ctx.rect)
        h_img, w_img = ctx.img.shape[:2]
        if any(roi.get(k, 0) != 0 for k in ("w", "h")):
            rx1, ry1 = max(0, int(roi["x"])), max(0, int(roi["y"]))
            rx2 = min(w_img, int(roi["x"]) + int(roi["w"]))
            ry2 = min(h_img, int(roi["y"]) + int(roi["h"]))
            region = ctx.img[ry1:ry2, rx1:rx2] if rx2 > rx1 and ry2 > ry1 else ctx.img
        else:
            region = ctx.img
        fraction = _color_match_fraction(region, rgb, tolerance)
        matched = fraction * 100 >= min_percent
        if (not matched) if is_absent else matched:
            self._fail_since.pop(f"{rule.id}:{ctx.step_idx}", None)
            return StepResult("continue")
        result = self._handle_on_fail(params, ctx, rule)
        # 實測百分比比籠統的「失敗停止」更有診斷價值，一律覆寫
        detail_key = (
            "exec_log.detail.color_region_still"
            if is_absent
            else "exec_log.detail.color_region_miss"
        )
        result.detail = T(
            detail_key,
            pct=int(round(fraction * 100)),
            need=("%g" % min_percent),
        )
        return result

    def _handle_compare(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        roi = self._resolve_roi(params.get("roi", {}), ctx.rect)
        roi_is_empty = all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
        if roi_is_empty and ctx.img.shape[1] > 800:
            last = self._detect_warn_counter.get(rule.id, 0)
            self._detect_warn_counter[rule.id] = last + 1
            if last % 30 == 0:
                self._log("⚠ 比較數值未設定搜尋區域，大尺寸畫面會嚴重影響效能，建議框選搜尋區域")
                if self.on_warning:
                    self.on_warning(
                        "比較數值未設定搜尋區域，效能會嚴重下降，建議在步驟中框選搜尋區域"
                    )
        t_ocr = time.monotonic()
        hits_before = self._ocr_cache_hits
        results = self._ocr_region(ctx.img, roi)
        ctx.ocr_cache_hit = self._ocr_cache_hits > hits_before
        if roi_is_empty and ctx.img.shape[1] > 800:
            ctx.ocr_elapsed_ms = (time.monotonic() - t_ocr) * 1000
        self._shadow_check_ocr(results, roi, rule, ctx.step_idx)
        combined = " ".join(r.text for r in results)
        pattern = params.get("pattern", r"-?\d+\.?\d*")
        m = re.search(pattern, combined)
        if not m:
            return self._handle_on_fail(params, ctx, rule)
        try:
            num = float(m.group())
        except (ValueError, TypeError):
            return self._handle_on_fail(params, ctx, rule)
        op = params.get("operator", ">=")
        val = params.get("value", 0.0)
        if not _is_finite_number(val):
            # 比較數值本身無效（None / NaN / ±Infinity）：無法比較。
            # 走既有 on_fail 流程（預設 stop → 本規則結束，後續步驟不執行），
            # 不可把 None 當 0.0 —— 0.0 在 ">=" / ">" / "!=" 之下會讓條件恆成立。
            self._log(f"規則「{rule.name}」步驟{ctx.step_idx} 比較數值無效（{val!r}），無法比較")
            res = self._handle_on_fail(params, ctx, rule)
            if res.action == "stop":
                # 讓日誌能區分「比較條件不成立」與「比較數值本身無效」
                res.detail = T("exec_log.detail.value_invalid")
            return res
        ops = {
            ">": lambda a, b: a > b,
            "<": lambda a, b: a < b,
            ">=": lambda a, b: a >= b,
            "<=": lambda a, b: a <= b,
            "==": lambda a, b: a == b,
            "!=": lambda a, b: a != b,
        }
        if op not in ops:
            return self._handle_on_fail(params, ctx, rule)
        if not ops[op](num, val):
            return self._handle_on_fail(params, ctx, rule)
        self._fail_since.pop(f"{rule.id}:{ctx.step_idx}", None)
        ctx.matched_text = results[0]
        ctx.matched_box = {
            "x": roi.get("x", 0),
            "y": roi.get("y", 0),
            "w": roi.get("w", 0),
            "h": roi.get("h", 0),
            "number": num,
            "text": combined[:64],
        }
        return StepResult("continue")

    @staticmethod
    def _sum_gate_params(params: dict) -> dict | None:
        """閘門關閉時回 None；開啟時回正規化後的判定參數。

        閘門必須用顯式 `gate` 旗標判定，不可用 operator/value 是否存在推斷：
        value 預設 0 會讓 `>=0` 恆真，分不出「真的要 0」與「只是預設值」。
        """
        if not params.get("gate"):
            return None
        try:
            timeout = float(params.get("gate_timeout_sec", 5.0))
        except (TypeError, ValueError):
            timeout = 5.0
        return {
            "operator": str(params.get("operator", ">=")),
            "value": params.get("value"),
            "timeout": max(0.0, timeout),
        }

    def _sum_gate_waiting(self, rule: Rule, ctx: StepContext, timeout: float) -> bool:
        """回傳 True＝還在等待；False＝已超過等待上限。

        等待只會擋住本幀後續步驟，不清候選值、不觸發 on_fail。最後評估幀不是
        上一幀就重新計時：規則被輪替出去再回來時，不該帶著過期等待直接逾時。
        """
        key = (rule.id, ctx.step_idx)
        now = time.monotonic()
        state = self._sum_gate_wait.get(key)
        if state is None or state[1] < self._frame_count - 1:
            self._sum_gate_wait[key] = (now, self._frame_count)
            return True
        self._sum_gate_wait[key] = (state[0], self._frame_count)
        return now - state[0] < timeout

    def _sum_gate_timeout(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        """等不到可判定的數字：逾時後才依 on_fail 處理（等待中不走這條）。"""
        self._sum_gate_wait.pop((rule.id, ctx.step_idx), None)
        self._log(f"規則「{rule.name}」步驟{ctx.step_idx} 加總閘門逾時：等不到可判定的數字")
        res = self._handle_on_fail(params, ctx, rule)
        if res.action == "stop":
            res.detail = T("exec_log.detail.sum_wait_timeout")
        return res

    def _sum_gate_check(
        self, gate: dict, total: int, params: dict, ctx: StepContext, rule: Rule
    ) -> StepResult:
        """穩定值已取得後才比對門檻；不符合走 on_fail。"""
        ops = {
            ">": lambda a, b: a > b,
            "<": lambda a, b: a < b,
            ">=": lambda a, b: a >= b,
            "<=": lambda a, b: a <= b,
            "==": lambda a, b: a == b,
            "!=": lambda a, b: a != b,
        }
        op = gate["operator"]
        value = gate["value"]
        if op not in ops or not _is_finite_number(value):
            # 門檻無效（null / NaN / ±Infinity / 未知運算子）：不可當 0，直接安全失敗
            self._log(
                f"規則「{rule.name}」步驟{ctx.step_idx} 加總閘門設定無效（{op} {value!r}），無法判定"
            )
            res = self._handle_on_fail(params, ctx, rule)
            if res.action == "stop":
                res.detail = T("exec_log.detail.value_invalid")
            return res
        if ops[op](float(total), float(value)):
            return StepResult("continue")
        self._log(f"規則「{rule.name}」步驟{ctx.step_idx} 加總不符合條件：{total} {op} {value:g}")
        res = self._handle_on_fail(params, ctx, rule)
        if res.action == "stop":
            res.detail = T("exec_log.detail.sum_gate_not_met")
        return res

    def _handle_sum(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        ctx.sum_total = 0
        ctx.sum_count = 0
        ctx.sum_stable = False
        ctx.sum_foreground = False
        raw_roi = params.get("roi", {})
        if all(raw_roi.get(k, 0) == 0 for k in ("x", "y", "w", "h")):
            last = self._sum_warn_counter.get(rule.id, 0)
            self._sum_warn_counter[rule.id] = last + 1
            if last % 30 == 0:
                self._log(f"⚠ 規則「{rule.name}」數字加總未設定區域，已略過")
            self._clear_sum(rule.id)
            return StepResult("continue")

        gate = self._sum_gate_params(params)
        roi = self._resolve_roi(raw_roi, ctx.rect)
        results = self._ocr_region(ctx.img, roi)
        text = " ".join(r.text for r in results)
        confidences = [round(getattr(r, "confidence", 0.0), 3) for r in results]
        total, count = sum_numbers(text)
        if count == 0:
            # 三態中的空區域／讀不出：不當 0、不立即失敗；候選值清掉但等待計時保留
            self._clear_sum(rule.id)
            if gate is None:
                return StepResult("continue")
            if self._sum_gate_waiting(rule, ctx, gate["timeout"]):
                return StepResult("wait")
            return self._sum_gate_timeout(params, ctx, rule)

        ctx.sum_total = total
        ctx.sum_count = count
        if self._sum_seen is not None:
            self._sum_seen.add(rule.id)
        self._update_sum(rule, ctx, roi, total, count, text, confidences)
        if gate is None:
            return StepResult("continue")
        if not ctx.sum_stable:
            # 未穩定 ≠ 失敗：擋住後續步驟等下一幀，不可走 on_fail
            if self._sum_gate_waiting(rule, ctx, gate["timeout"]):
                return StepResult("wait")
            return self._sum_gate_timeout(params, ctx, rule)
        self._sum_gate_wait.pop((rule.id, ctx.step_idx), None)
        return self._sum_gate_check(gate, total, params, ctx, rule)

    def _update_sum(
        self,
        rule: Rule,
        ctx: StepContext,
        roi: dict,
        total: int,
        count: int,
        text: str,
        confidences: list | None = None,
    ) -> None:
        """穩定後寫日誌；前景模式才顯示浮層。"""
        now = time.monotonic()
        key = (rule.id, ctx.step_idx)
        prev = self._sum_candidate.get(key)
        if prev is None or prev[0] != total or prev[1] != count:
            self._sum_candidate[key] = (total, count, now)
            self._hide_sum(rule.id)
            return
        if now - prev[2] < _SUM_CONFIRM_SEC:
            return
        ctx.sum_stable = True
        mode = self._config_store.get("interaction_mode")
        self._log_sum_result(rule, ctx, roi, total, count, text, mode, confidences)
        if not self._sum_overlay_enabled(rule, mode):
            self._hide_sum(rule.id)
            return
        ctx.sum_foreground = True
        if self.on_sum:
            sx, sy = self._to_screen_coords(ctx.rect, int(roi["x"]), int(roi["y"]))
            self.on_sum(sx, sy, int(roi["w"]), int(roi["h"]), total, count)
        self._sum_active_rule = rule.id

    @staticmethod
    def _sum_overlay_enabled(rule: Rule, mode: str) -> bool:
        return mode == "pynput" and not rule.background

    def _log_sum_result(
        self,
        rule: Rule,
        ctx: StepContext,
        roi: dict,
        total: int,
        count: int,
        text: str,
        mode: str,
        confidences: list | None = None,
    ) -> None:
        key = (total, count)
        per_rule = self._last_sum_report.setdefault(rule.id, {})
        if per_rule.get(ctx.step_idx) == key:
            return
        per_rule[ctx.step_idx] = key
        numbers = _number_sum.parse_numbers(text)
        numbers_text = str(numbers[:50]) + ("..." if len(numbers) > 50 else "")
        roi_text = (
            f"{int(roi.get('x', 0))},{int(roi.get('y', 0))},"
            f"{int(roi.get('w', 0))},{int(roi.get('h', 0))}"
        )
        conf_text = str(confidences) if confidences is not None else ""
        self._logger.info(
            "[sum] mode=%s rule=%s id=%s step=%s total=%d count=%d roi=(%s) conf=%s numbers=%s text=%r",
            mode,
            rule.name,
            rule.id,
            ctx.step_idx,
            total,
            count,
            roi_text,
            conf_text,
            numbers_text,
            text[:200],
        )

    def _hide_sum(self, rule_id: str) -> None:
        """淡出目前顯示中的加總；不是這條規則擁有的浮層就不動它。"""
        if self._sum_active_rule != rule_id:
            return
        self._sum_active_rule = None
        if self.on_sum_hide:
            self.on_sum_hide()

    def _clear_sum(self, rule_id: str) -> None:
        """前置條件失效：丟掉候選值與去重狀態，並淡出該規則的浮層。"""
        for key in [k for k in self._sum_candidate if k[0] == rule_id]:
            del self._sum_candidate[key]
        self._last_sum_report.pop(rule_id, None)
        self._hide_sum(rule_id)

    def _sum_frame_start(self) -> None:
        """新幀開始：上一幀沒再評估加總的規則，其浮層視為失效。"""
        prev = self._sum_seen
        if prev is not None and self._sum_active_rule and self._sum_active_rule not in prev:
            self._clear_sum(self._sum_active_rule)
        self._sum_seen = set()

    def _build_notify_text(self, message: str, rule: Rule, stopped_groups: list[str]) -> str:
        """組 on_fail notify 的通知文字。

        自訂訊息支援 {rule}/{group} 佔位符（單次代換，避免互相污染）；
        空白訊息用 i18n 預設模板，帶入實際停止的群組名稱。
        """
        names = self._group_names_text(stopped_groups)
        if message and message.strip():
            placeholders = {"{rule}": rule.name, "{group}": names}
            pattern = "|".join(re.escape(k) for k in placeholders)
            if pattern:
                message = re.sub(pattern, lambda m: placeholders[m.group(0)], message)
            return message
        if names:
            return T("notify.fail_default", rule=rule.name, group=names)
        return T("notify.fail_default_nostop", rule=rule.name)

    def _group_names_text(self, group_ids: list[str]) -> str:
        """群組 id 列表 → 名稱文字（支援 dict 或 RuleGroup 物件），多個用 i18n 分隔符。"""
        names = []
        for gid in group_ids:
            for g in self._groups:
                g_id = g.get("id", "") if isinstance(g, dict) else g.id
                if g_id == gid:
                    names.append(group_display_name(g) or gid)
                    break
            else:
                names.append(gid)
        return T("notify.group_sep").join(names)

    def _handle_on_fail(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        # 全域停止時不執行一般 on_fail（不再補送按鍵、不再跳轉、不再通知）。
        gate = self._stop_gate()
        if gate is not None:
            return gate
        raw = params.get("on_fail", "stop")

        fail_duration = raw.get("fail_duration_sec", 0) if isinstance(raw, dict) else 0
        try:
            fail_duration = float(fail_duration)
        except (TypeError, ValueError):
            fail_duration = 0.0

        if fail_duration > 0:
            key = f"{rule.id}:{ctx.step_idx}"
            now = time.monotonic()
            first_fail = self._fail_since.get(key)
            if first_fail is None:
                self._fail_since[key] = now
                self._log(
                    f"規則「{rule.name}」步驟{ctx.step_idx} 失敗，進入 {fail_duration}s 容忍期"
                )
                return StepResult("stop", detail=T("exec_log.detail.tolerance"))
            if now - first_fail < fail_duration:
                return StepResult("stop", detail=T("exec_log.detail.tolerance"))
            self._fail_since.pop(key, None)
            # fail_duration elapsed → fall through to execute the configured action

        if isinstance(raw, dict):
            action = raw.get("action", "stop")
            fail_key = str(raw.get("key", ""))
        elif isinstance(raw, str):
            action = raw
            fail_key = ""
        else:
            action = "stop"
            fail_key = ""

        if action == "key":
            if fail_key:
                # 與 _handle_key 步驟一致的保護：CPS 上限、工具本體在前景時不送出按鍵
                if not self._can_perform_action():
                    return StepResult("stop", detail=T("exec_log.detail.cps_limit"))
                if self._is_tool_foreground():
                    return StepResult("stop", detail=T("exec_log.detail.tool_foreground"))
                self._activate_window()
                self._send_key(fail_key)
                ctx.triggered = True
                ctx.on_fail_fired = True
                self._log(f"規則「{rule.name}」步驟{ctx.step_idx} 失敗 → 使用「{fail_key}」")
            return StepResult("continue")

        if action == "skip":
            try:
                skip_to = int(raw.get("skip_to", 0)) if isinstance(raw, dict) else 0
            except (TypeError, ValueError):
                skip_to = 0
            self._log(f"規則「{rule.name}」步驟{ctx.step_idx} 失敗 → 跳至步驟 {skip_to}")
            return StepResult("jump_step", step_index=skip_to)

        if action == "jump":
            rule_id = raw.get("rule_id", "") if isinstance(raw, dict) else ""
            group = self._current_group()
            if group and rule_id in group.rule_ids:
                target_name = getattr(self._rule_map.get(rule_id), "name", rule_id)
                self._log(
                    f"規則「{rule.name}」步驟{ctx.step_idx} 失敗 → 跳轉至規則「{target_name}」"
                )
                self._rule_in_group_ptr = group.rule_ids.index(rule_id)
                ctx.jumped = True
            return StepResult("stop", detail=T("exec_log.detail.jump_rule"))

        if action == "notify":
            message = raw.get("message", "") if isinstance(raw, dict) else ""
            stop_groups = raw.get("stop_groups", []) if isinstance(raw, dict) else []
            group = self._current_group()
            # 先算出實際會停止的群組，供預設通知文字使用，再移除
            stopped_groups = (
                [gid for gid in stop_groups if gid in self._active_group_ids]
                if stop_groups
                else ([group.id] if group else [])
            )
            if self.on_warning:
                self.on_warning(f"[通知] {self._build_notify_text(message, rule, stopped_groups)}")
            stopped = False
            if stop_groups:
                for gid in stopped_groups:
                    self._active_group_ids.remove(gid)
                if group and group.id not in self._active_group_ids:
                    self._rule_in_group_ptr = 0
                    ctx.group_removed = True
                    stopped = True
                self._log(
                    f"規則「{rule.name}」步驟{ctx.step_idx} 失敗 → 通知並停止群組 {stopped_groups}"
                )
            else:
                if group:
                    self._active_group_ids.remove(group.id)
                    self._rule_in_group_ptr = 0
                    ctx.group_removed = True
                    stopped = True
                    self._log(
                        f"規則「{rule.name}」步驟{ctx.step_idx} 失敗 → 通知「{message}」，停止當前群組"
                    )
            if not self._active_group_ids:
                has_bg = any(r.background and r.enabled for r in self._rules)
                if not has_bg:
                    self._stop_event.set()
                return StepResult("stop", detail=T("exec_log.detail.notify_stop"))
            if not stopped:
                ctx.triggered = True
            return StepResult("stop", detail=T("exec_log.detail.notify_stop"))

        if action == "advance":
            ctx.force_advance = True
            return StepResult("stop", detail=T("exec_log.detail.force_advance"))

        return StepResult("stop", detail=T("exec_log.detail.fail_stop"))

    def _handle_click(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        gate = self._stop_gate()
        if gate is not None:
            return gate
        target = params.get("target", "text_center")
        off = params.get("random_offset", 0)
        dx = random.randint(-off, off) if off else 0
        dy = random.randint(-off, off) if off else 0

        if target == "text_center":
            if ctx.matched_text is None:
                return StepResult("stop", detail=T("exec_log.detail.no_target"))
            cx = ctx.matched_text.center_x + dx
            cy = ctx.matched_text.center_y + dy
            matched_text = ctx.matched_text.text
        elif target == "custom":
            cx, cy = self._resolve_point(
                params.get("x", 0), params.get("y", 0), ctx.rect, params.get("roi_coord")
            )
            cx += dx
            cy += dy
            matched_text = ""
        elif target == "cursor":
            mode = self._config_store.get("interaction_mode")
            if mode == "frida" and self._window_hwnd and ctx.rect:
                center = self._client_center_offset(ctx.rect)
                if center is None:
                    cx = ctx.rect["w"] // 2
                    cy = ctx.rect["h"] // 2
                else:
                    cx, cy = center
            else:
                import ctypes

                pt = wintypes.POINT()
                ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
                cx, cy = pt.x, pt.y
            dx = dy = 0
            matched_text = ""
        else:
            return StepResult("stop", detail=T("exec_log.detail.unknown_click_target"))

        if not self._can_perform_action():
            return StepResult("stop", detail=T("exec_log.detail.cps_limit"))
        if self._is_tool_foreground():
            return StepResult("stop", detail=T("exec_log.detail.tool_foreground"))

        button = params.get("button", "left")
        if target == "cursor":
            mode = self._config_store.get("interaction_mode")
            if mode == "frida" and self._window_hwnd and ctx.rect:
                sx, sy = self._to_screen_coords(ctx.rect, cx, cy)
            else:
                sx, sy = cx, cy
        else:
            sx, sy = self._to_screen_coords(ctx.rect, cx, cy)

        with self._focus_guard() as focus_ok:
            if not focus_ok:
                return StepResult("stop", detail=T("exec_log.detail.comms_fail"))
            self._activate_window()
            gate = self._stop_gate()
            if gate is not None:
                return gate
            ok = self._send_click(sx, sy, button, params.get("hold_ms", 0))
        if ok:
            self._perf.record_click()
            ctx.triggered = True
            if not rule.quiet:
                self._log(
                    f"規則「{rule.name}」點擊 ({sx},{sy}) 匹配「{matched_text}」",
                    dedup_key=f"{rule.id}:click",
                )
        elif self._config_store.get("interaction_mode") == "frida":
            self._report_bg_failure()

        return StepResult("continue")

    def _handle_key(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        gate = self._stop_gate()
        if gate is not None:
            return gate
        key = params.get("key", "")
        if not key:
            return StepResult("stop", detail=T("exec_log.detail.key_empty"))

        if not self._can_perform_action():
            return StepResult("stop", detail=T("exec_log.detail.cps_limit"))
        if self._is_tool_foreground():
            return StepResult("stop", detail=T("exec_log.detail.tool_foreground"))

        with self._focus_guard() as focus_ok:
            if not focus_ok:
                return StepResult("stop", detail=T("exec_log.detail.comms_fail"))
            self._activate_window()
            gate = self._stop_gate()
            if gate is not None:
                return gate

            hold_ms = params.get("hold_ms", 0)
            if hold_ms > 0:
                mode = self._config_store.get("interaction_mode")
                if mode == "frida" and self._window_hwnd:
                    _bg_input.set_method(mode)
                    ok = _bg_input.send_hold_key(self._window_hwnd, key, hold_ms, self._stop_event)
                else:
                    ok = _input_mod.send_hold_key(key, hold_ms, self._stop_event)
            else:
                ok = self._send_key(key)
        if ok:
            self._perf.record_click()
            ctx.triggered = True
            if not rule.quiet:
                self._log(
                    f"規則「{rule.name}」按鍵「{key}」",
                    dedup_key=f"{rule.id}:key:{key}",
                )
        elif self._config_store.get("interaction_mode") == "frida":
            self._report_bg_failure()

        return StepResult("continue")

    def _handle_type_text(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        gate = self._stop_gate()
        if gate is not None:
            return gate
        text = params.get("text", "")
        if not isinstance(text, str) or not text:
            return StepResult("stop", detail=T("exec_log.detail.type_text_empty"))

        if not self._can_perform_action():
            return StepResult("stop", detail=T("exec_log.detail.cps_limit"))
        if self._is_tool_foreground():
            return StepResult("stop", detail=T("exec_log.detail.tool_foreground"))

        with self._focus_guard() as focus_ok:
            if not focus_ok:
                return StepResult("stop", detail=T("exec_log.detail.comms_fail"))
            self._activate_window()
            gate = self._stop_gate()
            if gate is not None:
                return gate
            ok = self._send_type_text(text)
        if ok:
            self._perf.record_click()
            ctx.triggered = True
            if not rule.quiet:
                self._log(
                    f"規則「{rule.name}」輸入文字 {text[:30]!r}",
                    dedup_key=f"{rule.id}:type_text:{text[:30]}",
                )
        elif self._config_store.get("interaction_mode") == "frida":
            self._report_bg_failure()

        return StepResult("continue")

    def _handle_drag(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        gate = self._stop_gate()
        if gate is not None:
            return gate
        target = params.get("target", "text_center")
        if target == "text_center":
            if ctx.matched_text is None:
                return StepResult("stop", detail=T("exec_log.detail.no_target"))
            sx = ctx.matched_text.center_x
            sy = ctx.matched_text.center_y
        elif target == "custom":
            sx, sy = self._resolve_point(
                params.get("x", 0), params.get("y", 0), ctx.rect, params.get("roi_coord")
            )
        else:
            return StepResult("stop", detail=T("exec_log.detail.unknown_drag_target"))

        if not self._can_perform_action():
            return StepResult("stop", detail=T("exec_log.detail.cps_limit"))
        if self._is_tool_foreground():
            return StepResult("stop", detail=T("exec_log.detail.tool_foreground"))

        button = params.get("button", "left")

        try:
            end = resolve_drag_end(
                params, (sx, sy), lambda px, py, roi: self._resolve_point(px, py, ctx.rect, roi)
            )
        except ValueError:
            return StepResult("stop", detail=T("exec_log.detail.drag_end_invalid"))

        ssx, ssy = self._to_screen_coords(ctx.rect, sx, sy)
        sex, sey = self._to_screen_coords(ctx.rect, end[0], end[1])

        with self._focus_guard() as focus_ok:
            if not focus_ok:
                return StepResult("stop", detail=T("exec_log.detail.comms_fail"))
            self._activate_window()
            gate = self._stop_gate()
            if gate is not None:
                return gate
            mode = self._config_store.get("interaction_mode")
            if mode == "frida" and self._window_hwnd:
                _bg_input.set_method(mode)
                import ctypes

                user32 = ctypes.windll.user32
                pt1 = wintypes.POINT(ssx, ssy)
                user32.ScreenToClient(self._window_hwnd, ctypes.byref(pt1))
                pt2 = wintypes.POINT(sex, sey)
                user32.ScreenToClient(self._window_hwnd, ctypes.byref(pt2))
                ok = _bg_input.drag(
                    self._window_hwnd, pt1.x, pt1.y, pt2.x, pt2.y, button, self._stop_event
                )
            else:
                ok = _input_mod.send_drag(ssx, ssy, sex, sey, button, self._stop_event)
        if not ok:
            # 與 click / key 同一套判斷原則：只有 frida 模式有後台錯誤通道，
            # 失敗時走既有回報機制（寫 log ＋節流後通知 GUI），不得吞掉原因。
            if mode == "frida":
                self._report_bg_failure()
            return StepResult("stop", detail=T("exec_log.detail.comms_fail"))
        self._perf.record_click()
        ctx.triggered = True
        if not rule.quiet:
            self._log(
                f"規則「{rule.name}」拖曳 ({ssx},{ssy})→({sex},{sey})",
                dedup_key=f"{rule.id}:drag",
            )
        return StepResult("continue")

    def _handle_scroll(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        gate = self._stop_gate()
        if gate is not None:
            return gate
        if not self._can_perform_action():
            return StepResult("stop", detail=T("exec_log.detail.cps_limit"))
        if self._is_tool_foreground():
            return StepResult("stop", detail=T("exec_log.detail.tool_foreground"))

        direction = params.get("direction", "WheelDown")
        amount = params.get("amount", 1)
        delay_ms = params.get("delay_ms", 30)

        with self._focus_guard() as focus_ok:
            if not focus_ok:
                return StepResult("stop", detail=T("exec_log.detail.comms_fail"))
            self._activate_window()
            for _ in range(amount):
                gate = self._stop_gate()
                if gate is not None:
                    return gate
                ok = self._send_scroll(direction)
                if not ok:
                    # 與 click / key 同一套判斷原則：只有 frida 模式有後台錯誤通道。
                    if self._config_store.get("interaction_mode") == "frida":
                        self._report_bg_failure()
                    return StepResult("stop", detail=T("exec_log.detail.comms_fail"))
                if delay_ms > 0:
                    if self._stop_event.wait(timeout=delay_ms / 1000.0):
                        return StepResult("stop", detail=T("exec_log.detail.interrupted"))

        self._perf.record_click()
        ctx.triggered = True
        if not rule.quiet:
            self._log(
                f"規則「{rule.name}」滾輪 {direction} x{amount}",
                dedup_key=f"{rule.id}:scroll",
            )
        return StepResult("continue")

    def _handle_wait(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        ms = params.get("ms", 500)
        if ms > 0:
            t0 = time.monotonic()
            interrupted = self._stop_event.wait(timeout=ms / 1000.0)
            elapsed = (time.monotonic() - t0) * 1000
            self._frame_waited_ms += elapsed  # 刻意等待：過慢判定時扣除
            if interrupted:
                self._log(f"規則「{rule.name}」等待中斷（stop_event），經過 {elapsed:.0f}ms")
                return StepResult("stop", detail=T("exec_log.detail.interrupted"))
        return StepResult("continue")

    def _handle_jump(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        target_id = params.get("rule_id", "")
        if not target_id:
            return StepResult("stop", detail=T("exec_log.detail.jump_empty"))
        group = self._current_group()
        if group is None or target_id not in group.rule_ids:
            self._log(f"規則「{rule.name}」jump 目標「{target_id}」不在當前群組內")
            return StepResult("stop", detail=T("exec_log.detail.jump_not_in_group"))
        self._rule_in_group_ptr = group.rule_ids.index(target_id)
        target_name = getattr(self._rule_map.get(target_id), "name", target_id)
        if not rule.quiet:
            self._log(
                f"規則「{rule.name}」跳轉至「{target_name}」",
                dedup_key=f"{rule.id}:jump",
            )
        ctx.jumped = True
        return StepResult("stop")

    def _handle_notify(self, params: dict, ctx: StepContext, rule: Rule) -> StepResult:
        msg = params.get("message", "")
        # 同一匹配畫面只通知一次；偵測步驟失敗時於 _run_rule 重新武裝（見 _notified_conditions）
        if ctx.matched_ns and rule.id in self._notified_conditions:
            return StepResult("continue")
        if msg:
            self._log(f"規則「{rule.name}」通知：{msg}")
            if self.on_warning:
                self.on_warning(msg)
            if ctx.matched_ns:
                self._notified_conditions.add(rule.id)
        return StepResult("continue")

    def _check_verify_condition(self, verify: dict, img: np.ndarray, rect: dict) -> bool:
        """Single-frame verification check, reusing existing caches."""
        vtype = verify.get("type", "")
        expect = str(verify.get("expect", "present")).strip() or "present"
        is_absent = expect == "absent"
        if vtype == "detect":
            text = str(verify.get("text", "")).strip()
            if not text:
                return False
            raw_roi = verify.get("roi", {}) if isinstance(verify.get("roi", {}), dict) else {}
            roi_is_empty = all(raw_roi.get(k, 0) == 0 for k in ("x", "y", "w", "h"))
            if roi_is_empty and img.shape[1] > 800:
                key = f"verify:{text[:16]}"
                last = self._verify_warn_counter.get(key, 0)
                self._verify_warn_counter[key] = last + 1
                if last % 30 == 0:
                    self._log(
                        "⚠ 驗證文字未設定搜尋區域，大尺寸畫面會嚴重影響效能，建議框選驗證區域"
                    )
                    if self.on_warning:
                        self.on_warning("驗證文字未設定搜尋區域，效能會嚴重下降，建議框選驗證區域")
            roi = self._resolve_roi(verify.get("roi", {}), rect)
            results = self._ocr_region(img, roi)
            # ponytail: 逗號分隔視為 OR（勝利,失敗 任一出現即成功）；支援中英文逗號、頓號
            tokens = [t.strip() for t in re.split(r"[,\uFF0C\u3001]+", text) if t.strip()]
            if not tokens:
                tokens = [text]
            match_mode = verify.get("match_mode", "fuzzy")
            fuzzy_thr = verify.get("fuzzy_threshold", 0.8)
            found_any = False
            for tok in tokens:
                matches = find_text(results, tok, match_mode, fuzzy_thr)
                if matches:
                    found_any = True
                    break
            return (not found_any) if is_absent else found_any
        if vtype == "match_image":
            template_data = str(verify.get("template_data", ""))
            template_path = str(verify.get("template", ""))
            if not template_data.strip() and not template_path.strip():
                return False
            capture_size = get_effective_capture_size(verify, self._rules_path)
            current_size = list(self._client_size(rect))
            roi = self._resolve_roi(verify.get("roi", {}), rect)
            threshold = verify.get("threshold", 0.8)
            match_color = verify.get("match_color", False)
            color_tolerance = verify.get("color_tolerance", 100)
            color_mask = verify.get("color_mask")
            # Reuse _tmpl_cache path similar to _handle_match_image
            h_img, w_img = img.shape[:2]
            if any(roi.get(k, 0) != 0 for k in ("w", "h")):
                rx1, ry1 = max(0, int(roi["x"])), max(0, int(roi["y"]))
                rx2 = min(w_img, int(roi["x"]) + int(roi["w"]))
                ry2 = min(h_img, int(roi["y"]) + int(roi["h"]))
                region = img[ry1:ry2, rx1:rx2] if rx2 > rx1 and ry2 > ry1 else img
            else:
                region = img
            cache_key = (
                "mi",
                _crop_hash(region),
                template_data or template_path,
                threshold,
                match_color,
                color_tolerance,
                _color_mask_key(color_mask),
                tuple(capture_size) if capture_size else None,
                tuple(current_size),
            )
            cached = self._tmpl_cache.get(cache_key)
            if cached is not None:
                self._tmpl_cache.move_to_end(cache_key)
                self._ocr_cache_hits += 1
                results, _ = cached
            else:
                results = match_template(
                    img,
                    template_path,
                    roi,
                    threshold,
                    template_data=template_data or None,
                    capture_size=capture_size,
                    current_size=current_size,
                    match_color=match_color,
                    color_tolerance=color_tolerance,
                    color_mask=color_mask,
                    return_best=True,
                )
                best_below = -1.0
                if isinstance(results, tuple):
                    results, best_below = results
                self._tmpl_cache[cache_key] = (results, best_below)
                self._tmpl_cache.move_to_end(cache_key)
                while len(self._tmpl_cache) > self._tmpl_cache_max:
                    self._tmpl_cache.popitem(last=False)
            found = bool(results)
            return (not found) if is_absent else found
        return False

    _VERIFY_PRESET_TIMEOUT = {"short": 2000, "medium": 5000, "long": 10000}
    _VERIFY_PRESET_POLL = {"short": 100, "medium": 300, "long": 500}

    def _poll_verify(self, verify: dict) -> str:
        """Poll with fresh capture frames until success/timeout/cancelled/no_frame."""
        # ponytail: 全程計入 _verify_blocked_ms（_loop 過慢判定扣除用）；
        # 內部等待不再另計 _frame_waited_ms，避免同一段時間被扣兩次。
        # 所有 return 前都需累計（新增 return 別漏）。
        t_poll0 = time.monotonic()
        preset = str(verify.get("preset", "")).strip()
        if preset in self._VERIFY_PRESET_TIMEOUT and "timeout_ms" not in verify:
            timeout_ms = self._VERIFY_PRESET_TIMEOUT[preset]
        else:
            timeout_ms = verify.get("timeout_ms", 3000)
        if preset in self._VERIFY_PRESET_POLL and "poll_interval_ms" not in verify:
            poll_ms = self._VERIFY_PRESET_POLL[preset]
        else:
            poll_ms = verify.get("poll_interval_ms", 300)
        delay_ms = verify.get("delay_before_ms", 0)
        if delay_ms > 0:
            if self._stop_event.wait(timeout=delay_ms / 1000.0) or self._pause_event.is_set():
                self._verify_blocked_ms += (time.monotonic() - t_poll0) * 1000
                return "cancelled"
        deadline = time.monotonic() + timeout_ms / 1000.0
        mode = self._config_store.get("interaction_mode")
        first_frame = True
        saw_frame = False
        while time.monotonic() < deadline:
            if self._stop_event.is_set() or self._pause_event.is_set():
                self._verify_blocked_ms += (time.monotonic() - t_poll0) * 1000
                return "cancelled"
            # fresh capture, reuse pipeline
            try:
                fresh_rect = (
                    get_window_rect_hwnd(self._window_hwnd)
                    or get_window_rect(self._window_title)
                    or {"x": 0, "y": 0, "w": 0, "h": 0}
                )
            except Exception:
                fresh_rect = {"x": 0, "y": 0, "w": 0, "h": 0}
            # ponytail: 只有第一次要求新幀，之後接受同一張；否則 PrintWindow >0.5s 時
            # 每輪都會丟掉剛完成的結果，整個驗證期間一張都拿不到
            img = self._capture(mode, self._window_title, hwnd=self._window_hwnd, fresh=first_frame)
            first_frame = False
            if img is not None and fresh_rect["w"] > 0:
                saw_frame = True
                # isolate per-poll frame cache to avoid stale superset from previous poll
                self._frame_ocr_cache.clear()
                if self._check_verify_condition(verify, img, fresh_rect):
                    self._verify_blocked_ms += (time.monotonic() - t_poll0) * 1000
                    return "success"
            # wait poll interval, interruptible
            if self._stop_event.wait(timeout=poll_ms / 1000.0) or self._pause_event.is_set():
                self._verify_blocked_ms += (time.monotonic() - t_poll0) * 1000
                return "cancelled"
        self._verify_blocked_ms += (time.monotonic() - t_poll0) * 1000
        return "timeout" if saw_frame else "no_frame"

    def _get_verify_cancel_detail(self) -> str:
        if self._pause_event.is_set():
            return T("exec_log.detail.paused")
        if self._stop_event.is_set():
            return T("exec_log.detail.stopped")
        return T("exec_log.detail.verification_cancelled")

    def _verify_timeout_hint(self, verify: dict) -> str:
        vtype = verify.get("type", "")
        expect = verify.get("expect", "present")
        preset = verify.get("preset", "medium")
        retries = verify.get("retries", 1)
        if vtype == "detect":
            txt = str(verify.get("text", ""))[:12]
            return T(
                "verify.timeout_hint_detect",
                preset=preset,
                expect=expect,
                text=txt,
                retries=retries,
            )
        if vtype == "match_image":
            return T(
                "verify.timeout_hint_image",
                preset=preset,
                expect=expect,
                retries=retries,
            )
        return T("verify.timeout_generic", preset=preset, retries=retries)

    def _on_fail_hint(self, on_fail) -> str:
        if isinstance(on_fail, dict):
            act = on_fail.get("action", "stop")
            return {
                "advance": T("verify.of_advance"),
                "notify": T("verify.of_notify"),
                "jump": T("verify.of_jump"),
                "key": T("verify.of_key"),
                "skip": T("verify.of_skip"),
            }.get(act, str(act))
        return str(on_fail)

    def _run_step(self, step, ctx: StepContext, rule: Rule) -> StepResult:
        handlers = {
            "detect": self._handle_detect,
            "click": self._handle_click,
            "key": self._handle_key,
            "type_text": self._handle_type_text,
            "wait": self._handle_wait,
            "jump": self._handle_jump,
            "drag": self._handle_drag,
            "scroll": self._handle_scroll,
            "match_image": self._handle_match_image,
            "color_detect": self._handle_color_detect,
            "compare": self._handle_compare,
            "sum": self._handle_sum,
            "notify": self._handle_notify,
        }
        handler = handlers.get(step.type)
        if handler is None:
            return StepResult("stop", detail=T("exec_log.detail.unknown_step"))
        return handler(step.params, ctx, rule)

    def _stopped_outcome(self, rule: Rule, ctx: StepContext) -> "RuleRunOutcome | None":
        """Rule 結束時的回傳值：只有全域停止才回 STOPPED，其餘（含局部 stop）回 None。

        StepResult("stop") 有兩種語意：全域取消（_stop_event）與單條規則局部終止
        （on_fail=stop、設定錯誤）。Scheduler 只把前者視為停止，後者維持原本
        下一幀重試的語意；回傳 STOPPED 時一併清掉可能造成誤完成的旗標，
        但既有 cleanup（加總浮層）仍須執行。
        """
        if not self._stop_event.is_set():
            return None
        ctx.triggered = False
        ctx.force_advance = False
        self._clear_sum(rule.id)
        return RuleRunOutcome.STOPPED

    def _run_rule(
        self,
        rule: Rule,
        img: np.ndarray,
        rect: dict,
        ctx: StepContext | None = None,
        background: bool = False,
    ) -> "RuleRunOutcome | None":
        if ctx is None:
            ctx = StepContext(img=img, rect=rect)
        if self._stop_event.is_set():
            return self._stopped_outcome(rule, ctx)
        outcome = self._preflight_result(rule, background)
        if outcome is RuleRunOutcome.BLOCKED:
            return outcome
        if not background:
            # UX3-07：記錄本幀實際評估到的規則（供狀態列顯示「在跑什麼」）。
            # 背景規則不佔用前景執行目標顯示位。
            self._current_target = (rule.id, 0)
        i = 0
        while i < len(rule.steps):
            if self._stop_event.is_set():
                return self._stopped_outcome(rule, ctx)
            ctx.step_idx = i
            if not background:
                self._current_target = (rule.id, i)
            step = rule.steps[i]
            ctx.on_fail_fired = False  # 每步重設，避免上一步 on_fail=key 的旗標污染本步判斷
            if step.type == "wait":
                ms = step.params.get("ms", 500)
                if not background:
                    self._log_exec(rule.name, i, "wait", "wait", f"{ms}ms", rule_id=rule.id)
            result = self._run_step(step, ctx, rule)
            if result.action == "wait":
                # 加總閘門等待中：直接結束本次規則，不清候選值、不觸發 on_fail、
                # 不推進指標；下一幀重試同一條規則（見 _sum_gate_waiting）。
                return self._stopped_outcome(rule, ctx)
            # 通知去重重新武裝：偵測步驟失敗＝本次條件不成立，該次「已通知」記錄
            # 必須失效，條件再次成立時才會再通知。
            # 位置約束：必須排在「步驟後的全域停止閘」之前——停止發生在偵測步驟
            # 之後時，重新武裝仍要執行，否則會留下失效鎖存並抑制後續的首次命中。
            # （步驟「前」的停止閘直接 return，偵測步驟未執行，本就無從重新武裝；
            #   該路徑留下的鎖存由 start() / _load_rules() 的清除兜底。）
            if (
                i == 0
                and self._is_detect_step(step)
                and (result.action != "continue" or ctx.on_fail_fired)
            ):
                self._notified_conditions.discard(rule.id)
            # E2-A2：全域停止優先於任何 StepResult。
            # 只要 _stop_event 已設定，continue / stop / jump_step 一律轉成 STOPPED：
            # 不重送輸入、不執行下一個 Step、不計入 completed、不推進 pointer。
            if self._stop_event.is_set():
                if rule.id in self._rule_completed and self._is_detect_step(step):
                    self._rule_completed.discard(rule.id)
                if not background:
                    detail = result.detail or self._infer_stop_detail(step, ctx)
                    self._log_exec(
                        rule.name,
                        i,
                        step.type,
                        "stop",
                        detail or T("exec_log.detail.interrupted"),
                        rule_id=rule.id,
                    )
                return self._stopped_outcome(rule, ctx)
            if self._is_detect_step(step) and result.action == "continue":
                ctx.matched_ns = time.monotonic_ns()
            ms = step.params.get("after_delay_ms", 0) or 0
            if (
                step.type
                in (
                    "click",
                    "key",
                    "type_text",
                    "drag",
                    "scroll",
                    "detect",
                    "match_image",
                    "color_detect",
                )
                and result.action == "continue"
                and not ctx.on_fail_fired  # on_fail=key 的失敗continue不算成功，不等待
                and ms > 0
            ):
                # 動作成功後固定延遲（社群「動作後 sleep」慣例）：與 _handle_wait 同款之中斷式等待，
                # 讓下一幀/下一規則以新畫面續接；中斷（暫停/停止）即止。
                if self._stop_event.wait(timeout=ms / 1000.0):
                    return self._stopped_outcome(rule, ctx)
                self._frame_waited_ms += ms  # 刻意等待：過慢判定時扣除
            # Verify: optional post-condition on new frames (not ctx.img) — 僅動作四類（追溯 ADR-0005）
            if (
                step.type in ("click", "key", "type_text", "drag", "scroll")
                and result.action == "continue"
                and not ctx.on_fail_fired
                and isinstance(step.params.get("verify"), dict)
            ):
                verify = step.params.get("verify")
                # invalid verify (e.g. verify+stop) was dropped in normalize, so None here means skip
                if verify:
                    # E2-A2：Verify 開始前檢查 Stop。全域停止不得進入驗證流程，
                    # 也不得被當成一般 Verify failure（不觸發 retry / on_fail）。
                    if self._stop_event.is_set():
                        return self._stopped_outcome(rule, ctx)
                    # ponytail: 循環群組＋長驗證會卡住同組其他規則——軟護欄只警告一次，不擋執行。
                    # _current_group() 會跳過 loop+parallel，故用 rule.id 反查所屬群組才準。
                    try:
                        _own = next(
                            (g for g in self._groups if rule.id in (g.rule_ids or [])),
                            None,
                        )
                        _own_mode = (
                            (_own.get("mode", "") if isinstance(_own, dict) else _own.mode)
                            if _own is not None
                            else ""
                        )
                    except Exception:
                        _own_mode = ""
                    if should_warn_loop_verify(
                        _own_mode,
                        verify.get("timeout_ms"),
                        verify.get("preset", ""),
                        verify.get("retries", 1),
                        verify.get("retry_delay_ms", 500),
                    ):
                        _wk = f"loop-verify:{rule.id}:{ctx.step_idx}"
                        if _wk not in self._verify_warn_counter:
                            self._verify_warn_counter[_wk] = 1
                            try:
                                _t = int(verify.get("timeout_ms", 5000))
                                _r = max(0, min(3, int(verify.get("retries", 1))))
                                _d = max(0, min(5000, int(verify.get("retry_delay_ms", 500))))
                                _secs = (_t * (_r + 1) + _d * _r) // 1000 or 10
                            except (TypeError, ValueError):
                                _secs = 10
                            _msg = T("verify.loop_long_hint", secs=_secs)
                            self._log(f"⚠ {_msg}")
                            if self.on_warning and not background:
                                self.on_warning(_msg)
                    # retries: 0..3, default 1（普通使用者默認重試一次）
                    try:
                        retries = int(verify.get("retries", 1))
                    except (TypeError, ValueError):
                        retries = 1
                    retries = max(0, min(3, retries))
                    try:
                        retry_delay = int(verify.get("retry_delay_ms", 500))
                    except (TypeError, ValueError):
                        retry_delay = 500
                    retry_delay = max(0, min(5000, retry_delay))
                    poll_res = None
                    t_verify0 = time.monotonic()
                    for attempt in range(retries + 1):
                        poll_res = self._poll_verify(verify)
                        if poll_res == "success":
                            break
                        if poll_res == "cancelled":
                            ctx.triggered = False
                            ctx.force_advance = False
                            cancel_detail = self._get_verify_cancel_detail()
                            if not background:
                                self._log_exec(
                                    rule.name,
                                    i,
                                    step.type,
                                    "stop",
                                    cancel_detail,
                                    rule_id=rule.id,
                                )
                            return self._stopped_outcome(rule, ctx)
                        # timeout
                        if poll_res == "no_frame":
                            # 一張畫面都拿不到時重跑動作只會造成重複輸入
                            poll_res = "timeout"
                            break
                        if attempt < retries:
                            if retry_delay > 0:
                                t0 = time.monotonic()
                                if (
                                    self._stop_event.wait(timeout=retry_delay / 1000.0)
                                    or self._pause_event.is_set()
                                ):
                                    self._frame_waited_ms += (time.monotonic() - t0) * 1000
                                    ctx.triggered = False
                                    ctx.force_advance = False
                                    retry_cancel = self._get_verify_cancel_detail()
                                    if not background:
                                        self._log_exec(
                                            rule.name,
                                            i,
                                            step.type,
                                            "stop",
                                            retry_cancel,
                                            rule_id=rule.id,
                                        )
                                    return self._stopped_outcome(rule, ctx)
                                self._frame_waited_ms += (time.monotonic() - t0) * 1000
                            # E2-A2：Retry delay 結束後再次檢查 Stop。
                            # 停止後不得重新執行原始輸入（否則使用者按了停止仍會再點一次）。
                            if self._stop_event.is_set():
                                ctx.triggered = False
                                ctx.force_advance = False
                                retry_cancel = self._get_verify_cancel_detail()
                                if not background:
                                    self._log_exec(
                                        rule.name,
                                        i,
                                        step.type,
                                        "stop",
                                        retry_cancel,
                                        rule_id=rule.id,
                                    )
                                return self._stopped_outcome(rule, ctx)
                            # 重跑動作再驗（解決「點沒點到」）
                            if not background:
                                self._log(
                                    f"規則「{rule.name}」驗證逾時，重試 {attempt + 1}/{retries}"
                                )
                            re_result = self._run_step(step, ctx, rule)
                            if re_result.action != "continue" or ctx.on_fail_fired:
                                poll_res = "timeout"
                                break
                            # after_delay of retry already handled via _run_step's after_delay path? no, _run_rule's after_delay for this attempt
                            # we loop to poll again
                            continue
                    if poll_res == "success":
                        pass  # keep continue → advance
                    elif poll_res == "cancelled":
                        ctx.triggered = False
                        ctx.force_advance = False
                        late_cancel = self._get_verify_cancel_detail()
                        if not background:
                            self._log_exec(
                                rule.name,
                                i,
                                step.type,
                                "stop",
                                late_cancel,
                                rule_id=rule.id,
                            )
                        return self._stopped_outcome(rule, ctx)
                    else:  # timeout after retries exhausted
                        # 缺省／None 採 advance；不可回退 step 的 on_fail，兩者層級不同。
                        v_on_fail = verify.get("on_fail")
                        if v_on_fail is None:
                            v_on_fail = {"action": "advance"}
                        # verify+stop is forbidden → stay, log timeout, no on_fail action
                        if v_on_fail == "stop" or (
                            isinstance(v_on_fail, dict) and v_on_fail.get("action") == "stop"
                        ):
                            ctx.triggered = False
                            ctx.force_advance = False
                            if not background:
                                self._log(
                                    f"規則「{rule.name}」驗證逾時，但 on_fail=stop 已被禁止，停留"
                                )
                                self._log_exec(
                                    rule.name,
                                    i,
                                    step.type,
                                    "stop",
                                    T("exec_log.detail.verification_timeout"),
                                    rule_id=rule.id,
                                )
                            return self._stopped_outcome(rule, ctx)
                        tmp_params = {"on_fail": v_on_fail}
                        if not background:
                            hint = self._verify_timeout_hint(verify)
                            total_s = time.monotonic() - t_verify0
                            self._log(
                                T(
                                    "verify.timeout_log",
                                    rule=rule.name,
                                    hint=hint,
                                    onfail=self._on_fail_hint(v_on_fail),
                                    total_s=total_s,
                                )
                            )
                        res = self._handle_on_fail(tmp_params, ctx, rule)
                        if res.action == "stop" and not res.detail:
                            res.detail = T("exec_log.detail.verification_timeout")
                        # 交回 _run_rule 主流程處理 continue / jump_step / stop，
                        # key、skip 才不會被提前 return 吞掉。
                        result = res
            if step.type == "wait" and result.action == "continue":
                if not background:
                    self._log_exec(rule.name, i, "wait", "ok", rule_id=rule.id)
                self._rule_completed.discard(rule.id)
            elif result.action == "stop":
                if not background:
                    detail = result.detail
                    if not detail:
                        detail = self._infer_stop_detail(step, ctx)
                    if rule.id in self._rule_completed and self._is_detect_step(step):
                        self._rule_completed.discard(rule.id)
                    else:
                        self._log_exec(rule.name, i, step.type, "stop", detail, rule_id=rule.id)
                self._clear_sum(rule.id)
                return self._stopped_outcome(rule, ctx)
            elif result.action == "jump_step":
                idx = result.step_index
                if idx < 0:
                    idx = 0
                if idx >= len(rule.steps):
                    # skip_to 越界（含舊 9999 sentinel）＝跳到本規則結尾，與測試預覽
                    # _dead_after 同語義：結束本規則，剩餘步驟不再執行
                    if not background:
                        self._log_exec(
                            rule.name,
                            i,
                            step.type,
                            "jump",
                            T("exec_log.detail.skip_to_end"),
                            rule_id=rule.id,
                        )
                    return self._stopped_outcome(rule, ctx)
                if not background:
                    self._log_exec(
                        rule.name,
                        i,
                        step.type,
                        "jump",
                        T("exec_log.detail.jump_to", n=idx + 1),
                        rule_id=rule.id,
                    )
                # 跳轉必須向前（GUI 也只允許向前 skip），否則可能跳轉成環卡死主執行緒
                if idx <= i:
                    if not background:
                        self._log_exec(
                            rule.name,
                            i,
                            step.type,
                            "stop",
                            T("exec_log.detail.jump_invalid"),
                            rule_id=rule.id,
                        )
                    return self._stopped_outcome(rule, ctx)
                i = idx
                continue
            else:
                detail = self._build_ok_detail(step, ctx)
                # 加總步驟：僅穩定結果才寫入執行日誌面板（避免抖動值洗版）；
                # 檔案日誌仍由 _log_sum_result 另行記錄（且僅穩定時記錄）。
                if not background and (step.type != "sum" or ctx.sum_stable):
                    if ctx.on_fail_fired:
                        self._log_exec(rule.name, i, step.type, "stop", detail, rule_id=rule.id)
                    else:
                        self._log_exec(rule.name, i, step.type, "ok", detail, rule_id=rule.id)
                self._rule_completed.discard(rule.id)
            i += 1
        return self._stopped_outcome(rule, ctx)

    def _infer_stop_detail(self, step, ctx: StepContext) -> str:
        t = step.type
        if t in ("detect", "compare"):
            return T("exec_log.detail.detect_not_found") if ctx.matched_text is None else ""
        if t == "click":
            target = step.params.get("target", "text_center")
            if target == "text_center" and ctx.matched_text is None:
                return T("exec_log.detail.no_target")
            return ""
        if t == "match_image":
            if ctx.best_confidence >= 0:
                return T(
                    "exec_log.detail.template_miss", confidence=f"{ctx.best_confidence * 100:.0f}"
                )
            return T("exec_log.detail.template_not_found")
        if t in ("scroll", "drag"):
            return T("exec_log.detail.comms_fail")
        if t == "wait":
            return T("exec_log.detail.interrupted")
        return ""

    def _build_ok_detail(self, step, ctx: StepContext) -> str:
        t = step.type
        if t in ("detect", "compare") and ctx.matched_text and hasattr(ctx.matched_text, "text"):
            detail = ctx.matched_text.text[:15]
            if ctx.ocr_cache_hit:
                detail += T("exec_log.detail.cache_hit")
            elif ctx.ocr_elapsed_ms > 0:
                detail += f" ({ctx.ocr_elapsed_ms:.0f}ms)"
            return detail
        if t == "click" and ctx.matched_text and hasattr(ctx.matched_text, "text"):
            return ctx.matched_text.text[:15]
        if t == "key":
            return step.params.get("key", "")
        if t == "match_image" and ctx.matched_text and hasattr(ctx.matched_text, "confidence"):
            return T(
                "exec_log.detail.match_conf", confidence=f"{ctx.matched_text.confidence * 100:.0f}"
            )
        if t == "compare" and ctx.matched_box:
            num = ctx.matched_box.get("number", "")
            detail = str(num) if num != "" else ""
            if ctx.ocr_cache_hit:
                detail += T("exec_log.detail.cache_hit")
            elif ctx.ocr_elapsed_ms > 0:
                detail += f" ({ctx.ocr_elapsed_ms:.0f}ms)"
            return detail
        if t == "scroll":
            dirs = {
                "WheelDown": T("exec_log.dir.down"),
                "WheelUp": T("exec_log.dir.up"),
                "WheelLeft": T("exec_log.dir.left"),
                "WheelRight": T("exec_log.dir.right"),
            }
            direction = step.params.get("direction", "WheelDown")
            amount = step.params.get("amount", 1)
            return T(
                "exec_log.detail.scroll_dir",
                direction=dirs.get(direction, direction),
                amount=amount,
            )
        if t == "drag":
            dx = step.params.get("dx", 0)
            dy = step.params.get("dy", 0)
            return T("exec_log.detail.drag_offset", dx=f"{dx:+d}", dy=f"{dy:+d}")
        if t == "sum":
            if ctx.sum_count > 0:
                return T("exec_log.detail.sum_result", total=ctx.sum_total, count=ctx.sum_count)
            raw_roi = step.params.get("roi", {})
            if all(raw_roi.get(k, 0) == 0 for k in ("x", "y", "w", "h")):
                return T("exec_log.detail.sum_no_roi")
            return ""
        if ctx.on_fail_fired:
            on_fail = step.params.get("on_fail", "stop")
            if isinstance(on_fail, dict) and on_fail.get("action") == "key":
                fk = on_fail.get("key", "")
                if fk:
                    _FAIL_NAMES = {
                        "detect": T("exec_log.type.detect"),
                        "compare": T("exec_log.type.compare"),
                        "match_image": T("exec_log.type.match_image"),
                        "click": T("exec_log.type.click"),
                    }
                    return T(
                        "exec_log.detail.fail_use_key",
                        fail_name=_FAIL_NAMES.get(t, T("exec_log.type.step")),
                        key=fk,
                    )
        return ""

    def _prewarm_ocr_clusters(self, img: np.ndarray, rect: dict) -> None:
        """方案 B：本幀會執行的 step-0 detect/compare ROI 預聚類，每叢集 bbox 只 OCR 一次，
        寫入 _frame_ocr_cache，規則執行時走既有 superset 過濾路徑（05_main_loop.py:408）。
        行為等價（OCR 大區域→過濾到子區域，與 ee08013 union-merge 同類語義），
        每幀 OCR 呼叫數從 ~N 降到 ~叢集數。

        ponytail: 只收 step-0（step>0 是條件觸發，預先 OCR 是浪費）；收集對象為
        背景規則 + loop+parallel 群組規則 + 當前群組當前規則——即本幀實際會執行的規則。
        """
        with self._rules_lock:
            rules = list(self._rules)
        if not rules:
            return
        rule_ids: set[str] = set()
        for r in rules:
            if r.enabled and r.background:
                rule_ids.add(r.id)
        for g in self._groups:
            if (
                g.enabled
                and g.id in self._active_group_ids
                and g.mode == "loop"
                and g.order == "parallel"
            ):
                rule_ids.update(g.rule_ids)
        cur = self._current_group()
        if cur is not None and self._rule_in_group_ptr < len(cur.rule_ids):
            rule_ids.add(cur.rule_ids[self._rule_in_group_ptr])

        rects: list[tuple[int, int, int, int]] = []
        for r in rules:
            if r.id not in rule_ids or not r.enabled or not r.steps:
                continue
            s0 = r.steps[0]
            if s0.type not in ("detect", "compare"):
                continue
            params = s0.params
            if s0.type == "detect" and not (params.get("text") or "").strip():
                continue
            roi = self._resolve_roi(params.get("roi", {}), rect)
            if all(roi.get(k, 0) == 0 for k in ("x", "y", "w", "h")):
                continue
            rk = (int(roi["x"]), int(roi["y"]), int(roi["w"]), int(roi["h"]))
            if rk[2] <= 0 or rk[3] <= 0 or rk in rects:
                continue
            rects.append(rk)
        if not rects:
            return

        parent = list(range(len(rects)))

        def _find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        def _union(a, b):
            ra, rb = _find(a), _find(b)
            if ra != rb:
                parent[rb] = ra

        def _overlap(a, b):
            ax, ay, aw, ah = a
            bx, by, bw, bh = b
            return not (ax + aw <= bx or bx + bw <= ax or ay + ah <= by or by + bh <= ay)

        for i in range(len(rects)):
            for j in range(i + 1, len(rects)):
                if _overlap(rects[i], rects[j]):
                    _union(i, j)
        clusters: dict[int, list[tuple[int, int, int, int]]] = {}
        for i, rk in enumerate(rects):
            clusters.setdefault(_find(i), []).append(rk)
        for members in clusters.values():
            x1 = min(r[0] for r in members)
            y1 = min(r[1] for r in members)
            x2 = max(r[0] + r[2] for r in members)
            y2 = max(r[1] + r[3] for r in members)
            self._ocr_region(img, {"x": x1, "y": y1, "w": x2 - x1, "h": y2 - y1})

    def _init_preflight_state(self) -> None:
        """建立／重置 Preflight cache 狀態。

        正式 MainLoop.__init__、_load_rules() 與測試 fixture
        （tests/conftest.py make_main_loop）都走這裡，三個欄位才不會漂移。
        """
        # key=(obj_id, background_mode, rule_fingerprint).
        # value=(rule_object_reference, background_mode, rule_fingerprint, PreflightResult).
        # Cache 只保存活的 Rule 物件參照與產生結果時的 fingerprint，
        # 因此不會跨 Rule 誤用，也不會因 id() 重用而命中錯誤結果。
        self._preflight_cache: dict[
            tuple[int, bool, str], tuple[object, bool, str, "PreflightResult"]
        ] = {}
        self._preflight_last_fingerprint: dict[int, str] = {}
        # 使用者通知去重：(rule.id, fingerprint 或 problems 分類) -> monotonic 時間。
        # reload（_load_rules）會走這裡整體重建，因此修好再存檔後可再次通知。
        self._preflight_notified: dict[tuple, float] = {}

    def _preflight_fingerprint(self, rule, background: bool) -> str | None:
        try:
            parts: list[str] = []
            steps = getattr(rule, "steps", None)
            if not isinstance(steps, list):
                return None

            for idx, step in enumerate(steps):
                if not isinstance(step, Step):
                    return None
                step_type = step.type if isinstance(step.type, str) else "invalid"
                params = step.params if isinstance(step.params, dict) else {}

                if step_type == "detect":
                    text = params.get("text", "<missing>")
                    parts.append(f"{idx}|detect|text={text!r}")
                elif step_type == "click":
                    parts.append(
                        f"{idx}|click|target={params.get('target', '<missing>')!r}|"
                        f"x={params.get('x', 0)!r}|y={params.get('y', 0)!r}"
                    )
                else:
                    parts.append(f"{idx}|{step_type}")

            return "|".join(parts)
        except Exception:
            return None

    def _preflight_key(self, rule, background: bool):
        fp = self._preflight_fingerprint(rule, background)
        if fp is None:
            return None
        return (id(rule), bool(background), fp)

    def _preflight_lookup(self, rule, background: bool):
        key = self._preflight_key(rule, background)
        if key is None:
            return None
        entry = self._preflight_cache.get(key)
        if entry is None:
            return None

        cached_rule, cached_bg, cached_fp, result = entry
        if cached_rule is rule and cached_bg == background and cached_fp == key[2]:
            return entry
        return None

    def _preflight_store(self, rule, result, background: bool) -> None:
        fp = self._preflight_fingerprint(rule, background)
        if fp is None:
            return
        key = (id(rule), bool(background), fp)
        self._preflight_cache[key] = (rule, bool(background), fp, result)

    def _preflight_result(self, rule, background: bool) -> "RuleRunOutcome | None":
        entry = self._preflight_lookup(rule, background)
        if entry is not None:
            result = entry[3]
            if result.status == "blocked":
                return RuleRunOutcome.BLOCKED
            return None

        result = _preflight_mod.rule_preflight(rule)
        if result.status == "blocked":
            self._record_preflight_block(rule, result, background)
            self._preflight_store(rule, result, background)
            return RuleRunOutcome.BLOCKED

        self._preflight_store(rule, result, background)
        return None

    def _record_preflight_block(self, rule, result, background: bool) -> None:
        """BLOCKED 的使用者可見通知（含去重）。

        同一規則、同一問題只通知一次：
        - fp 可得時 key=(rule.id, fp)
        - fp=None（非 canonical Step 等）時 key=(rule.id, problems 分類)
        reload 會重建 _preflight_notified，因此修復後可再次通知。
        前景：execution log + on_warning（toast/狀態列）。
        背景：只寫 execution log，不彈 toast。
        """
        fp = self._preflight_fingerprint(rule, background)
        rid = getattr(rule, "id", None) or f"#{id(rule)}"
        key = (rid, fp) if fp is not None else (rid, tuple(result.problems or ("invalid_rule",)))
        if key in self._preflight_notified:
            return
        self._preflight_notified[key] = time.monotonic()

        labels = [T(f"exec_log.reason.{p}") for p in (result.problems or ["invalid_rule"])]
        problems_text = "、".join(labels)
        # UX3-03：BLOCKED 日誌帶上第一個問題的步驟位置 → 使用者點日誌就能直接跳到
        # 出問題的那一步（問題在規則層級時維持 -1＝只定位規則）。
        step_idx = -1
        for issue in getattr(result, "issues", None) or []:
            if issue.get("severity") != "blocked":
                continue
            idx = issue.get("step_idx")
            if isinstance(idx, int) and idx >= 0:
                step_idx = idx
                break
        # 完整問題放 execution log（背景與前景皆寫）
        self._log_exec(rule.name, step_idx, "preflight", "blocked", problems_text, rule_id=rule.id)
        self._log(f"preflight blocked rule={rule.name} problems=[{problems_text}]")
        if background:
            return
        if self.on_warning:
            # toast 摘要：最多兩項 + 數量；完整內容在 execution log
            brief = "、".join(labels[:2])
            if len(labels) > 2:
                brief += T("exec_log.reason.and_more", n=len(labels) - 2)
            self.on_warning(T("notif.rule_blocked", rule=rule.name, problems=brief))

    def _process_rules(self, img: np.ndarray, rect: dict) -> None:
        self._sum_frame_start()
        self._frame_ocr_cache.clear()
        self._frame_chrome = None  # 每幀重算一次客戶區 offset（見 _chrome）
        self._frame_client_size = None
        self._frame_count += 1
        self._frame_ocr_profile = {
            "calls": 0,
            "ms": 0.0,
            "pixels": 0,
            "max_pixels": 0,
            "max_rect": None,
        }
        self._frame_cache_hits_before = self._ocr_cache_hits
        prewarm_started = time.monotonic()
        with self._rules_lock:
            rules_snapshot = list(self._rules)
        if not rules_snapshot:
            return
        if self._has_detect_rules:
            self._prewarm_ocr_clusters(img, rect)
        self._frame_prewarm_ms = (time.monotonic() - prewarm_started) * 1000
        self._phase_sums["prewarm"] += self._frame_prewarm_ms

        # ponytail: run all background rules each frame; jumps are cancelled
        phase_started = time.monotonic()
        for rule in rules_snapshot:
            if rule.enabled and rule.background:
                if self._stop_event.is_set():
                    return
                self._process_counter += 1
                # M6：背景 jump/on_fail 會改寫 _rule_in_group_ptr；_rule_pointer 從未被
                # 讀取，保護不到前景 pointer，這裡保存／還原真正會被排程使用的欄位。
                saved_ptr = self._rule_in_group_ptr
                bg_ctx = StepContext(img=img, rect=rect)
                outcome = None
                try:
                    outcome = self._run_rule(rule, img, rect, bg_ctx, background=True)
                except Exception as e:
                    self._logger.exception("背景規則「%s」異常: %s", rule.name, e)
                    if self.on_warning:
                        self.on_warning(f"背景規則「{rule.name}」異常: {e}")
                finally:
                    self._rule_in_group_ptr = saved_ptr
                if outcome is RuleRunOutcome.STOPPED:
                    return
                if bg_ctx.triggered:
                    self._log_exec(rule.name, 0, "background", "triggered", rule_id=rule.id)

        # ── Loop+parallel groups: run every frame, independent of queue ──
        self._phase_sums["background"] += (time.monotonic() - phase_started) * 1000
        phase_started = time.monotonic()
        for g in self._groups:
            if (
                g.enabled
                and g.id in self._active_group_ids
                and g.mode == "loop"
                and g.order == "parallel"
            ):
                if self._stop_event.is_set():
                    return
                self._run_parallel_group(g, img, rect)

        # ── Group-based rule pointer (sequential / once / repeat) ──
        self._phase_sums["groups"] += (time.monotonic() - phase_started) * 1000
        group = self._current_group()
        if group is None:
            return

        if group.order == "parallel":
            self._run_parallel_group(group, img, rect)
            return

        if self._rule_in_group_ptr >= len(group.rule_ids):
            self._advance_group_queue()
            return

        rule_id = group.rule_ids[self._rule_in_group_ptr]
        rule = self._rule_map.get(rule_id)
        if rule is None or not rule.enabled:
            self._advance_rule_in_group()
            return

        self._process_counter += 1
        ctx = StepContext(img=img, rect=rect)

        try:
            outcome = self._run_rule(rule, img, rect, ctx)
        except Exception as e:
            self._logger.exception("規則「%s」處理異常: %s", rule.name, e)
            if self.on_warning:
                self.on_warning(f"規則「{rule.name}」異常: {e}")
            outcome = None

        if outcome is RuleRunOutcome.STOPPED:
            return

        if outcome is RuleRunOutcome.BLOCKED:
            self._advance_rule_in_group()
            return

        if (ctx.triggered or ctx.force_advance) and not ctx.jumped and not ctx.group_removed:
            if ctx.triggered:
                self._rule_completed.add(rule.id)
                self._log_exec(rule.name, -1, "completed", "completed", rule_id=rule.id)
            self._last_active_rule_id = rule.id
            self._advance_rule_in_group()

    def _run_parallel_group(self, group: RuleGroup, img: np.ndarray, rect: dict) -> None:
        # 平行預算：收集本群組各規則第一個 match_image step 的參數（主執行緒解析），
        # 把純 match_template 計算丟進執行緒池平行跑，結果以 rule_id 為鍵存入手稿 ctx.prematch。
        # ponytail: 不跳過任何規則、不改執行路徑（warning/log/on_fail 仍由 _run_rule 依序處理），
        # 只把「找圖計算」平行化後由 _handle_match_image 消費——行為完全等價。
        if self._stop_event.is_set():
            return
        pending: dict[str, object] = {}
        pool = getattr(self, "_prematch_pool", None)
        if len(group.rule_ids) >= 2:
            if pool is None:
                pool = ThreadPoolExecutor(max_workers=min(8, max(1, os.cpu_count() or 1)))
                self._prematch_pool = pool
            # ponytail: 共享預算——task_capture_size/chrome/current_size 主線程只算一次，
            # 只有步驟自帶 capture_size 時才逐規則覆寫；worker 不再各自讀檔/呼叫 Win32。
            task_capture_size = get_effective_capture_size({}, self._rules_path)
            chrome = self._chrome()
            current_size = list(self._client_size(rect))
            for rid in group.rule_ids:
                r = self._rule_map.get(rid)
                if r is None or not r.enabled or not r.steps:
                    continue
                if r.steps[0].type != "match_image":
                    continue
                p = r.steps[0].params
                tdata = p.get("template_data", "")
                tpath = p.get("template", "")
                if not tdata.strip() and not tpath.strip():
                    continue
                roi = self._resolve_roi(p.get("roi", {}), rect, chrome)
                capture_size = get_effective_capture_size(p, "") or task_capture_size
                try:
                    pending[rid] = pool.submit(
                        _prematch_pure,
                        img,
                        tpath,
                        roi,
                        p.get("threshold", 0.8),
                        tdata or None,
                        capture_size,
                        current_size,
                        p.get("match_color", False),
                        p.get("color_tolerance", 100),
                        p.get("color_mask"),
                    )
                except RuntimeError:
                    # 池已被外部 shutdown：本幀退回循序匹配，不讓主循環掛掉
                    for f in pending.values():
                        f.cancel()
                    pending.clear()
                    break

        triggered = False
        for rid in group.rule_ids:
            if triggered or self._stop_event.is_set():
                break
            r = self._rule_map.get(rid)
            if r is None or not r.enabled:
                continue
            r_ctx = StepContext(img=img, rect=rect)
            if rid in pending:
                fut = pending[rid]
                try:
                    r_ctx.prematch = {0: fut.result(timeout=30)}
                except Exception:
                    r_ctx.prematch = None
            self._process_counter += 1
            outcome = None
            try:
                outcome = self._run_rule(r, img, rect, r_ctx)
            except Exception as e:
                self._logger.exception("並行規則「%s」異常: %s", r.name, e)
                if self.on_warning:
                    self.on_warning(f"並行規則「{r.name}」異常: {e}")
            if outcome is RuleRunOutcome.STOPPED or r_ctx.group_removed:
                return
            if r_ctx.triggered:
                self._last_active_rule_id = r.id
                self._rule_completed.add(r.id)
                self._log_exec(r.name, -1, "completed", "completed", rule_id=r.id)
                triggered = True
        if triggered and group.mode == "once":
            self._advance_group_queue()

    def _advance_rule_in_group(self):
        group = self._current_group()
        if group is None:
            return
        nxt = self._rule_in_group_ptr + 1
        while nxt < len(group.rule_ids):
            r = self._rule_map.get(group.rule_ids[nxt])
            if r and r.enabled:
                self._rule_in_group_ptr = nxt
                return
            nxt += 1
        self._on_group_complete(group)

    def _on_group_complete(self, group: RuleGroup):
        completed = self._group_rounds_completed.get(group.id, 0) + 1
        self._group_rounds_completed[group.id] = completed
        self._log(f"群組「{group.name}」第 {completed} 輪完成")
        if group.mode == "once":
            self._advance_group_queue()
        elif group.mode == "repeat":
            if completed >= group.repeat_times:
                self._advance_group_queue()
            else:
                self._rule_in_group_ptr = 0
                if group.between_rounds_sec > 0:
                    if self._verbose:
                        self._log(f"每輪間隔 {group.between_rounds_sec}s")
                    self._stop_event.wait(group.between_rounds_sec)
        else:
            self._rule_in_group_ptr = 0

    def _advance_group_queue(self):
        self._group_queue_idx += 1
        self._rule_in_group_ptr = 0
        while self._group_queue_idx < len(self._active_group_ids):
            g = self._current_group()
            if g and g.enabled:
                return
            self._group_queue_idx += 1
        if self._group_queue_idx >= len(self._active_group_ids):
            has_background = any(r.background and r.enabled for r in self._rules)
            if has_background:
                self._log("所有群組執行完畢，常駐監控持續運行中")
            else:
                self._log("所有選中群組執行完畢，停止")
                self._stop_event.set()

    def _wait_window_recover(self, title: str) -> None:
        """視窗遺失時自動暫停並輪詢等待重現。

        hwnd 在此重置為 None：視窗可能已被關閉重建（同標題新 handle），
        恢復後由 _loop 的延遲解析重新取得，避免對死 hwnd 截圖/輸入靜默失敗。
        """
        log_main(f"視窗「{title}」遺失，自動暫停")
        if self.on_window_lost:
            self.on_window_lost()
        self._pause_event.set()
        self._window_hwnd = None
        while not self._stop_event.is_set():
            if not self._pause_event.is_set():
                break
            if get_window_rect(title) is not None:
                self._pause_event.clear()
                self._log("視窗已重新出現，恢復偵測")
                if self.on_window_recovered:
                    self.on_window_recovered()
                break
            time.sleep(0.5)

    _PERF_LOG_SEC = 60.0

    def _flush_perf_phases(self) -> None:
        """每 _PERF_LOG_SEC 輸出一次逐幀階段平均耗時（0 = 不輸出），供實機定位慢幀。"""
        now = time.monotonic()
        if self._phase_frames == 0 or self._phase_since == 0.0:
            self._phase_since = now
            return
        span = now - self._phase_since
        if span < self._PERF_LOG_SEC:
            return
        s = self._phase_sums
        n = self._phase_frames
        rest = s["total"] - s["prewarm"] - s["background"] - s["groups"]
        self._log(
            f"[perf] {span:.0f}s {n}幀: 幀耗={s['iter'] / n:.0f}ms"
            f" (行程CPU={s['cpu'] / n:.0f} 執行緒CPU={s['cpu_thr'] / n:.0f})"
            f" | 前處理={s['pre'] / n:.0f}ms"
            f"(行程CPU={s['pre_cpu'] / n:.0f} 執行緒CPU={s['pre_thr'] / n:.0f}"
            f" 設定={s['pre_set'] / n:.0f} 鎖={s['pre_lock'] / n:.0f}"
            f" 最小化={s['pre_minz'] / n:.0f} 矩形={s['pre_rect'] / n:.0f}"
            f" 前景={s['pre_fg'] / n:.0f})"
            f" 擷取={s['capture'] / n:.0f} 黑幕/差異={s['mid'] / n:.0f}"
            f" 處理={s['total'] / n:.0f}"
            f" | 預熱={s['prewarm'] / n:.0f} 背景={s['background'] / n:.0f}"
            f" 平行群組={s['groups'] / n:.0f} 佇列/其他={rest / n:.0f}"
        )
        for k in self._phase_sums:
            self._phase_sums[k] = 0.0
        self._phase_frames = 0
        self._phase_since = now

    _CAPTURE_TIMEOUT_SEC = 0.5
    _CAPTURE_TIMEOUT_LOG_SEC = 5.0

    def _capture(self, mode: str, title: str, hwnd=None, rect=None, timeout=None, fresh=False):
        """Capture without letting a stuck PrintWindow freeze the main loop."""
        if mode == "pynput":
            return capture_frame(mode, title, hwnd=hwnd, rect=rect)
        worker = getattr(self, "_capture_worker", None)
        if worker is None:
            worker = _capture_pipeline.TimedCapture()
            self._capture_worker = worker
        timeout = self._CAPTURE_TIMEOUT_SEC if timeout is None else timeout
        img, timed_out = worker.capture(
            mode, title, hwnd=hwnd, rect=rect, timeout=timeout, fresh=fresh
        )
        if timed_out:
            now = time.monotonic()
            if (
                now - getattr(self, "_last_capture_timeout_log", 0.0)
                >= self._CAPTURE_TIMEOUT_LOG_SEC
            ):
                self._last_capture_timeout_log = now
                self._log(f"擷取逾時（超過 {timeout:.1f} 秒），跳過本幀")
        return img

    def _loop(self):
        iteration = 0
        try:
            while not self._stop_event.is_set():
                iteration += 1
                loop_start = time.monotonic()
                loop_cpu_start = time.process_time()
                loop_thr_start = time.thread_time()
                # 讀取掃描間隔設定（允許即時生效）
                self._interval = max(
                    self._config_store.get("scan_interval_ms") / 1000.0,
                    _MIN_INTERVAL_SEC,
                )
                ph_int = time.monotonic()
                try:
                    if self._pause_event.is_set():
                        self._stop_event.wait(0.1)
                        self._perf.record_frame()
                        continue

                    with self._window_lock:
                        title = self._window_title
                    ph_lock = time.monotonic()
                    if self._window_hwnd is None:
                        with self._window_lock:
                            self._window_hwnd = get_window_hwnd_orig(title)
                    if self._window_hwnd and is_window_minimized(self._window_hwnd):
                        self._reset_black_state()
                        self._perf.record_frame()
                        self._stop_event.wait(self._interval)
                        continue
                    ph_minz = time.monotonic()
                    rect = (
                        get_window_rect_hwnd(self._window_hwnd)
                        if self._window_hwnd
                        else get_window_rect(title)
                    )
                    ph_rect = time.monotonic()
                    if rect is None:
                        self._reset_black_state()
                        self._wait_window_recover(title)
                        self._perf.record_frame()
                        continue

                    if self._window_hwnd is None:
                        with self._window_lock:
                            self._window_hwnd = get_window_hwnd_orig(self._window_title)
                    if (
                        self._foreground_only
                        and self._window_hwnd
                        and not is_window_foreground(self._window_hwnd)
                        and self._config_store.get("interaction_mode") in (None, "pynput")
                    ):
                        self._perf.record_frame()
                        self._stop_event.wait(self._interval)
                        continue
                    mode = self._config_store.get("interaction_mode")
                    phase_pre_ms = (time.monotonic() - loop_start) * 1000
                    phase_pre_cpu_ms = (time.process_time() - loop_cpu_start) * 1000
                    phase_pre_thr_ms = (time.thread_time() - loop_thr_start) * 1000
                    self._phase_sums["pre_set"] += (ph_int - loop_start) * 1000
                    self._phase_sums["pre_lock"] += (ph_lock - ph_int) * 1000
                    self._phase_sums["pre_minz"] += (ph_minz - ph_lock) * 1000
                    self._phase_sums["pre_rect"] += (ph_rect - ph_minz) * 1000
                    self._phase_sums["pre_fg"] += (time.monotonic() - ph_rect) * 1000
                    cap_started = time.monotonic()
                    img = self._capture(mode, self._window_title, hwnd=self._window_hwnd, rect=rect)
                    phase_capture_ms = (time.monotonic() - cap_started) * 1000
                    if img is None:
                        self._reset_black_state()
                        if iteration % 30 == 0:
                            self._log(f"所有截圖方式皆失敗: {title}")
                        self._perf.record_frame()
                        continue

                    if self._check_black_frame(img, mode != "pynput"):
                        self._perf.record_frame()
                        self._stop_event.wait(self._interval)
                        continue

                    prev = self._prev_frame
                    self._prev_frame = img

                    if prev is not None and prev.shape == img.shape:
                        diff = cv2.absdiff(prev[::8, ::8], img[::8, ::8])
                        change_ratio = np.mean(diff) / 255.0
                        self._frame_diff_ratio = change_ratio
                        if change_ratio < 0.02 and not self._should_process_static_frame():
                            if iteration % 30 == 0:
                                self._log(f"畫面無變化 ({change_ratio:.4f})，跳過 OCR")
                            if iteration % 10 == 0 and self.on_info:
                                self.on_info("畫面靜止，等待變化")
                            self._perf.record_frame()
                            self._stop_event.wait(self._interval)
                            continue
                    else:
                        self._frame_diff_ratio = 1.0

                    t2 = time.monotonic()
                    self._frame_waited_ms = 0.0
                    self._verify_blocked_ms = 0.0
                    phase_mid_ms = (t2 - cap_started - phase_capture_ms / 1000.0) * 1000
                    self._process_rules(img, rect)
                    t3 = time.monotonic()

                    ocr_ms = (t3 - t2) * 1000
                    loop_elapsed = (time.monotonic() - loop_start) * 1000
                    loop_cpu_ms = (time.process_time() - loop_cpu_start) * 1000
                    loop_thr_ms = (time.thread_time() - loop_thr_start) * 1000
                    self._perf.record_frame(ocr_ms=ocr_ms, loop_ms=loop_elapsed)
                    self._phase_sums["total"] += ocr_ms
                    self._phase_sums["capture"] += phase_capture_ms
                    self._phase_sums["pre"] += phase_pre_ms
                    self._phase_sums["pre_cpu"] += phase_pre_cpu_ms
                    self._phase_sums["pre_thr"] += phase_pre_thr_ms
                    self._phase_sums["cpu"] += loop_cpu_ms
                    self._phase_sums["cpu_thr"] += loop_thr_ms
                    self._phase_sums["mid"] += phase_mid_ms
                    self._phase_sums["iter"] += loop_elapsed
                    self._phase_frames += 1
                    self._flush_perf_phases()

                    # 過慢判定：扣除刻意等待（wait/動作後延遲）與驗證阻塞——
                    # 驗證等待是故意的，只記錄不告警，避免重蹈 verify 誤報
                    detect_elapsed = loop_elapsed - self._frame_waited_ms - self._verify_blocked_ms
                    if detect_elapsed > 2000:
                        if not self._slow_loop_warned:
                            self._slow_loop_warned = True
                            profile = self._frame_ocr_profile
                            max_rect = profile["max_rect"]
                            max_roi = (
                                f"{max_rect[2]}x{max_rect[3]}@{max_rect[0]},{max_rect[1]}"
                                if max_rect
                                else "none"
                            )
                            self._log(
                                f"偵測循環過慢: {detect_elapsed:.0f}ms"
                                f" (前處理={phase_pre_ms:.0f}ms、擷取={phase_capture_ms:.0f}ms、"
                                f"黑幕/差異={phase_mid_ms:.0f}ms、處理={ocr_ms:.0f}ms；"
                                f"本幀CPU={loop_cpu_ms:.0f}ms/執行緒CPU={loop_thr_ms:.0f}ms；"
                                f"驗證阻塞={self._verify_blocked_ms:.0f}ms、"
                                f"刻意等待={self._frame_waited_ms:.0f}ms 已排除；"
                                f"OCR診斷: recognize={profile['calls']}次/{profile['ms']:.0f}ms，"
                                f"ROI像素={profile['pixels']}，最大ROI={max_roi}，"
                                f"快取重用={self._ocr_cache_hits - self._frame_cache_hits_before}，"
                                f"預熱={self._frame_prewarm_ms:.0f}ms)"
                            )
                            if self.on_warning:
                                self.on_warning(
                                    f"偵測執行太慢：本次花費{detect_elapsed:.0f} 毫秒"
                                    "（已排除驗證等待與刻意等待，超過 2 秒）。"
                                    "畫面更新有明顯延遲？建議縮小偵測範圍或減少偵測規則。"
                                )
                    else:
                        self._slow_loop_warned = False

                except Exception as e:
                    self._logger.exception("主循環異常: %s", e)
                    if self.on_error:
                        self.on_error(f"主循環異常: {e}")

                if self._pause_event.is_set():
                    continue

                self._stop_event.wait(self._interval)
        finally:
            # ponytail: pool 只在 loop 執行緒使用，由擁有者在此關閉，
            # 避免 stop()（GUI 執行緒）在 loop 仍 submit 時 shutdown 造成競態崩潰。
            if self._prematch_pool is not None:
                self._prematch_pool.shutdown(wait=False)
                self._prematch_pool = None
            worker = getattr(self, "_capture_worker", None)
            if worker is not None:
                worker.close()
            if self.on_finished:
                self.on_finished()

    def start(self) -> None:
        self._started_at = time.monotonic()
        log_main(f"循環開始，目標視窗「{self._window_title}」，{len(self._rules)} 條規則待命")
        self._execution_log.clear()
        self._last_exec_log.clear()
        self._rule_completed.clear()
        self._last_completed_log.clear()
        # 通知去重鎖存屬於「本次執行」的狀態：每次啟動都是新的觀察期，
        # 舊的「已通知」記錄不得抑制本次啟動後的首次命中
        # （GUI 每次啟動都是新的 MainLoop 實例，此處讓同一實例重啟的行為一致）。
        self._notified_conditions.clear()
        # UX3-07：每次啟動都是新的觀察期，上一輪的执行目標不得留到新一輪。
        self._current_target = None
        self._reset_black_state()
        self._frame_count = 0
        for k in self._phase_sums:
            self._phase_sums[k] = 0.0
        self._phase_frames = 0
        self._phase_since = 0.0
        self._stop_event.clear()
        self._pause_event.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        elapsed = time.monotonic() - self._started_at if self._started_at else 0.0
        frames = self._frame_count
        avg_ms = (elapsed * 1000 / frames) if frames else 0.0
        log_main(
            f"循環停止：執行 {elapsed:.0f} 秒，幀數 {frames}（平均 {avg_ms:.0f}ms/幀），"
            f"點擊 {self._perf.get_total_clicks()} 次，規則 {len(self._rules)} 條"
        )
        self._stop_event.set()
        worker = getattr(self, "_capture_worker", None)
        if worker is not None:
            worker.close()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=0.5)
        # UX3-07-F1：停止後不得殘留舊的執行目標（不靠 GUI 把 _loop 設 None 來掩蓋）。
        # 放在 join 之後：_run_rule 的迴圈每次寫入前都會先檢查 _stop_event，
        # 停止旗標一設定就不再寫入，因此 join 後清除即為最終狀態。
        self._current_target = None
        self._perf.stop()
        _bg_input.detach()

    def pause(self) -> None:
        log_main("循環暫停")
        self._pause_event.set()

    def resume(self) -> None:
        log_main("循環恢復")
        self._pause_event.clear()

    @property
    def is_running(self) -> bool:
        return (
            self._thread is not None and self._thread.is_alive() and not self._stop_event.is_set()
        )

    @property
    def is_paused(self) -> bool:
        return self._pause_event.is_set()

    def reload_rules(self) -> None:
        with self._rules_lock:
            self._load_rules()
            self._last_exec_log.clear()
            self._last_completed_log.clear()

    def set_active_groups(self, group_ids: list[str]):
        self._active_group_ids = list(group_ids)
        self._group_queue_idx = 0
        self._rule_in_group_ptr = 0
        self._last_exec_log.clear()
        while self._group_queue_idx < len(self._active_group_ids):
            g = self._current_group()
            if g and g.enabled:
                return
            self._group_queue_idx += 1

    def set_window(self, title: str) -> bool:
        with self._window_lock:
            if get_window_rect(title) is None:
                return False
            self._window_title = title
            self._window_hwnd = get_window_hwnd_orig(title)
            self._dpi_scale = get_dpi_scaling_factor(self._window_hwnd)
            self._tracking_hwnd = self._window_hwnd
            self._frame_chrome = None
            self._frame_client_size = None
            self._reset_black_state()
            return True

    def set_tool_hwnd(self, hwnd: int) -> None:
        self._tool_hwnd = hwnd

    def _is_tool_foreground(self) -> bool:
        if not self._tool_hwnd:
            return False
        try:
            import ctypes

            # 後台模式（frida）不依賴前景焦點，工具在前景不影響操作，不需此保護；
            # hybrid 依賴前景物理輸入，必須保留保護（避免使用者操作本工具時被搶焦點）
            mode = self._config_store.get("interaction_mode")
            if mode == "frida":
                return False
            return ctypes.windll.user32.GetForegroundWindow() == self._tool_hwnd
        except Exception:
            return False

    @property
    def perf_monitor(self) -> PerformanceMonitor:
        return self._perf

    def _on_rate_limit_exceeded(self):
        self._pause_event.set()
        msg = "全域速率限制違規次數過多，已自動暫停偵測"
        self._log(msg)
        if self.on_error:
            self.on_error(msg)

    def _on_cpu_warn(self, pct: float):
        msg = f"工具 CPU 使用率過高 ({pct:.0f}%)，建議框選偵測區域或開啟省電模式"
        self._log(msg)
        if self.on_resource_warning:
            self.on_resource_warning(msg)

    def _on_memory_warn(self, mb: float):
        msg = f"記憶體使用量過高 ({mb:.0f} MB)，請注意系統負載"
        self._log(msg)
        if self.on_resource_warning:
            self.on_resource_warning(msg)

    def get_perf_stats(self) -> dict:
        return self._perf.get_stats()

    def get_active_group_ids(self) -> list[str]:
        """目前啟用中的群組 id（notify on_fail 移除後的剩餘群組），供 GUI 切模式後原群組重啟。"""
        return list(self._active_group_ids)

    def get_rules_status(self) -> list[dict]:
        with self._rules_lock:
            current_rule_id = self._last_active_rule_id
            active_group_ids = set(self._active_group_ids)
            group = self._current_group()
            current_group_id = group.id if group else None
            return [
                {
                    "id": r.id,
                    "name": r.name,
                    "enabled": r.enabled,
                    "background": r.background,
                    "quiet": r.quiet,
                    "pointer": r.id == current_rule_id,
                    "failed": any(k.startswith(f"{r.id}:") for k in self._fail_since),
                    "group_done": (
                        r.id not in (group.rule_ids if group else [])
                        and not r.background
                        and current_group_id is not None
                        and current_group_id not in active_group_ids
                    ),
                }
                for r in self._rules
            ]

    def get_execution_target(self) -> dict | None:
        """目前實際評估中的規則（UX3-07：狀態列「在跑什麼」）。

        與 _last_active_rule_id 不同：那是「最後觸發」的規則，而等待條件的
        規則不會觸發，只看 pointer 會以為程式沒在跑。這裡回的是本幀真正被
        評估到的規則與步驟序號，才能回答「為什麼沒反應」。

        沒有正在評估的規則時回 None（停止後、啟動前皆為 None）。
        """
        target = self._current_target
        if target is None:
            return None
        rule_id, step_idx = target
        with self._rules_lock:
            rule = self._rule_map.get(rule_id)
            groups = list(self._groups)
        if rule is None:
            return None
        group = next((g for g in groups if rule_id in (g.rule_ids or [])), None)
        return {
            "rule_id": rule_id,
            "rule_name": rule.name,
            "group_id": group.id if group else None,
            "group_name": group_display_name(group) if group else "",
            "step_idx": step_idx,
            "step_total": len(rule.steps),
        }


if __name__ == "__main__":
    print("=== Rule Pointer Self-Check ===\n")

    # ── Test 1: StepResult dataclass ──
    sr = StepResult("continue")
    assert sr.action == "continue"
    assert sr.step_index == -1
    sr2 = StepResult("stop")
    assert sr2.action == "stop"
    sr3 = StepResult("jump_step", step_index=4)
    assert sr3.action == "jump_step"
    assert sr3.step_index == 4
    print("  [OK] StepResult dataclass")

    # ── Test 2: StepContext dataclass ──
    ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    assert ctx.matched_text is None
    ocr = OcrResult(text="test", x=0, y=0, w=10, h=10, confidence=0.9)
    ctx.matched_text = ocr
    assert ctx.matched_text.text == "test"
    print("  [OK] StepContext dataclass")

    # ── Test 3: _to_screen_coords ──
    ml = MainLoop.__new__(MainLoop)
    ml._rules_path = ""
    ml._window_title = "測試視窗"
    ml._window_hwnd = None
    ml._dpi_scale = 1.0
    ml._interval = 0.5
    ml._rule_pointer = 0
    ml._rules = []
    ml._groups = []
    ml._active_group_ids = []
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._rule_map = {}
    ml._group_rounds_completed = {}
    ml._fail_since = {}
    ml._rules_lock = threading.RLock()
    ml._window_lock = threading.RLock()
    ml._process_counter = 0
    ml._init_preflight_state()  # 與 __init__ / conftest fixture 同一來源，避免欄位漂移
    ml._rules_dirty = False
    ml._tracking_hwnd = None
    ml._tool_hwnd = None
    ml._verbose = False
    ml._prev_frame = None
    ml._frame_diff_ratio = 0.0
    ml._has_detect_rules = False
    ml._frame_ocr_cache = {}
    ml._ocr_cache_hits = 0
    ml._xframe_ocr_cache = OrderedDict()
    ml._xframe_ocr_cache_max = 64
    ml._tmpl_cache = OrderedDict()
    ml._tmpl_cache_max = 64
    ml._execution_log = deque(maxlen=50)
    ml._quiet_names = set()
    ml._last_exec_log = {}
    ml._frame_count = 0
    ml._phase_sums = dict.fromkeys(
        (
            "iter",
            "cpu",
            "cpu_thr",
            "capture",
            "pre",
            "pre_cpu",
            "pre_thr",
            "pre_set",
            "pre_lock",
            "pre_minz",
            "pre_rect",
            "pre_fg",
            "mid",
            "total",
            "prewarm",
            "background",
            "groups",
        ),
        0.0,
    )
    ml._phase_frames = 0
    ml._phase_since = 0.0
    ml._notified_conditions = set()
    ml._rule_completed = set()
    ml._last_completed_log = {}
    ml._action_log_ts = {}
    ml._match_image_warn_counter = {}
    ml._detect_warn_counter = {}
    ml._sum_warn_counter = {}
    ml._sum_candidate = {}
    ml._last_sum_report = {}
    ml._sum_active_rule = None
    ml._sum_seen = None
    ml._sum_gate_wait = {}
    ml._last_active_rule_id = None
    ml._frame_waited_ms = 0.0
    ml._reset_black_state()
    ml._slow_loop_warned = False
    ml._obs_mismatch_total = 0
    ml._obs_checked_total = 0
    ml._obs_last_diff_log = {}
    ml._logger = logging.getLogger("main_loop_test")
    ml._logger.setLevel(logging.INFO)
    ml._logger.handlers.clear()
    ml._test_handler = logging.FileHandler(
        Path(__file__).resolve().parent.parent / "logs" / "test.log", encoding="utf-8"
    )
    ml._logger.addHandler(ml._test_handler)
    ml._logger.handler = ml._test_handler
    ml._stop_event = threading.Event()
    ml._pause_event = threading.Event()
    ml._perf = _perf.PerformanceMonitor()
    ml.on_error = None
    ml.on_warning = None
    ml.on_info = None
    ml.on_window_lost = None
    ml.on_sum = None
    ml.on_sum_hide = None
    ml._config_store = type(
        "FakeConfigStore",
        (),
        {"get": lambda self, key="interaction_mode": "pynput"},
    )()
    sx, sy = ml._to_screen_coords({"x": 100, "y": 200, "w": 800, "h": 600}, 50, 60)
    assert sx == 150 and sy == 260, f"expected (150, 260), got ({sx}, {sy})"
    center = _client_center_offset({"x": 100, "y": 200, "w": 800, "h": 600}, (108, 230), (780, 540))
    assert center == (398, 300), f"expected client center (398, 300), got {center}"
    print("  [OK] _to_screen_coords")

    # ── Test 4: _run_step dispatcher coverage ──
    test_rule = Rule(id="rule_dispatch", name="分派測試", enabled=True, steps=[])
    for hn in [
        "detect",
        "click",
        "key",
        "wait",
        "jump",
        "drag",
        "scroll",
        "match_image",
        "compare",
        "sum",
        "notify",
    ]:
        step = _rule.Step(type=hn, params={})
        result = ml._run_step(step, ctx, test_rule)
        assert isinstance(result, StepResult), f"{hn} should return StepResult"
    # Unknown type → stop
    unknown_step = _rule.Step(type="nonexistent", params={})
    result = ml._run_step(unknown_step, ctx, test_rule)
    assert result.action == "stop", "unknown step type should return stop"
    print("  [OK] _run_step dispatcher covers all types")

    # ── Test 5: _handle_jump with group restriction ──
    ml._rules = [
        Rule(id="rule_a", name="A", enabled=True, steps=[]),
        Rule(id="rule_b", name="B", enabled=True, steps=[]),
        Rule(id="rule_c", name="C", enabled=True, steps=[]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(id="g1", name="G1", rule_ids=["rule_a", "rule_b"]),
    ]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    # jump to rule_b within same group → success
    result = ml._handle_jump({"rule_id": "rule_b"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 1
    # jump to rule_c outside group → rejected
    ml._rule_in_group_ptr = 0
    result = ml._handle_jump({"rule_id": "rule_c"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 0, "cross-group jump should be rejected"
    # jump to nonexistent → rejected
    result = ml._handle_jump({"rule_id": "ghost"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 0
    print("  [OK] _handle_jump with group restriction")

    # ── Test 6: _handle_detect returns stop when text empty ──
    result = ml._handle_detect({"text": "", "roi": None}, ctx, test_rule)
    assert result.action == "stop", "empty text should stop"
    print("  [OK] _handle_detect empty text")

    # ── Test 7: _handle_click missing matched_text ──
    ctx.matched_text = None
    result = ml._handle_click({"target": "text_center"}, ctx, test_rule)
    assert result.action == "stop", "click text_center without matched_text should stop"
    print("  [OK] _handle_click text_center without match")

    # ── Test 8: _handle_on_fail actions ──
    result = ml._handle_on_fail({"on_fail": "stop"}, ctx, test_rule)
    assert result.action == "stop", "on_fail stop should return stop"

    mock_called = []
    _orig_k = _input_mod.send_key
    # E2-A2：send_key 現在會多帶一個 cancel 參數（_stop_event），自檢需接受新簽章。
    _input_mod.send_key = lambda *a, **k: mock_called.append(a[0]) or True  # type: ignore[assignment]
    result = ml._handle_on_fail({"on_fail": {"action": "key", "key": "Escape"}}, ctx, test_rule)
    _input_mod.send_key = _orig_k
    assert result.action == "continue", "on_fail key should return continue"
    assert ctx.on_fail_fired, "on_fail key should set on_fail_fired"
    assert mock_called == ["Escape"], f"on_fail key should send Escape, got {mock_called}"
    print("  [OK] _handle_on_fail (stop/key)")

    # ── Test 9: _handle_on_fail notify action ──
    ctx.triggered = False
    ml._stop_event.clear()
    ml._active_group_ids = ["group_A", "group_B", "group_C"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [
        RuleGroup(id="group_A", name="A", rule_ids=[]),
        RuleGroup(id="group_B", name="B", rule_ids=[]),
        RuleGroup(id="group_C", name="C", rule_ids=[]),
    ]
    notify_result = ml._handle_on_fail(
        {
            "on_fail": {
                "action": "notify",
                "message": "測試通知",
                "stop_groups": ["group_A", "group_B"],
            }
        },
        ctx,
        test_rule,
    )
    assert notify_result.action == "stop", "notify should return stop"
    assert not ctx.triggered, "notify should NOT set triggered when current group is stopped"
    assert "group_A" not in ml._active_group_ids, "group_A should be removed"
    assert "group_B" not in ml._active_group_ids, "group_B should be removed"
    assert "group_C" in ml._active_group_ids, "group_C should remain"
    assert ml._group_queue_idx == 0, "should NOT advance queue, index shift works naturally"
    assert ml._rule_in_group_ptr == 0, "should reset pointer for the new group"
    assert not ml._stop_event.is_set(), "group_C remains, should not stop"
    print("  [OK] _handle_on_fail notify (stop_groups)")

    # ── Test 9b: notify without stop_groups (current group only) ──
    ml._active_group_ids = ["group_X", "group_Y"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [
        RuleGroup(id="group_X", name="X", rule_ids=[]),
        RuleGroup(id="group_Y", name="Y", rule_ids=[]),
    ]
    ctx.triggered = False
    notify_result = ml._handle_on_fail(
        {"on_fail": {"action": "notify", "message": "單組停止"}}, ctx, test_rule
    )
    assert notify_result.action == "stop"
    assert not ctx.triggered, "should NOT set triggered when current group is removed"
    assert "group_X" not in ml._active_group_ids, "current group should be removed"
    assert "group_Y" in ml._active_group_ids, "other groups remain"
    assert not ml._stop_event.is_set(), "group_Y remains"
    print("  [OK] _handle_on_fail notify (current group only)")

    # ── Test 9c: notify stop_groups does NOT include current group ──
    ml._active_group_ids = ["group_P", "group_Q"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._groups = [
        RuleGroup(id="group_P", name="P", rule_ids=[]),
        RuleGroup(id="group_Q", name="Q", rule_ids=[]),
    ]
    ctx.triggered = False
    notify_result = ml._handle_on_fail(
        {"on_fail": {"action": "notify", "stop_groups": ["group_Q"], "message": "stop Q"}},
        ctx,
        test_rule,
    )
    assert notify_result.action == "stop"
    assert ctx.triggered, "should set triggered when current group is NOT removed"
    assert "group_P" in ml._active_group_ids, "current group P remains"
    assert "group_Q" not in ml._active_group_ids, "group Q removed"
    assert not ml._stop_event.is_set(), "group_P remains"
    print("  [OK] _handle_on_fail notify (current group not stopped)")

    # ── Test 10: _process_rules advances through group ──
    ml._stop_event.clear()
    ml._rules = [
        Rule(
            id="r0",
            name="規則0",
            enabled=True,
            steps=[
                _rule.Step(type="wait", params={"ms": 0}),
            ],
        ),
        Rule(
            id="r1",
            name="規則1",
            enabled=True,
            steps=[
                _rule.Step(type="wait", params={"ms": 0}),
            ],
        ),
        Rule(
            id="r_bg",
            name="背景",
            enabled=True,
            background=True,
            steps=[
                _rule.Step(type="wait", params={"ms": 0}),
            ],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r0", "r1"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    ml._process_rules(img, rect)
    assert ml._rule_in_group_ptr == 0, (
        f"wait-only rule should NOT advance (trigger=False), got {ml._rule_in_group_ptr}"
    )
    print("  [OK] wait-only rule does not advance without trigger")

    # ── Test 11: disabled rule is skipped via _advance_rule_in_group ──
    ml._rules = [
        Rule(
            id="r0",
            name="規則0",
            enabled=False,
            steps=[
                _rule.Step(type="wait", params={"ms": 0}),
            ],
        ),
        Rule(
            id="r1",
            name="規則1",
            enabled=True,
            steps=[
                _rule.Step(type="wait", params={"ms": 0}),
            ],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r0", "r1"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    ml._process_rules(img, rect)
    assert ml._rule_in_group_ptr == 1, "should skip disabled r0"
    print("  [OK] _process_rules skips disabled rule")

    # ── Test 12: _should_process_static_frame (group-based) ──
    ml._rules = [
        Rule(
            id="r_detect",
            name="有detect",
            enabled=True,
            steps=[
                _rule.Step(type="detect", params={"text": "hi"}),
            ],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r_detect"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    ml._update_has_detect()
    assert ml._should_process_static_frame(), "rule with detect should process static frame"

    ml._rules = [
        Rule(
            id="r_no_detect",
            name="無detect",
            enabled=True,
            steps=[
                _rule.Step(type="wait", params={"ms": 100}),
            ],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r_no_detect"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    ml._update_has_detect()
    assert not ml._should_process_static_frame(), (
        "rule without detect should NOT process static frame"
    )

    ml._rules = [
        Rule(
            id="r_disabled",
            name="禁用",
            enabled=False,
            steps=[
                _rule.Step(type="detect", params={"text": "hi"}),
            ],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", rule_ids=["r_disabled"])]
    ml.set_active_groups(["g1"])
    ml._rule_in_group_ptr = 0
    ml._update_has_detect()
    assert not ml._should_process_static_frame(), "disabled rule should NOT process static frame"
    print("  [OK] _should_process_static_frame logic (group-based)")

    # ── Test 13: _handle_wait interrupt by stop event ──
    interrupted = []
    ml._stop_event.set()
    result = ml._handle_wait({"ms": 10000}, ctx, test_rule)
    ml._stop_event.clear()
    assert result.action == "stop", "wait should be interrupted by stop event"
    print("  [OK] _handle_wait stop-event interrupt")

    # ── Test 14: _handle_match_image ──
    import tempfile as _tf

    import cv2 as _cv2

    _mi_img = np.zeros((100, 100, 3), dtype=np.uint8)
    _cv2.rectangle(_mi_img, (10, 10), (30, 30), (180, 200, 220), -1)
    _cv2.rectangle(_mi_img, (15, 15), (25, 25), (50, 60, 70), -1)
    _mi_tpl = _mi_img[10:31, 10:31].copy()
    _mi_tmp = _tf.NamedTemporaryFile(suffix=".png", delete=False)
    _mi_tmp.close()
    _cv2.imwrite(_mi_tmp.name, _mi_tpl)
    _mi_ctx = StepContext(img=_mi_img, rect={"x": 0, "y": 0, "w": 100, "h": 100})
    result = ml._handle_match_image(
        {"template": _mi_tmp.name, "threshold": 0.5}, _mi_ctx, test_rule
    )
    assert result.action == "continue", f"match_image should continue, got {result.action}"
    assert _mi_ctx.matched_text is not None
    assert _mi_ctx.matched_text.center_x == 10 + 21 // 2
    # no match case
    _blank = np.zeros((100, 100, 3), dtype=np.uint8)
    _blank_ctx = StepContext(img=_blank, rect=_mi_ctx.rect)
    result2 = ml._handle_match_image(
        {"template": _mi_tmp.name, "threshold": 0.8}, _blank_ctx, test_rule
    )
    assert result2.action == "stop", "no match should stop"
    # empty template
    result3 = ml._handle_match_image({"template": ""}, _mi_ctx, test_rule)
    assert result3.action == "stop", "empty template should stop"
    # template_data path (base64)
    _mi_ctx2 = StepContext(img=_mi_img, rect={"x": 0, "y": 0, "w": 100, "h": 100})
    _b64_data = img_to_b64(_mi_tpl)
    result4 = ml._handle_match_image(
        {"template_data": _b64_data, "threshold": 0.5}, _mi_ctx2, test_rule
    )
    assert result4.action == "continue", f"base64 match should continue, got {result4.action}"
    assert _mi_ctx2.matched_text.center_x == 10 + 21 // 2
    # on_fail=skip (no match → jump_step)
    _skip_ctx = StepContext(img=_blank, rect=_mi_ctx.rect)
    result5 = ml._handle_match_image(
        {"template": _mi_tmp.name, "threshold": 0.8, "on_fail": {"action": "skip", "skip_to": 5}},
        _skip_ctx,
        test_rule,
    )
    assert result5.action == "jump_step", f"on_fail skip should jump, got {result5.action}"
    assert result5.step_index == 5
    Path(_mi_tmp.name).unlink(missing_ok=True)
    print("  [OK] _handle_match_image")

    # ── Test 15: _handle_on_fail skip action ──
    _skip_result = ml._handle_on_fail({"on_fail": {"action": "skip", "skip_to": 3}}, ctx, test_rule)
    assert _skip_result.action == "jump_step"
    assert _skip_result.step_index == 3
    _stop_result = ml._handle_on_fail({"on_fail": "stop"}, ctx, test_rule)
    assert _stop_result.action == "stop"
    _key_result = ml._handle_on_fail({"on_fail": {"action": "key", "key": "F5"}}, ctx, test_rule)
    assert _key_result.action == "continue"
    print("  [OK] _handle_on_fail skip")

    # ── Test 16: Single group once mode finishes and stops (via _advance_rule_in_group) ──
    ml._rules = [
        Rule(id="r1", name="R1", enabled=True, steps=[_rule.Step(type="wait", params={"ms": 0})]),
        Rule(id="r2", name="R2", enabled=True, steps=[_rule.Step(type="wait", params={"ms": 0})]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", mode="once", rule_ids=["r1", "r2"])]
    ml.set_active_groups(["g1"])
    ml._group_rounds_completed.clear()
    ml._stop_event.clear()
    ml._rule_in_group_ptr = 0
    # simulate r1 triggered → advance
    ml._advance_rule_in_group()
    assert ml._rule_in_group_ptr == 1, f"expected ptr 1, got {ml._rule_in_group_ptr}"
    assert not ml._stop_event.is_set()
    # simulate r2 triggered → group complete → advance_group_queue → stop
    ml._advance_rule_in_group()
    assert ml._group_queue_idx == 1, f"expected queue idx 1, got {ml._group_queue_idx}"
    assert ml._stop_event.is_set(), "once mode should stop after group done"
    print("  [OK] Single group once mode stops after completion")

    # ── Test 17: Multiple groups execute sequentially ──
    ml._groups = [
        RuleGroup(id="ga", name="Group A", mode="once", rule_ids=["r1"]),
        RuleGroup(id="gb", name="Group B", mode="once", rule_ids=["r2"]),
    ]
    ml.set_active_groups(["ga", "gb"])
    ml._group_rounds_completed.clear()
    ml._stop_event.clear()
    ml._rule_in_group_ptr = 0
    assert ml._current_group() is not None
    assert ml._current_group().id == "ga"
    # ga done → advance_group_queue → gb
    ml._advance_group_queue()
    assert ml._group_queue_idx == 1, "ga done → should advance to gb"
    assert ml._current_group().id == "gb"
    assert not ml._stop_event.is_set()
    # gb done → advance_group_queue → stop
    ml._advance_group_queue()
    assert ml._group_queue_idx == 2
    assert ml._stop_event.is_set(), "all groups done → stop"
    print("  [OK] Multiple groups execute sequentially")

    # ── Test 17b: Loop+parallel groups run concurrently ──
    # Both groups have a trigger-on-first-frame detect step and loop+parallel mode.
    # _process_rules must run both groups' rules each frame.
    ml._groups = [
        RuleGroup(id="gp1", name="P1", mode="loop", order="parallel", rule_ids=["ra", "rb"]),
        RuleGroup(id="gp2", name="P2", mode="loop", order="parallel", rule_ids=["rc", "rd"]),
    ]
    ml._rules = [
        Rule(id="ra", name="A", enabled=True, steps=[_rule.Step(type="wait", params={"ms": 0})]),
        Rule(id="rb", name="B", enabled=True, steps=[_rule.Step(type="wait", params={"ms": 0})]),
        Rule(id="rc", name="C", enabled=True, steps=[_rule.Step(type="wait", params={"ms": 0})]),
        Rule(id="rd", name="D", enabled=True, steps=[_rule.Step(type="wait", params={"ms": 0})]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._active_group_ids = ["gp1", "gp2"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    # Both groups run in one _process_rules call — no crash, both groups remain active
    n_ok = 0
    for _ in range(10):
        ml._process_rules(img, rect)
        n_ok += 1
    assert "gp1" in ml._active_group_ids, "loop+parallel group gp1 must remain active"
    assert "gp2" in ml._active_group_ids, "loop+parallel group gp2 must remain active"
    # Sequential groups after loop+parallel must still work
    ml._groups.append(RuleGroup(id="g_once", name="Once", mode="once", rule_ids=["ra"]))
    ml._active_group_ids = ["gp1", "gp2", "g_once"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._group_rounds_completed.clear()
    ml._process_rules(img, rect)
    # _current_group should skip past loop+parallel groups and point to g_once
    # (loop+parallel groups run in the new preamble, not the queue)
    current = ml._current_group()
    assert current and current.id == "g_once", (
        f"queue should point to first non-loop-parallel group, got {current.id if current else None}"
    )
    print("  [OK] Loop+parallel groups run concurrently with queue groups")

    # ── Test 18: Jump within same group succeeds ──
    ml._rules = [
        Rule(
            id="j1",
            name="J1",
            enabled=True,
            steps=[
                _rule.Step(type="wait", params={"ms": 0}),
            ],
        ),
        Rule(
            id="j2",
            name="J2",
            enabled=True,
            steps=[
                _rule.Step(type="wait", params={"ms": 0}),
            ],
        ),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="gj", name="GJ", rule_ids=["j1", "j2"])]
    ml.set_active_groups(["gj"])
    ml._rule_in_group_ptr = 0
    result = ml._handle_jump({"rule_id": "j2"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 1, "jump within group should advance ptr"
    print("  [OK] Jump within same group succeeds")

    # ── Test 19: Jump across groups returns stop ──
    ml._rules = [
        Rule(
            id="xa",
            name="XA",
            enabled=True,
            steps=[
                _rule.Step(type="wait", params={"ms": 0}),
            ],
        ),
        Rule(id="xb", name="XB", enabled=True, steps=[]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(id="gxa", name="GXA", rule_ids=["xa"]),
        RuleGroup(id="gxb", name="GXB", rule_ids=["xb"]),
    ]
    ml.set_active_groups(["gxa"])
    ml._rule_in_group_ptr = 0
    result = ml._handle_jump({"rule_id": "xb"}, ctx, test_rule)
    assert result.action == "stop"
    assert ml._rule_in_group_ptr == 0, "cross-group jump should be rejected"
    print("  [OK] Jump across groups returns stop")

    ml._test_handler.close()
    (Path(__file__).resolve().parent.parent / "logs" / "test.log").unlink(missing_ok=True)

    # ── Test 20: Background rules prevent stop when groups are done ──
    ml._rules = [
        Rule(
            id="bg1",
            name="常駐",
            enabled=True,
            background=True,
            steps=[_rule.Step(type="wait", params={"ms": 0})],
        ),
        Rule(id="r1", name="R1", enabled=True, steps=[_rule.Step(type="wait", params={"ms": 0})]),
    ]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [RuleGroup(id="g1", name="G1", mode="once", rule_ids=["r1"])]
    ml.set_active_groups(["g1"])
    ml._group_rounds_completed.clear()
    ml._stop_event.clear()
    # point to last rule → advance will exhaust group queue
    ml._rule_in_group_ptr = 0
    ml._group_queue_idx = 0
    ml._advance_rule_in_group()
    assert not ml._stop_event.is_set(), "background rule should prevent stop"
    print("  [OK] Background rule prevents stop after group completion")

    # disable background rule, reset, run again → should stop
    ml._rules[0].enabled = False
    ml._groups = [RuleGroup(id="g1", name="G1", mode="once", rule_ids=["r1"])]
    ml.set_active_groups(["g1"])
    ml._group_rounds_completed.clear()
    ml._stop_event.clear()
    ml._rule_in_group_ptr = 0
    ml._group_queue_idx = 0
    ml._advance_rule_in_group()
    assert ml._stop_event.is_set(), "no background → should stop after group done"
    print("  [OK] No background → stops normally")

    # ── Test 21: _resolve_roi ratio conversion ──
    rect = {"w": 1920, "h": 1080}
    # ratio input → pixel output
    r = ml._resolve_roi({"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.3}, rect)
    assert r == {"x": 192, "y": 216, "w": 960, "h": 324}, f"{r}"
    print("  [OK] _resolve_roi ratio → pixels")

    # all zeros → passthrough
    r = ml._resolve_roi({"x": 0, "y": 0, "w": 0, "h": 0}, rect)
    assert r == {"x": 0, "y": 0, "w": 0, "h": 0}
    print("  [OK] _resolve_roi zero → passthrough")

    # old format pixels → passthrough
    r = ml._resolve_roi({"x": 100, "y": 200, "w": 300, "h": 400}, rect)
    assert r == {"x": 100, "y": 200, "w": 300, "h": 400}
    print("  [OK] _resolve_roi absolute pixels → passthrough")

    # ── Test 22: _resolve_point ratio conversion ──
    px, py = ml._resolve_point(0.5, 0.25, rect)
    assert (px, py) == (960, 270), f"{(px, py)}"
    print("  [OK] _resolve_point ratio → pixels")

    # old format pixels → passthrough
    px, py = ml._resolve_point(123, 456, rect)
    assert (px, py) == (123, 456)
    print("  [OK] _resolve_point absolute → passthrough")

    # ── Test 23: fail_duration_sec prevents subsequent step execution ──
    import time as _time25

    import cv2 as _cv225

    _fd25_tpl = np.zeros((20, 20, 3), dtype=np.uint8)
    _cv225.rectangle(_fd25_tpl, (5, 5), (15, 15), (200, 200, 200), -1)
    _fd25_b64 = img_to_b64(_fd25_tpl)

    _fd25_rule = Rule(
        id="rule_fd25",
        name="FD測試",
        enabled=True,
        steps=[
            _rule.Step(
                type="match_image",
                params={
                    "template": "",
                    "template_data": _fd25_b64,
                    "threshold": 0.99,
                    "on_fail": {
                        "action": "notify",
                        "message": "FD timeout expired",
                        "fail_duration_sec": 5.0,
                    },
                },
            ),
            _rule.Step(
                type="detect",
                params={
                    "text": "不該執行",
                    "match_mode": "fuzzy",
                    "on_fail": "stop",
                },
            ),
        ],
    )

    _fd25_blank = np.zeros((100, 100, 3), dtype=np.uint8)
    _fd25_rect = {"x": 0, "y": 0, "w": 100, "h": 100}
    _fd25_ctx = StepContext(img=_fd25_blank, rect=_fd25_rect)

    _fd25_detect_calls = [0]
    _fd25_orig_ocr = ml._ocr_region

    def _fd25_count_ocr(*a, **kw):
        _fd25_detect_calls[0] += 1
        return []

    ml._ocr_region = _fd25_count_ocr

    _fd25_warn_calls = [0]
    _fd25_orig_warn = ml.on_warning

    def _fd25_count_warn(msg):
        _fd25_warn_calls[0] += 1

    ml.on_warning = _fd25_count_warn

    ml._groups = [RuleGroup(id="fd_dummy", name="FD測試群組", rule_ids=["rule_fd25"])]
    ml._fail_since.clear()
    ml._active_group_ids = ["fd_dummy"]
    ml._group_queue_idx = 0
    ml._stop_event.clear()

    _fd25_key = f"{_fd25_rule.id}:0"

    # First run: match_image fails → _handle_on_fail records fail_since, returns stop → rule stops
    ml._run_rule(_fd25_rule, _fd25_blank, _fd25_rect, _fd25_ctx)

    assert _fd25_detect_calls[0] == 0, (
        f"step 1 (detect) should not execute, got {_fd25_detect_calls[0]} calls"
    )
    assert _fd25_key in ml._fail_since, "fail_since should record key on first failure"
    assert not _fd25_ctx.triggered, "triggered should remain False (action not yet executed)"
    print("  [OK] fail_duration_sec: stop on step 0, step 1 skipped")

    # Second run: fast-forward time past fail_duration
    _fd25_ctx2 = StepContext(img=_fd25_blank, rect=_fd25_rect)
    ml._fail_since[_fd25_key] = _time25.monotonic() - 10.0

    ml._run_rule(_fd25_rule, _fd25_blank, _fd25_rect, _fd25_ctx2)

    assert _fd25_key not in ml._fail_since, "fail_since key should be cleared after duration"
    assert _fd25_warn_calls[0] > 0, "notify action should fire after fail_duration elapsed"
    assert "fd_dummy" not in ml._active_group_ids, "群組應被 notify 移出 active"
    assert ml._stop_event.is_set(), "唯一 active group 被清空且無背景規則，loop 應該停止"
    assert not _fd25_ctx2.triggered, "此路徑下 triggered 不應被設 True"

    ml._ocr_region = _fd25_orig_ocr
    ml.on_warning = _fd25_orig_warn
    ml._stop_event.clear()
    ml._active_group_ids = []
    ml._groups = []
    print("  [OK] fail_duration_sec elapsed → on_fail notify fires")

    # ── Test 25: on_fail advance: fail_duration → force_advance → ptr advance ──
    _adv_time = time
    _adv_rule_A = Rule(
        id="rule_adv_A",
        name="Advance A",
        enabled=True,
        steps=[
            _rule.Step(
                type="detect",
                params={
                    "text": "GHOST",
                    "on_fail": {"action": "advance", "fail_duration_sec": 1.5},
                },
            ),
        ],
    )
    _adv_rule_B = Rule(
        id="rule_adv_B",
        name="Advance B",
        enabled=True,
        steps=[
            _rule.Step(type="wait", params={"ms": 0}),
        ],
    )
    ml._rules = [_adv_rule_A, _adv_rule_B]
    ml._rule_map = {r.id: r for r in ml._rules}
    ml._groups = [
        RuleGroup(id="adv_group", name="ADV", rule_ids=["rule_adv_A", "rule_adv_B"], mode="loop")
    ]
    ml._active_group_ids = ["adv_group"]
    ml._group_queue_idx = 0
    ml._rule_in_group_ptr = 0
    ml._fail_since.clear()
    ml._stop_event.clear()
    _adv_img = np.zeros((100, 100, 3), dtype=np.uint8)
    _adv_rect = {"x": 0, "y": 0, "w": 100, "h": 100}

    # First run: detect fails → enter tolerance, ptr stays at 0
    ml._ocr_region = lambda img, roi: []
    _adv_ctx = StepContext(img=_adv_img, rect=_adv_rect)
    ml._process_rules(_adv_img, _adv_rect)
    _adv_key = "rule_adv_A:0"
    assert _adv_key in ml._fail_since, "advance should record fail_since key on first failure"
    assert ml._rule_in_group_ptr == 0, "ptr should stay at 0 during tolerance"
    print("  [OK] advance: first failure enters tolerance, ptr unchanged")

    # Fast-forward past fail_duration
    ml._fail_since[_adv_key] = _adv_time.monotonic() - 10.0
    ml._process_rules(_adv_img, _adv_rect)
    assert _adv_key not in ml._fail_since, "advance should clear fail_since after tolerance"
    assert ml._rule_in_group_ptr == 1, (
        f"advance should advance ptr to 1, got {ml._rule_in_group_ptr}"
    )
    print("  [OK] advance: after tolerance, force_advance=True → ptr advances to B")

    # Rule B runs (wait step) → triggered=False → ptr stays at 1 (B still)
    assert ml._rule_in_group_ptr == 1, "B should be current rule"

    # When B completes (mode=loop) → reset to 0
    ml._advance_rule_in_group()
    assert ml._rule_in_group_ptr == 0, "loop mode should reset ptr to 0"
    assert _adv_key not in ml._fail_since, "fail_since should be clean after group reset"
    print("  [OK] advance: group loop reset clears ptr and fail_since")

    # Verify A gets fresh tolerance after reset
    ml._process_rules(_adv_img, _adv_rect)
    assert _adv_key in ml._fail_since, "A should get fresh fail_since after reset"
    assert ml._rule_in_group_ptr == 0, "ptr should stay at 0 for fresh tolerance"
    print("  [OK] advance: A gets fresh tolerance after group loop reset")

    ml._active_group_ids = []
    print("  [OK] advance: full lifecycle verified")

    # ── Test 27: Scroll direction WheelLeft → 左 x3 ──
    _scroll_step = _rule.Step(type="scroll", params={"direction": "WheelLeft", "amount": 3})
    _scroll_ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    _scroll_detail = ml._build_ok_detail(_scroll_step, _scroll_ctx)
    assert _scroll_detail == "左 x3", f"expected '左 x3', got '{_scroll_detail}'"
    print("  [OK] Scroll direction WheelLeft → 左 x3")

    # ── Test 28: Stop suppression — rule not completed → logs ──
    # Preflight 會把 text="" 的偵測判為無效（blocked），本組檢查的是 stop 記錄抑制，
    # 與 Preflight 無關，暫時停用以隔離，Test 30 後還原。
    _preflight_backup = ml._preflight_result
    ml._preflight_result = lambda rule, background=False: None
    ml._rules = []
    ml._rule_map = {}
    ml._rule_completed.clear()
    ml._last_completed_log.clear()
    ml._execution_log.clear()
    ml._last_exec_log.clear()
    _sr1 = Rule(
        id="sp1", name="sp1", enabled=True, steps=[_rule.Step(type="detect", params={"text": ""})]
    )
    _simg = np.zeros((100, 100, 3), dtype=np.uint8)
    _srect = {"x": 0, "y": 0, "w": 100, "h": 100}
    ml._run_rule(_sr1, _simg, _srect)
    assert len(ml._execution_log) == 1
    assert ml._execution_log[0]["result"] == "stop"
    print("  [OK] Suppression: not completed → stop logged")

    # ── Test 29: Suppression — completed → first stop suppressed ──
    ml._rule_completed.add(_sr1.id)
    ml._execution_log.clear()
    ml._last_exec_log.clear()
    ml._run_rule(_sr1, _simg, _srect)
    assert len(ml._execution_log) == 0, f"expected 0, got {len(ml._execution_log)}"
    print("  [OK] Suppression: completed → first stop suppressed")

    # ── Test 30: Suppression — completed → second stop logged (flag consumed) ──
    ml._run_rule(_sr1, _simg, _srect)
    assert len(ml._execution_log) == 1
    assert ml._execution_log[0]["result"] == "stop"
    print("  [OK] Suppression: completed → second stop logged again")
    ml._preflight_result = _preflight_backup

    # ── Test 30b: _log sliding-window rate limit ──
    class _Probe(logging.Handler):
        def __init__(self):
            super().__init__()
            self.records: list[str] = []

        def emit(self, record):
            self.records.append(record.getMessage())

    ml._action_log_ts = {}
    _probe = _Probe()
    ml._logger.addHandler(_probe)
    try:
        ml._log("動作A", dedup_key="k1")
        ml._log("動作A", dedup_key="k1")
        assert _probe.records == ["動作A"], f"窗內重複應被丟棄, got {_probe.records}"
        ml._action_log_ts["k1"] = time.monotonic() - 10.0
        ml._log("動作A", dedup_key="k1")
        assert _probe.records.count("動作A") == 2, "超窗後應重新印出"
        ml._log("無去重訊息")
        assert _probe.records.count("無去重訊息") == 1, "無 dedup_key 一律印出"
        ml._log("動作B", dedup_key="k2")
        assert _probe.records.count("動作B") == 1, "不同 key 互不干擾"
    finally:
        ml._logger.removeHandler(_probe)
    print("  [OK] _log sliding-window rate limit")

    # ── Test 31: merged-ROI OCR reuse ──
    _ml_ocr = MainLoop.__new__(MainLoop)
    _ml_ocr._frame_ocr_cache = {}
    _ml_ocr._ocr_cache_hits = 0
    _ml_ocr._frame_ocr_profile = {
        "calls": 0,
        "ms": 0.0,
        "pixels": 0,
        "max_pixels": 0,
        "max_rect": None,
    }
    _ml_ocr._xframe_ocr_cache = OrderedDict()
    _ml_ocr._xframe_ocr_cache_max = 64
    _ocalls = {"n": 0}
    _orig_rec = recognize

    def _fake_reco(bx, roi_offset=None, preprocess=False, max_side_len=0, min_confidence=0.25):
        _ocalls["n"] += 1
        hh, ww = bx.shape[:2]
        ox = roi_offset.get("x", 0) if roi_offset else 0
        oy = roi_offset.get("y", 0) if roi_offset else 0
        return [
            OcrResult(
                text="對 話",
                x=ox + ww // 2 - 4,
                y=oy + hh // 2 - 4,
                w=8,
                h=8,
                confidence=0.9,
            )
        ]

    recognize = _fake_reco
    _mimg = np.zeros((400, 400, 3), dtype=np.uint8)

    # nested subset ROI contained in an already-OCR'd larger ROI → single OCR call
    _ra = _ml_ocr._ocr_region(_mimg, {"x": 10, "y": 10, "w": 100, "h": 60})
    assert _ml_ocr._frame_ocr_profile["calls"] == 1
    assert _ml_ocr._frame_ocr_profile["max_pixels"] == 6000
    _rb = _ml_ocr._ocr_region(_mimg, {"x": 20, "y": 15, "w": 40, "h": 30})
    assert _ocalls["n"] == 1, "contained ROI should reuse one recognize call"
    assert [r.text for r in _ra] == ["對 話"] and [r.text for r in _rb] == ["對 話"]
    print("  [OK] merged nested ROI: single recognize, both hit")

    # disjoint far-apart ROI → separate call each
    _ml_ocr._frame_ocr_cache = {}
    _ocalls["n"] = 0
    _ra = _ml_ocr._ocr_region(_mimg, {"x": 10, "y": 10, "w": 30, "h": 40})
    _rb = _ml_ocr._ocr_region(_mimg, {"x": 300, "y": 200, "w": 30, "h": 40})
    assert _ocalls["n"] == 2, "disjoint ROI must use separate recognize calls"
    print("  [OK] disjoint ROI: separate recognize calls")

    # overlapping-but-not-contained ROI → union expansion, cluster still low-call
    _ml_ocr._frame_ocr_cache = {}
    _ocalls["n"] = 0
    _ra = _ml_ocr._ocr_region(_mimg, {"x": 10, "y": 10, "w": 30, "h": 30})
    _rb = _ml_ocr._ocr_region(_mimg, {"x": 25, "y": 25, "w": 30, "h": 30})
    _rc = _ml_ocr._ocr_region(_mimg, {"x": 28, "y": 28, "w": 10, "h": 10})
    assert _ocalls["n"] <= 3, f"overlapping cluster should stay low-call, got {_ocalls['n']}"
    assert [r.text for r in _rc] == ["對 話"]
    print("  [OK] overlapping cluster: low calls + all rules hit")

    recognize = _orig_rec
    print("  [OK] Test 31 complete")

    # ── Test 32: 動作後延遲 after_delay_ms ──
    Step = _rule.Step
    ml._send_click = lambda *a, **k: True
    ml._activate_window = lambda *a, **k: True
    _ad_timeout = {}
    ml._stop_event.wait = lambda timeout=None: _ad_timeout.__setitem__("t", timeout) or False
    _ad_ctx = StepContext(
        img=np.zeros((10, 10, 3), dtype=np.uint8), rect={"x": 0, "y": 0, "w": 100, "h": 100}
    )
    _ad_rule = Rule(
        id="ad_selfcheck",
        name="ad_selfcheck",
        enabled=True,
        steps=[
            Step(
                type="click",
                params={"target": "custom", "x": 10, "y": 10, "after_delay_ms": 750},
            )
        ],
    )
    ml._run_rule(_ad_rule, _ad_ctx.img, _ad_ctx.rect, _ad_ctx)
    assert abs((_ad_timeout.get("t") or 0) - 0.75) < 1e-9, "動作後延遲應以秒等待"
    print("  [OK] after_delay_ms: click 後等待 750ms")

    ml._stop_event.wait = lambda timeout=None: True  # 中斷
    ml._last_exec_log.clear()
    _ad_rule2 = Rule(
        id="ad_selfcheck2",
        name="ad_selfcheck2",
        enabled=True,
        steps=[
            Step(
                type="click",
                params={"target": "custom", "x": 10, "y": 10, "after_delay_ms": 500},
            ),
            Step(type="wait", params={"ms": 10}),
        ],
    )
    ml._run_rule(_ad_rule2, _ad_ctx.img, _ad_ctx.rect, _ad_ctx)
    assert "ad_selfcheck2:1" not in ml._last_exec_log, "中斷後尾隨步驟不應執行"
    print("  [OK] after_delay_ms: 中斷時跳過後續步驟")

    # ── Test 33: 逐幀階段累加器與週期輸出 (_flush_perf_phases) ──
    _perf_logs: list[str] = []
    ml._log = lambda msg, dedup_key=None: _perf_logs.append(msg)
    for k in ml._phase_sums:
        ml._phase_sums[k] = 0.0
    ml._phase_frames = 0
    ml._phase_since = time.monotonic() - ml._PERF_LOG_SEC - 1  # 假裝已過一個週期

    # 未滿一幀 → 不輸出，且重新起算
    ml._flush_perf_phases()
    assert _perf_logs == [], "沒有幀就不該輸出階段統計"

    ml._phase_sums.update(
        iter=600.0,
        cpu=200.0,
        cpu_thr=80.0,
        capture=19.0,
        pre=14.0,
        pre_cpu=2.0,
        pre_thr=1.0,
        mid=6.0,
        total=400.0,
        prewarm=50.0,
    )
    ml._phase_sums["background"] = 30.0
    ml._phase_sums["groups"] = 120.0
    ml._phase_frames = 2
    ml._phase_since = time.monotonic() - ml._PERF_LOG_SEC - 1
    ml._flush_perf_phases()
    assert len(_perf_logs) == 1, f"應輸出一行階段統計，got {_perf_logs}"
    _line = _perf_logs[0]
    assert "幀耗=300ms (行程CPU=100 執行緒CPU=40)" in _line, (
        _line
    )  # iter 600/2, cpu 200/2, thr 80/2
    assert "處理=200" in _line, _line  # total 400/2
    assert "擷取=10" in _line, _line  # capture 19/2 → 9.5 → 10
    assert "前處理=7ms(行程CPU=1 執行緒CPU=0" in _line, _line  # pre 14/2, pre_cpu 2/2, pre_thr 1/2
    assert "黑幕/差異=3" in _line, _line  # mid 6/2
    assert "預熱=25" in _line and "背景=15" in _line and "平行群組=60" in _line, _line
    assert "佇列/其他=100" in _line, _line  # (400-50-30-120)/2
    assert ml._phase_frames == 0 and all(v == 0.0 for v in ml._phase_sums.values()), (
        "輸出後累加器應歸零"
    )

    # 未過週期 → 累加但不輸出
    ml._phase_sums["total"] = 100.0
    ml._phase_frames = 1
    ml._phase_since = time.monotonic()
    ml._flush_perf_phases()
    assert len(_perf_logs) == 1 and ml._phase_frames == 1, "未過週期不輸出且保留累加值"

    # 首幀（_phase_since 未起算）→ 不輸出誇張的開機以來秒數
    ml._phase_since = 0.0
    ml._phase_frames = 1
    ml._flush_perf_phases()
    assert len(_perf_logs) == 1 and ml._phase_since > 0.0, "首幀只起算不輸出"
    print("  [OK] _flush_perf_phases: 週期輸出、歸零、未滿週期只累加、首幀只起算")

    print("\n=== All 33 tests passed ===")
