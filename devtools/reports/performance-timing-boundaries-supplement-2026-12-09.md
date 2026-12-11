# P1 補充調查：Benchmark 計時邊界與完整生命週期 A/B（2026-12-09）

> 本報告是**獨立補充報告**，保留 `performance-optimization-audit-2026-12-09.md`、
> `rapidocr-directml-prototype-2026-12-09.md` 及所有原始結果。
> 未修改正式產品程式碼、依賴、`pyproject.toml`、lockfile 或 P1 Prototype 核心；
> 只新增一個工作流程量測腳本與本報告。

---

## 1. Benchmark 計時邊界（逐項對照程式碼）

### 1.1 P1 Prototype `devtools/prototype/dml_gpu/bench_dml.py`

| 項目 | 證據位置 | 結論 |
|---|---|---|
| Engine 建構起點 | `:218` `t0 = time.perf_counter()`；`:219` `engine = RapidOCR(**kwargs)` | **計時起點就在 `RapidOCR()` 之前** |
| ONNX Session 建立 | `RapidOCR.__init__` → `TextDetector/TextRecognizer` → `OrtInferSession` → `InferenceSession`（`rapidocr_onnxruntime/main.py:52-58`、`utils/infer_engine.py:43-47`） | **包含在 `init_ms` 內** |
| 初始化計時終點 | `:220` `env["init_ms"] = ...` | 初始化**獨立欄位**，不進任何 p50/p95 |
| resize patch | `:223-233` | 在初始化之後、且在計時區間外套用 |
| Warmup | `:244-247`，單獨記 `env["warmup_ms"]` | **1 次** 96×256 白底圖，完全排除在統計之外 |
| First Inference | `:252-254` `first_ms`，只寫入 `:273` `first_inference_ms` | **不含在 `samples`**，因此不在 p50/p95 |
| Warm Inference | `:260-265` 迴圈 `n` 次（大圖 5、小圖 12），`:274` `stats(samples)` | p50/p95/p99 **只來自暖機後推論** |
| 是否重建 Engine | `:219` 只建立一次；後面所有尺寸與 `:295-303` 的 60 次穩定性都共用 | **重用同一 Engine** |
| 穩定性段落 | `:292-311` | 獨立 60 次量測，首幀未排除（屬另一筆統計） |

→ P1 報告中的 2.23x / 3.45x / 3.55x / 4.86x **全部是暖機後推論倍數**。
初始化（CPU 446.5 ms / DML 1236.5 ms）與 warmup（75.8 / 599.4 ms）分開記錄，
從未被拿去算那些倍數。

### 1.2 四類時間的明確定義（據此解讀所有數字）

| 類別 | 定義 | 對應欄位 |
|---|---|---|
| Cold Start | `init_engine()` → `RapidOCR()` + ONNX Session + 引擎內部 tiny warmup | `env.init_ms` / `workflow_*.json::init_ms` |
| First Inference | 引擎建好後第一次「實際任務圖片」推論（含 DML kernel/shader 成本） | `results[*].first_inference_ms`；workflow 第 1 幀 |
| Warm Inference | 暖機後穩態推論 | `results[*].warm.p50/p95`；workflow 第 2～N 幀 |
| End-to-End | Cold Start + First + Warm + 完整工作流（本補充新增） | `workflow_*.json::checkpoints[k].end_to_end_ms` |

---

## 2. `sim_task.py` 65 規則任務模擬的初始化與幀耗

