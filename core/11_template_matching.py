import base64
import logging
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional

import cv2
import numpy as np

log = logging.getLogger(__name__)


@dataclass
class MatchResult:
    x: int
    y: int
    w: int
    h: int
    confidence: float
    template_name: str = ""
    center_x: int = field(init=False)
    center_y: int = field(init=False)

    def __post_init__(self):
        self.center_x = self.x + self.w // 2
        self.center_y = self.y + self.h // 2

    @property
    def text(self) -> str:
        return self.template_name


def img_to_b64(img: np.ndarray) -> str:
    _, buf = cv2.imencode(".png", img)
    return base64.b64encode(buf).decode("ascii")


def b64_to_img(data: str) -> Optional[np.ndarray]:
    try:
        buf = base64.b64decode(data)
        arr = np.frombuffer(buf, dtype=np.uint8)
        return cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception:
        return None


MIN_TEMPLATE_SIDE = 4  # 模板裁切最小邊長（px），小於此視為無效
MAX_COLOR_MASK_COLORS = 8


def crop_template_b64(b64: str, x: int, y: int, w: int, h: int) -> Optional[str]:
    """從內嵌 base64 模板裁切子區塊，回傳新 base64（PNG）。

    邊界自動 clamp；裁切後任一邊 < MIN_TEMPLATE_SIDE 或輸入非法回 None。
    """
    img = b64_to_img(b64)
    if img is None or w <= 0 or h <= 0:
        return None
    ih, iw = img.shape[:2]
    x0 = max(0, min(iw, x))
    y0 = max(0, min(ih, y))
    x1 = max(0, min(iw, x + w))
    y1 = max(0, min(ih, y + h))
    if x1 - x0 < MIN_TEMPLATE_SIDE or y1 - y0 < MIN_TEMPLATE_SIDE:
        return None
    return img_to_b64(img[y0:y1, x0:x1])


def margins_from_rect(
    x: int, y: int, w: int, h: int, img_w: int, img_h: int
) -> tuple[int, int, int, int]:
    """選取矩形 → 四邊距 (left, top, right, bottom)，以原圖邊界為基準（px）。"""
    return x, y, max(0, img_w - (x + w)), max(0, img_h - (y + h))


def rect_from_margins(
    margins: tuple[int, int, int, int], img_w: int, img_h: int
) -> tuple[int, int, int, int]:
    """四邊距 → 選取矩形 (x, y, w, h)。

    呼叫端需先以 clamp_margins 保證可行性（left+right ≤ img_w、top+bottom ≤ img_h），
    本函式保持誠實、不隱藏呼叫端 bug。
    """
    left, top, right, bottom = margins
    return left, top, img_w - left - right, img_h - top - bottom


def clamp_margins(
    margins: tuple[int, int, int, int], img_w: int, img_h: int, min_side: int
) -> tuple[int, int, int, int]:
    """收斂四邊距到合法範圍：各邊 ≥ 0，且對邊和 ≤ 對應尺寸 − min_side。

    依序 clamp（先左後右、先上後下），結果必然滿足交叉限制，重複呼叫為不變式（idempotent）。
    """
    left, top, right, bottom = margins
    left = max(0, min(left, img_w - min_side - right))
    right = max(0, min(right, img_w - min_side - left))
    top = max(0, min(top, img_h - min_side - bottom))
    bottom = max(0, min(bottom, img_h - min_side - top))
    return left, top, right, bottom


def _resolve_template(template_path: str) -> Optional[Path]:
    p = Path(template_path)
    if p.is_absolute() and p.exists():
        return p
    project_root = Path(__file__).resolve().parent.parent
    candidate = project_root / "images" / p.name
    if candidate.exists():
        return candidate
    from core._paths import _is_frozen, get_data_path

    if _is_frozen():
        candidate = Path(get_data_path("images")) / p.name
        if candidate.exists():
            return candidate
    return None


