"""Passwordless, expiring links that let an Audible account owner reconnect their account.

The admin generates a one-time link for an account and sends it to the person who owns
that Audible login. Opening the link starts the normal Audible OAuth flow and replaces
the stored device registration, without creating a household login or password.
"""

import secrets
import time
from functools import wraps

from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for
from audible.localization import Locale, search_template

from utils.account_manager import get_account_or_404
from utils.config_manager import get_config_manager
from utils.db import get_db
from utils.errors import success_response
from utils.oauth_flow import check_oauth_status, handle_oauth_callback, start_oauth_login

reconnect_bp = Blueprint('reconnect', __name__)

RECONNECT_TOKEN_TTL_SECONDS = 7 * 24 * 3600
reconnect_login_sessions = {}


def _valid_reconnect_account(token):
    if not token:
        return None
    row = get_db().execute(
        "SELECT name, region, pending_reconnect_expires FROM accounts "
        "WHERE pending_reconnect_token=?",
        (token,),
    ).fetchone()
    if row is None:
        return None
    expires = row['pending_reconnect_expires']
    if expires is None or float(expires) < time.time():
        return None
    return row


def _with_reconnect_token(view):
    @wraps(view)
    def wrapped(token, *args, **kwargs):
        account = _valid_reconnect_account(token)
        if account is None:
            return render_template('reconnect/invalid.html'), 403
        return view(token, account, *args, **kwargs)
    return wrapped


@reconnect_bp.route('/api/accounts/<account_name>/generate-reconnect-link', methods=['POST'])
def generate_reconnect_link(account_name):
    """Create/replace a passwordless reconnect link for one account (admin only)."""
    get_account_or_404(account_name)
    token = secrets.token_urlsafe(32)
    expires = time.time() + RECONNECT_TOKEN_TTL_SECONDS
    get_config_manager().update_account(account_name, {
        'pending_reconnect_token': token,
        'pending_reconnect_expires': expires,
    })
    reconnect_url = request.url_root.rstrip('/') + url_for('reconnect.reconnect_landing', token=token)
    return success_response({
        'reconnect_url': reconnect_url,
        'expires_at': expires,
    }, message='Reconnect link generated')


@reconnect_bp.route('/api/accounts/<account_name>/revoke-reconnect-link', methods=['POST'])
def revoke_reconnect_link(account_name):
    """Invalidate an account's current reconnect link (admin only)."""
    get_account_or_404(account_name)
    get_config_manager().update_account(account_name, {
        'pending_reconnect_token': None,
        'pending_reconnect_expires': None,
    })
    return success_response(message='Reconnect link revoked')


@reconnect_bp.route('/reconnect/<token>')
@_with_reconnect_token
def reconnect_landing(token, account):
    """Validate the link and start Audible OAuth without requiring an app login."""
    template = search_template('country_code', account['region'])
    if not template:
        return render_template('reconnect/invalid.html'), 403
    loc = Locale(**template)
    session_id = start_oauth_login(
        account_name=account['name'],
        locale=loc,
        sessions_storage=reconnect_login_sessions,
        session_id_prefix='reconnect_',
        additional_data={'token': token},
    )
    return redirect(url_for('reconnect.reconnect_login_page', token=token, session_id=session_id))


@reconnect_bp.route('/reconnect/<token>/login/<session_id>')
@_with_reconnect_token
def reconnect_login_page(token, account, session_id):
    session_data = reconnect_login_sessions.get(session_id)
    if session_data is None:
        return render_template('reconnect/invalid.html'), 404
    if session_data.get('token') != token or session_data.get('account_name') != account['name']:
        return render_template('reconnect/invalid.html'), 403
    return render_template(
        'reconnect/login.html',
        token=token,
        session_id=session_id,
        account_name=account['name'],
        oauth_url=session_data.get('oauth_url', ''),
    )


@reconnect_bp.route('/reconnect/<token>/oauth-url/<session_id>')
@_with_reconnect_token
def reconnect_oauth_url(token, account, session_id):
    session_data = reconnect_login_sessions.get(session_id)
    if session_data is None or session_data.get('token') != token:
        return jsonify({'error': 'Login session not found'}), 404
    oauth_url = session_data.get('oauth_url')
    if not oauth_url:
        return jsonify({'status': 'pending'}), 202
    return jsonify({'oauth_url': oauth_url})


@reconnect_bp.route('/reconnect/<token>/callback/<session_id>', methods=['POST'])
@_with_reconnect_token
def reconnect_callback(token, account, session_id):
    session_data = reconnect_login_sessions.get(session_id)
    if session_data is None:
        return jsonify({'error': 'Login session not found'}), 404
    if session_data.get('token') != token or session_data.get('account_name') != account['name']:
        return jsonify({'error': 'Invalid token'}), 403
    data = request.get_json(silent=True) or {}
    success, error, code = handle_oauth_callback(
        session_id=session_id,
        response_url=data.get('response_url'),
        sessions_storage=reconnect_login_sessions,
        token=token,
    )
    if not success:
        return jsonify({'error': error}), code
    return jsonify({'success': True, 'message': 'Processing login...'}), code


@reconnect_bp.route('/reconnect/<token>/status/<session_id>')
@_with_reconnect_token
def reconnect_status(token, account, session_id):
    if session_id not in reconnect_login_sessions:
        return jsonify({'error': 'Login session not found'}), 404
    response, code = check_oauth_status(
        session_id=session_id,
        sessions_storage=reconnect_login_sessions,
        success_redirect=url_for('reconnect.reconnect_success'),
        token=token,
    )
    if response.get('success'):
        response['account_name'] = account['name']
        session['reconnect_success'] = account['name']
        get_config_manager().update_account(account['name'], {
            'pending_reconnect_token': None,
            'pending_reconnect_expires': None,
        })
    return jsonify(response), code


@reconnect_bp.route('/reconnect/success')
def reconnect_success():
    account_name = session.pop('reconnect_success', None)
    if not account_name:
        return render_template('reconnect/invalid.html'), 403
    return render_template('reconnect/success.html', account_name=account_name)
