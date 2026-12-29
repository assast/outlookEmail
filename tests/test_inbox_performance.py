"""Regression coverage for inbox queries and the first page payload."""

import importlib
import json
import os
import re
from pathlib import Path
from shutil import copytree
from unittest.mock import patch

import pytest


@pytest.fixture
def inbox(tmp_path, monkeypatch):
    path = str(tmp_path / 'inbox.sqlite')
    monkeypatch.setenv('DATABASE_PATH', path)
    monkeypatch.setenv('SECRET_KEY', os.environ.get('SECRET_KEY', 'test-inbox-secret'))
    web = importlib.import_module('web_outlook_app')
    monkeypatch.setattr(web, 'DATABASE', path)
    monkeypatch.setitem(web.app.config, 'TESTING', True)
    with web.app.app_context():
        web.init_db()
        client = web.app.test_client()
        with client.session_transaction() as session:
            session['logged_in'] = True
            session['login_session_version'] = web.get_login_session_version()
        yield web, client, web.get_db()


def test_group_counts_and_sibling_order_use_constant_queries(inbox):
    web, client, db = inbox
    parent = web.add_group('parent')
    first = web.add_group('first', parent_id=parent)
    second = web.add_group('second', parent_id=parent)
    leaf = web.add_group('leaf', parent_id=second)
    db.executemany('INSERT INTO accounts (email, group_id) VALUES (?, ?)',
                   [('one@example.com', parent), ('two@example.com', leaf)])
    db.execute("INSERT INTO temp_emails (email) VALUES ('temp@example.com')")
    db.commit()
    queries = []
    db.set_trace_callback(queries.append)
    payload = client.get('/api/groups').get_json()
    db.set_trace_callback(None)
    groups = {g['id']: g for g in payload['groups']}
    assert groups[parent]['account_count'] == 1
    assert groups[parent]['descendant_account_count'] == 2
    assert groups[second]['descendant_account_count'] == 1
    assert groups[first]['descendant_account_count'] == 0
    assert groups[first]['sort_position'] == 1
    assert groups[second]['sort_position'] == 2
    assert groups[web.DEFAULT_GROUP_ID]['sort_position'] is None
    temp = payload['groups'][0]
    assert temp['name'] == '临时邮箱'
    assert temp['sort_position'] is None
    assert temp['account_count'] == temp['descendant_account_count'] == 1
    assert len([q for q in queries if q.strip().upper().startswith('SELECT')]) <= 4


@pytest.mark.parametrize('url', ['/api/accounts', '/api/accounts/search?q=example'])
def test_account_summaries_match_full_records_without_decrypting_or_querying_per_row(inbox, url):
    web, client, db = inbox
    db.executemany('''INSERT INTO accounts (email, password, refresh_token, client_id, group_id,
                         refresh_token_expires_at, graph_token_scope, proxy_url)
                      VALUES (?, ?, ?, 'client-123456', 1, '2020-01-01', 'auto', ?)''', [
        (f'{i}@example.com', web.encrypt_data('test-password'),
         web.encrypt_data(f'test-token-{i}') if i else '', 'https://example.com' if i else '')
        for i in range(12)
    ])
    db.execute("INSERT INTO account_aliases (account_id, alias_email) VALUES (1, 'alias@example.com')")
    db.commit()
    expected = [web.serialize_account_summary(a, {}) for a in web.load_accounts()]
    with patch.object(web, 'decrypt_data', wraps=web.decrypt_data) as decrypt, \
         patch.object(web, 'get_refresh_token_expiry_window_days', wraps=web.get_refresh_token_expiry_window_days) as window:
        payload = client.get(url + ('&' if '?' in url else '?') + 'sort_by=created_at&sort_order=desc').get_json()
    assert payload['accounts'] == expected
    assert window.call_count == 1
    decrypt.assert_not_called()
    assert web.load_accounts()[0]['password'] == 'test-password'


