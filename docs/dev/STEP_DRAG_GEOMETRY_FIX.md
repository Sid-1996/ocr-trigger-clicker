# 步驟編輯器拖曳排序座標修正報告

日期：2026-12-08

## 一、原始問題與實際根因

`_StepListWidget.dragMoveEvent()` 用固定 `row_h = 34`：

```python
idx = max(0, min(len(self._steps), int((y + row_h // 2) / row_h)))
```

`paintEvent()` 也用 `idx * 34` 畫插入線。但每個步驟列都是獨立 `QFrame`（`_build_row()`，`gui/06_gui_main.py:1087`，`setFixedHeight(32)`，layout spacing 2），展開表單會以 `_layout.insertWidget(row_index + 1, form)`（`:1224`）插到該列後方，將後續所有列往下推。固定列高完全不知道表單的高度，因此：

- 展開表單後，`y → 插入索引` 的換算錯位，通常被 clamp 到末尾（`len(steps)`）；
- 插入線仍畫在 `idx * 34`，與實際插入邊界不符；
- 拖曳結果因此插到非預期位置。

根因是「用常數推算幾何」，而不是「向 Qt 查詢幾何」。不是 `_DragHandle` 或 mime 資料的問題；`_DragHandle.mousePressEvent/mouseMoveEvent` 只負責在位移超過 5px 時建立 `QDrag` 並放入 `step/index`，未參與位置計算。

補充發現：目前設計同一時間**只能展開一個表單**——`_toggle_expand()`（`:1214`）會先 `_collapse()`（`:1227`）再建立新表單，`_collapse()` 又呼叫 `_rebuild()`。因此需求中的「同時展開多個表單」在現有 UI  structurally 不存在；本次依指示不改這個 UX，改以「連續展開不同表單，每次展開後拖曳仍正確」驗證等價情境。

## 二、修正前後的座標計算方式

| | 修正前 | 修正後 |
|---|---|---|
| 插入索引 | `int((y + 17) / 34)` 再 clamp | `_drop_index_at(y)`（`:1291`）逐列取 `row.geometry()`，以各列中線比較；小於第 i 列中線 → 索引 i；全部大於 → `len(rows)` |
| 插入線 | `idx * 34` | `_indicator_y(idx)`（`:1299`）：idx 小於列數 → `rows[idx].geometry().top()`；尾端 → 最後一列 `geometry().bottom() + 1` |
| 幾何來源 | 常數 34 | `_row_geometry(i)`（`:1283`）回傳 `self._rows[i].geometry()`，並用 `isValid()` / `height() > 0` 過濾尚未配置的列 |
| 相容性 | — | 全收合時列高 32 + spacing 2，實際 `top()` 恰為 `i * 34`，因此未展開行為與原本逐像素一致 |

本版本 PyQt6 沒有 `visualGeometry()`（實測 `hasattr(QWidget(), "visualGeometry") == False`），因此使用等效且穩定的 `QWidget.geometry()`——它就是相對於父 widget（本 `_StepListWidget`）的實際位置，與 `e.position()` 同一座標系。

## 三、修改檔案與關鍵程式碼位置

| 檔案 | 位置 |
|---|---|
| `gui/06_gui_main.py` | `:1283` `_row_geometry()`、`:1291` `_drop_index_at()`、`:1299` `_indicator_y()`、`:1309` `dragMoveEvent()` 改呼叫新方法、`:1336` `paintEvent()` 改呼叫新方法；原本兩處 `row_h = 34` 已移除 |
| `tests/test_step_drag_geometry.py` | 新增 9 個測試（詳細如下） |

未改動：`_DragHandle`、規則樹／ROI／截圖等其他拖曳、`_loader.py`、Rule/Step canonical class identity、資料結構、執行邏輯、型別驗證、其他 GUI 排版。

## 四、真實 Qt 幾何測試的驗證方式

測試將 `_StepListWidget` 以 offscreen Qt 顯示並 `layout().activate()` + `processEvents()`，讓 QVBoxLayout 算出真實幾何。所有拖曳 y 座標都由 `row.geometry()` 的 `top()/height()/bottom()` 推出，沒有 mock `geometry()`／`visualGeometry()`，也沒有直接指定預期索引。

