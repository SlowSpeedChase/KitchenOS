"""Tests for macro targets parser."""

import tempfile
from pathlib import Path

import pytest

from lib.macro_targets import (
    DAILY_KEYS,
    DEFAULT_SLOT_SHARES,
    load_macro_targets,
    load_slot_shares,
    read_targets,
)
from lib.nutrition import NutritionData


class TestMacroTargets:
    def test_load_macro_targets(self):
        """Test loading macro targets from My Macros.md file."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            vault_path = Path(tmp_dir)
            macros_file = vault_path / "My Macros.md"
            macros_file.write_text("""---
calories: 2000
protein: 150
carbs: 200
fat: 65
---

# My Daily Macros

| Macro    | Target |
|----------|--------|
| Calories | 2000   |
| Protein  | 150g   |
| Carbs    | 200g   |
| Fat      | 65g    |
""")

            targets = load_macro_targets(vault_path)

            assert targets is not None
            assert targets.calories == 2000
            assert targets.protein == 150
            assert targets.carbs == 200
            assert targets.fat == 65

    def test_load_macro_targets_file_not_found(self):
        """Test returns None when My Macros.md doesn't exist."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            vault_path = Path(tmp_dir)
            targets = load_macro_targets(vault_path)
            assert targets is None

    def test_load_macro_targets_missing_values(self):
        """Test handling of missing values defaults to 0."""
        with tempfile.TemporaryDirectory() as tmp_dir:
            vault_path = Path(tmp_dir)
            macros_file = vault_path / "My Macros.md"
            macros_file.write_text("""---
calories: 2000
protein: 150
---

# My Daily Macros
""")

            targets = load_macro_targets(vault_path)

            assert targets is not None
            assert targets.calories == 2000
            assert targets.protein == 150
            assert targets.carbs == 0
            assert targets.fat == 0


class TestSlotShares:
    """load_slot_shares reads the four optional flat share_* keys."""

    def _write(self, vault_path: Path, body: str) -> None:
        (vault_path / "My Macros.md").write_text(
            f"---\ncalories: 2000\nprotein: 150\ncarbs: 200\nfat: 65\n{body}---\n"
        )

    def test_defaults_when_file_missing(self, tmp_path: Path):
        result = load_slot_shares(tmp_path)
        assert result.shares == DEFAULT_SLOT_SHARES
        assert result.normalized is False

    def test_defaults_when_keys_absent(self, tmp_path: Path):
        self._write(tmp_path, "")
        result = load_slot_shares(tmp_path)
        assert result.shares == DEFAULT_SLOT_SHARES
        assert result.normalized is False

    def test_reads_all_four_keys(self, tmp_path: Path):
        self._write(
            tmp_path,
            "share_breakfast: 0.2\nshare_lunch: 0.3\nshare_dinner: 0.4\nshare_snack: 0.1\n",
        )
        result = load_slot_shares(tmp_path)
        assert result.shares == {
            "breakfast": 0.2, "lunch": 0.3, "dinner": 0.4, "snack": 0.1,
        }
        assert result.normalized is False

    def test_partial_keys_fall_back_per_slot(self, tmp_path: Path):
        """A single override keeps the defaults for the other three."""
        self._write(tmp_path, "share_dinner: 0.35\n")
        result = load_slot_shares(tmp_path)
        assert result.shares["dinner"] == 0.35
        assert result.shares["breakfast"] == DEFAULT_SLOT_SHARES["breakfast"]
        assert result.normalized is False

    def test_unparseable_and_non_positive_values_fall_back(self, tmp_path: Path):
        self._write(tmp_path, "share_lunch: lots\nshare_snack: 0\nshare_dinner: -0.5\n")
        result = load_slot_shares(tmp_path)
        assert result.shares == DEFAULT_SLOT_SHARES
        assert result.normalized is False

    def test_shares_that_do_not_sum_to_one_are_normalised_and_flagged(self, tmp_path: Path):
        self._write(
            tmp_path,
            "share_breakfast: 1\nshare_lunch: 1\nshare_dinner: 1\nshare_snack: 1\n",
        )
        result = load_slot_shares(tmp_path)
        assert result.normalized is True
        assert result.shares == {
            "breakfast": 0.25, "lunch": 0.25, "dinner": 0.25, "snack": 0.25,
        }
        assert sum(result.shares.values()) == pytest.approx(1.0)

    def test_percentages_are_normalised_proportionally(self, tmp_path: Path):
        """Someone writing 25/30/35/10 as percentages still gets sane shares."""
        self._write(
            tmp_path,
            "share_breakfast: 25\nshare_lunch: 30\nshare_dinner: 35\nshare_snack: 10\n",
        )
        result = load_slot_shares(tmp_path)
        assert result.normalized is True
        assert result.shares["lunch"] == pytest.approx(0.30)

    def test_within_tolerance_is_left_alone(self, tmp_path: Path):
        self._write(
            tmp_path,
            "share_breakfast: 0.25\nshare_lunch: 0.3\nshare_dinner: 0.35\nshare_snack: 0.105\n",
        )
        result = load_slot_shares(tmp_path)
        assert result.normalized is False
        assert result.shares["snack"] == 0.105


