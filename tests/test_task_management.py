import json

import pytest

import core.task_management as _tm
from _loader import load_sibling
from core.rule_models import Rule, Step
from core.rule_serialization import load_groups

RuleFileError = load_sibling("rule_serialization", "core/rule_serialization.py").RuleFileError


def test_list_tasks_empty(tmp_tasks_dir):
    assert _tm.list_tasks() == []


def test_save_and_load_task(tmp_tasks_dir):
    rules = [Rule(id="r1", name="R1", enabled=True, steps=[Step(type="wait", params={"ms": 100})])]
    assert _tm.save_task("my_task", rules)
    assert _tm.list_tasks() == ["my_task"]
    loaded = _tm.load_task("my_task")
    assert len(loaded) == 1
    assert loaded[0].id == "r1"
    assert loaded[0].steps[0].params["ms"] == 100


def test_corrupt_task_load_raises_and_save_does_not_overwrite(tmp_tasks_dir):
    p = tmp_tasks_dir / "broken.json"
    original = '{"rules": ['
    p.write_text(original, encoding="utf-8")
    with pytest.raises(RuleFileError):
        _tm.load_task("broken")
    assert _tm.save_task("broken", []) is False
    assert p.read_text(encoding="utf-8") == original


def test_nested_corrupt_task_load_raises_and_save_does_not_overwrite(tmp_tasks_dir):
    p = tmp_tasks_dir / "nested.json"
    original = '{"rules": [{"id": "r", "name": "R", "steps": 5}], "groups": []}'
    p.write_text(original, encoding="utf-8")
    with pytest.raises(RuleFileError):
        _tm.load_task("nested")
    assert _tm.save_task("nested", []) is False
    assert p.read_text(encoding="utf-8") == original


def test_delete_task(tmp_tasks_dir):
    rules = [Rule(id="r1", name="R1", enabled=True, steps=[])]
    _tm.save_task("to_delete", rules)
    assert "to_delete" in _tm.list_tasks()
    assert _tm.delete_task("to_delete")
    assert "to_delete" not in _tm.list_tasks()


def test_rename_task(tmp_tasks_dir):
    rules = [Rule(id="r1", name="R1", enabled=True, steps=[])]
    _tm.save_task("old_name", rules)
    assert _tm.rename_task("old_name", "new_name")
    assert "new_name" in _tm.list_tasks()
    assert "old_name" not in _tm.list_tasks()


def test_rename_task_conflict(tmp_tasks_dir):
    rules = [Rule(id="r1", name="R1", enabled=True, steps=[])]
    _tm.save_task("task_a", rules)
    _tm.save_task("task_b", rules)
    assert not _tm.rename_task("task_a", "task_b")


def test_export_task(tmp_tasks_dir, tmp_path):
    rules = [Rule(id="r1", name="R1", enabled=True, steps=[Step(type="wait", params={"ms": 100})])]
    _tm.save_task("export_me", rules)
    dest = tmp_path / "exported.json"
    assert _tm.export_task("export_me", str(dest))
    data = json.loads(dest.read_text(encoding="utf-8"))
    assert "_meta" in data
    assert "rules" in data
    assert len(data["rules"]) == 1


def test_import_task_basic(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "imp1",
                "name": "Imported",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 200}}],
            }
        ]
    }
    src = tmp_path / "import_src.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=False)
    assert result == "import_src"
    loaded = _tm.load_task("import_src")
    assert len(loaded) == 1
    assert loaded[0].id == "imp1"


def test_import_task_regenerate_uuids(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "old_id",
                "name": "A",
                "enabled": True,
                "steps": [
                    {"type": "jump", "params": {"rule_id": "old_id"}},
                ],
            }
        ]
    }
    src = tmp_path / "uuid_import.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=True)
    assert result is not None
    imported = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    new_ids = {r["id"] for r in imported["rules"]}
    assert "old_id" not in new_ids
    jump_rid = imported["rules"][0]["steps"][0]["params"]["rule_id"]
    assert jump_rid in new_ids