| 測試 | 覆蓋 |
|---|---|
| `test_collapsed_rows_have_independent_widgets_and_real_geometry` | 4 列各自獨立 QWidget、高度 32；各列中線上下與列表尾端都得到正確索引 |
| `test_expand_first_form_uses_shifted_geometry_for_later_rows` | 展開第 0 個表單；斷言後續列被下推、舊公式會得到錯誤值、拖曳索引與拖曳結果皆正確 |
| `test_expand_middle_form_uses_shifted_geometry` | 展開中間表單後拖曳其後步驟 |
| `test_repeated_expansion_keeps_single_form_and_correct_geometry` | 連續展開兩個表單（唯一表單設計），再次拖曳位置正確 |
| `test_indicator_line_follows_real_geometry_and_is_painted` | 逐一比對 `_indicator_y()` 與真實列幾何；並 `render()` 到 QImage 掃描 `#4a90d9` 像素，確認插入線確實畫在該 y |
| `test_drag_to_top_and_bottom_with_expanded_form` | 展開表單後拖到最前／最後 |
| `test_invalid_or_cleared_drop_does_not_change_data` | 索引 99 與 `dragLeaveEvent` 清空後 drop，資料與物件身份不變 |
| `test_drop_back_to_original_position_does_not_emit` | 拖回原位置不發 `steps_changed` |
| `test_mainwindow_selection_and_form_lifecycle_after_geometry_drag` | 真實 `MainWindow` 載入任務、展開表單、幾何拖曳；選取的 rule id 不變、表單已釋放、只 emit 一次、順序正確 |

回歸有效性已實證：把本次 source patch 暫時反向套用後重跑，`tests/test_step_drag_geometry.py` 為 **5 failed / 4 passed**（展開情境索引被 clamp 到 4、MainWindow 情境順序錯誤）；恢復 patch 後 9/9 通過。

## 五、實際執行命令與測試結果

```powershell
# 新測試 + 相關既有測試
uv run python -m pytest --no-cov -q tests/test_step_drag_geometry.py tests/test_step_editor_flow.py tests/test_auto_expand_advanced.py
# 63 passed in 3.65s

# 新測試（修正前 / 修正後對照）
uv run python -m pytest --no-cov -q tests/test_step_drag_geometry.py
# 修正後：9 passed in 0.98s
# 暫時反向套用 patch：5 failed / 4 passed（已確認為舊程式行為）

# Lint / 靜態檢查
uv run ruff check .        # All checks passed!
uv run ruff check --fix tests/test_step_drag_geometry.py gui/06_gui_main.py   # All checks passed!
uv run ruff format tests/test_step_drag_geometry.py gui/06_gui_main.py        # 1 file reformatted
uv run ruff format --check .
# 1 file would be reformatted（_version.py 末尾空行）、177 files already formatted
# _version.py 為 BASELINE 既有狀態：本次未修改該檔，git diff 為空。專案無 mypy/pyright 設定，
# 故 ruff 即本專案適用的靜態檢查。

# 全套
uv run python -m pytest --no-cov -q
# 1900 passed, 13 skipped, 2 warnings in 114.55s (0:01:54)
```

實際 git 追蹤的本次變更只有 `gui/06_gui_main.py` 與新增測試檔；`ruff format --check` 對 `_version.py` 的提示在本次改動前即存在，未順手修改以避免無關 diff。

未跑座標校正 `--self-check` / `--diagnose` / `--e2e`：本次只改 Qt widget 內部拖曳排序，不涉及視窗／客戶區座標換算、輸入分派或截圖路徑。

## 六、尚未驗證的風險

1. **真機滑鼠拖曳**：測試以真實 `QDragMoveEvent` / `QDropEvent` 與真實 widget 幾何驅動，未實際用滑鼠在遊戲視窗拖曳；建議目視確認插入線與放開後順序。
2. **同時展開多個表單**：現有設計不支援，故未新增此情境的實作；若未來改為多表單同時展開，`_rows` 仍只含列 widget，本演算法可直接沿用，但需要重新驗證。
3. **版面尚未配置的瞬間**：若在 `insertWidget()` 後、事件迴圈處理 layout 前立刻拖曳，`geometry()` 可能仍是舊值；實際拖曳需滑鼠移動事件，layout 早已生效。測試以 `layout().activate()` 模擬此生效時點。
4. **QPainter 像素比對**：插入線測試在 offscreen 環境以 `#4a90d9` 像素掃描，不同主題／縮放 DPI 下顏色可能不同，但幾何斷言不依賴顏色。
5. **翻譯／文件**：本次未新增或變動 i18n key。

## 七、Commit、Push 與工作區狀態

- 開始前：`master` @ `641fd72`（`feat: 新增步驟編輯自動展開進階設定`），工作區乾淨、無既有 diff。
- 交付時（提交前）：修改 `gui/06_gui_main.py`；新增 `tests/test_step_drag_geometry.py` 與本報告。
- Commit 前檢查 staged diff：僅上述三個檔案，未包含 `_version.py` 或其他 untracked 檔案。
- Commit：`fix: 修正步驟拖曳排序展開表單後的座標判定`
- Push：`origin/master`（遠端 `https://github.com/Sid-1996/ocr-trigger-clicker.git`）。
- Push 後工作區：乾淨，與 `origin/master` 同步。
