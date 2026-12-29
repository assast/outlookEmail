from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional
from urllib.parse import urlsplit

if TYPE_CHECKING:
    # These segmented files are executed into the shared `web_outlook_app`
    # globals at runtime. Importing from the assembled module keeps IDE
    # inspections from flagging the shared names as unresolved.
    from web_outlook_app import *  # noqa: F403


EMAIL_SHARE_TOKEN_BYTES = 32
EMAIL_SHARE_DEFAULT_DURATION_MINUTES = 60 * 24
EMAIL_SHARE_MAX_DURATION_MINUTES = 60 * 24 * 365 * 5
EMAIL_SHARE_MAX_EMAIL_COUNT = 50
EMAIL_SHARE_CANDIDATE_PAGE_SIZE = EMAIL_SHARE_MAX_EMAIL_COUNT
EMAIL_SHARE_MAX_TIED_CANDIDATES_PER_FOLDER = 500
EMAIL_SHARE_STABLE_ID_MODES = {'graph', 'uid'}
EMAIL_SHARE_STATUS_ACTIVE = 'active'
EMAIL_SHARE_STATUS_EXPIRED = 'expired'
EMAIL_SHARE_STATUS_REVOKED = 'revoked'
EMAIL_SHARE_STATUS_INVALID = 'invalid'
EMAIL_SHARE_STATUS_ACCESS_CODE_REQUIRED = 'access_code_required'
EMAIL_SHARE_MAX_VERIFIED_LINKS = 20
EMAIL_SHARE_ALLOWED_FOLDERS = {'inbox', 'junkemail'}
EMAIL_SHARE_ALLOWED_FOLDER_ORDER = ('inbox', 'junkemail')
EMAIL_SHARE_ACCESS_TOUCH_MIN_SECONDS = 300


def generate_email_share_token() -> str:
    return secrets.token_urlsafe(EMAIL_SHARE_TOKEN_BYTES)


def hash_email_share_token(token: str) -> str:
    return hashlib.sha256(str(token or '').encode('utf-8')).hexdigest()


def normalize_email_share_access_code(value: Any) -> tuple[Optional[str], Optional[str]]:
    if value is None or value == '':
        return '', None
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9]{4,32}', value):
        return None, '访问码须为 4–32 位英文字母或数字'
    return value, None


def email_share_access_grant(share: Dict[str, Any]) -> str:
    return hash_email_share_token(f"{share['token_hash']}:{share.get('access_code_hash') or ''}")


def has_email_share_access(share: Dict[str, Any]) -> bool:
    return not share.get('access_code_hash') or email_share_access_grant(share) in session.get(
        'email_share_access', []
    )


@app.after_request
def disable_email_share_cache(response):
    if request.path.startswith(('/share/email/', '/api/share/email/')):
        response.headers['Cache-Control'] = 'no-store'
    return response


def parse_share_timestamp(value: Any) -> Optional[datetime]:
    text = str(value or '').strip()
    if not text:
        return None
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%dT%H:%M:%S.%f%z', '%Y-%m-%dT%H:%M:%S%z'):
        try:
            parsed = datetime.strptime(text, fmt)
            if parsed.tzinfo:
                return parsed.astimezone(timezone.utc).replace(tzinfo=None)
            return parsed
        except ValueError:
            continue
    try:
        parsed = datetime.fromisoformat(text.replace('Z', '+00:00'))
        if parsed.tzinfo:
            return parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    except ValueError:
        return None


def utc_now_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utc_timestamp(minutes_from_now: int) -> str:
    expires_at = utc_now_naive() + timedelta(minutes=int(minutes_from_now))
    return expires_at.strftime('%Y-%m-%d %H:%M:%S')


def get_email_share_status(share: Dict[str, Any]) -> str:
    if not share:
        return EMAIL_SHARE_STATUS_INVALID
    _, max_email_count_error = normalize_persisted_email_share_max_email_count(
        share.get('max_email_count')
    )
    if max_email_count_error:
        return EMAIL_SHARE_STATUS_INVALID
    if share.get('revoked_at'):
        return EMAIL_SHARE_STATUS_REVOKED
    if int(share.get('never_expires') or 0):
        return EMAIL_SHARE_STATUS_ACTIVE
    expires_at = parse_share_timestamp(share.get('expires_at'))
    if not expires_at or expires_at <= utc_now_naive():
        return EMAIL_SHARE_STATUS_EXPIRED
    return EMAIL_SHARE_STATUS_ACTIVE


