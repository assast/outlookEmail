from __future__ import annotations
from outlook_web.icloud_mail import belongs_to, recipient_addresses

from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
import secrets
import threading
import time
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    # These segmented files are executed into the shared `web_outlook_app`
    # globals at runtime. Importing from the assembled module keeps IDE
    # inspections from flagging the shared names as unresolved.
    from web_outlook_app import *  # noqa: F403


TOKEN_REFRESH_SCOPE_KEY = 'all_outlook'
VALID_ACCOUNT_REFRESH_STATUSES = {'success', 'failed', 'never'}
VALID_REFRESH_STATUS_FILTERS = {'all', 'success', 'failed', 'never'}
TOKEN_REFRESH_CONFLICT_MESSAGE = '已有 Token 全量刷新任务在执行，请稍后再试'
TOKEN_REFRESH_STOP_REQUESTED_MESSAGE = '已请求停止，当前账号处理完成后会结束任务'
TOKEN_REFRESH_STOPPED_MESSAGE = '已手动停止全量刷新任务'
SELECTED_REFRESH_TASK_TTL_SECONDS = 300
LOG_PAGINATION_DEFAULT_LIMIT = 100
LOG_PAGINATION_MAX_LIMIT = 1000
DEFAULT_REFRESH_TOKEN_LIFETIME_DAYS = 90
DEFAULT_REFRESH_TOKEN_EXPIRY_WINDOW_DAYS = 7
OUTLOOK_REFRESH_TIMEZONE = timezone(timedelta(hours=8))
token_refresh_stop_event = threading.Event()
selected_refresh_tasks: Dict[str, Dict[str, Any]] = {}
selected_refresh_tasks_lock = threading.Lock()


def normalize_account_refresh_status_value(status: Any) -> str:
    normalized = str(status or '').strip().lower()
    if normalized in VALID_ACCOUNT_REFRESH_STATUSES:
        return normalized
    return 'never'


def normalize_refresh_status_filter(status: Any) -> str:
    normalized = str(status or '').strip().lower()
    if normalized in VALID_REFRESH_STATUS_FILTERS:
        return normalized
    return 'all'


def get_account_field(account: Any, field_name: str, default: Any) -> Any:
    if account is None:
        return default
    if isinstance(account, dict):
        return account.get(field_name, default)
    try:
        return account[field_name]
    except (KeyError, IndexError, TypeError, AttributeError):
        return default


def parse_log_pagination(limit_value: Any = None, offset_value: Any = 0,
                         default_limit: int = LOG_PAGINATION_DEFAULT_LIMIT,
                         max_limit: int = LOG_PAGINATION_MAX_LIMIT) -> tuple[int, int]:
    try:
        limit = int(limit_value) if limit_value not in (None, '') else default_limit
    except (TypeError, ValueError):
        limit = default_limit
    try:
        offset = int(offset_value or 0)
    except (TypeError, ValueError):
        offset = 0
    return max(1, min(limit, max_limit)), max(0, offset)


def escape_sql_like_literal(value: Any, escape_char: str = '\\') -> str:
    text = str(value or '')
    return (
        text
        .replace(escape_char, escape_char + escape_char)
        .replace('%', escape_char + '%')
        .replace('_', escape_char + '_')
    )


def is_outlook_refreshable_account(account: Any) -> bool:
    if account is None:
        return False
    account_type = str(get_account_field(account, 'account_type', 'outlook') or 'outlook').strip().lower()
    status = str(get_account_field(account, 'status', 'active') or 'active').strip().lower()
    return account_type == 'outlook' and status == 'active'


def ensure_token_refresh_state_row(db_conn=None) -> None:
    db = db_conn or get_db()
    db.execute(
        '''
        INSERT OR IGNORE INTO token_refresh_state (
            scope_key, trigger_type, status, total_count, success_count, failed_count, updated_at
        )
        VALUES (?, ?, ?, 0, 0, 0, CURRENT_TIMESTAMP)
        ''',
        (TOKEN_REFRESH_SCOPE_KEY, '', 'idle')
    )


def get_token_refresh_snapshot(db_conn=None) -> Dict[str, Any]:
    db = db_conn or get_db()
    ensure_token_refresh_state_row(db)
    row = db.execute(
        '''
        SELECT *
        FROM token_refresh_state
        WHERE scope_key = ?
        LIMIT 1
        ''',
        (TOKEN_REFRESH_SCOPE_KEY,)
    ).fetchone()
    return dict(row) if row else {}


def mark_token_refresh_snapshot_running(trigger_type: str, total_count: int, db_conn=None) -> None:
    db = db_conn or get_db()
    ensure_token_refresh_state_row(db)
    db.execute(
        '''
        UPDATE token_refresh_state
        SET trigger_type = ?,
            status = 'running',
            started_at = CURRENT_TIMESTAMP,
            finished_at = NULL,
            total_count = ?,
            success_count = 0,
            failed_count = 0,
            error_summary = NULL,
            updated_at = CURRENT_TIMESTAMP
        WHERE scope_key = ?
        ''',
        (trigger_type, max(0, int(total_count or 0)), TOKEN_REFRESH_SCOPE_KEY)
    )


def mark_token_refresh_snapshot_finished(trigger_type: str, total_count: int,
                                         success_count: int, failed_count: int,
                                         error_summary: str = '', db_conn=None,
                                         status_override: Optional[str] = None) -> None:
    db = db_conn or get_db()
    ensure_token_refresh_state_row(db)
    normalized_total = max(0, int(total_count or 0))
    normalized_success = max(0, int(success_count or 0))
    normalized_failed = max(0, int(failed_count or 0))
    if status_override in {'idle', 'success', 'partial_failed', 'failed'}:
        final_status = status_override
    elif normalized_total <= 0:
        final_status = 'idle'
    elif normalized_failed <= 0:
        final_status = 'success'
    elif normalized_success > 0:
        final_status = 'partial_failed'
    else:
        final_status = 'failed'

    db.execute(
        '''
        UPDATE token_refresh_state
        SET trigger_type = ?,
            status = ?,
            finished_at = CURRENT_TIMESTAMP,
            total_count = ?,
            success_count = ?,
            failed_count = ?,
            error_summary = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE scope_key = ?
        ''',
        (
            trigger_type,
            final_status,
            normalized_total,
            normalized_success,
            normalized_failed,
            sanitize_error_details(error_summary)[:500] if error_summary else None,
            TOKEN_REFRESH_SCOPE_KEY,
        )
    )


def query_refreshable_accounts(db_conn=None, account_ids: Optional[List[int]] = None,
                               search: str = '', refresh_status: str = 'all',
                               page: int = 1, page_size: int = 100) -> Dict[str, Any]:
    db = db_conn or get_db()
    refresh_status = normalize_refresh_status_filter(refresh_status)
    page = max(1, int(page or 1))
    page_size = max(1, min(10000, int(page_size or 100)))
    offset = (page - 1) * page_size

    where_clauses = [
        "COALESCE(a.account_type, 'outlook') = 'outlook'",
        "a.status = 'active'",
    ]
    params: List[Any] = []

    normalized_search = str(search or '').strip()
    if normalized_search:
        where_clauses.append(
            "(a.email LIKE ? ESCAPE '\\' OR COALESCE(a.remark, '') LIKE ? ESCAPE '\\' OR COALESCE(g.name, '') LIKE ? ESCAPE '\\')"
        )
        like_value = f'%{escape_sql_like_literal(normalized_search)}%'
        params.extend([like_value, like_value, like_value])


    if refresh_status != 'all':
        where_clauses.append("COALESCE(NULLIF(a.last_refresh_status, ''), 'never') = ?")
        params.append(refresh_status)

    if account_ids is not None:
        normalized_ids = []
        seen_ids = set()
        for account_id in account_ids:
            try:
                normalized_id = int(account_id)
            except (TypeError, ValueError):
                continue
            if normalized_id <= 0 or normalized_id in seen_ids:
                continue
            seen_ids.add(normalized_id)
            normalized_ids.append(normalized_id)
        if not normalized_ids:
            return {'items': [], 'total': 0, 'page': page, 'page_size': page_size}
        where_clauses.append(f"a.id IN ({','.join('?' * len(normalized_ids))})")
        params.extend(normalized_ids)

    where_sql = ' AND '.join(where_clauses)
    total_row = db.execute(
        f'''
        SELECT COUNT(*) AS total_count
        FROM accounts a
        LEFT JOIN groups g ON a.group_id = g.id
        WHERE {where_sql}
        ''',
        tuple(params)
    ).fetchone()
    total_count = total_row['total_count'] if total_row else 0

    rows = db.execute(
        f'''
        SELECT a.*, g.name AS group_name, g.color AS group_color
        FROM accounts a
        LEFT JOIN groups g ON a.group_id = g.id
        WHERE {where_sql}
        ORDER BY
            CASE COALESCE(NULLIF(a.last_refresh_status, ''), 'never')
                WHEN 'failed' THEN 0
                WHEN 'never' THEN 1
                ELSE 2
            END,
            CASE WHEN a.last_refresh_at IS NULL OR a.last_refresh_at = '' THEN 1 ELSE 0 END,
            a.last_refresh_at DESC,
            a.created_at DESC,
            a.id DESC
        LIMIT ? OFFSET ?
        ''',
        tuple([*params, page_size, offset])
    ).fetchall()

    accounts = [resolve_account_record(row) for row in rows]
    tags_by_account = get_account_tags_map([account['id'] for account in accounts], db)
    items = []
    for account in accounts:
        account['tags'] = tags_by_account.get(account['id'], [])
        items.append(serialize_account_summary(account))

    return {
        'items': items,
        'total': total_count,
        'page': page,
        'page_size': page_size,
    }


def build_refresh_stats(db_conn=None) -> Dict[str, Any]:
    db = db_conn or get_db()
    ensure_token_refresh_state_row(db)
    snapshot = get_token_refresh_snapshot(db)

    counts_row = db.execute(
        '''
        SELECT
            COUNT(*) AS total_count,
            SUM(CASE WHEN COALESCE(NULLIF(last_refresh_status, ''), 'never') = 'success' THEN 1 ELSE 0 END) AS success_count,
            SUM(CASE WHEN COALESCE(NULLIF(last_refresh_status, ''), 'never') = 'failed' THEN 1 ELSE 0 END) AS failed_count,
            SUM(CASE WHEN COALESCE(NULLIF(last_refresh_status, ''), 'never') = 'never' THEN 1 ELSE 0 END) AS never_count
        FROM accounts
        WHERE status = 'active'
          AND COALESCE(account_type, 'outlook') = 'outlook'
        '''
    ).fetchone()

    total_count = counts_row['total_count'] if counts_row and counts_row['total_count'] is not None else 0
    success_count = counts_row['success_count'] if counts_row and counts_row['success_count'] is not None else 0
    failed_count = counts_row['failed_count'] if counts_row and counts_row['failed_count'] is not None else 0
    never_count = counts_row['never_count'] if counts_row and counts_row['never_count'] is not None else 0

    snapshot_status = str(snapshot.get('status') or '').strip().lower()
    last_refresh_time = snapshot.get('finished_at')
    if not last_refresh_time:
        row = db.execute(
            '''
            SELECT MAX(created_at) AS last_refresh_time
            FROM account_refresh_logs
            WHERE refresh_type IN ('manual', 'scheduled')
            '''
        ).fetchone()
        last_refresh_time = row['last_refresh_time'] if row else None

    if snapshot_status not in {'running', 'success', 'partial_failed', 'failed'}:
        if total_count <= 0 or never_count == total_count:
            snapshot_status = 'idle'
        elif failed_count <= 0:
            snapshot_status = 'success'
        elif success_count > 0:
            snapshot_status = 'partial_failed'
        else:
            snapshot_status = 'failed'

    return {
        'total': total_count,
        'success_count': success_count,
        'failed_count': failed_count,
        'never_count': never_count,
        'last_refresh_time': last_refresh_time,
        'last_refresh_status': snapshot_status,
        'running': snapshot_status == 'running',
        'trigger_type': snapshot.get('trigger_type') or '',
        'error_summary': snapshot.get('error_summary') or '',
    }


class TokenRefreshInProgressError(RuntimeError):
    """当前已有全量刷新任务执行中。"""


def cleanup_refresh_logs(db_conn=None) -> int:
    db = db_conn or get_db()
    should_commit = db_conn is None
    try:
        cursor = db.execute(
            "DELETE FROM account_refresh_logs WHERE created_at < datetime('now', '-6 months')"
        )
        if should_commit:
            db.commit()
        return max(0, int(cursor.rowcount or 0))
    except Exception:
        if should_commit:
            try:
                db.rollback()
            except Exception:
                pass
        raise


def clear_token_refresh_stop_request() -> None:
    token_refresh_stop_event.clear()


def request_token_refresh_stop() -> None:
    token_refresh_stop_event.set()


def is_token_refresh_stop_requested() -> bool:
    return token_refresh_stop_event.is_set()


def acquire_token_refresh_run_lock() -> None:
    if not token_refresh_run_lock.acquire(blocking=False):
        raise TokenRefreshInProgressError(TOKEN_REFRESH_CONFLICT_MESSAGE)


def release_token_refresh_run_lock(acquired: bool) -> None:
    if not acquired:
        return
    try:
        token_refresh_run_lock.release()
    except RuntimeError:
        pass


def build_refresh_error_summary(failed_list: List[Dict[str, Any]], fallback_message: str = '') -> str:
    parts = [
        f"{item.get('email') or 'unknown'}: {item.get('error') or '未知错误'}"
        for item in failed_list[:5]
    ]
    if not parts and fallback_message:
        parts.append(sanitize_error_details(fallback_message))
    return '; '.join(parts)


def finalize_stopped_full_refresh(conn, snapshot_trigger_type: str, total: int,
                                  success_count: int, failed_count: int,
                                  failed_list: List[Dict[str, Any]],
                                  delay_seconds: int = 0) -> Dict[str, Any]:
    processed_count = max(0, success_count + failed_count)
    if total <= 0:
        final_status = 'idle'
    elif processed_count <= 0:
        final_status = 'failed'
    elif processed_count < total:
        final_status = 'partial_failed' if success_count > 0 else 'failed'
    elif failed_count <= 0:
        final_status = 'success'
    elif success_count > 0:
        final_status = 'partial_failed'
    else:
        final_status = 'failed'

    error_summary = build_refresh_error_summary(failed_list, TOKEN_REFRESH_STOPPED_MESSAGE)
    mark_token_refresh_snapshot_finished(
        snapshot_trigger_type,
        total,
        success_count,
        failed_count,
        error_summary,
        conn,
        status_override=final_status
    )
    conn.commit()

    return build_stopped_refresh_payload(
        total,
        success_count,
        failed_count,
        failed_list,
        delay_seconds=delay_seconds,
        refresh_type=snapshot_trigger_type,
    )


def build_stopped_refresh_payload(total: int, success_count: int, failed_count: int,
                                  failed_list: List[Dict[str, Any]],
                                  delay_seconds: int = 0,
                                  refresh_type: str = '') -> Dict[str, Any]:
    processed_count = max(0, success_count + failed_count)
    return {
        'type': 'stopped',
        'message': TOKEN_REFRESH_STOPPED_MESSAGE,
        'total': total,
        'processed_count': processed_count,
        'success_count': success_count,
        'failed_count': failed_count,
        'failed_list': failed_list,
        'delay_seconds': max(0, int(delay_seconds or 0)),
        'refresh_type': refresh_type,
    }


def wait_refresh_delay(delay_seconds: int) -> bool:
    import time as time_module

    remaining = max(0.0, float(delay_seconds or 0))
    while remaining > 0:
        if is_token_refresh_stop_requested():
            return False
        sleep_seconds = min(0.25, remaining)
        time_module.sleep(sleep_seconds)
        remaining -= sleep_seconds
    return not is_token_refresh_stop_requested()


def finalize_aborted_full_refresh(conn, snapshot_trigger_type: str, log_refresh_type: str,
                                  total: int, success_count: int, failed_count: int,
                                  failed_list: List[Dict[str, Any]], current_account=None,
                                  current_account_counted: bool = False,
                                  error: Exception | None = None) -> Dict[str, Any]:
    failure_message = sanitize_error_details(str(error or '未知错误')) or '未知错误'
    active_total = max(0, int(total or 0))

    if current_account is not None and not current_account_counted:
        failed_count += 1
        failed_item = {
            'id': current_account['id'],
            'email': current_account['email'],
            'error': failure_message,
        }
        failed_list.append(failed_item)
        try:
            log_refresh_result(
                current_account['id'],
                current_account['email'],
                log_refresh_type,
                'failed',
                failure_message,
                db_conn=conn
            )
            conn.commit()
        except Exception as log_error:
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"记录异常刷新结果失败: {str(log_error)}")
        if active_total <= 0:
            active_total = success_count + failed_count

    final_status = 'partial_failed' if success_count > 0 else 'failed'
    error_summary = build_refresh_error_summary(failed_list, failure_message)
    mark_token_refresh_snapshot_finished(
        snapshot_trigger_type,
        active_total,
        success_count,
        failed_count,
        error_summary,
        conn,
        status_override=final_status
    )
    conn.commit()

    return {
        'type': 'error',
        'message': failure_message,
        'total': active_total,
        'success_count': success_count,
        'failed_count': failed_count,
        'failed_list': failed_list,
        'refresh_type': snapshot_trigger_type,
    }


def finalize_aborted_retry_refresh(conn, log_refresh_type: str,
                                   total: int, success_count: int, failed_count: int,
                                   failed_list: List[Dict[str, Any]], current_account=None,
                                   current_account_counted: bool = False,
                                   error: Exception | None = None) -> Dict[str, Any]:
    failure_message = sanitize_error_details(str(error or '未知错误')) or '未知错误'
    active_total = max(0, int(total or 0))

    if current_account is not None and not current_account_counted:
        failed_count += 1
        failed_item = {
            'id': current_account['id'],
            'email': current_account['email'],
            'error': failure_message,
        }
        failed_list.append(failed_item)
        try:
            log_refresh_result(
                current_account['id'],
                current_account['email'],
                log_refresh_type,
                'failed',
                failure_message,
                db_conn=conn
            )
            conn.commit()
        except Exception as log_error:
            try:
                conn.rollback()
            except Exception:
                pass
            print(f"记录异常重试结果失败: {str(log_error)}")
        if active_total <= 0:
            active_total = success_count + failed_count

    return {
        'type': 'error',
        'message': failure_message,
        'total': active_total,
        'success_count': success_count,
        'failed_count': failed_count,
        'failed_list': failed_list,
        'refresh_type': 'retry_failed',
    }


def build_refresh_success_message(token_rotated: Optional[bool]) -> str:
    if token_rotated is True:
        return '刷新成功，Token 已更新'
    if token_rotated is False:
        return '验证成功，Token 未轮换，继续使用原 Token'
    return '刷新成功（轮换结果未记录）'


def normalize_refresh_token_days(value: Any, default: int, maximum: int = 3650) -> int:
    try:
        days = int(value)
    except (TypeError, ValueError):
        days = default
    return max(1, min(maximum, days))


def parse_refresh_token_datetime(value: Any) -> Optional[datetime]:
    text = str(value or '').strip()
    if not text:
        return None
    if text.endswith('Z'):
        text = f'{text[:-1]}+00:00'
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(OUTLOOK_REFRESH_TIMEZONE)


def format_refresh_token_datetime(value: datetime) -> str:
    return value.astimezone(OUTLOOK_REFRESH_TIMEZONE).isoformat(timespec='seconds')


def get_refresh_token_default_lifetime_days(db_conn=None) -> int:
    if db_conn is None:
        value = get_setting('refresh_token_default_lifetime_days', str(DEFAULT_REFRESH_TOKEN_LIFETIME_DAYS))
    else:
        row = db_conn.execute(
            "SELECT value FROM settings WHERE key = 'refresh_token_default_lifetime_days'"
        ).fetchone()
        value = row['value'] if row else DEFAULT_REFRESH_TOKEN_LIFETIME_DAYS
    return normalize_refresh_token_days(value, DEFAULT_REFRESH_TOKEN_LIFETIME_DAYS)


def get_refresh_token_expiry_window_days(db_conn=None) -> int:
    if db_conn is None:
        value = get_setting('refresh_token_expires_within_days', str(DEFAULT_REFRESH_TOKEN_EXPIRY_WINDOW_DAYS))
    else:
        row = db_conn.execute(
            "SELECT value FROM settings WHERE key = 'refresh_token_expires_within_days'"
        ).fetchone()
        value = row['value'] if row else DEFAULT_REFRESH_TOKEN_EXPIRY_WINDOW_DAYS
    return normalize_refresh_token_days(value, DEFAULT_REFRESH_TOKEN_EXPIRY_WINDOW_DAYS)


def get_refresh_token_include_missing_anchor(db_conn=None) -> bool:
    if db_conn is None:
        value = get_setting('refresh_token_include_missing_anchor', 'true')
    else:
        row = db_conn.execute(
            "SELECT value FROM settings WHERE key = 'refresh_token_include_missing_anchor'"
        ).fetchone()
        value = row['value'] if row else 'true'
    return str(value or '').strip().lower() not in {'false', '0', 'no', 'off'}


def build_refresh_token_expiry(
    *,
    refresh_token_expires_in: Any = None,
    default_lifetime_days: Optional[int] = None,
    now: Optional[datetime] = None,
) -> str:
    try:
        lifetime_seconds = int(refresh_token_expires_in or 0)
    except (TypeError, ValueError):
        lifetime_seconds = 0
    lifetime = (
        normalize_refresh_token_days(default_lifetime_days, DEFAULT_REFRESH_TOKEN_LIFETIME_DAYS)
        if default_lifetime_days is not None
        else DEFAULT_REFRESH_TOKEN_LIFETIME_DAYS
    )
    now_dt = (now or datetime.now(OUTLOOK_REFRESH_TIMEZONE)).astimezone(OUTLOOK_REFRESH_TIMEZONE)
    expiry_dt = now_dt + (
        timedelta(seconds=lifetime_seconds)
        if lifetime_seconds > 0
        else timedelta(days=lifetime)
    )
    return format_refresh_token_datetime(expiry_dt)


