"""The SA review timeout changes without rewriting other task settings."""

from src.fixed_task_runtime_config import FixedTaskRuntimeStore, resolve_all_fixed_task_runtime


def test_review_only_default_is_1800(tmp_path, monkeypatch):
    for name in ('SA_ARTICLE_CLASSIFICATION', 'CARD_SYNTHESIS', 'CARD_TRANSLATION'):
        monkeypatch.delenv('ARKSCOPE_' + name + '_TIMEOUT_S', raising=False)
    store = FixedTaskRuntimeStore(tmp_path / 'profile.db')
    settings = resolve_all_fixed_task_runtime(store=store)
    assert settings['sa_article_classification'].model_timeout_s == 1800
    assert settings['sa_article_classification'].source == 'default'
    assert settings['card_synthesis'].model_timeout_s == 900
    assert settings['card_translation'].model_timeout_s == 900
    assert not store.get_all()
    store.set_many({'sa_article_classification': 700})
    assert resolve_all_fixed_task_runtime(store=store)['sa_article_classification'].model_timeout_s == 700
    monkeypatch.setenv('ARKSCOPE_SA_ARTICLE_CLASSIFICATION_TIMEOUT_S', '1800')
    effective = resolve_all_fixed_task_runtime(store=store)['sa_article_classification']
    assert effective.model_timeout_s == 1800 and effective.source == 'env'
    assert store.get_all()['sa_article_classification'].model_timeout_s == 700