def test_import_task_dedup_name(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "r1",
                "name": "R1",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 100}}],
            }
        ]
    }
    src1 = tmp_path / "dup.json"
    src1.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result1 = _tm.import_task(str(src1))
    assert result1 == "dup"

    src2 = tmp_path / "sub" / "dup.json"
    src2.parent.mkdir(exist_ok=True)
    src2.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result2 = _tm.import_task(str(src2))
    assert result2 == "dup_1"


def test_preview_import_task_invalid(tmp_tasks_dir, tmp_path):
    assert _tm.preview_import_task("/nonexistent/path.json") is None

    bad_json = tmp_path / "bad.json"
    bad_json.write_text("not json", encoding="utf-8")
    assert _tm.preview_import_task(str(bad_json)) is None


def test_import_task_invalid_rules_filtered(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {"id": "", "name": "No ID", "enabled": True, "steps": [{"type": "wait", "params": {}}]},
            {"id": "ok", "name": "", "enabled": True, "steps": [{"type": "wait", "params": {}}]},
            {
                "id": "ok2",
                "name": "Valid",
                "enabled": True,
                "steps": [{"type": "wait", "params": {}}],
            },
        ]
    }
    src = tmp_path / "filtered.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src))
    assert result is not None
    loaded = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    assert len(loaded["rules"]) == 1
    assert loaded["rules"][0]["id"] == "ok2"


def test_import_task_preserves_window_and_mode(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "imp1",
                "name": "Imported",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 200}}],
            }
        ],
        "window_title": "StarSavior",
        "interaction_mode": "frida",
    }
    src = tmp_path / "preserve.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=False)
    assert result == "preserve"
    loaded = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    assert loaded["window_title"] == "StarSavior"
    assert loaded["interaction_mode"] == "frida"


def test_import_task_preserves_hybrid_mode(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "imp1",
                "name": "Imported",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 200}}],
            }
        ],
        "window_title": "GameWin",
        "interaction_mode": "hybrid",
    }
    src = tmp_path / "preserve_hybrid.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=False)
    assert result == "preserve_hybrid"
    loaded = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    assert loaded["interaction_mode"] == "hybrid"


def test_import_task_drops_invalid_mode_and_empty_title(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "imp1",
                "name": "Imported",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 200}}],
            }
        ],
        "window_title": "",
        "interaction_mode": "postmessage",
    }
    src = tmp_path / "drop.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=False)
    assert result == "drop"
    loaded = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    assert "window_title" not in loaded
    assert "interaction_mode" not in loaded


def test_import_task_remaps_compare_on_fail_jump(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "cmp_rule",
                "name": "Compare",
                "enabled": True,
                "steps": [
                    {
                        "type": "compare",
                        "params": {
                            "operator": ">=",
                            "value": 0.0,
                            "on_fail": {"action": "jump", "rule_id": "target_rule"},
                        },
                    }
                ],
            },
            {
                "id": "target_rule",
                "name": "Target",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 100}}],
            },
        ]
    }
    src = tmp_path / "compare_jump.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=True)
    assert result is not None
    imported = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    new_ids = {r["id"] for r in imported["rules"]}
    assert "cmp_rule" not in new_ids and "target_rule" not in new_ids
    on_fail = imported["rules"][0]["steps"][0]["params"]["on_fail"]
    assert on_fail["rule_id"] in new_ids


def test_import_task_remaps_detect_and_match_image_on_fail_jump(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "det_rule",
                "name": "Detect",
                "enabled": True,
                "steps": [
                    {
                        "type": "detect",
                        "params": {"text": "x", "on_fail": {"action": "jump", "rule_id": "dst"}},
                    },
                    {
                        "type": "match_image",
                        "params": {
                            "template_data": "a",
                            "on_fail": {"action": "jump", "rule_id": "dst"},
                        },
                    },
                ],
            },
            {
                "id": "dst",
                "name": "Dst",
                "enabled": True,
                "steps": [{"type": "wait", "params": {}}],
            },
        ]
    }
    src = tmp_path / "det_img_jump.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=True)
    assert result is not None
    imported = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    new_ids = {r["id"] for r in imported["rules"]}
    for step in imported["rules"][0]["steps"]:
        assert step["params"]["on_fail"]["rule_id"] in new_ids


