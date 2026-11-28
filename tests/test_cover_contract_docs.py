from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONTRACT_FILES = (
    ROOT / "README.md",
    ROOT / "prompts" / "generate_cover.md",
)


def test_all_cover_workflow_docs_use_the_same_contract():
    required = (
        "cover.png",
        "PNG",
        "sRGB",
        "2538x1080",
        "2.35:1",
        "5 MB",
        "1920x1080",
        "1600x800",
        "309 px",
        "350 px",
    )

    for path in CONTRACT_FILES:
        text = path.read_text(encoding="utf-8")
        for token in required:
            assert token in text, f"{path.name} missing {token}"


def test_cover_prompt_forbids_text_and_low_resolution_upscaling():
    text = (ROOT / "prompts" / "generate_cover.md").read_text(encoding="utf-8")

    assert "任何可见文字" in text
    assert "标题" in text
    assert "Logo" in text
    assert "水印" in text
    assert "禁止放大" in text
    assert "所有平台共用" in text


def test_generation_docs_mark_hotspot_packages_ready_after_cover_success():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "publish_ready: false" in text
    assert "publish_ready: true" in text
    assert "封面失败" in text




def test_cover_docs_require_objective_hash_deduplication():
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "SHA256" in text
    assert "视觉细节" not in text