def is_email_share_active(share: Dict[str, Any]) -> bool:
    return get_email_share_status(share) == EMAIL_SHARE_STATUS_ACTIVE


def build_email_share_url(token: str) -> str:
    if not token:
        return ''
    public_base_url, error = normalize_email_share_public_base_url(
        get_setting('email_share_public_base_url', '')
    )
    if public_base_url and not error:
        path = url_for('view_email_share', token=token, _external=False)
        return f'{public_base_url}{path if path.startswith("/") else "/" + path}'
    return url_for('view_email_share', token=token, _external=True)


def normalize_email_share_public_base_url(value: Any) -> tuple[str, Optional[str]]:
    raw = str(value or '').strip()
    if not raw:
        return '', None
    if any(char.isspace() for char in raw):
        return '', '分享链接公网地址无效'
    try:
        parsed = urlsplit(raw)
        parsed.port  # 访问 port 属性以校验端口格式与范围。
    except ValueError:
        return '', '分享链接公网地址无效'
    if (
        parsed.scheme.lower() not in {'http', 'https'}
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {'', '/'}
        or parsed.query
        or parsed.fragment
        or '?' in raw
        or '#' in raw
    ):
        return '', '分享链接公网地址须为不含路径的 http(s) 域名地址'
    return f'{parsed.scheme.lower()}://{parsed.netloc}', None


def decrypt_email_share_token(share: Dict[str, Any]) -> str:
    return decrypt_data(str(share.get('token_encrypted') or ''))


def normalize_email_share_max_email_count(value: Any) -> tuple[Optional[int], Optional[str]]:
    if value is None:
        return None, None
    if isinstance(value, bool):
        return None, '邮件数量限制无效'
    if isinstance(value, int):
        max_email_count = value
    elif isinstance(value, str):
        normalized = value.strip()
        if not normalized:
            return None, None
        if not normalized.isdecimal():
            return None, '邮件数量限制无效'
        max_email_count = int(normalized)
    else:
        return None, '邮件数量限制无效'

    if max_email_count <= 0 or max_email_count > EMAIL_SHARE_MAX_EMAIL_COUNT:
        return None, '邮件数量限制无效'
    return max_email_count, None


def normalize_persisted_email_share_max_email_count(
    value: Any
) -> tuple[Optional[int], Optional[str]]:
    if value is None:
        return None, None
    if isinstance(value, bool) or not isinstance(value, int):
        return None, '邮件数量限制无效'
    if value <= 0 or value > EMAIL_SHARE_MAX_EMAIL_COUNT:
        return None, '邮件数量限制无效'
    return value, None


def get_email_share_max_email_count(share: Dict[str, Any]) -> Optional[int]:
    max_email_count, error = normalize_persisted_email_share_max_email_count(
        share.get('max_email_count')
    )
    return None if error else max_email_count


def serialize_email_share_row(row: Any) -> Dict[str, Any]:
    share = dict(row)
    status = get_email_share_status(share)
    token = ''
    share_url = ''
    try:
        token = decrypt_email_share_token(share)
        share_url = build_email_share_url(token)
    except Exception:
        app.logger.warning('Failed to decrypt email share token for share id=%s', share.get('id'))

    return {
        'id': share.get('id'),
        'account_id': share.get('account_id'),
        'email': share.get('email') or '',
        'expires_at': share.get('expires_at'),
        'never_expires': bool(share.get('never_expires')),
        'max_email_count': get_email_share_max_email_count(share),
        'allow_actions': bool(share.get('allow_actions')),
        'revoked_at': share.get('revoked_at'),
        'last_accessed_at': share.get('last_accessed_at'),
        'created_at': share.get('created_at'),
        'updated_at': share.get('updated_at'),
        'status': status,
        'share_url': share_url,
        'requires_access_code': bool(share.get('access_code_hash')),
    }


def query_email_share_rows(account_id: Optional[int] = None) -> list[Dict[str, Any]]:
    db = get_db()
    params = []
    where_sql = ''
    if account_id is not None:
        where_sql = 'WHERE s.account_id = ?'
        params.append(int(account_id))
    rows = db.execute(
        f'''
        SELECT s.*, a.email
        FROM email_share_links s
        JOIN accounts a ON a.id = s.account_id
        {where_sql}
        ORDER BY s.created_at DESC, s.id DESC
        ''',
        tuple(params)
    ).fetchall()
    return [serialize_email_share_row(row) for row in rows]


