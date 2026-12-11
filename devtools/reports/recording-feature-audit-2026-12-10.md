# OCR Trigger Clicker — 錄製功能全面盤點與優化機會調查

日期：2026-12-10
性質：**唯讀調查**。未修改任何正式程式碼、設定、既有報告；未 commit、未 push。
本報告為新增檔案，先前不存在（見 `devtools/reports/` 盤點）。

---

## 0. 調查方法與證據等級

| 方法 | 用途 |
|---|---|
| `git` 唯讀指令 | 分支／HEAD／upstream／remote／工作區狀態 |
| `codegraph_explore`（3 次） | 錄製呼叫鏈、Session→規則轉換、規則執行路徑 |
| 內建 Grep + Read（逐檔） | 第一手核對行號與實際程式碼（CodeGraph 曾提示部分檔案 pending sync，故關鍵檔一律直接 Read） |
| `uv run python -m pytest --no-cov -q` | 測試基準 |
| Context7（pynput 官方文件） | 驗證鍵盤／滑鼠 Listener 能力（技術評估用） |

證據分級（貫穿全文）：

- **[證實]** 直接由原始碼 / 測試輸出確認。
- **[推測]** 合理推論，尚未真機驗證。
- **[需真機]** 必須在目標遊戲 + 真實視窗環境才能確認。

---

## 1. Repository 與工作區狀態

### 1.1 Git 狀態（唯讀）

| 項目 | 結果 |
|---|---|
| branch | `master` |
| HEAD | `62d601a66e9d06b060ac2c88a7efcaa7dbbcc130`（2026-12-10 13:44:30 +0800，`fix: 修正 GUI reset 目標並還原省電模式 SessionOptions`） |
| upstream | `origin/master` |
| remote | `origin  https://github.com/Sid-1996/ocr-trigger-clicker.git (fetch/push)` |
| ahead/behind | `0 0`（與 upstream 同步） |
| tracked diff | 空 |
| staged diff | 空 |
| 測試後再查 | `git status --short -uno` 與 `git diff --stat` 皆為空 → 測試未弄髒 tracked tree |

### 1.2 既有 untracked 檔案（**全部保留，未触碰**）

共 29 項，集中於三類：

- `devtools/benchmarks/`：8 項（`cpu_ocr_phase2_*.json/py`、`ocr_batch_probe*`、`perf_audit_bench*`、`sim_task_audit_40f.json`）
- `devtools/prototype/dml_gpu/`：17 項（腳本、模型檔 `chinese_cht_dict.txt`／`chinese_cht_rec_mobile.onnx`、`results/*.json`）
- `devtools/reports/`：4 項（`cpu-ocr-phase2-profile-2026-12-10.md`、`performance-optimization-audit-2026-12-09.md`、`performance-timing-boundaries-supplement-2026-12-09.md`、`rapidocr-directml-prototype-2026-12-09.md`）

`devtools/reports/` 另有 2 個已追蹤報告（`ocr-engine-init-regression-and-power-save-2026-12-10.md`、`ocr-engine-reset-power-save-fix-2026-12-10.md`）。本報告使用全新檔名，未覆蓋任何既有報告。

### 1.3 測試基準與依賴版本

- `pyproject.toml`：version `0.4.9`，Python `>=3.13,<3.14`
- _runtime 依賴：`opencv-python>=4.10`、`mss>=10.0`、`numpy>=1.26`、`pygetwindow>=0.0.9`、`rapidocr-onnxruntime>=1.4`、`PyQt6==6.11.0`、`PyQt6-Qt6==6.11.1`、`pynput>=1.7`、`dxcam>=0.3`、`pywin32>=306`、`frida>=16`、`velopack==1.2.0`
- dev：`pytest>=8.0`、`pytest-cov>=5.0`、`ruff>=0.15`、`pyinstaller>=6.0`
- pytest 環境：Python 3.13.14、pytest 9.1.1、pluggy 1.6.0、cov 7.1.0
- 測試結果：`1950 collected → 1937 passed, 13 skipped, 2 warnings in 118.53s`
  - skipped：`test_input_cancel_release_integration`（4）+ `test_input_test_bench_integration`（9），皆需真實注入環境
  - warnings：`i18n` 測試刻意缺 key、mss `mss.mss()` deprecation
  - 外包 shell 在 120s 逾時（exit 143），但 pytest 摘要已完整印出；不影響結果判讀
- 錄製相關測試：`test_recorder.py`（4 passed）、`test_recorder_convert.py`（18 passed）、`test_record_merge_data_safety.py`（10 passed）
- `core/19_recorder.py` / `core/20_recorder_convert.py` 的 `__main__` self-check 指令因 PowerShell 引號解析失敗（`ParserError`）未成功執行；其邏輯已由上述 pytest 對應檔覆蓋，故未重試。

---

## 2. 錄製功能完整呼叫鏈與資料流

### 2.0 一頁總覽（資料流）

