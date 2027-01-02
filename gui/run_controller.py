import logging
import math
import re
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from PyQt6.QtWidgets import QApplication, QMessageBox

from _loader import load_sibling
from i18n import T

_main_loop_mod = load_sibling("main_loop", "core/05_main_loop.py")
activate_window = _main_loop_mod.activate_window
capture_window_content = getattr(_main_loop_mod, "capture_window_content", lambda title: None)
get_window_hwnd = getattr(_main_loop_mod, "get_window_hwnd_orig", lambda title: None)
_capture_pipeline = load_sibling("capture_pipeline", "core/17_capture_pipeline.py")
capture_frame = _capture_pipeline.capture_frame
_pw_mod = load_sibling("print_window", "core/15_print_window.py")
is_black_capture = _pw_mod.is_black_capture
is_admin = _pw_mod.is_admin
recognize = _main_loop_mod.recognize


find_text = _main_loop_mod.find_text
crop_roi = _main_loop_mod.crop_roi
get_window_rect = _main_loop_mod.get_window_rect
get_window_client_offset = getattr(_main_loop_mod, "get_window_client_offset", lambda title: None)
get_client_rect_for_image = getattr(
    _main_loop_mod, "get_client_rect_for_image", lambda title, img_w, img_h: None
)

_rule_engine = load_sibling("rule_engine", "core/04_rule_engine.py")
_get_interaction_mode = _rule_engine.get_config_interaction_mode
_preflight_mod = load_sibling("rule_preflight", "core/rule_preflight.py")


def _dry_fail_fate(on_fail_raw):
    """預覽用：偵測失敗後，後續步驟的命運（鏡像 MainLoop._handle_on_fail 分派）。

    回傳 "terminal"（後續全死）、("jump", n)（只死 fail 之後、n 之前）、"continue"。
    fail_duration_sec > 0 一律視為 terminal：單幀快照必定落在容忍期內。
    """
    raw = on_fail_raw
    if isinstance(raw, dict):
        try:
            if float(raw.get("fail_duration_sec", 0) or 0) > 0:
                return "terminal"
        except (TypeError, ValueError):
            pass
        action = raw.get("action", "stop")
    elif isinstance(raw, str):
        action = raw
    else:
        return "terminal"
    if action == "key":
        return "continue"
    if action == "skip":
        try:
            return ("jump", int(raw.get("skip_to", 0)))
        except (TypeError, ValueError):
            return "terminal"
    return "terminal"


def _dead_after(fail_idx: int, fate, n_steps: int) -> set[int]:
    """fate → 本輪不會執行的後續步驟（0-based 索引集合）。純函式，可測試。"""
    if fate == "continue":
        return set()
    if isinstance(fate, tuple) and fate[1] > fail_idx:
        return set(range(fail_idx + 1, min(fate[1], n_steps)))
    return set(range(fail_idx + 1, n_steps))