def get_refresh_token_rotation_warning(
    refresh_token_expires_at: Any,
    *,
    now: Optional[datetime] = None,
    warning_window_days: Optional[int] = None,
) -> str:
    expires_at = parse_refresh_token_datetime(refresh_token_expires_at)
    if expires_at is None:
        return 'RT 未轮换，到期时间未知，请检查或重新授权'
    remaining = expires_at - (now or datetime.now(OUTLOOK_REFRESH_TIMEZONE)).astimezone(
        OUTLOOK_REFRESH_TIMEZONE
    )
    if remaining.total_seconds() <= 0:
        return 'RT 未轮换且已达到预计到期时间，请重新授权'
    warning_days = normalize_refresh_token_days(
        warning_window_days or DEFAULT_REFRESH_TOKEN_EXPIRY_WINDOW_DAYS,
        DEFAULT_REFRESH_TOKEN_EXPIRY_WINDOW_DAYS,
    )
    if remaining <= timedelta(days=warning_days):
        days = max(1, int((remaining.total_seconds() + 86399) // 86400))
        return f'RT 未轮换，距预计到期不足或等于 {days} 天，请重新授权'
    return ''


def backfill_refresh_token_expiry_anchors(
    db_conn,
    *,
    default_lifetime_days: Optional[int] = None,
) -> Dict[str, int]:
    """从可信 RT 更新时间或轮换日志补算旧账号到期锚点，不推测未知账号。"""
    lifetime_days = normalize_refresh_token_days(
        default_lifetime_days or get_refresh_token_default_lifetime_days(db_conn),
        DEFAULT_REFRESH_TOKEN_LIFETIME_DAYS,
    )
    stats = {'backfilled': 0, 'unknown': 0}
    rows = db_conn.execute(
        '''
        SELECT a.id, a.refresh_token_updated_at, a.refresh_token_expires_at,
               (SELECT MAX(l.created_at)
                FROM account_refresh_logs l
                WHERE l.account_id = a.id AND l.token_rotated = 1) AS last_rotated_at
        FROM accounts a
        WHERE COALESCE(a.account_type, 'outlook') = 'outlook'
          AND COALESCE(TRIM(a.refresh_token), '') <> ''
          AND COALESCE(TRIM(a.refresh_token_expires_at), '') = ''
        '''
    ).fetchall()
    for row in rows:
        issue_at = parse_refresh_token_datetime(row['refresh_token_updated_at'])
        if issue_at is None:
            issue_at = parse_refresh_token_datetime(row['last_rotated_at'])
        if issue_at is None:
            active_outlook = db_conn.execute(
                '''
                SELECT 1 FROM accounts
                WHERE id = ? AND status = 'active'
                  AND COALESCE(account_type, 'outlook') = 'outlook'
                  AND COALESCE(TRIM(client_id), '') <> ''
                ''',
                (row['id'],),
            ).fetchone()
            stats['unknown'] += int(active_outlook is not None)
            continue
        expires_at = format_refresh_token_datetime(issue_at + timedelta(days=lifetime_days))
        cursor = db_conn.execute(
            '''
            UPDATE accounts SET refresh_token_expires_at = ?
            WHERE id = ? AND COALESCE(TRIM(refresh_token_expires_at), '') = ''
            ''',
            (expires_at, row['id']),
        )
        stats['backfilled'] += int(cursor.rowcount == 1)
    return stats


def get_account_refresh_timestamps(account_id: int, db_conn=None) -> Dict[str, Any]:
    db = db_conn or get_db()
    row = db.execute(
        'SELECT last_refresh_at, last_refresh_success_at, refresh_token_updated_at, refresh_token_expires_at '
        'FROM accounts WHERE id = ?', (account_id,),
    ).fetchone()
    return dict(row) if row is not None else {}


def log_refresh_result(account_id: int, account_email: str, refresh_type: str, status: str,
                       error_message: str = None, db_conn=None, token_rotated: Optional[bool] = None):
    """记录刷新结果到数据库"""
    db = db_conn or get_db()
    should_commit = db_conn is None
    normalized_status = 'success' if str(status or '').strip().lower() == 'success' else 'failed'
    sanitized_error = sanitize_error_details(error_message)[:500] if error_message else None
    rotation_value = int(token_rotated) if token_rotated is not None else None
    try:
        db.execute('''
            INSERT INTO account_refresh_logs (account_id, account_email, refresh_type, status, error_message, token_rotated)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (account_id, account_email, refresh_type, normalized_status, sanitized_error, rotation_value))

        db.execute(
            '''
            UPDATE accounts
            SET last_refresh_at = CURRENT_TIMESTAMP,
                last_refresh_success_at = CASE WHEN ? = 'success'
                    THEN CURRENT_TIMESTAMP ELSE last_refresh_success_at END,
                last_refresh_status = ?,
                last_refresh_error = ?,
                last_refresh_token_rotated = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            ''',
            (
                normalized_status,
                normalized_status,
                sanitized_error if normalized_status == 'failed' else None,
                rotation_value,
                account_id,
            )
        )

        if should_commit:
            db.commit()
        return True
    except Exception as e:
        if should_commit or started_transaction:
            try:
                db.rollback()
            except Exception:
                pass
        print(f"记录刷新结果失败: {str(e)}")
        return False


def persist_rotated_refresh_token(
    account_id: int,
    refresh_token: str,
    db_conn=None,
    *,
    refresh_token_expires_in: Any = None,
    default_lifetime_days: Optional[int] = None,
    expected_refresh_token: Optional[str] = None,
    now: Optional[datetime] = None,
) -> bool:
    """保存不同的新 RT 与到期锚点；可选使用旧 RT 条件写入防止并发覆盖。"""
    token_value = str(refresh_token or '').strip()
    if not token_value:
        return False

    db = db_conn or get_db()
    should_commit = db_conn is None
    now_dt = (now or datetime.now(OUTLOOK_REFRESH_TIMEZONE)).astimezone(OUTLOOK_REFRESH_TIMEZONE)
    updated_at = format_refresh_token_datetime(now_dt)
    expiry_at = build_refresh_token_expiry(
        refresh_token_expires_in=refresh_token_expires_in,
        default_lifetime_days=(
            default_lifetime_days
            if default_lifetime_days is not None
            else get_refresh_token_default_lifetime_days(db)
        ),
        now=now_dt,
    )
    started_transaction = False
    try:
        if expected_refresh_token is not None:
            expected = str(expected_refresh_token or '').strip()
            if not getattr(db, 'in_transaction', False):
                db.execute('BEGIN IMMEDIATE')
                started_transaction = True
            current_row = db.execute(
                'SELECT refresh_token FROM accounts WHERE id = ?', (account_id,)
            ).fetchone()
            if not current_row:
                if started_transaction:
                    db.rollback()
                return False
            try:
                current_token = decrypt_data(current_row['refresh_token'])
            except Exception:
                current_token = str(current_row['refresh_token'] or '')
            if current_token == token_value:
                if started_transaction and should_commit:
                    db.commit()
                return True
            if current_token != expected:
                if started_transaction:
                    db.rollback()
                return False
        cursor = db.execute(
            '''
            UPDATE accounts
            SET refresh_token = ?, refresh_token_updated_at = ?, refresh_token_expires_at = ?, updated_at = ?
            WHERE id = ?
            ''',
            (encrypt_data(token_value), updated_at, expiry_at, updated_at, account_id),
        )
        if should_commit:
            db.commit()
        return cursor.rowcount == 1
    except Exception as e:
        if should_commit or started_transaction:
            try:
                db.rollback()
            except Exception:
                pass
        print(f"保存轮换 refresh_token 失败: {str(e)}")
        return False


def extract_token_response_error(response, fallback: str = '未知错误') -> str:
    try:
        error_data = response.json()
    except Exception:
        return str(getattr(response, 'text', '') or getattr(response, 'reason', '') or fallback)
    return str(error_data.get('error_description', error_data.get('error', fallback)) or fallback)


def extract_token_response_refresh_lifetime(response) -> Optional[int]:
    try:
        payload = response.json()
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    try:
        lifetime = int(payload.get('refresh_token_expires_in') or 0)
    except (TypeError, ValueError):
        return None
    return lifetime if lifetime > 0 else None


def log_forwarding_result(account_id: int, account_email: str, message_id: str, channel: str,
                          status: str, error_message: str = None, db_conn=None):
    """记录转发结果到数据库"""
    db = db_conn or get_db()
    should_commit = db_conn is None
    try:
        db.execute('''
            INSERT INTO forwarding_logs (account_id, account_email, message_id, channel, status, error_message)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (
            account_id,
            account_email,
            str(message_id or ''),
            channel,
            status,
            sanitize_error_details(error_message)[:500] if error_message else None,
        ))
        if should_commit:
            db.commit()
        return True
    except Exception as e:
        if should_commit:
            try:
                db.rollback()
            except Exception:
                pass
        print(f"记录转发结果失败: {str(e)}")
        return False


def test_refresh_token(client_id: str, refresh_token: str, proxy_url: str = None,
                       fallback_proxy_urls: List[str] = None,
                       authorization_type: str = '') -> tuple:
    """测试 refresh token，返回成功、错误、新 RT、通道和 RT 有效秒数。"""
    preferred = normalize_outlook_authorization_type(authorization_type)
    channel_order = ('imap', 'graph') if preferred == 'imap' else ('graph', 'imap')
    errors = []

    for channel in channel_order:
        if channel == 'graph':
            try:
                response = request_graph_token_response(
                    client_id,
                    refresh_token,
                    proxy_url=proxy_url,
                    fallback_proxy_urls=fallback_proxy_urls,
                    include_original_scope_fallback=True,
                )
            except Exception as exc:
                errors.append(f'Graph 刷新请求异常: {str(exc)}')
                continue
            if response.status_code == 200:
                return (
                    True, None, extract_refresh_token_from_response(response), 'graph',
                    extract_token_response_refresh_lifetime(response),
                )
            errors.append(f'Graph 刷新失败: {extract_token_response_error(response)}')
            continue

        try:
            response = request_imap_token_response(
                client_id,
                refresh_token,
                proxy_url=proxy_url,
                fallback_proxy_urls=fallback_proxy_urls,
            )
        except Exception as exc:
            errors.append(f'IMAP 刷新请求异常: {str(exc)}')
            continue
        if response.status_code == 200:
            return (
                True, None, extract_refresh_token_from_response(response), 'imap',
                extract_token_response_refresh_lifetime(response),
            )
        errors.append(f'IMAP 刷新失败: {extract_token_response_error(response)}')

    return False, '; '.join(errors) or 'Graph/IMAP 刷新失败', '', '', None


def refresh_outlook_account_token(account: sqlite3.Row, refresh_type: str = 'manual',
                                  db_conn=None) -> Dict[str, Any]:
    account_id = account['id']
    with get_outlook_account_token_lock(account_id):
        db = db_conn or get_db()
        latest = db.execute(
            '''
            SELECT id, email, client_id, refresh_token, group_id, status, account_type, provider,
                   authorization_type, proxy_url, fallback_proxy_url_1, fallback_proxy_url_2,
                   refresh_token_updated_at, refresh_token_expires_at
            FROM accounts WHERE id = ?
            ''',
            (account_id,),
        ).fetchone()
        current_account = dict(account)
        if latest:
            current_account.update(dict(latest))
        return _refresh_outlook_account_token_locked(current_account, refresh_type, db_conn=db_conn)


def _refresh_outlook_account_token_locked(account: sqlite3.Row, refresh_type: str = 'manual',
                                           db_conn=None) -> Dict[str, Any]:
    """刷新单个 Outlook 账号的 refresh token 并记录结果。"""
    account_id = account['id']
    account_email = account['email']
    client_id = account['client_id']
    encrypted_refresh_token = account['refresh_token']

    # 与邮件拉取一致：账号 override → 分组继承 → {mail} 展开
    # 定时刷新可能无 Flask app context，必须把 db_conn 传给代理解析
    proxy_config = get_account_resolved_proxy_config(dict(account), db=db_conn)
    proxy_url = proxy_config.get('proxy_url', '') or ''
    fallback_proxy_urls = [
        proxy_config.get('fallback_proxy_url_1', '') or '',
        proxy_config.get('fallback_proxy_url_2', '') or '',
    ]
    log_outbound_proxy_usage(
        f'Token刷新 {account_email}',
        proxy_url or '',
        label='primary',
    )
    for index, fallback in enumerate(fallback_proxy_urls, start=1):
        if str(fallback or '').strip():
            log_outbound_proxy_usage(
                f'Token刷新 {account_email}',
                fallback,
                label=f'fallback{index}',
            )

    # 解密 refresh_token
    try:
        refresh_token = decrypt_data(encrypted_refresh_token) if encrypted_refresh_token else encrypted_refresh_token
    except Exception as e:
        error_msg = sanitize_error_details(f"解密 token 失败: {str(e)}")
        log_refresh_result(account_id, account_email, refresh_type, 'failed', error_msg,
                           db_conn=db_conn, token_rotated=False)
        return {
            'success': False,
            'token_rotated': False,
            **get_account_refresh_timestamps(account_id, db_conn),
            'error_message': error_msg,
            'error_payload': build_error_payload(
                "TOKEN_DECRYPT_FAILED",
                "Token 解密失败",
                "DecryptionError",
                500,
                error_msg
            )
        }

    refresh_result = test_refresh_token(
        client_id,
        refresh_token,
        proxy_url,
        fallback_proxy_urls,
        authorization_type=get_account_authorization_type(account),
    )
    success, error_msg, rotated_refresh_token = refresh_result[:3]
    actual_channel = refresh_result[3] if len(refresh_result) > 3 else ''
    refresh_token_expires_in = refresh_result[4] if len(refresh_result) > 4 else None
    actual_channel = normalize_outlook_authorization_type(actual_channel)
    sanitized_error = sanitize_error_details(error_msg) if error_msg else ''

    token_rotated = False
    if success and rotated_refresh_token and rotated_refresh_token != refresh_token:
        token_rotated = persist_rotated_refresh_token(
            account_id,
            rotated_refresh_token,
            db_conn,
            refresh_token_expires_in=refresh_token_expires_in,
            default_lifetime_days=get_refresh_token_default_lifetime_days(db_conn),
            expected_refresh_token=refresh_token,
        )
        if not token_rotated:
            success = False
            sanitized_error = '已获取新 Token，但保存失败，请重试'
    if success and actual_channel:
        try:
            update_account_authorization_type(account_id, actual_channel, db=db_conn)
        except Exception:
            pass

    # 记录刷新结果
    log_refresh_result(
        account_id,
        account_email,
        refresh_type,
        'success' if success else 'failed',
        sanitized_error or None,
        db_conn=db_conn,
        token_rotated=token_rotated,
    )
    refresh_timestamps = get_account_refresh_timestamps(account_id, db_conn)
    warning = '' if token_rotated else get_refresh_token_rotation_warning(
        refresh_timestamps.get('refresh_token_expires_at'),
        warning_window_days=get_refresh_token_expiry_window_days(db_conn),
    )

    if success:
        return {
            'success': True,
            'message': build_refresh_success_message(token_rotated),
            'token_rotated': token_rotated,
            'warning': warning,
            **refresh_timestamps,
            'authorization_type': actual_channel,
        }

    return {
        'success': False,
        'token_rotated': token_rotated,
        'warning': warning,
        **refresh_timestamps,
        'error_message': sanitized_error or '未知错误',
        'authorization_type': actual_channel,
        'error_payload': build_error_payload(
            "TOKEN_REFRESH_FAILED",
            "Token 刷新失败",
            "RefreshTokenError",
            400,
            sanitized_error or "未知错误"
        )
    }


@app.route('/api/accounts/<int:account_id>/refresh', methods=['POST'])
@login_required
def api_refresh_account(account_id):
    """刷新单个账号的 token"""
    db = get_db()
    cursor = db.execute(
        'SELECT id, email, client_id, refresh_token, group_id, account_type, provider, authorization_type, '
        'proxy_url, fallback_proxy_url_1, fallback_proxy_url_2 '
        'FROM accounts WHERE id = ?',
        (account_id,),
    )
    account = cursor.fetchone()

    if not account:
        error_payload = build_error_payload(
            "ACCOUNT_NOT_FOUND",
            "账号不存在",
            "NotFoundError",
            404,
            f"account_id={account_id}"
        )
        return jsonify({'success': False, 'error': error_payload})

    if (account['account_type'] or '').strip().lower() == 'imap':
        return jsonify({'success': False, 'error': 'IMAP 账号无需刷新 Token'})

    cleanup_refresh_logs()
    result = refresh_outlook_account_token(account, 'manual')
    payload = {
        'success': result['success'],
        'token_rotated': result.get('token_rotated'),
        'warning': result.get('warning') or '',
        'last_refresh_at': result.get('last_refresh_at'),
        'last_refresh_success_at': result.get('last_refresh_success_at'),
        'refresh_token_updated_at': result.get('refresh_token_updated_at'),
        'refresh_token_expires_at': result.get('refresh_token_expires_at'),
    }
    if result['success']:
        payload['message'] = result['message']
    else:
        payload['error'] = result['error_payload']
    return jsonify(payload)


@app.route('/api/accounts/refresh-selected', methods=['POST'])
@login_required
def api_refresh_selected_accounts():
    """刷新选中账号的 token。"""
    data = request.get_json(silent=True) or {}
    raw_account_ids = data.get('account_ids') or []

    if not isinstance(raw_account_ids, list):
        return jsonify({'success': False, 'error': '账号列表格式错误'})

    account_ids = []
    seen_ids = set()
    for account_id in raw_account_ids:
        try:
            normalized_id = int(account_id)
        except (TypeError, ValueError):
            continue
        if normalized_id <= 0 or normalized_id in seen_ids:
            continue
        seen_ids.add(normalized_id)
        account_ids.append(normalized_id)

    if not account_ids:
        return jsonify({'success': False, 'error': '请选择要刷新的账号'})

    cleanup_refresh_logs()
    db = get_db()
    placeholders = ','.join('?' * len(account_ids))
    cursor = db.execute(f'''
        SELECT id, email, client_id, refresh_token, group_id, account_type, provider, authorization_type,
               proxy_url, fallback_proxy_url_1, fallback_proxy_url_2
        FROM accounts
        WHERE id IN ({placeholders})
        ORDER BY email COLLATE NOCASE ASC
    ''', account_ids)
    accounts = cursor.fetchall()

    found_ids = {row['id'] for row in accounts}
    success_count = 0
    rotated_count = 0
    unrotated_count = 0
    failed_count = 0
    skipped_count = 0
    warning_count = 0
    warnings = []
    failed_list = []
    skipped_list = []

    missing_ids = [account_id for account_id in account_ids if account_id not in found_ids]
    for missing_id in missing_ids:
        skipped_count += 1
        skipped_list.append({
            'id': missing_id,
            'email': f'账号 #{missing_id}',
            'reason': '账号不存在或已删除'
        })

    for account in accounts:
        if (account['account_type'] or '').strip().lower() == 'imap':
            skipped_count += 1
            skipped_list.append({
                'id': account['id'],
                'email': account['email'],
                'reason': 'IMAP 账号无需刷新 Token'
            })
            continue

        result = refresh_outlook_account_token(account, 'manual')
        if result['success']:
            success_count += 1
            if result.get('token_rotated') is True:
                rotated_count += 1
            elif result.get('token_rotated') is False:
                unrotated_count += 1
            if result.get('warning'):
                warning_count += 1
                if len(warnings) < 50:
                    warnings.append({'email': account['email'], 'warning': result['warning']})
            continue

        failed_count += 1
        failed_list.append({
            'id': account['id'],
            'email': account['email'],
            'error': result.get('error_message') or '未知错误'
        })

    requested_count = len(account_ids)
    processed_count = success_count + failed_count
    message_parts = [f'成功 {success_count}']
    if failed_count:
        message_parts.append(f'失败 {failed_count}')
    if skipped_count:
        message_parts.append(f'跳过 {skipped_count}')

    return jsonify({
        'success': True,
        'message': f'已处理 {requested_count} 个账号，' + '，'.join(message_parts),
        'requested_count': requested_count,
        'processed_count': processed_count,
        'success_count': success_count,
        'rotated_count': rotated_count,
        'unrotated_count': unrotated_count,
        'failed_count': failed_count,
        'skipped_count': skipped_count,
        'warning_count': warning_count,
        'warnings': warnings,
        'failed_list': failed_list,
        'skipped_list': skipped_list,
    })


def load_active_outlook_accounts_for_refresh(db_conn) -> List[sqlite3.Row]:
    cursor = db_conn.execute(
        '''
        SELECT id, email, client_id, refresh_token, group_id, status, account_type, provider, authorization_type,
               proxy_url, fallback_proxy_url_1, fallback_proxy_url_2
        FROM accounts
        WHERE status = 'active'
          AND COALESCE(account_type, 'outlook') = 'outlook'
        ORDER BY email COLLATE NOCASE ASC
        '''
    )
    return cursor.fetchall()


def load_due_outlook_accounts_for_refresh(
    db_conn,
    *,
    now: Optional[datetime] = None,
) -> tuple[List[sqlite3.Row], int]:
    backfill_refresh_token_expiry_anchors(db_conn)
    window_days = get_refresh_token_expiry_window_days(db_conn)
    include_missing = get_refresh_token_include_missing_anchor(db_conn)
    threshold = format_refresh_token_datetime(
        (now or datetime.now(OUTLOOK_REFRESH_TIMEZONE)).astimezone(OUTLOOK_REFRESH_TIMEZONE)
        + timedelta(days=window_days)
    )
    due_sql = (
        "(COALESCE(TRIM(refresh_token_expires_at), '') = '' OR refresh_token_expires_at <= ?)"
        if include_missing
        else "(COALESCE(TRIM(refresh_token_expires_at), '') <> '' AND refresh_token_expires_at <= ?)"
    )
    rows = db_conn.execute(
        f'''
        SELECT id, email, client_id, refresh_token, group_id, status, account_type, provider,
               authorization_type, proxy_url, fallback_proxy_url_1, fallback_proxy_url_2,
               refresh_token_updated_at, refresh_token_expires_at
        FROM accounts
        WHERE status = 'active'
          AND COALESCE(account_type, 'outlook') = 'outlook'
          AND COALESCE(TRIM(client_id), '') <> ''
          AND COALESCE(TRIM(refresh_token), '') <> ''
          AND {due_sql}
        ORDER BY email COLLATE NOCASE ASC
        ''',
        (threshold,),
    ).fetchall()
    unknown_count = sum(1 for row in rows if not str(row['refresh_token_expires_at'] or '').strip())
    return rows, unknown_count


def load_selected_outlook_accounts_for_refresh(db_conn, account_ids: List[int]) -> List[sqlite3.Row]:
    if not account_ids:
        return []

    placeholders = ','.join('?' * len(account_ids))
    rows = db_conn.execute(
        f'''
        SELECT id, email, client_id, refresh_token, group_id, status, account_type, provider, authorization_type,
               proxy_url, fallback_proxy_url_1, fallback_proxy_url_2
        FROM accounts
        WHERE id IN ({placeholders})
        ''',
        tuple(account_ids)
    ).fetchall()
    order_map = {account_id: index for index, account_id in enumerate(account_ids)}
    return sorted(
        [row for row in rows if is_outlook_refreshable_account(row)],
        key=lambda row: order_map.get(row['id'], len(order_map)),
    )


def load_failed_outlook_accounts_for_refresh(db_conn) -> List[sqlite3.Row]:
    cursor = db_conn.execute(
        '''
        SELECT id, email, client_id, refresh_token, group_id, status, account_type, provider, authorization_type,
               proxy_url, fallback_proxy_url_1, fallback_proxy_url_2
        FROM accounts
        WHERE status = 'active'
          AND COALESCE(account_type, 'outlook') = 'outlook'
          AND COALESCE(NULLIF(last_refresh_status, ''), 'never') = 'failed'
        ORDER BY last_refresh_at DESC, id DESC
        '''
    )
    return cursor.fetchall()


def get_refresh_delay_seconds(db_conn) -> int:
    row = db_conn.execute(
        "SELECT value FROM settings WHERE key = 'refresh_delay_seconds'"
    ).fetchone()
    try:
        return max(0, min(60, int(row['value']) if row and row['value'] is not None else 5))
    except (TypeError, ValueError):
        return 5


def build_refresh_account_result_event(account, result: Dict[str, Any], current: int, total: int,
                                       success_count: int, failed_count: int) -> Dict[str, Any]:
    return {
        'type': 'account_result',
        'current': current,
        'total': total,
        'account_id': account['id'],
        'email': account['email'],
        'status': 'success' if result.get('success') else 'failed',
        'error_message': result.get('error_message') or '',
        'message': result.get('message') or '',
        'token_rotated': result.get('token_rotated'),
        'last_refresh_at': result.get('last_refresh_at'),
        'last_refresh_success_at': result.get('last_refresh_success_at'),
        'refresh_token_updated_at': result.get('refresh_token_updated_at'),
        'refresh_token_expires_at': result.get('refresh_token_expires_at'),
        'warning': result.get('warning') or '',
        'success_count': success_count,
        'failed_count': failed_count,
    }


def run_full_refresh(snapshot_trigger_type: str, log_refresh_type: str,
                     progress_callback=None, db_conn=None, *,
                     due_only: bool = False) -> Dict[str, Any]:
    lock_acquired = False
    owns_connection = db_conn is None
    conn = db_conn or connect_database(DATABASE)
    if db_conn is not None and not is_postgres(conn):
        conn.execute('PRAGMA foreign_keys = ON')
    conn.row_factory = sqlite3.Row
    accounts: List[sqlite3.Row] = []
    delay_seconds = 0
    total = 0
    success_count = 0
    failed_count = 0
    failed_list: List[Dict[str, Any]] = []
    unknown_anchor_count = 0
    warning_count = 0
    warnings: List[Dict[str, str]] = []
    current_account = None
    current_account_counted = False

    try:
        acquire_token_refresh_run_lock()
        lock_acquired = True
        clear_token_refresh_stop_request()
        cleanup_refresh_logs(conn)
        conn.commit()

        if due_only:
            accounts, unknown_anchor_count = load_due_outlook_accounts_for_refresh(conn)
        else:
            accounts = load_active_outlook_accounts_for_refresh(conn)
        delay_seconds = get_refresh_delay_seconds(conn)
        total = len(accounts)

        mark_token_refresh_snapshot_running(snapshot_trigger_type, total, conn)
        conn.commit()

        if progress_callback:
            progress_callback({
                'type': 'start',
                'total': total,
                'delay_seconds': delay_seconds,
                'refresh_type': snapshot_trigger_type,
                'due_only': due_only,
                'unknown_anchor_count': unknown_anchor_count,
            })

        for index, account in enumerate(accounts, 1):
            if is_token_refresh_stop_requested():
                stopped_payload = finalize_stopped_full_refresh(
                    conn,
                    snapshot_trigger_type,
                    total,
                    success_count,
                    failed_count,
                    failed_list,
                    delay_seconds
                )
                if progress_callback:
                    progress_callback(stopped_payload)
                return stopped_payload

            current_account = account
            current_account_counted = False
            if progress_callback:
                progress_callback({
                    'type': 'progress',
                    'current': index,
                    'total': total,
                    'account_id': account['id'],
                    'email': account['email'],
                    'success_count': success_count,
                    'failed_count': failed_count,
                })

            result = refresh_outlook_account_token(account, log_refresh_type, db_conn=conn)
            conn.commit()

            if result.get('success'):
                success_count += 1
            else:
                failed_count += 1
                failed_list.append({
                    'id': account['id'],
                    'email': account['email'],
                    'error': result.get('error_message') or '未知错误',
                })
            if result.get('warning'):
                warning_count += 1
                if len(warnings) < 50:
                    warnings.append({'email': account['email'], 'warning': result['warning']})
            current_account_counted = True
            if progress_callback:
                progress_callback(build_refresh_account_result_event(
                    account, result, index, total, success_count, failed_count,
                ))
            if is_token_refresh_stop_requested():
                stopped_payload = finalize_stopped_full_refresh(
                    conn,
                    snapshot_trigger_type,
                    total,
                    success_count,
                    failed_count,
                    failed_list,
                    delay_seconds
                )
                if progress_callback:
                    progress_callback(stopped_payload)
                return stopped_payload

            current_account = None

            if index < total and delay_seconds > 0:
                if progress_callback:
                    progress_callback({'type': 'delay', 'seconds': delay_seconds})
                if not wait_refresh_delay(delay_seconds):
                    stopped_payload = finalize_stopped_full_refresh(
                        conn,
                        snapshot_trigger_type,
                        total,
                        success_count,
                        failed_count,
                        failed_list,
                        delay_seconds
                    )
                    if progress_callback:
                        progress_callback(stopped_payload)
                    return stopped_payload

        error_summary = build_refresh_error_summary(failed_list)
        mark_token_refresh_snapshot_finished(
            snapshot_trigger_type,
            total,
            success_count,
            failed_count,
            error_summary,
            conn
        )
        conn.commit()

        result_payload = {
            'type': 'complete',
            'total': total,
            'success_count': success_count,
            'failed_count': failed_count,
            'failed_list': failed_list,
            'delay_seconds': delay_seconds,
            'refresh_type': snapshot_trigger_type,
            'due_only': due_only,
            'unknown_anchor_count': unknown_anchor_count,
            'warning_count': warning_count,
            'warnings': warnings,
        }
        if progress_callback:
            progress_callback(result_payload)
        return result_payload
    except TokenRefreshInProgressError:
        raise
    except Exception as exc:
        error_payload = finalize_aborted_full_refresh(
            conn,
            snapshot_trigger_type,
            log_refresh_type,
            total,
            success_count,
            failed_count,
            failed_list,
            current_account=current_account,
            current_account_counted=current_account_counted,
            error=exc
        )
        if progress_callback:
            progress_callback(error_payload)
        raise
    finally:
        if owns_connection:
            conn.close()
        clear_token_refresh_stop_request()
        release_token_refresh_run_lock(lock_acquired)


def stream_full_refresh_events(snapshot_trigger_type: str, log_refresh_type: str, *, due_only: bool = False):
    import json

    conn = None
    lock_acquired = False
    accounts: List[sqlite3.Row] = []
    delay_seconds = 0
    total = 0
    success_count = 0
    failed_count = 0
    failed_list: List[Dict[str, Any]] = []
    unknown_anchor_count = 0
    warning_count = 0
    warnings: List[Dict[str, str]] = []
    current_account = None
    current_account_counted = False

    try:
        acquire_token_refresh_run_lock()
        lock_acquired = True
        clear_token_refresh_stop_request()
        conn = connect_database(DATABASE)

        cleanup_refresh_logs(conn)
        conn.commit()

        if due_only:
            accounts, unknown_anchor_count = load_due_outlook_accounts_for_refresh(conn)
        else:
            accounts = load_active_outlook_accounts_for_refresh(conn)
        delay_seconds = get_refresh_delay_seconds(conn)
        total = len(accounts)

        mark_token_refresh_snapshot_running(snapshot_trigger_type, total, conn)
        conn.commit()
        yield f"data: {json.dumps({'type': 'start', 'total': total, 'delay_seconds': delay_seconds, 'refresh_type': snapshot_trigger_type, 'due_only': due_only, 'unknown_anchor_count': unknown_anchor_count})}\n\n"

        for index, account in enumerate(accounts, 1):
            if is_token_refresh_stop_requested():
                stopped_payload = finalize_stopped_full_refresh(
                    conn,
                    snapshot_trigger_type,
                    total,
                    success_count,
                    failed_count,
                    failed_list,
                    delay_seconds
                )
                yield f"data: {json.dumps(stopped_payload)}\n\n"
                return

            current_account = account
            current_account_counted = False
            yield f"data: {json.dumps({'type': 'progress', 'current': index, 'total': total, 'account_id': account['id'], 'email': account['email'], 'success_count': success_count, 'failed_count': failed_count})}\n\n"

            result = refresh_outlook_account_token(account, log_refresh_type, db_conn=conn)
            conn.commit()

            if result.get('success'):
                success_count += 1
            else:
                failed_count += 1
                failed_list.append({
                    'id': account['id'],
                    'email': account['email'],
                    'error': result.get('error_message') or '未知错误',
                })
            if result.get('warning'):
                warning_count += 1
                if len(warnings) < 50:
                    warnings.append({'email': account['email'], 'warning': result['warning']})
            current_account_counted = True
            event = build_refresh_account_result_event(account, result, index, total, success_count, failed_count)
            yield f"data: {json.dumps(event)}\n\n"
            if is_token_refresh_stop_requested():
                stopped_payload = finalize_stopped_full_refresh(
                    conn,
                    snapshot_trigger_type,
                    total,
                    success_count,
                    failed_count,
                    failed_list,
                    delay_seconds
                )
                yield f"data: {json.dumps(stopped_payload)}\n\n"
                return

            current_account = None

            if index < total and delay_seconds > 0:
                yield f"data: {json.dumps({'type': 'delay', 'seconds': delay_seconds})}\n\n"
                if not wait_refresh_delay(delay_seconds):
                    stopped_payload = finalize_stopped_full_refresh(
                        conn,
                        snapshot_trigger_type,
                        total,
                        success_count,
                        failed_count,
                        failed_list,
                        delay_seconds
                    )
                    yield f"data: {json.dumps(stopped_payload)}\n\n"
                    return

        error_summary = build_refresh_error_summary(failed_list)
        mark_token_refresh_snapshot_finished(
            snapshot_trigger_type,
            total,
            success_count,
            failed_count,
            error_summary,
            conn
        )
        conn.commit()
        yield f"data: {json.dumps({'type': 'complete', 'total': total, 'success_count': success_count, 'failed_count': failed_count, 'failed_list': failed_list, 'delay_seconds': delay_seconds, 'refresh_type': snapshot_trigger_type, 'due_only': due_only, 'unknown_anchor_count': unknown_anchor_count, 'warning_count': warning_count, 'warnings': warnings})}\n\n"
    except TokenRefreshInProgressError as exc:
        yield f"data: {json.dumps({'type': 'conflict', 'message': str(exc), 'refresh_type': snapshot_trigger_type})}\n\n"
    except Exception as exc:
        if conn is not None:
            error_payload = finalize_aborted_full_refresh(
                conn,
                snapshot_trigger_type,
                log_refresh_type,
                total,
                success_count,
                failed_count,
                failed_list,
                current_account=current_account,
                current_account_counted=current_account_counted,
                error=exc
            )
            yield f"data: {json.dumps(error_payload)}\n\n"
        else:
            failure_message = sanitize_error_details(str(exc)) or '未知错误'
            yield f"data: {json.dumps({'type': 'error', 'message': failure_message, 'refresh_type': snapshot_trigger_type})}\n\n"
    finally:
        if conn is not None:
            conn.close()
        clear_token_refresh_stop_request()
        release_token_refresh_run_lock(lock_acquired)


def stream_failed_refresh_events():
    import json

    conn = None
    lock_acquired = False
    accounts: List[sqlite3.Row] = []
    delay_seconds = 0
    total = 0
    success_count = 0
    failed_count = 0
    failed_list: List[Dict[str, Any]] = []
    current_account = None
    current_account_counted = False

    try:
        acquire_token_refresh_run_lock()
        lock_acquired = True
        clear_token_refresh_stop_request()
        conn = connect_database(DATABASE)

        cleanup_refresh_logs(conn)
        conn.commit()

        accounts = load_failed_outlook_accounts_for_refresh(conn)
        delay_seconds = get_refresh_delay_seconds(conn)
        total = len(accounts)

        yield f"data: {json.dumps({'type': 'start', 'total': total, 'delay_seconds': delay_seconds, 'refresh_type': 'retry_failed'})}\n\n"

        for index, account in enumerate(accounts, 1):
            if is_token_refresh_stop_requested():
                yield f"data: {json.dumps(build_stopped_refresh_payload(total, success_count, failed_count, failed_list, delay_seconds=delay_seconds, refresh_type='retry_failed'))}\n\n"
                return

            current_account = account
            current_account_counted = False
            yield f"data: {json.dumps({'type': 'progress', 'current': index, 'total': total, 'account_id': account['id'], 'email': account['email'], 'success_count': success_count, 'failed_count': failed_count})}\n\n"

            result = refresh_outlook_account_token(account, 'retry', db_conn=conn)
            conn.commit()

            if result.get('success'):
                success_count += 1
            else:
                failed_count += 1
                failed_list.append({
                    'id': account['id'],
                    'email': account['email'],
                    'error': result.get('error_message') or '未知错误',
                })
            current_account_counted = True

            event = build_refresh_account_result_event(account, result, index, total, success_count, failed_count)
            yield f"data: {json.dumps(event)}\n\n"

            if is_token_refresh_stop_requested():
                yield f"data: {json.dumps(build_stopped_refresh_payload(total, success_count, failed_count, failed_list, delay_seconds=delay_seconds, refresh_type='retry_failed'))}\n\n"
                return

            current_account = None

            if index < total and delay_seconds > 0:
                yield f"data: {json.dumps({'type': 'delay', 'seconds': delay_seconds, 'refresh_type': 'retry_failed'})}\n\n"
                if not wait_refresh_delay(delay_seconds):
                    yield f"data: {json.dumps(build_stopped_refresh_payload(total, success_count, failed_count, failed_list, delay_seconds=delay_seconds, refresh_type='retry_failed'))}\n\n"
                    return

        yield f"data: {json.dumps({'type': 'complete', 'total': total, 'success_count': success_count, 'failed_count': failed_count, 'failed_list': failed_list, 'delay_seconds': delay_seconds, 'refresh_type': 'retry_failed'})}\n\n"
    except TokenRefreshInProgressError as exc:
        yield f"data: {json.dumps({'type': 'conflict', 'message': str(exc), 'refresh_type': 'retry_failed'})}\n\n"
    except Exception as exc:
        if conn is not None:
            error_payload = finalize_aborted_retry_refresh(
                conn,
                'retry',
                total,
                success_count,
                failed_count,
                failed_list,
                current_account=current_account,
                current_account_counted=current_account_counted,
                error=exc
            )
            yield f"data: {json.dumps(error_payload)}\n\n"
        else:
            failure_message = sanitize_error_details(str(exc)) or '未知错误'
            yield f"data: {json.dumps({'type': 'error', 'message': failure_message, 'refresh_type': 'retry_failed'})}\n\n"
    finally:
        if conn is not None:
            conn.close()
        clear_token_refresh_stop_request()
        release_token_refresh_run_lock(lock_acquired)


def normalize_refresh_account_ids(raw_account_ids: Any) -> List[int]:
    if isinstance(raw_account_ids, str):
        candidates = raw_account_ids.replace('\n', ',').split(',')
    elif isinstance(raw_account_ids, list):
        candidates = raw_account_ids
    else:
        candidates = []

    account_ids = []
    seen_ids = set()
    for account_id in candidates:
        try:
            normalized_id = int(account_id)
        except (TypeError, ValueError):
            continue
        if normalized_id <= 0 or normalized_id in seen_ids:
            continue
        seen_ids.add(normalized_id)
        account_ids.append(normalized_id)
    return account_ids


def prune_expired_selected_refresh_tasks(now: float) -> None:
    expired_before = now - SELECTED_REFRESH_TASK_TTL_SECONDS
    expired_task_ids = [
        task_id
        for task_id, task in selected_refresh_tasks.items()
        if float(task.get('created_at') or 0) < expired_before
    ]
    for task_id in expired_task_ids:
        selected_refresh_tasks.pop(task_id, None)


def create_selected_refresh_task(account_ids: List[int]) -> str:
    now = time.time()
    with selected_refresh_tasks_lock:
        prune_expired_selected_refresh_tasks(now)
        while True:
            task_id = secrets.token_urlsafe(24)
            if task_id not in selected_refresh_tasks:
                break
        selected_refresh_tasks[task_id] = {
            'account_ids': list(account_ids),
            'created_at': now,
        }
    return task_id


def pop_selected_refresh_task(task_id: str) -> Optional[List[int]]:
    normalized_task_id = str(task_id or '').strip()
    if not normalized_task_id:
        return None

    now = time.time()
    with selected_refresh_tasks_lock:
        prune_expired_selected_refresh_tasks(now)
        task = selected_refresh_tasks.pop(normalized_task_id, None)

    if not task:
        return None
    return normalize_refresh_account_ids(task.get('account_ids') or [])


def stream_selected_refresh_task_events(task_id: str):
    import json

    account_ids = pop_selected_refresh_task(task_id)
    if account_ids is None:
        payload = {
            'type': 'error',
            'message': '刷新任务不存在或已过期',
            'refresh_type': 'manual_selected',
        }
        yield f"data: {json.dumps(payload)}\n\n"
        return

    yield from stream_selected_refresh_events(account_ids)


def stream_selected_refresh_events(account_ids: List[int]):
    import json

    conn = None
    lock_acquired = False
    accounts: List[sqlite3.Row] = []
    delay_seconds = 0
    total = 0
    success_count = 0
    failed_count = 0
    failed_list: List[Dict[str, Any]] = []
    current_account = None
    current_account_counted = False

    if not account_ids:
        yield f"data: {json.dumps({'type': 'error', 'message': '请选择要刷新的账号', 'refresh_type': 'manual_selected'})}\n\n"
        return

    try:
        acquire_token_refresh_run_lock()
        lock_acquired = True
        clear_token_refresh_stop_request()
        conn = connect_database(DATABASE)

        cleanup_refresh_logs(conn)
        conn.commit()

        accounts = load_selected_outlook_accounts_for_refresh(conn, account_ids)
        delay_seconds = get_refresh_delay_seconds(conn)
        total = len(accounts)

        yield f"data: {json.dumps({'type': 'start', 'total': total, 'delay_seconds': delay_seconds, 'refresh_type': 'manual_selected'})}\n\n"

        for index, account in enumerate(accounts, 1):
            if is_token_refresh_stop_requested():
                yield f"data: {json.dumps(build_stopped_refresh_payload(total, success_count, failed_count, failed_list, delay_seconds=delay_seconds, refresh_type='manual_selected'))}\n\n"
                return

            current_account = account
            current_account_counted = False
            yield f"data: {json.dumps({'type': 'progress', 'current': index, 'total': total, 'account_id': account['id'], 'email': account['email'], 'success_count': success_count, 'failed_count': failed_count})}\n\n"

            result = refresh_outlook_account_token(account, 'manual_selected', db_conn=conn)
            conn.commit()

            if result.get('success'):
                success_count += 1
            else:
                failed_count += 1
                failed_list.append({
                    'id': account['id'],
                    'email': account['email'],
                    'error': result.get('error_message') or '未知错误',
                })
            current_account_counted = True

            event = build_refresh_account_result_event(account, result, index, total, success_count, failed_count)
            yield f"data: {json.dumps(event)}\n\n"

            if is_token_refresh_stop_requested():
                yield f"data: {json.dumps(build_stopped_refresh_payload(total, success_count, failed_count, failed_list, delay_seconds=delay_seconds, refresh_type='manual_selected'))}\n\n"
                return

            current_account = None

            if index < total and delay_seconds > 0:
                yield f"data: {json.dumps({'type': 'delay', 'seconds': delay_seconds, 'refresh_type': 'manual_selected'})}\n\n"
                if not wait_refresh_delay(delay_seconds):
                    yield f"data: {json.dumps(build_stopped_refresh_payload(total, success_count, failed_count, failed_list, delay_seconds=delay_seconds, refresh_type='manual_selected'))}\n\n"
                    return

        yield f"data: {json.dumps({'type': 'complete', 'total': total, 'success_count': success_count, 'failed_count': failed_count, 'failed_list': failed_list, 'delay_seconds': delay_seconds, 'refresh_type': 'manual_selected'})}\n\n"
    except TokenRefreshInProgressError as exc:
        yield f"data: {json.dumps({'type': 'conflict', 'message': str(exc), 'refresh_type': 'manual_selected'})}\n\n"
    except Exception as exc:
        failure_message = sanitize_error_details(str(exc)) or '未知错误'
        if conn is not None and current_account is not None and not current_account_counted:
            failed_count += 1
            failed_list.append({
                'id': current_account['id'],
                'email': current_account['email'],
                'error': failure_message,
            })
            try:
                log_refresh_result(
                    current_account['id'],
                    current_account['email'],
                    'manual_selected',
                    'failed',
                    failure_message,
                    db_conn=conn
                )
                conn.commit()
            except Exception as log_error:
                try:
                    conn.rollback()
                except Exception:
                    pass
                print(f"记录异常批量刷新结果失败: {str(log_error)}")
        yield f"data: {json.dumps({'type': 'error', 'message': failure_message, 'total': total, 'success_count': success_count, 'failed_count': failed_count, 'failed_list': failed_list, 'refresh_type': 'manual_selected'})}\n\n"
    finally:
        if conn is not None:
            conn.close()
        clear_token_refresh_stop_request()
        release_token_refresh_run_lock(lock_acquired)


@app.route('/api/accounts/refresh-all', methods=['GET'])
@login_required
def api_refresh_all_accounts():
    """刷新所有账号的 token（流式响应，实时返回进度）"""
    return Response(stream_full_refresh_events('manual_all', 'manual'), mimetype='text/event-stream')


@app.route('/api/accounts/<int:account_id>/retry-refresh', methods=['POST'])
@login_required
def api_retry_refresh_account(account_id):
    """重试单个失败账号的刷新"""
    return api_refresh_account(account_id)


@app.route('/api/accounts/refresh-failed-stream', methods=['GET'])
@login_required
def api_refresh_failed_accounts_stream():
    """流式重试所有失败账号"""
    return Response(stream_failed_refresh_events(), mimetype='text/event-stream')


@app.route('/api/accounts/refresh-selected-stream', methods=['POST'])
@login_required
def api_create_refresh_selected_accounts_stream_task():
    """初始化选中账号流式刷新任务。"""
    data = request.get_json(silent=True) or {}
    account_ids = normalize_refresh_account_ids(data.get('account_ids') or [])
    if not account_ids:
        return jsonify({'success': False, 'error': '请选择要刷新的账号'})

    task_id = create_selected_refresh_task(account_ids)
    return jsonify({
        'success': True,
        'task_id': task_id,
        'stream_url': f'/api/accounts/refresh-selected-stream/{task_id}',
    })


@app.route('/api/accounts/refresh-selected-stream/<task_id>', methods=['GET'])
@login_required
def api_refresh_selected_accounts_task_stream(task_id):
    """订阅选中账号流式刷新任务。"""
    return Response(stream_selected_refresh_task_events(task_id), mimetype='text/event-stream')


@app.route('/api/accounts/refresh-selected-stream', methods=['GET'])
@login_required
def api_refresh_selected_accounts_stream():
    """选中账号流式刷新需先通过 POST 初始化任务。"""
    return Response(stream_selected_refresh_task_events(''), mimetype='text/event-stream')


@app.route('/api/accounts/refresh-failed', methods=['POST'])
@login_required
def api_refresh_failed_accounts():
    """重试所有失败的账号"""
    cleanup_refresh_logs()
    db = get_db()
    accounts = load_failed_outlook_accounts_for_refresh(db)

    success_count = 0
    failed_count = 0
    failed_list = []

    for account in accounts:
        result = refresh_outlook_account_token(account, 'retry')
        if result['success']:
            success_count += 1
        else:
            failed_count += 1
            failed_list.append({
                'id': account['id'],
                'email': account['email'],
                'error': result.get('error_message') or '未知错误'
            })

    return jsonify({
        'success': True,
        'total': len(accounts),
        'success_count': success_count,
        'failed_count': failed_count,
        'failed_list': failed_list
    })


@app.route('/api/accounts/trigger-scheduled-refresh', methods=['GET'])
@login_required
def api_trigger_scheduled_refresh():
    """手动触发定时刷新（支持强制刷新）"""
    import json

    force = request.args.get('force', 'false').lower() == 'true'

    snapshot_type = 'manual_all' if force else 'scheduled'
    log_type = 'manual' if force else 'scheduled'
    return Response(
        stream_full_refresh_events(snapshot_type, log_type, due_only=not force),
        mimetype='text/event-stream',
    )


@app.route('/api/accounts/stop-full-refresh', methods=['POST'])
@login_required
def api_stop_full_refresh():
    """请求停止当前全量刷新任务。"""
    if not token_refresh_run_lock.locked():
        clear_token_refresh_stop_request()
        return jsonify({
            'success': False,
            'message': '当前没有进行中的全量刷新任务'
        }), 409

    request_token_refresh_stop()
    return jsonify({
        'success': True,
        'message': TOKEN_REFRESH_STOP_REQUESTED_MESSAGE,
    })



def serialize_refresh_log_row(row):
    account_email = row['current_account_email'] or row['log_account_email']
    token_rotated = bool(row['token_rotated']) if row['token_rotated'] is not None else None
    payload = {
        'id': row['id'],
        'account_id': row['account_id'],
        'account_email': account_email,
        'refresh_type': row['refresh_type'],
        'status': row['status'],
        'token_rotated': token_rotated,
        'message': (build_refresh_success_message(token_rotated) if row['status'] == 'success'
                    else row['error_message'] or '刷新失败'),
        'error_message': row['error_message'],
        'created_at': row['created_at']
    }
    if 'refresh_token_expires_at' in row.keys():
        payload['refresh_token_expires_at'] = row['refresh_token_expires_at']
        payload['refresh_token_warning'] = (
            get_refresh_token_rotation_warning(
                row['refresh_token_expires_at'],
                warning_window_days=get_refresh_token_expiry_window_days(),
            )
            if row['has_refresh_token'] else ''
        )
    return payload


@app.route('/api/accounts/refresh-logs', methods=['GET'])
@login_required
def api_get_refresh_logs():
    """获取所有账号的刷新历史（只返回全量刷新：manual 和 scheduled，近半年）"""
    db = get_db()
    limit, offset = parse_log_pagination(
        request.args.get('limit'),
        request.args.get('offset'),
    )

    cursor = db.execute('''
        SELECT
            l.id,
            l.account_id,
            l.account_email AS log_account_email,
            a.email AS current_account_email,
            l.refresh_type,
            l.status,
            l.token_rotated,
            l.error_message,
            l.created_at,
            a.refresh_token_expires_at,
            CASE WHEN COALESCE(TRIM(a.refresh_token), '') <> '' THEN 1 ELSE 0 END AS has_refresh_token
        FROM account_refresh_logs l
        LEFT JOIN accounts a ON l.account_id = a.id
        WHERE l.refresh_type IN ('manual', 'scheduled')
        AND l.created_at >= datetime('now', '-6 months')
        ORDER BY l.created_at DESC, l.id DESC
        LIMIT ? OFFSET ?
    ''', (limit, offset))

    logs = []
    for row in cursor.fetchall():
        logs.append(serialize_refresh_log_row(row))

    return jsonify({'success': True, 'logs': logs})


@app.route('/api/accounts/<int:account_id>/refresh-logs', methods=['GET'])
@login_required
def api_get_account_refresh_logs(account_id):
    """获取单个账号的刷新历史"""
    db = get_db()
    limit, offset = parse_log_pagination(
        request.args.get('limit'),
        request.args.get('offset'),
        default_limit=50,
    )

    cursor = db.execute('''
        SELECT
            l.id,
            l.account_id,
            l.account_email AS log_account_email,
            a.email AS current_account_email,
            l.refresh_type,
            l.status,
            l.token_rotated,
            l.error_message,
            l.created_at,
            a.refresh_token_expires_at,
            CASE WHEN COALESCE(TRIM(a.refresh_token), '') <> '' THEN 1 ELSE 0 END AS has_refresh_token
        FROM account_refresh_logs l
        LEFT JOIN accounts a ON l.account_id = a.id
        WHERE l.account_id = ?
        ORDER BY l.created_at DESC, l.id DESC
        LIMIT ? OFFSET ?
    ''', (account_id, limit, offset))

    logs = []
    for row in cursor.fetchall():
        logs.append(serialize_refresh_log_row(row))

    return jsonify({'success': True, 'logs': logs})


@app.route('/api/accounts/refresh-logs/failed', methods=['GET'])
@login_required
def api_get_failed_refresh_logs():
    """获取所有失败的刷新记录"""
    db = get_db()

    cursor = db.execute('''
        SELECT
            a.id AS account_id,
            a.email AS account_email,
            a.status AS account_status,
            a.last_refresh_status AS status,
            a.last_refresh_error AS error_message,
            a.last_refresh_at AS created_at
        FROM accounts a
        WHERE a.status = 'active'
          AND COALESCE(a.account_type, 'outlook') = 'outlook'
          AND COALESCE(NULLIF(a.last_refresh_status, ''), 'never') = 'failed'
        ORDER BY a.last_refresh_at DESC, a.id DESC
    ''')

    logs = []
    for row in cursor.fetchall():
        logs.append({
            'id': row['account_id'],
            'account_id': row['account_id'],
            'account_email': row['account_email'],
            'account_status': row['account_status'],
            'refresh_type': 'latest',
            'status': row['status'] or 'failed',
            'error_message': row['error_message'],
            'created_at': row['created_at']
        })

    return jsonify({'success': True, 'logs': logs})


@app.route('/api/accounts/forwarding-logs', methods=['GET'])
@login_required
def api_get_forwarding_logs():
    """获取最近的转发记录"""
    db = get_db()
    limit, offset = parse_log_pagination(
        request.args.get('limit'),
        request.args.get('offset'),
    )

    cursor = db.execute('''
        SELECT * FROM forwarding_logs
        WHERE created_at >= datetime('now', '-6 months')
        ORDER BY created_at DESC
        LIMIT ? OFFSET ?
    ''', (limit, offset))

    logs = []
    for row in cursor.fetchall():
        logs.append({
            'id': row['id'],
            'account_id': row['account_id'],
            'account_email': row['account_email'],
            'message_id': row['message_id'],
            'channel': row['channel'],
            'status': row['status'],
            'error_message': row['error_message'],
            'created_at': row['created_at']
        })

    return jsonify({'success': True, 'logs': logs})


@app.route('/api/accounts/forwarding-logs/failed', methods=['GET'])
@login_required
def api_get_failed_forwarding_logs():
    """获取最近失败的转发记录"""
    db = get_db()
    limit, offset = parse_log_pagination(
        request.args.get('limit'),
        request.args.get('offset'),
    )

    cursor = db.execute('''
        SELECT * FROM forwarding_logs
        WHERE status = 'failed'
        AND created_at >= datetime('now', '-6 months')
        ORDER BY created_at DESC
        LIMIT ? OFFSET ?
    ''', (limit, offset))

    logs = []
    for row in cursor.fetchall():
        logs.append({
            'id': row['id'],
            'account_id': row['account_id'],
            'account_email': row['account_email'],
            'message_id': row['message_id'],
            'channel': row['channel'],
            'status': row['status'],
            'error_message': row['error_message'],
            'created_at': row['created_at']
        })

    return jsonify({'success': True, 'logs': logs})


@app.route('/api/accounts/<int:account_id>/forwarding-logs', methods=['GET'])
@login_required
def api_get_account_forwarding_logs(account_id):
    """获取单个账号的转发记录"""
    db = get_db()
    account = get_account_by_id(account_id)
    if not account:
        return jsonify({'success': False, 'error': '账号不存在'}), 404
    limit, offset = parse_log_pagination(
        request.args.get('limit'),
        request.args.get('offset'),
    )
    failed_only = str(request.args.get('failed_only', '')).strip().lower() in ('1', 'true', 'yes', 'on')

    query = '''
        SELECT * FROM forwarding_logs
        WHERE account_id = ?
        AND created_at >= datetime('now', '-6 months')
    '''
    params = [account_id]
    if failed_only:
        query += " AND status = 'failed'"
    query += '''
        ORDER BY created_at DESC
        LIMIT ? OFFSET ?
    '''
    params.extend([limit, offset])

    cursor = db.execute(query, tuple(params))

    logs = []
    for row in cursor.fetchall():
        logs.append({
            'id': row['id'],
            'account_id': row['account_id'],
            'account_email': row['account_email'],
            'message_id': row['message_id'],
            'channel': row['channel'],
            'status': row['status'],
            'error_message': row['error_message'],
            'created_at': row['created_at']
        })

    return jsonify({
        'success': True,
        'logs': logs,
        'account': {
            'id': account['id'],
            'email': account.get('email', ''),
            'status': account.get('status', 'active'),
            'forward_enabled': bool(account.get('forward_enabled')),
            'forward_last_checked_at': account.get('forward_last_checked_at', ''),
        }
    })


@app.route('/api/accounts/refresh-stats', methods=['GET'])
@login_required
def api_get_refresh_stats():
    """获取刷新统计信息（统计当前失败状态的邮箱数量）"""
    return jsonify({'success': True, 'stats': build_refresh_stats()})


@app.route('/api/accounts/refresh-status-list', methods=['GET'])
@login_required
def api_get_refresh_status_list():
    """获取 Token 刷新管理所需的账号状态列表。"""
    q = request.args.get('q', '')
    status = request.args.get('status', 'all')
    page = request.args.get('page', 1, type=int)
    page_size = request.args.get('page_size', 100, type=int)

    payload = query_refreshable_accounts(
        get_db(),
        search=q,
        refresh_status=status,
        page=page,
        page_size=page_size,
    )
    payload['stats'] = build_refresh_stats(get_db())
    return jsonify({'success': True, **payload})


# ==================== 邮件 API ====================



# ==================== Email Deletion Helpers ====================

_GRAPH_DELETE_REAUTH_MARKERS = (
    'authorization_requestdenied',
    'erroraccessdenied',
    'access is denied',
    'insufficient privileges',
    'authorization has been denied',
    'mail.readwrite',
)


def is_graph_delete_reauthorization_error(status_code: Any, error_body: Any) -> bool:
    """判断删除失败是否因为缺少邮件写权限或授权失效，需要重新授权。"""
    try:
        code = int(status_code or 0)
    except (TypeError, ValueError):
        code = 0
    if code in {401, 403}:
        return True
    try:
        details_text = json.dumps(error_body, ensure_ascii=True).lower()
    except Exception:
        details_text = str(error_body or '').lower()
    return any(marker in details_text for marker in _GRAPH_DELETE_REAUTH_MARKERS)


def delete_emails_graph(client_id: str, refresh_token: str, message_ids: List[str], proxy_url: str = None,
                        fallback_proxy_urls: List[str] = None,
                        account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """通过 Graph API 批量删除邮件（永久删除）"""
    access_token = get_access_token_graph(
        client_id, refresh_token, proxy_url, fallback_proxy_urls,
        required_scope='https://graph.microsoft.com/Mail.ReadWrite',
        account=account,
    )
    if not access_token:
        return {
            "success": False,
            "success_count": 0,
            "failed_count": len(message_ids or []),
            "deleted_ids": [],
            "updated_ids": [],
            "error": "获取 Access Token 失败",
            "errors": ["获取 Access Token 失败"],
        }

    headers = {
        'Authorization': f'Bearer {access_token}',
        'Content-Type': 'application/json'
    }

    # Graph API 不支持一次性批量删除所有邮件，需要逐个删除
    # 但可以使用 batch 请求来优化
    # https://learn.microsoft.com/en-us/graph/json-batching

    # 限制每批次请求数量（Graph API 限制为 20）
    BATCH_SIZE = 20
    success_count = 0
    failed_count = 0
    deleted_ids: List[str] = []
    errors = []

    for i in range(0, len(message_ids), BATCH_SIZE):
        batch = message_ids[i:i + BATCH_SIZE]

        # 构造 batch 请求 body
        batch_requests = []
        for idx, msg_id in enumerate(batch):
            batch_requests.append({
                "id": str(idx),
                "method": "DELETE",
                "url": f"/me/messages/{msg_id}"
            })

        try:
            response = request_with_proxy_failover(
                'post',
                "https://graph.microsoft.com/v1.0/$batch",
                headers=headers,
                json={"requests": batch_requests},
                timeout=30,
                proxy_url=proxy_url,
                fallback_proxy_urls=fallback_proxy_urls,
            )
        except Exception as exc:
            failed_count += len(batch)
            error_payload = build_error_payload(
                'EMAIL_DELETE_FAILED',
                '删除邮件失败',
                type(exc).__name__,
                500,
                str(exc),
            )
            errors.extend({'id': str(message_id), 'error': error_payload} for message_id in batch)
            continue

        if response.status_code != 200:
            failed_count += len(batch)
            error_payload = build_error_payload(
                'EMAIL_DELETE_FAILED',
                '删除邮件失败',
                'GraphAPIError',
                response.status_code,
                get_response_details(response),
            )
            errors.extend({'id': str(message_id), 'error': error_payload} for message_id in batch)
            continue

        results = response.json().get("responses", [])
        for res in results:
            msg_id = batch[int(res['id'])]
            status_code = int(res.get('status') or 0)
            if status_code in (200, 204):
                success_count += 1
                deleted_ids.append(str(msg_id))
            else:
                failed_count += 1
                error_body = res.get('body') or ''
                if is_graph_delete_reauthorization_error(status_code, error_body):
                    message = '删除邮件失败：账号缺少邮件写权限（Mail.ReadWrite）或授权已失效，请对该账号重新授权后重试'
                    code = 'EMAIL_DELETE_REAUTH_REQUIRED'
                else:
                    message = '删除邮件失败'
                    code = 'EMAIL_DELETE_FAILED'
                errors.append({
                    'id': str(msg_id),
                    'error': build_error_payload(
                        code,
                        message,
                        'GraphAPIError',
                        status_code or 500,
                        error_body or '批处理返回空响应',
                    )
                })

    return {
        "success": failed_count == 0,
        "success_count": success_count,
        "failed_count": failed_count,
        "deleted_ids": deleted_ids,
        "updated_ids": deleted_ids,
        "errors": errors,
    }


def delete_emails_imap(email_addr: str, client_id: str, refresh_token: str, message_ids: List[str], server: str,
                       proxy_url: str = None, fallback_proxy_urls: List[str] = None,
                       items: List[Dict[str, Any]] = None) -> Dict[str, Any]:
    """通过 OAuth IMAP 删除邮件（永久删除）。"""
    normalized_items = list(items or [])
    if not normalized_items:
        for message_id in message_ids or []:
            text_id = str(message_id or '').strip()
            if not text_id:
                continue
            normalized_items.append({
                'id': text_id,
                'folder': 'inbox',
                'id_mode': 'uid',
            })

    result = delete_emails_imap_batch(
        email_addr,
        client_id,
        refresh_token,
        normalized_items,
        server,
        proxy_url,
        fallback_proxy_urls,
    )
    if result.get('errors') and not result.get('error'):
        first_error = result['errors'][0]
        if isinstance(first_error, dict):
            nested = first_error.get('error')
            if isinstance(nested, dict):
                result['error'] = nested.get('message') or nested
            else:
                result['error'] = nested or first_error
        else:
            result['error'] = first_error
    return result


VALID_MAIL_FOLDERS = {'inbox', 'junkemail', 'deleteditems', 'all'}


def normalize_folder_name(folder: str) -> str:
    value = (folder or 'inbox').strip().lower()
    if value in {'both', 'combined'}:
        return 'all'
    if value in {'trash'}:
        return 'deleteditems'
    return value or 'inbox'


def get_query_arg_preserve_plus(name: str, default: str = '') -> str:
    raw_query = request.query_string.decode('utf-8', errors='ignore')
    if raw_query:
        for chunk in raw_query.split('&'):
            if not chunk:
                continue
            key, sep, value = chunk.partition('=')
            if unquote(key) == name:
                return unquote(value) if sep else ''
    return request.args.get(name, default)


def normalize_email_action_items(raw_items: Any, fallback_folder: str = 'inbox') -> List[Dict[str, str]]:
    normalized_items: List[Dict[str, str]] = []
    for raw_item in raw_items or []:
        if isinstance(raw_item, dict):
            message_id = str(raw_item.get('id') or raw_item.get('message_id') or '').strip()
            folder = normalize_folder_name(raw_item.get('folder', fallback_folder))
            id_mode = str(raw_item.get('id_mode') or '').strip().lower()
        else:
            message_id = str(raw_item or '').strip()
            folder = normalize_folder_name(fallback_folder)
            id_mode = ''

        if not message_id:
            continue

        normalized_items.append({
            'id': message_id,
            'folder': folder,
            'id_mode': id_mode,
        })
    return normalized_items


def unwrap_email_action_error(entry: Any) -> Any:
    """从 {'id': ..., 'error': ...} 包装条目中提取用户可见的错误信息。"""
    if isinstance(entry, dict):
        inner = entry.get('error')
        if isinstance(inner, dict) and inner.get('message'):
            return inner
        if isinstance(inner, str) and inner.strip():
            return inner
    return entry


def merge_email_action_results(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    merged_updated_ids: List[str] = []
    merged_deleted_ids: List[str] = []
    merged_errors: List[Any] = []
    success_count = 0
    failed_count = 0

    for result in results or []:
        success_count += int(result.get('success_count', 0) or 0)
        failed_count += int(result.get('failed_count', 0) or 0)
        merged_updated_ids.extend([str(item) for item in (result.get('updated_ids') or []) if str(item)])
        merged_deleted_ids.extend([str(item) for item in (result.get('deleted_ids') or []) if str(item)])
        merged_errors.extend(result.get('errors') or [])

    deduped_updated_ids = list(dict.fromkeys(merged_updated_ids))
    deduped_deleted_ids = list(dict.fromkeys(merged_deleted_ids or deduped_updated_ids))
    merged_result = {
        'success': failed_count == 0,
        'success_count': success_count,
        'failed_count': failed_count,
        'updated_ids': deduped_updated_ids,
        'deleted_ids': deduped_deleted_ids,
        'errors': merged_errors,
    }
    if merged_errors:
        merged_result['error'] = unwrap_email_action_error(merged_errors[0])
    return merged_result


def mark_retained_normal_mail_rows_read(account: Dict[str, Any], items: List[Dict[str, str]],
                                        result: Dict[str, Any], fallback_id_mode: str = '',
                                        db=None) -> int:
    account_id = int((account or {}).get('id') or 0)
    updated_ids = {
        str(message_id or '').strip()
        for message_id in (result or {}).get('updated_ids') or []
        if str(message_id or '').strip()
    }
    if not account_id or not updated_ids:
        return 0

    keys = []
    seen_keys = set()
    for item in items or []:
        message_id = str((item or {}).get('id') or '').strip()
        if message_id not in updated_ids:
            continue

        folder = normalize_folder_name((item or {}).get('folder', 'inbox'))
        id_mode = str((item or {}).get('id_mode') or fallback_id_mode or '').strip().lower()
        if not id_mode:
            continue

        key = (account_id, folder, message_id, id_mode)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        keys.append(key)

    if not keys:
        return 0

    database = db or get_db()
    updated_count = 0
    for key in keys:
        cursor = database.execute(
            '''
            UPDATE retained_normal_mail_messages
            SET is_read = 1, updated_at = CURRENT_TIMESTAMP
            WHERE account_id = ? AND folder = ? AND provider_message_id = ? AND id_mode = ?
            ''',
            key
        )
        updated_count += max(0, cursor.rowcount or 0)
    database.commit()
    return updated_count


def get_successfully_deleted_message_ids(result: Dict[str, Any], requested_ids: List[str]) -> List[str]:
    if not (result or {}).get('success'):
        return []

    for field_name in ('deleted_ids', 'updated_ids'):
        explicit_ids = [
            str(message_id or '').strip()
            for message_id in (result or {}).get(field_name) or []
            if str(message_id or '').strip()
        ]
        if explicit_ids:
            return list(dict.fromkeys(explicit_ids))

    normalized_requested = [
        str(message_id or '').strip()
        for message_id in requested_ids or []
        if str(message_id or '').strip()
    ]
    if not normalized_requested:
        return []

    success_count = int((result or {}).get('success_count', len(normalized_requested)) or 0)
    failed_count = int((result or {}).get('failed_count', 0) or 0)
    if failed_count == 0 and success_count == len(normalized_requested):
        return list(dict.fromkeys(normalized_requested))
    return []


def delete_retained_normal_mail_rows(account: Dict[str, Any], requested_ids: List[str],
                                     result: Dict[str, Any], fallback_id_mode: str = '',
                                     db=None) -> int:
    account_id = int((account or {}).get('id') or 0)
    deleted_ids = get_successfully_deleted_message_ids(result, requested_ids)
    if not account_id or not deleted_ids:
        return 0

    database = db or get_db()
    id_mode = str(fallback_id_mode or '').strip().lower()
    deleted_count = 0
    for message_id in deleted_ids:
        if id_mode:
            cursor = database.execute(
                '''
                DELETE FROM retained_normal_mail_messages
                WHERE account_id = ? AND provider_message_id = ? AND id_mode = ?
                ''',
                (account_id, message_id, id_mode)
            )
        else:
            cursor = database.execute(
                '''
                DELETE FROM retained_normal_mail_messages
                WHERE account_id = ? AND provider_message_id = ?
                ''',
                (account_id, message_id)
            )
        deleted_count += max(0, cursor.rowcount or 0)
    database.commit()
    return deleted_count


def split_email_action_items_by_method(items: List[Dict[str, str]], method: str) -> tuple[List[Dict[str, str]], List[Dict[str, str]]]:
    graph_items = []
    imap_items = []
    for item in items:
        id_mode = str(item.get('id_mode') or '').strip().lower()
        if id_mode == 'graph':
            graph_items.append(item)
        elif id_mode in {'uid', 'sequence'}:
            imap_items.append(item)
        elif method == 'graph':
            graph_items.append(item)
        else:
            imap_items.append(item)
    return graph_items, imap_items


def mark_imap_account_emails_read(account: Dict[str, Any], items: List[Dict[str, str]],
                                  proxy_url: str) -> Dict[str, Any]:
    result = mark_emails_read_imap_generic_result(
        account['email'],
        account.get('imap_password', ''),
        account.get('imap_host', ''),
        items,
        account.get('imap_port', 993),
        account.get('provider', 'custom'),
        proxy_url
    )
    mark_retained_normal_mail_rows_read(account, items, result, fallback_id_mode='uid')
    return result


def mark_graph_items_read(account: Dict[str, Any], items: List[Dict[str, str]],
                          proxy_url: str, fallback_proxy_urls: List[str]) -> Dict[str, Any]:
    result = mark_emails_read_graph_result(
        account['client_id'],
        account['refresh_token'],
        [item['id'] for item in items],
        proxy_url,
        fallback_proxy_urls,
        account=account,
    )
    mark_retained_normal_mail_rows_read(account, items, result, fallback_id_mode='graph')
    return result


def mark_oauth_imap_items_read(account: Dict[str, Any], items: List[Dict[str, str]],
                               proxy_url: str, fallback_proxy_urls: List[str]) -> Dict[str, Any]:
    result = mark_emails_read_imap_batch(
        account['email'], account['client_id'], account['refresh_token'],
        items, IMAP_SERVER_NEW, proxy_url, fallback_proxy_urls,
        account_record=account,
    )
    if not result.get('success') and result.get('success_count', 0) == 0:
        result = mark_emails_read_imap_batch(
            account['email'], account['client_id'], account['refresh_token'],
            items, IMAP_SERVER_OLD, proxy_url, fallback_proxy_urls,
            account_record=account,
        )
    mark_retained_normal_mail_rows_read(account, items, result, fallback_id_mode='uid')
    return result


def delete_imap_account_emails(account: Dict[str, Any], items: List[Dict[str, str]],
                               proxy_url: str) -> Dict[str, Any]:
    result = delete_emails_imap_generic_result(
        account['email'],
        account.get('imap_password', ''),
        account.get('imap_host', ''),
        items,
        account.get('imap_port', 993),
        account.get('provider', 'custom'),
        proxy_url,
    )
    delete_retained_normal_mail_rows(
        account,
        [item['id'] for item in items],
        result,
        fallback_id_mode='uid',
    )
    return result


def delete_graph_items(account: Dict[str, Any], items: List[Dict[str, str]],
                       proxy_url: str, fallback_proxy_urls: List[str]) -> Dict[str, Any]:
    result = delete_emails_graph(
        account['client_id'],
        account['refresh_token'],
        [item['id'] for item in items],
        proxy_url,
        fallback_proxy_urls,
        account=account,
    )
    delete_retained_normal_mail_rows(
        account,
        [item['id'] for item in items],
        result,
        fallback_id_mode='graph',
    )
    return result


def delete_oauth_imap_items(account: Dict[str, Any], items: List[Dict[str, str]],
                            proxy_url: str, fallback_proxy_urls: List[str]) -> Dict[str, Any]:
    result = delete_emails_imap(
        account['email'],
        account['client_id'],
        account['refresh_token'],
        [item['id'] for item in items],
        IMAP_SERVER_NEW,
        proxy_url,
        fallback_proxy_urls,
        items=items,
    )
    if not result.get('success') and result.get('success_count', 0) == 0:
        result = delete_emails_imap(
            account['email'],
            account['client_id'],
            account['refresh_token'],
            [item['id'] for item in items],
            IMAP_SERVER_OLD,
            proxy_url,
            fallback_proxy_urls,
            items=items,
        )
    delete_retained_normal_mail_rows(
        account,
        [item['id'] for item in items],
        result,
        fallback_id_mode='uid',
    )
    return result


def merge_move_results(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """合并 Graph / IMAP 搬移结果。"""
    merged_moved_ids: List[str] = []
    merged_new_ids: List[str] = []
    merged_errors: List[Any] = []
    success_count = 0
    failed_count = 0
    for result in results or []:
        success_count += int(result.get('success_count', 0) or 0)
        failed_count += int(result.get('failed_count', 0) or 0)
        merged_moved_ids.extend([str(item) for item in (result.get('moved_ids') or []) if str(item)])
        merged_new_ids.extend([str(item) for item in (result.get('new_message_ids') or []) if str(item)])
        merged_errors.extend(result.get('errors') or [])

    merged = {
        'success': failed_count == 0 and success_count > 0,
        'success_count': success_count,
        'failed_count': failed_count,
        'moved_ids': list(dict.fromkeys(merged_moved_ids)),
        'new_message_ids': list(dict.fromkeys(merged_new_ids)),
        'errors': merged_errors,
    }
    if merged_errors:
        first_error = merged_errors[0]
        merged['error'] = unwrap_email_action_error(first_error)
    return merged


def move_emails_graph(client_id: str, refresh_token: str, items: List[Dict[str, str]],
                      destination: str = 'inbox', proxy_url: str = None,
                      fallback_proxy_urls: List[str] = None,
                      account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """通过 Graph API 批量移动邮件（$batch，每批 20 个）。"""
    access_token = get_access_token_graph(
        client_id, refresh_token, proxy_url, fallback_proxy_urls,
        required_scope='https://graph.microsoft.com/Mail.ReadWrite',
        account=account,
    )
    if not access_token:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'moved_ids': [],
            'new_message_ids': [],
            'errors': [build_error_payload(
                'GRAPH_TOKEN_FAILED', '获取 Access Token 失败', 'GraphAPIError', 401, ''
            )],
        }

    headers = {
        'Authorization': f'Bearer {access_token}',
        'Content-Type': 'application/json',
    }
    batch_size = 20
    success_count = 0
    failed_count = 0
    moved_ids: List[str] = []
    new_message_ids: List[str] = []
    errors: List[Any] = []

    message_ids = [str(item.get('id') or '').strip() for item in items or []]
    for start in range(0, len(message_ids), batch_size):
        batch = message_ids[start:start + batch_size]
        batch_requests = [
            {
                'id': str(index),
                'method': 'POST',
                'url': f'/me/messages/{quote(message_id, safe="")}/move',
                'headers': {'Content-Type': 'application/json'},
                'body': {'destinationId': destination},
            }
            for index, message_id in enumerate(batch)
        ]

        try:
            response = request_with_proxy_failover(
                'post',
                'https://graph.microsoft.com/v1.0/$batch',
                headers=headers,
                json={'requests': batch_requests},
                timeout=30,
                proxy_url=proxy_url,
                fallback_proxy_urls=fallback_proxy_urls,
            )
        except Exception as exc:
            failed_count += len(batch)
            error_payload = build_error_payload(
                'EMAIL_MOVE_FAILED', '移动邮件失败', type(exc).__name__, 500, str(exc)
            )
            errors.extend({'id': message_id, 'error': error_payload} for message_id in batch)
            continue

        if response.status_code != 200:
            failed_count += len(batch)
            error_payload = build_error_payload(
                'EMAIL_MOVE_FAILED', '移动邮件失败', 'GraphAPIError',
                response.status_code, get_response_details(response),
            )
            errors.extend({'id': message_id, 'error': error_payload} for message_id in batch)
            continue

        for sub_response in response.json().get('responses', []):
            message_id = batch[int(sub_response['id'])]
            status_code = int(sub_response.get('status') or 0)
            if status_code in (200, 201):
                success_count += 1
                moved_ids.append(message_id)
                body = sub_response.get('body') or {}
                if isinstance(body, dict) and body.get('id'):
                    new_message_ids.append(str(body['id']))
                continue

            failed_count += 1
            error_body = sub_response.get('body') or ''
            if is_graph_delete_reauthorization_error(status_code, error_body):
                message = '移动邮件失败：账号缺少邮件写权限（Mail.ReadWrite）或授权已失效，请重新授权后重试'
                code = 'EMAIL_MOVE_REAUTH_REQUIRED'
            else:
                message = '移动邮件失败'
                code = 'EMAIL_MOVE_FAILED'
            errors.append({
                'id': message_id,
                'error': build_error_payload(
                    code, message, 'GraphAPIError', status_code or 500,
                    error_body or '批处理返回空响应',
                )
            })

    return {
        'success': failed_count == 0 and success_count > 0,
        'success_count': success_count,
        'failed_count': failed_count,
        'moved_ids': moved_ids,
        'new_message_ids': new_message_ids,
        'errors': errors,
        'error': errors[0]['error'] if errors else None,
    }


def move_account_emails_to_folder(account: Dict[str, Any], items: List[Dict[str, str]],
                                  destination: str = 'inbox') -> Dict[str, Any]:
    """按账号类型 / id_mode 选择 Graph 或 IMAP 通道把邮件搬到目标文件夹。"""
    proxy_url = get_account_proxy_url(account)
    fallback_proxy_urls = get_account_proxy_failover_urls(account)
    if account.get('account_type') == 'imap':
        return move_emails_imap_generic_result(
            account['email'],
            account.get('imap_password', ''),
            account.get('imap_host', ''),
            items,
            destination=destination,
            imap_port=account.get('imap_port', 993),
            provider=account.get('provider', 'custom'),
            proxy_url=proxy_url,
        )

    graph_items, imap_items = split_email_action_items_by_method(items, 'graph')
    results: List[Dict[str, Any]] = []
    if graph_items:
        results.append(move_emails_graph(
            account['client_id'],
            account['refresh_token'],
            graph_items,
            destination=destination,
            proxy_url=proxy_url,
            fallback_proxy_urls=fallback_proxy_urls,
            account=account,
        ))
    if imap_items:
        imap_result = move_emails_imap_batch(
            account['email'],
            account['client_id'],
            account['refresh_token'],
            imap_items,
            destination=destination,
            server=IMAP_SERVER_NEW,
            proxy_url=proxy_url,
            fallback_proxy_urls=fallback_proxy_urls,
            account_record=account,
        )
        if not imap_result.get('success') and not imap_result.get('success_count'):
            imap_result = move_emails_imap_batch(
                account['email'],
                account['client_id'],
                account['refresh_token'],
                imap_items,
                destination=destination,
                server=IMAP_SERVER_OLD,
                proxy_url=proxy_url,
                fallback_proxy_urls=fallback_proxy_urls,
                account_record=account,
            )
        results.append(imap_result)
    return merge_move_results(results)


def delete_retained_normal_mail_rows_after_move(account: Dict[str, Any],
                                                items: List[Dict[str, str]],
                                                result: Dict[str, Any]) -> int:
    """移动成功后删除本地保留缓存里的源邮件行。

    上游开启普通邮箱本地保留时，列表会先渲染 retained_normal_mail_messages 的缓存行；
    如果搬走后不删缓存，垃圾箱会一直显示旧行，并在“全部”里与收件箱的新副本重复。
    """
    account_id = int((account or {}).get('id') or 0)
    moved_ids = {
        str(item or '').strip()
        for item in (result or {}).get('moved_ids') or []
        if str(item or '').strip()
    }
    if not account_id or not moved_ids:
        return 0

    db = get_db()
    deleted_count = 0
    for item in items or []:
        message_id = str((item or {}).get('id') or '').strip()
        if message_id not in moved_ids:
            continue
        folder = normalize_folder_name((item or {}).get('folder', 'junkemail'))
        id_mode = str((item or {}).get('id_mode') or '').strip().lower()
        sql = (
            'DELETE FROM retained_normal_mail_messages '
            'WHERE account_id = ? AND folder = ? AND provider_message_id = ?'
        )
        params: List[Any] = [account_id, folder, message_id]
        if id_mode:
            sql += ' AND id_mode = ?'
            params.append(id_mode)
        cursor = db.execute(sql, params)
        deleted_count += max(0, cursor.rowcount or 0)
    if deleted_count:
        db.commit()
    return deleted_count


@app.route('/api/emails/not-junk', methods=['POST'])
@login_required
def api_mark_emails_not_junk():
    """把垃圾邮件标记为非垃圾（移回收件箱）。"""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    email_addr = str(data.get('email') or '').strip()
    raw_items = data.get('items') if data.get('items') is not None else data.get('ids', [])
    items = normalize_email_action_items(raw_items, 'junkemail')
    if not email_addr or not items:
        return jsonify({'success': False, 'error': '参数不完整'}), 400
    if any(item['folder'] != 'junkemail' for item in items):
        return jsonify({'success': False, 'error': '只支持把垃圾邮件移回收件箱'}), 400

    account = get_account_by_email(email_addr)
    if not account:
        return jsonify({'success': False, 'error': '账号不存在'}), 404

    result = move_account_emails_to_folder(account, items, 'inbox')
    result['cached_rows_deleted'] = delete_retained_normal_mail_rows_after_move(account, items, result)
    status_code = 200
    if not result.get('success'):
        first_error = result.get('error')
        upstream_status = first_error.get('status') if isinstance(first_error, dict) else None
        status_code = int(upstream_status) if upstream_status in (401, 403, 404) else 502
    return jsonify(result), status_code


def normalize_email_list_item(item: Dict[str, Any], folder: str) -> Dict[str, Any]:
    row = dict(item or {})
    row['subject'] = row.get('subject', '无主题')
    row['from'] = row.get('from', '未知')
    row['to'] = str(row.get('to', '') or '')
    row['date'] = row.get('date', '')
    row['is_read'] = bool(row.get('is_read', False))
    row['has_attachments'] = bool(row.get('has_attachments', False))
    row['body_preview'] = row.get('body_preview', '')
    row['folder'] = row.get('folder') or folder
    row['id_mode'] = row.get('id_mode', '')
    return row


def coerce_retained_mail_text(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, (list, tuple, set)):
        return ', '.join(str(item).strip() for item in value if str(item).strip())
    return str(value)


def coerce_retained_mail_bool(value: Any) -> int:
    if isinstance(value, str):
        return 1 if value.strip().lower() in {'1', 'true', 'yes', 'on'} else 0
    return 1 if bool(value) else 0


def retained_mail_storage_folder(item: Dict[str, Any], request_folder: str) -> str:
    folder_name = normalize_folder_name(request_folder)
    if folder_name == 'all':
        return normalize_folder_name((item or {}).get('folder', 'all'))
    return folder_name


def build_retained_normal_mail_list_row(account_id: int, item: Dict[str, Any],
                                        request_folder: str) -> Optional[Dict[str, Any]]:
    source = dict(item or {})
    provider_message_id = str(source.get('id') or '').strip()
    if not provider_message_id:
        return None

    storage_folder = retained_mail_storage_folder(source, request_folder)
    if not source.get('from') and source.get('sender'):
        source['from'] = source.get('sender')
    if not source.get('to') and source.get('recipients'):
        source['to'] = coerce_retained_mail_text(source.get('recipients'))
    if not source.get('date') and source.get('received_at'):
        source['date'] = source.get('received_at')

    normalized = normalize_email_list_item(source, storage_folder)
    normalized['folder'] = storage_folder
    return {
        'account_id': account_id,
        'folder': normalized['folder'],
        'provider_message_id': provider_message_id,
        'id_mode': str(normalized.get('id_mode') or '').strip().lower(),
        'subject': coerce_retained_mail_text(normalized.get('subject')) or '无主题',
        'sender': coerce_retained_mail_text(normalized.get('from')) or '未知',
        'recipients': coerce_retained_mail_text(normalized.get('to')),
        'recipient_evidence': json.dumps(sorted(recipient_addresses(source))),
        'received_at': coerce_retained_mail_text(normalized.get('date')),
        'received_at_sort': retained_mail_received_at_sort(normalized.get('date')),
        'is_read': coerce_retained_mail_bool(normalized.get('is_read')),
        'has_attachments': coerce_retained_mail_bool(normalized.get('has_attachments')),
        'body_preview': coerce_retained_mail_text(normalized.get('body_preview')),
    }


RETAINED_MAIL_KEY_LOOKUP_CHUNK_SIZE = 200
RETAINED_MAIL_BODY_FETCH_LIMIT = 5


NORMAL_MAIL_LOCAL_RETENTION_SETTING_CACHE: Optional[bool] = None


def normalize_setting_bool(value: Any) -> bool:
    return str(value or '').strip().lower() in {'1', 'true', 'yes', 'on'}


def set_normal_mail_local_retention_enabled_cache(value: Any) -> bool:
    global NORMAL_MAIL_LOCAL_RETENTION_SETTING_CACHE
    NORMAL_MAIL_LOCAL_RETENTION_SETTING_CACHE = normalize_setting_bool(value)
    return NORMAL_MAIL_LOCAL_RETENTION_SETTING_CACHE


def clear_normal_mail_local_retention_enabled_cache():
    global NORMAL_MAIL_LOCAL_RETENTION_SETTING_CACHE
    NORMAL_MAIL_LOCAL_RETENTION_SETTING_CACHE = None


def is_normal_mail_local_retention_enabled() -> bool:
    if NORMAL_MAIL_LOCAL_RETENTION_SETTING_CACHE is None:
        set_normal_mail_local_retention_enabled_cache(
            get_setting('normal_mail_local_retention_enabled', 'false')
        )
    return bool(NORMAL_MAIL_LOCAL_RETENTION_SETTING_CACHE)


def retained_normal_mail_key(row: Dict[str, Any]) -> tuple:
    return (
        int(row.get('account_id') or 0),
        str(row.get('folder') or ''),
        str(row.get('provider_message_id') or ''),
        str(row.get('id_mode') or '').strip().lower(),
    )


def retained_mail_received_at_sort(value: Any) -> float:
    parsed = parse_email_datetime(str(value or ''))
    if not parsed:
        return 0.0
    return parsed.timestamp()


def retained_mail_new_message_identifier(row: Dict[str, Any]) -> Dict[str, str]:
    return {
        'id': str(row.get('provider_message_id') or ''),
        'folder': str(row.get('folder') or ''),
        'id_mode': str(row.get('id_mode') or ''),
    }


def query_existing_retained_normal_mail_keys(rows: List[Dict[str, Any]], db=None) -> set:
    if not rows:
        return set()

    database = db or get_db()
    existing_keys = set()
    for index in range(0, len(rows), RETAINED_MAIL_KEY_LOOKUP_CHUNK_SIZE):
        chunk = rows[index:index + RETAINED_MAIL_KEY_LOOKUP_CHUNK_SIZE]
        clauses = []
        params: List[Any] = [int(chunk[0]['account_id'])]
        for row in chunk:
            clauses.append('(folder = ? AND provider_message_id = ? AND id_mode = ?)')
            params.extend([row['folder'], row['provider_message_id'], row['id_mode']])
        result_rows = database.execute(
            f'''
            SELECT account_id, folder, provider_message_id, id_mode
            FROM retained_normal_mail_messages
            WHERE account_id = ? AND ({' OR '.join(clauses)})
            ''',
            params
        ).fetchall()
        existing_keys.update(retained_normal_mail_key(dict(row)) for row in result_rows)
    return existing_keys


def find_new_retained_normal_mail_identifiers(account: Dict[str, Any], folder: str,
                                              items: List[Dict[str, Any]], db=None) -> List[Dict[str, str]]:
    account_id = int((account or {}).get('id') or 0)
    if not account_id:
        return []

    unique_rows = []
    seen_keys = set()
    for item in items or []:
        row = build_retained_normal_mail_list_row(account_id, item, folder)
        if row is None:
            continue
        key = retained_normal_mail_key(row)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        unique_rows.append(row)

    existing_keys = query_existing_retained_normal_mail_keys(unique_rows, db)
    return [
        retained_mail_new_message_identifier(row)
        for row in unique_rows
        if retained_normal_mail_key(row) not in existing_keys
    ]


def upsert_retained_normal_mail_list_items(account: Dict[str, Any], folder: str,
                                           items: List[Dict[str, Any]], db=None) -> int:
    account_id = int((account or {}).get('id') or 0)
    if not account_id:
        return 0

    rows = [
        row for row in (
            build_retained_normal_mail_list_row(account_id, item, folder)
            for item in (items or [])
        )
        if row is not None
    ]
    if not rows:
        return 0

    database = db or get_db()
    database.executemany(
        '''
        INSERT INTO retained_normal_mail_messages (
            account_id, folder, provider_message_id, id_mode,
            subject, sender, recipients, recipient_evidence, received_at, received_at_sort,
            is_read, has_attachments, body_preview,
            list_cached, list_cached_at, last_synced_at, updated_at
        )
        VALUES (
            :account_id, :folder, :provider_message_id, :id_mode,
            :subject, :sender, :recipients, :recipient_evidence, :received_at, :received_at_sort,
            :is_read, :has_attachments, :body_preview,
            1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        )
        ON CONFLICT(account_id, folder, provider_message_id, id_mode)
        DO UPDATE SET
            subject = excluded.subject,
            sender = excluded.sender,
            recipients = excluded.recipients,
            recipient_evidence = excluded.recipient_evidence,
            received_at = excluded.received_at,
            received_at_sort = excluded.received_at_sort,
            is_read = excluded.is_read,
            has_attachments = excluded.has_attachments,
            body_preview = CASE WHEN excluded.body_preview = ''
                THEN retained_normal_mail_messages.body_preview ELSE excluded.body_preview END,
            list_cached = 1,
            list_cached_at = CURRENT_TIMESTAMP,
            last_synced_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        ''',
        rows
    )
    database.commit()
    return len(rows)



RETAINED_MAIL_ATTACHMENT_METADATA_KEYS = (
    'id', 'name', 'content_type', 'contentType', 'size',
    'is_inline', 'isInline', 'content_id', 'contentId'
)


def normalize_retained_mail_attachment_value(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return None
    if isinstance(value, dict):
        normalized_dict = {}
        for key, item in value.items():
            normalized = normalize_retained_mail_attachment_value(item)
            if normalized is not None:
                normalized_dict[str(key)] = normalized
        return normalized_dict
    if isinstance(value, (list, tuple, set)):
        normalized_list = []
        for item in value:
            normalized = normalize_retained_mail_attachment_value(item)
            if normalized is not None:
                normalized_list.append(normalized)
        return normalized_list
    try:
        json.dumps(value)
        return value
    except TypeError:
        return str(value)


def normalize_retained_mail_attachment_metadata(attachments: Any) -> List[Dict[str, Any]]:
    if not isinstance(attachments, list):
        return []

    metadata = []
    for attachment in attachments:
        if not isinstance(attachment, dict):
            continue
        item = {}
        for key in RETAINED_MAIL_ATTACHMENT_METADATA_KEYS:
            if key not in attachment:
                continue
            normalized = normalize_retained_mail_attachment_value(attachment.get(key))
            if normalized is not None:
                item[key] = normalized
        if 'content_type' not in item and item.get('contentType'):
            item['content_type'] = item['contentType']
        if 'is_inline' not in item and 'isInline' in item:
            item['is_inline'] = bool(item.get('isInline'))
        if 'content_id' not in item and item.get('contentId'):
            item['content_id'] = item['contentId']
        metadata.append(item)
    return metadata


def find_existing_retained_normal_mail_key(account_id: int, folder: str,
                                           provider_message_ids: List[str],
                                           preferred_id_modes: List[str], db=None) -> Optional[Dict[str, str]]:
    normalized_ids = []
    for value in provider_message_ids:
        message_id = str(value or '').strip()
        if message_id and message_id not in normalized_ids:
            normalized_ids.append(message_id)
    if not normalized_ids:
        return None

    database = db or get_db()
    placeholders = ','.join('?' for _ in normalized_ids)
    rows = database.execute(
        f'''
        SELECT provider_message_id, id_mode
        FROM retained_normal_mail_messages
        WHERE account_id = ? AND folder = ? AND provider_message_id IN ({placeholders})
        ''',
        [account_id, folder, *normalized_ids]
    ).fetchall()
    if not rows:
        return None

    preferred = [str(mode or '').strip().lower() for mode in preferred_id_modes]

    def sort_key(row) -> tuple:
        row_message_id = str(row['provider_message_id'] or '')
        row_id_mode = str(row['id_mode'] or '').strip().lower()
        try:
            message_index = normalized_ids.index(row_message_id)
        except ValueError:
            message_index = len(normalized_ids)
        try:
            mode_index = preferred.index(row_id_mode)
        except ValueError:
            mode_index = len(preferred)
        return message_index, mode_index

    selected = sorted(rows, key=sort_key)[0]
    return {
        'provider_message_id': str(selected['provider_message_id'] or ''),
        'id_mode': str(selected['id_mode'] or '').strip().lower(),
    }


def normalize_retained_detail_id_mode(method: str, detail_source: str,
                                      explicit_id_mode: str = '') -> str:
    query_id_mode = str(explicit_id_mode or '').strip().lower()
    if query_id_mode:
        return query_id_mode

    normalized_source = str(detail_source or '').strip().lower()
    if normalized_source == 'graph':
        return 'graph'
    return 'uid'


def retained_detail_preferred_id_modes(primary_id_mode: str, detail_source: str) -> List[str]:
    preferred = [primary_id_mode]
    if str(detail_source or '').strip().lower() != 'graph':
        preferred.extend(['uid', 'sequence', ''])
    preferred.extend(['graph', 'uid', 'sequence', ''])
    return list(dict.fromkeys(preferred))


def resolve_retained_normal_mail_detail_key(account_id: int, folder: str,
                                            request_message_id: str, detail: Dict[str, Any],
                                            id_mode: str, detail_source: str,
                                            db=None) -> Optional[Dict[str, str]]:
    detail_id = str((detail or {}).get('id') or '').strip()
    request_id = str(request_message_id or '').strip()
    provider_message_id = detail_id or request_id
    if not provider_message_id:
        return None

    existing_key = find_existing_retained_normal_mail_key(
        account_id,
        folder,
        [provider_message_id, request_id],
        retained_detail_preferred_id_modes(id_mode, detail_source),
        db=db,
    )
    return existing_key or {
        'provider_message_id': provider_message_id,
        'id_mode': id_mode,
    }


def build_retained_normal_mail_detail_row(account: Dict[str, Any], folder: str,
                                          request_message_id: str, detail: Dict[str, Any],
                                          id_mode: str, detail_source: str,
                                          db=None) -> Optional[Dict[str, Any]]:
    account_id = int((account or {}).get('id') or 0)
    if not account_id or not detail:
        return None

    storage_folder = normalize_folder_name(folder)
    key = resolve_retained_normal_mail_detail_key(
        account_id, storage_folder, request_message_id, detail, id_mode, detail_source, db=db
    )
    if not key:
        return None

    attachments = normalize_retained_mail_attachment_metadata(detail.get('attachments'))
    return {
        'account_id': account_id,
        'folder': storage_folder,
        'provider_message_id': key['provider_message_id'],
        'id_mode': key['id_mode'],
        'subject': coerce_retained_mail_text(detail.get('subject')) or '无主题',
        'sender': coerce_retained_mail_text(detail.get('from')) or '未知',
        'recipients': coerce_retained_mail_text(detail.get('to')),
        'recipient_evidence': json.dumps(sorted(recipient_addresses(detail))),
        'cc': coerce_retained_mail_text(detail.get('cc')),
        'received_at': coerce_retained_mail_text(detail.get('date')),
        'received_at_sort': retained_mail_received_at_sort(detail.get('date')),
        'body': coerce_retained_mail_text(detail.get('body')),
        'body_type': coerce_retained_mail_text(detail.get('body_type')) or 'text',
        'attachments_json': json.dumps(attachments, ensure_ascii=False),
        'has_attachments': 1 if attachments or coerce_retained_mail_bool(detail.get('has_attachments')) else 0,
    }


def upsert_retained_normal_mail_detail(account: Dict[str, Any], folder: str,
                                       request_message_id: str, detail: Dict[str, Any],
                                       method: str, detail_source: str,
                                       id_mode: str = '', db=None) -> bool:
    database = db or get_db()
    normalized_id_mode = normalize_retained_detail_id_mode(method, detail_source, id_mode)
    row = build_retained_normal_mail_detail_row(
        account, folder, request_message_id, detail, normalized_id_mode, detail_source, db=database
    )
    if not row:
        return False

    database.execute(
        '''
        INSERT INTO retained_normal_mail_messages (
            account_id, folder, provider_message_id, id_mode,
            subject, sender, recipients, cc, recipient_evidence, received_at, received_at_sort,
            has_attachments, body, body_type, attachments_json,
            body_cached, body_cached_at, last_synced_at, updated_at
        )
        VALUES (
            :account_id, :folder, :provider_message_id, :id_mode,
            :subject, :sender, :recipients, :cc, :recipient_evidence, :received_at, :received_at_sort,
            :has_attachments, :body, :body_type, :attachments_json,
            1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
        )
        ON CONFLICT(account_id, folder, provider_message_id, id_mode)
        DO UPDATE SET
            subject = excluded.subject,
            sender = excluded.sender,
            recipients = excluded.recipients,
            recipient_evidence = excluded.recipient_evidence,
            cc = excluded.cc,
            received_at = excluded.received_at,
            received_at_sort = excluded.received_at_sort,
            has_attachments = excluded.has_attachments,
            body = excluded.body,
            body_type = excluded.body_type,
            attachments_json = excluded.attachments_json,
            body_cached = 1,
            body_cached_at = CURRENT_TIMESTAMP,
            last_synced_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        ''',
        row
    )
    database.commit()
    return True


def format_graph_email_detail(detail: Dict[str, Any], attachments: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {
        'id': detail.get('id'),
        'internetMessageHeaders': detail.get('internetMessageHeaders', []),
        'subject': detail.get('subject', '无主题'),
        'from': detail.get('from', {}).get('emailAddress', {}).get('address', '未知'),
        'to': ', '.join([
            r.get('emailAddress', {}).get('address', '')
            for r in detail.get('toRecipients', [])
            if r.get('emailAddress', {}).get('address', '')
        ]),
        'cc': ', '.join([
            r.get('emailAddress', {}).get('address', '')
            for r in detail.get('ccRecipients', [])
            if r.get('emailAddress', {}).get('address', '')
        ]),
        'date': detail.get('receivedDateTime', ''),
        'body': detail.get('body', {}).get('content', ''),
        'body_type': detail.get('body', {}).get('contentType', 'text'),
        'attachments': attachments,
        'has_attachments': bool(attachments or detail.get('hasAttachments')),
    }

def build_retained_detail_success_response(account: Dict[str, Any], folder: str,
                                           message_id: str, email_detail: Dict[str, Any],
                                           method: str, detail_source: str,
                                           id_mode: str = '') -> Dict[str, Any]:
    if is_normal_mail_local_retention_enabled():
        upsert_retained_normal_mail_detail(
            account, folder, message_id, email_detail, method, detail_source, id_mode
        )
    return {'success': True, 'email': email_detail}


def fetch_imap_account_detail_response(account: Dict[str, Any], folder: str,
                                       message_id: str, method: str,
                                       id_mode: str, proxy_url: str,
                                       strict_id_mode: bool = False) -> Dict[str, Any]:
    detail_result = get_email_detail_imap_generic_result(
        account['email'],
        account.get('imap_password', ''),
        account.get('imap_host', ''),
        account.get('imap_port', 993),
        message_id,
        folder,
        account.get('provider', 'custom'),
        proxy_url,
        strict_id_mode=strict_id_mode,
        preferred_id_mode=id_mode or 'uid',
    )
    if detail_result.get('success'):
        return build_retained_detail_success_response(
            account, folder, message_id, detail_result.get('email', {}), method, 'imap', id_mode
        )
    return {'success': False, 'error': detail_result.get('error', '获取邮件详情失败')}


def fetch_graph_detail_response(account: Dict[str, Any], folder: str,
                                message_id: str, method: str, id_mode: str,
                                proxy_url: str, fallback_proxy_urls: List[str]) -> Dict[str, Any]:
    detail_result = get_email_detail_graph_result(
        account['client_id'], account['refresh_token'], message_id, proxy_url, fallback_proxy_urls,
        account=account,
    )
    if not detail_result.get('success'):
        return {
            'success': False,
            'error': detail_result.get('error') or build_error_payload(
                'EMAIL_DETAIL_FETCH_FAILED',
                '获取邮件详情失败',
                'GraphAPIError',
                502,
                '',
            ),
            'method': 'Graph API',
            'attempted': ['graph'],
        }

    detail = detail_result.get('detail') or {}
    attachments = []
    if detail.get('hasAttachments'):
        attachments = get_email_attachments_graph(
            account['client_id'], account['refresh_token'], message_id, proxy_url, fallback_proxy_urls,
            account=account,
        ) or []
    email_detail = format_graph_email_detail(detail, attachments)
    return build_retained_detail_success_response(
        account, folder, message_id, email_detail, method, 'graph', id_mode
    )


def fetch_oauth_imap_detail_response(account: Dict[str, Any], folder: str,
                                     message_id: str, method: str, id_mode: str,
                                     proxy_url: str, fallback_proxy_urls: List[str],
                                     strict_id_mode: bool = False) -> Dict[str, Any]:
    requested_mode = str(id_mode or '').strip().lower()
    preferred_id_mode = requested_mode if requested_mode in {'uid', 'sequence'} else 'uid'
    detail_result = get_email_detail_imap_result(
        account['email'],
        account['client_id'],
        account['refresh_token'],
        message_id,
        folder,
        proxy_url,
        fallback_proxy_urls,
        preferred_id_mode,
        strict_id_mode,
        account_record=account,
    )
    if not detail_result.get('success'):
        return {
            'success': False,
            'error': detail_result.get('error') or build_error_payload(
                'EMAIL_DETAIL_FETCH_FAILED',
                '获取邮件详情失败',
                'IMAPFetchError',
                502,
                '',
            ),
            'method': 'IMAP (New)',
            'attempted': ['imap'],
        }
    return build_retained_detail_success_response(
        account, folder, message_id, detail_result.get('email') or {}, method, 'imap', id_mode
    )


def parse_non_negative_int(raw_value: Any, default: int, max_value: Optional[int] = None) -> int:
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        value = default
    value = max(0, value)
    return min(value, max_value) if max_value is not None else value


def is_local_retention_request() -> bool:
    source = str(request.args.get('source', '') or '').strip().lower()
    local_only = str(request.args.get('local_only', '') or '').strip().lower()
    return source == 'local' or local_only in {'1', 'true', 'yes', 'on'}


def is_prefer_local_detail_request() -> bool:
    source = str(request.args.get('source', '') or '').strip().lower()
    prefer_local = str(request.args.get('prefer_local', '') or '').strip().lower()
    return source == 'local' or prefer_local in {'1', 'true', 'yes', 'on'}


def retained_mail_row_to_list_item(row) -> Dict[str, Any]:
    item = {
        'id': row['provider_message_id'],
        'subject': row['subject'] or '无主题',
        'from': row['sender'] or '未知',
        'to': row['recipients'] or '',
        'recipient_evidence': json.loads(row['recipient_evidence'] or '[]'),
        'date': row['received_at'] or '',
        'is_read': bool(row['is_read']),
        'has_attachments': bool(row['has_attachments']),
        'body_preview': row['body_preview'] or '',
        'folder': row['folder'] or 'inbox',
        'id_mode': row['id_mode'] or '',
    }
    if 'body' in row.keys() and row['body']:
        item['body'] = row['body']
    return item


def parse_retained_mail_attachments(raw_attachments: Any) -> List[Dict[str, Any]]:
    if not raw_attachments:
        return []
    try:
        attachments = json.loads(raw_attachments)
    except (TypeError, ValueError):
        return []
    if not isinstance(attachments, list):
        return []
    return [item for item in attachments if isinstance(item, dict)]


def retained_detail_has_incomplete_attachment_metadata(retained_detail: Dict[str, Any]) -> bool:
    email = (retained_detail or {}).get('email') or {}
    attachments = email.get('attachments')
    return (
        bool(email.get('has_attachments'))
        and not (isinstance(attachments, list) and len(attachments) > 0)
    )


def retained_mail_row_to_detail_response(row) -> Dict[str, Any]:
    attachments = parse_retained_mail_attachments(row['attachments_json'])
    return {
        'success': True,
        'email': {
            'id': row['provider_message_id'],
            'subject': row['subject'] or '无主题',
            'from': row['sender'] or '未知',
            'to': row['recipients'] or '',
            'recipient_evidence': json.loads(row['recipient_evidence'] or '[]'),
            'cc': row['cc'] or '',
            'date': row['received_at'] or '',
            'body': row['body'] or '',
            'body_type': row['body_type'] or 'text',
            'attachments': attachments,
            'has_attachments': bool(row['has_attachments']),
            'folder': row['folder'] or 'inbox',
            'id_mode': row['id_mode'] or '',
        },
        'method': 'Local Retention',
        'source': 'local_retention',
        'request_method': 'local',
        'local_retention': True,
    }


def fetch_retained_normal_mail_detail(account: Dict[str, Any], folder: str,
                                      message_id: str, id_mode: str = '') -> Optional[Dict[str, Any]]:
    account_id = int((account or {}).get('id') or 0)
    provider_message_id = str(message_id or '').strip()
    if not account_id or not provider_message_id:
        return None

    folder_name = normalize_folder_name(folder)
    requested_id_mode = str(id_mode or '').strip().lower()
    params: List[Any] = [account_id, provider_message_id]
    folder_filter = ''
    id_mode_filter = ''
    if folder_name != 'all':
        folder_filter = 'AND folder = ?'
        params.append(folder_name)
    if requested_id_mode:
        id_mode_filter = 'AND id_mode = ?'
        params.append(requested_id_mode)

    row = get_db().execute(
        f'''
        SELECT provider_message_id, id_mode, folder, subject, sender,
               recipients, cc, recipient_evidence, received_at, body, body_type,
               attachments_json, has_attachments
        FROM retained_normal_mail_messages
        WHERE account_id = ?
          AND provider_message_id = ?
          AND body_cached = 1
          {folder_filter}
          {id_mode_filter}
        ORDER BY COALESCE(body_cached_at, updated_at, created_at) DESC, id DESC
        LIMIT 1
        ''',
        params
    ).fetchone()
    if not row:
        return None
    return retained_mail_row_to_detail_response(row)


def normalize_body_retention_items(raw_items: Any, fallback_folder: str,
                                   fallback_method: str) -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    for raw_item in raw_items or []:
        if isinstance(raw_item, dict):
            message_id = str(raw_item.get('id') or raw_item.get('message_id') or '').strip()
            folder = normalize_folder_name(raw_item.get('folder', fallback_folder))
            id_mode = str(raw_item.get('id_mode') or '').strip().lower()
            method = str(raw_item.get('method') or fallback_method or 'graph').strip().lower()
        else:
            message_id = str(raw_item or '').strip()
            folder = normalize_folder_name(fallback_folder)
            id_mode = ''
            method = str(fallback_method or 'graph').strip().lower()
        if message_id:
            items.append({'id': message_id, 'folder': folder, 'id_mode': id_mode, 'method': method})
    return items


def find_retained_body_cache_row(account_id: int, item: Dict[str, str], db=None):
    message_id = str(item.get('id') or '').strip()
    if not account_id or not message_id:
        return None

    folder = normalize_folder_name(item.get('folder', 'inbox'))
    id_mode = str(item.get('id_mode') or '').strip().lower()
    filters = ['account_id = ?', 'provider_message_id = ?']
    params: List[Any] = [account_id, message_id]
    if folder != 'all':
        filters.append('folder = ?')
        params.append(folder)
    if id_mode:
        filters.append('id_mode = ?')
        params.append(id_mode)
    return (db or get_db()).execute(
        f'''
        SELECT folder, provider_message_id, id_mode, body_cached
        FROM retained_normal_mail_messages
        WHERE {' AND '.join(filters)}
        ORDER BY body_cached DESC, COALESCE(updated_at, created_at) DESC, id DESC
        LIMIT 1
        ''',
        params
    ).fetchone()


def retained_body_fetch_item(item: Dict[str, str], cache_row) -> Dict[str, str]:
    if not cache_row:
        return item
    fetch_item = dict(item)
    fetch_item['folder'] = str(cache_row['folder'] or fetch_item.get('folder') or 'inbox')
    fetch_item['id_mode'] = str(cache_row['id_mode'] or fetch_item.get('id_mode') or '').strip().lower()
    return fetch_item


def retained_body_fetch_method(account: Dict[str, Any], item: Dict[str, str]) -> str:
    if account.get('account_type') == 'imap':
        return 'imap'
    id_mode = str(item.get('id_mode') or '').strip().lower()
    if id_mode == 'graph':
        return 'graph'
    if id_mode in {'uid', 'sequence'}:
        return 'imap'
    method = str(item.get('method') or 'graph').strip().lower()
    return 'graph' if method == 'graph' else 'imap'


def fetch_retained_body_response(account: Dict[str, Any], item: Dict[str, str],
                                 proxy_url: str, fallback_proxy_urls: List[str]) -> Dict[str, Any]:
    method = retained_body_fetch_method(account, item)
    message_id = item['id']
    folder = normalize_folder_name(item.get('folder', 'inbox'))
    id_mode = str(item.get('id_mode') or '').strip().lower()
    if account.get('account_type') == 'imap':
        return fetch_imap_account_detail_response(account, folder, message_id, method, id_mode, proxy_url)
    if method == 'graph':
        return fetch_graph_detail_response(
            account, folder, message_id, method, id_mode, proxy_url, fallback_proxy_urls
        )
    return fetch_oauth_imap_detail_response(
        account, folder, message_id, method, id_mode, proxy_url, fallback_proxy_urls
    )


def retain_normal_mail_bodies(account: Dict[str, Any], items: List[Dict[str, str]]) -> Dict[str, Any]:
    db = get_db()
    account_id = int(account.get('id') or 0)
    proxy_url = get_account_proxy_url(account)
    fallback_proxy_urls = get_account_proxy_failover_urls(account)
    cached_count = skipped_count = failed_count = fetched_count = 0
    results: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []

    for item in items:
        cache_row = find_retained_body_cache_row(account_id, item, db=db)
        if cache_row and int(cache_row['body_cached'] or 0) == 1:
            skipped_count += 1
            results.append({'id': item['id'], 'status': 'skipped', 'reason': 'body_cached'})
            continue
        if fetched_count >= RETAINED_MAIL_BODY_FETCH_LIMIT:
            skipped_count += 1
            results.append({'id': item['id'], 'status': 'skipped', 'reason': 'fetch_limit'})
            continue
        fetch_item = retained_body_fetch_item(item, cache_row)
        fetched_count += 1
        try:
            response = fetch_retained_body_response(account, fetch_item, proxy_url, fallback_proxy_urls)
        except Exception as exc:
            response = {'success': False, 'error': str(exc)}
        if response.get('success'):
            cached_count += 1
            results.append({'id': item['id'], 'status': 'cached'})
            continue
        failed_count += 1
        error_obj = response.get('error')
        if isinstance(error_obj, dict):
            error = str(error_obj.get('message') or '获取邮件详情失败')
        else:
            error = str(error_obj or '获取邮件详情失败')
        errors.append({'id': item['id'], 'error': error})
        results.append({'id': item['id'], 'status': 'failed', 'error': error})

    return {
        'success': failed_count == 0,
        'cached_count': cached_count,
        'skipped_count': skipped_count,
        'failed_count': failed_count,
        'limit': RETAINED_MAIL_BODY_FETCH_LIMIT,
        'results': results,
        'errors': errors,
    }


def email_matches_local_retention_filters(item: Dict[str, Any], subject_contains: str = '',
                                          from_contains: str = '', keyword: str = '') -> bool:
    subject = str(item.get('subject', '') or '')
    sender = str(item.get('from', '') or '')
    preview = str(item.get('body_preview', '') or '')
    body = strip_html_content(str(item.get('body', '') or ''))
    if subject_contains and subject_contains not in subject.lower():
        return False
    if from_contains and from_contains not in sender.lower():
        return False
    if not keyword:
        return True
    return keyword in '\n'.join([subject, preview, body]).lower()


def retained_mail_like_param(value: str) -> str:
    return f'%{escape_sql_like_literal(str(value or "").lower())}%'


def register_retained_mail_sql_functions(db) -> None:
    db.create_function(
        'retained_mail_strip_html',
        1,
        lambda value: strip_html_content(str(value or ''))
    )


def build_retained_mail_filter_sql(subject_contains: str = '',
                                   from_contains: str = '',
                                   keyword: str = '', *, postgres: bool = False) -> tuple[str, List[Any]]:
    clauses = []
    params: List[Any] = []
    if subject_contains:
        clauses.append("LOWER(COALESCE(subject, '')) LIKE ? ESCAPE '\\'")
        params.append(retained_mail_like_param(subject_contains))
    if from_contains:
        clauses.append("LOWER(COALESCE(sender, '')) LIKE ? ESCAPE '\\'")
        params.append(retained_mail_like_param(from_contains))
    if keyword:
        keyword_param = retained_mail_like_param(keyword)
        stripped_body = "retained_mail_strip_html(COALESCE(body, ''))"
        if postgres:
            stripped_body = "COALESCE(body, '')"
            for pattern, flags in (
                ('<script.*?>.*?</script>', 'gis'), ('<style.*?>.*?</style>', 'gis'),
                ('<[^>]+>', 'gs'), ('[[:space:]]+', 'g'),
            ):
                stripped_body = f"regexp_replace({stripped_body}, '{pattern}', ' ', '{flags}')"
            stripped_body = f'btrim({stripped_body})'
        clauses.append(
            f"""(
                LOWER(COALESCE(subject, '')) LIKE ? ESCAPE '\\'
                OR LOWER(COALESCE(body_preview, '')) LIKE ? ESCAPE '\\'
                OR LOWER({stripped_body}) LIKE ? ESCAPE '\\'
            )"""
        )
        params.extend([keyword_param, keyword_param, keyword_param])
    if not clauses:
        return '', []
    return 'AND ' + ' AND '.join(clauses), params


def fetch_retained_normal_mail_list(account: Dict[str, Any], folder: str,
                                    skip: int, top: int,
                                    include_body: bool = False,
                                    subject_contains: str = '',
                                    from_contains: str = '',
                                    keyword: str = '') -> Dict[str, Any]:
    if account.get('icloud_address'):
        return fetch_icloud_isolated_emails(account, folder, skip, top, {
            'include_body': include_body, 'subject_contains': subject_contains,
            'from_contains': from_contains, 'keyword': keyword,
        })
    folder_name = normalize_folder_name(folder)
    if folder_name not in VALID_MAIL_FOLDERS:
        return {
            'success': False,
            'error': f'folder 参数无效，支持: {", ".join(sorted(VALID_MAIL_FOLDERS))}'
        }

    params: List[Any] = [int(account['id'])]
    folder_filter = ''
    if folder_name != 'all':
        folder_filter = 'AND folder = ?'
        params.append(folder_name)

    dedupe_partition = 'account_id, folder, provider_message_id'
    dedupe_order = '''
        CASE WHEN body_cached = 1 THEN 0 ELSE 1 END,
        received_at_sort DESC,
        updated_at DESC,
        id DESC
    '''
    db = get_db()
    postgres = is_postgres(db)
    if keyword and not postgres:
        register_retained_mail_sql_functions(db)
    filter_sql, filter_params = build_retained_mail_filter_sql(
        subject_contains, from_contains, keyword, postgres=postgres,
    )
    cte_sql = f'''
        WITH ranked_retained AS (
            SELECT provider_message_id, subject, sender, recipients, recipient_evidence, received_at,
                   is_read, has_attachments, body_preview, body, folder, id_mode,
                   received_at_sort, id,
                   ROW_NUMBER() OVER (
                       PARTITION BY {dedupe_partition}
                       ORDER BY {dedupe_order}
                   ) AS retained_rank
            FROM retained_normal_mail_messages
            WHERE account_id = ? AND list_cached = 1 {folder_filter}
        ),
        filtered_retained AS (
            SELECT *
            FROM ranked_retained
            WHERE retained_rank = 1 {filter_sql}
        )
    '''
    total_row = db.execute(
        cte_sql + '''
        SELECT COUNT(*) AS count
        FROM filtered_retained
        ''',
        params + filter_params
    ).fetchone()
    total_count = int(total_row['count'] if total_row else 0)

    body_column = ', body' if include_body else ''
    rows = db.execute(
        cte_sql + f'''
        SELECT provider_message_id, subject, sender, recipients, recipient_evidence, received_at,
               is_read, has_attachments, body_preview{body_column}, folder, id_mode
        FROM filtered_retained
        ORDER BY received_at_sort DESC, id DESC
        LIMIT ? OFFSET ?
        ''',
        params + filter_params + [top + 1, skip]
    ).fetchall()

    emails = [retained_mail_row_to_list_item(row) for row in rows[:top]]
    return {
        'success': True,
        'emails': emails,
        'has_more': len(rows) > top or total_count > skip + len(emails),
        'count': total_count,
        'method': 'Local Retention',
        'source': 'local_retention',
        'request_method': 'local',
        'local_retention': True,
        'folder': folder_name,
    }


def format_graph_email_item(item: Dict[str, Any], folder: str) -> Dict[str, Any]:
    return normalize_email_list_item({
        'id': item.get('id'),
        'internetMessageHeaders': item.get('internetMessageHeaders', []),
        'cc': ', '.join(r.get('emailAddress', {}).get('address', '') for r in item.get('ccRecipients', [])),
        'subject': item.get('subject', '无主题'),
        'from': item.get('from', {}).get('emailAddress', {}).get('address', '未知'),
        'to': ', '.join([
            recipient.get('emailAddress', {}).get('address', '')
            for recipient in (item.get('toRecipients') or [])
            if recipient.get('emailAddress', {}).get('address', '')
        ]),
        'date': item.get('receivedDateTime', ''),
        'is_read': item.get('isRead', False),
        'has_attachments': item.get('hasAttachments', False),
        'body_preview': item.get('bodyPreview', ''),
        'folder': folder,
        'id_mode': 'graph',
    }, folder)


def format_email_items(items: List[Dict[str, Any]], folder: str) -> List[Dict[str, Any]]:
    return [normalize_email_list_item(item, folder) for item in items]


def is_transport_error_payload(error_payload: Any) -> bool:
    if not isinstance(error_payload, dict):
        return False
    if error_payload.get('category') == 'proxy':
        return True
    error_type = str(error_payload.get('type') or '').strip()
    return error_type in {
        'ProxyError',
        'ConnectionError',
        'ConnectTimeout',
        'ReadTimeout',
        'Timeout',
    }


_PROTOCOL_ERROR_DETAIL_KEYS = (
    'graph',
    'imap_new',
    'imap_old',
    'imap_generic',
    'browser',
)


def build_folder_failure_detail(result: Any) -> Any:
    """把单文件夹失败结果整理成前端可展示的结构化错误。

    folder=all 合并时若只透传 result['error'] 字符串，会丢掉 graph/imap 细节，
    导致弹窗只剩「无法获取邮件，所有方式均失败」且 code/type/status 全为 -。
    """
    if not isinstance(result, dict):
        return result

    top_error = result.get('error')
    protocol_details = result.get('details')
    if not isinstance(protocol_details, dict) or not protocol_details:
        return top_error

    primary = None
    for key in _PROTOCOL_ERROR_DETAIL_KEYS:
        if protocol_details.get(key) is not None:
            primary = protocol_details[key]
            break
    if primary is None:
        primary = next(iter(protocol_details.values()), None)

    if isinstance(top_error, dict):
        payload = dict(top_error)
        existing_details = payload.get('details')
        if not existing_details:
            payload['details'] = protocol_details
        elif isinstance(existing_details, str):
            text = existing_details.strip()
            parsed = None
            if text.startswith('{') or text.startswith('['):
                try:
                    parsed = json.loads(text)
                except Exception:
                    parsed = None
            if not isinstance(parsed, dict) or not parsed:
                payload['details'] = {
                    'summary': existing_details,
                    'methods': protocol_details,
                }
        return payload

    if isinstance(primary, dict):
        primary_message = str(primary.get('message') or '').strip()
        fallback_message = top_error if isinstance(top_error, str) and top_error.strip() else ''
        message = primary_message or fallback_message or '无法获取邮件，所有方式均失败'
        payload = {
            'code': primary.get('code') or 'EMAIL_FETCH_FAILED',
            'message': message,
            'type': primary.get('type') or 'EmailFetchError',
            'status': primary.get('status') if primary.get('status') is not None else 500,
            'details': protocol_details,
            'trace_id': primary.get('trace_id') or '-',
            'category': primary.get('category') or 'mail',
        }
        if primary.get('reason_code'):
            payload['reason_code'] = primary.get('reason_code')
        return payload

    message = top_error if isinstance(top_error, str) and top_error.strip() else '无法获取邮件，所有方式均失败'
    return {
        'code': 'EMAIL_FETCH_FAILED',
        'message': message,
        'type': 'EmailFetchError',
        'status': 500,
        'details': protocol_details,
        'trace_id': '-',
        'category': 'mail',
    }


def merge_folder_results(results: Dict[str, Dict[str, Any]], skip: int, top: int) -> Dict[str, Any]:
    successful = {folder: result for folder, result in results.items() if result.get('success')}
    if not successful:
        details = {
            folder: build_folder_failure_detail(result)
            for folder, result in results.items()
        }
        return {
            'success': False,
            'error': '无法获取邮件，所有方式均失败',
            'details': details
        }

    merged = []
    methods = []
    has_more = False
    partial_errors = {}
    folder_summaries = {}
    for folder, result in results.items():
        folder_summary = {
            'success': bool(result.get('success')),
            'fetched_count': len(result.get('emails', [])) if result.get('success') else 0,
            'has_more': bool(result.get('has_more')) if result.get('success') else False,
        }
        request_method = str(result.get('request_method') or '').strip().lower()
        if request_method in {'graph', 'imap'}:
            folder_summary['request_method'] = request_method
        if result.get('method'):
            folder_summary['method'] = result['method']
        if not result.get('success') and result.get('error') is not None:
            folder_summary['error'] = build_folder_failure_detail(result)
        folder_summaries[folder] = folder_summary

        if result.get('success'):
            merged.extend(result.get('emails', []))
            if result.get('method'):
                methods.append(result['method'])
            has_more = has_more or bool(result.get('has_more'))
        else:
            partial_errors[folder] = build_folder_failure_detail(result)

    merged.sort(key=lambda item: parse_email_datetime(item.get('date')) or datetime.min, reverse=True)
    sliced = merged[skip:skip + top]

    unique_methods = []
    for method in methods:
        if method and method not in unique_methods:
            unique_methods.append(method)

    response = {
        'success': True,
        'emails': sliced,
        'method': ' / '.join(unique_methods) if unique_methods else '',
        'has_more': has_more or len(merged) > skip + top,
        'folder_summaries': folder_summaries,
    }
    if partial_errors:
        response['partial'] = True
        response['details'] = partial_errors
    return response


def get_outlook_mail_channel_order(account: Dict[str, Any]) -> tuple[str, ...]:
    """返回 Outlook OAuth 邮件获取的首选/回退通道顺序。"""
    return ('imap', 'graph') if get_account_authorization_type(account) == 'imap' else ('graph', 'imap')


def record_outlook_mail_channel(account: Dict[str, Any], channel: str) -> None:
    """记录实际成功的 Outlook OAuth 邮件通道；写库失败不影响取信结果。"""
    if account.get('_disable_authorization_type_record'):
        return
    try:
        record_account_authorization_type(account, channel)
    except Exception:
        pass


def fetch_account_folder_emails(account: Dict[str, Any], folder: str, skip: int, top: int,
                                proxy_url: str = '', fallback_proxy_urls: List[str] = None) -> Dict[str, Any]:
    folder_name = normalize_folder_name(folder)
    if folder_name not in VALID_MAIL_FOLDERS or folder_name == 'all':
        return {
            'success': False,
            'error': f'folder 参数无效，支持: {", ".join(sorted(VALID_MAIL_FOLDERS - {"all"} | {"all"}))}'
        }

    if account.get('account_type') == 'imap':
        recipient_options = {'recipient_address': account['_icloud_scan_address']} if account.get('_icloud_scan_address') else {}
        result = get_emails_imap_generic(
            account['email'],
            account.get('imap_password', ''),
            account.get('imap_host', ''),
            account.get('imap_port', 993),
            folder_name,
            account.get('provider', 'custom'),
            skip,
            top,
            proxy_url,
            **recipient_options,
        )
        if result.get('success'):
            return {
                'success': True,
                'emails': format_email_items(result.get('emails', []), folder_name),
                'method': result.get('method', 'IMAP (Generic)'),
                'has_more': bool(result.get('has_more')),
                'request_method': 'imap',
            }
        return {
            'success': False,
            'error': result.get('error', '获取邮件失败'),
            'details': {'imap_generic': result.get('error')}
        }

    all_errors = {}
    channel_order = get_outlook_mail_channel_order(account)

    def try_graph() -> Optional[Dict[str, Any]]:
        graph_result = get_emails_graph(
            account['client_id'],
            account['refresh_token'],
            folder_name,
            skip,
            top,
            proxy_url,
            fallback_proxy_urls,
            account=account,
        )
        if graph_result.get('success'):
            record_outlook_mail_channel(account, 'graph')
            return {
                'success': True,
                'emails': [format_graph_email_item(item, folder_name) for item in graph_result.get('emails', [])],
                'method': 'Graph API',
                'has_more': len(graph_result.get('emails', [])) >= top,
                'request_method': 'graph',
            }
        graph_error = graph_result.get('error')
        all_errors['graph'] = graph_error
        if is_transport_error_payload(graph_error):
            connection_error_message = (
                graph_error.get('message')
                if isinstance(graph_error, dict) and graph_error.get('message')
                else '网络连接失败：无法连接 Microsoft 服务，请检查服务器网络、DNS 和代理设置'
            )
            return {
                'success': False,
                '_stop_fallback': True,
                'error': connection_error_message,
                'details': all_errors,
            }
        return None

    def try_imap() -> Optional[Dict[str, Any]]:
        for server, label in ((IMAP_SERVER_NEW, 'IMAP (New)'), (IMAP_SERVER_OLD, 'IMAP (Old)')):
            imap_result = get_emails_imap_with_server(
                account['email'],
                account['client_id'],
                account['refresh_token'],
                folder_name,
                skip,
                top,
                server,
                proxy_url,
                fallback_proxy_urls,
                account_record=account,
            )
            if imap_result.get('success'):
                record_outlook_mail_channel(account, 'imap')
                return {
                    'success': True,
                    'emails': format_email_items(imap_result.get('emails', []), folder_name),
                    'method': label,
                    'has_more': bool(imap_result.get('has_more')),
                    'request_method': 'imap',
                    'imap_server': server,
                }
            all_errors['imap_new' if server == IMAP_SERVER_NEW else 'imap_old'] = imap_result.get('error')
        return None

    for channel in channel_order:
        result = try_graph() if channel == 'graph' else try_imap()
        if result:
            if result.pop('_stop_fallback', False):
                return result
            return result

    return {
        'success': False,
        'error': '无法获取邮件，所有方式均失败',
        'details': all_errors
    }


def fetch_account_emails(account: Dict[str, Any], folder: str, skip: int, top: int) -> Dict[str, Any]:
    if account.get('icloud_address'):
        return fetch_icloud_isolated_emails(account, folder, skip, top)
    proxy_url = get_account_proxy_url(account)
    fallback_proxy_urls = get_account_proxy_failover_urls(account)
    folder_name = normalize_folder_name(folder)
    if folder_name not in VALID_MAIL_FOLDERS:
        return {
            'success': False,
            'error': f'folder 参数无效，支持: {", ".join(sorted(VALID_MAIL_FOLDERS))}'
        }

    if folder_name == 'all':
        merged_top = max(1, min(100, top * 2))
        folder_jobs = ('inbox', 'junkemail')
        results = {}
        executor = ThreadPoolExecutor(max_workers=len(folder_jobs), thread_name_prefix='mail-folder-fetch')
        account['_disable_authorization_type_record'] = True
        future_map = {
            folder_job: executor.submit(
                fetch_account_folder_emails,
                account,
                folder_job,
                skip,
                top,
                proxy_url,
                fallback_proxy_urls,
            )
            for folder_job in folder_jobs
        }
        try:
            mail_fetch_timeout_seconds = get_mail_fetch_timeout_seconds()
            done, not_done = wait(future_map.values(), timeout=mail_fetch_timeout_seconds)
            for folder_job, future in future_map.items():
                if future in done:
                    try:
                        results[folder_job] = future.result()
                    except Exception as exc:
                        results[folder_job] = {
                            'success': False,
                            'error': build_error_payload(
                                'EMAIL_FETCH_FAILED',
                                '获取邮件失败，请检查账号配置',
                                type(exc).__name__,
                                500,
                                str(exc)
                            )
                        }
                    continue

                future.cancel()
                results[folder_job] = {
                    'success': False,
                    'error': build_error_payload(
                        'EMAIL_FETCH_TIMEOUT',
                        '获取邮件超时，请稍后重试',
                        'TimeoutError',
                        504,
                        f'folder={folder_job}, timeout={mail_fetch_timeout_seconds}s'
                    )
                }
        finally:
            account.pop('_disable_authorization_type_record', None)
            executor.shutdown(wait=False, cancel_futures=True)

        successful = [result for result in results.values() if result.get('success')]
        channels = {
            str(result.get('request_method') or '').strip().lower()
            for result in successful
            if str(result.get('request_method') or '').strip().lower() in {'graph', 'imap'}
        }
        if (
            account.get('account_type') != 'imap'
            and len(successful) == len(folder_jobs)
            and len(channels) == 1
        ):
            record_outlook_mail_channel(account, next(iter(channels)))

        return merge_folder_results(
            results,
            0,
            merged_top
        )

    return fetch_account_folder_emails(account, folder_name, skip, top, proxy_url, fallback_proxy_urls)


@app.route('/api/emails/<email_addr>')
@login_required
def api_get_emails(email_addr):
    """获取邮件列表（支持分页，不使用缓存）"""
    account = get_account_by_email(email_addr)

    if not account:
        error_payload = build_error_payload(
            "ACCOUNT_NOT_FOUND",
            "账号不存在",
            "NotFoundError",
            404,
            f"email={email_addr}"
        )
        return jsonify({'success': False, 'error': error_payload})

    folder = normalize_folder_name(request.args.get('folder', 'inbox'))
    local_retention_request = is_local_retention_request()
    if local_retention_request:
        skip = parse_non_negative_int(request.args.get('skip', 0), 0)
        top = parse_non_negative_int(request.args.get('top', 20), 20)
        return jsonify(fetch_retained_normal_mail_list(account, folder, skip, top))
    skip = parse_non_negative_int(request.args.get('skip', 0), 0)
    top = parse_non_negative_int(request.args.get('top', 20), 20, 50)
    result = fetch_account_emails(account, folder, skip, top)
    return jsonify(result)


def get_graph_send_mail_account_error(account: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """确认账号可仅以自身 Graph 委托身份发信。"""
    account_type = str(account.get('account_type') or '').strip().lower()
    provider = str(account.get('provider') or '').strip().lower()
    status = str(account.get('status') or '').strip().lower()
    authorization_type = get_account_authorization_type(account)
    if account_type != 'outlook' or provider != 'outlook' or status != 'active':
        return build_graph_send_error_result(
            'GRAPH_SEND_UNSUPPORTED_ACCOUNT',
            '仅支持正常启用的 Outlook/Hotmail Graph 账号发信',
            400,
        )
    if authorization_type == 'imap':
        return build_graph_send_error_result(
            'GRAPH_SEND_REAUTH_REQUIRED',
            '此账号当前使用 IMAP 授权，请重新完成 Graph 授权后再试',
            403,
        )
    if not str(account.get('client_id') or '').strip() or not str(account.get('refresh_token') or '').strip():
        return build_graph_send_error_result(
            'GRAPH_SEND_REAUTH_REQUIRED',
            '此账号缺少可用的 Graph 授权，请重新完成 Graph 授权后再试',
            403,
        )
    return None


@app.route('/api/outlook/send-mail', methods=['POST'])
@login_required
def api_send_outlook_graph_mail():
    """以选中 Outlook 账号自身身份提交一封基础纯文本邮件。"""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        result = build_graph_send_error_result(
            'GRAPH_SEND_INVALID_REQUEST',
            '请求数据格式无效',
            400,
        )
        return jsonify(result), 400

    allowed_fields = {'account_id', 'recipients', 'subject', 'body'}
    unsupported_fields = sorted(set(data) - allowed_fields)
    if unsupported_fields:
        result = build_graph_send_error_result(
            'GRAPH_SEND_UNSUPPORTED_FIELD',
            '基础写信不支持指定发件人、附件或富文本等字段',
            400,
            {'fields': unsupported_fields},
        )
        return jsonify(result), 400

    raw_account_id = data.get('account_id')
    try:
        if isinstance(raw_account_id, bool):
            raise ValueError
        account_id = int(raw_account_id)
    except (TypeError, ValueError):
        account_id = 0
    if account_id <= 0:
        result = build_graph_send_error_result(
            'GRAPH_SEND_INVALID_REQUEST',
            '请选择有效的 Outlook 账号',
            400,
        )
        return jsonify(result), 400

    account = get_account_by_id(account_id)
    if not account:
        result = build_graph_send_error_result(
            'ACCOUNT_NOT_FOUND',
            '账号不存在',
            404,
        )
        return jsonify(result), 404

    account_error = get_graph_send_mail_account_error(account)
    if account_error:
        status_code = int(account_error['error'].get('status') or 400)
        return jsonify(account_error), status_code

    result = send_graph_mail_result(
        account['client_id'],
        account['refresh_token'],
        data.get('recipients'),
        data.get('subject'),
        data.get('body'),
        proxy_url=get_account_proxy_url(account),
        fallback_proxy_urls=get_account_proxy_failover_urls(account),
        account=account,
    )
    if result.get('success'):
        return jsonify(result), 202
    status_code = int((result.get('error') or {}).get('status') or 502)
    return jsonify(result), status_code


@app.route('/api/emails/mark-read', methods=['POST'])
@login_required
def api_mark_emails_read():
    """批量标记邮件为已读"""
    data = request.json or {}
    email_addr = str(data.get('email') or '').strip()
    method = str(data.get('method') or 'graph').strip().lower()
    fallback_folder = normalize_folder_name(data.get('folder', 'inbox'))
    raw_items = data.get('items') if data.get('items') is not None else data.get('ids', [])
    items = normalize_email_action_items(raw_items, fallback_folder)
    if not email_addr or not items:
        return jsonify({'success': False, 'error': '参数不完整'})

    account = get_account_by_email(email_addr)
    if not account:
        return jsonify({'success': False, 'error': '账号不存在'})

    proxy_url = get_account_proxy_url(account)
    fallback_proxy_urls = get_account_proxy_failover_urls(account)
    if account.get('account_type') == 'imap':
        return jsonify(mark_imap_account_emails_read(account, items, proxy_url))

    graph_items, imap_items = split_email_action_items_by_method(items, method)
    results = []
    if graph_items:
        results.append(mark_graph_items_read(account, graph_items, proxy_url, fallback_proxy_urls))
    if imap_items:
        results.append(mark_oauth_imap_items_read(account, imap_items, proxy_url, fallback_proxy_urls))
    return jsonify(merge_email_action_results(results))


@app.route('/api/emails/retain-bodies', methods=['POST'])
@login_required
def api_retain_email_bodies():
    """按服务器端上限为已保留的普通邮箱列表行补齐正文。"""
    data = request.json or {}
    email_addr = str(data.get('email') or '').strip()
    fallback_folder = normalize_folder_name(data.get('folder', 'inbox'))
    fallback_method = str(data.get('method') or 'graph').strip().lower()
    raw_items = data.get('items')
    if raw_items is None:
        raw_items = data.get('ids', [])
    items = normalize_body_retention_items(raw_items, fallback_folder, fallback_method)
    if not email_addr or not items:
        return jsonify({'success': False, 'error': '参数不完整'})

    account = get_account_by_email(email_addr)
    if not account:
        return jsonify({'success': False, 'error': '账号不存在'})
    if not is_normal_mail_local_retention_enabled():
        return jsonify({
            'success': False,
            'error': '普通邮箱本地保留未启用',
            'local_retention_enabled': False,
            'cached_count': 0,
            'skipped_count': len(items),
            'failed_count': 0,
            'limit': RETAINED_MAIL_BODY_FETCH_LIMIT,
            'results': [],
            'errors': [],
        })

    return jsonify(retain_normal_mail_bodies(account, items))


@app.route('/api/emails/delete', methods=['POST'])
@login_required
def api_delete_emails():
    """批量删除邮件（永久删除）"""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        data = {}
    email_addr = str(data.get('email') or '').strip()
    method = str(data.get('method') or 'graph').strip().lower()
    fallback_folder = normalize_folder_name(data.get('folder', 'inbox'))
    raw_items = data.get('items') if data.get('items') is not None else data.get('ids', [])
    items = normalize_email_action_items(raw_items, fallback_folder)
    if not email_addr or not items:
        return jsonify({'success': False, 'error': '参数不完整'})

    account = get_account_by_email(email_addr)
    if not account:
        return jsonify({'success': False, 'error': '账号不存在'})

    proxy_url = get_account_proxy_url(account)
    fallback_proxy_urls = get_account_proxy_failover_urls(account)
    if account.get('account_type') == 'imap':
        return jsonify(delete_imap_account_emails(account, items, proxy_url))

    graph_items, imap_items = split_email_action_items_by_method(items, method)
    results = []
    if graph_items:
        graph_res = delete_graph_items(account, graph_items, proxy_url, fallback_proxy_urls)
        results.append(graph_res)
        graph_error = graph_res.get('error', '')
        # 代理错误时不回退 IMAP，避免无意义的二次失败
        if (
            not graph_res.get('success')
            and graph_res.get('success_count', 0) == 0
            and isinstance(graph_error, str)
            and 'ProxyError' in graph_error
            and not imap_items
        ):
            return jsonify(graph_res)
    if imap_items:
        results.append(delete_oauth_imap_items(account, imap_items, proxy_url, fallback_proxy_urls))
    return jsonify(merge_email_action_results(results))



@app.route('/api/email/<email_addr>/<path:message_id>/raw')
@login_required
def api_get_raw_email(email_addr, message_id):
    """获取原始 MIME 邮件源码。"""
    account = resolve_account_for_email_api(email_addr)

    if not account:
        return jsonify({'success': False, 'error': '账号不存在'})

    method = request.args.get('method', 'graph')
    id_mode = str(request.args.get('id_mode') or '').strip().lower()
    if id_mode == 'sequence':
        return jsonify(imap_identity_error_result(ImapMessageIdentityError()))
    folder = normalize_folder_name(request.args.get('folder', 'inbox'))
    proxy_url = get_account_proxy_url(account)
    fallback_proxy_urls = get_account_proxy_failover_urls(account)

    raw_content = None
    if account.get('account_type') == 'imap':
        raw_content = get_raw_email_imap_generic(
            account['email'],
            account.get('imap_password', ''),
            account.get('imap_host', ''),
            account.get('imap_port', 993),
            message_id,
            folder,
            account.get('provider', 'custom'),
            proxy_url,
            preferred_id_mode=id_mode or 'uid',
        )
    elif method == 'graph':
        raw_content = get_raw_email_graph(
            account['client_id'],
            account['refresh_token'],
            message_id,
            proxy_url,
            fallback_proxy_urls,
            account=account,
        )
        if raw_content is None:
            raw_content = get_raw_email_imap(
                account['email'],
                account['client_id'],
                account['refresh_token'],
                message_id,
                folder,
                proxy_url,
                fallback_proxy_urls,
                account_record=account,
            )
    else:
        raw_content = get_raw_email_imap(
            account['email'],
            account['client_id'],
            account['refresh_token'],
            message_id,
            folder,
            proxy_url,
            fallback_proxy_urls,
            account_record=account,
        )

    if raw_content is None:
        return jsonify({'success': False, 'error': '获取原始邮件失败'})

    if account.get('icloud_address') and not belongs_to(raw_content.encode() if isinstance(raw_content, str) else raw_content, account['icloud_address']):
        return jsonify({'success': False, 'error': '邮件不属于该隐藏地址或缺少收件证据'}), 404

    if isinstance(raw_content, str):
        raw_text = raw_content
    else:
        raw_text = bytes(raw_content).decode('utf-8', errors='replace')

    safe_message_id = re.sub(r'[^A-Za-z0-9_.-]+', '_', str(message_id)).strip('_') or 'message'
    return jsonify({
        'success': True,
        'raw': raw_text,
        'filename': f'{safe_message_id}.eml',
        'warning': '原始邮件包含完整邮件头和路由信息，请谨慎分享。'
    })


def normalize_email_detail_error(error: Any, fallback_message: str = '获取邮件详情失败') -> Dict[str, Any]:
    if isinstance(error, dict) and error.get('message'):
        return error
    if isinstance(error, str) and error.strip():
        message = error.strip()
    else:
        message = fallback_message
    return build_error_payload(
        'EMAIL_DETAIL_FETCH_FAILED',
        message,
        'EmailDetailError',
        502,
        '',
    )


def parse_graph_error_code_and_message(error_payload: Any) -> tuple[str, str]:
    if not isinstance(error_payload, dict):
        return '', ''
    details = error_payload.get('details')
    payload = details
    if isinstance(details, str) and details.strip():
        try:
            payload = json.loads(details)
        except json.JSONDecodeError:
            payload = None
    if isinstance(payload, dict):
        error = payload.get('error')
        if isinstance(error, dict):
            return str(error.get('code') or '').strip(), str(error.get('message') or '').strip()
    return '', ''


def is_terminal_graph_detail_error(error_payload: Any) -> bool:
    """Graph 已明确判定邮件编号不属于目标邮箱时，不应再回退 IMAP。"""
    graph_code, _graph_message = parse_graph_error_code_and_message(error_payload)
    return graph_code == 'ErrorInvalidMailboxItemId'


def build_mailbox_mismatch_error(account: Dict[str, Any], message_id: str,
                                 foreign_owner: str = '', graph_error: Any = None) -> Dict[str, Any]:
    email_addr = str((account or {}).get('email') or '').strip()
    graph_code, graph_message = parse_graph_error_code_and_message(graph_error)
    details: Dict[str, Any] = {
        'reason': 'mailbox_item_mismatch',
        'account': email_addr,
        'message_id_prefix': str(message_id or '')[:24],
    }
    if foreign_owner:
        details['owner_account'] = foreign_owner
    if graph_code:
        details['graph_code'] = graph_code
    if graph_message:
        details['graph_message'] = graph_message
    if isinstance(graph_error, dict) and graph_error.get('status'):
        details['graph_status'] = graph_error.get('status')

    message = f'该邮件不属于当前账号 {email_addr}，请刷新邮件列表后重试'
    if foreign_owner:
        message = f'该邮件不属于当前账号 {email_addr}（该邮件属于 {foreign_owner}），请刷新邮件列表后重试'
    error_payload = build_error_payload(
        'EMAIL_DETAIL_MAILBOX_MISMATCH',
        message,
        'EmailDetailError',
        400,
        details,
    )
    return {
        'success': False,
        'error': error_payload,
        'method': 'Graph API' if graph_error else '',
        'details': {'graph': graph_error} if graph_error else {},
        'attempted': ['graph'] if graph_error else [],
    }


def find_retained_normal_mail_other_owner(account: Dict[str, Any], message_id: str,
                                          id_mode: str = '') -> str:
    """本地保留表中同一 Graph 邮件编号只属于其他账号时返回其邮箱。"""
    account_id = int((account or {}).get('id') or 0)
    provider_message_id = str(message_id or '').strip()
    normalized_mode = str(id_mode or '').strip().lower()
    if not account_id or not provider_message_id:
        return ''
    if normalized_mode and normalized_mode != 'graph':
        return ''
    if provider_message_id.startswith('imap:'):
        return ''
    try:
        db = get_db()
        own_row = db.execute(
            '''SELECT 1 FROM retained_normal_mail_messages
               WHERE provider_message_id = ? AND account_id = ?
                 AND (id_mode = 'graph' OR id_mode = '')
               LIMIT 1''',
            (provider_message_id, account_id),
        ).fetchone()
        if own_row:
            return ''
        foreign_row = db.execute(
            '''SELECT a.email AS email
               FROM retained_normal_mail_messages m
               JOIN accounts a ON a.id = m.account_id
               WHERE m.provider_message_id = ? AND m.account_id != ?
                 AND (m.id_mode = 'graph' OR m.id_mode = '')
               LIMIT 1''',
            (provider_message_id, account_id),
        ).fetchone()
    except Exception:
        return ''
    return str(foreign_row['email'] or '').strip() if foreign_row else ''


def fetch_email_detail_for_account(account, message_id, method='graph', folder='inbox',
                                   id_mode='', prefer_local=False, strict_id_mode=False,
                                   force_method=False):
    if str(id_mode or '').strip().lower() == 'sequence':
        return imap_identity_error_result(ImapMessageIdentityError())
    if account.get('icloud_address'):
        primary = dict(account)
        address = primary.pop('icloud_address')
        result = fetch_email_detail_for_account(primary, message_id, method, folder, id_mode,
            prefer_local=prefer_local, strict_id_mode=strict_id_mode, force_method=force_method)
        if result.get('success') and belongs_to(result.get('email', {}), address):
            return result
        if prefer_local and result.get('source') == 'local_retention':
            return fetch_email_detail_for_account(account, message_id, method, folder, id_mode,
                prefer_local=False, strict_id_mode=strict_id_mode, force_method=force_method)
        return {'success': False, 'error': '邮件不属于该隐藏地址或缺少收件证据', 'code': 'ICLOUD_MESSAGE_NOT_FOUND'}
    proxy_url = get_account_proxy_url(account)
    fallback_proxy_urls = get_account_proxy_failover_urls(account)

    if prefer_local and is_normal_mail_local_retention_enabled():
        foreign_owner = find_retained_normal_mail_other_owner(account, message_id, id_mode)
        if foreign_owner:
            return build_mailbox_mismatch_error(account, message_id, foreign_owner=foreign_owner)
        retained_detail = fetch_retained_normal_mail_detail(account, folder, message_id, id_mode)
        if retained_detail and not retained_detail_has_incomplete_attachment_metadata(retained_detail):
            return retained_detail

    if account.get('account_type') == 'imap':
        result = fetch_imap_account_detail_response(
            account, folder, message_id, method, id_mode, proxy_url,
            strict_id_mode=strict_id_mode,
        )
        if result.get('success'):
            return result
        return {
            'success': False,
            'error': normalize_email_detail_error(result.get('error')),
            'method': result.get('method') or 'IMAP (Generic)',
            'details': {'imap_generic': result.get('error')} if result.get('error') else {},
        }

    attempts: Dict[str, Any] = {}
    stored_channel = get_account_authorization_type(account)
    method_name = str(method or 'graph').strip().lower()
    if force_method and method_name in {'graph', 'imap'}:
        channel_order = (method_name,)
    elif stored_channel:
        channel_order = get_outlook_mail_channel_order(account)
    elif method_name == 'imap':
        # 显式的 IMAP ID 可能是 UID/sequence，不能误传给 Graph。
        channel_order = ('imap',)
    else:
        channel_order = ('graph', 'imap')

    for channel in channel_order:
        if channel == 'graph':
            graph_result = fetch_graph_detail_response(
                account, folder, message_id, 'graph', id_mode, proxy_url, fallback_proxy_urls
            )
            if graph_result.get('success'):
                if not force_method:
                    record_outlook_mail_channel(account, 'graph')
                return graph_result
            attempts['graph'] = graph_result.get('error')
            if is_terminal_graph_detail_error(attempts['graph']):
                return build_mailbox_mismatch_error(account, message_id, graph_error=attempts['graph'])
            continue

        imap_result = fetch_oauth_imap_detail_response(
            account, folder, message_id, 'imap', id_mode, proxy_url, fallback_proxy_urls,
            strict_id_mode=strict_id_mode,
        )
        if imap_result.get('success'):
            if not force_method:
                record_outlook_mail_channel(account, 'imap')
            return imap_result
        attempts['imap_new'] = imap_result.get('error')

    primary_error = attempts.get('imap_new') or attempts.get('graph')
    return {
        'success': False,
        'error': normalize_email_detail_error(primary_error),
        'method': 'IMAP (New)' if attempts.get('imap_new') is not None else (
            'Graph API' if attempts.get('graph') is not None else ''
        ),
        'details': attempts,
        'attempted': list(attempts.keys()),
    }


@app.route('/api/email/<email_addr>/<path:message_id>')
@login_required
def api_get_email_detail(email_addr, message_id):
    """获取邮件详情"""
    account = resolve_account_for_email_api(email_addr)
    if not account:
        return jsonify({'success': False, 'error': '账号不存在'})

    method = request.args.get('method', 'graph')
    folder = normalize_folder_name(request.args.get('folder', 'inbox'))
    id_mode = str(request.args.get('id_mode') or '').strip().lower()
    result = fetch_email_detail_for_account(
        account,
        message_id,
        method,
        folder,
        id_mode,
        prefer_local=is_prefer_local_detail_request(),
    )
    return jsonify(result)


def download_email_attachment_for_account(account, method, message_id, attachment_id, folder, proxy_url, fallback_proxy_urls, id_mode=''):
    if account.get('icloud_address'):
        checked = fetch_email_detail_for_account(account, message_id, method, folder, id_mode)
        if not checked.get('success'):
            return checked
    if account.get('account_type') == 'imap':
        return download_email_attachment_imap_generic_result(
            account['email'],
            account.get('imap_password', ''),
            account.get('imap_host', ''),
            account.get('imap_port', 993),
            message_id,
            attachment_id,
            folder,
            account.get('provider', 'custom'),
            proxy_url,
            preferred_id_mode=id_mode or 'uid',
        )

    if method == 'graph':
        return download_email_attachment_graph_result(
            account['client_id'],
            account['refresh_token'],
            message_id,
            attachment_id,
            proxy_url,
            fallback_proxy_urls,
            account=account,
        )

    return download_email_attachment_imap_result(
        account['email'],
        account['client_id'],
        account['refresh_token'],
        message_id,
        attachment_id,
        folder,
        proxy_url,
        fallback_proxy_urls,
        id_mode,
        account_record=account,
    )


def get_email_attachment_metadata_for_download(account, method, message_id, folder, proxy_url, fallback_proxy_urls, id_mode=''):
    if account.get('icloud_address'):
        checked = fetch_email_detail_for_account(account, message_id, method, folder, id_mode)
        if not checked.get('success'):
            return checked
    if account.get('account_type') == 'imap':
        detail_result = get_email_detail_imap_generic_result(
            account['email'],
            account.get('imap_password', ''),
            account.get('imap_host', ''),
            account.get('imap_port', 993),
            message_id,
            folder,
            account.get('provider', 'custom'),
            proxy_url,
            preferred_id_mode=id_mode or 'uid',
        )
        if detail_result.get('success'):
            return {'success': True, 'attachments': detail_result.get('email', {}).get('attachments', [])}
        return {'success': False, 'error': detail_result.get('error', '获取附件列表失败')}

    if method == 'graph':
        attachments = get_email_attachments_graph(
            account['client_id'],
            account['refresh_token'],
            message_id,
            proxy_url,
            fallback_proxy_urls,
        )
        if attachments is None:
            return {'success': False, 'error': '获取附件列表失败'}
        return {'success': True, 'attachments': attachments}

    detail = get_email_detail_imap(
        account['email'],
        account['client_id'],
        account['refresh_token'],
        message_id,
        folder,
        proxy_url,
        fallback_proxy_urls,
        id_mode or 'uid',
    )
    if detail:
        return {'success': True, 'attachments': detail.get('attachments', [])}
    return {'success': False, 'error': '获取附件列表失败'}


def build_zip_attachment_name(filename, used_names):
    filename = sanitize_attachment_filename(filename, 'attachment')
    name_root, dot, extension = filename.rpartition('.')
    if not dot or not name_root:
        name_root = filename
        extension = ''

    candidate = filename
    counter = 2
    while candidate in used_names:
        suffix = f" ({counter})"
        candidate = f"{name_root}{suffix}.{extension}" if extension else f"{name_root}{suffix}"
        counter += 1
    used_names.add(candidate)
    return candidate


ZIP_STREAM_CHUNK_SIZE = 64 * 1024


class StreamingZipBuffer:
    def __init__(self):
        self._position = 0
        self._chunks = []

    def write(self, data):
        if not data:
            return 0
        chunk = bytes(data)
        self._chunks.append(chunk)
        self._position += len(chunk)
        return len(chunk)

    def tell(self):
        return self._position

    def seek(self, *_args, **_kwargs):
        raise OSError('streaming zip buffer does not support seek')

    def flush(self):
        pass

    def drain(self):
        chunks = self._chunks
        self._chunks = []
        return chunks


def iter_zip_content_chunks(content, chunk_size=ZIP_STREAM_CHUNK_SIZE):
    if isinstance(content, str):
        content = content.encode('utf-8')
    content = content or b''
    for offset in range(0, len(content), chunk_size):
        yield content[offset:offset + chunk_size]


def drain_streaming_zip_buffer(zip_buffer):
    for chunk in zip_buffer.drain():
        if chunk:
            yield chunk


def stringify_attachment_download_error(error):
    if isinstance(error, dict):
        return str(error.get('message') or error.get('code') or error)
    return str(error or '获取附件失败')


def stream_email_attachments_zip(account, method, message_id, attachments, folder, proxy_url, fallback_proxy_urls, id_mode=''):
    import zipfile

    zip_buffer = StreamingZipBuffer()
    used_names = set()
    error_lines = []

    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED, allowZip64=True) as archive:
        for attachment in attachments:
            result = download_email_attachment_for_account(
                account,
                method,
                message_id,
                attachment.get('id'),
                folder,
                proxy_url,
                fallback_proxy_urls,
                attachment.get('id_mode') or id_mode,
            )
            if not result.get('success'):
                attachment_name = sanitize_attachment_filename(
                    attachment.get('name', ''),
                    str(attachment.get('id') or 'attachment')
                )
                error_lines.append(f"{attachment_name}: {stringify_attachment_download_error(result.get('error'))}")
                continue

            zip_name = build_zip_attachment_name(
                result.get('filename') or attachment.get('name') or 'attachment',
                used_names
            )
            content = result.get('content', b'') or b''
            with archive.open(zip_name, 'w') as entry:
                yield from drain_streaming_zip_buffer(zip_buffer)
                for chunk in iter_zip_content_chunks(content):
                    entry.write(chunk)
                    yield from drain_streaming_zip_buffer(zip_buffer)
            yield from drain_streaming_zip_buffer(zip_buffer)

        if error_lines:
            error_name = build_zip_attachment_name('download-errors.txt', used_names)
            error_content = '\n'.join(error_lines)
            with archive.open(error_name, 'w') as entry:
                yield from drain_streaming_zip_buffer(zip_buffer)
                for chunk in iter_zip_content_chunks(error_content):
                    entry.write(chunk)
                    yield from drain_streaming_zip_buffer(zip_buffer)
            yield from drain_streaming_zip_buffer(zip_buffer)

    yield from drain_streaming_zip_buffer(zip_buffer)


@app.route('/api/email/<email_addr>/<path:message_id>/attachments/download-all')
@login_required
def api_download_all_email_attachments(email_addr, message_id):
    """打包下载邮件所有附件"""
    account = resolve_account_for_email_api(email_addr)
    if not account:
        return jsonify({'success': False, 'error': '账号不存在'})

    method = request.args.get('method', 'graph')
    folder = normalize_folder_name(request.args.get('folder', 'inbox'))
    id_mode = str(request.args.get('id_mode') or '').strip().lower()
    proxy_url = get_account_proxy_url(account)
    fallback_proxy_urls = get_account_proxy_failover_urls(account)
    metadata_result = get_email_attachment_metadata_for_download(
        account,
        method,
        message_id,
        folder,
        proxy_url,
        fallback_proxy_urls,
        id_mode,
    )
    if not metadata_result.get('success'):
        return jsonify({'success': False, 'error': metadata_result.get('error', '获取附件列表失败')})

    attachments = [attachment for attachment in metadata_result.get('attachments', []) if attachment.get('id')]
    if not attachments:
        return jsonify({'success': False, 'error': '没有可下载附件'})

    response = Response(
        stream_email_attachments_zip(
            account,
            method,
            message_id,
            attachments,
            folder,
            proxy_url,
            fallback_proxy_urls,
            id_mode,
        ),
        mimetype='application/zip'
    )
    response.headers['Content-Disposition'] = "attachment; filename*=UTF-8''attachments.zip"
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/api/email/<email_addr>/<path:message_id>/attachments/<path:attachment_id>')
@login_required
def api_download_email_attachment(email_addr, message_id, attachment_id):
    """下载邮件附件"""
    account = resolve_account_for_email_api(email_addr)
    if not account:
        return jsonify({'success': False, 'error': '账号不存在'})

    method = request.args.get('method', 'graph')
    folder = normalize_folder_name(request.args.get('folder', 'inbox'))
    id_mode = str(request.args.get('id_mode') or '').strip().lower()
    proxy_url = get_account_proxy_url(account)
    fallback_proxy_urls = get_account_proxy_failover_urls(account)
    result = download_email_attachment_for_account(
        account,
        method,
        message_id,
        attachment_id,
        folder,
        proxy_url,
        fallback_proxy_urls,
        id_mode,
    )

    if not result.get('success'):
        return jsonify({'success': False, 'error': result.get('error', '获取附件失败')})

    filename = sanitize_attachment_filename(result.get('filename', ''), 'attachment')
    encoded_filename = quote(filename)
    content_type = result.get('content_type', 'application/octet-stream') or 'application/octet-stream'
    response = Response(result.get('content', b''), mimetype=content_type)
    response.headers['Content-Disposition'] = f"attachment; filename*=UTF-8''{encoded_filename}"
    return response