| 問題 | 程式碼證據 | 答案 |
|---|---|---|
| Engine 是否在計時前初始化？ | `sim_task.py:234-242` `_build_loop()` 呼叫 `tests/conftest.py:15` `make_main_loop()`，該 factory 以 `MainLoop.__new__` 跳過 `__init__`（`conftest.py:25`），**沒有呼叫 `init_engine()`**；`core/05_main_loop.py:493` 的 `init_engine()` 只存在於正式 `__init__`，模擬路径不經過 | **否**。首次 `recognize()` 時才 lazy init |
| 首次推論在哪裡觸發？ | `core/05_main_loop.py:71 recognize = _ocr.recognize` → `core/02_ocr_engine.py:276-281 _run_engine()` 發現 `_engine is None` 時呼叫 `init_engine()` | 在**第 1 幀的 `_process_rules()` 內部** |
| 幀計時區間 | `sim_task.py:359-361`：`started = time.perf_counter()` → `ml._process_rules(...)` → `frames_ms.append(...)` | 只包 `_process_rules`，但第 1 幀**含** lazy init + warmup |
| 352 ms/frame 是否排除初始化？ | `sim_task.py:84` `steady = frames_ms[1:]`；`:133` 明說「已排除首幀模型暖機」；原輸出首幀 2685.5 ms、穩態 352.2 ms | **是**。352.2 ms 是排除第 1 幀後的穩態平均，**初始化成本完全不在其中** |
| 每幀重建 Engine 嗎？ | 全過程只有一個 `ml` 實例（`sim_task.py:339`），`_ocr` 是模組單例（`02_ocr_engine.py:15, 131`） | **否**，重用同一 Engine |
| OCR 呼叫次數 | `sim_task.py:362-364` 讀 `_frame_ocr_profile["calls"]`；原輸出 4.45 次/幀、256.8 ms/幀 | 與補充工作流 4.68 次/幀一致（seed/幀序相同，四捨五入差異） |
| ROI 尺寸分布 | `tests/data/fixture_task.json`：65 規則、21 個 detect/compare 步驟（18 個在啟用群組）、**全部有 bounded ROI、0 個全畫面 ROI**；比例座標 × capture_size 1920×1080 → 像素尺寸 73×30 ～ 395×75，中位面積約 12,460 px² | 都是**小 ROI**；這正是 DML 在真實任務變慢的關鍵 |
| 快取命中 | 補充工作流實測 `cache_hits_total/frame` = CPU **18.64**、DML **18.25**（幾乎相同） | 兩邊工作負載一致，快取沒有被 EP 影響 |
| 模擬是否包含首次推論成本 | 第 1 幀 2685.5 ms 含 lazy init + warmup，但被 `steady` 排除 | **包含在原始資料、排除在 352 ms 結論** |

---

## 3. 補充：完整生命週期工作流 A/B（1 / 10 / 100 幀）

### 3.1 方法（新增隔離腳本，不碰 Prototype 核心）

`devtools/prototype/dml_gpu/workflow_end_to_end.py` 以**正式直譯器**執行，
用 `PYTHONPATH` 分別指向兩個隔離 venv 的 site-packages，因此兩邊只有 ONNX EP 不同：

```powershell
$env:PYTHONPATH = "...\venv-cpu\Lib\site-packages"
& ".\.venv\Scripts\python.exe" devtools\prototype\dml_gpu\workflow_end_to_end.py --label cpu --out ...\workflow_cpu.json

$env:PYTHONPATH = "...\venv-dml\Lib\site-packages"
$env:OTC_PROTOTYPE_DML = "1"
& ".\.venv\Scripts\python.exe" devtools\prototype\dml_gpu\workflow_end_to_end.py --label dml --out ...\workflow_dml.json
```

- 工作負載：`tests/data/fixture_task.json`（65 規則）+ `sim_task._build_loop()` + seed 1、CORE_FRAMES 4 幀池、**100 幀**。
- DML 模式只在 prototype 內把 `det_use_dml=True / rec_use_dml=True` 注入 `RapidOCR` kwargs；
  未修改正式 `init_engine()`。
- **初始化在計時前顯式呼叫一次**（`init_engine()`，含引擎內部 warmup），之後 100 幀重用同一引擎。
- 1/10/100 幀是**同一個 session 的累積checkpoint**（init 只計一次），不是各自重新初始化。
- 兩邊都測到 `engine_builds = 2`（正式 `02_ocr_engine.py:174,176` 的重複建構仍在），
  session providers 分別為 `CPUExecutionProvider` 與 `DmlExecutionProvider` — **EP 差異真實存在**。

### 3.2 實測結果

