"""Account display boundaries, with disposable credential/token owners only."""

from dataclasses import replace
import json

from fastapi import HTTPException
import pytest

from src.api.routes import config_routes as routes
from src.auth_drivers import oauth_status
from src.auth_drivers.chatgpt_registration import PLAN_SCOPE
from src.auth_drivers.token_store import StoredTokenRecord
from src.model_credentials import provider_credentials
from tests.test_chatgpt_sign_in import stores, save, load


def official(**changes):
    return StoredTokenRecord(access_token='test-access-secret', refresh_token='test-refresh-secret',
        metadata={'protocol': 'siwc_v1', 'client_id': 'test-issued-client', 'subject': 'test-subject',
                  'host_id': 'test-private-host', 'id_token': 'test-id-secret',
                  'email': 'shared@example.test', 'scopes': [PLAN_SCOPE], **changes})


def inventory(stores):
    return {row.id: row.model_dump() for row in provider_credentials(stores[0],
        token_store=stores[1], observation_store=stores[2])['openai'] if row.id.startswith('local:')}


def test_same_email_registrations_have_distinct_safe_projection(stores):
    first = save(stores, official())
    second = save(stores, official(client_id='test-other-client', subject='test-other-subject'))
    stores[0].update(first, active=True)
    rows = inventory(stores)
    assert rows[first]['oauth_protocol'] == 'siwc_v1'
    assert rows[first]['verified_email'] == rows[second]['verified_email'] == 'shared@example.test'
    assert rows[first]['registration_label'] != rows[second]['registration_label']
    assert rows[first]['active'] and not rows[second]['active']
    assert rows[first]['plan_usage_enabled'] and rows[first]['oauth_signed_in']
    assert all(secret not in json.dumps(rows) for secret in (
        'test-access-secret', 'test-refresh-secret', 'test-private-host', 'test-issued-client',
        'test-id-secret', 'test-subject', 'test-other-subject', 'test-other-client'))


def test_identity_only_is_not_available_for_model_use(stores):
    cid = save(stores, official(scopes=['openid']))
    row = inventory(stores)[cid]
    assert row['oauth_signed_in'] is True
    assert row['plan_usage_enabled'] is False
    assert row['available'] is False
    assert row['can_discover_models'] is False
    with pytest.raises(HTTPException) as error:
        routes.update_credential(cid, routes.CredentialUpdate(active=True), store=stores[0],
            token_store=stores[1], observation_store=stores[2])
    assert error.value.status_code == 409
    assert not stores[0].get(cid).active


def test_official_usage_never_returns_cached_legacy_snapshot(stores, monkeypatch):
    cid = save(stores, official())
    monkeypatch.setattr(oauth_status, 'cached_account_usage', lambda *_: pytest.fail('legacy cache read'))
    result = routes.get_credential_account_usage(cid, store=stores[0], token_store=stores[1],
                                                observation_store=stores[2])
    assert result.snapshot is None
    assert result.sync_status == 'unsupported'
    assert result.sync_error_code == 'official_usage_unverified'


def test_signed_in_registration_requires_signout_before_delete(stores):
    cid = save(stores, official())
    with pytest.raises(HTTPException) as error:
        routes.delete_credential(cid, store=stores[0], token_store=stores[1], observation_store=stores[2])
    assert error.value.status_code == 409
    assert load(stores, cid).access_token == 'test-access-secret'
    stores[1].save(provider='openai', auth_mode='chatgpt_oauth', credential_id=cid,
                   record=replace(load(stores, cid), access_token='', refresh_token=None))
    row = inventory(stores)[cid]
    assert row['oauth_signed_in'] is False
    assert row['registration_label']
    assert routes.delete_credential(cid, store=stores[0], token_store=stores[1],
                                     observation_store=stores[2])['deleted']


def test_legacy_grant_has_no_official_identity_or_plan_claim(stores):
    cid = save(stores, StoredTokenRecord(access_token='legacy-token', metadata={'email': 'unverified@test'}))
    row = inventory(stores)[cid]
    assert row['oauth_protocol'] == 'legacy'
    assert row['verified_email'] is None
    assert row['registration_label'] is None
    assert row['plan_usage_enabled'] is None
    assert row['can_discover_models'] is True
