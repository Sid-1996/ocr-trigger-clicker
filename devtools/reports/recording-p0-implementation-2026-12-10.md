# Recording P0 實作報告：座標契約、任務綁定與錄製資料安全

日期：2026-12-10
依據：`devtools/reports/recording-feature-audit-2026-12-10.md`（既有報告，未修改）
性質：P0 修正 + 回歸測試。未處理鍵盤／滾輪／拖曳錄製、時間軸 UI 等非 P0 項目。

---

## 1. 修改前後的實際問題與根因

### 1.1 重要更正：盤點報告的 P0-A 前提有誤

盤點報告推測「後台 PrintWindow 影像是客戶區大小、與前景全視窗影像原點不同，因此錄製規則一律要補 `roi_coord:"client"`」。**完整追蹤呼叫鏈後確認此推測不成立**：

| 路徑 | 實際影像尺寸與原點 | 證據 |
|---|---|---|
| 前景 mss / dxcam | `_capture_mss` 以 `_pad_to_window()` 補回 `GetWindowRect` 全視窗尺寸，原點 = 視窗左上角 | `core/01_screenshot.py:316-330,365-407` |
| 前景 GDI 備援 | `_capture_foreground` → `capture_window_content()` → `_pad_to_full()` 補黑邊至全視窗尺寸 | `core/17_capture_pipeline.py:20-30,32-41` |
| 後台 PrintWindow | `capture_print_window_hwnd` 用 `GetWindowRect` 的 `w/h` 建立點陣圖，原點 = 視窗左上角 | `core/15_print_window.py:131-192` |
| `capture_frame()` 對外契約 | docstring 明寫「取得**全視窗** BGR 影像（含黑邊填補）」 | `core/17_capture_pipeline.py:130-140` |

因此錄製器寫的 `wx/wy = 螢幕座標 - GetWindowRect.left/top`、`window_size = GetWindowRect 尺寸`、轉換器輸出**全視窗比例**、不帶 `roi_coord`，本來就與前景／後台執行影像一致。**若照盤點建議一律加上 `roi_coord:"client"`，反而會把正確比例二次換算成錯誤座標。** 本實作依任務要求先證明座標原點，再決定最小修改，沒有加入 `roi_coord`。

### 1.2 真正修正的三個根因

| # | 根因 | 影響 | 修正 |
|---|---|---|---|
| A1 | `_session_to_rules` 用 `known_w/known_h` 快取「上一筆事件」的視窗尺寸，套用到當前事件（`core/20_recorder_convert.py` 原 `:397,420-421,449,459`） | 錄製期間視窗縮放、或某筆事件缺 `window_size` 時，比例分母用錯 → 點偏 | 改用 `_event_basis(ev, img_w, img_h)`：每筆事件只用自身 `window_size`，沒有才退回該幀影像尺寸（舊 session 相容） |
| A2 | session meta 的 `coord_space` 寫了但沒有人讀；未知座標空間會被當成 window 硬轉 | 未來若錄製改採其他座標空間，會產生錯錨點 | `_coord_space_supported()`：缺欄位視為 `window`（向下相容）；明確非 `window` 時停用 OCR/模板錨點，退回計時規則，不猜測換算 |
| B | 新任務只寫 rules/groups，沒寫 session 的 `window_title`／`interaction_mode`（`core/rule_serialization.py:save_task_with_groups`） | 錄製任務載入後不會绑回正確視窗／模式 | `convert_sessions` 回傳 `task_binding`（所有 session 一致才給值）；新任務以 `metadata=` 單次原子寫入既有欄位；合併路徑刻意不傳，保留既有綁定 |
| C | 轉換成功即對 `_pending_session_dirs` 全數 `shutil.rmtree()`（`gui/06_gui_main.py` 原 `:7422-7427`） | 沒有使用者選擇、失敗.rmtree 只記 log；保留的舊 session 會被默默清掉 | 成功後才明確詢問，預設「保留」；只刪本次快照、只刪合法 `session-*` 直接子目錄；失敗回報使用者並寫 log |