def test_import_task_preserves_capture_size(tmp_tasks_dir, tmp_path):
    src_data = {
        "capture_size": [1920, 1080],
        "rules": [
            {
                "id": "imp1",
                "name": "Imported",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 200}}],
            }
        ],
    }
    src = tmp_path / "with_capture_size.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=False)
    assert result == "with_capture_size"
    loaded = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    assert loaded["capture_size"] == [1920, 1080]


def test_import_task_drops_malformed_capture_size(tmp_tasks_dir, tmp_path):
    for bad in ("abc", [1], {"w": 10}):
        src_data = {
            "capture_size": bad,
            "rules": [
                {
                    "id": "imp1",
                    "name": "Imported",
                    "enabled": True,
                    "steps": [{"type": "wait", "params": {"ms": 200}}],
                }
            ],
        }
        src = tmp_path / "bad_cap.json"
        src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

        result = _tm.import_task(str(src), regenerate_uuids=False)
        assert result is not None
        loaded = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
        assert "capture_size" not in loaded


def test_import_task_rejects_non_dict_params(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "imp1",
                "name": "Imported",
                "enabled": True,
                "steps": [{"type": "jump", "params": "not_a_dict"}],
            }
        ]
    }
    src = tmp_path / "bad_params.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=True)
    assert result is None
    assert (tmp_tasks_dir / "bad_params.json").exists() is False


def test_preview_import_warn_only_keeps_rules(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "empty_key",
                "name": "EmptyKey",
                "enabled": True,
                "steps": [{"type": "key", "params": {"key": ""}}],
            },
            {
                "id": "empty_jump",
                "name": "EmptyJump",
                "enabled": True,
                "steps": [{"type": "jump", "params": {"rule_id": ""}}],
            },
            {
                "id": "bad_on_fail",
                "name": "BadOnFail",
                "enabled": True,
                "steps": [
                    {
                        "type": "detect",
                        "params": {"text": "x", "on_fail": {"action": "explode"}},
                    }
                ],
            },
            {
                "id": "fine",
                "name": "Fine",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 100}}],
            },
        ]
    }
    src = tmp_path / "warn_only.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    preview = _tm.preview_import_task(str(src))
    assert preview is not None
    assert preview.rule_count == 4
    assert any("按鍵為空" in w for w in preview.warnings)
    assert any("跳轉目標為空" in w for w in preview.warnings)
    assert any("未知失敗動作" in w for w in preview.warnings)

    result = _tm.import_task(str(src))
    assert result is not None
    loaded = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    assert len(loaded["rules"]) == 4


def test_preview_warns_dropped_verify(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "vstop",
                "name": "VerifyStop",
                "enabled": True,
                "steps": [
                    {
                        "type": "click",
                        "params": {
                            "target": "custom",
                            "x": 0.1,
                            "y": 0.1,
                            "verify": {
                                "type": "detect",
                                "text": "ok",
                                "on_fail": {"action": "stop"},
                            },
                        },
                    }
                ],
            },
            {
                "id": "vimg",
                "name": "VerifyImage",
                "enabled": True,
                "steps": [
                    {
                        "type": "match_image",
                        "params": {
                            "template_data": "aGVsbG8=",
                            "verify": {"type": "detect", "text": "ok"},
                        },
                    }
                ],
            },
        ]
    }
    src = tmp_path / "dropped_verify.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    preview = _tm.preview_import_task(str(src))
    assert preview is not None
    assert preview.rule_count == 2  # warn-only：規則保留
    assert any("VerifyStop" in w and "stop" in w for w in preview.warnings)
    assert any("VerifyImage" in w and "圖片比對" in w for w in preview.warnings)


