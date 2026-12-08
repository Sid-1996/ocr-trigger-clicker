# 目標視窗選單選取穩定性與執行期間保護修正報告

日期：2026-12-09

## 一、修改前狀態（依要求回報）

- Repository：`https://github.com/Sid-1996/ocr-trigger-clicker.git`
- Branch：`master`
- HEAD：`1389435`（`fix: 修正步驟拖曳排序展開表單後的座標判定`）
- `origin/master`：`1389435ee5c10bf6c10fc34e9814e887c9ce67e0`，與本地同步
- 工作區：乾淨；`git diff` / `git diff --cached` 皆為空，無使用者既有修改需要保留或迴避
- 相關檔案無既有修改

## 二、實際根因與程式碼位置

### A. 刷新清單改變選取

`_WindowCombo.showPopup()`（`gui/06_gui_main.py:157`）每次展開都呼叫 `_refresh_window_list()`（`:6798`）。原實作直接：

```python
self._window_combo.clear()
... addItem(w) ...
```

`QComboBox.clear()` 會發 `currentTextChanged("")`，而 `addItem()` 在 currentIndex 為 -1 時可能自動選到第一項並再發一次 `currentTextChanged(first)`。這兩個訊號連到：

- `_on_window_changed()`（`:6829`）：寫入 `config["last_window"]`
- `_on_window_selected()`（`:6808`）：寫入任務綁定 `set_task_window()` 與互動模式

因此單純「展開下拉看有哪些視窗」就會改寫使用者的目標視窗設定。實測以舊程式碼回歸：刷新後 B 消失（currentIndex -1），且訊號／寫入副作用發生。

### B. 原視窗消失仍留有選取

`_restore_last_state()`（`:6264`）找不到 `last_window` 時只改 placeholder 與狀態列，**沒有清除 current index**；先前任務綁定或清單刷新留下的第一項因此繼續被當成選取。

### C. 執行期間選單仍可操作

`_update_edit_enabled()`（`:10062`）原本停用規則樹、任務選單、步驟編輯等，但沒有停用 `_window_combo`。主循環啟動後仍可切換目標視窗，而截圖來源／輸入後端已在 `MainLoop` 內綁定。

另有兩條恢復路徑只處理 OCR Debug 閘門，未處理選單：`_start_loop()` 的 `InitWorker.start()` 例外（`:9714` 附近）與 `_on_init_finished(success=False)`（`:9758`）。

## 三、刷新前後的選取與 signal 行為

`_refresh_window_list()` 改為：

1. 先記下 `previous = combo.currentText()`。
2. `combo.blockSignals(True)`，以 `try/finally` 保證解除。
3. `clear()` → `list_windows()` → 設 placeholder → `addItem()`。
4. `previous` 仍在清單中：`setCurrentIndex(findText(previous))`，回復原選取。
5. `previous` 不在清單（或本來就沒選）：`setCurrentIndex(-1)`，並在 `previous` 非空時把 placeholder 改為「找不到上次使用的視窗（標題）」。
6. `blockSignals(False)`。

結果：刷新本身不發 `currentTextChanged`，不寫 `last_window`，不寫任務綁定；清單項目更新但選取維持原狀。

`_restore_last_state()` 也用局部 `blockSignals()` 包住 index 設定；找不到上次視窗時明確 `setCurrentIndex(-1)`，避免 Qt 自動選第一項，並顯示「上次使用的視窗不存在」placeholder。

## 四、主循環各階段的 enabled 狀態

