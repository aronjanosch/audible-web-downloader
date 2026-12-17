"""Passwordless reconnect links: generate, open without login, expire, single-use."""
import time

from test_security import household, _signed_in, _csrf  # noqa: F401  (fixture reuse)


def _fake_oauth(monkeypatch, url='https://amazon.example/oauth?code=1'):
    import routes.reconnect as reconnect

    def start_oauth_login(account_name, locale, sessions_storage, session_id_prefix='', additional_data=None):
        session_id = 'test-reconnect-session'
        sessions_storage[session_id] = {
            'oauth_url': url,
            'account_name': account_name,
            **(additional_data or {}),
        }
        return session_id

    monkeypatch.setattr(reconnect, 'start_oauth_login', start_oauth_login)
    return reconnect


def test_passwordless_reconnect_link_flow(household, monkeypatch):
    from utils.config_manager import get_config_manager
    from utils.db import get_db

    app, client, admin, _ = household
    reconnect = _fake_oauth(monkeypatch)
    reconnect.reconnect_login_sessions.clear()

    _signed_in(client, admin)
    generated = client.post('/api/accounts/alice/generate-reconnect-link', headers=_csrf(client))
    assert generated.status_code == 200
    token = generated.json['reconnect_url'].rsplit('/', 1)[1]
    manager = get_config_manager()
    account = manager.get_account('alice')
    assert account['pending_reconnect_token'] == token
    assert account['pending_reconnect_expires'] > time.time() + 6 * 86400

    # The recipient is not logged in and does not need a household account.
    client.post('/logout', headers=_csrf(client))
    landing = client.get(f'/reconnect/{token}')
    assert landing.status_code == 302
    assert landing.headers['Location'].endswith(f'/reconnect/{token}/login/test-reconnect-session')
    page = client.get(landing.headers['Location'])
    assert page.status_code == 200
    assert 'No app account is needed' in page.get_data(as_text=True)
    assert 'alice' in page.get_data(as_text=True)
    oauth = client.get(f'/reconnect/{token}/oauth-url/test-reconnect-session')
    assert oauth.status_code == 200 and oauth.json['oauth_url'].startswith('https://amazon.example/')

    # Successful OAuth consumes the link.
    monkeypatch.setattr(
        'routes.reconnect.check_oauth_status',
        lambda **kwargs: ({'success': True, 'message': 'Login successful!', 'redirect': '/reconnect/success'}, 200),
    )
    status = client.get(f'/reconnect/{token}/status/test-reconnect-session')
    assert status.status_code == 200 and status.json['success'] is True
    assert status.json['account_name'] == 'alice'
    account = manager.get_account('alice')
    assert 'pending_reconnect_token' not in account
    assert client.get(f'/reconnect/{token}').status_code == 403
    assert client.get('/reconnect/success').status_code == 200

    # The token is cleared in the DB as well.
    row = get_db().execute(
        "SELECT pending_reconnect_token, pending_reconnect_expires FROM accounts WHERE name='alice'"
    ).fetchone()
    assert row['pending_reconnect_token'] is None and row['pending_reconnect_expires'] is None


def test_reconnect_link_expiry_revoke_and_admin_only(household):
    from utils.config_manager import get_config_manager
    from utils.db import get_db

    app, client, admin, alice = household
    _signed_in(client, alice)
    assert client.post('/api/accounts/bob/generate-reconnect-link', headers=_csrf(client)).status_code == 403

    _signed_in(client, admin)
    generated = client.post('/api/accounts/bob/generate-reconnect-link', headers=_csrf(client))
    token = generated.json['reconnect_url'].rsplit('/', 1)[1]

    # Expired links are rejected even while the token is still stored.
    get_db().execute(
        "UPDATE accounts SET pending_reconnect_expires=? WHERE name='bob'",
        (time.time() - 1,),
    )
    get_db().commit()
    assert client.get(f'/reconnect/{token}').status_code == 403

    generated = client.post('/api/accounts/bob/generate-reconnect-link', headers=_csrf(client))
    token = generated.json['reconnect_url'].rsplit('/', 1)[1]
    revoked = client.post('/api/accounts/bob/revoke-reconnect-link', headers=_csrf(client))
    assert revoked.status_code == 200
    assert 'pending_reconnect_token' not in get_config_manager().get_account('bob')
    assert client.get(f'/reconnect/{token}').status_code == 403
    assert client.get('/reconnect/not-a-real-token').status_code == 403