```
[工具列 🖱️錄製操作 / F9]
        │
        ├─ MainWindow._on_record_clicked          gui/06_gui_main.py:7202
        ├─ MainWindow._start_recording            :7208
        │    ├─ Recorder.start                    core/19_recorder.py:249
        │    │    └─ thread _run → SetWindowsHookExW(WH_MOUSE_LL)
        │    │                     GetMessage 迴圈 (:329-359)
        │    └─ activate_window(title)            core/01_screenshot.py:229  → 遊戲前景
        │
        ├─ hook callback _hook_proc_cb            core/19_recorder.py:361
        │    ├─ 只攔目標視窗左/右/中鍵 DOWN        :372-383
        │    ├─ _handle_down                      :413
        │    │    ├─ _capture_pre_action           :459  → frames/00005.jpg
        │    │    ├─ events.append(t, wx, wy, ...) :431-448
        │    │    └─ _replay_click (SendInput+magic) :473  → 遊戲仍收到點擊
        │    └─ 吞掉配對的 UP                     :384-390
        │
        ├─ [F9 / 停止] → MainWindow._stop_recording gui/06_gui_main.py:7247
        │    ├─ Recorder.stop → PostThreadMessage(WM_QUIT) → join → _write_session
        │    │                                      core/19_recorder.py:279-293, 494-505
        │    ├─ 還原工具視窗 _restore_window        gui/06_gui_main.py:10383
        │    └─ QMessageBox：轉成任務 / 保留 / 丟棄  :7264-7296
        │
        └─ 轉換（背景 QThread）
             ├─ RecordConvertWorker.run           gui/06_gui_main.py:5441
             ├─ convert_sessions                  core/20_recorder_convert.py:406
             │    └─ _session_to_rules            :322
             │         ├─ _find_anchor  → detect + click(text_center)  :111 / :214
             │         ├─ _make_template→ match_image + click(text_center) :179 / :250
             │         └─ _build_timing→ wait + click(custom)         :291
             └─ _on_convert_done                  gui/06_gui_main.py:7373
                  ├─ 新任務 / merge_rule_entries   core/20_recorder_convert.py:443
                  └─ save_task_with_groups         core/rule_serialization.py:201
```

### 2.1 啟動、停止、取消、錯誤處理

**入口（2 個）**

1. 工具列按鈕：`QPushButton(T("record.start"))` — `gui/06_gui_main.py:6365-6369`，click 連到 `_on_record_clicked`（`:6730`）。
2. 全域熱鍵 F9：`core/00_global_hotkey.py:10-13`（`2: ("F9", 0x78)`）、`register()` `:38-49`（`RegisterHotKey(hwnd, hid, MOD_NOREPEAT, vk)`）；`MainWindow.nativeEvent` `:9557-9561` → `_on_hotkey(2)` `:9563-9567` → 同一個 `_on_record_clicked()`。

**切換**：`_on_record_clicked` `:7202-7206` — 錄製中则 stop，否则 start。

**啟動 `_start_recording` `:7208-7245`**（依序）

- 檢查目標視窗標題（`:7209-7212`）、主循環不可在跑（`:7213-7215`，語兮 `record.stop_loop_first`）、hwnd 必須存在（`:7216-7219`）。
- 建立 `_RecorderSignals`（`_RecorderSignals` 定義 `:5434-5438`，`count_changed`／`error`）與訊號連接（`:7220-7223`）。
- 以 `time.strftime("session-%Y%m%d-%H%M%S")` 建立 `%APPDATA%\ocr-trigger-clicker\recordings\session-...`（`:7224-7227`，`_recordings_dir` `:7197-7200` → `core/_paths.get_data_path`）。
- `Recorder.start(title, hwnd, session_dir, on_event, on_error, interaction_mode)`（`:7230-7237`）。
- `activate_window(title)`（`:7242`）把遊戲帶到前景；按鈕改「⏹ 停止錄製」並紅色（`:7243-7244`）；狀態列提示（`:7245`）。

**`Recorder.start` `core/19_recorder.py:249-277`**：防重入（`:258-259`），建立 `frames/`、清空事件與 blocked set、重設 Event，啟動 daemon thread `_run`。

**hook 執行緒 `_run` `:329-359`**：記錄 thread id → 嘗試設 PMv2 DPI awareness（`:333-336`）→ `SetWindowsHookExW(WH_MOUSE_LL, ...)`（`:338`）→ `GetMessageW` 迴圈（`:347-353`）→ `finally` 必定 `UnhookWindowsHookEx` 並清 `_running`（`:354-359`）。

**停止 GUI `_stop_recording` `:7247-7296`**

- `rec.stop()`（`:7251`）→ 按鈕復原 → `_restore_window()`（`:7255`，定義 `:10383-10392`）。
- `n = rec.event_count`；**`sessions = 所有 session-*`**（`:7257`）。
- `n<=0`：只刪本次 session 目錄（`:7258-7263`）。
- 三選一對話框（`:7264-7276`）：`轉成任務` → `_convert_recording_to_task(sessions)`；`保留` → 保留全部；`丟棄本次` → 二次確認（`:7278-7288`）後只刪 `_last_session_dir`（`:7290-7293`）。

**`Recorder.stop` `:279-293`**：`_stop_evt.set()` → 最多等 1s 取得 thread id → `PostThreadMessageW(WM_QUIT)` → `join(timeout=5)` → 清 blocked → `_write_session()`。

**錯誤處理**

- hook 安裝失敗：`_run` `:339-342` → `_notify_error` `:507-514` → `_RecorderSignals.error` → GUI `_on_record_error` `:7301-7304`（按鈕復原＋警告視窗）。
- hook callback 例外：`:391-393` 記 log 後直通；截圖例外 `:469-471` 僅記 log；callback 例外 `:452-457` 僅記 log。
- app 關閉：`closeEvent` `:10419-10423`  stop recorder（寫出 session，不問轉換）。
- **取消語意**：沒有「錄製中直接取消」的獨立路徑；取消＝停止後選「丟棄本次」，或關程式（資料保留）。

### 2.2 Widget / Dialog / Controller / Worker 關係