def get_email_share_row_by_id(share_id: int) -> Optional[Dict[str, Any]]:
    row = get_db().execute(
        '''
        SELECT s.*, a.email
        FROM email_share_links s
        JOIN accounts a ON a.id = s.account_id
        WHERE s.id = ?
        LIMIT 1
        ''',
        (int(share_id),)
    ).fetchone()
    return dict(row) if row else None


def get_email_share_row_by_token(token: str) -> Optional[Dict[str, Any]]:
    normalized_token = str(token or '').strip()
    if not normalized_token:
        return None
    row = get_db().execute(
        '''
        SELECT s.*, a.email
        FROM email_share_links s
        JOIN accounts a ON a.id = s.account_id
        WHERE s.token_hash = ?
        LIMIT 1
        ''',
        (hash_email_share_token(normalized_token),)
    ).fetchone()
    return dict(row) if row else None


def touch_email_share_access(share_id: int) -> None:
    db = get_db()
    db.execute(
        '''
        UPDATE email_share_links
        SET last_accessed_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        ''',
        (int(share_id),)
    )
    db.commit()


def should_touch_email_share_access(share: Dict[str, Any]) -> bool:
    last_accessed_at = parse_share_timestamp(share.get('last_accessed_at'))
    if not last_accessed_at:
        return True
    return last_accessed_at <= utc_now_naive() - timedelta(seconds=EMAIL_SHARE_ACCESS_TOUCH_MIN_SECONDS)


def resolve_active_email_share(token: str) -> tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]], str]:
    share = get_email_share_row_by_token(token)
    if not share:
        return None, None, EMAIL_SHARE_STATUS_INVALID

    status = get_email_share_status(share)
    if status != EMAIL_SHARE_STATUS_ACTIVE:
        return share, None, status

    if not has_email_share_access(share):
        return share, None, EMAIL_SHARE_STATUS_ACCESS_CODE_REQUIRED

    account = get_account_by_id(int(share['account_id']))
    if not account:
        return share, None, EMAIL_SHARE_STATUS_INVALID

    if should_touch_email_share_access(share):
        touch_email_share_access(int(share['id']))
    return share, account, status


def normalize_share_duration_minutes(value: Any) -> Optional[int]:
    try:
        duration = int(value)
    except (TypeError, ValueError):
        return None
    if duration <= 0 or duration > EMAIL_SHARE_MAX_DURATION_MINUTES:
        return None
    return duration


def normalize_email_share_bool(value: Any) -> tuple[Optional[bool], Optional[str]]:
    if isinstance(value, bool):
        return value, None
    if value is None:
        return False, None
    if isinstance(value, int) and value in (0, 1):
        return bool(value), None
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {'true', '1', 'yes', 'on'}:
            return True, None
        if normalized in {'false', '0', 'no', 'off', ''}:
            return False, None
    return None, 'never_expires 参数无效'


def parse_email_share_create_payload(
    data: Dict[str, Any]
) -> tuple[Optional[int], bool, Optional[int], Optional[str]]:
    max_email_count, max_count_error = normalize_email_share_max_email_count(
        data.get('max_email_count')
    )
    if max_count_error:
        return None, False, None, max_count_error

    never_expires, bool_error = normalize_email_share_bool(data.get('never_expires'))
    if bool_error:
        return None, False, None, bool_error
    if never_expires:
        return None, True, max_email_count, None
    duration = normalize_share_duration_minutes(
        data.get('duration_minutes', EMAIL_SHARE_DEFAULT_DURATION_MINUTES)
    )
    if duration is None:
        return None, False, None, '分享时长无效'
    return duration, False, max_email_count, None


def email_share_error_payload(status: str) -> Dict[str, Any]:
    if status == EMAIL_SHARE_STATUS_ACCESS_CODE_REQUIRED:
        return {
            'success': False,
            'status': status,
            'requires_access_code': True,
            'error': '请输入访问码',
        }
    if status == EMAIL_SHARE_STATUS_EXPIRED:
        message = '分享链接已过期'
    elif status == EMAIL_SHARE_STATUS_REVOKED:
        message = '分享链接已取消'
    else:
        message = '分享链接无效'
    return {'success': False, 'status': status, 'error': message}


def email_share_error_response(status: str):
    return jsonify(email_share_error_payload(status)), (
        403 if status == EMAIL_SHARE_STATUS_ACCESS_CODE_REQUIRED else 404
    )


