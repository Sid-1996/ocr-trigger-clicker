import logging
import queue
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable, Optional

import cv2
import numpy as np
from rapidocr_onnxruntime import RapidOCR

_engine = None
_engine_lock = threading.RLock()


class _DaemonSerialExecutor:
    """單一 daemon 執行緒，依提交順序序列化執行 OCR 推論。

    為何不用 ThreadPoolExecutor：它的 worker 是非 daemon，推論一旦卡死，逾時後
    棄用的舊執行緒仍會在程式結束時被 atexit join，導致工具關不掉。這裡的
    worker 是 daemon，不阻塞行程結束；submit(fn, *args) -> Future 介面相同。
    """

    def __init__(self):
        self._tasks: queue.SimpleQueue = queue.SimpleQueue()
        self._worker: threading.Thread | None = None
        self._start_lock = threading.Lock()

    def submit(self, fn, *args) -> Future:
        fut: Future = Future()
        self._tasks.put((fut, fn, args))
        with self._start_lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(target=self._run, name="ocr-worker", daemon=True)
                self._worker.start()
        return fut

    def _run(self):
        while True:
            fut, fn, args = self._tasks.get()
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                fut.set_result(fn(*args))
            except BaseException as exc:  # noqa: BLE001 — 原樣傳回呼叫端
                fut.set_exception(exc)


_ocr_executor = _DaemonSerialExecutor()
_ORIGINAL_SESSION_OPTIONS: type | None = None
_DEFAULT_DET_LIMIT_SIDE_LEN = 480
_DEFAULT_MAX_SIDE_LEN = 480


_OCR_FAILURE_COUNT = 0
_OCR_FAILURE_LOCK = threading.Lock()
_OCR_MAX_FAILURES = 5
_OCR_HEALTH_CALLBACK: Optional[Callable[[str], None]] = None
# 連續逾時（推論卡死）上限：每次逾時會棄用一個執行緒與引擎，連續達上限後
# 停止重建並回報 ocr_disabled，避免無限洩漏執行緒、反覆卡在引擎重建。
_OCR_MAX_ABANDONS = 3
_OCR_ABANDON_COUNT = 0


def reset_ocr_failures():
    _reset_ocr_failures()


def set_ocr_health_callback(cb: Optional[Callable[[str], None]]):
    global _OCR_HEALTH_CALLBACK
    _OCR_HEALTH_CALLBACK = cb


def _incr_ocr_failure():
    global _engine, _OCR_FAILURE_COUNT
    with _OCR_FAILURE_LOCK:
        _OCR_FAILURE_COUNT += 1
        if _OCR_FAILURE_COUNT >= _OCR_MAX_FAILURES:
            msg = f"OCR 連續失敗 {_OCR_FAILURE_COUNT} 次，正在重啟引擎"
            logging.warning("OCR 連續失敗 %d 次，正在重啟引擎", _OCR_FAILURE_COUNT)
            with _engine_lock:
                _engine = None
            init_engine()
            _OCR_FAILURE_COUNT = 0
            cb = _OCR_HEALTH_CALLBACK
            if cb:
                cb(msg)
            return True
    return False


def _reset_ocr_failures():
    global _OCR_FAILURE_COUNT, _OCR_ABANDON_COUNT
    with _OCR_FAILURE_LOCK:
        _OCR_FAILURE_COUNT = 0
        _OCR_ABANDON_COUNT = 0


@dataclass
class OcrResult:
    text: str
    x: int
    y: int
    w: int
    h: int
    confidence: float
    center_x: int = field(init=False)
    center_y: int = field(init=False)

    def __post_init__(self):
        self.center_x = self.x + self.w // 2
        self.center_y = self.y + self.h // 2


@dataclass(frozen=True)
class OcrCallOutcome:
    results: list[OcrResult]
    status: str
    reason: str = ""


def _box_to_rect(box) -> tuple[int, int, int, int]:
    xs = [p[0] for p in box]
    ys = [p[1] for p in box]
    x = min(xs)
    y = min(ys)
    w = max(xs) - x
    h = max(ys) - y
    return int(x), int(y), int(w), int(h)