| 角色 | 位置 | 職責 |
|---|---|---|
| MainWindow（QMainWindow） | `gui/06_gui_main.py` | 持有 `_recorder`、`_record_signals`、`_convert_worker`；狀態列回饋 |
| `_RecorderSignals(QObject)` | `:5434-5438` | hook thread → GUI thread 的 `count_changed(int)`／`error(str)` 橋 |
| `RecordConvertWorker(QThread)` | `:5441-5459` | 背景跑 `convert_sessions`；`finished_ok(dict)`／`failed(str)`；try/except 全包，無進度、無 cancel |
| 對話框 | `:7264-7296`、`:7312-7346` | 完成三選一、丟棄二確、QInputDialog 選新/既有任務與命名、覆蓋確認 |
| Controller | `gui/rule_config_controller.py`（`DEFAULTS`），GUI 讀取於 `:7354-7366` | 只提供轉換預設值；**沒有獨立的 recording controller** |
| `core/19_recorder.py` | 全域 | 無 Qt 依賴，純 Win32 + cv2；跨執行緒只靠 callback |

### 2.3 Mouse / Keyboard 事件擷取方式

- **Win32 low-level mouse hook**（`WH_MOUSE_LL=14`，`:32`），`_MSLLHOOKSTRUCT` `:108-115`。
- 事件映射 `_DOWN`／`_UP` `:46-59`：**只有** `WM_LBUTTON/RBUTTON/MBUTTON` 的 DOWN 與 DBLCLK（後者也當 down）會產生記錄事件；UP 只用來清除 `_blocked_buttons`（`:384-390`）。
- **沒有** mouse move、scroll、drag、**keyboard** 的任何捕獲（全檔 grep 無 `WH_KEYBOARD_LL`／Listener）。
- 防自錄：`_REPLAY_MAGIC = 0x4F435452`（`:61-62`），重送事件帶此 `dwExtraInfo`，hook 看到即直通（`:368-369`）。
- 目標視窗判定：`_in_window`（`:397-401`，`GetWindowRect`）＋`_is_target_click`（`:403-411`，`WindowFromPoint` + `GetAncestor(GA_ROOT)`，避免吞掉工具列在上層的點擊）。
- 重送：`_replay_click` `:473-492` — `SendInput` 送 MOVE（虚拟桌面归一化，`_virtual_abs` `:189-195`）+ DOWN + UP，全部帶 magic。
- 序號意識：`_blocked_buttons` 是 **`set`**（`:240`），同鍵連續 down 只留一筆；TP 說明見 `:380-382`。

### 2.4 Input Backend 的實際責任與支援能力

**[證實] 錄製功能與 Input Backend 完全無關。**

- `core/03_pynput_input.py:31-45` 與 `core/16_bg_input.py:80-94` 的 `record(label, release_fn)` 是 *PressLedger*（記錄已按下的輸入以便事後釋放），不是事件錄製。
- `Recorder._capture_pre_action` 永遠呼叫 `capture_frame("pynput", self._title, self._hwnd)`（`core/19_recorder.py:461`），即使在 frida/hybrid 設定下亦然；即**錄製本身就是前景流程**。
- `interaction_mode` 只被寫入 session meta（`:271`、`:321`），`core/20_recorder_convert.py` 完全沒讀它（grep 無匹配）。
- 轉換出的規則日後由 `MainLoop` 依當時的 backend 執行：`_handle_click` `core/05_main_loop.py:1632-1690` → `_focus_guard()` / `_to_screen_coords()`，與錄製期用的 Win32 hook 是兩套獨立路徑。

### 2.5 事件時間戳、座標、視窗資訊

`_handle_down` `core/19_recorder.py:413-458`：

| 欄位 | 來源 | 行號 |
|---|---|---|
| `t` | `round(time.time(), 3)`（**wall clock**） | `:432` |
| `button` | left/right/middle | `:433` |
| `wx`, `wy` | 螢幕座標 − `GetWindowRect.left/top`（**全視窗相對**） | `:421-428` |
| `window_size` | `rect.right-left, bottom-top` | `:437-438` |
| `client_size` | `get_client_size_hwnd(hwnd)` | `:439-441` |
| `frame`, `frame_size` | `frames/NNNNN.jpg`，OpenCV JPEG q92 | `:442-445`、`:459-471` |

`_build_meta` `:308-325` 寫入 `schema_version:2`、`window_title`、`hwnd`、`captured_at`、`window_rect`、`client_size`、`client_offset`、`dpi`、`interaction_mode`、`capture_mode:"foreground"`、`coord_space:"window"`、`virtual_screen`。

**[證實] 這些 meta 欄位（除了 `window_title` 在 GUI 提示使用）沒有任何消費端**：全 repo grep `coord_space|virtual_screen|schema_version` 只出現在 `core/19_recorder.py` 本身與一個無關測試函式名；`core/20_recorder_convert.py` 對這些 key 零匹配。

### 2.6 資料模型與儲存格式

- `events.json`：`{"meta": {...}, "events": [...]}`，由 `_write_session` `:494-505` 以 `utf-8 / indent=2` 寫出；**讀取端無版本檢查**（`_session_to_rules` `:322-331` 只取 `data.get("events", [])`）。
- `frames/NNNNN.jpg`：每次 DOWN 前擷取一張，確保畫面是「觸發前狀態」。
- 事件模型是單純 dict，沒有 dataclass / enum；欄位容錯靠 `.get()` 與 `int(...)` 转换（`_session_to_rules` `:339-360`）。

### 2.7 顯示、編輯、保存、重新載入

