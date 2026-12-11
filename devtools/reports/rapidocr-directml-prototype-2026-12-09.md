# RapidOCR DirectML GPU 加速隔離 Prototype 報告（2026-12-09）

> **本報告為 P1 隔離原型驗證**。未修改正式產品程式碼、未修改 `pyproject.toml` / lockfile /
> 正式安裝流程、未修改 MainLoop / Rule Engine / Scheduler、未 commit / push。
> 所有 Prototype 檔案都在 `devtools/prototype/dml_gpu/`，兩個 venv 建在系統 temp 目錄（專案外）。
> **GPU 加速成立的依據是「Session Provider 清單 + nvidia-smi 用量/記憶體 + CPU 下降」三項同時成立**；
> 單純「建立成功 DML Provider」不被當作 GPU 執行證據。

---

## 1. 完整環境與套件版本

| 項目 | CPU 基準 venv | DirectML venv |
|---|---|---|
| 位置（專案外） | `C:\Users\user\AppData\Local\Temp\opencode\otc-dml-prototype\venv-cpu` | `...\otc-dml-prototype\venv-dml` |
| Python | 3.13.14 (MSC v.1944 64-bit) | 3.13.14 |
| OS | Windows 11 (10.0.22631) | 同左 |
| rapidocr-onnxruntime | 1.4.4 | 1.4.4 |
| onnxruntime（module / metadata） | 1.24.4 / 1.24.4 | 1.24.4 / 無（`onnxruntime-directml` 提供 module） |
| onnxruntime-directml | 無 | **1.24.4** |
| opencv-python | 5.0.0.93 | 5.0.0.93 |
| numpy | 2.5.2 | 2.5.2 |
| psutil | 7.2.2 | 7.2.2 |
| `get_available_providers()` | `['AzureExecutionProvider','CPUExecutionProvider']` | **`['DmlExecutionProvider','CPUExecutionProvider']`** |
| `ort.get_device()` | `CPU` | `CPU-DML` |
| venv 安裝體積 | 256.9 MB / 3740 檔 | 288.8 MB / 3737 檔（**+31.9 MB**） |

**共同輸入（兩邊逐位元相同）**
- 圖片：`tests/data/test.png`（1920×1080）
- 模型：`custom_models/chinese_cht_rec_mobile.onnx`，SHA-256 `abb46427eb910c5e970ead9267f5466cae34b9fab8b197daa3b8d8c5a90683dc`
- dictionary：`custom_models/chinese_cht_dict.txt`
- 參數：`det_limit_type="max"`、`det_limit_side_len=480`、`use_cls=False`、
  `rec_img_shape=[3,48,320]`、`rec_batch_num=1`、`min_confidence=0.25`、
  以及與正式產品相同的 `resize_norm_img` 寬度 320 cap patch（`core/02_ocr_engine.py:203-214`）
- GPU：NVIDIA GeForce RTX 3060 12 GB，driver **621.40**

**版本配對的事實**（PyPI 查詢，非猜測）
- `onnxruntime-directml` 最新可用版本為 **1.24.4**，有 `cp313-cp313-win_amd64` wheel（23.9 MB）。
- `onnxruntime` 1.24.4 也有 `cp313-cp313-win_amd64` wheel（12.0 MB）。
- 正式環境用 **onnxruntime 1.29.0**，但 PyPI 上沒有 1.29.x 的 DirectML wheel；
  因此 CPU 基準刻意降到 1.24.4，讓 A/B **只有 EP 不同**。
- 兩者都需要 uninstall `onnxruntime` 再裝 `onnxruntime-directml`（同 module path，不能共存）；
  本 Prototype 以 `--no-deps` 安裝 DirectML，避免 resolver 再把 CPU ORT 裝回來。

---

## 2. RapidOCR 1.4.4 API 與 DirectML 啟用證據

**讀的是實際安裝的原始碼，不是最新版 API 假設：**

