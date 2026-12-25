import base64
import json
import sys
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from _loader import load_sibling

_serial = load_sibling("rule_serialization", "core/rule_serialization.py")
load_rules = _serial.load_rules
save_rules = _serial.save_rules

_models = load_sibling("rule_models", "core/rule_models.py")
ImportPreview = _models.ImportPreview
Rule = _models.Rule
_VALID_GROUP_MODES = _models._VALID_GROUP_MODES
_VALID_GROUP_ORDERS = _models._VALID_GROUP_ORDERS

_migration = load_sibling("rule_migration", "core/rule_migration.py")
_STEP_DEFAULTS = _migration._STEP_DEFAULTS

_config = load_sibling("run_config", "core/run_config.py")
_VALID_INTERACTION_MODES = _config._VALID_INTERACTION_MODES

_utils = load_sibling("file_utils", "core/file_utils.py")
_replace_file = _utils._replace_file

_FORMAT_VERSION = 1
_MAX_IMPORT_SIZE = 10 * 1024 * 1024


def _tasks_base() -> Path:
    from core._paths import get_data_path

    return Path(get_data_path("_")).parent


def get_tasks_dir() -> Path:
    tasks_dir = _tasks_base() / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    return tasks_dir


def list_tasks() -> list[str]:
    names = []
    for f in sorted(get_tasks_dir().glob("*.json")):
        if f.stem:
            names.append(f.stem)
    return names


def load_task(name: str) -> list[Rule]:
    return load_rules(str(get_tasks_dir() / f"{name}.json"))


def save_task(name: str, rules: list[Rule]) -> bool:
    return save_rules(rules, str(get_tasks_dir() / f"{name}.json"))


def delete_task(name: str) -> bool:
    try:
        (get_tasks_dir() / f"{name}.json").unlink(missing_ok=True)
        return True
    except OSError:
        return False


def rename_task(old_name: str, new_name: str) -> bool:
    old_p = get_tasks_dir() / f"{old_name}.json"
    new_p = get_tasks_dir() / f"{new_name}.json"
    if new_p.exists():
        return False
    try:
        old_p.rename(new_p)
        return True
    except OSError:
        return False


def _export_meta() -> dict:
    try:
        from _version import __version__
    except ImportError:
        __version__ = "0.0.0"
    return {
        "format_version": _FORMAT_VERSION,
        "app_version": __version__,
        "exported_at": datetime.now(timezone.utc).isoformat(),
    }


