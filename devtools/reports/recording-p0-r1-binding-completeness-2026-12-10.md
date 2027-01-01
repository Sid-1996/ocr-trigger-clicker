# Recording P0-R1：多 Session 任務綁定完整性補正

日期：2026-12-10
基準：HEAD `da43e240b0815d55075379931c27fee8cb226e29`（Recording P0 已送出版本）
性質：小範圍補正，不改變座標轉換、任務合併及 Session 清理邏輯。

---

## 1. 問題與根因

`core/20_recorder_convert.py::_task_binding()` 以 set comprehension 收集欄位值：

```python
titles = {m["window_title"].strip() for m in metas if ...}
modes = {m["interaction_mode"] for m in metas if ...}
if len(titles) == 1:
    binding["window_title"] = ...
```

set 收集時**直接濾掉缺少／空白／無效值的 Session**，因此「只有一個 Session 提供值」時 `len(set)==1` 仍成立，會把該值寫入新任務。這違反 P0 建立的契約「所有 Session 一致才寫入」，可能把某個 Session 的視窗或互動模式誤套到整份新任務，尤其在合併多段錄製時。

## 2. 修正方式

`core/20_recorder_convert.py`：

1. 新增模組常數 `_VALID_INTERACTION_MODES = frozenset({"pynput", "frida", "hybrid"})` 與 `_MISSING_BINDING` 哨兵（`:80-82`）。
2. 新增 `_unanimous_binding(values)`（`:148-154`）：必須所有值存在且完全相同才回傳該值， else 回 `_MISSING_BINDING`。
3. 重寫 `_task_binding()`（`:157-188`）：
   - `window_title`：逐 Session 取值；非字串／空白／缺值一律轉為 `_MISSING_BINDING`。
   - `interaction_mode`：逐 Session 取值；不在合法集合者轉為 `_MISSING_BINDING`。
   - 兩欄位**各自獨立**呼叫 `_unanimous_binding()`；任一 Session 缺值／空白／無效／衝突 → 該欄位不寫入。
   - `metas` 為空時兩欄位皆不寫入。

未觸及：`_event_basis`、`_coord_space_supported`、三層轉換、`merge_rule_entries`、`core/19_recorder.py` 的清理函式、`gui/06_gui_main.py` 的清理流程、i18n 與既有任務格式。

## 3. 新增測試（`tests/test_recording_p0.py`，+4 tests）

| 測試 | 情境 | 預期 |
|---|---|---|
| `test_binding_title_missing_in_one_session_is_not_written` | A 有 title、B 缺 title（模式一致） | 不寫 `window_title` |
| `test_binding_mode_missing_in_one_session_is_not_written` | A 缺 mode、B 有 mode（title 一致） | 只寫 `window_title`，不寫 `interaction_mode` |
| `test_binding_invalid_mode_is_not_written` | `pynput` + `postmessage`（無效） | 不寫 `interaction_mode` |
| `test_binding_blank_title_is_not_written_but_mode_is` | 空白 title + 正常 title， mode 皆 `hybrid` | 只寫 `interaction_mode` |

原有 `test_task_binding_from_session_meta`（全部一致）與 `test_conflicting_and_old_sessions_do_not_write_binding`（title 衝突但 mode 一致）維持通過，未在 R1 中修改。

## 4. 實際執行命令、結果與 exit code

| 命令 | 結果 | exit code |
|---|---|---|
| `git branch --show-current` / `git rev-parse HEAD` / `git status --short` / `git diff --stat` / `git diff --cached --stat` | branch `master`，HEAD `da43e24...`；修改前 tracked tree 乾淨，15 項 untracked 全數保留 | 0 |
| `uv run ruff check --fix core/20_recorder_convert.py tests/test_recording_p0.py` | `All checks passed!` | 0 |
| `uv run ruff format core/20_recorder_convert.py tests/test_recording_p0.py` | `1 file reformatted, 1 file left unchanged`（僅本次修改檔） | 0 |
| `runpy core/19_recorder.py` self-check | `All 7 checks passed` | 0 |
| `runpy core/20_recorder_convert.py` self-check | `All checks passed` | 0 |
| `uv run python -m pytest --no-cov -q tests/test_recording_p0.py tests/test_recorder.py tests/test_recorder_convert.py tests/test_record_merge_data_safety.py tests/test_i18n.py` | `56 passed in 18.17s` | 0 |
| `uv run python -m pytest --no-cov -q`（完整） | `1957 passed, 13 skipped, 2 warnings in 127.26s`，`PYTEST_EXITCODE=0` | **0** |

完整 pytest 以 `%TEMP%\opencode\run_full_pytest.py` runner 取得真實 process exit code（避免 PowerShell 巢狀引號問題）；runner 不在專案內。

## 5. 修改檔案與關鍵位置

- `core/20_recorder_convert.py:80-82`（常數）、`:148-154`（`_unanimous_binding`）、`:157-188`（`_task_binding`）
- `tests/test_recording_p0.py`：新增 4 個完整性測試（位於 P0-B 區段）

## 6. 尚未驗證／剩餘風險

- 真機多段錄製來自不同視窗／模式時，新任務刻意不寫任何衝突欄位（保守行為），需使用者手動指定；這是既有設計，不是 R1 回歸。
- 舊 session 缺 meta 仍視為不提供綁定，向後相容由既有測試把關。
- 無真機需求：本次只改純函式，沒有 Win32／Qt／輸入路徑變動。