def _apply_power_save_thread_limit(limit: int = 2) -> None:
    """讓 rapidocr 之後建立的所有 ONNX session 預設帶 intra-op 執行緒上限。

    取代法：子類化 onnxruntime SessionOptions，建構時即設上限；
    OrtInferSession._init_sess_opts 對 config 值 -1（預設）不覆寫，故保留此設定。
    原始 class 保存於模組層級，供停用省電模式時精確還原。
    """
    global _ORIGINAL_SESSION_OPTIONS
    from rapidocr_onnxruntime.utils import infer_engine

    current = infer_engine.SessionOptions
    if getattr(current, "_power_save_patched", False):
        return
    if _ORIGINAL_SESSION_OPTIONS is None:
        _ORIGINAL_SESSION_OPTIONS = current
    _orig = _ORIGINAL_SESSION_OPTIONS

    class _LimitedSessionOptions(_orig):
        _power_save_patched = True

        def __init__(self):
            super().__init__()
            self.intra_op_num_threads = limit

    _LimitedSessionOptions.__name__ = "SessionOptions"
    infer_engine.SessionOptions = _LimitedSessionOptions


def restore_power_save_thread_limit() -> None:
    """把 ONNX Runtime 的 SessionOptions 還原成省電模式啟用前的 class。"""
    global _ORIGINAL_SESSION_OPTIONS
    from rapidocr_onnxruntime.utils import infer_engine

    original = _ORIGINAL_SESSION_OPTIONS
    if original is None:
        return
    current = infer_engine.SessionOptions
    if current is original:
        return
    if getattr(current, "_power_save_patched", False):
        infer_engine.SessionOptions = original


def reset_engine() -> None:
    """丟棄現有引擎，下一次辨識時依最新設定（省電模式、語系）懶載入重建。

    同時解除逾時停用狀態並換新 executor（舊 worker 可能仍卡在已棄用的引擎上）。
    執行緒安全：_run_engine 在 _engine_lock 內檢查 None 後觸發 init_engine。
    """
    global _engine, _ocr_executor
    with _engine_lock:
        _engine = None
    _ocr_executor = _DaemonSerialExecutor()
    _reset_ocr_failures()


