# 程式碼審查與修復指引（2026-12-28）

> 狀態：**只做查核，未修改任何正式程式碼**。所有結論均已以源碼行號覈實，並以實證腳本驗證。
> **更新（2026-12-29）**：表中可修項目（H1／H2／H3／P1／M1／M2／M3／M5）已全部修復並推送（`4ec847c..bb6962b`）。H2 採 A' 方案（縮小 `_engine_lock` 覆蓋＋逾時棄用引擎並換 executor＋daemon 序列執行器）。本文第 4 節引用的舊行號與 `ThreadPoolExecutor(max_workers=1)` 描述僅為修復前快照，現行實作請看 `core/02_ocr_engine.py`。
> 基線：`uv run python -m pytest --no-cov -q` → **1968 passed, 13 skipped**（108.56 s）。

---

## 目錄

1. [執行順序總表](#1-執行順序總表)
2. [優先 1：H1 `_update_has_detect` 一致性](#2-優先-1h1-_update_has_detect-一致性)
3. [優先 2：H3 prematch 解包](#3-優先-2h3-prematch-解包)
4. [優先 3：H2 OCR worker 逾時（原建議已推翻）](#4-優先-3h2-ocr-worker-逾時原建議已推翻)
5. [優先 4：M1 / M5](#5-優先-4m1--m5)
6. [優先 5：P1 / P2](#6-優先-5p1--p2)
7. [優先 6：M2 / M3 / M4 / M6](#7-優先-6m2--m3--m4--m6)
8. [已排除的懷疑項](#8-已排除的懷疑項)
9. [驗收清單](#9-驗收清單)

---

## 1. 執行順序總表

| 順序 | 編號 | 定位 | 結論 | 風險 |
|---|---|---|---|---|
| 1 | H1 | `core/05_main_loop.py:876-880` | ✅ 確認，一行修 | 低 |
| 2 | H3 | `core/11_template_matching.py:222/227/231` | ✅ 確認，影響面比初報更大 | 低 |
| 3 | P1 | `core/05_main_loop.py:248-260` | ✅ 確認，約 21x 提速 | 低 |
| 4 | M1 / M3 / M2 / M5 | 見各節 | ✅ 確認，小修 | 低～中 |
| 5 | H2 | `core/02_ocr_engine.py:17, 301-306, 38-53` | ❌ **初報修復建議已推翻**，需重新設計 | 高 |
| — | P2 | `core/05_main_loop.py:263-266` | ❌ **初報「降取樣」建議撤回** | 會導致誤點 |
| — | M4 / M6 | 見第 7 節 | ⬇️ 降級，不必修 | — |

---

## 2. 優先 1：H1 `_update_has_detect` 一致性

### 定位
- `core/05_main_loop.py:601-609`：`_DETECT_STEP_TYPES = frozenset({"detect", "compare", "match_image", "color_detect"})`，`_is_detect_step()` 另含 gated `sum`。
- `core/05_main_loop.py:876-880`：`_update_has_detect()` 只統計 `("detect", "match_image")`。
- `core/05_main_loop.py:3289`：静止帧跳过条件 `change_ratio < 0.02 and not self._should_process_static_frame()`。
- `core/05_main_loop.py:2906`：ROI 聚类预热门控 `if self._has_detect_rules:`。

### 实证
| 步驟型別 | `_is_detect_step` | `_has_detect_rules`（現行） | 靜止幀被跳過 |
|---|---|---|---|
| `detect` | True | True | 否 |
| `match_image` | True | True | 否 |
| `compare` | True | **False** | **是** |
| `color_detect` | True | **False** | **是** |
| `sum`（gated） | True | **False** | **是** |

只有 `compare`／`color_detect`／gated `sum` 的規則在畫面靜止時**永遠不會執行**，且吃不到聚类預熱。

### 建議改法
```python
def _update_has_detect(self):
    self._has_detect_rules = any(
        r.enabled and any(self._is_detect_step(s) for s in r.steps) for r in self._rules
    )
```

### 查核要點
- `_update_has_detect` 只在 `_load_rules()`（`:724`，本就在 `_rules_lock` 內）呼叫；`_is_detect_step` 是 classmethod 純函式，**無新鎖需求**。
- 模擬修復後 7 個案例（含 `tests/test_main_loop.py:1393-1439` 全部 3 個既有案例）全數通過。
- 副作用可控：靜止幀不再跳過，但 `_xframe_ocr_cache` 逐位元比對仍命中，不觸發真正 OCR；反而讓 gated `sum` 的 `_frame_count` 得以遞增，穩定判定與閘門逾時能正常推進（正面效果）。

### 配套測試
`tests/test_main_loop.py::test_should_process_static_frame` 補 `compare`、`color_detect`、`sum(gate=True)`、`sum(無 gate)` 四個案例。

---

## 3. 優先 2：H3 prematch 解包

### 定位
- `core/11_template_matching.py:222, 227, 231`：模板解碼失敗／模板檔不存在／模板讀取失敗皆 `return []`（list）。
- `core/11_template_matching.py:299, 348`：`return_best=True` 的正常回傳是 `(list, best_below)` tuple。
- `core/05_main_loop.py:1182`：`results, best_below = ctx.prematch[0]`（無型別保護）。
- `gui/run_controller.py:762`：`results, best_below = _main_loop_mod.match_template(..., return_best=True)`（**同樣無保護，初報漏列**）。
- 已有保護：`core/05_main_loop.py:1225`、`:2093`（`if isinstance(results, tuple)`）。

### 實證
`_prematch_pure(img, "不存在的模板.png", ...)` → 回傳 `[]` → `ValueError: not enough values to unpack (expected 2, got 0)`。

### 建議改法（改源頭，一次修好兩處）
在 `core/11_template_matching.py:222, 227, 231` 三處把 `return []` 改為：
```python
return ([], -1.0) if return_best else []
```
> ⚠️ 注意：這三處都在 `best_below = -1.0`（`:268`）**之前**，不可寫成 `best_below`，否則會 `UnboundLocalError`；請直接寫常數 `-1.0`。

### 配套測試
`tests/test_template_cache.py` 補「模板檔不存在 + `return_best=True`」應回傳 `([], -1.0)`；`tests/test_prematch_equiv.py` 可補缺模板情境。

---

## 4. 優先 3：H2 OCR worker 逾時（原建議已推翻）

### 定位
- `core/02_ocr_engine.py:17`：`_ocr_executor = ThreadPoolExecutor(max_workers=1)`
- `core/02_ocr_engine.py:301-306`：`_run_engine` 在 `_engine_lock`（RLock）內執行完整推論
- `core/02_ocr_engine.py:328-336`：`future.result(timeout=30)` 逾時後未 `cancel()`
- `core/02_ocr_engine.py:38-53`：`_incr_ocr_failure()` 在 `_OCR_FAILURE_LOCK` 內 `with _engine_lock: _engine = None` 並呼叫 `init_engine()`

### 實證（推翻初報「換掉 executor」）
1. 更換 `_ocr_executor` 後，第 2 次 `recognize()` **仍然 timeout**（208 ms → 311 ms）——因為舊 worker 仍持有 `_engine_lock`，新 worker 的 `_run_engine` 卡在同一把鎖上。
2. 第 5 次連續失敗時，`_incr_ocr_failure():45` 的 `with _engine_lock` 會讓**主執行緒永久死鎖**（實測 1 秒內無法取得鎖）。

### 修復方向（需單獨設計，二選一）
- **方向 A：縮小 `_engine_lock` 覆蓋範圍**（只保護 `_engine` 的建立/取得，不包住推論）：
  ```python
  def _run_engine(img, use_cls):
      with _engine_lock:
          if _engine is None:
              init_engine()
          engine = _engine
      return engine(img, use_cls=use_cls)
  ```
  須先實測 RapidOCR / ONNX Runtime 是否支援併發推論；若不支援，需另外的序列化機制。
- **方向 B：保留序列化但可恢復**——逾時 `future.cancel()` + 重建 executor，並讓 `_incr_ocr_failure` 不在 `_engine_lock` 上無限期阻塞（例如等舊 worker 真正結束後才清 `_engine`，或改進程隔離）。

### 相容性提醒
`tests/test_ocr_debug_text_diff.py:57/78/92/105/126/152/178` 直接 `monkeypatch.setattr(_engine._ocr_executor, "submit", ...)`。若改為「每次timeout 都重建 executor」，`test_recognize_detailed_timeout_is_distinguishable`（`:85`）的第二次 `recognize()` 會改用未被 patch 的新 executor，測試將失效。修復時需同步調整測試策略。

---

## 5. 優先 4：M1 / M5

### M1：`set_active_groups` 共享 list 參考
- 定位：`core/05_main_loop.py:3448-3449`；唯一正式共享呼叫點 `gui/06_gui_main.py:1297` 傳入 `self._active_group_ids`。
- 實證：呼叫端 `append()` 後 `MainLoop._active_group_ids` 同步變動，且 `is` 為 True；主循環 `:1663` 的 `remove()` 與 GUI 執行緒可能競態。
- 改法：`self._active_group_ids = list(group_ids)`（所有呼叫點與測試皆傳字面 list，不檢查 identity，向後相容）。若需徹底安全，再搭配 `_rules_lock`。

### M5：`_resolve_point` 比例判斷過寬
- 定位：`core/05_main_loop.py:1102` 與 `gui/run_controller.py:251` **兩處重複**相同邏輯 `if px <= 1.0 and py <= 1.0:`；`_resolve_roi`（`:1073`）則需四值同時 ≤1.0。
- 影響：像素 (1, 1) 會被當成 100% 比例 → 點到視窗右下角。
- **注意**：此規則是刻意設計，已載於 `docs/dev/ARCHITECTURE.md:213`，且 `tests/test_main_loop.py:1878` 只測 `(0.5,0.25)` 與 `(123,456)`。直接改為「必須帶 `roi_coord` 旗標」會破壞舊任務向後相容。
- 建議：維持現行規則但補註解說明此限制；或於 UI 儲存自訂點擊時避免輸出整數 `(0/1, 0/1)` 像素座標。若確定要改判定，兩處必須同步並補 `(1,1)` 測試。

---

## 6. 優先 5：P1 / P2

### P1：`_color_match_fraction` 改用 `cv2.inRange`（確認可行）
- 定位：`core/05_main_loop.py:248-260`，整窗 1920×1080 ROI 實測 **58.0 ms／次**、約 **23.7 MB** 暫存配置。
- 等價改法：
  ```python
  target = np.array([rgb[2], rgb[1], rgb[0]], dtype=np.int16)
  tol = max(0, min(255, int(tolerance)))
  lower = np.clip(target - tol, 0, 255).astype(np.uint8)
  upper = np.clip(target + tol, 0, 255).astype(np.uint8)
  matched = cv2.inRange(region_bgr, lower, upper)
  return float(np.count_nonzero(matched)) / matched.size
  ```
- 實證：4 組 `(rgb, tolerance)` 含邊界 `(tol=0)` 與 `(tol=255)` 全部與原實作**差 0.00e+00**；耗時 **58.0 ms → 2.7 ms（約 21x）**。
- 前置：`region_bgr` 須為 uint8 3 通道，既有 `:255` 檢查已保證 `ndim == 3`。

### P2：`_crop_hash` 降取樣（**撤回初報建議**）
- 定位：`core/05_main_loop.py:263-266`，整窗 ROI 實測 **13.1 ms／次**（其中 `tobytes()` 約 1.42 ms）。
- **不可降取樣**：實證 `img[::8, ::8]` 會吞掉單像素改動 → `_xframe_ocr_cache` 誤命中 → 複用過期 OCR 結果 → 誤點／漏點。
- 若仍要加速，只能換「完整位元組」的更快雜湊（如 `zlib.crc32` 約 3.48 ms vs `blake2b` 9.82 ms，但 32-bit 碰撞率需評估）；考量跨幀命中省下的是數百 ms 等級的 OCR，13.1 ms 的改善有限，**建議維持現狀**。

---

## 7. 優先 6：M2 / M3 / M4 / M6

### M2：`_run_parallel_group`（確認）
- 定位：`core/05_main_loop.py:3004, 3040-3042, 3055`。
- `_prematch_pool` 在 `:3007` 建立、`:3371` 才 shutdown，故 `pool is not None` 一旦成立即恆真 → 單規則群組也走 prematch 並跳過 `_tmpl_cache`。
- 建議：
  - `:3004` 改為 `if len(group.rule_ids) >= 2:`
  - `:3055` `fut.result()` 加 timeout
  - `:3040-3042` `except RuntimeError: break` 前先 `for f in pending.values(): f.cancel()`

### M3：`_poll_verify`（影響比初報小，但有一項可直接套用）
- 定位：`core/05_main_loop.py:2106-2155`。
- **無併發競態**：`_poll_verify` 由主循環執行緒同步呼叫（`:2388`），與主循環共用 `TimedCapture` 屬順序使用；`fresh=True` 只丟棄 worker 上通常為空的 pending result。
- 可直接改善：`:2136` 的 `get_window_rect(self._window_title)` 每輪列舉視窗，改用專案既有的 `get_window_rect_hwnd(self._window_hwnd)`（`core/01_screenshot.py:268`，回傳格式一致，docstring 明載 `get_window_rect(title)` 可阻塞上百 ms），並保留 title 查詢作為 fallback。
- `:2146` 每輪 `_frame_ocr_cache.clear()` 是刻意避免舊 superset 污染（見註解），**不要移除**。

### M4：`_current_target` 無鎖（⬇️ 降級，不必修）
- 寫 `core/05_main_loop.py:2253/2260` 是 tuple 原子指派，讀 `:3554` 是單一屬性讀，CPython 下不會 torn；`:3558` 另以 `_rules_lock` 取 `_rule_map`。

### M6：`_ocr_region` union 鍵不回寫（⬇️ 降級，不必修）
- 實證：重查同一 rect 時 OCR 呼叫數為 **0**，因 union 鍵包含原 rect，superset 路徑命中；僅多兩次 O(n) 線性掃描，不重複 OCR。若日後 ROI 數量大幅增加再考慮回寫 `self._frame_ocr_cache[rect] = filtered`。

---

## 8. 已排除的懷疑項（勿再重報）

| 懷疑 | 結論 |
|---|---|
| `_handle_drag`（`05_main_loop.py:1851-1920`）`mode` 遮蔽可能 `UnboundLocalError` | 不成立：`:1892` 已賦值、`:1910` 使用，`:1893` 為同值遮蔽 |
| `_handle_on_fail` notify 分支 `:1663` `remove(gid)` 可能 `ValueError` | 不成立：`:1653-1657` 已先過濾 `gid in self._active_group_ids` |
| `_handle_color_detect`（`:1241-1267`）通道錯置 | 不成立：走 `ctx.img`（BGR），與 `_color_match_fraction` 的 BGR 假設一致 |
| `_prepare_image`（`02_ocr_engine.py:284`）`COLOR_RGB2GRAY` 但擷取是 BGR | 僅註解與實作不符；主循環固定 `preprocess=False`（`:1032`），該分支不執行。可順手修正註解 |

---

## 9. 驗收清單

依 `AGENTS.md`「工作完成規範」，每完成一項獨立修改後依序跑：

1. **Lint／格式化**（有改 `.py` 才需要）：
   ```powershell
   pwsh -Command "Set-Location 'C:\Code play first\ocr-trigger-clicker'; uv run ruff check --fix .; uv run ruff format ."
   ```
2. **自檢與測試**（有改 `core/` 或 `gui/` 非 trivial 邏輯）：
   ```powershell
   uv run python -c "import sys,runpy; sys.path.insert(0,'.'); runpy.run_path('<改動的檔案路徑>', run_name='__main__')"
   uv run python -m pytest --no-cov -q
   ```
   改含 `T()` 的 `.py` 或 `i18n/*.json` 時加跑 `tests/test_i18n.py`。
3. **座標校正**（僅涉及座標換算／輸入分派／截圖客戶區時，例如 M5）：
   ```powershell
   uv run python devtools/coordinate_calibration.py --self-check
   uv run python devtools/coordinate_calibration.py --diagnose
   ```
4. **commit**：每項獨立任務單獨 `git add` + `git commit`（`feat` / `fix` / `refactor` / `docs` + 冒號 + 中文說明），勿合併不同目的修改。
