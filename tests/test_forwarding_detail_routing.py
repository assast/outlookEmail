"""Forwarded mail detail must be fetched with the protocol that listed it (issue #125)."""

import importlib
import os
import tempfile
from contextlib import ExitStack
from unittest.mock import patch


_import_directory = tempfile.TemporaryDirectory(prefix='outlookEmail-forward-routing-import-')
with patch.dict(os.environ, {
    'SECRET_KEY': os.environ.get('SECRET_KEY', 'forward-routing-test'),
    'DATABASE_PATH': os.path.join(_import_directory.name, 'import.db'),
    'WERKZEUG_RUN_MAIN': 'false',
}):
    web = importlib.import_module('web_outlook_app')


OUTLOOK_ACCOUNT = {
    'id': 1,
    'email': 'outlook@example.com',
    'account_type': 'outlook',
    'client_id': 'client-id',
    'refresh_token': 'refresh-token',
}
IMAP_MESSAGE_ID = 'imap:777:123456'
GRAPH_MESSAGE_ID = 'AAMkAGI2ExampleMessageId'


def imap_detail_payload(message_id=IMAP_MESSAGE_ID):
    return {
        'success': True,
        'email': {
            'id': message_id,
            'subject': 'IMAP 详情主题',
            'from': 'imap-sender@example.com',
            'to': 'recipient@example.com',
            'cc': '',
            'date': '2026-12-14T01:00:00Z',
            'body': '<p>IMAP 正文</p>',
            'body_type': 'html',
        },
    }


def graph_detail_payload(message_id=GRAPH_MESSAGE_ID):
    return {
        'id': message_id,
        'subject': 'Graph 详情主题',
        'from': {'emailAddress': {'address': 'graph-sender@example.com'}},
        'toRecipients': [{'emailAddress': {'address': 'recipient@example.com'}}],
        'ccRecipients': [],
        'receivedDateTime': '2026-12-14T02:00:00Z',
        'body': {'contentType': 'html', 'content': '<p>Graph 正文</p>'},
    }


def proxy_patches(proxy_url='', failover_urls=()):
    stack = ExitStack()
    stack.enter_context(patch.object(web, 'get_account_proxy_url', return_value=proxy_url))
    stack.enter_context(patch.object(web, 'get_account_proxy_failover_urls', return_value=list(failover_urls)))
    return stack


def scheduler_detail_call(account, item):
    """复现调度器读取单条候选详情时的调用方式。"""
    return web.fetch_forward_detail(
        account,
        item.get('id'),
        item.get('folder', 'inbox'),
        request_method=item.get('_request_method', ''),
        id_mode=item.get('id_mode', ''),
        imap_server=item.get('_imap_server', ''),
    )


def test_outlook_imap_candidate_uses_oauth_imap_detail():
    list_result = {
        'success': True,
        'request_method': 'imap',
        'imap_server': web.IMAP_SERVER_NEW,
        'emails': [{'id': IMAP_MESSAGE_ID, 'id_mode': 'uid', 'folder': 'inbox'}],
    }
    with proxy_patches(), \
            patch.object(web, 'fetch_account_folder_emails', return_value=list_result), \
            patch.object(web, 'get_email_detail_graph') as graph_mock, \
            patch.object(web, 'get_email_detail_imap_result', return_value=imap_detail_payload()) as imap_mock:
        candidates = web.fetch_forward_candidates(OUTLOOK_ACCOUNT)
        assert candidates['success']
        assert candidates['request_method'] == 'imap'
        assert candidates['imap_server'] == web.IMAP_SERVER_NEW
        item = candidates['emails'][0]
        assert item['_request_method'] == 'imap'
        assert item['_imap_server'] == web.IMAP_SERVER_NEW
        detail = scheduler_detail_call(OUTLOOK_ACCOUNT, item)

    graph_mock.assert_not_called()
    imap_mock.assert_called_once_with(
        'outlook@example.com', 'client-id', 'refresh-token',
        IMAP_MESSAGE_ID, 'inbox', '', [],
        preferred_id_mode='uid', strict_id_mode=True, account_record=OUTLOOK_ACCOUNT,
        server=web.IMAP_SERVER_NEW,
    )
    assert detail['subject'] == 'IMAP 详情主题'
    assert detail['body_type'] == 'html'