@lru_cache(maxsize=64)
def _decode_template(template_data: str):
    """解碼 inline base64 模板為 BGR，跨幀複用。

    回傳值是 numpy 陣列的引用，呼叫端不得就地修改。
    """
    return b64_to_img(template_data)


def clear_template_cache():
    """清除 inline 模板解碼快取（供測試或模板變更後重載）。"""
    _decode_template.cache_clear()


def scale_candidates(
    capture_size: Optional[list],
    current_size: Optional[list],
    image_width: int,
    scale_range: Optional[tuple[float, float]] = (0.7, 1.3),
    scale_step: float = 0.05,
) -> list[float]:
    """回傳此幀要嘗試的模板縮放比例。

    缺少 current_size 時用完整影像寬度，不用 ROI 寬度；ROI 只是搜尋範圍，
    不是目前視窗尺寸。
    """
    if capture_size is not None and len(capture_size) == 2 and capture_size[0] > 0:
        current_w = current_size[0] if current_size else image_width
        center = current_w / capture_size[0]
        center = max(0.5, min(2.0, center))
        scales = [round(center * s, 4) for s in (0.9, 0.95, 1.0, 1.05, 1.1)]
        return [s for s in scales if 0.5 <= s <= 2.0]
    if scale_range is None:
        return [1.0]
    num = int((scale_range[1] - scale_range[0]) / scale_step) + 1
    return [round(scale_range[0] + i * scale_step, 4) for i in range(num)]


def build_color_mask(template_bgr: np.ndarray, color_mask: Optional[dict]) -> Optional[np.ndarray]:
    """建立「要檢查顏色」的模板像素遮罩。

    color_mask["colors"] 使用 RGB；template_bgr 是 OpenCV BGR。mode="ignore"
    表示選取色是背景（排除後只檢查前景），mode="keep" 表示只檢查選取色。
    無效、沒有顏色、或遮罩內沒有像素時回傳 None，呼叫端退回舊的整張比對。
    """
    if not isinstance(color_mask, dict):
        return None
    colors = color_mask.get("colors")
    if not isinstance(colors, (list, tuple)) or not colors:
        return None
    mode = str(color_mask.get("mode", "ignore")).strip().lower()
    if mode not in ("ignore", "keep"):
        return None
    try:
        tolerance = max(0, min(255, int(color_mask.get("tolerance", 0))))
    except (TypeError, ValueError):
        return None
    if (
        not isinstance(template_bgr, np.ndarray)
        or template_bgr.ndim != 3
        or template_bgr.shape[2] != 3
    ):
        return None
    tmpl = template_bgr.astype(np.int16)
    near = np.zeros(template_bgr.shape[:2], dtype=bool)
    for color in colors[:MAX_COLOR_MASK_COLORS]:
        if not isinstance(color, (list, tuple)) or len(color) != 3:
            continue
        try:
            r, g, b = (max(0, min(255, int(v))) for v in color)
        except (TypeError, ValueError):
            continue
        diff = np.abs(tmpl - np.array((b, g, r), dtype=np.int16))
        near |= diff.max(axis=2) <= tolerance
    if not near.any():
        return None
    check = ~near if mode == "ignore" else near
    return check if check.any() else None