- **錄製中**：僅有計數訊息 `_on_record_count_changed` `gui/06_gui_main.py:7298-7299`（`record.count`）；**沒有事件清單、縮圖、預覽、逐筆刪除/排序**。且 `_start_recording` 已把遊戲帶到前景（`:7242`，`core/01_screenshot.py:229-237`），狀態列訊息當下看不到。
- **停止後**：stats 藏在狀態列（`:7432-7443`：`anchored/template/timing` 數量）。
- **轉換後**：變成一般任務規則，走既有規則樹（ `_refresh_rule_list` `:7783`、拖曳排序 `_on_rules_reordered` `:8127`、保存 `_schedule_save` `:8876` / `_save_current_rule` `:9120`、載入 `_on_task_changed` `:7055-7163`）。也就是**使用者必須先轉換，才能看到與編輯內容**。
- **Session 生命週期**：轉換成功後刪除所有已用 session（`:7422-7427`）；失敗時保留（`:7419-7421`）。「保留」的 session 沒有獨立管理 UI（全 gui grep `session-` 只有 `:7197/7200/7224/7225/7257`）。

### 2.8 轉換成 Rule / Step

`core/20_recorder_convert.py` 三層策略（每事件一條規則）：

1. **OCR 錨點**：`_find_anchor` `:111-176` — 點擊點周围 160px 內 OCR，取包含點擊點且面積最小的文字 block，ROI 外擴 25%；`_build_anchored_rule` `:214-247` → `Step("detect", {text, roi, match_mode:"fuzzy", on_fail:"stop", fuzzy_threshold, after_delay_ms})` + `Step("click", {target:"text_center", button, random_offset, after_delay_ms})`。
2. **模板錨點**：`_make_template` `:179-211` — 半徑 24→56（step 8）找第一個完整在窗內且灰階 std ≥16 的方塊，存 base64；`_build_template_rule` `:250-288` → `Step("match_image", {template_data, roi, threshold, capture_size=client_size, on_fail:"stop", after_delay_ms})` + `click(text_center)`。
3. **純計時**：`_build_timing_rule` `:291-319` → `Step("wait", {ms})`（間隔 clamp 300~5000ms，首事件 1000ms）+ `Step("click", {target:"custom", x:wx/w, y:wy/h, button, random_offset, after_delay_ms})`。

其他：

- `convert_sessions` `:406-440`：每個 session 一個 `RuleGroup(mode="once", order="sequential")`，群組名取時間戳（`_format_ts` `:91-97`）。
- 比例座標分母：事件 `window_size`（全視窗），裁切幀退回影像尺寸；幀被螢幕裁切（尺寸不等於視窗）時**停用**錨點/模板，改計時規則（`:354-365`）。
- 預設由 GUI 傳入 `:7354-7366`：`fuzzy_threshold`／`template_threshold`／`color_tolerance`／`random_offset`／`after_delay_ms`／`detect_after_delay_ms`；錄製專屬 500ms 與全域分離（ADR `docs/adr/0002-record-conversion-delay-separation.md`）。
- `merge_rule_entries` `:443-504`：id 碰撞重刷並同步新群組的 `rule_ids`，不修改傳入物件。

### 2.9 播放、執行與失敗處理

- `MainLoop._run_rule` `core/05_main_loop.py:2136-2215`：逐步執行；`after_delay_ms` 在 `:2204-2215` 的單一 choke point 生效，套用於 `click/key/drag/scroll/detect/match_image`（所以轉換規則的 detect 500ms + click 500ms 會**各等一次**）。
- `_handle_detect` `:1079-1114`：OCR + `find_text`，失敗走 `_handle_on_fail(on_fail="stop")` → 逐幀重試，形成「等文字出現再點」。
- `_handle_match_image` `:1116-1204`：取 `get_effective_capture_size(params, ...)`（`:1122`）、`current_size = client_size`（`:1123`）、ROI `_resolve_roi`（`:1124`），成功後 `ctx.matched_text = results[0]`（`:1203`）。
- `_handle_click` `:1632-1690`：`text_center` 用 `ctx.matched_text.center_x/y`；`custom` 用 `_resolve_point(px, py, rect, roi_coord)`（`:1061-1075`）； CPS／前景／stop gate 保護（`:1633-1635`、`:1674-1677`）。
- `on_fail=stop` 的語意與「DOWN 後必要 UP 不被 Stop Gate 擋」等限制由既有引擎負責，錄製轉換只產生 `stop`，不改引擎語意。

### 2.10 設定持久化與 Backend 相容性

- 設定 UI：`gui/06_gui_main.py:5746-5762`（兩顆 QSpinBox），保存 `:5859-5860`；key 的 fact source 是 `gui/rule_config_controller.py` 的 `DEFAULTS`（500），core 內建 `_RECORD_AFTER_DELAY_MS`／`_RECORD_DETECT_AFTER_DELAY_MS` 為 `defaults=None` 兜底（`:62-63`）。
- **[證實] 相容性缺口 A**：`_resolve_roi` `core/05_main_loop.py:1031-1059` 在沒有 `roi_coord:"client"` 時把比例乘以**全視窗** W/H；但後台截圖 `_capture_background` `core/17_capture_pipeline.py:44-48` 回傳的是 **PrintWindow 客戶區**大小的影像，且 MainLoop 傳入的 `rect` 仍是全視窗 rect（`:3125-3129`、`:3159`）。轉換器寫出的 ROI 沒有 `roi_coord` → 有邊框視窗在 frida/hybrid 模式下 ROI 會偏移（標題列 + 邊框）。GUI 手動框選則會寫 `roi_coord:"client"`，因此手動規則不受此影響。
- **[證實] 相容性缺口 B**：新任務由 `save_task_with_groups` `core/rule_serialization.py:201-233` 寫出，只含 `rules`/`groups` 並保留既有鍵；對新檔而言沒有 `window_title`、也沒有 task-level `interaction_mode`。錄製 meta 已記錄 `window_title`，但轉換器沒寫進任務。`_on_task_changed` 只在檔案有值時才自動選Window／套模式（`:7149-7163`），所以新任務不會自動绑回錄製時的視窗。