def reject_share_if_account_mismatch(account: Dict[str, Any]) -> Optional[Any]:
    requested_email = str(request.args.get('email') or '').strip()
    if not requested_email:
        return None
    if normalize_email_address(requested_email) != normalize_email_address(account.get('email', '')):
        return jsonify({'success': False, 'error': '分享链接无权访问该邮箱'}), 403
    return None


def normalize_email_share_folder_response(raw_folder: Any) -> tuple[Optional[str], Optional[Any]]:
    folder = normalize_folder_name(raw_folder or 'inbox')
    if folder not in EMAIL_SHARE_ALLOWED_FOLDERS:
        allowed = ', '.join(sorted(EMAIL_SHARE_ALLOWED_FOLDERS))
        return None, (jsonify({'success': False, 'error': f'分享链接仅支持访问: {allowed}'}), 400)
    return folder, None


def email_share_message_datetime(email: Dict[str, Any]) -> Optional[datetime]:
    return parse_email_datetime(str(email.get('date') or ''))


def email_share_message_sort_key(email: Dict[str, Any]) -> tuple[datetime, str, str]:
    received_at = email_share_message_datetime(email)
    if received_at is None:
        raise ValueError('邮件接收时间无效')
    return (received_at, str(email.get('id') or ''), str(email.get('folder') or ''))


def normalize_email_share_message_id_mode(value: Any) -> str:
    return str(value or '').strip().lower()


def email_share_visible_messages_error() -> Dict[str, Any]:
    return {'success': False, 'error': '无法验证分享链接可访问邮件范围'}


def get_email_share_visible_message_method(email: Dict[str, Any]) -> str:
    return str(email.get('_share_request_method') or '').strip().lower()


def find_email_share_visible_message(
    emails: list[Dict[str, Any]], message_id: str, folder: str, id_mode: str
) -> Optional[Dict[str, Any]]:
    return next((
        email for email in emails
        if str(email.get('id') or '') == str(message_id)
        and normalize_folder_name(email.get('folder')) == folder
        and normalize_email_share_message_id_mode(email.get('id_mode')) == id_mode
    ), None)


def collect_email_share_candidate_page(
    result: Dict[str, Any], folder: str, state: Dict[str, Any], requested_top: int,
    candidates: list[Dict[str, Any]], seen_candidates: set[tuple[str, str, str]],
    methods: list[str],
) -> Optional[Dict[str, Any]]:
    raw_emails = result.get('emails') or []
    if not isinstance(raw_emails, list):
        return email_share_visible_messages_error()

    request_method = str(result.get('request_method') or '').strip().lower()
    if request_method not in {'graph', 'imap'}:
        return email_share_visible_messages_error()
    if state['request_method'] not in (None, request_method):
        return email_share_visible_messages_error()

    state['request_method'] = request_method
    state['fetched_count'] += len(raw_emails)
    state['has_more'] = bool(result.get('has_more'))
    if (
        len(raw_emails) > requested_top
        or (state['has_more'] and len(raw_emails) != requested_top)
    ):
        return email_share_visible_messages_error()
    if state['fetched_count'] > EMAIL_SHARE_MAX_TIED_CANDIDATES_PER_FOLDER:
        return email_share_visible_messages_error()
    state['skip'] += requested_top if state['has_more'] else len(raw_emails)

    method = str(result.get('method') or '').strip()
    if method and method not in methods:
        methods.append(method)

    page_dates = []
    expected_id_mode = 'graph' if request_method == 'graph' else 'uid'
    for item in raw_emails:
        if not isinstance(item, dict) or not item.get('id'):
            return email_share_visible_messages_error()

        candidate = dict(item)
        candidate['folder'] = folder
        id_mode = normalize_email_share_message_id_mode(candidate.get('id_mode'))
        received_at = email_share_message_datetime(candidate)
        if (
            received_at is None
            or id_mode not in EMAIL_SHARE_STABLE_ID_MODES
            or id_mode != expected_id_mode
        ):
            return email_share_visible_messages_error()

        candidate['_share_request_method'] = request_method
        page_dates.append(received_at)
        candidate_key = (folder, str(candidate['id']), id_mode)
        if candidate_key not in seen_candidates:
            seen_candidates.add(candidate_key)
            candidates.append(candidate)

    state['oldest_date'] = min(page_dates) if page_dates else None
    return None