def match_template(
    img: np.ndarray,
    template_path: str,
    roi: Optional[dict] = None,
    threshold: float = 0.8,
    max_results: int = 5,
    scale_range: Optional[tuple[float, float]] = (0.7, 1.3),
    scale_step: float = 0.05,
    template_data: Optional[str] = None,
    capture_size: Optional[list] = None,
    current_size: Optional[list] = None,
    match_color: bool = False,
    color_tolerance: float = 0,
    color_mask: Optional[dict] = None,
    return_best: bool = False,
) -> list[MatchResult] | tuple[list[MatchResult], float]:
    if template_data:
        template_bgr = _decode_template(template_data)
        tmpl_name = "inline"
        if template_bgr is None:
            log.warning("模板 base64 解碼失敗")
            return ([], -1.0) if return_best else []
    else:
        resolved = _resolve_template(template_path)
        if resolved is None:
            log.warning("模板檔案不存在: %s", template_path)
            return ([], -1.0) if return_best else []
        template_bgr = cv2.imread(str(resolved), cv2.IMREAD_COLOR)
        if template_bgr is None:
            log.warning("模板讀取失敗: %s", resolved)
            return ([], -1.0) if return_best else []
        tmpl_name = Path(template_path).stem

    if not match_color:
        template = cv2.cvtColor(template_bgr, cv2.COLOR_BGR2GRAY)
    else:
        template = template_bgr  # ponytail: 保留 BGR 三通道，顏色差異會影響 TM_CCOEFF_NORMED 信心度
    th, tw = template.shape[:2]
    color_mask_arr = None
    if match_color and color_tolerance > 0 and color_mask:
        color_mask_arr = build_color_mask(template_bgr, color_mask)

    if roi is not None and any(roi.get(k, 0) != 0 for k in ("w", "h")):
        h, w = img.shape[:2]
        x1 = max(0, int(roi["x"]))
        y1 = max(0, int(roi["y"]))
        x2 = min(w, int(roi["x"]) + int(roi["w"]))
        y2 = min(h, int(roi["y"]) + int(roi["h"]))
        if x2 > x1 and y2 > y1:
            search_bgr = img[y1:y2, x1:x2]
            offset_x, offset_y = x1, y1
        else:
            search_bgr = img
            offset_x = offset_y = 0
    else:
        search_bgr = img
        offset_x = offset_y = 0

    if not match_color:
        search_img = cv2.cvtColor(search_bgr, cv2.COLOR_BGR2GRAY)
    else:
        search_img = search_bgr
    min_side = 8

    scales = scale_candidates(capture_size, current_size, img.shape[1], scale_range, scale_step)

    matches = []
    best_below = -1.0
    for scale in scales:
        sw = max(min_side, int(tw * scale))
        sh = max(min_side, int(th * scale))
        if sw > search_img.shape[1] or sh > search_img.shape[0]:
            continue
        if scale == 1.0:
            scaled = template
        else:
            interpolation = cv2.INTER_LINEAR if scale > 1.0 else cv2.INTER_AREA
            scaled = cv2.resize(template, (sw, sh), interpolation=interpolation)

        result_map = cv2.matchTemplate(search_img, scaled, cv2.TM_CCOEFF_NORMED)
        if return_best and result_map.size > 0:
            map_max = float(result_map.max())
            if map_max > best_below:
                best_below = map_max
        locations = np.where(result_map >= threshold)
        for pt in zip(*locations[::-1]):
            matches.append(
                MatchResult(
                    x=int(pt[0]) + offset_x,
                    y=int(pt[1]) + offset_y,
                    w=sw,
                    h=sh,
                    confidence=float(result_map[pt[1], pt[0]]),
                    template_name=tmpl_name,
                )
            )

    if not matches:
        return ([], best_below) if return_best else []

    # non-maximum suppression across all scales
    matches.sort(key=lambda m: m.confidence, reverse=True)
    kept = []
    for m in matches:
        overlap = False
        for k in kept:
            ix = max(m.x, k.x)
            iy = max(m.y, k.y)
            ix2 = min(m.x + m.w, k.x + k.w)
            iy2 = min(m.y + m.h, k.y + k.h)
            if ix < ix2 and iy < iy2:
                overlap_area = (ix2 - ix) * (iy2 - iy)
                min_area = min(m.w * m.h, k.w * k.h)
                if min_area > 0 and overlap_area / min_area > 0.5:
                    overlap = True
                    break
        if not overlap:
            kept.append(m)
        if len(kept) >= max_results:
            break

    # ponytail: 第二階段 — 顏色差異驗證（只對 match_color 啟用時生效）
    if match_color and color_tolerance > 0 and kept:
        filtered = []
        for m in kept:
            x1 = max(0, m.x - offset_x)
            y1 = max(0, m.y - offset_y)
            x2 = min(search_bgr.shape[1], x1 + m.w)
            y2 = min(search_bgr.shape[0], y1 + m.h)
            if x2 <= x1 or y2 <= y1:
                continue
            crop = search_bgr[y1:y2, x1:x2]
            if crop.shape[:2] != template_bgr.shape[:2]:
                crop = cv2.resize(
                    crop,
                    (template_bgr.shape[1], template_bgr.shape[0]),
                )
            diff = cv2.absdiff(crop, template_bgr)
            if color_mask_arr is not None and color_mask_arr.shape == diff.shape[:2]:
                diff = diff[color_mask_arr]
                if diff.size == 0:
                    continue
            dist = float(np.mean(diff))
            if dist <= color_tolerance:
                filtered.append(m)
        kept = filtered

    return (kept, best_below) if return_best else kept