def test_outlook_graph_fallback_to_imap_routes_detail_to_imap():
    raw_imap_emails = [{
        'id': IMAP_MESSAGE_ID,
        'id_mode': 'uid',
        'subject': '回退列表主题',
        'from': 'imap-sender@example.com',
        'to': 'recipient@example.com',
        'date': '2026-12-14T01:00:00Z',
    }]
    account = {**OUTLOOK_ACCOUNT, 'authorization_type': ''}  # 首选 Graph，列表阶段回退到 IMAP
    with proxy_patches(), \
            patch.object(web, 'get_emails_graph', return_value={'success': False, 'error': 'graph unavailable'}), \
            patch.object(web, 'get_emails_imap_with_server', return_value={
                'success': True, 'emails': raw_imap_emails, 'has_more': False,
            }) as imap_list_mock, \
            patch.object(web, 'record_outlook_mail_channel'), \
            patch.object(web, 'get_email_detail_graph') as graph_mock, \
            patch.object(web, 'get_email_detail_imap_result', return_value=imap_detail_payload()) as imap_mock:
        candidates = web.fetch_forward_candidates(account)
        assert candidates['request_method'] == 'imap'
        assert candidates['imap_server'] == web.IMAP_SERVER_NEW
        detail = scheduler_detail_call(account, candidates['emails'][0])

    assert imap_list_mock.call_count == 1
    graph_mock.assert_not_called()
    imap_mock.assert_called_once()
    assert imap_mock.call_args.args[3] == IMAP_MESSAGE_ID
    assert imap_mock.call_args.kwargs['server'] == web.IMAP_SERVER_NEW
    assert detail['subject'] == 'IMAP 详情主题'


def test_outlook_imap_detail_uses_old_server_when_listing_fell_back_to_old():
    raw_imap_emails = [{
        'id': IMAP_MESSAGE_ID,
        'id_mode': 'uid',
        'subject': '旧服务器列表主题',
        'from': 'imap-sender@example.com',
        'to': 'recipient@example.com',
        'date': '2026-12-14T01:00:00Z',
    }]

    def imap_list(_account, _client_id, _refresh_token, _folder, _skip, _top, server, *_args, **_kwargs):
        if server == web.IMAP_SERVER_NEW:
            return {'success': False, 'error': 'new server unavailable'}
        return {'success': True, 'emails': raw_imap_emails, 'has_more': False}

    account = {**OUTLOOK_ACCOUNT, 'authorization_type': 'imap'}
    with proxy_patches(), \
            patch.object(web, 'get_emails_graph') as graph_list_mock, \
            patch.object(web, 'get_emails_imap_with_server', side_effect=imap_list) as imap_list_mock, \
            patch.object(web, 'record_outlook_mail_channel'), \
            patch.object(web, 'get_email_detail_graph') as graph_mock, \
            patch.object(web, 'get_email_detail_imap_result', return_value=imap_detail_payload()) as imap_mock:
        candidates = web.fetch_forward_candidates(account)
        item = candidates['emails'][0]
        detail = scheduler_detail_call(account, item)

    graph_list_mock.assert_not_called()
    assert imap_list_mock.call_count == 2
    assert candidates['request_method'] == 'imap'
    assert candidates['imap_server'] == web.IMAP_SERVER_OLD
    assert item['_imap_server'] == web.IMAP_SERVER_OLD
    graph_mock.assert_not_called()
    imap_mock.assert_called_once()
    assert imap_mock.call_args.kwargs['server'] == web.IMAP_SERVER_OLD
    assert detail['subject'] == 'IMAP 详情主题'


def test_outlook_graph_candidate_keeps_graph_detail():
    list_result = {
        'success': True,
        'request_method': 'graph',
        'emails': [{'id': GRAPH_MESSAGE_ID, 'id_mode': 'graph', 'folder': 'inbox'}],
    }
    with proxy_patches(proxy_url='http://proxy', failover_urls=['http://fallback']), \
            patch.object(web, 'fetch_account_folder_emails', return_value=list_result), \
            patch.object(web, 'get_email_detail_graph', return_value=graph_detail_payload()) as graph_mock, \
            patch.object(web, 'get_email_detail_imap_result') as oauth_imap_mock, \
            patch.object(web, 'get_email_detail_imap_generic_result') as generic_imap_mock:
        candidates = web.fetch_forward_candidates(OUTLOOK_ACCOUNT)
        assert candidates['request_method'] == 'graph'
        detail = scheduler_detail_call(OUTLOOK_ACCOUNT, candidates['emails'][0])

    oauth_imap_mock.assert_not_called()
    generic_imap_mock.assert_not_called()
    graph_mock.assert_called_once_with(
        'client-id', 'refresh-token', GRAPH_MESSAGE_ID,
        'http://proxy', ['http://fallback'],
    )
    assert detail['subject'] == 'Graph 详情主题'
    assert detail['from'] == 'graph-sender@example.com'
    assert detail['to'] == 'recipient@example.com'
    assert detail['body_type'] == 'html'


def test_generic_imap_account_keeps_generic_imap_detail():
    account = {
        'id': 2,
        'email': 'imap@example.com',
        'account_type': 'imap',
        'imap_host': 'imap.example.com',
        'imap_port': 993,
        'imap_password': 'imap-password',
        'provider': 'custom',
    }
    list_result = {
        'success': True,
        'request_method': 'imap',
        'emails': [{'id': 'imap:99:42', 'id_mode': 'uid', 'folder': 'inbox'}],
    }
    with proxy_patches(proxy_url='http://proxy'), \
            patch.object(web, 'fetch_account_folder_emails', return_value=list_result), \
            patch.object(web, 'get_email_detail_imap_generic_result', return_value=imap_detail_payload('imap:99:42')) as generic_mock, \
            patch.object(web, 'get_email_detail_imap_result') as oauth_imap_mock, \
            patch.object(web, 'get_email_detail_graph') as graph_mock:
        candidates = web.fetch_forward_candidates(account)
        detail = scheduler_detail_call(account, candidates['emails'][0])

    oauth_imap_mock.assert_not_called()
    graph_mock.assert_not_called()
    generic_mock.assert_called_once_with(
        'imap@example.com', 'imap-password', 'imap.example.com', 993,
        'imap:99:42', 'inbox', 'custom', 'http://proxy',
    )
    assert detail['id'] == 'imap:99:42'