---

## 2. 座標契約與完整映射流程

```
[錄製]
螢幕座標 (sx, sy)
   └─ wx = sx - GetWindowRect.left, wy = sy - GetWindowRect.top    (core/19_recorder.py:_handle_down)
   └─ frame = capture_frame("pynput", ...) → 全視窗影像、原點 (0,0) = 視窗左上角
   └─ 事件記錄 window_size(全視窗) / client_size / client_offset / frame_size

[轉換]  (core/20_recorder_convert.py)
比例 = wx / window_size.w , wy / window_size.h      ← 每筆事件自己的 window_size
   ├─ OCR 錨點   : ROI 比例 = OCR 框像素 / window_size；click(text_center) 由命中框中心決定
   ├─ 模板錨點   : ROI 比例 = 特徵框像素 / window_size；capture_size = client_size
   └─ 計時 fallback: click(custom) x/y = wx/window_size.w, wy/window_size.h
   ※ 不寫 roi_coord（全視窗比例就是引擎預設解讀）

[序列化] rule_serialization._rule_to_dict → JSON params 原樣保存比例

[執行] core/05_main_loop.py
   ├─ _resolve_roi(roi, rect)  : 無 roi_coord → 比例 × rect.w/h（全視窗像素）
   ├─ _resolve_point(px, py, rect, roi_coord=None) : 同上
   ├─ OCR/match 結果 center_x/y 在 ctx.img 像素系（ctx.img = 全視窗影像）
   └─ _to_screen_coords(rect, cx, cy) = rect.x + cx, rect.y + cy → 螢幕座標 → SendInput/Frida
```

-client_offset 的角色：只描述客戶區在視窗內的位移，**不參與比例分母**。有框視窗 `window_size ≠ client_size + 2×offset`（右／下邊框），因此不可反推。
-DPI／多螢幕：比例座標與 DPI 無關；`wx/wy` 以 virtual-screen 絕對座標相減取得，錄製 hook 執行緒設 PMv2 awareness（`core/19_recorder.py:331-336`），`_virtual_abs` 已有 self-check。真機 125%/150% 仍需另行驗證。

---

## 3. 各轉換路徑的修正方式

| 路徑 | 修正前 | 修正後 |
|---|---|---|
| OCR 錨點 `_find_anchor` → `_build_anchored_rule` | 分母用 potentially 快取的 `known_w/h`；同時接受任何 `coord_space` | 分母＝本筆 `window_size`；`coord_space` 非 window 或幀尺寸不等於視窗尺寸 → 不建立錨點 |
| 模板錨點 `_make_template` → `_build_template_rule` | 同上；`capture_size` 取事件 `client_size` | 分母修正同上；`capture_size=client_size` 保留（與執行時 `current_size=client_size` 配套，跨文化解析度避免多縮放一次） |
| 計時 fallback `_build_timing_rule` | 缺 `window_size` 時沿用前筆尺寸 | 用 `_event_basis()`；完全沒有尺寸才 `skipped`，不再誤點 |
| 全部路徑 | 沒有契約文件、沒有驗證 | 模組 docstring 明寫契約；self-check + pytest 固化「不寫 roi_coord」「client_offset 不改分母」 |

向後相容：舊 session 沒有 `window_size`／`meta`／`coord_space` 時，分别退回幀影像尺寸、空 meta、`window`，行為與原先一致（既有 `test_recorder_convert.py` 全數通過）。

---

## 4. 任務綁定保存與合併行為