def _validate_rule_structure(raw: dict, warnings: list[str]) -> bool:
    if not isinstance(raw.get("id"), str) or not raw["id"]:
        warnings.append("規則缺少 id，已略過")
        return False
    if not isinstance(raw.get("name"), str) or not raw["name"]:
        warnings.append(f"規則 {raw.get('id', '?')} 缺少 name，已略過")
        return False
    steps = raw.get("steps")
    if not isinstance(steps, list) or len(steps) == 0:
        warnings.append(f"規則「{raw.get('name', '?')}」缺少 steps，已略過")
        return False
    # ponytail: 白名單唯一來源（新增 step type 只需改 _STEP_DEFAULTS，此處自動跟隨）
    valid_types = set(_STEP_DEFAULTS)
    for i, s in enumerate(steps):
        if not isinstance(s, dict):
            warnings.append(f"規則「{raw['name']}」步驟 {i} 格式錯誤，已略過")
            return False
        if s.get("type") not in valid_types:
            warnings.append(f"規則「{raw['name']}」步驟 {i} 未知類型「{s.get('type')}」，已略過")
            return False
        p = s.get("params")
        if p is not None and not isinstance(p, dict):
            warnings.append(f"規則「{raw['name']}」步驟 {i} params 格式錯誤，已略過")
            return False
        # 以下為 warn-only：只告警、不略過（存檔/啟動已有 detect/notify 等檢查，此處僅補其未覆蓋者）
        stype = s.get("type")
        pp = p if isinstance(p, dict) else {}
        if stype == "key" and not str(pp.get("key", "")).strip():
            warnings.append(f"規則「{raw['name']}」步驟 {i} 按鍵為空，執行時無動作")
        if stype == "jump" and not str(pp.get("rule_id", "")).strip():
            warnings.append(f"規則「{raw['name']}」步驟 {i} 跳轉目標為空，執行時原地停止")
        on_fail = pp.get("on_fail")
        if isinstance(on_fail, dict):
            action = str(on_fail.get("action", ""))
            if action not in ("stop", "advance", "notify", "key", "skip", "jump"):
                # 查 raw 才有意義：_normalize_on_fail 會把未知 action 靜默壓成 stop（normalize 發生在日後 load）
                warnings.append(
                    f"規則「{raw['name']}」步驟 {i} 未知失敗動作「{action}」，將被視為 stop"
                )
            elif action == "key" and not str(on_fail.get("key", "")).strip():
                warnings.append(f"規則「{raw['name']}」步驟 {i} 失敗按鍵為空，執行時無動作")
            elif action == "notify" and not isinstance(
                on_fail.get("stop_groups", []), (list, tuple)
            ):
                warnings.append(f"規則「{raw['name']}」步驟 {i} 停止群組格式錯誤，將被忽略")
        # 驗證在載入時會被靜默移除的情況，此處先行警告（含規則名）
        vfy = pp.get("verify")
        if vfy is not None:
            if stype not in ("click", "key", "type_text", "drag", "scroll"):
                if stype == "match_image":
                    warnings.append(
                        f"規則「{raw['name']}」步驟 {i} 圖片比對不支援動作後驗證，驗證將被移除"
                    )
                else:
                    warnings.append(
                        f"規則「{raw['name']}」步驟 {i} 步驟類型「{stype}」不支援動作後驗證，驗證將被移除"
                    )
            elif not isinstance(vfy, dict):
                warnings.append(f"規則「{raw['name']}」步驟 {i} 驗證格式錯誤，將被移除")
            else:
                _v_on_fail = vfy.get("on_fail", None)
                if _v_on_fail == "stop" or (
                    isinstance(_v_on_fail, dict) and str(_v_on_fail.get("action", "")) == "stop"
                ):
                    warnings.append(
                        f"規則「{raw['name']}」步驟 {i} 驗證 on_fail=stop 不支援，驗證將被移除（動作照常執行但失去保護）"
                    )
                elif _migration._normalize_verify(vfy, rule_name=str(raw.get("name", ""))) is None:
                    warnings.append(
                        f"規則「{raw['name']}」步驟 {i} 驗證內容無效（缺少文字/圖片或失敗動作不支援），將被移除"
                    )
    return True


def _warn_missing_refs(rule: dict, valid_ids: set[str], warnings: list[str]) -> None:
    name = str(rule.get("name", "?"))
    for i, step in enumerate(rule.get("steps", [])):
        if not isinstance(step, dict):
            continue
        params = step.get("params")
        if not isinstance(params, dict):
            continue
        refs = []
        if step.get("type") == "jump":
            refs.append(("跳轉", params.get("rule_id", "")))
        on_fail = params.get("on_fail")
        if isinstance(on_fail, dict) and str(on_fail.get("action", "")) == "jump":
            refs.append(("失敗動作跳轉", on_fail.get("rule_id", "")))
        verify = params.get("verify")
        if isinstance(verify, dict):
            verify_on_fail = verify.get("on_fail")
            if isinstance(verify_on_fail, dict) and str(verify_on_fail.get("action", "")) == "jump":
                refs.append(("驗證失敗跳轉", verify_on_fail.get("rule_id", "")))
        for label, rid in refs:
            if isinstance(rid, str) and rid and rid not in valid_ids:
                warnings.append(f"規則「{name}」步驟 {i} {label}目標不存在，執行時會停止")