def resolve_email_share_visible_messages(
    account: Dict[str, Any], max_email_count: int, folder: Optional[str] = None
) -> Dict[str, Any]:
    """解析受限分享可见的最新邮件。

    传入 ``folder`` 时只抓取该文件夹，数量上限按文件夹分别生效，这样分享页
    进入收件箱不必为垃圾邮件付出请求开销；不传时保持跨文件夹合并的旧行为。
    """
    folder_order = (folder,) if folder else EMAIL_SHARE_ALLOWED_FOLDER_ORDER
    candidates = []
    methods = []
    seen_candidates = set()
    folder_states = {
        folder_name: {
            'skip': 0,
            'fetched_count': 0,
            'has_more': False,
            'oldest_date': None,
            'request_method': None,
        }
        for folder_name in folder_order
    }
    missing_marker = object()
    previous_disable_record = account.get('_disable_authorization_type_record', missing_marker)
    account['_disable_authorization_type_record'] = True
    stable_ids_context_token = email_share_stable_ids_context.set(True)

    try:
        for folder in folder_order:
            result = fetch_account_emails(
                account, folder, 0, EMAIL_SHARE_CANDIDATE_PAGE_SIZE
            )
            if not result.get('success'):
                app.logger.warning(
                    'Unable to resolve visible shared emails for account_id=%s folder=%s',
                    account.get('id'),
                    folder,
                )
                return email_share_visible_messages_error()
            error = collect_email_share_candidate_page(
                result,
                folder,
                folder_states[folder],
                EMAIL_SHARE_CANDIDATE_PAGE_SIZE,
                candidates,
                seen_candidates,
                methods,
            )
            if error:
                return error

        while True:
            sorted_candidates = sorted(candidates, key=email_share_message_sort_key, reverse=True)
            cutoff_date = (
                email_share_message_datetime(sorted_candidates[max_email_count - 1])
                if len(sorted_candidates) >= max_email_count
                else None
            )
            if len(sorted_candidates) >= max_email_count and cutoff_date is None:
                return email_share_visible_messages_error()
            folders_to_fetch = [
                folder for folder in folder_order
                if folder_states[folder]['has_more']
                and (
                    cutoff_date is None
                    or folder_states[folder]['oldest_date'] is None
                    or folder_states[folder]['oldest_date'] >= cutoff_date
                )
            ]
            if not folders_to_fetch:
                break

            for folder in folders_to_fetch:
                state = folder_states[folder]
                remaining = EMAIL_SHARE_MAX_TIED_CANDIDATES_PER_FOLDER - state['fetched_count']
                if remaining <= 0:
                    return email_share_visible_messages_error()
                result = fetch_account_emails(
                    account,
                    folder,
                    state['skip'],
                    min(EMAIL_SHARE_CANDIDATE_PAGE_SIZE, remaining),
                )
                if not result.get('success'):
                    app.logger.warning(
                        'Unable to extend visible shared emails for account_id=%s folder=%s',
                        account.get('id'),
                        folder,
                    )
                    return email_share_visible_messages_error()
                error = collect_email_share_candidate_page(
                    result,
                    folder,
                    state,
                    min(EMAIL_SHARE_CANDIDATE_PAGE_SIZE, remaining),
                    candidates,
                    seen_candidates,
                    methods,
                )
                if error:
                    return error
    finally:
        if previous_disable_record is missing_marker:
            account.pop('_disable_authorization_type_record', None)
        else:
            account['_disable_authorization_type_record'] = previous_disable_record
        email_share_stable_ids_context.reset(stable_ids_context_token)

    candidates.sort(key=email_share_message_sort_key, reverse=True)
    return {
        'success': True,
        'emails': candidates[:max_email_count],
        'method': ' / '.join(methods),
    }


def fetch_limited_email_share_emails(
    account: Dict[str, Any], folder: str, skip: int, top: int, max_email_count: int
) -> Dict[str, Any]:
    if skip >= max_email_count:
        return {'success': True, 'emails': [], 'method': '', 'has_more': False}

    visible_result = resolve_email_share_visible_messages(account, max_email_count, folder)
    if not visible_result.get('success'):
        return visible_result

    folder_emails = [
        email for email in visible_result['emails']
        if normalize_folder_name(email.get('folder')) == folder
    ]
    return {
        'success': True,
        'emails': [
            {key: value for key, value in email.items() if not key.startswith('_share_')}
            for email in folder_emails[skip:skip + top]
        ],
        'method': visible_result.get('method', ''),
        'has_more': len(folder_emails) > skip + top,
    }