---

## 3. 產品體驗分析（一般使用者視角）

### 3.1 已由程式碼證實

| 項目 | 結論 | 證據 |
|---|---|---|
| 第一次使用是否容易理解 | 文件與 tooltip 寫得清楚（按鈕 `🖱️ 錄製操作[F9]`、tooltip 明說「只記錄滑鼠點擊」）；但**應用程式內沒有 onboarding**，只剩一顆按鈕 + 狀態列 | `i18n/zh_TW.json:211-213`、`START.md:76-101`、`docs/index.html:398-399,521-526,712-714`；按鈕 `gui/06_gui_main.py:6365-6369` |
| 何時開始／結束 | F9 切換、按鈕文字與顏色切換、停止後對話框——清楚 | `:7202-7206`、`:7243-7244`、`:7264-7276` |
| 錄製中回饋 | 只有「已記錄 N 次點擊」；但工具視窗被移到遊戲後方，看不到 | `:7242`、`:7245`、`:7298-7299` + `core/01_screenshot.py:229-237` |
| 錄製內容能否辨認／區分事件 | **錄製中完全看不到內容**；轉換後只以規則名 `01 確認`／`02 圖示`／`03 點擊` 區分，stats 只在狀態列閃過 | `core/20_recorder_convert.py:219,272,319`；`gui/06_gui_main.py:7432-7443` |
| 修改／刪除／重新排列 | 錄製階段**不可能**；須先轉成任務，再用一般規則樹編輯 | `:7783,8127,8876,9120` |
| 時間間隔理解與調整 | `wait(錄製間隔)` 直接取兩次點擊的 wall-clock 差並 clamp 300~5000ms；使用者若停頓思考，播放時會重現停頓（上限 5s）。另每個 detect/match_image/click 都加 500ms 後延遲 | `core/20_recorder_convert.py:392-400,62-63`；`core/05_main_loop.py:2204-2215` |
| 座標是否因移動／縮放／DPI 失效 | 文字/模板錨點隨畫面定位；純計時用全視窗比例，同長寬比可換解析度（`START.md:101`）。但**有邊框視窗 + 後台模式**的 ROI 座標空間不一致（見 2.10） | `core/20_recorder_convert.py:17-18,354-365`；`core/05_main_loop.py:1031-1059`；`core/17_capture_pipeline.py:44-48` |
| 是否容易轉成可用規則 | 三層自動轉換 + 一鍵選新/既有任務，門檻低；但**「轉成任務」會把先前「保留」的所有 session 一起轉掉並刪除** | `:7257,7276,7352,7422-7427` |
| 是否手動整理太多 | 轉換後群組是 `once + sequential`，規則名是關鍵字前 12 字；重複點擊不會去重，也不會自動設 loop | `core/20_recorder_convert.py:424-431,219` |
| 誤操作／資料遺失 | 丟棄有二次確認（好）；空錄製自動清 session（好）；但「保留」的 session 沒有管理介面，下一次轉換會被 silently 併入；新任務沒绑視窗 | `:7258-7263,7278-7296`；`:7422-7427`；`core/rule_serialization.py:201-233` |
| 功能範圍 | **鍵盤、拖曳、滾輪完全不錄**（hook 只映射三種滑鼠鍵 DOWN／DBLCLK）；文件已明確警告，但對「自動化錄製」的期待落差仍大 | `core/19_recorder.py:46-59,361-393`；`START.md:91`、`docs/index.html:714` |

### 3.2 合理推測但未驗證

- **[推測]** 使用者看到「錄製操作」會直覺以為「按什麼都錄」；文件有警告，但按當下不一定會讀。
- **[推測]** 只顯示點擊次數，無法知道點擊是否落在正確的文字/圖示；轉換 qualidade 好壞要等執行才知道。
- **[推測]** 500ms + 500ms 的預設延遲比手動示範慢很多，使用者可能誤以為工具「lag」。
- **[推測]** 「保留」的 session 不知道放在哪、何時會被清掉，形成隱性資料。

### 3.3 需要真機驗證

- OCR 錨點在真實遊戲畫面（動畫、半透明 UI、RapidOCR conf 0.25）的命中率。
- 模板錨點跨解析度 scale 候選是否仍 5 段而不退化。
- 重送點擊是否會被 games 的反作弊擋下（尤其 frida/hybrid 情境）。
- **雙擊**：Windows 會送 DOWN + DBLCLK，`_DOWN` 把兩者都當 left down → 可能記成兩次點擊；對遊戲的實際影響需測。
- 快速連點時 `_blocked_buttons`（set）是否漏事件或吞掉外部 UP。
- DPI 125%/150%、多螢幕負座標的實際錄製（`_virtual_abs` 只有純數學 self-check）。
- 有邊框視窗在 frida/hybrid 下的偏移像素量。
- 長時間錄製（數百~數千次點擊）的 JPEG 磁碟用量與停止延遲。

---

## 4. 技術方案評估

