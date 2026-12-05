"""C15 retirement boundaries, separate from retained schema and data."""

from importlib.util import find_spec

import pytest


@pytest.mark.parametrize("module", (
    "src.security_lifecycle_listing_migration",
    "src.security_lifecycle_provider_migration",
))
def test_obsolete_converter_is_absent_without_forwarding_module(module):
    assert find_spec(module) is None
