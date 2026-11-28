from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / ".agents" / "skills"


def test_project_has_one_small_discoverable_skill():
    skills = sorted(SKILL_ROOT.glob("*/SKILL.md"))

    assert skills == [SKILL_ROOT / "ordo-scribe" / "SKILL.md"]
    assert not (ROOT / "SKILL.md").exists()

    text = skills[0].read_text(encoding="utf-8")
    assert len(text.splitlines()) <= 60
    assert "name: ordo-scribe" in text


def test_skill_keeps_only_routing_and_boundaries():
    text = (SKILL_ROOT / "ordo-scribe" / "SKILL.md").read_text(encoding="utf-8")

    required = (
        "只读",
        "不执行发表",
    )
    # Skill 只指向现役每日入口，不维护另一套写作规则。
    entry_candidates = ("tools/run_harness_daily.py",)
    forbidden = (
        "发布时机",
        "选题矩阵",
        "TOP 15",
        "金句密度",
        "修改建议翻译清单",
        "旧热点脚本",
        "2538x1080",
    )

    for token in required:
        assert token in text
    assert any(entry in text for entry in entry_candidates)
    for token in forbidden:
        assert token not in text