> 提案前已依 `AGENTS.md` 做檢索核實：pynput 已為既有依賴且官方文件支援 `mouse.Listener(on_click/on_scroll)` 與 `keyboard.Listener(on_press/on_release)`（Context7 `/websites/pynput_readthedocs_io_en`）；`get_dpi_scaling_factor` 已存在 `core/01_screenshot.py:410`；`devtools/input_target.py` + `input_test_bench.py` 已能記錄 mouse/key/scroll/drag 事件。以下方案均附 `file:line` 定位。

| # | 方案（是否值得） | 解決的實際問題 | 使用者價值 | 可行性 / 成本 | 效能、部署、相容性、維護 | 對既有架構影響 | 驗證方式 |
|---|---|---|---|---|---|---|---|
| A | **鍵盤事件擷取（值得，優先 P1）**：沿用現有 WH_MOUSE_LL 模式加 `WH_KEYBOARD_LL`，或用已存在的 pynput `keyboard.Listener` | 錄製只能錄滑鼠（`core/19_recorder.py:46-59`） | 大量流程需要「按 Esc / 快捷鍵」；可直接轉成引擎已有的 `key` step | 中。pynput 已在依賴（Context7 確認 Listener 可用）；PowerShell/Win32 hook 模式已在本檔驗證 | 低：一個 hook；需注意 F8/F9 熱鍵衝突（`core/00_global_hotkey.py:10-13`）與「不被自己的重送再錄到」；零新依賴、體積不變 | 不改 Rule/Step 類型（`key` step 已存在）、不改 MainLoop；只擴充 session schema + converter 分支 | `devtools/input_target.py` 的 key 區＋`tests/test_input_test_bench.py`；新增 recorder hook 單元測試 |
| B | **滾輪擷取（值得，較低優先）**：pynput `on_scroll` 或 `WM_MOUSEWHEEL` | 滾輪完全沒錄 | 列表捲動流程可自動化；引擎已有 `scroll` step | 中低：事件 pairing 比 keyboard 簡單 | 低；與 A 可共用 listener | 只加 converter 分支 → `scroll` step | `input_target.py` scroll 區 |
| C | **事件時間軸硬化（值得，P0）**：`time.monotonic_ns()` + seq + DOWN/UP pairing + `schema_version:3`（向後相容） | 目前只有 wall-clock `t` 且無序號（`core/19_recorder.py:432`）、UP 只靠 set 清除（`:240,384-390`） | 間隔更可靠、雙擊/連點可正確還原、未來可Preview | 低：stdlib + session schema | 極低；向前讀 v2 事件 | 不需改 Rule/Step；需 converter 向後相容 | `tests/test_recorder.py` 加事件時間軸測試；`core/19_recorder.py` self-check 擴充 |
| D | **這次就修正座標/任務綁定（值得，最高優先 P0）**：convert 時以 client 比例 + `roi_coord:"client"` 寫 ROI/click，並把 session 的 `window_title` 寫入新任務；同時處理舊 session 相容 | 後台模式 ROI 偏移（2.10 A）、新任務沒绑視窗（2.10 B） | 錄製規則在 frida/hybrid 與換 task 後仍可用 | 低中：改 `_session_to_rules`/三個 builder + `save_task_with_groups` 呼叫端；需小心舊 session | 低；Win32 `GetClientRect`/`ClientToScreen` 已有 helper（`core/01_screenshot.py`） | 不改 `Step` 的 canonical identity；只補 params key；MainLoop/Backend 不用改 | 新增 converter 單元測試（帶 `client_offset` 的 session）+ `--e2e` 有框視窗三模式 |
| E | **Session 管理／转换範圍 UI（值得，P1）**：列出保留 session、顯示事件數/時間、可逐筆預覽/刪除、只轉選中的 | 「保留」的 session 看不到，下一次會被全轉全刪（`:7257,7352,7422-7427`） | 消除意外資料遺失，讓使用者先檢查再轉換 | 中：PyQt6 既有元件即可，無新依賴 | 低；只有在 UI 開啟時多一個對話框 | 不碰規則引擎；改 GUI 流程 | `tests/test_record_merge_data_safety.py` 模式：真 MainWindow + 假資料 |
| F | **重複操作分組／去重（暫不做 P2）** | 連點同位置會產生多條規則 | 可自動变 loop | 中高：需可靠判斷「同一動作」與風險控制 | 中；誤分組會產生錯誤自動化 | 會動到 RuleGroup mode/repeat 語意，風險高 | 需大量真實 session 樣本 |
| G | **動作後畫面 / OCR 關聯（不值得，現在）** | 想用「畫面变化」代替固定等待 | 理論上更穩 | 高：每事件多一張圖 + OCR | 高（時間、磁碟、GPU/CPU），而 `_capture_pre_action` 已有前幀（`core/19_recorder.py:459`）但未用後幀 | 需新資料模型 | 需 A/B 實證才考慮 |
| H | **Windows UI Automation / Raw Input / 大型取消框架（不值得）** | 語意化元件、更底層事件 | 聽起來進階 | 高；遊戲多不暴露 UIA；Raw Input 需注册装置 | 高；新依赖／體積／維護，且與既有 `WH_MOUSE_LL` + magic 重送機制衝突 | 可能侵入 Input Backend 責任邊界 | 不做 |

**應保留的既有設計**：`WH_MOUSE_LL` + `_REPLAY_MAGIC` 重送（已在多螢幕／重疊視窗修過：`56d01c9`、`ffbe49e`、`3735c12`）、三層轉換策略、session JSON+frames 格式、`RecordConvertWorker` QThread、`on_fail=stop` 的逐幀等待、split delay（ADR-0002）。

**不值得做的**：為局部需求引進大型 Cancellation Framework；把錄製事件做成 event-sourcing 模型；把 recording 獨立成 plugin；為「好玩」換 PySide6（架構限制禁止）。