@app.route('/api/email-shares', methods=['POST'])
@login_required
def api_create_email_share():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}

    account = None
    account_id = data.get('account_id')
    if account_id:
        try:
            account = get_account_by_id(int(account_id))
        except (TypeError, ValueError):
            account = None
    if not account:
        email_addr = str(data.get('email') or '').strip()
        if email_addr:
            account = get_account_by_email(email_addr)
    if not account:
        return jsonify({'success': False, 'error': '邮箱账号不存在'}), 404

    duration_minutes, never_expires, max_email_count, payload_error = parse_email_share_create_payload(data)
    if payload_error:
        return jsonify({'success': False, 'error': payload_error}), 400

    access_code, access_code_error = normalize_email_share_access_code(data.get('access_code'))
    if access_code_error:
        return jsonify({'success': False, 'error': access_code_error}), 400

    allow_actions, allow_actions_error = normalize_email_share_bool(data.get('allow_actions'))
    if allow_actions_error:
        return jsonify({'success': False, 'error': 'allow_actions 参数无效'}), 400

    token = generate_email_share_token()
    expires_at = None if never_expires else utc_timestamp(duration_minutes)
    db = get_db()
    share_id = insert_id(
        db,
        '''
        INSERT INTO email_share_links (
            account_id, token_hash, token_encrypted, expires_at, never_expires, max_email_count,
            access_code_hash, allow_actions
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''',
        (
            int(account['id']),
            hash_email_share_token(token),
            encrypt_data(token),
            expires_at,
            1 if never_expires else 0,
            max_email_count,
            hash_password(access_code) if access_code else None,
            1 if allow_actions else 0,
        )
    )
    db.commit()

    share = get_email_share_row_by_id(int(share_id))
    return jsonify({
        'success': True,
        'share': serialize_email_share_row(share),
    })


@app.route('/api/email-shares', methods=['GET'])
@login_required
def api_list_email_shares():
    account_id = request.args.get('account_id')
    normalized_account_id = None
    if account_id is not None and str(account_id).strip() != '':
        try:
            normalized_account_id = int(account_id)
        except (TypeError, ValueError):
            return jsonify({'success': False, 'error': 'account_id 参数无效'}), 400
        if normalized_account_id <= 0:
            return jsonify({'success': False, 'error': 'account_id 参数无效'}), 400
    return jsonify({'success': True, 'shares': query_email_share_rows(normalized_account_id)})


@app.route('/api/email-shares/<int:share_id>/allow-actions', methods=['POST'])
@login_required
def api_set_email_share_allow_actions(share_id):
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or 'allow_actions' not in data:
        return jsonify({'success': False, 'error': '缺少 allow_actions 参数'}), 400
    allow_actions, error = normalize_email_share_bool(data.get('allow_actions'))
    if error:
        return jsonify({'success': False, 'error': 'allow_actions 参数无效'}), 400

    share = get_email_share_row_by_id(share_id)
    if not share:
        return jsonify({'success': False, 'error': '分享记录不存在'}), 404

    db = get_db()
    db.execute(
        'UPDATE email_share_links SET allow_actions = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?',
        (1 if allow_actions else 0, int(share_id)),
    )
    db.commit()
    updated = get_email_share_row_by_id(share_id)
    return jsonify({'success': True, 'share': serialize_email_share_row(updated)})


@app.route('/api/email-shares/<int:share_id>/cancel', methods=['POST'])
@login_required
def api_cancel_email_share(share_id):
    share = get_email_share_row_by_id(share_id)
    if not share:
        return jsonify({'success': False, 'error': '分享记录不存在'}), 404

    db = get_db()
    db.execute(
        '''
        UPDATE email_share_links
        SET revoked_at = COALESCE(revoked_at, CURRENT_TIMESTAMP),
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        ''',
        (int(share_id),)
    )
    db.commit()
    updated = get_email_share_row_by_id(share_id)
    return jsonify({'success': True, 'share': serialize_email_share_row(updated)})


@app.route('/api/email-shares/<int:share_id>', methods=['DELETE'])
@login_required
def api_delete_email_share(share_id):
    share = get_email_share_row_by_id(share_id)
    if not share:
        return jsonify({'success': False, 'error': '分享记录不存在'}), 404

    db = get_db()
    try:
        db.execute('DELETE FROM email_share_links WHERE id = ?', (int(share_id),))
        db.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': f'删除失败: {str(e)}'})