class TestRunController:
    def __init__(self, win, of_summary, resolve_rule_name):
        self._win = win
        self._of_summary = of_summary
        self._resolve_rule_name = resolve_rule_name
        # B4：在途測試的序號（每次啟動遞增）；結果以 seq 判過期，不得覆蓋新結果
        self._run_seq = 0
        # B4：本輪測試的取消事件（步驟之間協作式檢查；無進行中測試時為 None）
        self._cancel_event: threading.Event | None = None

    def cancel(self):
        """請求取消進行中的測試（在下一個步驟邊界生效，不打斷單一 OCR）。"""
        if self._cancel_event is not None:
            self._cancel_event.set()

    # ── public entry ──

    def on_test_rule(self):
        win = self._win
        if getattr(win, "_is_testing", False):
            # B4：同一時間只允許一個規則測試（測試鈕已停用；此為防呆底線）
            QMessageBox.warning(win, T("test.title"), T("test.already_running"))
            return
        if win._loop is not None and win._loop.is_running:
            QMessageBox.warning(win, T("test.title"), T("status.stop_first_test"))
            return
        win._save_current_rule()
        rule = win._get_current_rule()
        if not rule:
            QMessageBox.warning(win, T("test.title"), T("test.select_rule"))
            return
        problems = win._rule_hard_problems(rule)
        if problems:
            QMessageBox.warning(win, T("test.title"), "\n".join(problems))
            return
        title = win._window_combo.currentText()
        if not title:
            QMessageBox.warning(win, T("test.title"), T("test.select_window"))
            return
        # B1：測試上下文與序號在啟動時定案；結果顯示／定位一律以此為準，
        #     不讀當下選取（使用者測試中切換規則也不會讓結果錯置到新規則）。
        self._run_seq += 1
        ctx = {
            "task": win._current_task or "",
            "rule_id": rule.id,
            "rule_name": rule.name,
            "seq": self._run_seq,
        }
        # B4：先掛上「測試中」狀態（旗標＋取消鈕＋停用測試鈕）再截圖，
        #     避免 processEvents 期間既有選取流程把測試鈕重新啟用。
        self._cancel_event = threading.Event()
        win._set_test_running(True)
        win._edit_test_btn.setText(T("test.testing"))
        QApplication.processEvents()

        mode = _get_interaction_mode()
        hwnd = get_window_hwnd(title)

        # 測試為模擬預覽：警告靜默寫入測試日誌，不彈窗
        warn = ""

        if mode != "pynput":
            img = capture_frame(mode, title, hwnd=hwnd)
        else:
            # 前景模式：縮小主視窗 → 啟動目標視窗 → mss 截圖（避免閃爍優先）
            was_maxed = win.isMaximized()
            win.showMinimized()
            QApplication.processEvents()
            time.sleep(0.08)
            activate_window(title)
            time.sleep(0.12)
            img = capture_frame(mode, title, hwnd=hwnd)
            if img is None:
                img = capture_window_content(title)
                if img is not None:
                    wr = get_window_rect(title)
                    if wr:
                        chrome = get_window_client_offset(title) or (0, 0)
                        full_h, full_w = wr["h"], wr["w"]
                        if img.shape[0] != full_h or img.shape[1] != full_w:
                            padded = np.zeros((full_h, full_w, img.shape[2]), dtype=img.dtype)
                            cx, cy = chrome
                            padded[cy : cy + img.shape[0], cx : cx + img.shape[1]] = img
                            img = padded
            if was_maxed:
                win.showMaximized()
            else:
                win.showNormal()
            win.activateWindow()

        win._edit_stack.setCurrentIndex(1)
        if img is None:
            win._restore_test_btn()
            QMessageBox.warning(win, T("test.title"), T("test.capture_failed", title=title))
            return
        # 後台模式截圖全黑 + 非系統管理員 → 靜默警告插入日誌
        if mode != "pynput" and is_black_capture(img) and not is_admin():
            black_warn = T("bg_capture.black_admin_warn")
            warn = f"{warn}\n{black_warn}" if warn else black_warn
        logging.debug("rule_test: mode=%s %dx%d win=%s", mode, img.shape[1], img.shape[0], title)
        cancel = self._cancel_event
        t = threading.Thread(
            target=self._run_rule_test,
            args=(rule, img, warn),
            kwargs={"ctx": ctx, "cancel": cancel},
            daemon=True,
        )
        t.start()

    # ── background thread ──

    def _run_rule_test(self, rule, img, warn="", ctx=None, cancel=None):
        ctx = dict(ctx or {})
        result: dict = {}
        try:
            markers, log_lines, dead_lines = self._run_dry_run(rule, img, cancel=cancel)
            if cancel is not None and cancel.is_set():
                # B4：取消是明確狀態，不得偽裝成一般失敗，也不丟半成品結果
                result = {"cancelled": True}
            else:
                if warn:
                    log_lines.insert(0, warn)
                    dead_lines = {d + 1 for d in dead_lines}
                annotated = self._draw_test_annotations(img.copy(), markers)
                result = {
                    "image": annotated,
                    "log": "\n".join(log_lines),
                    "log_dead": sorted(dead_lines),
                }
        except Exception as e:
            result = {"error": T("test.exception", e=e)}
        # B1：結果一律附帶啟動時保存的定位上下文（task/rule_id/rule_name/seq）。
        # 顯示與「定位到問題規則」只依此，不讀當下選取。
        if ctx:
            result["locate"] = ctx
        self._win._signals.test_done_signal.emit(result)

    # ── dry-run core ──

    def _run_dry_run(self, rule, img, cancel=None):
        """單幀 dry-run。cancel 有值時，於步驟之間協作式檢查取消
        （進行中的單一 OCR 不打斷；break 後由呼叫端回報 cancelled 狀態）。"""
        win = self._win
        of_summary = self._of_summary
        resolve_rule_name = self._resolve_rule_name

        def _resolve(roi):
            W, H = img.shape[1], img.shape[0]
            x, y, w, h = roi.get("x", 0), roi.get("y", 0), roi.get("w", 0), roi.get("h", 0)
            if x == 0 and y == 0 and w == 0 and h == 0:
                return roi
            if x <= 1.0 and y <= 1.0 and w <= 1.0 and h <= 1.0:
                if roi.get("roi_coord") == "client":
                    if _client_rect:
                        cx, cy, client_w, client_h = _client_rect
                    else:
                        cx, cy = _chrome_offset
                        client_w = W - 2 * cx
                        client_h = H - 2 * cy
                    if client_w > 0 and client_h > 0:
                        px = {
                            "x": int(round(x * client_w)) + cx,
                            "y": int(round(y * client_h)) + cy,
                            "w": int(round(w * client_w)),
                            "h": int(round(h * client_h)),
                        }
                        return px
                px = {"x": int(x * W), "y": int(y * H), "w": int(w * W), "h": int(h * H)}
                return px
            return roi

        def _resolve_point(px, py, roi_coord=None):
            W, H = img.shape[1], img.shape[0]
            # 與 core/05_main_loop.py `_resolve_point` 同一比例判斷（含 int 0/0）
            # 限制：絕對像素 (0/1, 0/1) 會與比例座標混淆，兩處需同步修改
            if px <= 1.0 and py <= 1.0:
                if roi_coord == "client":
                    if _client_rect:
                        cx, cy, client_w, client_h = _client_rect
                    else:
                        cx, cy = _chrome_offset
                        client_w = W - 2 * cx
                        client_h = H - 2 * cy
                    if client_w > 0 and client_h > 0:
                        return int(round(px * client_w)) + cx, int(round(py * client_h)) + cy
                return int(round(px * W)), int(round(py * H))
            return int(px), int(py)

        _client_rect = get_client_rect_for_image(
            win._window_combo.currentText(), img.shape[1], img.shape[0]
        )
        _chrome_offset = get_window_client_offset(win._window_combo.currentText()) or (0, 0)

        # ── Preflight：被擋下的規則明確顯示 BLOCKED，不得呈現假成功 ──
        # （dry-run 與主循環使用同一份 preflight / fingerprint 判定）
        pre = _preflight_mod.rule_preflight(rule)
        if pre.status == "blocked":
            labels = [T(f"exec_log.reason.{p}") for p in (pre.problems or ["invalid_rule"])]
            log = [
                T("test.rule_header", name=rule.name, count=len(rule.steps)),
                "─" * 40,
                T("test.rule_blocked_header", name=rule.name, problems="、".join(labels)),
            ]
            dead_lines = {2}  # 0-based：BLOCKED 行（insert legend 後會位移）
            log.insert(2, T("test.dead_legend"))
            return [], log, {d + 1 for d in dead_lines}
        markers = []
        log = []
        log.append(T("test.rule_header", name=rule.name, count=len(rule.steps)))
        log.append("─" * 40)

        last_center = None
        # 本輪不會執行的步驟（0-based）與 log 行號：鏡像引擎真實控制流，
        # 預覽仍完整顯示，僅標記。
        dead_steps: set[int] = set()
        dead_lines: set[int] = set()

        def _fatal(fail_idx: int, fate) -> None:
            if fail_idx in dead_steps:
                return  # 已死的步驟在引擎根本不會跑，其 on_fail 不觸發
            dead_steps.update(_dead_after(fail_idx, fate, len(rule.steps)))

        for idx, step in enumerate(rule.steps):
            if cancel is not None and cancel.is_set():
                break  # B4：取消只在步驟之間生效
            line_start = len(log)
            try:
                if step.type == "detect":
                    p = step.params
                    text = p.get("text", "").strip()
                    if not text:
                        log.append(T("test.text_empty", idx=idx + 1))
                        _fatal(idx, "terminal")  # 引擎：detect_empty 直接 stop
                        continue
                    roi = _resolve(p.get("roi", {}))
                    use_roi = any(roi.get(k, 0) != 0 for k in ("x", "y", "w", "h"))
                    if use_roi:
                        roi_img = crop_roi(img, roi)
                        if roi_img is None:
                            log.append(T("test.roi_invalid", idx=idx + 1))
                            continue
                    else:
                        roi_img = img
                        roi = {"x": 0, "y": 0, "w": img.shape[1], "h": img.shape[0]}
                    results_ocr = recognize(
                        roi_img, preprocess=False, max_side_len=0, min_confidence=0.25
                    )
                    match_mode = p.get("match_mode", "fuzzy")
                    threshold = p.get("fuzzy_threshold", 0.8)
                    matches = find_text(results_ocr, text, match_mode, threshold)
                    rx = roi.get("x", 0)
                    ry = roi.get("y", 0)
                    if matches:
                        m = matches[0]
                        mx = rx + int(m.x)
                        my = ry + int(m.y)
                        mw = int(m.w)
                        mh = int(m.h)
                        cx = mx + mw // 2
                        cy = my + mh // 2
                        last_center = (cx, cy)
                        log.append(
                            T(
                                "test.detect_hit",
                                idx=idx + 1,
                                text=m.text,
                                confidence=f"{m.confidence:.2f}",
                                x=mx,
                                y=my,
                                w=mw,
                                h=mh,
                            )
                        )
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "rect",
                                "color": (0, 200, 0),
                                "x": mx,
                                "y": my,
                                "w": mw,
                                "h": mh,
                            }
                        )
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "point",
                                "color": (0, 200, 0),
                                "x": cx,
                                "y": cy,
                            }
                        )
                        ad = p.get("after_delay_ms", 0) or 0
                        if ad:
                            log.append(T("summary.format_after_delay", ms=ad))
                    else:
                        best_ratio = 0.0
                        if match_mode == "fuzzy" and results_ocr and text:
                            target_lower = text.lower()
                            for r in results_ocr:
                                ratio = SequenceMatcher(None, target_lower, r.text.lower()).ratio()
                                if ratio > best_ratio:
                                    best_ratio = ratio
                        log.append(
                            T(
                                "test.detect_miss",
                                idx=idx + 1,
                                text=text,
                                mode=match_mode,
                                threshold=f"{round(threshold * 100)}%",
                                best_pct=f"{best_ratio * 100:.0f}",
                            )
                        )
                        of_hint = of_summary(p.get("on_fail", "stop"))
                        if of_hint:
                            log.append(f"  → {of_hint}")
                        rw = roi.get("w", img.shape[1])
                        rh = roi.get("h", img.shape[0])
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "rect",
                                "color": (0, 0, 200),
                                "x": rx,
                                "y": ry,
                                "w": rw,
                                "h": rh,
                            }
                        )
                        if results_ocr:
                            top5 = "、".join(
                                f"「{r.text}」({r.confidence:.2f})" for r in results_ocr[:5]
                            )
                            log.append(T("test.nearby_text", text=top5))
                            if len(results_ocr) > 5:
                                log.append(T("test.more_results", count=len(results_ocr) - 5))
                        _fatal(idx, _dry_fail_fate(p.get("on_fail", "stop")))

                elif step.type == "click":
                    p = step.params
                    target = p.get("target", "text_center")
                    cx, cy = None, None
                    if target == "custom":
                        cx, cy = _resolve_point(p.get("x", 0), p.get("y", 0), p.get("roi_coord"))
                    elif target == "text_center":
                        if last_center:
                            cx, cy = last_center
                        else:
                            log.append(T("test.click_target_no_detect", idx=idx + 1))
                            _fatal(idx, "terminal")  # 引擎：click 無 on_fail，直接 stop
                            continue
                    elif target == "cursor":
                        btn = {"left": T("combo.left"), "right": T("combo.right")}.get(
                            p.get("button", "left"), p.get("button", "left")
                        )
                        s = T("test.cursor_click", idx=idx + 1, button=btn)
                        hm = p.get("hold_ms", 0)
                        if hm:
                            s += " " + T("test.key_hold", ms=hm)
                        ad = p.get("after_delay_ms", 0) or 0
                        if ad:
                            s += " " + T("summary.format_after_delay", ms=ad)
                        log.append(s)
                        continue
                    else:
                        # 未知 target：引擎 _handle_click 直接 stop（unknown_click_target）。
                        # 預覽不得靜默略過此步驟，否則會呈現「測試通過」的假象。
                        log.append(T("exec_log.detail.unknown_click_target"))
                        _fatal(idx, "terminal")
                        continue
                    if cx is not None:
                        s = T(
                            "test.click_action",
                            idx=idx + 1,
                            button=p.get("button", "left"),
                            x=cx,
                            y=cy,
                        )
                        hm = p.get("hold_ms", 0) or 0
                        if hm:
                            s += " " + T("test.key_hold", ms=hm)
                        ad = p.get("after_delay_ms", 0) or 0
                        if ad:
                            s += " " + T("summary.format_after_delay", ms=ad)
                        log.append(s)
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "click",
                                "color": (0, 0, 255),
                                "x": cx,
                                "y": cy,
                            }
                        )

                elif step.type == "drag":
                    p = step.params
                    target = p.get("target", "text_center")
                    sx, sy = None, None
                    if target == "custom":
                        sx, sy = _resolve_point(p.get("x", 0), p.get("y", 0), p.get("roi_coord"))
                    elif target == "text_center":
                        if last_center:
                            sx, sy = last_center
                        else:
                            log.append(T("test.drag_start_no_detect", idx=idx + 1))
                            _fatal(idx, "terminal")  # 引擎：drag 無 on_fail，直接 stop
                            continue
                    else:
                        # 未知 target：引擎 _handle_drag 直接 stop（unknown_drag_target）。
                        # 預覽不得靜默略過此步驟，否則會呈現「測試通過」的假象。
                        log.append(T("exec_log.detail.unknown_drag_target"))
                        _fatal(idx, "terminal")
                        continue
                    if sx is not None:
                        try:
                            # Drag 終點只接受明確 end_x/end_y；不再以 start + dx/dy 推算。
                            ex, ey = _main_loop_mod.resolve_drag_end(
                                p, (sx, sy), lambda px, py, roi: _resolve_point(px, py, roi)
                            )
                        except ValueError:
                            log.append(T("exec_log.detail.drag_end_invalid"))
                            _fatal(idx, "terminal")
                            continue
                        s = T(
                            "test.drag_action",
                            idx=idx + 1,
                            button=p.get("button", "left"),
                            sx=sx,
                            sy=sy,
                            ex=ex,
                            ey=ey,
                        )
                        ad = p.get("after_delay_ms", 0) or 0
                        if ad:
                            s += " " + T("summary.format_after_delay", ms=ad)
                        log.append(s)
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "drag",
                                "color": (255, 150, 0),
                                "x1": sx,
                                "y1": sy,
                                "x2": ex,
                                "y2": ey,
                            }
                        )

                elif step.type == "scroll":
                    p = step.params
                    dirs = {
                        "WheelDown": T("test.scroll_down"),
                        "WheelUp": T("test.scroll_up"),
                        "WheelLeft": T("test.scroll_left"),
                        "WheelRight": T("test.scroll_right"),
                    }
                    d = dirs.get(p.get("direction", "WheelDown"), p.get("direction", ""))
                    s = T("test.scroll", idx=idx + 1, direction=d, amount=p.get("amount", 1))
                    ad = p.get("after_delay_ms", 0) or 0
                    if ad:
                        s += " " + T("summary.format_after_delay", ms=ad)
                    log.append(s)

                elif step.type == "notify":
                    msg = step.params.get("message", "")
                    log.append(
                        T("test.notify", idx=idx + 1, message=msg)
                        if msg
                        else T("test.notify_empty", idx=idx + 1)
                    )

                elif step.type == "compare":
                    p = step.params
                    op = p.get("operator", ">=")
                    val = p.get("value", 0.0)
                    pattern = p.get("pattern", r"-?\d+\.?\d*")

                    # 比較數值無效（null / NaN / ±Infinity）→ 無法比較，
                    # 與 Core 行為一致地視為失敗（不可把 None 當 0.0）。
                    if not isinstance(val, (int, float)) or not math.isfinite(val):
                        log.append(T("test.compare_value_invalid", idx=idx + 1, value=val))
                        of_hint = of_summary(p.get("on_fail", "stop"))
                        if of_hint:
                            log.append(f"  → {of_hint}")
                        _fatal(idx, _dry_fail_fate(p.get("on_fail", "stop")))
                        continue

                    r = _resolve(p.get("roi", {}))
                    use_roi = any(r.get(k, 0) != 0 for k in ("x", "y", "w", "h"))
                    if use_roi:
                        roi_img = crop_roi(img, r)
                        if roi_img is None:
                            log.append(T("test.roi_invalid", idx=idx + 1))
                            continue
                    else:
                        roi_img = img
                        r = {"x": 0, "y": 0, "w": img.shape[1], "h": img.shape[0]}
                    results_ocr = recognize(
                        roi_img, preprocess=False, max_side_len=0, min_confidence=0.25
                    )
                    combined = " ".join(res.text for res in results_ocr)
                    m = re.search(pattern, combined)

                    rx = r.get("x", 0)
                    ry = r.get("y", 0)
                    rw = r.get("w", img.shape[1])
                    rh = r.get("h", img.shape[0])

                    if results_ocr:
                        first = results_ocr[0]
                        cx = rx + int(first.x) + int(first.w) // 2
                        cy = ry + int(first.y) + int(first.h) // 2
                        last_center = (cx, cy)

                    if not m:
                        log.append(T("test.compare_no_digit", idx=idx + 1, pattern=pattern))
                        if results_ocr:
                            top5 = "、".join(
                                f"「{res.text}」({res.confidence:.2f})" for res in results_ocr[:5]
                            )
                            log.append(T("test.ocr_text", text=top5))
                            if len(results_ocr) > 5:
                                log.append(T("test.more_results", count=len(results_ocr) - 5))
                        of_hint = of_summary(p.get("on_fail", "stop"))
                        if of_hint:
                            log.append(f"  → {of_hint}")
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "rect",
                                "color": (0, 0, 200),
                                "x": rx,
                                "y": ry,
                                "w": rw,
                                "h": rh,
                            }
                        )
                        _fatal(idx, _dry_fail_fate(p.get("on_fail", "stop")))
                        continue

                    try:
                        num = float(m.group())
                    except (ValueError, TypeError):
                        log.append(
                            T("test.digit_invalid", idx=idx + 1, text=m.group(), pattern=pattern)
                        )
                        of_hint = of_summary(p.get("on_fail", "stop"))
                        if of_hint:
                            log.append(f"  → {of_hint}")
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "rect",
                                "color": (0, 0, 200),
                                "x": rx,
                                "y": ry,
                                "w": rw,
                                "h": rh,
                            }
                        )
                        _fatal(idx, _dry_fail_fate(p.get("on_fail", "stop")))
                        continue

                    _cmp_ops = {
                        ">": lambda a, b: a > b,
                        "<": lambda a, b: a < b,
                        ">=": lambda a, b: a >= b,
                        "<=": lambda a, b: a <= b,
                        "==": lambda a, b: a == b,
                        "!=": lambda a, b: a != b,
                    }
                    passed = op in _cmp_ops and _cmp_ops[op](num, val)
                    status = "✅" if passed else "❌"
                    log.append(
                        f"[{idx + 1}] 🔢 {num} {op} {val}  {status}   OCR:「{combined[:40]}」"
                    )

                    markers.append(
                        {
                            "step": idx + 1,
                            "shape": "rect",
                            "color": (0, 200, 0) if passed else (0, 0, 200),
                            "x": rx,
                            "y": ry,
                            "w": rw,
                            "h": rh,
                        }
                    )

                    if not passed:
                        of_hint = of_summary(p.get("on_fail", "stop"))
                        if of_hint:
                            log.append(f"  → {of_hint}")
                        _fatal(idx, _dry_fail_fate(p.get("on_fail", "stop")))

                elif step.type == "sum":
                    p = step.params
                    r = _resolve(p.get("roi", {}))
                    if not any(r.get(k, 0) != 0 for k in ("x", "y", "w", "h")):
                        log.append(T("test.sum_no_roi", idx=idx + 1))
                        continue
                    roi_img = crop_roi(img, r)
                    if roi_img is None:
                        log.append(T("test.roi_invalid", idx=idx + 1))
                        continue
                    results_ocr = recognize(
                        roi_img, preprocess=False, max_side_len=0, min_confidence=0.25
                    )
                    total, count = _main_loop_mod.sum_numbers(
                        " ".join(res.text for res in results_ocr)
                    )
                    rx, ry = r.get("x", 0), r.get("y", 0)
                    rw, rh = r.get("w", 0), r.get("h", 0)
                    markers.append(
                        {
                            "step": idx + 1,
                            "shape": "rect",
                            "color": (0, 200, 0) if count else (0, 0, 200),
                            "x": rx,
                            "y": ry,
                            "w": rw,
                            "h": rh,
                        }
                    )
                    if not count:
                        log.append(T("test.sum_no_number", idx=idx + 1))
                        continue
                    log.append(T("test.sum_result", idx=idx + 1, total=total, count=count))

                elif step.type == "key":
                    p = step.params
                    k = p.get("key", "")
                    hm = p.get("hold_ms", 0)
                    s = T("test.key_hold", ms=hm) if hm else T("test.key_press")
                    ad = p.get("after_delay_ms", 0) or 0
                    if ad:
                        s += " " + T("summary.format_after_delay", ms=ad)
                    log.append(T("test.key_action", idx=idx + 1, action=s, key=k))
                    if not k:
                        _fatal(idx, "terminal")  # 引擎：key_empty 直接 stop

                elif step.type == "type_text":
                    p = step.params
                    txt = p.get("text", "")
                    ad = p.get("after_delay_ms", 0) or 0
                    log.append(
                        T("test.type_text_action", idx=idx + 1, text=str(txt)[:30])
                        + (f" {T('summary.format_after_delay', ms=ad)}" if ad else "")
                    )
                    if not isinstance(txt, str) or not txt:
                        _fatal(idx, "terminal")  # 引擎：type_text_empty 直接 stop

                elif step.type == "wait":
                    p = step.params
                    log.append(T("test.wait", idx=idx + 1, ms=p.get("ms", 500)))

                elif step.type == "jump":
                    rid = step.params.get("rule_id", "")
                    name = resolve_rule_name(rid, lambda: list(win._rules))
                    log.append(T("test.jump", idx=idx + 1, name=name))
                    _fatal(idx, "terminal")  # 引擎：jump 必定離開本規則

                elif step.type == "match_image":
                    p = step.params
                    tmpl_data = p.get("template_data", "")
                    tmpl_path = p.get("template", "")
                    if not tmpl_data.strip() and not tmpl_path.strip():
                        log.append(T("test.template_not_set", idx=idx + 1))
                        _fatal(idx, "terminal")  # 引擎：template_empty 直接 stop
                        continue
                    roi = _resolve(p.get("roi", {}))
                    threshold = p.get("threshold", 0.8)
                    match_color = p.get("match_color", False)
                    color_tolerance = p.get("color_tolerance", 100)
                    color_mask = p.get("color_mask")
                    task_path = (
                        str(_rule_engine.get_tasks_dir() / f"{win._current_task}.json")
                        if win._current_task
                        else None
                    )
                    cs = _rule_engine.get_effective_capture_size(p, task_path or "")
                    # 與圖片比對／主循環同源：客戶區尺寸必須用 GetClientRect 的
                    # 真實值（_client_rect），不可用 rect - chrome 漏掉右／下邊框。
                    cur_size = [_client_rect[2], _client_rect[3]] if _client_rect else None
                    results, best_below = _main_loop_mod.match_template(
                        img,
                        tmpl_path,
                        roi,
                        threshold,
                        template_data=tmpl_data or None,
                        capture_size=cs,
                        current_size=cur_size,
                        match_color=match_color,
                        color_tolerance=color_tolerance,
                        color_mask=color_mask,
                        return_best=True,
                    )
                    tmpl_name = (
                        T("test.template_embedded") if tmpl_data.strip() else Path(tmpl_path).stem
                    )
                    logging.debug(
                        "rule_test: match_image '%s' thresh=%.2f roi=%s",
                        tmpl_name,
                        threshold,
                        {
                            k: round(v, 3) if isinstance(v, (int, float)) else v
                            for k, v in roi.items()
                        }
                        if isinstance(roi, dict)
                        else roi,
                    )
                    if results:
                        m = results[0]
                        cx, cy = m.center_x, m.center_y
                        last_center = (cx, cy)
                        log.append(
                            T(
                                "test.template_hit",
                                idx=idx + 1,
                                name=tmpl_name,
                                confidence=f"{m.confidence:.2f}",
                                x=m.x,
                                y=m.y,
                                w=m.w,
                                h=m.h,
                            )
                        )
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "rect",
                                "color": (0, 200, 0),
                                "x": m.x,
                                "y": m.y,
                                "w": m.w,
                                "h": m.h,
                            }
                        )
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "point",
                                "color": (0, 200, 0),
                                "x": cx,
                                "y": cy,
                            }
                        )
                        ad = p.get("after_delay_ms", 0) or 0
                        if ad:
                            log.append(T("summary.format_after_delay", ms=ad))
                    else:
                        rx, ry = roi.get("x", 0), roi.get("y", 0)
                        rw = roi.get("w", img.shape[1]) or img.shape[1]
                        rh = roi.get("h", img.shape[0]) or img.shape[0]
                        of_hint = of_summary(p.get("on_fail", "stop"))
                        of_suffix = f" → {of_hint}" if of_hint else ""
                        log.append(
                            T(
                                "test.template_miss",
                                idx=idx + 1,
                                name=tmpl_name,
                                threshold=f"{round(threshold * 100)}%",
                                best_pct=f"{best_below * 100:.0f}",
                                suffix=of_suffix,
                            )
                        )
                        scales = _main_loop_mod.scale_candidates(cs, cur_size, img.shape[1])
                        source_text = f"{cs[0]}×{cs[1]}" if cs else T("img_compare.source_unknown")
                        current_text = (
                            f"{cur_size[0]}×{cur_size[1]}"
                            if cur_size
                            else f"{img.shape[1]}×{img.shape[0]}"
                        )
                        if scales:
                            scale_text = (
                                ", ".join(f"{s:.2f}" for s in scales)
                                if cs
                                else f"{scales[0]:.2f}~{scales[-1]:.2f}"
                            )
                        else:
                            scale_text = "-"
                        hint = (
                            T("img_compare.scale_hint")
                            if cs and not any(abs(s - 1.0) < 1e-6 for s in scales)
                            else ""
                        )
                        log.append(
                            T(
                                "test.template_scale_diag",
                                source=source_text,
                                current=current_text,
                                scales=scale_text,
                                hint=hint,
                            )
                        )
                        if match_color and best_below >= threshold:
                            note_key = (
                                "test.template_color_mask_note"
                                if color_mask
                                else "test.template_color_note"
                            )
                            log.append(T(note_key, tolerance=color_tolerance))
                        _fatal(idx, _dry_fail_fate(p.get("on_fail", "stop")))
                        markers.append(
                            {
                                "step": idx + 1,
                                "shape": "rect",
                                "color": (0, 0, 200),
                                "x": rx,
                                "y": ry,
                                "w": rw,
                                "h": rh,
                            }
                        )

                elif step.type == "color_detect":
                    p = step.params
                    rgb = _main_loop_mod._parse_hex_color(p.get("color", ""))
                    if rgb is None:
                        log.append(
                            T(
                                "test.color_invalid",
                                idx=idx + 1,
                                color=str(p.get("color", "")),
                            )
                        )
                        _fatal(idx, "terminal")  # 引擎：color_invalid 直接 stop
                    else:
                        roi = _resolve(p.get("roi", {}))
                        try:
                            tolerance = max(0, min(255, int(p.get("tolerance", 40))))
                        except (TypeError, ValueError):
                            tolerance = 40
                        try:
                            min_percent = max(0.0, min(100.0, float(p.get("min_percent", 50))))
                        except (TypeError, ValueError):
                            min_percent = 50.0
                        rx, ry = roi.get("x", 0), roi.get("y", 0)
                        rw = roi.get("w", img.shape[1]) or img.shape[1]
                        rh = roi.get("h", img.shape[0]) or img.shape[0]
                        rx2 = min(img.shape[1], int(rx) + int(rw))
                        ry2 = min(img.shape[0], int(ry) + int(rh))
                        region = img[ry:ry2, rx:rx2] if rx2 > rx and ry2 > ry else img
                        fraction = _main_loop_mod._color_match_fraction(region, rgb, tolerance)
                        pct = fraction * 100
                        expect_absent = p.get("expect", "present") == "absent"
                        # 反向條件（expect=absent）：顏色少於門檻才算通過
                        passed = (pct < min_percent) if expect_absent else (pct >= min_percent)
                        if passed:
                            if expect_absent:
                                log.append(
                                    T(
                                        "test.color_absent_hit",
                                        idx=idx + 1,
                                        color=p.get("color", ""),
                                        percent=f"{pct:.0f}",
                                        min_percent=f"{min_percent:.0f}",
                                    )
                                )
                            else:
                                log.append(
                                    T(
                                        "test.color_hit",
                                        idx=idx + 1,
                                        color=p.get("color", ""),
                                        percent=f"{pct:.0f}",
                                    )
                                )
                            markers.append(
                                {
                                    "step": idx + 1,
                                    "shape": "rect",
                                    "color": (0, 200, 0),
                                    "x": rx,
                                    "y": ry,
                                    "w": rw,
                                    "h": rh,
                                }
                            )
                        else:
                            if expect_absent:
                                log.append(
                                    T(
                                        "test.color_absent_miss",
                                        idx=idx + 1,
                                        color=p.get("color", ""),
                                        percent=f"{pct:.0f}",
                                        min_percent=f"{min_percent:.0f}",
                                    )
                                )
                            else:
                                log.append(
                                    T(
                                        "test.color_miss",
                                        idx=idx + 1,
                                        color=p.get("color", ""),
                                        percent=f"{pct:.0f}",
                                        min_percent=f"{min_percent:.0f}",
                                    )
                                )
                            _fatal(idx, _dry_fail_fate(p.get("on_fail", "stop")))
                            markers.append(
                                {
                                    "step": idx + 1,
                                    "shape": "rect",
                                    "color": (0, 0, 200),
                                    "x": rx,
                                    "y": ry,
                                    "w": rw,
                                    "h": rh,
                                }
                            )

                else:
                    log.append(T("test.unknown_step", idx=idx + 1, type=step.type))

            except Exception as e:
                log.append(f"[{idx + 1}] ⚠ {type(e).__name__}: {e}")
            if idx in dead_steps:
                dead_lines.update(range(line_start, len(log)))

        if dead_lines:
            log.insert(2, T("test.dead_legend"))
            dead_lines = {d + 1 for d in dead_lines}

        return markers, log, dead_lines

    # ── annotation drawing ──

    def _draw_test_annotations(self, img, markers):
        import cv2

        h, w = img.shape[:2]
        overlay = np.zeros_like(img, dtype=np.uint8)

        for m in markers:
            color = m.get("color", (0, 255, 0))
            shape = m.get("shape", "")
            if shape == "rect":
                x = max(0, m["x"])
                y = max(0, m["y"])
                rw = min(w - x, m["w"])
                rh = min(h - y, m["h"])
                if rw > 0 and rh > 0:
                    cv2.rectangle(overlay, (x, y), (x + rw, y + rh), color, -1)
            elif shape == "point":
                cv2.circle(overlay, (m["x"], m["y"]), 6, color, -1)
            elif shape == "click":
                cx, cy = m["x"], m["y"]
                cv2.line(overlay, (cx - 15, cy), (cx + 15, cy), color, 3)
                cv2.line(overlay, (cx, cy - 15), (cx, cy + 15), color, 3)
                cv2.circle(overlay, (cx, cy), 6, color, -1)
            elif shape == "drag":
                cv2.arrowedLine(overlay, (m["x1"], m["y1"]), (m["x2"], m["y2"]), color, 2)
                cv2.circle(overlay, (m["x1"], m["y1"]), 4, color, -1)

        target = img.copy()
        cv2.addWeighted(overlay, 0.25, target, 0.75, 0, target)

        for m in markers:
            color = m.get("color", (0, 255, 0))
            step = m.get("step", 0)
            shape = m.get("shape", "")
            if shape == "rect":
                x = max(0, m["x"])
                y = max(0, m["y"])
                rw = min(w - x, m["w"])
                rh = min(h - y, m["h"])
                if rw > 0 and rh > 0:
                    cv2.rectangle(target, (x, y), (x + rw - 1, y + rh - 1), color, 2)
                    if step:
                        cv2.putText(
                            target,
                            str(step),
                            (x + 4, y + 16),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            0.55,
                            (255, 255, 255),
                            2,
                        )
                        cv2.putText(
                            target,
                            str(step),
                            (x + 4, y + 16),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            0.55,
                            color,
                            1,
                        )
            elif shape == "click":
                if step:
                    cx, cy = m["x"], m["y"]
                    cv2.putText(
                        target,
                        str(step),
                        (cx + 14, cy + 5),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.55,
                        (255, 255, 255),
                        2,
                    )
                    cv2.putText(
                        target,
                        str(step),
                        (cx + 14, cy + 5),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.55,
                        color,
                        1,
                    )
            elif shape == "drag":
                if step:
                    sx, sy = m["x1"], m["y1"]
                    cv2.putText(
                        target,
                        str(step),
                        (sx + 6, sy - 6),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.55,
                        (255, 255, 255),
                        2,
                    )
                    cv2.putText(
                        target,
                        str(step),
                        (sx + 6, sy - 6),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.55,
                        color,
                        1,
                    )

        return target
