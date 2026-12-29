"""跨文件夹操作仅回写远端成功的邮件，保留旧 ID 响应。"""

import importlib
from unittest.mock import Mock, patch

import pytest


@pytest.fixture
def mailbox(tmp_path, monkeypatch):
    path = str(tmp_path / 'actions.sqlite')
    monkeypatch.setenv('DATABASE_PATH', path)
    monkeypatch.setenv('SECRET_KEY', 'test-mail-actions')
    web = importlib.import_module('web_outlook_app')
    monkeypatch.setattr(web, 'DATABASE', path)
    monkeypatch.setitem(web.app.config, 'WTF_CSRF_ENABLED', False)
    with web.app.app_context():
        web.init_db()
        db = web.get_db()
        db.execute("INSERT INTO accounts (email, group_id, account_type) VALUES ('test@example.com', 1, 'imap')")
        db.executemany('''INSERT INTO retained_normal_mail_messages
            (account_id, folder, provider_message_id, id_mode) VALUES (1, ?, '7', ?)''',
            [('inbox', 'uid'), ('junkemail', 'uid'), ('inbox', 'graph')])
        db.commit()
        client = web.app.test_client()
        with client.session_transaction() as session:
            session['logged_in'] = True
            session['login_session_version'] = web.get_login_session_version()
        yield web, client, db


def retained(db):
    return {(row['folder'], row['id_mode']): row['is_read']
            for row in db.execute('SELECT * FROM retained_normal_mail_messages').fetchall()}


INBOX = {'id': '7', 'folder': 'inbox', 'id_mode': 'uid'}
JUNK = {**INBOX, 'folder': 'junkemail'}
GRAPH = {**INBOX, 'id_mode': 'graph'}


@pytest.mark.parametrize('action', ['mark-read', 'delete'])
@pytest.mark.parametrize('outcome', ['one', 'partial', 'all', 'none'])
def test_imap_action_updates_only_confirmed_rows(mailbox, action, outcome):
    web, client, db = mailbox
    items = [INBOX] if outcome == 'one' else [INBOX, JUNK]
    successful = {'none': [], 'partial': [INBOX], 'one': [INBOX], 'all': items}[outcome]
    mail = Mock()
    # 删除时第二个文件夹标记成功但 EXPUNGE 失败，不应清理对应缓存。
    mail.expunge.side_effect = [('OK', []), ('NO' if outcome == 'partial' else 'OK', [])]
    stored = [(outcome != 'none', 'uid', []),
              (outcome == 'all' or (action == 'delete' and outcome == 'partial'), 'uid', [])]
    with patch.object(web, 'create_imap_connection', return_value=mail), \
            patch.object(web, 'resolve_imap_folder', return_value=('selected', {})), \
            patch.object(web, 'store_imap_message_flags', side_effect=stored):
        response = client.post('/api/emails/' + action, json={
            'email': 'test@example.com', 'method': 'imap', 'items': items,
        })
    data = response.get_json()
    assert data['success_count'] == len(successful)
    assert data['failed_count'] == len(items) - len(successful)
    expected = {('inbox', 'uid'): 0, ('junkemail', 'uid'): 0, ('inbox', 'graph'): 0}
    for item in successful:
        key = (item['folder'], item['id_mode'])
        if action == 'delete':
            del expected[key]
        else:
            expected[key] = 1
    assert retained(db) == expected
    assert data['successful_items'] == successful
    assert data['deleted_ids' if action == 'delete' else 'updated_ids'] == ['7'] * len(successful)


@pytest.mark.parametrize('action', ['mark-read', 'delete'])
def test_mixed_protocol_results_keep_identity_before_merging(mailbox, action):
    web, client, db = mailbox
    db.execute("UPDATE accounts SET account_type = 'outlook', client_id = 'client' WHERE id = 1")
    db.commit()
    success = {'success': True, 'success_count': 1, 'failed_count': 0, 'updated_ids': ['7']}
    failure = {'success': False, 'success_count': 0, 'failed_count': 1, 'errors': ['mock failure']}
    graph = 'delete_emails_graph' if action == 'delete' else 'mark_emails_read_graph_result'
    imap = 'delete_emails_imap' if action == 'delete' else 'mark_emails_read_imap_batch'
    with patch.object(web, graph, return_value=success), patch.object(web, imap, return_value=failure):
        result = client.post('/api/emails/' + action, json={
            'email': 'test@example.com', 'items': [GRAPH, INBOX],
        }).get_json()
    assert result['successful_items'] == [GRAPH]
    assert result['updated_ids'] == ['7']
    assert retained(db)[('inbox', 'uid')] == 0
    assert retained(db).get(('inbox', 'graph')) == (None if action == 'delete' else 1)