@app.route('/api/email-shares/batch-cancel', methods=['POST'])
@login_required
def api_batch_cancel_email_shares():
    data = request.get_json(silent=True) or {}
    share_ids = data.get('share_ids') or []
    if not isinstance(share_ids, list):
        return jsonify({'success': False, 'error': '参数无效'}), 400
    if not share_ids:
        return jsonify({'success': True, 'message': '未选择任何记录'})

    try:
        ids = [int(x) for x in share_ids]
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': '包含无效的 ID'}), 400

    db = get_db()
    try:
        placeholders = ','.join(['?'] * len(ids))
        db.execute(
            f'''
            UPDATE email_share_links
            SET revoked_at = COALESCE(revoked_at, CURRENT_TIMESTAMP),
                updated_at = CURRENT_TIMESTAMP
            WHERE id IN ({placeholders})
            ''',
            tuple(ids)
        )
        db.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': f'批量取消失败: {str(e)}'})


@app.route('/api/email-shares/batch-delete', methods=['POST'])
@login_required
def api_batch_delete_email_shares():
    data = request.get_json(silent=True) or {}
    share_ids = data.get('share_ids') or []
    if not isinstance(share_ids, list):
        return jsonify({'success': False, 'error': '参数无效'}), 400
    if not share_ids:
        return jsonify({'success': True, 'message': '未选择任何记录'})

    try:
        ids = [int(x) for x in share_ids]
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': '包含无效的 ID'}), 400

    db = get_db()
    try:
        placeholders = ','.join(['?'] * len(ids))
        db.execute(
            f'DELETE FROM email_share_links WHERE id IN ({placeholders})',
            tuple(ids)
        )
        db.commit()
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'success': False, 'error': f'批量删除失败: {str(e)}'})



@app.route('/share/email/<token>')
def view_email_share(token):
    share = get_email_share_row_by_token(token)
    status = get_email_share_status(share or {})
    account_email = ''
    if status == EMAIL_SHARE_STATUS_ACTIVE:
        if has_email_share_access(share):
            account_email = share.get('email', '')
        else:
            status = EMAIL_SHARE_STATUS_ACCESS_CODE_REQUIRED
    return render_template(
        'email_share.html',
        share_token=token,
        share_status=status,
        account_email=account_email,
        share_asset_hash=compute_static_assets_hash(('js/remote-content-policy.js', 'js/email-share.js')),
        dompurify_asset_hash=get_dompurify_asset_hash(),
    )


@app.route('/api/share/email/<token>/verify', methods=['POST'])
def api_verify_email_share_access_code(token):
    share = get_email_share_row_by_token(token)
    status = get_email_share_status(share or {})
    if status != EMAIL_SHARE_STATUS_ACTIVE:
        return email_share_error_response(status)
    if not share.get('access_code_hash'):
        return jsonify({'success': True})

    rate_limit_key = f"email-share:{share['token_hash']}:{request.remote_addr}"
    locked_until = login_attempts.get(rate_limit_key, {}).get('locked_until')
    if locked_until is not None and time.time() >= locked_until:
        reset_login_attempts(rate_limit_key)
    allowed, retry_after = check_rate_limit(rate_limit_key)
    if not allowed:
        response = jsonify({'success': False, 'error': '访问码尝试次数过多，请稍后重试'})
        response.headers['Retry-After'] = str(max(1, retry_after))
        return response, 429

    data = request.get_json(silent=True)
    access_code, error = normalize_email_share_access_code(
        data.get('access_code') if isinstance(data, dict) else None
    )
    if error or not access_code or not verify_password(access_code, share['access_code_hash']):
        record_login_failure(rate_limit_key)
        payload = email_share_error_payload(EMAIL_SHARE_STATUS_ACCESS_CODE_REQUIRED)
        payload['error'] = '访问码错误，请重试'
        return jsonify(payload), 403

    reset_login_attempts(rate_limit_key)
    grant = email_share_access_grant(share)
    grants = [value for value in session.get('email_share_access', []) if value != grant]
    # 限制已验证链接数，避免 Flask 的 Cookie Session 随访问次数无限增长。
    session['email_share_access'] = (grants + [grant])[-EMAIL_SHARE_MAX_VERIFIED_LINKS:]
    return jsonify({'success': True})


@app.route('/api/share/email/<token>/status', methods=['GET'])
def api_email_share_status(token):
    share, account, status = resolve_active_email_share(token)
    if status != EMAIL_SHARE_STATUS_ACTIVE:
        return email_share_error_response(status)
    return jsonify({
        'success': True,
        'status': status,
        'email': account.get('email', ''),
        'never_expires': bool(share.get('never_expires')),
        'expires_at': share.get('expires_at'),
        'max_email_count': get_email_share_max_email_count(share),
        'allow_actions': bool(share.get('allow_actions')),
    })