| 檔案:行 | 行為 |
|---|---|
| `rapidocr_onnxruntime/main.py:34-58` | `RapidOCR(config_path=None, **kwargs)` → `UpdateParameters` 改 config → 建立 `TextDetector` / `TextClassifier` / `TextRecognizer` |
| `utils/parse_parameters.py:103-119` | kwargs 以前綴分流：`det_*` → Det、`rec_*` → Rec、`cls_*` → Cls；**無前綴的 `use_dml` 不會傳到 Det/Rec** |
| `parse_parameters.py:129,135,141` | `det_use_dml` / `cls_use_dml` / `rec_use_dml` 是白名單，會被去掉前綴變成 `use_dml` |
| `config.yaml:21,42,56` | Det / Cls / Rec 的 `use_dml` 預設都是 `false` |
| `utils/infer_engine.py:36-47` | `OrtInferSession.__init__` 讀 `use_dml` → `_get_ep_list()` → `InferenceSession(model_path, sess_options, providers=EP_list)` |
| `infer_engine.py:68-93` | 先放 CPU EP；若 `_check_dml()` 為真，把 DML EP **insert(0)** 變成首選 |
| `infer_engine.py:131-173` | `_check_dml()` 要求 `cfg_use_dml` 為真、Windows 且版本 ≥10、`DmlExecutionProvider` 在 available providers 中 |
| `infer_engine.py:175-191` | `_verify_providers()` 只檢查首個 provider 並警告（**不保證每層都在 GPU**） |

**正式元件的問題（第一階段已確認）**：`core/02_ocr_engine.py:153` 傳的是 `provider=[...]`（無前綴，
落進 Global dict 後沒被任何 module 使用）+ 沒有任何 `*_use_dml`，所以 DML 從未被啟用。

**本 Prototype 的正確啟用方式**：

```python
kwargs = dict(det_limit_type="max", det_limit_side_len=480, use_cls=False,
              rec_model_path=..., rec_keys_path=..., rec_img_shape=[3,48,320],
              rec_batch_num=1,
              det_use_dml=True, rec_use_dml=True)   # 關鍵：前綴式 kwargs
engine = RapidOCR(**kwargs)
```

實測 log：
```
OrtInferSession - INFO: Windows 10 or above detected, try to use DirectML as primary provider
OrtInferSession - INFO: Windows 10 or above detected, try to use DirectML as primary provider
Session providers: det = ['DmlExecutionProvider','CPUExecutionProvider']
                   rec = ['DmlExecutionProvider','CPUExecutionProvider']
use_dml_flag: det=true, rec=true
```

`arena_extend_strategy` 選項被 ORT 丟棄（`get_provider_options()` 回空 dict），不影響辨識結果。

---

## 3. 真正使用 GPU 的證據

不是只看 Provider 建立成功，而是三項同時成立：

| 證據 | CPU | DML |
|---|---|---|
| Session 首個 provider | `CPUExecutionProvider` | **`DmlExecutionProvider`** |
| 进程 CPU 使用率（600×400 長跑） | **290.7%**（約 3 核） | **30.7%**（下降約 90%） |
| nvidia-smi GPU 使用率（600×400 長跑） | 3.8%（背景值） | **22.5% 平均 / 38% 最大** |
| nvidia-smi GPU 記憶體（1920×1080） | 1040–1062 MiB | **1708 MiB（較背景 +約 650–670 MiB）** |
| `ort.get_device()` | `CPU` | `CPU-DML` |

→ CPU 工作量暴跌、GPU 利用率與記憶體同時上升，且在同一張 GPU、同一模型、同一圖片下發生，
足以判定推論確實走到 GPU。

**無法取得的證據（誠實揭露）**：ORT 1.24.4 的 profiling 只輸出 `Session` 事件
（`model_loading_uri`、`session_initialization`），沒有 per-node `provider` 欄位，
所以**無法逐節點證明沒有任何算子被 CPU fallback**。
間接證據是：若有大量 fallback，CPU% 不可能從 ~300% 掉到 ~30%。
另可由 `provider_evidence.py` 重現此限制。

---

## 4. CPU / DirectML 各尺寸效能對照（實測）

### 4.1 初始化與首次推論

