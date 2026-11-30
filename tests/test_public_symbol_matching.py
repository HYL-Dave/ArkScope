from unittest.mock import Mock

from src.sa_native_host import _handle_check_detail_cache


def test_exact_article_wins_over_compound_or_other_share_class():
    backend = Mock(get_sa_pick_detail=Mock(return_value=None))
    picks = [{"symbol": "QZQ.A"}]
    articles = [{"ticker": "QZQ.AQZQ.A", "url": "compound"}, {"ticker": "QZQ.B", "url": "other"}]
    assert _handle_check_detail_cache(backend, picks, articles)["no_article"] == ["QZQ.A"]
    articles.append({"ticker": "QZQ.A", "url": "exact"})
    assert _handle_check_detail_cache(backend, picks, articles)["need_detail"][0]["article_url"] == "exact"