---

## 5. 測試與可靠性盤點

### 5.1 現有覆蓋

| 主題 | 現況 | 位置 |
|---|---|---|
| 虚拟桌面座標數學、多螢幕負座標 | 有 | `tests/test_recorder.py:14-25`（`_virtual_abs`），`core/19_recorder.py:517-543` self-check |
| 重疊視窗點擊直通 | 有 | `tests/test_recorder.py:27-44`（`_is_target_click`） |
| 殘留 blocked button 清除 | 有 | `tests/test_recorder.py:47-61` |
| 三層轉換、比例分母、裁切幀回退、capture_size、預設、id 碰撞 | 有 | `tests/test_recorder_convert.py`（18 tests，`:39-315`） |
| 合併入既有任務的資料安全（未提交表單、保存失敗、debounce 競態、重載） | 有且完整 | `tests/test_record_merge_data_safety.py`（10 tests，A~F） |
| 真實輸入後端驗證設施 | 有（可复用） | `devtools/input_target.py`（mouse/key/scroll/drag 事件日誌、狀態檔）、`devtools/input_test_bench.py`、`tests/test_input_test_bench.py`（27 tests） |

### 5.2 真正缺少的測試（依風險排序）

1. **hook 生命週期**：安裝失敗 → `_notify_error` → GUI reset；`stop()` → WM_QUIT → unhook → join → session 寫出；例外時資源釋放。目前 `Recorder.stop`/`_run` 無直接測試（CodeGraph blast radius 亦標 `stop` 無覆蓋）。
2. **事件寫入與讀回 round-trip**：真 `Recorder` 實例 + 假 Win32 結構 → `_handle_down` → `events.json` → `convert_sessions` 全流程。目前 recorder 與 converter 是分開測的。
3. **快速連點／雙擊／DOWN-UP 配對**：`_blocked_buttons` 是 set，`WM_*DBLCLK` 也當 down；需重現「一次雙擊是否記成兩次」。
4. **Keyboard / Scroll / Drag**：功能尚不存在，待 A/B 方案實作時同步補。
5. **時間精度**：wall clock `t` → monotonic + seq 的回歸測試（含 clock 回撥情境）。
6. **取消／丟棄流程**：`_stop_recording` 三選一與二次確認、空錄製清理、app 關閉中錄製的 stop。
7. **多 session 範圍**：「保留 N 段 → 下一次轉換」是否預期；目前行為是全部轉、全部刪，沒有測試把關。
8. **Worker 例外與資源**：`RecordConvertWorker.run` exception → `failed` signal；轉換中關閉 app。
9. **DPI／多螢幕真機**：`_virtual_abs` 只有純數學，缺 125%/150% 與負座標實際點擊驗證。
10. **視窗移動／縮放／解析度**：錄製與播放不同尺寸、鋪滿/還原、跨螢幕；目前 converter 只有合成事件的比例檢查。
11. **後台模式座標相容**：有框視窗 + frida/hybrid 的 ROI 與 text_center 偏移；可用 `devtools/coordinate_calibration.py --diagnose/--e2e` 搭配錄製規則。
12. **長時間錄製**：事件數、JPEG 磁盘量、stop 延遲上限（1s + 5s join）。

---

## 6. 優化路線

### 6.1 目前實際架構與資料流

見 2.0 示意圖。一句話：**前景 Win32 mouse hook 攔點擊 → 先截圖再 SendInput 重送 → session JSON+JPEG → 離線三層轉換成 detect/match_image/wait + click 的 once/sequential 群組 → 交給既有 MainLoop 執行**。錄製與 Input Backend 完全解耦；session meta 目前是「写了但没用」的死資料。

### 6.2 最重要的改善機會（優先序）

| 優先 | 項目 | 使用者價值 | 風險 | 成本 |
|---|---|---|---|---|
| **P0-1** | 修正轉換規則的座標空間與任務綁定（方案 D）：client 比例 + `roi_coord:"client"`、`window_title` 寫入、舊 session 相容 | 後台模式不再誤點/漏偵測；新任務自動绑回正確視窗 | 中：需同時處理舊 session 與三種 builder | 低～中 |
| **P0-2** | 事件時間軸硬化（方案 C）：monotonic、seq、DOWN/UP pairing、schema v3 | 連點/雙擊不再漏或重複；為未來預覽打底 | 低：向後相容要做對 | 低 |
| **P1-3** | Session 管理與转换範圍（方案 E）：列出、預覽、選才轉 | 不再「保留的資料被偷偷轉走砍掉」 | 低：純 GUI 流程 | 中 |
| **P1-4** | 鍵盤事件擷取（方案 A），必要時加滾輪（B） | 真正降低「按快捷鍵」類流程的設定成本 | 中：熱鍵衝突、重送自錄 | 中 |
| **P2-5** | 重複操作簡化／分組（方案 F） | 減少手動整理 | 高：誤分組會出錯自動化 | 高，暫不做 |

### 6.3 哪些值得導入新技術

- **值得**：pynput `keyboard.Listener`／`mouse.Listener.on_scroll`（已是既有依賴，Context7 驗證）、Win32 `WH_KEYBOARD_LL`（沿用本檔既有 ctypes hook pattern）、`time.monotonic_ns()`（stdlib）、既有 `GetClientRect`／`GetDpiForWindow` helper。都不是新依赖。
- **保留現有**：Win32 低階 hook + magic 重送、三層轉換、JSON+JPEG session、QThread 轉換器、MainLoop 的 step 語意與 stop gate。
- **不值得**：UI Automation、Raw Input、event sourcing、大型取消框架、PySide6、AI 自動語意整理。