def test_inbox_boot_configuration_is_an_explicit_allowlist(inbox):
    web, client, db = inbox
    web.set_setting('show_project_management', 'true')
    web.set_setting('app_timezone', 'UTC')
    web.set_setting('smtp_password', 'do-not-include-this-setting')
    html = client.get('/').get_data(as_text=True)
    assert 'do-not-include-this-setting' not in html
    settings = json.loads(re.search(r'preferences: (\{[^\n]+\})', html)[1])
    assert set(settings) == {'app_timezone', 'show_account_created_at', 'show_account_sort_order',
                             'show_group_id', 'show_project_management', 'normal_mail_local_retention_enabled'}
    assert settings['app_timezone'] == 'UTC'
    assert settings['show_project_management'] == 'true'
    assert settings['normal_mail_local_retention_enabled'] == 'false'


def test_asset_hashes_reuse_unchanged_files_and_invalidate_independently(inbox, tmp_path, monkeypatch):
    web, client, _ = inbox
    static = tmp_path / 'static'
    copytree(web.app.static_folder, static)
    monkeypatch.setattr(web.app, 'static_folder', str(static))

    def versions():
        html = client.get('/').get_data(as_text=True)
        return dict(re.findall(r'(?:src|href)="(/[^"?]+)\?v=([a-f0-9]+)"', html))

    first = versions()
    changed = static / 'js/index/13-projects.js'
    changed.write_text(changed.read_text() + '\n// version B')
    second = versions()
    assert {url for url in first if second[url] != first[url]} == {'/static/js/index/13-projects.js'}
    with patch.object(Path, 'open', side_effect=AssertionError('unchanged script was read again')):
        assert web.compute_static_assets_hash(('js/index/13-projects.js',)) == second['/static/js/index/13-projects.js']


@pytest.mark.parametrize('endpoint', ['/api/accounts', '/api/accounts/search'])
def test_account_page_and_total_share_one_subtree_lookup(inbox, endpoint):
    web, client, db = inbox
    root = web.add_group('root')
    parent = web.add_group('parent', parent_id=root)
    leaf = web.add_group('leaf', parent_id=parent)
    db.executemany('INSERT INTO accounts (email, group_id) VALUES (?, ?)', [
        ('a@example.com', root), ('b@example.com', leaf), ('other@example.com', 1),
    ])
    db.commit()

    def measure():
        queries = []
        db.set_trace_callback(queries.append)
        try:
            response = client.get(endpoint, query_string={
                'q': 'example', 'group_id': root, 'limit': 1, 'offset': 1,
                'sort_by': 'email', 'sort_order': 'asc',
            }).get_json()
        finally:
            db.set_trace_callback(None)
        assert response['total'] == 2 and response['has_more'] is False
        assert [a['email'] for a in response['accounts']] == ['b@example.com']
        return [q for q in queries if q.strip().upper().startswith(('SELECT', 'WITH'))]

    before = measure()
    db.executemany('INSERT INTO groups (name, parent_id, level) VALUES (?, ?, 2)',
                   [(f'child-{n}', root) for n in range(100)])
    db.commit()
    after = measure()
    assert len(after) == len(before)
    assert sum('from groups' in q.lower() for q in after) == 1
    web.set_setting('external_api_key', 'mock-key')
    external = client.get('/api/external/accounts', query_string={'group_id': root},
                          headers={'X-API-Key': 'mock-key'}).get_json()
    assert [a['email'] for a in external['accounts']] == ['a@example.com']


def test_first_page_binds_csrf_to_session_before_parallel_requests(inbox, monkeypatch):
    web, client, _ = inbox
    monkeypatch.setitem(web.app.config, 'WTF_CSRF_ENABLED', True)
    with client.session_transaction() as session:
        session.permanent = True
    html = client.get('/').get_data(as_text=True)
    with client.session_transaction() as session:
        assert session.get('csrf_token')
    token = json.loads(re.search(r'csrfToken: ("[^"]+")', html)[1])
    client.get('/api/groups')
    # 受保护的无效业务请求可验证令牌，不需要真实邮箱。
    response = client.post('/api/emails/mark-read', json={}, headers={'X-CSRFToken': token})
    assert response.status_code == 200
    assert response.get_json()['error'] == '参数不完整'
    assert client.post('/api/emails/mark-read', json={}).status_code == 400