| 路徑 | 處理 |
|---|---|
| `_start_loop()` 啟動 InitWorker 前（`:9702`） | `self._window_combo.setEnabled(False)`，時點與既有 `_set_debug_run_active(True)` 相同；早於此的驗證失敗（無視窗／無規則／preflight 等）在停用前就 return，選單維持可用 |
| `InitWorker.start()` 拋例外（`:9716`） | 與 Debug 閘門一起恢復 `setEnabled(True)`，例外照原樣往外拋 |
| `_on_init_finished(success=False)`（`:9787`） | 恢復 `setEnabled(True)`，覆蓋初始化失敗路徑 |
| `_on_init_finished(success=True)` → `_update_edit_enabled(False)` | 依 `_loop.is_running` 保持停用 |
| `_stop_loop()` → `_update_edit_enabled(True)`（`:9797`） | `_loop` 已先清空，選單恢復可用 |
| `_toggle_start()` 暫停／恢復（`:9575`） | 未呼叫 `_update_edit_enabled`，選單持續停用；既有暫停語意不變 |
| 其他 `_update_edit_enabled(True)` 呼叫（任務載入等） | `:10078` 用 `enabled and not (self._loop and self._loop.is_running)` 再擋一層，執行期間不可能被重新啟用 |

## 五、修改檔案與新增測試

| 檔案 | 內容 |
|---|---|
| `gui/06_gui_main.py` | `_refresh_window_list()`（`:6798`）、`_restore_last_state()`（`:6264`）、`_start_loop()`（`:9702`、`:9716`）、`_on_init_finished()`（`:9787`）、`_update_edit_enabled()`（`:10078`） |
| `tests/test_target_window_selector.py` | 新增 13 個測試，全部使用真實 `_WindowCombo`／`MainWindow` 的 index、text、placeholder、`isEnabled()` 與真實 `currentTextChanged` 訊號；只替換 `list_windows()`、`set_task_window()`、存檔等外部邊界 |
| `tests/test_debug_gate_before_loop_start.py`、`tests/test_gui_start_minimize.py` | 原本以 fake combo（只有 `currentText`）替代，改為真實 `QComboBox` 並放入項目，因啟動流程現在會對其呼叫 `setEnabled()` |
| `tests/test_gui_save_safety.py` | `_edit_widgets()` fake 補 `_window_combo`／`_loop`，並新增 `_window_combo.enabled is True` 斷言 |

新增測試涵蓋：刷新保留 B 且無訊號／無寫入、真實 `showPopup()` 刷新保留 B、B 消失後不選 A、空清單 placeholder、啟動恢復時上次視窗不存在保持未選取、上次視窗存在可恢復且無副作用、InitWorker 啟動當下已停用、成功後仍停用、正常停止恢復啟用、初始化失敗恢復啟用、`start()` 例外恢復啟用、暫停／恢復與其他 `_update_edit_enabled(True)` 不誤啟用、任務變更呼叫不誤啟用、正常選取仍寫設定與任務綁定。

**回歸有效性實證**：暫時反向套用本次 source patch 後，`tests/test_target_window_selector.py` 為 **9 failed / 4 passed**（刷新後選取消失、B 消失時 placeholder 錯誤、恢復時仍自動選第一項、restore 發出訊號、啟動當下選單仍啟用等）；恢復 patch 後 **13 passed**。

## 六、實際執行命令與完整結果

```powershell
# 新測試
uv run python -m pytest --no-cov -q tests/test_target_window_selector.py
# 13 passed in 0.92s

# 回歸對照（反向套用 source patch）
uv run python -m pytest --no-cov -q tests/test_target_window_selector.py
# 9 failed / 4 passed（已確認為舊程式行為；patch 隨後還原）

# 相關既有測試
uv run python -m pytest --no-cov -q tests/test_target_window_selector.py tests/test_debug_gate_before_loop_start.py tests/test_gui_start_minimize.py tests/test_gui_save_safety.py tests/test_locate_rule_target.py tests/test_test_result_locate.py tests/test_ux3_03_start_check.py tests/test_toolbar_grouping_2b10.py
# 133 passed in 4.14s

# Lint / 靜態檢查
uv run ruff check --fix <本次變動檔案>   # All checks passed!
uv run ruff format <本次變動檔案>        # 2 files reformatted（測試檔）
uv run ruff check .                     # All checks passed!
uv run ruff format --check .
# 1 file would be reformatted（_version.py 末尾空行）、179 files already formatted
# _version.py 為 BASELINE 既有狀態：本次 git diff 對該檔為空。
# pyproject.toml 無 mypy/pyright 設定，ruff 即本專案適用的靜態檢查。

# 全套
uv run python -m pytest --no-cov -q
# 1913 passed, 13 skipped, 2 warnings in 113.73s (0:01:53)
```