def test_import_regenerate_uuids_remaps_verify_on_fail(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "actor",
                "name": "Actor",
                "enabled": True,
                "steps": [
                    {
                        "type": "click",
                        "params": {
                            "target": "custom",
                            "x": 0.1,
                            "y": 0.1,
                            "verify": {
                                "type": "detect",
                                "text": "ok",
                                "on_fail": {"action": "jump", "rule_id": "dst"},
                            },
                        },
                    }
                ],
            },
            {
                "id": "dst",
                "name": "Dst",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 100}}],
            },
        ]
    }
    src = tmp_path / "verify_jump.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=True)
    assert result is not None
    imported = json.loads((tmp_tasks_dir / f"{result}.json").read_text("utf-8"))
    new_ids = {r["id"] for r in imported["rules"]}
    assert "actor" not in new_ids and "dst" not in new_ids
    vfy = imported["rules"][0]["steps"][0]["params"]["verify"]
    assert vfy["on_fail"]["rule_id"] in new_ids
    assert "dst" not in json.dumps(imported), "舊 ID 不得殘留"


def test_preview_does_not_mutate_input(tmp_tasks_dir, tmp_path):
    src_data = {
        "groups": [{"id": "g1", "name": "G1", "rule_ids": ["ok", "ghost"]}],
        "rules": [
            {
                "id": "ok",
                "name": "Ok",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 100}}],
            }
        ],
    }
    src = tmp_path / "mutate.json"
    src.write_text(json.dumps(src_data, ensure_ascii=False), encoding="utf-8")

    p1 = _tm.preview_import_task(str(src))
    p2 = _tm.preview_import_task(str(src))
    assert p1 is not None and p2 is not None
    assert p1.raw_data["groups"][0]["rule_ids"] == ["ok"]
    assert p1.raw_data["groups"][0]["rule_ids"] is not p2.raw_data["groups"][0]["rule_ids"]
    assert any("自動過濾" in w for w in p1.warnings)


def test_preview_handles_malformed_groups(tmp_tasks_dir, tmp_path):
    base_rule = {
        "id": "ok",
        "name": "Ok",
        "enabled": True,
        "steps": [{"type": "wait", "params": {"ms": 100}}],
    }
    for i, bad_groups in enumerate((None, {}, [1])):
        src = tmp_path / f"bad_groups_{i}.json"
        src.write_text(
            json.dumps({"groups": bad_groups, "rules": [base_rule]}),
            encoding="utf-8",
        )
        preview = _tm.preview_import_task(str(src))
        assert preview is not None
        assert preview.rule_count == 1
        assert preview.raw_data["groups"] == []
        assert any("groups" in w or "群組" in w for w in preview.warnings)


def test_preview_group_invalid_values_warns_and_load_is_safe(tmp_tasks_dir, tmp_path):
    src_data = {
        "groups": [
            {
                "id": "g1",
                "name": "G1",
                "mode": "weird",
                "order": "weird",
                "repeat_times": "abc",
                "between_rounds_sec": None,
                "rule_ids": ["ok"],
            }
        ],
        "rules": [
            {
                "id": "ok",
                "name": "Ok",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 100}}],
            }
        ],
    }
    src = tmp_path / "bad_group_values.json"
    src.write_text(json.dumps(src_data), encoding="utf-8")

    preview = _tm.preview_import_task(str(src))
    assert preview is not None
    assert any("未知模式" in w for w in preview.warnings)
    assert any("未知順序" in w for w in preview.warnings)
    assert any("repeat_times" in w for w in preview.warnings)
    assert any("between_rounds_sec" in w for w in preview.warnings)

    result = _tm.import_task(str(src))
    assert result == "bad_group_values"
    groups = load_groups(str(tmp_tasks_dir / f"{result}.json"))
    assert groups[0].mode == "once"
    assert groups[0].order == "sequential"
    assert groups[0].repeat_times == 1
    assert groups[0].between_rounds_sec == 0