| 指標 | CPU (ORT 1.24.4) | DML (ORT 1.24.4) | 備註 |
|---|---:|---:|---|
| `RapidOCR(**kwargs)` 初始化 | 446.5 ms | **1236.5 ms** | DML 慢 2.77x（session 建立較慢） |
| 產品式 warmup（96×256 白底圖） | 75.8 ms | **599.4 ms** | DML 慢 7.9x（首次 GPU kernel/shader 成本） |
| 首次 200×100 推論 | 150.5 ms | 188.3 ms | DML 較慢 |
| 首次 600×400 推論 | 290.3 ms | **739.0 ms** | DML 首次明顯較慢 |
| 首次 1280×720 推論 | 913.7 ms | **184.2 ms** | DML 快 5.0x |
| 首次 1920×1080 推論 | 1780.7 ms | **626.6 ms** | DML 快 2.8x |

→ **冷啟動 DML 明顯吃虧**：init + warmup 合計約 1836 ms vs CPU 522 ms。
正式產品若整合，需保留開機背景初始化，否则使用者會感覺啟動變慢。

### 4.2 暖機後多次推論（主要吞吐指標）

| 尺寸 | CPU p50 | DML p50 | **加速** | CPU p95 | DML p95 | CPU CPU% | DML CPU% | DML GPU% |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ROI 200×100 | 165.406 ms | 74.152 ms | **2.23x** | 212.345 | 81.070 | 329.9 | 39.4 | 17.0 |
| ROI 600×400 | 340.501 ms | 98.654 ms | **3.45x** | 449.563 | 132.469 | 309.0 | 35.2 | 18.0 |
| 全畫面 1280×720 | 672.514 ms | 189.640 ms | **3.55x** | 682.521 | 204.225 | 315.9 | 46.4 | 13.8 |
| 全畫面 1920×1080 | 1221.225 ms | 251.272 ms | **4.86x** | 1636.779 | 264.325 | 283.2 | 51.1 | 39.0 |

- 全畫面 1920×1080：**4.86 倍**，已超過本任務「200% 提升 = 3 倍」的門檻。
- 小 ROI 仍有 2.23 倍，但 GPU 固定成本（transfer / kernel launch）佔比較高。
- p95 也同步下降（1920×1080：1636.8 → 264.3 ms），不是只改善平均值。

> 與第一階段正式環境 CPU 數據（ORT 1.29.0，1920×1080 avg 1231.9 ms）相比，
> 本 Prototype CPU 1.24.4 為 p50 1221.2 ms，量級一致；但版本不同，不能直接當成同一筆數據。

---

## 5. OCR 品質差異

工具：`devtools/prototype/dml_gpu/compare_quality.py`，输出 `results/quality_compare.json`。
比對方式：先以「文字完全相同」貪心配對，再比較 bounding box 與 confidence。

| 尺寸 | CPU 框數 | DML 框數 | 同文字配對 | box 最大差異 | confidence 最大差異 | DML 遺漏 | DML 新增 |
|---|---:|---:|---:|---:|---:|---|---|
| ROI 200×100 | 5 | 5 | 5/5 | **0.0 px** | 1.4e-5 | 無 | 無 |
| ROI 600×400 | 6 | 6 | 6/6 | **0.0 px** | 4e-6 | 無 | 無 |
| 全畫面 1280×720 | 11 | 11 | 11/11 | **0.0 px** | 3e-6 | 無 | 無 |
| 全畫面 1920×1080 | 12 | 12 | 12/12 | **0.0 px** | 4e-6 | 無 | 無 |

**文字內容、座標、bounding box 完全一致**；confidence 差異在 1.4e-5 以內（浮點運算順序差異），
低於任何實務閾值影響。沒有遺漏或新增辨識結果。
（附註：`exact_identical_records` 較低是因為它要求 confidence 六位小數也完全相等，
不代表文字或框有差異。）

---

## 6. 長時間連續推論穩定性

600×400 ROI，連續 60 次，與 A/B 同一進程：

