# OCR Engine 初始化回歸測試與省電模式問題調查（2026-12-10）

> **本報告分兩部分**：A 新增正式回歸測試；B 唯讀省電模式調查（**未修改省電模式正式程式碼**）。
> 所有既有報告、Prototype、untracked 工作區內容完整保留，未覆蓋、未刪除、未混入。
> 未引入新技術、未改依賴 / `pyproject.toml` / lockfile、未改 `_loader.py`、
> 未複製 canonical classes、未放寬 `isinstance`、未改 MainLoop / Rule / Verify / Input 邊界、
> 未改 Stop / on_fail / Release 語意、未改模型 / 辨識參數 / Provider、未導入 GPU 路徑。

---

## 0. 開始前檢查

| 項目 | 值 |
|---|---|
| branch | `master` |
| HEAD | `6fdc3d321f166b41860ba1566da3994aa2db6cff` |
| remote tracking | `origin/master`（`git rev-parse --abbrev-ref --symbolic-full-name @{upstream}`），無 ahead/behind |
| `git status -sb` | `## master...origin/master`；` M core/02_ocr_engine.py`；untracked：上一階段 3 個 benchmark 檔 + 既有 5 個 benchmark 檔 + `devtools/prototype/` + `devtools/reports/` |
| staged diff | **空**（`git diff --cached` 無輸出） |
| unstaged diff | 只有 `core/02_ocr_engine.py` 的 2 行刪除（上一階段 P0 重複建構修正） |
| 最近 OCR Engine 相關 commit | `d49ea3c` 移除死函式；`284e7ca` OCR Debug 文字差異；`6fd2a5d` **省電模式變更即時生效（reset OCR 引擎懶載入）**；`78728e0` **新增省電模式，限制 OCR 執行緒**；`68f762b` 英文模型；`ba23101` patch 相容性驗證 |
| 既有報告 | `devtools/reports/cpu-ocr-phase2-profile-2026-12-10.md` 及 3 份 2026-12-09 報告，**全部保留** |
| 既有測試 | `tests/test_ocr_merge.py`、`test_ocr_precluster.py`、`test_ocr_debug_text_diff.py`、`tests/conftest.py::make_main_loop` 已讀取 |

**`core/02_ocr_engine.py` 現況**：singleton guard（`:128-132`）、省電 patch（`:94-115, 165-172`）、
單一 `_engine = RapidOCR(**kwargs)`（`:174`，上一階段已移除重複行）、lazy init（`:276-281`）、
5 次失敗重啟（`:37-52`）、`reset_engine()`（`:118-125`）全部如預期。

---

# A. 初始化回歸測試

## A.1 新增檔案

`tests/test_ocr_engine_init.py`（5 個測試案例，全部通過）。

## A.2 測試設計：計數真正的建構，而不是獨立的 mock 函式

- 以 `load_sibling("ocr_engine", "core/02_ocr_engine.py")` 取得**正式 MainLoop 使用同一個 module 實例**。
- `monkeypatch.setattr(_ocr, "RapidOCR", _SpyRapidOCR)` 替換 module-level 建構子；
  `init_engine()` 內的 `_engine = RapidOCR(**kwargs)` 因此走進 spy，**每次建構都記一筆 kwargs**。
- spy 回傳 `_FakeEngine`，其 `text_rec` 提供 `resize_norm_img(self, img, max_wh_ratio)`（3 參數）
  與 `rec_image_shape`，讓 `init_engine()` 的版本相容性檢查、monkey-patch 與 warmup 都能走完真實流程。
  **不建立 ONNX session、不下載模型、不碰 GPU**。
- `monkeypatch.setattr(run_config, "get_config_power_save", lambda: False)` 固定省電關閉，
  避免測試碰到全域 `infer_engine.SessionOptions` patch。

## A.3 全域狀態隔離與恢復

全部交給 pytest `monkeypatch`（測試結束自動還原）：

| 狀態 | 處理 |
|---|---|
| `_ocr._engine` | 設為 `None`，monkeypatch 記錄原值並還原 |
| `_ocr.RapidOCR` | spy 取代，結束還原 |
| `_ocr._OCR_FAILURE_COUNT` | 設 0，結束還原 |
| `_ocr._OCR_HEALTH_CALLBACK` | 設 `None`，結束還原 |
| `core.run_config.get_config_power_save` | 固定 `False`，結束還原 |