def nms_suppress(matches: list[MatchResult], iou_threshold: float = 0.5) -> list[MatchResult]:
    if not matches:
        return []
    matches = sorted(matches, key=lambda m: m.confidence, reverse=True)
    kept = []
    for m in matches:
        overlap = False
        for k in kept:
            ix = max(m.x, k.x)
            iy = max(m.y, k.y)
            ix2 = min(m.x + m.w, k.x + k.w)
            iy2 = min(m.y + m.h, k.y + k.h)
            if ix < ix2 and iy < iy2:
                overlap_area = (ix2 - ix) * (iy2 - iy)
                union = m.w * m.h + k.w * k.h - overlap_area
                if union > 0 and overlap_area / union > iou_threshold:
                    overlap = True
                    break
        if not overlap:
            kept.append(m)
    return kept


if __name__ == "__main__":
    print("=== Template Matching Self-Check ===\n")

    # non-uniform pattern so TM_CCOEFF_NORMED has variance
    img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.rectangle(img, (10, 10), (30, 30), (180, 200, 220), -1)
    cv2.rectangle(img, (15, 15), (25, 25), (50, 60, 70), -1)  # inner rect for variance
    template = img[10:31, 10:31].copy()

    import tempfile

    tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    tmp.close()
    cv2.imwrite(tmp.name, template)
    tmp_path = Path(tmp.name)

    results = match_template(img, tmp_path, threshold=0.5)
    assert len(results) >= 1, f"expected at least 1 match, got {len(results)}"
    assert results[0].x == 10
    assert results[0].y == 10
    assert results[0].w == 21
    assert results[0].h == 21
    assert results[0].center_x == 10 + 21 // 2
    assert results[0].center_y == 10 + 21 // 2
    assert results[0].confidence >= 0.5
    assert results[0].text == Path(tmp_path).stem
    print("  [OK] match_template basic match")

    # no match
    blank = np.zeros((100, 100, 3), dtype=np.uint8)
    no_match = match_template(blank, tmp_path, threshold=0.9)
    assert len(no_match) == 0
    print("  [OK] match_template no match (blank image)")

    # nonexistent template
    missing = match_template(img, "nonexistent.png", threshold=0.5)
    assert len(missing) == 0
    print("  [OK] match_template missing template returns empty")

    # NMS
    matches = [
        MatchResult(x=10, y=10, w=20, h=20, confidence=0.9),
        MatchResult(x=12, y=12, w=20, h=20, confidence=0.8),
        MatchResult(x=100, y=100, w=20, h=20, confidence=0.7),
    ]
    suppressed = nms_suppress(matches, iou_threshold=0.3)
    assert len(suppressed) == 2, f"NMS should keep 2, got {len(suppressed)}"
    assert suppressed[0].confidence == 0.9
    assert suppressed[1].confidence == 0.7
    print("  [OK] nms_suppress removes overlapping matches")

    # MatchResult quacks like OcrResult for center_x/center_y/text
    mr = MatchResult(x=5, y=5, w=10, h=10, confidence=0.95, template_name="btn_ok")
    assert mr.center_x == 10
    assert mr.center_y == 10
    assert mr.text == "btn_ok"
    print("  [OK] MatchResult center_x/center_y/text compatibility")

    # ── Multi-scale matching ──
    # create a 48x48 template (with inner variance), place at 20x20
    # then 2x larger (96x96) at 80x80 — same pattern, scaled
    big_img = np.zeros((200, 200, 3), dtype=np.uint8)
    cv2.rectangle(big_img, (20, 20), (68, 68), (120, 140, 160), -1)
    cv2.rectangle(big_img, (30, 30), (58, 58), (50, 60, 70), -1)  # inner variance
    cv2.rectangle(big_img, (80, 80), (176, 176), (120, 140, 160), -1)  # 96x96
    cv2.rectangle(big_img, (100, 100), (156, 156), (50, 60, 70), -1)  # inner variance
    tiny_tpl = big_img[20:68, 20:68].copy()
    tmp2 = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    tmp2.close()
    cv2.imwrite(tmp2.name, tiny_tpl)
    tmp2_path = Path(tmp2.name)

    # single-scale should only find the exact-size match
    single = match_template(big_img, tmp2_path, threshold=0.5, scale_range=None)
    assert len(single) >= 1, "single-scale should find the 48x48 match"
    assert single[0].w == 48 and single[0].h == 48
    print(f"  [OK] single-scale finds 48x48 (confidence={single[0].confidence:.3f})")

    # multi-scale should find both sizes
    multi = match_template(
        big_img, tmp2_path, threshold=0.5, scale_range=(0.5, 2.0), scale_step=0.1
    )
    assert len(multi) >= 2, f"multi-scale should find both, got {len(multi)}"
    sizes = {(m.w, m.h) for m in multi}
    assert (48, 48) in sizes, "should include 48x48 match"
    has_larger = any(w >= 80 and h >= 80 for w, h in sizes)
    assert has_larger, f"should include larger match, sizes={sizes}"
    print(f"  [OK] multi-scale finds both sizes: {sizes}")

    # scale_range defaults work
    default = match_template(big_img, tmp2_path, threshold=0.5)
    assert len(default) >= 1
    print("  [OK] default scale_range=(0.7,1.3) step=0.05 finds match")

    # ── Cross-resolution via capture_size ──
    high_res_img = np.zeros((200, 200, 3), dtype=np.uint8)
    cv2.rectangle(high_res_img, (40, 40), (80, 80), (100, 150, 200), -1)
    cv2.rectangle(high_res_img, (50, 50), (70, 70), (30, 40, 50), -1)
    cropped = high_res_img[40:81, 40:81].copy()
    # simulate lower resolution (80%)
    low_res_img = cv2.resize(high_res_img, (160, 160), interpolation=cv2.INTER_AREA)
    # encode template as base64 (like real tasks)
    _, buf = cv2.imencode(".png", cropped)
    tpl_b64 = base64.b64encode(buf).decode("ascii")

    # matching at same res with exact capture_size
    same = match_template(
        high_res_img,
        "",
        threshold=0.5,
        template_data=tpl_b64,
        capture_size=[200, 200],
        current_size=[200, 200],
    )
    assert len(same) >= 1, "same res with capture_size should match"
    print(f"  [OK] capture_size same-res match ({len(same)} found)")

    # matching at 80% res with capture_size → should trigger ±range scaling
    cross = match_template(
        low_res_img,
        "",
        threshold=0.5,
        template_data=tpl_b64,
        capture_size=[200, 200],
        current_size=[160, 160],
    )
    assert len(cross) >= 1, f"cross-res (200→160) should match via scale range, got {len(cross)}"
    print(f"  [OK] capture_size cross-res 200→160 match ({len(cross)} found)")

    # capture_size without current_size → use search_bgr.shape
    no_current = match_template(
        low_res_img,
        "",
        threshold=0.5,
        template_data=tpl_b64,
        capture_size=[200, 200],
        current_size=None,
    )
    assert len(no_current) >= 1, "should fallback to search_bgr width"
    print(f"  [OK] capture_size without current_size fallback ({len(no_current)} found)")

    # ── color_tolerance second-stage filter ──
    color_img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.rectangle(color_img, (10, 10), (30, 30), (180, 200, 220), -1)
    cv2.rectangle(color_img, (15, 15), (25, 25), (50, 60, 70), -1)
    color_tpl = color_img[10:31, 10:31].copy()
    tmp3 = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
    tmp3.close()
    cv2.imwrite(tmp3.name, color_tpl)
    tmp3_path = Path(tmp3.name)

    # same color → should match (tolerance=100 is generous enough)
    same_color = match_template(
        color_img,
        tmp3_path,
        threshold=0.5,
        match_color=True,
        color_tolerance=100,
    )
    assert len(same_color) >= 1, "same-color should pass color_tolerance"
    print(f"  [OK] color_tolerance: same-color passes ({len(same_color)} match)")

    # different color (blue template vs red square at same position, same shape) → should reject
    diff_color_img = np.zeros((100, 100, 3), dtype=np.uint8)
    cv2.rectangle(diff_color_img, (10, 10), (30, 30), (0, 0, 255), -1)  # pure red
    cv2.rectangle(diff_color_img, (15, 15), (25, 25), (0, 0, 200), -1)
    diff_color = match_template(
        diff_color_img,
        tmp3_path,
        threshold=0.5,
        match_color=True,
        color_tolerance=100,
    )
    assert len(diff_color) == 0, "blue-vs-red should be rejected by color_tolerance"
    print(f"  [OK] color_tolerance: blue-vs-red rejected (got {len(diff_color)})")

    # match_color=False → color_tolerance ignored → shape-only match works
    gray_match = match_template(
        diff_color_img,
        tmp3_path,
        threshold=0.5,
        match_color=False,
        color_tolerance=100,
    )
    assert len(gray_match) >= 1, "match_color=False should ignore color_tolerance"
    print(f"  [OK] color_tolerance: match_color=False ignores filter ({len(gray_match)} match)")

    # ── color_mask: 只檢查選定顏色，忽略背景 ──
    bg_rgb = [220, 200, 180]  # template 外框 BGR (180,200,220)
    fg_rgb = [70, 60, 50]  # template 內框 BGR (50,60,70)
    ignore_bg = {"colors": [bg_rgb], "tolerance": 10, "mode": "ignore"}
    masked = match_template(
        diff_color_img,
        tmp3_path,
        threshold=0.5,
        match_color=True,
        color_tolerance=100,
        color_mask=ignore_bg,
    )
    assert len(masked) >= 1, "ignore background should let inner match pass"
    print(f"  [OK] color_mask: ignore background ({len(masked)} match)")

    keep_fg = {"colors": [fg_rgb], "tolerance": 10, "mode": "keep"}
    masked_keep = match_template(
        diff_color_img,
        tmp3_path,
        threshold=0.5,
        match_color=True,
        color_tolerance=100,
        color_mask=keep_fg,
    )
    assert len(masked_keep) >= 1, "keep foreground should let inner match pass"
    print(f"  [OK] color_mask: keep foreground ({len(masked_keep)} match)")

    bad_mask = {"colors": [[255, 255, 255]], "tolerance": 10, "mode": "ignore"}
    masked_bad = match_template(
        diff_color_img,
        tmp3_path,
        threshold=0.5,
        match_color=True,
        color_tolerance=100,
        color_mask=bad_mask,
    )
    assert len(masked_bad) == 0, (
        "mask with no matching template pixels must fall back to full check"
    )
    print(f"  [OK] color_mask: invalid/empty mask falls back ({len(masked_bad)} match)")

    all_ignored = {"colors": [bg_rgb, fg_rgb], "tolerance": 10, "mode": "ignore"}
    assert build_color_mask(color_tpl, all_ignored) is None
    gray_with_mask = match_template(
        diff_color_img,
        tmp3_path,
        threshold=0.5,
        match_color=False,
        color_tolerance=100,
        color_mask=ignore_bg,
    )
    assert len(gray_with_mask) >= 1, "color_mask must not affect match_color=False"
    print("  [OK] color_mask: all-ignored returns None; match_color=False unaffected")

    tmp3_path.unlink(missing_ok=True)

    Path(tmp2_path).unlink(missing_ok=True)

    # ── Inline template decode cache ──
    _, buf = cv2.imencode(".png", template)
    tpl_b64 = base64.b64encode(buf).decode("ascii")

    clear_template_cache()
    r1 = match_template(img, "", threshold=0.5, template_data=tpl_b64)
    assert len(r1) >= 1, "inline b64 template should match"
    info1 = _decode_template.cache_info()
    r2 = match_template(img, "", threshold=0.5, template_data=tpl_b64)
    assert r2[0].x == r1[0].x and r2[0].y == r1[0].y
    assert r2[0].confidence == r1[0].confidence
    info2 = _decode_template.cache_info()
    assert info2.hits > info1.hits, "second identical call should hit decode cache"
    print(
        f"  [OK] inline decode cache hit (hits {info1.hits} -> {info2.hits}, equivalence preserved)"
    )

    clear_template_cache()
    assert _decode_template.cache_info().currsize == 0, "clear_template_cache should empty it"
    print("  [OK] clear_template_cache empties cache")

    # ── Margin helpers (trim steppers) ──
    assert margins_from_rect(5, 7, 10, 10, 30, 20) == (5, 7, 15, 3)
    assert rect_from_margins((5, 7, 15, 3), 30, 20) == (5, 7, 10, 10)
    assert margins_from_rect(0, 0, 30, 20, 30, 20) == (0, 0, 0, 0)
    print("  [OK] margins_from_rect / rect_from_margins roundtrip")

    # clamp: zero margins stay zero
    assert clamp_margins((0, 0, 0, 0), 48, 48, 4) == (0, 0, 0, 0)
    # clamp: negative margins -> 0
    assert clamp_margins((-3, -2, -1, 0), 48, 48, 4) == (0, 0, 0, 0)
    # clamp: cross-constraint (left too big shrinks right's room)
    assert clamp_margins((30, 0, 30, 0), 48, 48, 4) == (14, 0, 30, 0)
    assert clamp_margins((40, 0, 40, 0), 48, 48, 4) == (4, 0, 40, 0)
    # clamp: idempotent (clamping twice == once)
    m1 = clamp_margins((25, 30, 28, 26), 48, 48, 4)
    assert clamp_margins(m1, 48, 48, 4) == m1
    # clamp result always feasible
    for cand in ((10, 10, 10, 10), (0, 0, 0, 0), (40, 40, 40, 40)):
        left_m, top_m, right_m, bottom_m = clamp_margins(cand, 48, 48, 4)
        assert 0 <= left_m <= 48 and 0 <= right_m <= 48 and left_m + right_m <= 44
        assert 0 <= top_m <= 48 and 0 <= bottom_m <= 48 and top_m + bottom_m <= 44
    # tiny image (< min_side): clamps to all-zero without crash
    assert clamp_margins((3, 3, 3, 3), 3, 3, 4) == (0, 0, 0, 0)
    print("  [OK] clamp_margins cross-constraint / idempotence / tiny-image")

    print("\n=== All 19 tests passed ===")