def test_outlook_imap_detail_failure_returns_none_without_graph_fallback():
    with proxy_patches(), \
            patch.object(web, 'get_email_detail_imap_result', return_value={
                'success': False, 'error': {'message': '获取邮件详情失败'},
            }) as imap_mock, \
            patch.object(web, 'get_email_detail_graph') as graph_mock:
        detail = web.fetch_forward_detail(
            OUTLOOK_ACCOUNT, IMAP_MESSAGE_ID, 'inbox', request_method='imap', id_mode='uid',
        )

    assert detail is None
    graph_mock.assert_not_called()
    imap_mock.assert_called_once()


def test_detail_routing_falls_back_to_item_id_mode_and_defaults_to_graph():
    with proxy_patches(), \
            patch.object(web, 'get_email_detail_imap_result', return_value=imap_detail_payload()) as imap_mock, \
            patch.object(web, 'get_email_detail_graph', return_value=graph_detail_payload()) as graph_mock:
        imap_detail = web.fetch_forward_detail(OUTLOOK_ACCOUNT, IMAP_MESSAGE_ID, 'inbox', id_mode='uid')
        graph_detail = web.fetch_forward_detail(OUTLOOK_ACCOUNT, GRAPH_MESSAGE_ID, 'inbox')

    imap_mock.assert_called_once()
    graph_mock.assert_called_once()
    assert imap_detail['subject'] == 'IMAP 详情主题'
    assert graph_detail['subject'] == 'Graph 详情主题'


def test_sequence_id_mode_is_not_routed_to_imap_detail():
    with proxy_patches(), \
            patch.object(web, 'get_email_detail_imap_result') as imap_mock, \
            patch.object(web, 'get_email_detail_graph', return_value=graph_detail_payload()) as graph_mock:
        web.fetch_forward_detail(OUTLOOK_ACCOUNT, '123', 'inbox', id_mode='sequence')

    imap_mock.assert_not_called()
    graph_mock.assert_called_once()


def test_process_forwarding_account_uses_imap_detail_for_outlook_imap_listing(tmp_path, monkeypatch):
    monkeypatch.setattr(web, 'DATABASE', str(tmp_path / 'forwarding.db'))
    monkeypatch.setitem(web.app.config, 'TESTING', True)
    with web.app.app_context():
        web.init_db()
        db = web.get_db()
        cursor = db.execute(
            "INSERT INTO accounts (email, account_type, client_id, refresh_token, forward_enabled) "
            "VALUES (?, 'outlook', ?, ?, 1)",
            ('outlook@example.com', 'client-id', 'refresh-token'),
        )
        db.commit()
        account = dict(db.execute('SELECT * FROM accounts WHERE id = ?', (cursor.lastrowid,)).fetchone())

    list_result = {
        'success': True,
        'request_method': 'imap',
        'imap_server': web.IMAP_SERVER_OLD,
        'emails': [{
            'id': IMAP_MESSAGE_ID,
            'id_mode': 'uid',
            'folder': 'inbox',
            'subject': '列表主题',
            'from': 'imap-sender@example.com',
            'date': '2026-12-14T01:00:00Z',
        }],
    }
    config = {
        'email_enabled': True,
        'telegram_enabled': False,
        'wecom_enabled': False,
        'include_junkemail': False,
        'keywords': [],
        'forward_window_start': None,
    }
    with proxy_patches(), \
            patch.object(web, 'fetch_account_folder_emails', return_value=list_result), \
            patch.object(web, 'get_email_detail_imap_result', return_value=imap_detail_payload()) as imap_mock, \
            patch.object(web, 'get_email_detail_graph') as graph_mock, \
            patch.object(web, 'send_forward_email', return_value=True) as email_mock:
        result = web.process_forwarding_account(account, config)

    assert result['error'] == ''
    assert result['had_processing_failure'] is False
    assert result['email_success_count'] == 1
    assert result['cursor_updated'] is True
    graph_mock.assert_not_called()
    imap_mock.assert_called_once()
    assert imap_mock.call_args.args[3] == IMAP_MESSAGE_ID
    assert imap_mock.call_args.kwargs['preferred_id_mode'] == 'uid'
    assert imap_mock.call_args.kwargs['strict_id_mode'] is True
    assert imap_mock.call_args.kwargs['server'] == web.IMAP_SERVER_OLD
    email_mock.assert_called_once()
    with web.app.app_context():
        logs = web.get_db().execute(
            'SELECT channel, status FROM forwarding_logs WHERE account_id = ?', (account['id'],),
        ).fetchall()
    assert [tuple(log) for log in logs] == [('email', 'success')]