`_engine_lock` / `_OCR_FAILURE_LOCK` **不替換**，只由正式函式正常使用，因此 Lock 身份不被改變。

## A.4 五個案例實際驗證的行為

| 測試函式 | 驗證行為 | 斷言重點 |
|---|---|---|
| `test_init_engine_builds_rapidocr_exactly_once` | 正常初始化走真實 `init_engine()` | `len(builds) == 1`、`_engine is not None` |
| `test_repeated_init_engine_is_guarded` | 連續呼叫 3 次 `init_engine()` | 建構 1 次且 `_engine` 身份不變（singleton guard） |
| `test_reset_then_lazy_init_builds_once` | `reset_engine()` → `_run_engine()` lazy init | reset 後 `_engine is None`、清空計數後 lazy init 只建構 1 次 |
| `test_failure_restart_builds_once_and_resets_counter` | 第 5 次失敗 `_incr_ocr_failure()` 重啟 | 回傳 `True`、只多建構 1 次、counter 歸 0、health callback 收到正確訊息 |
| `test_init_engine_keeps_production_kwargs` | 回歸測試不得改變正式初始化設定 | `det_limit_type/max`、`det_limit_side_len=480`、`use_cls=False`、`rec_img_shape=[3,48,320]`、`rec_batch_num=1`、`provider` 清單全部照舊 |

## A.5 測試有效性負向驗證（證明不是只測 mock）

從 `git show HEAD:core/02_ocr_engine.py` 取出**含重複建構的舊版**到系統 temp（不修改工作區），
用同一個 `_FakeEngine` / spy 策略載入並呼叫 `init_engine()`：

```text
HEAD (buggy) RapidOCR constructions = 2
regression assert len(build_spy) == 1 would FAIL? True
```

→ 若重複建構回歸，新測試**確實會失敗**；目前正式檔（已移除重複行）為 1 次，測試通過。

## A.6 A 部分測試結果

| 命令 | 結果 | 退出碼 |
|---|---|---|
| `uv run python -m pytest --no-cov -q tests/test_ocr_engine_init.py` | **5 passed in 2.73s** | 0 |
| 相關 6 檔（含 MainLoop / GUI save safety） | **203 passed in 36.55s** | 0 |
| 全套 `uv run python -m pytest --no-cov -q` | **1927 passed, 13 skipped, 2 warnings in 117.07s**（較基準 1922 +5） | 0 |

---

# B. 省電模式切換問題唯讀調查

## B.1 設定來源與持久化（已確認事實）

- `core/run_config.py:54-66 get_config_power_save()`：讀 `get_data_path("config.json")` 的
  `power_save_mode`，`bool()` 轉換，例外回 `False`。
- GUI `gui/06_gui_main.py:5848` 把 `self._power_save.isChecked()` 寫入 config；
  `:5860-5930` 執行 save，失敗則提前 return；
  `:5829` 先讀 `old_power_save`，`:5931` 在 save 成功後比較新舊值。
- 目前設定值：`False`（`get_config_power_save() == False`）。

## B.2 完整呼叫鏈（已確認事實）

```
GUI 存檔成功
  └─ gui/06_gui_main.py:5931  新舊 power_save 不同
       └─ :5935 load_sibling("_ocr_engine", "core/02_ocr_engine.py")   ← 注意底線前綴
            └─ :5936 _ocr_mod.reset_engine()

正式 OCR（MainLoop）
  └─ core/05_main_loop.py      load_sibling("ocr_engine", "core/02_ocr_engine.py")  ← 無底線
       └─ core/02_ocr_engine.py:276-281 _run_engine → lazy init_engine()
            └─ :165-172 from core.run_config import get_config_power_save
                 └─ True → _apply_power_save_thread_limit(2)   (:94-115)
                      └─ rapidocr_onnxruntime.utils.infer_engine.SessionOptions
                         被換成 _LimitedSessionOptions（__name__ 仍是 "SessionOptions"）
                         __init__ 設 intra_op_num_threads = 2
```

GUI 其餘兩處（`gui/06_gui_main.py:3550`、`:5397`）用的是**正確的** `"ocr_engine"`；
只有 `:5935` 是 `"_ocr_engine"` — 這是單一處的名稱不一致。

## B.3 被 patch 的函式、原始函式保存與恢復（已確認事實，實際執行證明）