def init_engine() -> None:
    global _engine
    with _engine_lock:
        if _engine is not None:
            return
        from core._paths import _bundle_root
        from i18n import get_language

        custom_dir = _bundle_root() / "custom_models"
        # 依 UI 語系選 OCR 辨識模型（英文語系用英文模型，其餘用繁中）。語言切換需重啟，
        # 故只需在引擎初始化時選一次。en 模型檔缺失時 fallback 回繁中（字典已含英數）。
        lang = get_language()
        if lang == "en":
            rec_path = custom_dir / "en_rec_mobile.onnx"
            dict_path = custom_dir / "en_dict.txt"
            if not (rec_path.exists() and dict_path.exists()):
                rec_path = custom_dir / "chinese_cht_rec_mobile.onnx"
                dict_path = custom_dir / "chinese_cht_dict.txt"
        else:
            rec_path = custom_dir / "chinese_cht_rec_mobile.onnx"
            dict_path = custom_dir / "chinese_cht_dict.txt"
        kwargs: dict = dict(
            det_limit_type="max",
            det_limit_side_len=_DEFAULT_DET_LIMIT_SIDE_LEN,
            use_cls=False,
            provider=["DmlExecutionProvider", "CPUExecutionProvider"],
            rec_model_path=str(rec_path),
            rec_img_shape=[3, 48, 320],
            rec_batch_num=1,
        )
        if dict_path.exists():
            kwargs["rec_keys_path"] = str(dict_path)

        # 省電模式：限制 ONNX intra-op 執行緒，降低 CPU 占用（代價：單次辨識稍慢）。
        # rapidocr 1.4.4 的 kwargs 路由白名單不含執行緒參數（remove_prefix 只剝
        # model_path/use_cuda/use_dml），公開 API 無法設定，故在 session 建立前
        # patch 該模組的 SessionOptions 類別，讓新建 session 預設帶執行緒上限。
        try:
            from core.run_config import get_config_power_save

            power_save = get_config_power_save()
        except Exception:
            logging.warning("讀取省電模式設定失敗，依預設（不限制）啟動", exc_info=True)
            power_save = False
        try:
            if power_save:
                _apply_power_save_thread_limit(2)
                logging.info("省電模式已啟用：OCR 執行緒限制為 2")
            else:
                restore_power_save_thread_limit()
        except Exception:
            logging.warning("省電模式執行緒設定失敗，依目前 ONNX 預設啟動", exc_info=True)

        _engine = RapidOCR(**kwargs)

        # 記錄實際版本供除錯：模組本身沒定義 __version__，改用套件中繼資料。
        try:
            from importlib.metadata import version as _pkg_version

            _ver = _pkg_version("rapidocr-onnxruntime")
        except Exception:
            _ver = "unknown"

        # patch 相容性驗證：不寫死版本字串，改檢查被 patch 的方法結構是否仍符合預期。
        # 只有新版改動 resize_norm_img 簽名或拿掉 rec_image_shape 導致 patch 失效時才警告。
        _rec_cls = type(_engine.text_rec)
        _sig_ok = _rec_cls.resize_norm_img.__code__.co_argcount == 3
        _shape_ok = hasattr(_engine.text_rec, "rec_image_shape")
        logging.info(
            "RapidOCR %s 已載入（patch 相容：sig=%s, rec_image_shape=%s）",
            _ver,
            _sig_ok,
            _shape_ok,
        )
        if not (_sig_ok and _shape_ok):
            logging.warning(
                "RapidOCR %s 的 resize_norm_img 結構與預期不符，patch 可能失效，請重新驗證",
                _ver,
            )

        # 修正：v5 mobile rec 模型的 input width 是靜態 320，但 RapidOCR 的 resize_norm_img
        # 會根據 max_wh_ratio 動態計算 padding 寬度，導致寬度 >320 時模型 crash。
        # 這裡 monkey-patch 把 width 限制在 rec_image_shape[2]（320）以內。
        _orig_resize = _rec_cls.resize_norm_img

        def _patched_resize(self, img, max_wh_ratio):
            max_wh_ratio = min(max_wh_ratio, self.rec_image_shape[2] / self.rec_image_shape[1])
            return _orig_resize(self, img, max_wh_ratio)

        _engine.text_rec.resize_norm_img = _patched_resize.__get__(
            _engine.text_rec, type(_engine.text_rec)
        )

        # 預先跑一次極小測試圖，避免第一次正式 OCR 才做模型 warm-up。
        warmup = np.full((96, 256, 3), 255, dtype=np.uint8)
        cv2.putText(
            warmup,
            "warmup",
            (12, 60),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.0,
            (0, 0, 0),
            2,
            cv2.LINE_AA,
        )
        try:
            _engine(warmup, use_cls=False)
        except Exception:
            logging.warning("OCR warmup 失敗", exc_info=True)
            from _loader import log_main as _log_main

            _log_main("OCR warmup 失敗")


def _prepare_image(
    image: np.ndarray,
    max_side_len: int,
    preprocess: bool,
) -> tuple[np.ndarray, float]:
    img = image if not preprocess else image.copy()
    scale = 1.0

    h, w = img.shape[:2]
    max_side = max(h, w)
    if max_side_len > 0 and max_side > max_side_len:
        scale = max_side_len / max_side
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        img = cv2.resize(img, (new_w, new_h), interpolation=cv2.INTER_AREA)

    if preprocess:
        if len(img.shape) == 3:
            if img.shape[2] == 4:
                gray = cv2.cvtColor(img, cv2.COLOR_BGRA2GRAY)
            else:
                # capture() 回傳 RGB，這裡要用 RGB2GRAY 才能保留正確亮度權重。
                gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
        else:
            gray = img
        _, binary = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        img = cv2.cvtColor(binary, cv2.COLOR_GRAY2RGB)

    return img, scale