兩則警告皆為既有：測試故意使用不存在的 i18n key 驗證 fallback；`mss.mss` 棄用提示。13 個 skipped 為需要本機環境的整合測試。

## 七、未執行的驗證與剩餘風險

1. **真機 GUI 未驗證**：未以真實桌面／遊戲視窗實際展開下拉與啟動停止；測試在 offscreen Qt 下操作真實 widget，涵蓋 index／text／placeholder／signal／enabled，但未目視。
2. **`showPopup()` 跨平台行為**：測試環境可見刷新在 popup 前完成；不同 Qt 版本對 placeholder 與 `addItem` 的自動選取時機可能略有差異，程式已用明確 `setCurrentIndex()` 消除依賴。
3. **「上次視窗不存在」與任務綁定衝突**：依需求 B，恢復時上次視窗不存在即維持未選取，會覆蓋先前任務綁定自動選上的其他視窗；此為刻意取捨。任務 binding 本身仍存在於檔案中，下次任務切換可再次套用。
4. **標題重名**：依指示不處理。
5. **啟動中切換任務**：既有流程未在 `_start_loop` 停用任務選單；若在 InitWorker 完成前換任務，仍可能呼叫 `_update_edit_enabled(True)`。此情境不在本次範圍，且 `_loop is_running` 的雙重檢查可覆蓋成功後的階段。
6. **型別檢查**：專案無靜態型別檢查器設定，未執行 mypy/pyright。

## 八、Commit、Push、Branch、HEAD 與工作區狀態

- 修改前：`master` @ `1389435`，工作區乾淨，`origin/master` 同步。
- 交付時（提交前）變更：`gui/06_gui_main.py`、`tests/test_target_window_selector.py`（新增）、`tests/test_debug_gate_before_loop_start.py`、`tests/test_gui_start_minimize.py`、`tests/test_gui_save_safety.py`、本報告。
- Commit：`fix: 穩定目標視窗選取並於主循環執行期間停用`
- Push：`origin/master`（`https://github.com/Sid-1996/ocr-trigger-clicker.git`）
- 完成後：與 `origin/master` 同步，工作區乾淨。

---

## 九、補正紀錄：初始化期間保護與 blockSignals 狀態恢復（2026-12-09）

### 9.1 根因

`_update_edit_enabled()` 原本只用 `enabled and not (self._loop and self._loop.is_running)` 判斷目標視窗選單。但 `_loop` 要等 `InitWorker` 成功完成才建立；在 `_start_loop()` 設 `_is_starting = True`（`:9680`）到 `_on_init_finished()`（`:9758`）之間，`_loop is None`。此時 `_on_task_changed()`（`:7055`）的 `_update_edit_enabled(not (self._loop and self._loop.is_running))`（`:7104`／`:7145`）會傳入 `True`，把已在 `_start_loop()` 停用的選單重新啟用，而目標視窗其實已綁定給正在初始化的截圖／輸入後端。

另外，`_refresh_window_list()` 與 `_restore_last_state()` 原本固定 `blockSignals(False)`，會覆蓋呼叫前既有的阻擋狀態。實測 PyQt6 `QObject.blockSignals(block)` 回傳的是**呼叫前的狀態**：未阻擋時回 `False`，已阻擋時回 `True`，因此可直接拿回傳值還原。

### 9.2 修正位置