def test_import_params_null_with_regenerate(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "r1",
                "name": "R1",
                "enabled": True,
                "steps": [{"type": "jump", "params": None}],
            }
        ]
    }
    src = tmp_path / "null_params.json"
    src.write_text(json.dumps(src_data), encoding="utf-8")

    result = _tm.import_task(str(src), regenerate_uuids=True)
    assert result == "null_params"
    assert (tmp_tasks_dir / "null_params.json").exists()


def test_import_stop_groups_non_list_is_normalized(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "r1",
                "name": "R1",
                "enabled": True,
                "steps": [
                    {
                        "type": "detect",
                        "params": {
                            "text": "x",
                            "on_fail": {"action": "notify", "stop_groups": 5},
                        },
                    }
                ],
            }
        ]
    }
    src = tmp_path / "bad_stop_groups.json"
    src.write_text(json.dumps(src_data), encoding="utf-8")

    preview = _tm.preview_import_task(str(src))
    assert preview is not None
    assert any("停止群組格式錯誤" in w for w in preview.warnings)

    result = _tm.import_task(str(src))
    assert result == "bad_stop_groups"
    loaded = _tm.load_task(result)
    assert loaded[0].steps[0].params["on_fail"]["stop_groups"] == []


def test_import_preserves_empty_groups(tmp_tasks_dir, tmp_path):
    src_data = {
        "groups": [],
        "rules": [
            {
                "id": "r1",
                "name": "R1",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 100}}],
            }
        ],
    }
    src = tmp_path / "empty_groups.json"
    src.write_text(json.dumps(src_data), encoding="utf-8")

    result = _tm.import_task(str(src))
    assert result == "empty_groups"
    task_path = tmp_tasks_dir / f"{result}.json"
    data = json.loads(task_path.read_text(encoding="utf-8"))
    assert data["groups"] == []
    assert _tm.load_task(result)
    after_load = json.loads(task_path.read_text(encoding="utf-8"))
    assert after_load["groups"] == []
    assert "__default__" not in json.dumps(after_load)


def test_export_rejects_non_dict_root_and_bad_encoding(tmp_tasks_dir, tmp_path):
    root_list = tmp_tasks_dir / "bad_root.json"
    root_list.write_text("[]", encoding="utf-8")
    dest = tmp_path / "out.json"
    assert not _tm.export_task("bad_root", str(dest))

    bad_utf8 = tmp_tasks_dir / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    assert not _tm.export_task("bad_utf8", str(dest))
    assert _tm.preview_import_task(str(bad_utf8)) is None


def test_export_atomic_write_failure_preserves_destination(tmp_tasks_dir, tmp_path, monkeypatch):
    rules = [Rule(id="r1", name="R1", enabled=True, steps=[Step(type="wait", params={"ms": 1})])]
    assert _tm.save_task("atomic_export", rules)
    dest = tmp_path / "atomic_export.json"
    dest.write_text("old content", encoding="utf-8")

    def fail_replace(source, destination):
        assert json.loads(_tm.Path(source).read_text(encoding="utf-8"))["rules"]
        raise OSError("replace denied")

    monkeypatch.setattr(_tm, "_replace_file", fail_replace)
    assert not _tm.export_task("atomic_export", str(dest))
    assert dest.read_text(encoding="utf-8") == "old content"
    assert not list(dest.parent.glob("*.tmp"))


def test_export_and_import_preserve_meta_fields(tmp_tasks_dir, tmp_path):
    rules = [Rule(id="r1", name="R1", enabled=True, steps=[Step(type="wait", params={"ms": 1})])]
    assert _tm.save_task("meta_task", rules)
    task_path = tmp_tasks_dir / "meta_task.json"
    data = json.loads(task_path.read_text(encoding="utf-8"))
    data["_meta"] = {"description": "D", "author": "A", "game": "G"}
    task_path.write_text(json.dumps(data), encoding="utf-8")

    dest = tmp_path / "meta_export.json"
    assert _tm.export_task("meta_task", str(dest))
    exported = json.loads(dest.read_text(encoding="utf-8"))
    assert exported["_meta"]["description"] == "D"
    assert exported["_meta"]["author"] == "A"
    assert exported["_meta"]["game"] == "G"
    assert exported["_meta"]["format_version"] == _tm._FORMAT_VERSION

    result = _tm.import_task(str(dest))
    assert result is not None
    imported = json.loads((tmp_tasks_dir / f"{result}.json").read_text(encoding="utf-8"))
    assert imported["_meta"]["description"] == "D"
    assert imported["_meta"]["author"] == "A"
    assert imported["_meta"]["game"] == "G"