def _rescale_box(box, scale: float):
    if scale == 1.0:
        return box
    arr = np.asarray(box, dtype=np.float32)
    arr /= scale
    return arr.astype(np.int32).tolist()


def _run_engine(img, use_cls):
    # 鎖只包引擎的建立/取得，不包推論：推論卡死時 _incr_ocr_failure 仍能拿到鎖，
    # 不會讓主執行緒永久死鎖。同一引擎實例仍只由單一 worker 執行緒使用
    # （RapidOCR 內部有可變狀態，實測同實例併發會回錯結果）。
    with _engine_lock:
        if _engine is None:
            init_engine()
        engine = _engine
    return engine(img, use_cls=use_cls)


# 主循環全窗 1920×1080（preprocess=False, max_side_len=0）實測約 2.7s、一般約 0.32s；
# 10s 留足慢機裕度，逾時後也只需等 10s 就進入自動恢復（原 30s 太久）。
_OCR_TIMEOUT = 10


def _abandon_ocr_worker() -> bool:
    """逾時代表引擎可能已卡死：丟棄引擎並換掉 executor，讓下一次呼叫在新執行緒
    上重建引擎（舊執行緒仍持有舊引擎參考，不會與新引擎共用實例）。

    回傳 True = 連續逾時已達上限（已停止重建，呼叫端應停用 OCR 並通知使用者）。
    """
    global _engine, _ocr_executor, _OCR_ABANDON_COUNT
    with _engine_lock:
        _engine = None
    with _OCR_FAILURE_LOCK:
        _OCR_ABANDON_COUNT += 1
        tripped = _OCR_ABANDON_COUNT >= _OCR_MAX_ABANDONS
    if not tripped:
        _ocr_executor = _DaemonSerialExecutor()
    return tripped


def _recognize_impl(
    image: np.ndarray,
    roi_offset: dict | None = None,
    preprocess: bool = True,
    max_side_len: int = _DEFAULT_MAX_SIDE_LEN,
    min_confidence: float = 0.5,
) -> OcrCallOutcome:
    if image is None or image.size == 0:
        return OcrCallOutcome([], "empty_input", "invalid_image")
    if _OCR_ABANDON_COUNT >= _OCR_MAX_ABANDONS:
        # 已停用：不再提交工作、不再重建引擎（reset_engine／成功辨識才會解除）
        return OcrCallOutcome([], "timeout", "ocr_disabled")
    try:
        img, scale = _prepare_image(image, max_side_len, preprocess)
    except Exception as exc:
        _incr_ocr_failure()
        return OcrCallOutcome([], "error", str(exc) or type(exc).__name__)
    ox, oy = (roi_offset["x"], roi_offset["y"]) if roi_offset else (0, 0)

    future = _ocr_executor.submit(_run_engine, img, False)
    try:
        result = future.result(timeout=_OCR_TIMEOUT)
    except FutureTimeout:
        future.cancel()
        if _abandon_ocr_worker():
            msg = f"OCR 連續逾時 {_OCR_ABANDON_COUNT} 次，已暫停 OCR，請重新啟動工具"
            logging.error("OCR 連續逾時 %d 次，已暫停 OCR 直到重新啟動", _OCR_ABANDON_COUNT)
            cb = _OCR_HEALTH_CALLBACK
            if cb:
                cb(msg)
            return OcrCallOutcome([], "timeout", "ocr_disabled")
        _incr_ocr_failure()
        return OcrCallOutcome([], "timeout", "")
    except Exception as exc:
        _incr_ocr_failure()
        return OcrCallOutcome([], "error", str(exc) or type(exc).__name__)

    if result is None:
        return OcrCallOutcome([], "error", "empty_result")
    rows = result[0]
    if rows is None:
        return OcrCallOutcome([], "error", "empty_result")
    _reset_ocr_failures()
    results: list[OcrResult] = []
    try:
        for box, text, score in rows:
            if score is None or score < min_confidence:
                continue
            rx, ry, rw, rh = _box_to_rect(_rescale_box(box, scale))
            results.append(OcrResult(text=text, x=rx + ox, y=ry + oy, w=rw, h=rh, confidence=score))
    except Exception as exc:
        _incr_ocr_failure()
        return OcrCallOutcome([], "error", str(exc) or type(exc).__name__)
    return OcrCallOutcome(results, "ok", "")


