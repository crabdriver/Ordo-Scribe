from __future__ import annotations

import hashlib
from pathlib import Path

from ordo_scribe.formatting.themes import THEMES_DIR, load_theme


EXPECTED_SSPAI_SHA256 = "64086a8d7eed9d8c2cbedd415381c618635ea38d2330ad4428bad8f2ee305979"


def test_sspai_theme_matches_migration_source() -> None:
    theme_path = THEMES_DIR / "sspai.json"

    assert hashlib.sha256(theme_path.read_bytes()).hexdigest() == EXPECTED_SSPAI_SHA256
    assert load_theme("sspai")["name"]


def test_preview_templates_are_packaged() -> None:
    root = Path(__file__).resolve().parents[1]

    assert (root / "templates" / "preview.html").is_file()
    assert (root / "templates" / "gallery.html").is_file()


def test_theme_id_cannot_escape_theme_root() -> None:
    try:
        load_theme("../config")
    except ValueError as exc:
        assert "主题 ID" in str(exc)
    else:
        raise AssertionError("path traversal theme id must be rejected")