| 檔案 | 位置 | 修正 |
|---|---|---|
| `gui/06_gui_main.py` | `:6271`／`:6285`、`:6803`／`:6821` | `was_blocked = combo.blockSignals(True)`；`finally: combo.blockSignals(was_blocked)`，保留呼叫前狀態 |
| `gui/06_gui_main.py` | `:10063` 的 `_update_edit_enabled()` | 選單啟用條件加入 `not self._is_starting` |
| `gui/06_gui_main.py` | `:9715` 的 `InitWorker.start()` 例外路徑 | 補 `self._is_starting = False`；原本只還原 Debug 閘門與選單，忘記清初始化旗標，會讓新判斷永久停用選單 |
| `tests/test_gui_save_safety.py` | `_edit_widgets()` | fake 補 `_is_starting=False` |
| `tests/test_target_window_selector.py` | 新增 9 項 | 初始化期間保護、`_is_starting` 狀態轉換、blockSignals 前後狀態 |

`_is_starting` 完整轉換：

- `__init__`（`:6022`）：`False`
- `_start_loop()` 通過所有驗證、準備啟動 worker 前（`:9680`）：`True`
- `InitWorker.start()` 例外（`:9715`）：`False`（本次補上）＋選單 `setEnabled(True)`
- `_on_init_finished()` 開頭（`:9761`）：`False`；成功後 `_loop` 建立，`_update_edit_enabled(False)` 持續停用；失敗則 `setEnabled(True)`
- `_stop_loop()` 開頭（`:9799`）：`False`，`_loop=None` 後 `_update_edit_enabled(True)` 恢復啟用
- `_toggle_start()` 暫停／恢復不碰此旗標也不呼叫 `_update_edit_enabled`，選單維持停用

### 9.3 新增測試與驗證

- `_is_starting=True`、`_loop=None` 時呼叫 `_update_edit_enabled(True)`，真實 `isEnabled()` 仍為 `False`
- 初始化期間切換任務（`write_task("t2", [])` → `_on_task_changed("t2")`），選單不重新啟用
- 初始化失敗後 `_is_starting` 清除且選單可正常恢復
- `InitWorker.start()` 例外後 `_is_starting` 清除且選單可正常恢復
- 初始化成功後 `_is_starting` 清除、選單仍停用
- 呼叫前已 `blockSignals(True)` 時，`_refresh_window_list()`／`_restore_last_state()` 結束後仍 `signalsBlocked() is True`（兩路徑皆把 config `last_window` 設為有效值，確保真的進入 blockSignals 分支）
- 呼叫前未阻擋時，兩函式結束後仍 `signalsBlocked() is False`

`tests/test_target_window_selector.py` 由 13 項增至 22 項。回歸實證：暫時反向套用本次 source patch 後為 **4 failed / 18 passed**（初始化期間被誤啟用、start 例外未清旗標、blockSignals 狀態被覆蓋），恢復後 **22 passed**；另針對兩條 blockSignals 路徑單獨反向對照為 **2 failed / 2 passed**。

### 9.4 實際命令與結果

```powershell
uv run ruff check --fix gui/06_gui_main.py tests/test_target_window_selector.py tests/test_gui_save_safety.py   # All checks passed!
uv run ruff format gui/06_gui_main.py tests/test_target_window_selector.py tests/test_gui_save_safety.py        # 3 files left unchanged
uv run python -m pytest --no-cov -q tests/test_target_window_selector.py     # 22 passed in 9.15s
uv run ruff check .                                                           # All checks passed!
uv run ruff format --check .                                                  # 1 file would be reformatted（_version.py baseline）、180 files already formatted
uv run python -m pytest --no-cov -q                                           # 1922 passed, 13 skipped, 2 warnings in 213.49s (0:03:33)
```

`_version.py` 的格式化提示為既有 baseline，本次對該檔 `git diff` 為空。兩則 pytest 警告亦為既有（i18n fallback 測試、`mss.mss` 棄用）。

### 9.5 補正 Commit / Push

- 修改前：`master` @ `2b063f6`，工作區乾淨，`origin/master` 同步。
- 本次 diff：`gui/06_gui_main.py`、`tests/test_target_window_selector.py`、`tests/test_gui_save_safety.py`、本報告（追加本章，未覆蓋原調查與驗收結果）。
- Commit：`fix: 補強初始化期間目標視窗選單停用並保留訊號阻擋狀態`
- Push：`origin/master`；完成後工作區乾淨且與遠端同步。