def test_preview_warns_duplicate_ids_and_dangling_refs(tmp_tasks_dir, tmp_path):
    src_data = {
        "rules": [
            {
                "id": "dup",
                "name": "Dup",
                "enabled": True,
                "steps": [
                    {"type": "jump", "params": {"rule_id": "missing"}},
                    {
                        "type": "detect",
                        "params": {
                            "text": "x",
                            "on_fail": {"action": "jump", "rule_id": "missing"},
                        },
                    },
                    {
                        "type": "click",
                        "params": {
                            "target": "custom",
                            "x": 0.1,
                            "y": 0.1,
                            "verify": {
                                "type": "detect",
                                "text": "ok",
                                "on_fail": {"action": "jump", "rule_id": "missing"},
                            },
                        },
                    },
                ],
            },
            {
                "id": "dup",
                "name": "Dup2",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 100}}],
            },
        ]
    }
    src = tmp_path / "dup_refs.json"
    src.write_text(json.dumps(src_data), encoding="utf-8")

    preview = _tm.preview_import_task(str(src))
    assert preview is not None
    assert any("重複" in w for w in preview.warnings)
    assert sum("目標不存在" in w for w in preview.warnings) >= 3


def test_preview_warns_invalid_verify_and_newer_format(tmp_tasks_dir, tmp_path):
    src_data = {
        "_meta": {"format_version": _tm._FORMAT_VERSION + 1},
        "rules": [
            {
                "id": "r1",
                "name": "R1",
                "enabled": True,
                "steps": [
                    {
                        "type": "click",
                        "params": {"target": "custom", "x": 0.1, "y": 0.1, "verify": "bad"},
                    },
                    {
                        "type": "detect",
                        "params": {
                            "text": "x",
                            "verify": {"type": "unknown"},
                        },
                    },
                ],
            }
        ],
    }
    src = tmp_path / "invalid_verify.json"
    src.write_text(json.dumps(src_data), encoding="utf-8")

    preview = _tm.preview_import_task(str(src))
    assert preview is not None
    assert any("驗證格式錯誤" in w for w in preview.warnings)
    assert any("不支援動作後驗證" in w for w in preview.warnings)
    assert any("格式版本" in w for w in preview.warnings)


def test_preview_warns_old_format_without_groups(tmp_tasks_dir, tmp_path):
    src_data = {
        "run_mode": "loop",
        "rules": [
            {
                "id": "r1",
                "name": "R1",
                "enabled": True,
                "steps": [{"type": "wait", "params": {"ms": 100}}],
            }
        ],
    }
    src = tmp_path / "old_format.json"
    src.write_text(json.dumps(src_data), encoding="utf-8")

    preview = _tm.preview_import_task(str(src))
    assert preview is not None
    assert any("舊格式任務" in w for w in preview.warnings)


# ── collect_templates ──

_B64_PNG_1PX = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_B64_PNG_1PX_B = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)


def _mi_rule(rule_id, b64, prefix_steps=()):
    steps = [Step(type="wait", params={"ms": 50}) for _ in prefix_steps]
    steps.append(Step(type="match_image", params={"template_data": b64}))
    return Rule(id=rule_id, name=f"R-{rule_id}", enabled=True, steps=steps)