def recognize_detailed(
    image: np.ndarray,
    roi_offset: dict | None = None,
    preprocess: bool = True,
    max_side_len: int = _DEFAULT_MAX_SIDE_LEN,
    min_confidence: float = 0.5,
) -> OcrCallOutcome:
    return _recognize_impl(image, roi_offset, preprocess, max_side_len, min_confidence)


def recognize(
    image: np.ndarray,
    roi_offset: dict | None = None,
    preprocess: bool = True,
    max_side_len: int = _DEFAULT_MAX_SIDE_LEN,
    min_confidence: float = 0.5,
) -> list[OcrResult]:
    return _recognize_impl(image, roi_offset, preprocess, max_side_len, min_confidence).results


def find_text(
    results: list[OcrResult],
    target: str,
    match_mode: str = "fuzzy",
    threshold: float = 0.8,
    fuzzy: bool | None = None,
) -> list[OcrResult]:
    # backward compat: old callers pass fuzzy=True / False
    if fuzzy is not None:
        match_mode = "fuzzy" if fuzzy else "contains"

    matched: list[OcrResult] = []
    target_lower = target.lower()
    for r in results:
        text_lower = r.text.lower()
        if match_mode == "exact":
            if text_lower == target_lower:
                matched.append(r)
        elif match_mode == "contains":
            if target_lower in text_lower:
                matched.append(r)
        elif match_mode == "fuzzy":
            ratio = SequenceMatcher(None, target_lower, text_lower).ratio()
            if ratio >= threshold:
                matched.append(r)
        elif match_mode == "regex":
            import re

            if re.search(target, r.text, re.IGNORECASE):
                matched.append(r)
    return matched


if __name__ == "__main__":
    t0 = time.perf_counter()
    init_engine()
    t1 = time.perf_counter()
    print(f"引擎初始化完成，耗時 {(t1 - t0) * 1000:.1f} ms")

    png_path = Path(__file__).parent / "test_output.png"
    if not png_path.exists():
        print(f"找不到 {png_path}，請先執行 01_screenshot.py 產生測試截圖")
        raise SystemExit(1)

    img_bgr = cv2.imread(str(png_path))
    print(f"已讀取 {png_path}，尺寸: {img_bgr.shape[1]}x{img_bgr.shape[0]}")

    results = recognize(img_bgr)
    print(f"\n=== OCR 辨識結果（共 {len(results)} 筆）===")
    for r in results:
        print(f"  [{r.confidence:.2f}] {r.text!r}  ({r.x},{r.y}) {r.w}x{r.h}")

    keyword = input("\n請輸入搜尋關鍵字（精確比對）: ").strip()
    exact = find_text(results, keyword)
    print(f"精確比對找到 {len(exact)} 筆:")
    for r in exact:
        print(f"  {r.text!r}  center=({r.center_x},{r.center_y})")

    fuzzy_word = input("\n請輸入搜尋關鍵字（模糊比對，可故意打錯）: ").strip()
    fuzzy = find_text(results, fuzzy_word, fuzzy=True)
    print(f"模糊比對找到 {len(fuzzy)} 筆 (threshold=0.8):")
    for r in fuzzy:
        print(f"  {r.text!r}  center=({r.center_x},{r.center_y})")

    count = 10
    t0 = time.perf_counter()
    for _ in range(count):
        recognize(img_bgr)
    t1 = time.perf_counter()
    avg = (t1 - t0) / count * 1000
    print(f"\n執行 {count} 次 recognize()，平均每次 {avg:.1f} ms")