| 指標 | CPU | DML |
|---|---:|---:|
| 例外 / 失敗次數 | 0 | 0 |
| 空結果（無文字） | 0 | 0 |
| p50 | 388.713 ms | **92.307 ms** |
| p95 | 509.672 ms | **111.915 ms** |
| p99 | 583.281 ms | **150.080 ms** |
| max | 653.029 ms | 160.612 ms |
| RSS 起始 → 結束 | 127.7 → 128.0 MiB（**+0.4**） | 474.0 → 468.4 MiB（**−5.6**） |
| 平均 CPU% | 290.7 | 30.7 |
| GPU% / 記憶體 | 3.8% / 1040–1062 MiB | 22.5% / 1703–1708 MiB |

→ 兩邊都**沒有記憶體持續增長、崩潰、逾時或推論失敗**。
DML 的 RSS 基線較高（474 MB vs 128 MB）是 DirectML runtime 的常駐配置，
但 60 次後沒有上升；GPU 記憶體也維持在 1703–1708 MiB，沒有累積。

---

## 7. 安裝體積與維護成本估算

| 項目 | 實測 / 估算 | 說明 |
|---|---|---|
| wheel（壓縮） | onnxruntime 1.24.4 = **12.0 MB**；onnxruntime-directml 1.24.4 = **23.9 MB** | +11.9 MB |
| 隔離 venv 安裝後 | 256.9 MB → 288.8 MB | **+31.9 MB**（實測） |
| 正式 onedir 安裝包 | 現行約 458.5 MB（`docs/dev/CHANGELOG.md:320`） | 若替換 ORT，**粗估 +30～60 MB**；未實際打包，屬估算 |
| 模型 / dictionary | 完全不變 | 同一份 15.72 MB rec 模型，hash 相同 |
| 版本配對 | DML 最高 1.24.4，正式 CPU 是 1.29.0 | 除非等新 DML wheel，否則需**降級 ORT**，是主要维护風險 |
| 共存方式 | 不能與 `onnxruntime` 同裝（同 module path） | 正式整合必須二選一或做程序隔離；Prototype 採 uninstall + `--no-deps` |
| 驅動需求 | Windows 10 1709+ / Windows 11、D3D12 可用 GPU、WDDM 驅動 | 本機 RTX 3060 driver 621.40 通過 |
| 無 GPU 使用者 | DML venv 仍列出 `CPUExecutionProvider` | **但沒有無 GPU 機器可測**，需產品端 try/except 回退；本 Prototype 未實作 |
| 長期風險 | DML wheel 落後 CPU ORT 數個版本（1.24.4 vs PyPI 最新 CPU 1.32.0） | 新 ONNX 算子 / ORT API 可能先出現在 CPU 版；PyInstaller 打包 DML DLL 也未驗證 |
| WinML | 未評估 | 可列為未來替代路線（Windows 內建、driver 支援廣），但本階段沒有任何數據 |

---

## 8. 無法驗證的項目與阻礙

1. **逐節點 provider 指派**：ORT 1.24.4 profiling 只產生 Session 事件，沒有 per-node `provider`；
   因此「沒有任何算子 CPU fallback」是推論（由 CPU% 暴跌推得），不是直接量測。
2. **無 GPU / 不相容 GPU 的回退**：環境只有 RTX 3060，沒有第二台機器；
   產品端 fallback 架構刻意未在本 Prototype 實作。
3. **正式安裝包體積**：未執行 PyInstaller / Velopack 打包（超出本階段授權），只有 venv 與 wheel 估算。
4. **真實 GUI / 遊戲整合**：未動 MainLoop / Rule Engine / Scheduler；
   本報告數字是純 OCR 原型，不能替代真機 A/B（`docs/dev/TECHNICAL.md:132`）。
5. **ORT 版本等價**：CPU 基準用 1.24.4 是為了配對；正式 1.29.0 的 CPU 數字只做量級對照。
6. **多 GPU / DML device_id**：RapidOCR 的 `_get_ep_list()` 沒有 DML device 選項，只會用預設 device 0。
7. **長時間 >60 次 / 數小時**：只跑 60 次；更長期的 driver / VRAM 穩定性未測。

---

## 9. 明確建議：是否值得進入正式產品整合

**建議：值得進入下一階段（有條件的產品整合評估），但不可直接上線。**

理由：
- **有效能證據**：1920×1080 全畫面 **4.86x**、1280×720 **3.55x**、600×400 ROI **3.45x**，
  已跨過 3 倍門檻；且 p95 同步下降。