| checkpoint | 項目 | CPU | DirectML | DML/CPU |
|---:|---|---:|---:|---:|
| — | 初始化（含 2 次建構 + 內部 warmup） | **1142.769 ms** | **2063.854 ms** | **1.81x 較慢** |
| 1 幀 | 工作流耗時 | 307.894 ms | 831.291 ms | 2.70x 較慢 |
| 1 幀 | **End-to-End** | **1450.663 ms** | **2895.145 ms** | **2.00x 較慢** |
| 10 幀 | 工作流耗時 | 2157.736 ms | 3389.444 ms | 1.57x 較慢 |
| 10 幀 | 平均每幀 | 215.774 ms | 338.944 ms | 1.57x 較慢 |
| 10 幀 | 幀 p50 / p95 | 222.964 / 348.287 ms | 352.169 / 672.601 ms | 均較慢 |
| 10 幀 | **End-to-End** | **3300.505 ms** | **5453.298 ms** | **1.65x 較慢** |
| 100 幀 | 工作流耗時 | 26549.258 ms | 35437.063 ms | 1.33x 較慢 |
| 100 幀 | 平均每幀 | 265.493 ms | 354.371 ms | 1.33x 較慢 |
| 100 幀 | 幀 p50 / p95 | 263.269 / 437.902 ms | 399.469 / 542.633 ms | 均較慢 |
| 100 幀 | **End-to-End** | **27692.027 ms** | **37500.917 ms** | **1.35x 較慢** |

**工作負載對等性**：OCR 呼叫 4.68 次/幀（兩邊相同）、快取命中 18.64 vs 18.25 次/幀、
OCR 耗時 154.61 vs 257.88 ms/幀 — 差異來自 EP，不是輸入不同。

### 3.3 與 P1 大圖結果對照（不是矛盾，是工作負載不同）

| 工作負載 | 暖機後倍數（P1） | 初始化懲罰 | End-to-End 結論 |
|---|---:|---:|---|
| 全畫面 1920×1080 | DML **4.86x 快** | +921 ms | 每幀省約 970 ms → **約 2 幀就回本** |
| 全畫面 1280×720 | DML **3.55x 快** | +921 ms | 每幀省約 483 ms → 約 2 幀回本 |
| 600×400 ROI | DML **3.45x 快** | +921 ms | 每幀省約 242 ms → 約 4 幀回本 |
| 200×100 ROI | DML **2.23x 快** | +921 ms | 每幀省約 91 ms → 約 10 幀回本 |
| **真實 65 規則小 ROI 任務** | 無（暖機後仍較慢） | +921 ms | **永遠不回本**，DML 慢 1.33～2.70x |

→ 小 ROI（73×30 ～ 395×75 px）的 GPU transfer / kernel launch 固定成本大於推論收益；
Real fixture 的 4.68 次/幀小 ROI 呼叫把這個劣勢放大。

---

## 4. 最終結論（逐題回答）

### 4.1 原本 P1 的加速倍數是否只計算暖機後推論？
**是。** 2.23x / 3.45x / 3.55x / 4.86x 全部只來自 `bench_dml.py:260-274` 的暖機後
`stats(samples)`；首次推論（`:252-254`）、初始化（`:218-220`）與 warmup（`:244-247`）都分開記錄，
**從未計入倍數**。P1 報告本身已有此說明，本補充以程式碼位置再次確認。

### 4.2 原本 352 ms/frame 是否排除初始化？
**是。** `sim_task.py:84,133` 用 `frames_ms[1:]` 排除首幀（2685.5 ms，含 lazy init + warmup）。
352.2 ms 是排除後的第 2～40 幀平均，**完全不含 Engine 初始化**。
且模擬的 `make_main_loop()` 跳過正式 `__init__`，初始化是在首幀內部 lazy 觸發，不是計時前完成。

### 4.3 正式產品是否只初始化一次 Engine？
**是。** `core/05_main_loop.py:493` 在 `MainLoop.__init__` 呼叫 `init_engine()` 一次；
`core/02_ocr_engine.py:128-132` 有 `_engine is not None → return` 的 singleton guard。
例外只有兩條：連續 5 次失敗重啟（`02_ocr_engine.py:41-47`）與省電模式切換 reset
（`gui/06_gui_main.py:5931-5936`）。**每幀不會重建 Engine**。

