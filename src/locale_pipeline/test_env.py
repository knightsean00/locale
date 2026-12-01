from __future__ import annotations

from pathlib import Path

import pytest

from locale_pipeline.env import get_setting

KEY = "LOCALE_TEST_SETTING"


@pytest.fixture(autouse=True)
def _clear_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KEY, raising=False)


def _dotenv(tmp_path: Path, text: str) -> Path:
    path = tmp_path / ".env"
    path.write_text(text)
    return path


def test_environment_wins_over_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(KEY, "from-env")
    assert get_setting(KEY, _dotenv(tmp_path, f"{KEY}=from-file\n")) == "from-env"


def test_file_used_when_environment_unset(tmp_path: Path) -> None:
    assert get_setting(KEY, _dotenv(tmp_path, f"{KEY}=from-file\n")) == "from-file"


@pytest.mark.parametrize("line", [f'{KEY}="v 1"', f"{KEY}='v 1'", f"export {KEY}=\"v 1\"", f"{KEY}=v 1 # note"])
def test_quotes_and_inline_comments_stripped(tmp_path: Path, line: str) -> None:
    assert get_setting(KEY, _dotenv(tmp_path, line + "\n")) == "v 1"


def test_comments_and_blank_lines_ignored(tmp_path: Path) -> None:
    path = _dotenv(tmp_path, f"# {KEY}=commented\n\nOTHER=x\n")
    assert get_setting(KEY, path) is None


def test_missing_key_or_file_returns_none(tmp_path: Path) -> None:
    assert get_setting(KEY, _dotenv(tmp_path, "OTHER=x\n")) is None
    assert get_setting(KEY, tmp_path / "absent.env") is None


def test_value_kept_literal(tmp_path: Path) -> None:
    assert get_setting(KEY, _dotenv(tmp_path, f"{KEY}=a$HOME#b\n")) == "a$HOME#b"
