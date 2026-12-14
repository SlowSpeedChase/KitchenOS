"""Tests for lib.paths vault location helper."""
from pathlib import Path


from lib import paths


def test_default_vault_is_home_kitchenos_vault(monkeypatch):
    monkeypatch.delenv("KITCHENOS_VAULT", raising=False)
    assert paths.vault_root() == Path.home() / "KitchenOS" / "KitchenOS_Vault"


def test_env_override_is_respected(monkeypatch, tmp_path):
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    assert paths.vault_root() == tmp_path


def test_env_override_expands_tilde(monkeypatch):
    monkeypatch.setenv("KITCHENOS_VAULT", "~/some/place")
    assert paths.vault_root() == Path.home() / "some" / "place"


def test_recipes_dir_is_under_vault(monkeypatch, tmp_path):
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    assert paths.recipes_dir() == tmp_path / "Recipes"


def test_meal_plans_dir_is_under_vault(monkeypatch, tmp_path):
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    assert paths.meal_plans_dir() == tmp_path / "Meal Plans"


def test_meals_dir_is_under_vault(monkeypatch, tmp_path):
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    assert paths.meals_dir() == tmp_path / "Meals"


def test_shopping_lists_dir_is_under_vault(monkeypatch, tmp_path):
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    assert paths.shopping_lists_dir() == tmp_path / "Shopping Lists"


def test_calendar_ics_path_is_under_vault(monkeypatch, tmp_path):
    monkeypatch.setenv("KITCHENOS_VAULT", str(tmp_path))
    assert paths.calendar_ics_path() == tmp_path / "meal_calendar.ics"


def test_dead_letter_path_follows_the_batch_logs_setting(monkeypatch, tmp_path):
    from lib import paths
    monkeypatch.setenv("KITCHENOS_BATCH_LOGS", str(tmp_path))
    assert paths.batch_logs_dir() == tmp_path
    assert paths.dead_letter_path() == tmp_path / "dead_letter.json"


def test_dead_letter_path_defaults_to_this_checkouts_logs(monkeypatch):
    from lib import paths
    monkeypatch.delenv("KITCHENOS_BATCH_LOGS", raising=False)
    assert paths.dead_letter_path().parent.name == "logs"
    assert paths.dead_letter_path().name == "dead_letter.json"
    assert (paths.batch_logs_dir().parent / "lib" / "paths.py").exists()


def test_blank_batch_logs_setting_is_ignored(monkeypatch):
    from lib import paths
    monkeypatch.setenv("KITCHENOS_BATCH_LOGS", "")
    assert paths.batch_logs_dir().name == "logs"


def test_relative_batch_logs_setting_becomes_absolute(monkeypatch, tmp_path):
    from lib import paths
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KITCHENOS_BATCH_LOGS", "rel/logs")
    assert paths.batch_logs_dir().is_absolute()
    assert paths.batch_logs_dir() == (tmp_path / "rel" / "logs").resolve()
