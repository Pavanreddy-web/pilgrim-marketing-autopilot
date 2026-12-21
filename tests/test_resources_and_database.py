from importlib.resources import files

import pytest
from sqlalchemy import text

from app.db.session import engine
from app.services import generation
from app.services.generation import BRAND_VOICE_FALLBACK_PATH, load_brand_voice


def test_brand_voice_is_loadable_from_package_resources() -> None:
    packaged_rules = files("app.resources").joinpath("brand_voice.md").read_text(
        encoding="utf-8"
    )

    assert load_brand_voice() == packaged_rules
    assert BRAND_VOICE_FALLBACK_PATH.read_text(encoding="utf-8") == packaged_rules


def test_brand_voice_loader_falls_back_to_source_data(monkeypatch: pytest.MonkeyPatch) -> None:
    fallback = BRAND_VOICE_FALLBACK_PATH.read_text(encoding="utf-8")

    def missing_resource(_: str) -> object:
        raise ModuleNotFoundError

    monkeypatch.setattr(
        generation.importlib.resources,
        "files",
        missing_resource,
    )

    assert load_brand_voice(BRAND_VOICE_FALLBACK_PATH) == fallback


def test_sqlite_connections_enable_foreign_key_enforcement() -> None:
    if engine.dialect.name != "sqlite":
        return

    with engine.connect() as connection:
        assert connection.scalar(text("PRAGMA foreign_keys")) == 1