### 6.4 建議實作順序

`P0-1 → P0-2 → P1-3 → P1-4 → P2-5`

理由：先消除「產生的規則可能點錯」的正確性風險，再補時間軸基礎，再處理資料可見性，最後才擴充功能範圍。每一步都應先補回歸測試再改程式（依專案「Bug fix 先重現」慣例）。

### 6.5 第一個值得交辦的實作任務

**標題（建議 commit）**：`fix: 修正錄製轉換規則在後台模式與新任務的座標綁定`

**範圍**

1. `core/20_recorder_convert.py`：在 `_session_to_rules` 由事件 `client_size`／`client_offset` 計算客戶區比例，於 `_build_anchored_rule`／`_build_template_rule`／`_build_timing_rule` 的 ROI 與 click params 寫入 `roi_coord:"client"`；舊 session（無 client_size/offset）維持既有全視窗比例行為，並以 `schema_version` 分辨。
2. `gui/06_gui_main.py:_on_convert_done`：建立新任務時把 session meta 的 `window_title`（以及 `interaction_mode`）寫入任務檔；或由 `convert_sessions` 回傳此資訊，避免 GUI 直接讀 session。
3. 測試：`tests/test_recorder_convert.py` 新增「帶 client_offset 的 session 會產生 `roi_coord:"client"` 與正確比例」；`tests/test_record_merge_data_safety.py` 或新檔驗證新任務含 window_title；真機 `devtools/coordinate_calibration.py --diagnose` + 有框視窗 `--e2e` 確認三模式無偏移。

**不碰**：Rule/Step 的 canonical class identity、型別驗證、MainLoop/Rule Engine/Verify/Input Backend 責任邊界；不引進新套件。

---

## 7. 未驗證事項與真機測試需求

| 項目 |  why 需要真機 |
|---|---|
| OCR 錨點命中率、模板錨點跨解析度 scale | 需真遊戲畫面、RapidOCR model、動畫/半透明 UI |
| 重送點擊是否被反作弊攔下 | 各遊戲底層不同 |
| 雙擊 / 快速連點是否重複或漏記 | Windows 訊息序列與 hook 忙碌程度有關 |
| DPI 125/150%、多螢幕負座標 | 純數學 self-check 無法覆蓋 OS 實際行為 |
| frida/hybrid + 有框視窗的座標偏移 | 需實際 PrintWindow 客戶區與有框 chrome |
| 長錄製的磁碟/停止延遲 | 需真實事件量 |
| 「錄製不搶焦點」文案 vs `_start_recording` 主动 bring-to-front | 文件措辭與實際行為的落差需 UX 判斷 |

---

## 8. 實際執行的唯讀檢查命令（摘錄）

```powershell
# Part 1
git branch --show-current
git rev-parse HEAD
git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}'
git remote -v
git status --porcelain=v1 -uall
git diff --stat
git diff --cached --stat
git rev-list --left-right --count 'origin/master...HEAD'
git log -1 --format='%H%n%ad%n%s' --date=iso
Get-ChildItem devtools/reports -File
git log --oneline -20 -- core/19_recorder.py core/20_recorder_convert.py tests/test_recorder.py tests/test_recorder_convert.py

# 原始碼盤點
Get-Item core/19_recorder.py,core/20_recorder_convert.py,... | Select FullName,Length
rg -l -i 'recorder|record' -t py core gui tests devtools
# 加上內建 Grep 工具（record. i18n key、_on_record_*、coord_space、meta key 消費端等）
# CodeGraph：3 次 codegraph_explore（錄製呼叫鏈、session→規則、規則執行/capture_size）

# 測試基準
uv run python -m pytest --no-cov -q
```

Context7：`resolve-library-id("pynput")` → `query-docs("/websites/pynput_readthedocs_io_en", "keyboard.Listener / mouse.Listener ...")`。

---

## 9. 最終確認

- 報告路徑：`devtools/reports/recording-feature-audit-2026-12-10.md`（新增）。
- 調查主要檔案：`core/19_recorder.py`、`core/20_recorder_convert.py`、`core/00_global_hotkey.py`、`core/05_main_loop.py`、`core/17_capture_pipeline.py`、`core/01_screenshot.py`、`core/rule_serialization.py`、`core/rule_models.py`、`core/03_pynput_input.py`、`core/16_bg_input.py`、`gui/06_gui_main.py`、`i18n/zh_TW.json`、`START.md`、`docs/index.html`、`docs/adr/0002-record-conversion-delay-separation.md`、`tests/test_recorder.py`、`tests/test_recorder_convert.py`、`tests/test_record_merge_data_safety.py`、`devtools/input_test_bench.py`、`devtools/input_target.py`。
- 關鍵程式碼位置：`gui/06_gui_main.py:7202-7446`（GUI 流程）、`core/19_recorder.py:224-505`（Recorder 全貌）、`core/20_recorder_convert.py:111-504`（三層轉換 + 合併）、`core/05_main_loop.py:1031-1075,1079-1204,1632-1690,2136-2215`（執行與座標）、`core/17_capture_pipeline.py:44-48`（後台客戶區截圖）。
- 既有問題／風險：詳見 2.10（座標空間與任務綁定）、3.1（功能範圍與 session 全量转换）、5.2（測試缺口）。
- **本次沒有修改任何正式程式碼／設定／既有報告**；tracked tree 在调查前後皆為乾淨；untracked 檔案全數保留；未 commit、未 push。