以唯讀 python 行程（`uv run python -c`）取得實際引用與實例屬性：

| 量測 | 結果 |
|---|---|
| `load_sibling("_ocr_engine", ...) is load_sibling("ocr_engine", ...)` | **False** |
| `sys.modules` 中同時存在 | `['_ocr_engine', 'ocr_engine']` |
| `prod._engine='PROD_SENTINEL'` 後呼叫 `gui.reset_engine()` | `prod._engine` 仍為 `'PROD_SENTINEL'`；`gui._engine` 為 `None` |
| patch 前 `infer_engine.SessionOptions()` 的 `intra_op_num_threads` | `0`（ORT 預設，用滿邏輯核） |
| 呼叫 `_apply_power_save_thread_limit(2)` 後 | `SessionOptions` 換成新 class；`_power_save_patched=True`；`__name__="SessionOptions"`；實例 `intra_op_num_threads=2` |
| 再呼叫一次 | `SessionOptions` 引用不變（`S1 is S2`）→ **不會重複 patch** |
| 模擬停用（正式程式沒有還原呼叫） | `infer_engine.SessionOptions is S1` → **仍是被 patch 的 class** |

**原始函式 / class 的保存方式**：`_apply_power_save_thread_limit` 內區域變數 `_orig = infer_engine.SessionOptions`
只存活於呼叫當下；模組層級**沒有保存原始 class**，也**沒有任何 restore 函式**。
`_power_save_patched` 是設在 subclass 上的 class flag，只用於「避免重複 patch」，不是還原機制。
（驗證腳本在本行程末尾把 `infer_engine.SessionOptions` 設回 `S0`，未寫入任何檔案。）

## B.4 逐題回答

| 問題 | 回答（證據） |
|---|---|
| 目前省電模式改變哪些實際行為？ | 只把 ONNX session 的 `intra_op_num_threads` 從 `0` 改成 `2`（實測），降低 CPU 占用、代價是單次辨識稍慢。不改模型、provider、影像處理、結果。 |
| 啟用後再停用，是否恢復原始行為？ | **否**（已確認）。停用時 `init_engine()` 不呼叫 patch，但 `infer_engine.SessionOptions` 仍是 `_LimitedSessionOptions`，新 session 仍 2 threads。 |
| 多次啟用／停用是否重複 patch 或遺失原始函式？ | **不會重複 patch**（class flag 提前 return，實測 `S1 is S2`）；但**原始 class 在模組層級從未被保存**，一旦 patch 就無法回到原值。 |
| 是否有初始化順序造成的狀態錯亂？ | **有**（已確認）：Engine 尚未初始化時切換 → 設定寫入 config，首次 init 讀到新值，路徑正確；Engine 已建立後切換 → GUI `reset_engine()` 作用在另一個 module 實例（B.3），正式 engine 不被重整，新設定不生效。 |
| 是否影響正確性、效能或穩定性？ | 正確性：不影響（只是執行緒數）。效能：**會** — 停用後仍慢；GUI 切換不生效時設定不如預期。穩定性：未觀察到 crash（本階段未做長時間壓力測試）。 |
| 是否有既有測試覆蓋？ | **沒有**。Grep `tests/` 的 `power_save|SessionOptions|_power_save_patched` 只有 `test_gui_save_safety.py:183,202` 的 fake 值（SimpleNamespace），未驗證 reset 目標 module、也未驗證 patch 還原。 |

## B.5 目前正式使用是否受影響

- 目前 `power_save_mode=False`，且 process 未曾啟用過 → `infer_engine.SessionOptions` 未被 patch → **目前無實際影響**。
- 若使用者在同一程式生命週期內「啟用 → 停用」：省電限制殘留（效能較慢，正確性無虞）。
- 若使用者在執行中切換省電模式：因 module 名稱不一致，設定不會即時套用（直到程式重啟或 5 次失敗重啟）— 這是功能性缺陷，非 crash。

## B.6 建議修正方向（本階段**未執行**）

1. **最小且優先**：`gui/06_gui_main.py:5935` 的 `"_ocr_engine"` 改為 `"ocr_engine"`（1 個字）。
   - 驗證：GUI 切換省電後，`ocr_engine` module 的 `_engine` 確實被清成 `None`。