- **有 GPU 執行證據**：Session provider 首選 DML、CPU% 從 ~300% 降到 ~30%、
  GPU 利用率 14–39%、GPU 記憶體增加約 100–670 MiB（依尺寸）。
- **品質沒有退讓**：文字 / box / 座標全同，confidence 差異 ≤1.4e-5。
- **穩定性初步通過**：60 次無例外、無記憶體累積。

**但整合前必須先完成的項目（下一階段，非本 Prototype）**：
1. **GPU 初始化失敗自動回退 CPU**：try/except 包住 `RapidOCR(**kwargs)`，
   失敗時以 `det_use_dml=False, rec_use_dml=False` 重建；並在無 GPU 機器實測。
2. **冷啟動補償**：DML init + warmup 約 1.84s（CPU 0.52s），需維持/defer 背景初始化，
   避免首幀卡頓；可考慮 warmup 提前在背景完成。
3. **版本策略**：確認是否接受 ORT 從 1.29.0 降到 1.24.4；若不接受，等待 DML 1.29+ wheel
   或改用 CUDA EP / WinML 路線。
4. **PyInstaller / Velopack 實測**：確認 DML DLL 能被正確打包與啟動，量測真實安裝包增量。
5. **真機 GUI A/B**：依 `TECHNICAL.md:132`，真 app + F8，兩版交替 ≥90 秒，
   比較 `[perf]` 幀耗與執行緒 CPU；不得以本報告的無 GUI 數字代替。
6. **保留既有最佳化**：不要因 GPU 化而移除 ROI 合併 / 快取 / 5 候選尺度 / 平行預算。

**不建議做的事**：直接把 `det_use_dml=True` 寫死進正式 `init_engine()`、
或移除 CPU provider fallback、或把本 Prototype 數字當成「產品已達 4.86 倍」。

---

## 附錄 A：Prototype 檔案與重現命令

```
devtools/prototype/dml_gpu/
  bench_dml.py              # A/B benchmark（兩邊同一份）
  compare_quality.py        # OCR 結果比對
  summarize_ab.py           # 對照表
  provider_evidence.py      # ORT profiling 限制與 provider 證據
  models/                   # 從 custom_models/ 複製，兩邊共用同一份
  results/cpu.json / dml.json / quality_compare.json / provider_evidence.json
  results/*_profile_*.json  # ORT profiling 原始檔
```

```powershell
# 建立（本階段已執行）
uv venv --python 3.13 "$env:TEMP\opencode\otc-dml-prototype\venv-cpu"
uv pip install --python "...\venv-cpu\Scripts\python.exe" rapidocr-onnxruntime==1.4.4 onnxruntime==1.24.4 opencv-python==5.0.0.93 numpy==2.5.2 psutil
uv venv --python 3.13 "$env:TEMP\opencode\otc-dml-prototype\venv-dml"
uv pip install --python "...\venv-dml\Scripts\python.exe" rapidocr-onnxruntime==1.4.4 onnxruntime==1.24.4 opencv-python==5.0.0.93 numpy==2.5.2 psutil
uv pip uninstall --python "...\venv-dml\Scripts\python.exe" onnxruntime
uv pip install --python "...\venv-dml\Scripts\python.exe" --no-deps onnxruntime-directml==1.24.4

# 量測（需順序執行，避免 CPU/GPU 競爭）
& "...\venv-cpu\Scripts\python.exe" devtools\prototype\dml_gpu\bench_dml.py --label cpu  --out results\cpu.json
& "...\venv-dml\Scripts\python.exe" devtools\prototype\dml_gpu\bench_dml.py --label dml  --out results\dml.json
uv run python devtools\prototype\dml_gpu\compare_quality.py
uv run python devtools\prototype\dml_gpu\summarize_ab.py
& "...\venv-dml\Scripts\python.exe" devtools\prototype\dml_gpu\provider_evidence.py --out results\provider_evidence.json
```

**最後更新**：2026-12-09。本報告為新檔，未覆蓋其他報告；
正式產品程式碼、依賴設定與 lockfile 均未變動。