@app.route('/api/share/email/<token>/emails', methods=['GET'])
def api_email_share_get_emails(token):
    folder, folder_error = normalize_email_share_folder_response(request.args.get('folder', 'inbox'))
    if folder_error:
        return folder_error

    share, account, status = resolve_active_email_share(token)
    if status != EMAIL_SHARE_STATUS_ACTIVE:
        return email_share_error_response(status)

    mismatch_response = reject_share_if_account_mismatch(account)
    if mismatch_response:
        return mismatch_response

    skip = parse_non_negative_int(request.args.get('skip', 0), 0)
    top = parse_non_negative_int(request.args.get('top', 20), 20, 50)
    max_email_count = get_email_share_max_email_count(share)
    if max_email_count is not None:
        return jsonify(fetch_limited_email_share_emails(
            account, folder, skip, top, max_email_count
        ))
    return jsonify(fetch_account_emails(account, folder, skip, top))


@app.route('/api/share/email/<token>/email/<path:message_id>', methods=['GET'])
def api_email_share_get_email_detail(token, message_id):
    folder, folder_error = normalize_email_share_folder_response(request.args.get('folder', 'inbox'))
    if folder_error:
        return folder_error

    share, account, status = resolve_active_email_share(token)
    if status != EMAIL_SHARE_STATUS_ACTIVE:
        return email_share_error_response(status)

    mismatch_response = reject_share_if_account_mismatch(account)
    if mismatch_response:
        return mismatch_response

    method = request.args.get('method', 'graph')
    id_mode = normalize_email_share_message_id_mode(request.args.get('id_mode'))
    max_email_count = get_email_share_max_email_count(share)
    if max_email_count is not None:
        visible_result = resolve_email_share_visible_messages(account, max_email_count, folder)
        if not visible_result.get('success'):
            return jsonify(visible_result)
        visible_email = find_email_share_visible_message(
            visible_result['emails'], message_id, folder, id_mode
        )
        if not visible_email:
            return jsonify({'success': False, 'error': '邮件不存在或无权访问'}), 404
        method = get_email_share_visible_message_method(visible_email)

    return jsonify(fetch_email_detail_for_account(
        account,
        message_id,
        method,
        folder,
        id_mode,
        strict_id_mode=max_email_count is not None,
        force_method=max_email_count is not None,
    ))
@app.route('/api/share/email/<token>/not-junk', methods=['POST'])
def api_email_share_not_junk(token):
    """分享链接里把垃圾邮件标记为非垃圾（移回收件箱）。"""
    share, account, status = resolve_active_email_share(token)
    if status != EMAIL_SHARE_STATUS_ACTIVE:
        return email_share_error_response(status)

    mismatch_response = reject_share_if_account_mismatch(account)
    if mismatch_response:
        return mismatch_response

    if not bool(share.get('allow_actions')):
        return jsonify({'success': False, 'error': '此分享链接未允许访客执行操作'}), 403

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    raw_items = data.get('items') if data.get('items') is not None else data.get('ids', [])
    items = normalize_email_action_items(raw_items, 'junkemail')
    if not items:
        return jsonify({'success': False, 'error': '缺少要移动的邮件'}), 400
    if any(item['folder'] != 'junkemail' for item in items):
        return jsonify({'success': False, 'error': '只支持把垃圾邮件移回收件箱'}), 400

    # 限量分享：只允许操作可见范围内的邮件，避免通过接口绕过分享的可见条数限制。
    max_email_count = get_email_share_max_email_count(share)
    if max_email_count is not None:
        visible_result = resolve_email_share_visible_messages(account, max_email_count, 'junkemail')
        if not visible_result.get('success'):
            return jsonify({'success': False, 'error': '暂时无法校验邮件范围，请稍后重试'}), 502
        visible_emails = visible_result.get('emails') or []
        for item in items:
            if not find_email_share_visible_message(
                visible_emails, item['id'], 'junkemail', item.get('id_mode') or ''
            ):
                return jsonify({'success': False, 'error': '邮件不在分享范围内'}), 404

    result = move_account_emails_to_folder(account, items, 'inbox')
    result['cached_rows_deleted'] = delete_retained_normal_mail_rows_after_move(account, items, result)
    status_code = 200
    if not result.get('success'):
        first_error = result.get('error')
        upstream_status = first_error.get('status') if isinstance(first_error, dict) else None
        status_code = int(upstream_status) if upstream_status in (401, 403, 404) else 502
    return jsonify(result), status_code