- `convert_sessions()` 回傳新增 `task_binding`：`window_title` 與 `interaction_mode` 只在**所有**參與轉換的 session 一致同意且模式合法（`pynput/frida/hybrid`）時才出現；任一衝突或缺值就不猜測，回 `{}`。
- 建立**新任務**：`save_task_with_groups(rules, groups, path, metadata=task_binding)`，在一次原子寫入中補上 `window_title`／`interaction_mode`；既有欄位優先，不覆蓋。
- **合併既有任務**：呼叫 `save_task_with_groups` 時不帶 metadata；既有任務的視窗與模式完全不變。
- 沒有引入第二套任務設定來源；寫入的仍是 `core/run_config.py:get_task_window/get_task_interaction_mode` 讀取的同一批 top-level 欄位。
- 新任務載入後 `_on_task_changed` 既有邏輯會自動套用任務綁定的模式與視窗（`gui/06_gui_main.py:7149-7163`）。

---

## 5. Session 保留及清理規則

1. 失敗一律保留：無可轉換規則、worker 例外、任務儲存失敗 → 不清理。
2. 成功後才問：`QMessageBox.question`，標題「刪除原始錄製資料？」、預設 **No**；文案明確區分「轉換完成」與「刪除原始資料」，並說明選否日後仍會再次列入轉換。
3. 只刪本次快照：在 `_on_convert_done` 開頭先 `pending = list(_pending_session_dirs)` 再清空；對話框／重新載入期間新增的錄製不在快照內。
4. 只刪合法目標：`core/19_recorder.py:is_session_dir()` 要求「是目錄、父目錄正是 recordings root、名稱以 `session-` 開頭」，其餘視為失敗原因回報。
5. 錯誤可見：`cleanup_sessions()` 對不合條件與 `OSError` 皆回傳失敗清單並寫 log；GUI 以警告對話框告知 `{n}` 份未刪除，狀態列顯示成功刪除數。
6. 舊格式：`events.json` 舊 session（無 `coord_space`／`window_size`／`meta`）依然可讀取並轉換（測試涵蓋）。

---

## 6. 修改檔案與關鍵程式碼位置

| 檔案 | 關鍵位置 |
|---|---|
| `core/20_recorder_convert.py` | 模組 docstring 座標契約；`_session_meta` / `_coord_space_supported` / `_event_basis` / `_task_binding`（約 `:128-171`）；`_session_to_rules`（約 `:383-463`）；`convert_sessions`（約 `:468-512`）；`__main__` self-check 新增兩段 |
| `core/19_recorder.py` | `import shutil`；`is_session_dir` / `cleanup_sessions`（約 `:225-254`）；self-check 新增清理範圍檢查 |
| `core/rule_serialization.py` | `save_task_with_groups(..., metadata=None)`（`:201-233`） |
| `gui/06_gui_main.py` | `_on_convert_done` 快照與 metadata 傳遞（`:7373-7449`）；`_cleanup_converted_sessions`（`:7451-7476`） |
| `i18n/zh_TW.json` / `en.json` / `ja.json` | 5 個新 key：`record.cleanup_title/msg`、`record.sessions_kept`、`record.cleanup_done/failed` |
| `tests/test_recording_p0.py` | 新增 16 測試 |

---

## 7. 新增測試及涵蓋情境

`tests/test_recording_p0.py`（16 tests）：

- **座標（6）**：`client_offset=[8,31]` 有框視窗比例分母仍是全視窗；每筆事件使用自身 `window_size`（視窗縮放）；幀尺寸等於／小於視窗尺寸分別走錨點／計時；舊 session 缺 `window_size` 退回幀尺寸；`coord_space:"client"` 退回計時；序列化 round-trip 比例不變且無 `roi_coord`。
- **任務綁定（5）**：單一 session 寫入 window/mode；衝突 session 只保留一致部分；舊 session 不寫；`metadata` 不覆蓋既有欄位；GUI 新任務寫入綁定、GUI 合併保留既有綁定。
- **資料安全（5）**：清理範圍與失敗回報（含 rmtree 拋錯）；無規則／儲存失敗保留；成功預設保留；成功且同意只刪本次使用 session；清理失敗.warn 可觀察。

