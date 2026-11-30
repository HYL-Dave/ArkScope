"""Layering contracts use synthetic suites, never providers or real browsers."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import textwrap

import pytest

from tests import pytest_policy as policy


ROOT = Path(__file__).resolve().parents[1]


def test_classification_uses_exact_paths_and_names_not_substrings():
    assert policy.extended_category("test_sa_article_review_full_batch_scale.py", "test_any") == "scale"
    assert policy.extended_category("nested/test_sa_article_review_full_batch_scale.py", "test_any") is None
    assert policy.extended_category("test_new_trial_browser_scale.py", "test_tools_dev") is None
    assert policy.extended_category("test_sa_article_review_semantics.py", "test_new_product_case") is None


def test_mixed_codec_and_workflow_keep_product_guards_default():
    assert policy.extended_category("test_sa_article_review_compact.py", "test_legal_answers_round_trip") == "trial"
    assert policy.extended_category(
        "test_sa_article_review_compact.py", "test_bad_compact_answer_cannot_bypass_original_validation",
    ) is None
    assert policy.extended_category(
        "test_sa_article_review_workflow.py",
        "test_image_publication_failure_keeps_real_owner_queries_and_other_batches_usable",
    ) is None


@pytest.mark.parametrize("arguments,summary,ran_fixture", [
    ([], ("3 passed", "8 skipped"), False),
    (["--run-extended"], ("8 passed", "3 skipped"), True),
    (["-m", "extended"], ("7 skipped", "4 deselected"), False),
    (["--run-extended", "-m", "extended"], ("5 passed", "2 skipped", "4 deselected"), True),
    (["tests/test_sa_article_review_full_batch_scale.py"], ("1 skipped",), False),
    (["--run-extended", "tests/test_sa_article_review_full_batch_scale.py"], ("1 passed",), True),
])
def test_collection_skip_and_reenable_preserve_parameters_and_consent(tmp_path, arguments, summary, ran_fixture):
    def write(name, content):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content), encoding="utf-8")

    write("conftest.py", """
        from pathlib import Path
        import pytest
        from tests import pytest_policy as policy

        policy.TEST_ROOT = Path(__file__).parent / "tests"
        pytest_addoption = policy.pytest_addoption
        pytest_configure = policy.pytest_configure
        pytest_collection_modifyitems = policy.pytest_collection_modifyitems

        @pytest.fixture
        def extended_fixture():
            Path("extended-fixture-ran").touch()
    """)
    write("tests/test_sa_article_review_unbounded_text.py", """
        import pytest

        @pytest.mark.parametrize("value", [1, 2], ids=["plain", "nested[parameter]"])
        def test_new_versions_and_prompt_request_bounds_remove_old_limits(value, extended_fixture):
            assert value in (1, 2)

        @pytest.mark.parametrize("value", [1, 2])
        def test_removing_text_cap_does_not_relax_nonempty_strict_type(value):
            assert value in (1, 2)

        def test_new_product_case():
            assert "tools/dev"  # A textual reference is not a layering rule.
    """)
    write("tests/test_sa_article_review_full_batch_scale.py", """
        def test_full_hundred_articles_repaired_state_scan_and_backup(extended_fixture):
            pass
    """)
    write("tests/test_explicit.py", """
        import pytest

        @pytest.mark.extended(reason="synthetic explicit case")
        @pytest.mark.parametrize("value", [1, 2])
        def test_explicit(value, extended_fixture):
            assert value in (1, 2)

        @pytest.mark.extended(reason="synthetic live case")
        @pytest.mark.skip(reason="live consent still required")
        def test_live_gate():
            pytest.fail("live consent gate was removed")

        @pytest.mark.skip(reason="unrelated skip still required")
        def test_unrelated_skip():
            pytest.fail("unrelated skip was removed")
    """)
    write("tests/test_sa_acquisition_browser.py", """
        import os
        import pytest

        @pytest.mark.skipif(os.environ.get("ARKSCOPE_BROWSER_ACCEPTANCE") != "1",
                            reason="browser consent still required")
        def test_installed_browsers_share_durable_acquisition():
            pytest.fail("browser consent gate was removed")
    """)
    selected = [] if any(arg.startswith("tests/") for arg in arguments) else ["tests"]
    child = subprocess.run(
        [sys.executable, "-B", "-m", "pytest", "-q", "-rs", "--strict-markers",
         "-p", "no:cacheprovider", "--rootdir", str(tmp_path), "--confcutdir", str(tmp_path),
         *selected, *arguments],
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
             "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1",
             "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
        capture_output=True, text=True, timeout=30,
    )
    output = child.stdout + child.stderr
    assert child.returncode == 0, output
    for fragment in summary:
        assert fragment in output, output
    assert (tmp_path / "extended-fixture-ran").exists() is ran_fixture
    if "--run-extended" not in arguments:
        assert "extended:" in output and "--run-extended" in output, output
    elif not any(arg.startswith("tests/") for arg in arguments):
        assert "live consent still required" in output, output
        assert "browser consent still required" in output, output
