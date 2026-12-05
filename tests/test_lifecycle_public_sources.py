import pytest

from src.lifecycle_public_sources import SourceReadError, canonical_source_url


@pytest.mark.parametrize("url", [
    "http://example.com", "file:///etc/passwd", "https://u:p@example.com",
    "https://example.com:8443/a", "https://localhost/a", "https://127.0.0.1",
    "https://[::1]", "https://169.254.169.254/latest/meta-data",
    "https://example.com\\@127.0.0.1/", "https://example.com/\nnotice",
    "https://example.com/\tnotice", "https://exa mple.com",
    "https://example.com/%0d%0aInjected:yes", "https://[::ffff:127.0.0.1]",
    "https://example.com/\ud800",
])
def test_unsafe_stored_source_url_is_rejected(url):
    with pytest.raises(SourceReadError, match="unsafe_source_url"):
        canonical_source_url(url)
