import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from uuid import uuid4

import pytest


def test_unrelated_database_url_keeps_sqlite(tmp_path, monkeypatch):
    from contextlib import closing

    from outlook_web.database import connect_database

    monkeypatch.delenv('OUTLOOKEMAIL_DATABASE_URL', raising=False)
    monkeypatch.setenv('DATABASE_URL', 'postgresql://postgres.example.invalid/unrelated')
    path = tmp_path / 'outlook.sqlite3'
    with closing(connect_database(path)) as db:
        assert db.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert path.is_file()


def test_postgres_backend(tmp_path):
    url = os.getenv('OUTLOOKEMAIL_TEST_POSTGRES_URL')
    if not url:
        pytest.skip('set OUTLOOKEMAIL_TEST_POSTGRES_URL to a disposable test database')
    psycopg = pytest.importorskip('psycopg')
    from psycopg import sql

    schema = 'outlookemail_test_' + uuid4().hex
    parts = urlsplit(url)
    options = dict(parse_qsl(parts.query))
    options['options'] = (options.get('options', '') + f' -csearch_path={schema}').strip()
    test_url = urlunsplit(parts._replace(query=urlencode(options)))
    env = {
        **os.environ,
        'OUTLOOKEMAIL_DATABASE_URL': test_url,
        'DATABASE_PATH': str(tmp_path / 'unused.sqlite3'),
        'SECRET_KEY': 'test-only-postgresql-secret',
        'LOGIN_PASSWORD': 'test-only-postgresql-password',
        'CLOUDFLARE_WORKER_DOMAIN': 'mail.example.test',
        'CLOUDFLARE_ADMIN_PASSWORD': 'test-only-cloudflare-password',
        'WERKZEUG_RUN_MAIN': 'false',
    }
    project_root = Path(__file__).resolve().parent.parent
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            result = subprocess.run(
                [sys.executable, '-c',
                 "from runpy import run_path; run_path('tests/test_postgres_backend.py', run_name='__main__')"],
                cwd=project_root, env=env, capture_output=True, text=True, timeout=60,
            )
            assert result.returncode == 0, result.stdout + result.stderr
            assert not (tmp_path / 'unused.sqlite3').exists()
        finally:
            admin.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))


def exercise_app():
    import web_outlook_app as web
    from scripts.reset_login_password import reset_login_password

    web.app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    client = web.app.test_client()

    def request(method, path, expected_status=200, **kwargs):
        response = client.open(path, method=method, **kwargs)
        assert response.status_code == expected_status, (path, response.get_json())
        return response.get_json()

    assert request('POST', '/login', json={'password': os.environ['LOGIN_PASSWORD']})['success']

    with web.app.app_context():
        db = web.get_db()
        group_id = web.add_group('PostgreSQL regression')
        tag_id = web.add_tag('PostgreSQL', '#113355')
        assert group_id and tag_id
        account = {'email': 'db-test@example.test', 'password': 'test-only-mail-password'}
        result = web.add_accounts_bulk([account, account], group_id=group_id, tag_ids=[tag_id], remark='Mixed CASE')
        assert result == {'added_count': 1, 'skipped_count': 1, 'tagged_count': 1}
        row = db.execute('SELECT id, password FROM accounts WHERE email=?', (account['email'],)).fetchone()
        account_id = row['id']
        assert web.decrypt_data(row['password']) == account['password']
        web.log_refresh_result(account_id, account['email'], 'manual', 'success')
        assert db.execute('SELECT COUNT(*) FROM account_refresh_logs').fetchone()[0] == 1
        assert web.upsert_retained_normal_mail_list_items({'id': account_id}, 'inbox', [
            {'id': 'mail-id', 'subject': '主题 ? 100%', 'date': '2026-01-01T00:00:00Z'},
        ]) == 1
        db.execute('UPDATE retained_normal_mail_messages SET body=? WHERE account_id=?', (
            '<script>skip-me</script><b>body</b>\nsearch test', account_id,
        ))
        db.commit()
        assert web.fetch_retained_normal_mail_list({'id': account_id}, 'inbox', 0, 10, keyword='body search')['count'] == 1
        assert web.fetch_retained_normal_mail_list({'id': account_id}, 'inbox', 0, 10, keyword='skip-me')['count'] == 0

        temp_address = 'temporary@example.test'
        db.execute('INSERT INTO temp_emails (email) VALUES (?)', (temp_address,))
        assert web.save_temp_email_messages(temp_address, [
            {'id': 'a', 'timestamp': 100}, {'id': None}, {'id': 'b', 'timestamp': 200},
        ]) == 2
        assert web.save_temp_email_messages(temp_address, [{'id': 'a', 'timestamp': 300}]) == 1
        assert [message['timestamp'] for message in web.get_temp_email_messages(temp_address)] == [300, 200]

    assert request('GET', '/api/accounts', query_string={'group_id': group_id})['accounts'][0]['id'] == account_id
    assert request('GET', '/api/accounts/search', query_string={'q': 'mixed case'})['total'] == 1
    share = request('POST', '/api/email-shares', json={'account_id': account_id, 'duration_minutes': 60})
    assert share['share']['id'] > 0
    project = request('POST', '/api/projects/start', json={'project_key': 'pg-regression', 'group_ids': [group_id]})
    assert project['data']['added_count'] == 1

    def claim(task_id):
        with web.app.app_context():
            return web.claim_project_account('pg-regression', 'test-caller', task_id)

    with ThreadPoolExecutor(max_workers=2) as workers:
        claims = list(workers.map(claim, ('task-a', 'task-b')))
    assert sum(bool(claim) for claim in claims) == 1

    channel = {'name': 'PG regression', 'type': 'wecom', 'config': {'webhook_url': 'https://example.test/hook'}}
    assert request('POST', '/api/notification-channels', json=channel)['channel']['id'] > 0
    assert not request('POST', '/api/notification-channels', 400, json={**channel, 'name': 'pg regression'})['success']
    assert request('GET', '/api/forwarding/history')['history'] == []
    stats = request('GET', '/api/settings/normal-mail-retention/status')['status']
    assert stats['db_file_bytes'] > 0 and stats['saved_message_count'] == 1

    with web.app.app_context():
        db = web.get_db()
        db.execute('UPDATE accounts SET group_id = NULL WHERE id = ?', (account_id,))
        db.commit()
        assert db.execute('SELECT changed_at FROM forwarding_account_boundaries WHERE account_id=?', (account_id,)).fetchone()[0] > 0

        apple = web.icloud_store().save_account({'apple_id': 'apple@example.test', 'region': 'global', 'enabled': False})
        assert apple['id'] > 0

    web.init_db()
    assert request('GET', '/api/accounts')['total'] == 1

    reset_login_password(Path(os.environ['DATABASE_PATH']), 'test-only-password-after-reset')
    assert request('POST', '/login', json={'password': 'test-only-password-after-reset'})['success']


if __name__ == '__main__':
    exercise_app()