def export_task(name: str, dest_path: str) -> bool:
    src = get_tasks_dir() / f"{name}.json"
    if not src.exists():
        return False
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return False
    if not isinstance(data, dict):
        return False
    existing_meta = data.get("_meta")
    data["_meta"] = (
        {**existing_meta, **_export_meta()} if isinstance(existing_meta, dict) else _export_meta()
    )
    tmp_path = None
    try:
        dest = Path(dest_path)
        with tempfile.NamedTemporaryFile(
            "w", dir=dest.parent, suffix=".tmp", delete=False, encoding="utf-8"
        ) as f:
            tmp_path = Path(f.name)
            json.dump(data, f, indent=2, ensure_ascii=False)
        _replace_file(str(tmp_path), str(dest))
        return True
    except OSError:
        return False
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def preview_import_task(src_path: str) -> Optional[ImportPreview]:
    src = Path(src_path)
    if not src.exists():
        return None
    try:
        if src.stat().st_size > _MAX_IMPORT_SIZE:
            return None
    except OSError:
        return None
    try:
        data = json.loads(src.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeError):
        return None
    if not isinstance(data, dict) or "rules" not in data:
        return None
    if not isinstance(data["rules"], list):
        return None

    meta = data.get("_meta", {})
    if not isinstance(meta, dict):
        meta = {}

    warnings: list[str] = []
    valid_rules = []
    for raw in data["rules"]:
        if not isinstance(raw, dict):
            warnings.append("規則格式錯誤，已略過")
            continue
        if _validate_rule_structure(raw, warnings):
            valid_rules.append(raw)

    rule_names = [r.get("name", "?") for r in valid_rules]
    dropped = len(data["rules"]) - len(valid_rules)
    if dropped:
        warnings.append(
            f"共 {len(data['rules'])} 條規則，{len(valid_rules)} 條格式正確，{dropped} 條已略過"
        )

    seen_ids: set[str] = set()
    duplicate_ids: set[str] = set()
    for rid in (r["id"] for r in valid_rules):
        if rid in seen_ids:
            duplicate_ids.add(rid)
        seen_ids.add(rid)
    if duplicate_ids:
        warnings.append(
            f"規則 ID 重複：{', '.join(sorted(duplicate_ids))}；引用可能不明確，建議勾選重新產生 ID"
        )

    valid_ids = seen_ids
    for raw in valid_rules:
        _warn_missing_refs(raw, valid_ids, warnings)

    raw_groups = data.get("groups", [])
    if not isinstance(raw_groups, list):
        warnings.append("groups 格式錯誤，已忽略")
        raw_groups = []
    valid_groups = []
    for g in raw_groups:
        if not isinstance(g, dict):
            warnings.append("群組格式錯誤，已略過")
            continue
        gid = g.get("id", "")
        gname = g.get("name", "")
        if not isinstance(gid, str) or not gid:
            warnings.append("群組缺少 id，已略過")
            continue
        if not isinstance(gname, str) or not gname:
            warnings.append(f"群組 {gid} 缺少 name，已略過")
            continue
        mode = g.get("mode", "once")
        if not isinstance(mode, str) or mode not in _VALID_GROUP_MODES:
            warnings.append(f"群組「{gname}」未知模式「{mode}」，載入時視為 once")
        order = g.get("order", "sequential")
        if not isinstance(order, str) or order not in _VALID_GROUP_ORDERS:
            warnings.append(f"群組「{gname}」未知順序「{order}」，載入時視為 sequential")
        for key, default in (("repeat_times", 1), ("between_rounds_sec", 0)):
            try:
                int(g.get(key, default))
            except (TypeError, ValueError):
                warnings.append(f"群組「{gname}」{key} 格式錯誤，載入時使用預設 {default}")
        raw_ids = g.get("rule_ids", [])
        if not isinstance(raw_ids, list):
            warnings.append(f"群組「{gname}」rule_ids 格式錯誤，已視為空")
            raw_ids = []
        filtered = [rid for rid in raw_ids if isinstance(rid, str) and rid in valid_ids]
        if len(filtered) < len(raw_ids):
            warnings.append(f"群組「{gname}」部分 rule_ids 指向無效規則，已自動過濾")
        # ponytail: 拷貝後再寫 rule_ids，不改寫讀入的原始 dict（連調 preview 互不污染）
        valid_groups.append({**g, "rule_ids": filtered})

    raw_data: dict = {"rules": valid_rules}
    if "groups" in data:
        raw_data["groups"] = valid_groups
    elif data.get("run_mode") is not None:
        warnings.append("舊格式任務（沒有 groups）：run_mode 不會保留，匯入後使用預設 once 群組")
    if isinstance(data.get("window_title"), str) and data["window_title"]:
        raw_data["window_title"] = data["window_title"]
    interaction_mode = data.get("interaction_mode")
    if interaction_mode in _VALID_INTERACTION_MODES:
        raw_data["interaction_mode"] = interaction_mode
    elif interaction_mode is not None:
        warnings.append(f"互動模式「{interaction_mode}」無效，已忽略")
    cs = data.get("capture_size")
    if isinstance(cs, list) and len(cs) == 2:
        try:
            cw, ch = int(cs[0]), int(cs[1])
        except (TypeError, ValueError):
            warnings.append("capture_size 格式錯誤，已忽略")
        else:
            if cw > 0 and ch > 0:
                raw_data["capture_size"] = [cw, ch]
            else:
                warnings.append("capture_size 必須為正整數，已忽略")
    elif cs is not None:
        warnings.append("capture_size 格式錯誤，已忽略")
    if meta:
        raw_data["_meta"] = meta

    format_version = meta.get("format_version")
    if format_version is not None:
        try:
            format_version_int = int(format_version)
        except (TypeError, ValueError):
            warnings.append("_meta.format_version 格式錯誤")
        else:
            if format_version_int > _FORMAT_VERSION:
                warnings.append(
                    f"任務格式版本 {format_version_int} 比目前支援的 {_FORMAT_VERSION} 新，部分欄位可能無法解讀"
                )

    return ImportPreview(
        meta=meta,
        rule_names=rule_names,
        rule_count=len(valid_rules),
        warnings=warnings,
        raw_data=raw_data,
    )