class TestReadTargets:
    """The one reader. Absent, empty, zero, negative or non-numeric is None."""

    def _vault(self, tmp_path, fm):
        (tmp_path / "My Macros.md").write_text(f"---\n{fm}\n---\n# x\n")
        return tmp_path

    def _raw(self, tmp_path, text):
        (tmp_path / "My Macros.md").write_bytes(text.encode("utf-8"))
        return tmp_path

    def test_full_file(self, tmp_path):
        v = self._vault(tmp_path, "calories: 2300\nprotein: 190\ncarbs: 228\nfat: 70")
        assert read_targets(v) == {"calories": 2300, "protein": 190, "carbs": 228, "fat": 70}
        assert all(isinstance(x, int) for x in read_targets(v).values())

    def test_missing_file_is_all_none(self, tmp_path):
        assert read_targets(tmp_path) == {k: None for k in DAILY_KEYS}

    @pytest.mark.parametrize("key", DAILY_KEYS)
    def test_each_key_absent_is_none(self, tmp_path, key):
        lines = "\n".join(f"{k}: 10" for k in DAILY_KEYS if k != key)
        out = read_targets(self._vault(tmp_path, lines))
        assert out[key] is None
        assert all(out[k] == 10 for k in DAILY_KEYS if k != key)

    @pytest.mark.parametrize("raw,expected", [
        ("2200", 2200), ('"2200"', 2200), ("'2200'", 2200), ("2200 # note", 2200),
        ("2200.0", 2200), ("64.5", 64.5),
        ("", None), ('""', None), ("0", None), ("-5", None), ("true", None),
        ("nan", None), (".inf", None), ("lots", None), ("160g", None), ("2,200", None),
    ])
    def test_coercion(self, tmp_path, raw, expected):
        v = self._raw(tmp_path, f"---\ncalories: 1\nprotein: {raw}\n---\n")
        out = read_targets(v)
        assert out["protein"] == expected and type(out["protein"]) is type(expected)
        assert out["calories"] == 1

    def test_float_kept_for_extra_keys(self, tmp_path):
        v = self._vault(tmp_path, "water_oz: 64.5\nfiber: 38.0")
        assert read_targets(v, ("water_oz", "fiber")) == {"water_oz": 64.5, "fiber": 38}

    def test_one_odd_line_never_unsets_a_good_key(self, tmp_path):
        v = self._raw(tmp_path, "---\nnote: eat more: protein\ncalories: 2200\n"
                                "- stray\n  indented: 5\nprotein: 180\n---\n")
        assert read_targets(v) == {"calories": 2200, "protein": 180, "carbs": None, "fat": None}

    @pytest.mark.parametrize("text", [
        "", "calories: 2200\n", "---\ncalories: 2200\n",        # no frontmatter / unclosed
        "---\n----\ncalories: 2200\n",                           # four dashes is not a delimiter
    ])
    def test_no_closed_frontmatter_is_all_none(self, tmp_path, text):
        assert read_targets(self._raw(tmp_path, text)) == {k: None for k in DAILY_KEYS}

    def test_crlf_and_trailing_space_on_delimiters(self, tmp_path):
        v = self._raw(tmp_path, "--- \r\ncalories: 2200\r\nprotein: 180\r\n---  \r\n# x\r\n")
        assert read_targets(v)["calories"] == 2200 and read_targets(v)["protein"] == 180

    def test_unreadable_file_never_raises(self, tmp_path):
        (tmp_path / "My Macros.md").write_bytes(b"\xff\xfe---\n\x00")
        assert read_targets(tmp_path) == {k: None for k in DAILY_KEYS}

    def test_load_macro_targets_keeps_its_contract(self, tmp_path):
        # Its callers (print, dashboard, suggester) still do arithmetic on it:
        # an unset or unreadable key stays 0 there until T2/T3 move them.
        t = load_macro_targets(self._vault(tmp_path, "calories: 2000\nprotein: lots"))
        assert t.calories == 2000 and t.protein == 0 and t.carbs == 0

    def test_slot_shares_use_the_same_reader(self, tmp_path):
        v = self._raw(tmp_path, "--- \nnote: a: b\nshare_breakfast: 0.4 # big\n"
                                "share_lunch: \"0.2\"\nshare_dinner: 0.3\nshare_snack: 0.1\n---\n")
        assert load_slot_shares(v).shares == {
            "breakfast": 0.4, "lunch": 0.2, "snack": 0.1, "dinner": 0.3}