def test_collect_templates_basic(tmp_tasks_dir):
    _tm.save_task("t1", [_mi_rule("a1", _B64_PNG_1PX)])
    _tm.save_task(
        "t2",
        [
            Rule(
                id="b1",
                name="B1",
                enabled=True,
                steps=[
                    Step(type="detect", params={"text": "x"}),
                    Step(type="match_image", params={"template_data": "!!!bad!!!"}),
                    Step(type="match_image", params={}),  # 無 template_data
                    Step(type="match_image", params={"template_data": _B64_PNG_1PX}),
                ],
            )
        ],
    )
    items = _tm.collect_templates()
    assert [(i["task"], i["rule_id"], i["step_idx"]) for i in items] == [
        ("t1", "a1", 0),
        ("t2", "b1", 3),
    ]
    assert items[0]["b64"] == _B64_PNG_1PX
    assert items[0]["rule_name"] == "R-a1"


def test_collect_templates_exclude_self(tmp_tasks_dir):
    _tm.save_task("t1", [_mi_rule("a1", _B64_PNG_1PX)])
    got = _tm.collect_templates(exclude=("a1", 0))
    assert got == []


def test_collect_templates_live_replaces_disk(tmp_tasks_dir):
    # t1 磁碟上有舊圖；live 規則帶新截圖（尚未存檔）
    _tm.save_task("t1", [_mi_rule("a1", _B64_PNG_1PX)])
    _tm.save_task("t2", [_mi_rule("b1", _B64_PNG_1PX)])
    live = [_mi_rule("a1", _B64_PNG_1PX_B)]
    items = _tm.collect_templates(live_rules=live, live_task_name="t1")
    assert [(i["task"], i["rule_id"]) for i in items] == [("t2", "b1"), ("t1", "a1")]
    assert items[1]["b64"] == _B64_PNG_1PX_B, "應為 live 版本而非磁碟版"


def test_collect_templates_empty(tmp_tasks_dir):
    assert _tm.collect_templates() == []


def test_import_atomic_write_failures(tmp_tasks_dir, tmp_path, monkeypatch):
    src = tmp_path / "atomic.json"
    data = {"rules": [{"id": "r", "name": "R", "steps": [{"type": "wait", "params": {"ms": 1}}]}]}
    src.write_text(json.dumps(data), encoding="utf-8")
    existing = tmp_tasks_dir / "atomic.json"
    existing.write_text("existing task", encoding="utf-8")

    def fail_dump(data, stream, **kwargs):
        stream.write('{"rules":')
        raise OSError("disk full")

    def fail_replace(source, destination):
        assert json.loads(_tm.Path(source).read_text(encoding="utf-8"))["rules"]
        assert not _tm.Path(destination).exists()
        raise OSError("replace denied")

    for target, attribute, replacement in (
        (_tm.json, "dump", fail_dump),
        (_tm, "_replace_file", fail_replace),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(target, attribute, replacement)
            assert _tm.import_task(str(src)) is None
        assert existing.read_text(encoding="utf-8") == "existing task"
        assert list(tmp_tasks_dir.iterdir()) == [existing]

    assert _tm.import_task(str(src)) == "atomic_1"
    assert json.loads((tmp_tasks_dir / "atomic_1.json").read_text(encoding="utf-8"))["rules"]
    assert not list(tmp_tasks_dir.glob("*.tmp"))
    assert existing.read_text(encoding="utf-8") == "existing task"


def test_capture_aspect_mismatch():
    # 同比例不同解析度 → 不警告；長寬比不同 → 警告；尺寸無效 → 不警告。
    assert _tm.capture_aspect_mismatch([1920, 1080], [1600, 900]) is False
    assert _tm.capture_aspect_mismatch([1920, 1080], [1920, 1080]) is False
    assert _tm.capture_aspect_mismatch([1920, 1080], [1024, 768]) is True
    assert _tm.capture_aspect_mismatch([1280, 720], [2560, 1080]) is True
    assert _tm.capture_aspect_mismatch(None, [1600, 900]) is False
    assert _tm.capture_aspect_mismatch([1920, 1080], None) is False
    assert _tm.capture_aspect_mismatch([0, 0], [1600, 900]) is False
    assert _tm.capture_aspect_mismatch(["bad"], [1600, 900]) is False
