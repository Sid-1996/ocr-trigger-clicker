# OCR Engine GUI Reset 與省電模式狀態還原修正（2026-12-10）

> 本報告記錄兩項已確認缺陷的正式修正與回歸證據。
> 未修改 `_loader.py`、未改 PyQt6 / canonical module 或 class identity、未放寬型別驗證、
> 未改 OCR 模型 / provider / 推論流程、未導入 GPU / 多 Worker、未做無關效能重構。
> 既有 untracked 報告、Prototype、benchmark JSON 全部保留，未覆蓋、未清理。

---

## 1. 缺陷根因

### 缺陷 A：GUI reset 作用在錯誤的 module instance

`gui/06_gui_main.py:5935` 使用 `load_sibling("_ocr_engine", "core/02_ocr_engine.py")`，
而正式 OCR 路徑（`core/05_main_loop.py:28`、`04_rule_engine.py:10`、`09_ocr_debug.py:38`
及 GUI 自身 `:3550` / `:5397`）全部使用 `load_sibling("ocr_engine", ...)`。

`_loader.load_sibling` 的 cache key 是 `(name, filename)`，不同 `name` 產生不同 module 實例。
上一階段實測：`sys.modules` 同時存在 `_ocr_engine` 與 `ocr_engine`；
呼叫 GUI 端 `reset_engine()` 後正式 module 的 `_engine` 仍保持原值。
→ 執行中切換省電 / 語系時，正式引擎不會重整。

**全專案掃描**：只有 `gui/06_gui_main.py:5935` 一處使用 `"_ocr_engine"`（詳見 Step 2 檢查），
其餘 30 處全部是 `"ocr_engine"`。

### 缺陷 B：省電 patch 沒有還原機制

`_apply_power_save_thread_limit` 把 `rapidocr_onnxruntime.utils.infer_engine.SessionOptions`
換成 subclass，但原始 class 只存在呼叫期區域變數 `_orig`，模組層級未保存，
也沒有 restore 入口。`_power_save_patched` 只是「避免重複 patch」的 class flag，
不是還原機制 → 停用省電後 class identity 未恢復，新建 session 仍套用 2-thread 上限。

---

## 2. 實際修改檔案與行號

| 檔案 | 位置 | 修改 |
|---|---|---|
| `gui/06_gui_main.py` | `:5935` | `load_sibling("_ocr_engine", ...)` → `load_sibling("ocr_engine", ...)`（1 字） |
| `core/02_ocr_engine.py` | `:18` | 新增模組級 `_ORIGINAL_SESSION_OPTIONS: type \| None = None` |
| `core/02_ocr_engine.py` | `:94-124` | `_apply_power_save_thread_limit`：先檢查 class flag 避免重複包裝；仅在尚未保存時保存真正原始 class（避免把已 patch class 誤存為原始） |
| `core/02_ocr_engine.py` | `:127-139` | 新增 `restore_power_save_thread_limit()`：仅在目前 class 帶本模組 flag 時還原成保存的原始 class |
| `core/02_ocr_engine.py` | `:185-199` | `init_engine()` 省電分支拆分讀取與套用：True → patch；False → restore；讀取失敗 → 依預設不限制並 restore；套用失敗 → warning，不吞掉例外 |
| `tests/test_ocr_reset_power_save.py` | 新增 | 10 個回歸測試 |

保留既有語意：thread limit 仍為 `2`、log 訊息不變、`use_cls=False` /
`rec_batch_num=1` / provider / 模型 / warmup / singleton / 5 次失敗重啟全部未動。

---

## 3. GUI module identity 測試證據

測試以 `monkeypatch` spy `_loader.load_sibling`，呼叫**正式的** `SettingsDialog._on_accept`
（`gui/06_gui_main.py`，以既有 `_settings_dialog` factory 建立省電由 True → False 的 fake），
並將正式 module 的 `_engine` 設為 `"SENTINEL"`：

| 測試 | 斷言 | 結果 |
|---|---|---|
| `test_gui_reset_uses_canonical_module_name` | 請求 OCR module 的呼叫清單恰為 `[("ocr_engine", "core/02_ocr_engine.py")]`；無 `("_ocr_engine", ...)`；`sys.modules` 無 `_ocr_engine` | passed |
| `test_gui_reset_clears_canonical_engine` | `_on_accept` 後 `_ocr._engine is None` | passed |

→ GUI 取得的 module 與正式 OCR module 是同一個物件（同一 `load_sibling` cache key），
且不產生第二份 module instance。

**負向驗證**（`git show HEAD:gui/06_gui_main.py` 舊版仍用 `"_ocr_engine"`）：
以舊名稱呼叫 `load_sibling("_ocr_engine", ...)` 取得 GUI module，
設定 `prod._engine='SENTINEL'` 後呼叫 `gui.reset_engine()`：

```text
OLD-style GUI reset: prod._engine still SENTINEL ; gui._engine None
```

→ 若名稱未修正，新測試必然失敗。

---

## 4. Patch 前後 class identity 與 thread 設定

測試直接呼叫正式 `_apply_power_save_thread_limit` / `restore_power_save_thread_limit`，
只建立 `SessionOptions()` 物件（不建立 ONNX Session、不載入模型）：