### 4.4 短任務與長任務的實際加速幅度各是多少？
以**真實 65 規則工作流 End-to-End** 計（DML/CPU，<1 代表 DML 較快）：

| 任務長度 | CPU E2E | DML E2E | 實際幅度 |
|---:|---:|---:|---|
| 1 幀 | 1450.7 ms | 2895.1 ms | **DML 慢 2.00 倍**（0.50x） |
| 10 幀 | 3300.5 ms | 5453.3 ms | **DML 慢 1.65 倍**（0.61x） |
| 100 幀 | 27692.0 ms | 37500.9 ms | **DML 慢 1.35 倍**（0.74x） |

以**大畫面 OCR**（P1 原始工作負載）計，暖機後 DML 快 3.45～4.86 倍；
把初始化分攤後，1920×1080 約 2 幀回本、200×100 ROI 約 10 幀回本。
**結論：長度只改變「大圖」的攤銷，無法翻轉「小 ROI 真實任務」的劣勢。**

### 4.5 先前 2.14 倍整體加速估算是否合理，應如何修正？
**不合理，應作廢並依工作負載改寫。**
- `devtools/reports/` 中查無 2.14 的推導（已 grep `2.14` / `整體加速` / `overall`，無匹配）；
  若它來自把不同尺寸的暖機倍數取平均，是把「暖機後、大圖、單一尺寸」的結果
  不當推廣到「含初始化、真實規則、小 ROI」的整體工作流。
- 正確修正：
  1. **暖機後大畫面**仍可宣稱 3.55x（1280×720）/ 4.86x（1920×1080），但必須標註「僅推論」。
  2. **真實 65 規則工作流 End-to-End**：1 幀 0.50x、10 幀 0.61x、100 幀 0.74x（**皆為退化**）。
  3. 任何「整體加速」數字必須寫明：是否含 init/warmup、幀數、ROI 尺寸分布、是否同一 Engine。
  4. 因為正式產品只初始化一次，長時間掛機的大圖任務仍有價值；
     但**預設/常見的小 ROI 任務不適合直接改用 DML**。

> 這修正了 P1 報告第 9 節「值得進入下一階段有條件的整合評估」的語氣：
> 應改為「僅對大畫面/大 ROI 工作負載值得；對現行 65 規則小 ROI 任務會造成 1.35～2 倍退化，
> 不應全域啟用」。此結論以本補充的 End-to-End 實測為準。

---

## 5. 限制（不補造數據）

1. 工作流初值使用正式 `init_engine()`，**保留重複建構 bug（2 builds）**；若先修掉該 bug，
   CPU init 約減半、DML init 約減半，但短任務 DML 仍較慢（init 差距仍約 +460 ms）。
2. 只跑 100 幀；更長時間的 VRAM / driver 穩定性未測（P1 只跑 60 次）。
3. `PYTHONPATH` 注入是原型技巧，不是正式部署方式；正式整合仍須處理依賴共存。
4. 工作流幀耗不含 capture / GUI / 真輸入，與真機 A/B 不同；不能代替 `TECHNICAL.md:132` 的真機量測。
5. 沒有無 GPU 機器可測 fallback；本補充不宣稱 fallback 已驗證。

---

## 6. 新增檔案與重現命令

```
devtools/prototype/dml_gpu/workflow_end_to_end.py   # 新增工作流程量測（未修改既有 prototype core）
devtools/prototype/dml_gpu/summarize_workflow.py    # 新增比值摘要
devtools/prototype/dml_gpu/results/workflow_cpu.json
devtools/prototype/dml_gpu/results/workflow_dml.json
devtools/reports/performance-timing-boundaries-supplement-2026-12-09.md  # 本報告
```

命令見第 3.1 節；摘要：`uv run python devtools/prototype/dml_gpu/summarize_workflow.py`。
`uv run ruff check` / `ruff format --check` 已對新增腳本通過。
正式產品程式碼、依賴設定與 lockfile **git diff 為空**，本階段未 commit / push。

**最後更新**：2026-12-09。