2. 為 `_apply_power_save_thread_limit` 增加模組級原始 class 保存與還原入口
   （例如 `_ORIG_SESSION_OPTIONS` + `restore_power_save_thread_limit()`），
   並在省電停用時呼叫；或每次 `init_engine()` 依目前設定明確設定 / 還原。
   - 驗證：啟用→停用後 `infer_engine.SessionOptions is _ORIG_SESSION_OPTIONS`，且新 session 的
     `intra_op_num_threads == 0`。
3. 補兩條自動化測試：GUI reset 作用於正式 module、patch 可還原。

> 不建議在本任務順手改：B 是唯讀調查，且修正會碰到 GUI 與 patch 生命週期，應獨立任務處理。

---

## 11. 已執行命令與檢查清單

```powershell
# 開始前
git branch --show-current; git rev-parse HEAD
git rev-parse --abbrev-ref --symbolic-full-name '@{upstream}'
git status -sb; git remote -v; git diff; git diff --cached
git log --oneline -20 -- core/02_ocr_engine.py

# A：新增測試 + lint + 測試
uv run ruff check --fix tests/test_ocr_engine_init.py
uv run ruff format tests/test_ocr_engine_init.py
uv run ruff check tests/test_ocr_engine_init.py
uv run python -m pytest --no-cov -q tests/test_ocr_engine_init.py        # 5 passed, exit 0
uv run ruff check .                                                      # All checks passed, exit 0
uv run ruff format --check .                                             # exit 1（見下）
uv run python -m pytest --no-cov -q tests/test_ocr_engine_init.py `
  tests/test_ocr_merge.py tests/test_ocr_precluster.py `
  tests/test_ocr_debug_text_diff.py tests/test_main_loop.py `
  tests/test_gui_save_safety.py                                         # 203 passed, exit 0
uv run python -m pytest --no-cov -q                                     # 1927 passed / 13 skipped, exit 0

# B：唯讀實證（系統 temp，結束即刪）
git show HEAD:core/02_ocr_engine.py → temp → importlib 載入 → spy 計數 = 2
uv run python -c "load_sibling('_ocr_engine',...) is load_sibling('ocr_engine',...)"  # False
uv run python -c "gui.reset_engine() 後 prod._engine 不變"                            # 已確認
uv run python -c "_apply_power_save_thread_limit 前後 SessionOptions 引用/屬性"       # 已確認
```

`uv run ruff format --check .` 退出碼 1，但**僅兩個既存檔案**被點名：`_version.py:29` 與
既有報告 `rapidocr-directml-prototype-2026-12-09.md:68`。兩者都不是本任務檔案，
**未格式化、未改動**（避免混入既有工作）。本任務新增 / 修改的 `.py` 已通過 ruff check 與 format。

---

## 12. 最終分類

### 已完成且通過

- A：新增 `tests/test_ocr_engine_init.py`（5 案例），計數真正 `init_engine()` 路徑的建構次數，
  完整還原全域狀態；5 passed / 203 passed / 1927 passed。
- 負向驗證：HEAD 舊版計到 2 次建構，證明測試對回歸敏感。
- B：以實際 module 引用與函式執行確認省電模式的兩項缺陷（詳見 B.3）。

### 已確認但尚未修正（本階段只調查）

1. `gui/06_gui_main.py:5935` 用 `"_ocr_engine"`，與正式 `"ocr_engine"` 不同 → reset 不到正式 engine。
2. `_apply_power_save_thread_limit` 沒有還原機制 → 停用省電後仍維持 2-thread 限制。
3. 既有測試未覆蓋上述任一情境。

### 尚未驗證

- 真實 GUI 點選省電開關後的端到端行為（本階段只做唯讀引用與函式層驗證，未操作真實 Qt 視窗）。
- 長時間 / 跨 process 的 patch 殘留影響與 CPU 占用實測。
- 修正方案的回歸測試（尚未實作，因本階段不改正式程式碼）。

### 建議後續任務

1. 獨立修正 GUI module 名稱（1 字）+ 補一條 GUI reset 目標測試。
2. 獨立設計省電 patch 的 restore 機制 + 補啟用→停用還原測試。
3. 兩項修正後再依 AGENTS.md 跑完整 lint / pytest / 真機 A/B（若有效能主張）。

---

**最後更新**：2026-12-10。本報告為新檔，未覆蓋任何既有報告；既有 untracked 工作區內容完整保留。
