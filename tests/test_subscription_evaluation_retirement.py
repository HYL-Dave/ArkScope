from pathlib import Path

import pytest


_ROOT = Path(__file__).resolve().parents[1]
_RETIRED = (
    "DATA_SOURCES_EVALUATION.md",
    "IBKR_INVESTOR_DATA_VALUE.md",
    "PAID_SUBSCRIPTION_EVALUATION.md",
    "PAID_SUBSCRIPTION_EVALUATION.tex",
)


@pytest.mark.parametrize("name", _RETIRED)
def test_outdated_subscription_evaluations_are_not_current_files(name):
    assert not (_ROOT / "data_sources" / name).exists()


@pytest.mark.parametrize(
    "relative",
    ("docs/design/ARKSCOPE_PROVIDER_CATALOG.md", "data_sources/DATA_SOURCE_QUIRKS.md"),
)
def test_current_provider_references_do_not_point_at_retired_evaluations(relative):
    content = (_ROOT / relative).read_text(encoding="utf-8")
    assert not [name for name in _RETIRED if name in content]


def test_reassessment_questions_remain_discoverable_as_history():
    relative = "docs/history/DATA_SUBSCRIPTION_REASSESSMENT.md"
    record = _ROOT / relative
    assert record.is_file()
    assert record.read_text(encoding="utf-8").strip()
    index = (_ROOT / "docs/history/README.md").read_text(encoding="utf-8")
    assert "(DATA_SUBSCRIPTION_REASSESSMENT.md)" in index
    catalog = (_ROOT / "docs/design/ARKSCOPE_PROVIDER_CATALOG.md").read_text(encoding="utf-8")
    assert "(../history/DATA_SUBSCRIPTION_REASSESSMENT.md)" in catalog