def capture_aspect_mismatch(capture_size, current_size) -> bool:
    """來源 capture_size 與目前視窗尺寸長寬比是否不同（>1% 視為不同）。

    尺寸缺失/無效時回 False（不警告——不知道就不要亂警告）。
    純函式，供匯入對話框在顯示警告時呼叫。
    """
    try:
        cw, ch = float(capture_size[0]), float(capture_size[1])
        w, h = float(current_size[0]), float(current_size[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return False
    if min(cw, ch, w, h) <= 0:
        return False
    src_ratio = cw / ch
    cur_ratio = w / h
    return abs(src_ratio - cur_ratio) / max(src_ratio, cur_ratio) > 0.01


def import_task(src_path: str, regenerate_uuids: bool = False) -> Optional[str]:
    preview = preview_import_task(src_path)
    if preview is None or preview.rule_count == 0:
        return None
    import copy as _copy

    # ponytail: 深拷貝後再改寫，避免污染呼叫端可能持有的 preview.raw_data
    data = _copy.deepcopy(preview.raw_data)
    if regenerate_uuids:
        id_map: dict[str, str] = {}
        for r in data["rules"]:
            old_id = r["id"]
            new_id = uuid.uuid4().hex[:12]
            id_map.setdefault(old_id, new_id)
            r["id"] = new_id

        def _remap_on_fail(of: dict) -> None:
            rid = of.get("rule_id", "") or of.get("jump_rule_id", "")
            if rid in id_map:
                of["rule_id"] = id_map[rid]
            of.pop("jump_rule_id", None)

        for r in data["rules"]:
            for s in r.get("steps", []):
                p = s.get("params")
                if not isinstance(p, dict):
                    continue
                if s.get("type") == "jump":
                    rid = p.get("rule_id", "")
                    if rid in id_map:
                        p["rule_id"] = id_map[rid]
                # 任何步驟的 on_fail／verify.on_fail 都可能含跨規則跳轉，統一 remap。
                if isinstance(p.get("on_fail"), dict):
                    _remap_on_fail(p["on_fail"])
                vfy = p.get("verify")
                if isinstance(vfy, dict) and isinstance(vfy.get("on_fail"), dict):
                    _remap_on_fail(vfy["on_fail"])
                # notify 停止群組是群組 id，不隨規則改；此處僅 remap 誤寫成規則 id 的舊資料
                # （正常 stop_groups 本來就是群組 id，不在 id_map 內，原樣保留）
        for g in data.get("groups", []):
            if isinstance(g, dict):
                g["rule_ids"] = [id_map.get(rid, rid) for rid in g.get("rule_ids", [])]

    src_name = Path(src_path).stem
    dest = get_tasks_dir() / f"{src_name}.json"
    suffix = 1
    while dest.exists():
        dest = get_tasks_dir() / f"{src_name}_{suffix}.json"
        suffix += 1
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", dir=dest.parent, suffix=".tmp", delete=False, encoding="utf-8"
        ) as f:
            # Record the path before writing, including partial-write failures.
            tmp_path = Path(f.name)
            json.dump(data, f, indent=2, ensure_ascii=False)
        _replace_file(str(tmp_path), str(dest))
        return dest.stem
    except OSError:
        return None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


def collect_templates(
    live_rules: Optional[list] = None,
    live_task_name: str = "",
    exclude: Optional[tuple] = None,
) -> list[dict]:
    """收集所有任務裡 match_image 步驟的內嵌圖片（供「選擇現有圖片」挑選）。

    回傳 [{"task", "rule_id", "rule_name", "step_idx", "b64", "capture_size"}]，
    任務名排序、檔內規則順序；b64 僅做 base64 結構驗證，能否解碼成影像由呼叫端判斷。
    capture_size 是該模板來源解析度，沿用時必須一起帶走，否則會用錯縮放比例。

    live_rules + live_task_name：以記憶體中的規則取代該任務的磁碟版本，
    讓尚未存檔的截圖也能被挑選；exclude=(rule_id, step_idx) 排除自身步驟。
    """
    found: list[dict] = []

    def _scan(rules, task_name):
        for r in rules or []:
            for i, s in enumerate(getattr(r, "steps", None) or []):
                if getattr(s, "type", "") != "match_image":
                    continue
                b64 = (getattr(s, "params", None) or {}).get("template_data", "")
                if not isinstance(b64, str) or not b64.strip():
                    continue
                try:
                    base64.b64decode(b64, validate=True)
                except (ValueError, TypeError):
                    continue
                if exclude and exclude == (getattr(r, "id", ""), i):
                    continue
                found.append(
                    {
                        "task": task_name,
                        "rule_id": getattr(r, "id", ""),
                        "rule_name": getattr(r, "name", ""),
                        "step_idx": i,
                        "b64": b64,
                        "capture_size": (getattr(s, "params", None) or {}).get("capture_size"),
                    }
                )

    has_live = live_rules is not None and bool(live_task_name)
    for name in list_tasks():
        if has_live and name == live_task_name:
            continue
        try:
            _scan(load_task(name), name)
        except Exception:
            continue
    if has_live:
        _scan(live_rules, live_task_name)
    return found


if __name__ == "__main__":
    # self-check：收集／live 覆蓋磁碟版／排除自身／壞 b64 略過
    import tempfile

    tmp = Path(tempfile.mkdtemp(prefix="otc_collect_tmpl_"))
    get_tasks_dir = lambda: (  # noqa: E731
        (tmp / "tasks").mkdir(parents=True, exist_ok=True) or (tmp / "tasks")
    )

    _B64_PNG_1PX = (
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
        "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    Step = _models.Step
    _mk_mi = lambda b64: Step(type="match_image", params={"template_data": b64})  # noqa: E731

    save_task("t1", [Rule(id="a1", name="A1", enabled=True, steps=[_mk_mi(_B64_PNG_1PX)])])
    save_task(
        "t2",
        [
            Rule(
                id="b1",
                name="B1",
                enabled=True,
                steps=[
                    Step(type="wait", params={"ms": 100}),
                    _mk_mi("not-valid-b64!!!"),
                    _mk_mi(_B64_PNG_1PX),
                ],
            )
        ],
    )

    items = collect_templates()
    assert len(items) == 2, items
    assert items[0]["task"] == "t1" and items[1]["task"] == "t2", items
    assert items[0]["step_idx"] == 0 and items[1]["step_idx"] == 2

    got = collect_templates(exclude=("b1", 2))
    assert len(got) == 1 and got[0]["rule_id"] == "a1"

    live = [Rule(id="c1", name="C1", enabled=True, steps=[_mk_mi(_B64_PNG_1PX)])]
    merged = collect_templates(live_rules=live, live_task_name="t1")
    # t1 磁碟版被 live 取代，其他任務照常收集
    assert [(m["task"], m["rule_id"]) for m in merged] == [
        ("t2", "b1"),
        ("t1", "c1"),
    ], merged
    assert all(it["rule_id"] != "a1" for it in merged), "live 應取代 t1 的磁碟版"

    print("✓ task_management collect_templates: 全部通過")