| 情境 | class identity | `intra_op_num_threads` | `_ORIGINAL_SESSION_OPTIONS` |
|---|---|---:|---|
| 初始停用（restore） | `is 原始 class` | 0 | None → restore no-op |
| 啟用 | 新 class（`__name__="SessionOptions"`、`_power_save_patched=True`、`__bases__==(orig,)`） | **2** | 保存真正原始 class |
| 重複啟用 | 與第一次**同一個 class**（不疊加包裝） | 2 | 仍是原始 class |
| 停用 | 恢復原始 class identity | 0 | 保留原始 class（供下次啟用） |
| 停用→停用 | 原樣，不破壞 | 0 | 不變 |
| 啟用→停用→啟用 | 新 patch class（不等於第一次），基底仍是原始 class | 2 | 仍是原始 class |
| reset + lazy init（設定 True） | patch class | 2 | 正確 |
| reset + lazy init（設定 False） | 原始 class | 0 | 正確 |
| 讀取設定丟出例外 | 還原原始 class | 0 | 正確（依預設不限制） |

**負向驗證**（`git show HEAD:core/02_ocr_engine.py` 舊版）：

```text
OLD has restore_power_save_thread_limit? False
OLD after simulated disable: still patched? True
OLD patched intra_op= 2 orig intra_op= 0
```

→ 若 restore 未加入，`test_disable_restores_class_identity` 等測試必然失敗。

---

## 5. 實際執行命令、測試數量、退出碼

| 命令 | 結果 | 退出碼 |
|---|---|---|
| `uv run ruff check --fix core/02_ocr_engine.py gui/06_gui_main.py tests/test_ocr_reset_power_save.py` | 3 errors（皆自動修正） | 0 |
| `uv run ruff format core/02_ocr_engine.py gui/06_gui_main.py tests/test_ocr_reset_power_save.py` | 1 reformatted | 0 |
| `uv run ruff check core/02_ocr_engine.py gui/06_gui_main.py tests/test_ocr_reset_power_save.py` | All checks passed | 0 |
| `uv run python -m pytest --no-cov -q tests/test_ocr_reset_power_save.py` | **10 passed in 0.88s** | 0 |
| 相關 7 檔（新測試 + init + OCR + MainLoop + GUI save safety） | **213 passed in 37.98s** | 0 |
| `uv run python -m pytest --no-cov -q` | **1937 passed, 13 skipped, 2 warnings in 113.83s**（較上次 +10） | 0 |
| `uv run ruff check .` | All checks passed | 0 |
| `uv run ruff format --check .` | 2 個**既有**檔案被點名（見下），未改動 | 1 |
| 負向驗證（系統 temp，`git show HEAD:*`） | 兩項旧缺陷成功重現 | 0 |

`ruff format --check .` 的 2 個檔案為既有 `_version.py:29` 與既有報告
`devtools/reports/rapidocr-directml-prototype-2026-12-09.md:68`，**不是本任務檔案，未順手修改**。
本任務新增 / 修改的 `.py` 已通過 ruff check 與 format。

---

## 6. 尚未驗證的風險

1. **真實 GUI 驗收未做**：測試以正式 `SettingsDialog._on_accept` 搭配 fake controller 執行，
   未操作真實 Qt 視窗；建議在真 app 手動切換省電 / 語系，確認執行中引擎確實重整。
2. **真實 ONNX Runtime session 未建立**：測試只觀察 `SessionOptions` class identity 與
   `intra_op_num_threads`，未建立真實 session，也未量測實際 CPU 占用下降。
   ── 若主張省電有效，仍需真機量測（依 `docs/dev/TECHNICAL.md` 的真機 A/B）。
3. **已建立的 engine 不會被就地改動**：restore 只影響「新建」的 session；
   既有 `_engine`（若未 reset）仍持有舊 session。正式流程由 GUI reset → lazy init 重建，
   路徑已覆蓋；但直接在執行中改 config 而不經 GUI 的情境未驗證。
4. 省電切換與 i18n 語系切換共用同一筆 config 寫入；語系變更需重啟，
   本修正只確保 reset 目標正確，未重新驗證重啟流程。

**是否需要真實 GUI / 真實 ONNX Runtime 驗收**：需要。本報告的自動化測試足以證明
module identity 與 class identity / thread 參數的正確性，但「使用者感知」層面
（真 app 切換後 CPU 占用下降、引擎確實重建）仍需真機驗收。

---

## 7. Git 狀態

修改前：branch `master`、HEAD `b646e6460e66035fe606cb9cd035267529233177`、
upstream `origin/master`、ahead 1；`git diff` 為空；所有既有 untracked 報告 / Prototype /
benchmark JSON 完整保留。

本報告完成後只 stage 本次明確歸屬的 4 個檔案：
`core/02_ocr_engine.py`、`gui/06_gui_main.py`、`tests/test_ocr_reset_power_save.py`、本報告。
不混入既有 untracked 工作。commit 後回報 branch / HEAD / ahead-behind / 工作區狀態。

---

**最後更新**：2026-12-10。本報告為新檔，未覆蓋任何既有報告。