現有測試：`test_recorder.py`(4)、`test_recorder_convert.py`(18)、`test_record_merge_data_safety.py`(10)、`test_i18n.py`(4) 全數通過。

---

## 8. 實際執行命令、結果與 exit code

| 命令 | 結果 | exit code |
|---|---|---|
| `git branch --show-current` / `git rev-parse HEAD` / `git status --short` / `git diff --stat` / `git diff --cached --stat` | branch `master`，HEAD `62d601a...`；修改前 tracked tree 乾淨；30 項 untracked 全數保留 | 0 |
| `uv run python -c '... runpy ... core/19_recorder.py'` | `All 7 checks passed`（含新增 session 清理檢查） | 0 |
| 同上 `core/20_recorder_convert.py` | `All checks passed`（含新增兩段 P0-A 檢查） | 0 |
| `uv run ruff check --fix <5 個修改檔>` | `All checks passed!` | 0 |
| `uv run ruff format <5 個修改檔>` | `1 file reformatted, 4 files left unchanged`（只格式化本次修改檔，未碰使用者 untracked 檔） | 0 |
| `uv run python -m pytest --no-cov -q tests/test_recording_p0.py tests/test_recorder.py tests/test_recorder_convert.py tests/test_record_merge_data_safety.py tests/test_i18n.py` | `52 passed in 19.39s` | 0 |
| `uv run python -m pytest --no-cov -q`（完整，第一次） | `1 failed, 1952 passed, 13 skipped` — `tests/test_frida_real.py::test_spoof_auto_restores` 真實游標 y 差 1px（1464,860 vs 1464,859），與本次修改無關 | 1 |
| 單跑 `tests/test_frida_real.py::test_spoof_auto_restores` | `1 passed in 2.15s` → 確認為環境 flake | 0 |
| `uv run python -m pytest --no-cov -q`（完整，重跑） | `1953 passed, 13 skipped, 2 warnings in 126.10s`，`PYTEST_EXITCODE=0` | **0** |
| `git diff --stat` / `git status --short` | 7 個修改檔 + 1 個新測試 + 1 個新報告；untracked 使用者檔案未變動 | 0 |

自檢指令以暫存於 `%TEMP%\opencode\run_recording_selfcheck.py` 與 `run_full_pytest.py` 的 runner 執行（避免 PowerShell 巢狀引號解析問題）；runner 不在專案內。

---

## 9. 真機尚未驗證項目

- 有框視窗 + DPI 125%/150% + 多螢幕負座標下，錄製→轉換→執行的實際點擊偏差。
- PrintWindow 對特定遊戲是否真的把內容畫在「全視窗點陣圖原點 (0,0)」；部分遊戲可能只輸出客戶區內容而留有黑邊，此情境下需以 `--diagnose/--e2e` 實測確認（`devtools/coordinate_calibration.py`）。
- 新任務綁定 `interaction_mode` 後，切換任務／模式對話框的實際行為。
- 轉換成功對話框文案是否足夠清楚（「轉換」與「刪除」語意區分）。
- 大量 session 累積時，全部重新轉換造成的重複規則問題（見剩余風險）。

---

## 10. 剩餘風險及建議後續

1. **保留的 session 仍會在下次轉換時再次被納入**（既有批次轉換語意未改）。目前只在清理對話框告知使用者；若造成困擾，後續可考慮「標記已轉換」或只轉當前 session，但那是 UX 決策，不屬 P0。
2. `task_binding` 只在所有 session 一致時寫入；多 session 來自不同視窗時新任務不绑任何視窗（保留既有預設），屬刻意保守行為。
3. `cleanup_sessions` 以 `Path.resolve()` 比對父目錄； symbolic link／junction 情境下解析後路徑可能不同，將被視為不合格而保留（安全側）。
4. 完整 pytest 第一次出現與本修改無關的 `test_frida_real` 游標 flake，重跑即綠；建議該測試日後改用容忍 1px 的比對或固定取樣時機。
