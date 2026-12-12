"""The claim reader: which test says it covers which route or golden step."""
from pathlib import Path

import pytest

from tests.e2e.coverage import collect_claims, covers, golden_step


def _write(tmp_path: Path, body: str) -> Path:
    (tmp_path / "test_sample.py").write_text(body)
    return tmp_path


def test_decorators_return_the_function_unchanged():
    def fn():
        return 7
    assert covers("/a")(fn) is fn
    assert golden_step("GF-A1")(fn) is fn


def test_claims_are_read_without_importing_the_file(tmp_path):
    d = _write(tmp_path, (
        "import does_not_exist\n"
        "from tests.e2e.coverage import covers, golden_step\n"
        "@covers('/meal-planner', '/api/cooks')\n"
        "@golden_step('GF-B1')\n"
        "def test_one(): pass\n"
        "@covers('/meal-planner')\n"
        "def test_two(): pass\n"
    ))
    claims = collect_claims(d)
    assert claims.routes == {
        "/meal-planner": ["test_sample.py::test_one", "test_sample.py::test_two"],
        "/api/cooks": ["test_sample.py::test_one"],
    }
    assert claims.steps == {"GF-B1": ["test_sample.py::test_one"]}


def test_only_test_files_are_read(tmp_path):
    (tmp_path / "helper.py").write_text(
        "from tests.e2e.coverage import covers\n@covers('/x')\ndef test_h(): pass\n")
    assert collect_claims(tmp_path).routes == {}


def test_a_non_literal_claim_is_an_error_naming_the_test(tmp_path):
    d = _write(tmp_path, (
        "from tests.e2e.coverage import covers\n"
        "ROUTE = '/x'\n"
        "@covers(ROUTE)\n"
        "def test_bad(): pass\n"
    ))
    with pytest.raises(ValueError, match=r"test_sample\.py::test_bad"):
        collect_claims(d)
