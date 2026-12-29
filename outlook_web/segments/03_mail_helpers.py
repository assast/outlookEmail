from __future__ import annotations
from outlook_web.icloud_mail import message_recipient_headers

import secrets
import threading

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from outlook_web.mail_datetime import parse_mail_datetime

if TYPE_CHECKING:
    # These segmented files are executed into the shared `web_outlook_app`
    # globals at runtime. Importing from the assembled module keeps IDE
    # inspections from flagging the shared names as unresolved.
    from web_outlook_app import *  # noqa: F403


DIRECT_PROXY_SENTINEL = "__DIRECT__"
_outlook_account_token_locks_guard = threading.Lock()
_outlook_account_token_locks: Dict[str, threading.Lock] = {}
# PySocks 仅在 username 与 password 均为真值时启用 SOCKS5 UserPass。
# 密码为空时会退化为 NO AUTH，Resin 收不到 Platform.Account，粘性租约不会创建。
# 用非空占位密码强制走 UserPass；Resin 在 RESIN_PROXY_TOKEN="" 时接受任意密码。
SOCKS_EMPTY_PASSWORD_PLACEHOLDER = "\x00"


def resolve_socks_proxy_auth(
    username: Optional[str],
    password: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """为 PySocks 规范化认证：有用户名但密码为空时补占位密码，确保发送 UserPass。"""
    if not username:
        return None, None
    if password:
        return username, password
    return username, SOCKS_EMPTY_PASSWORD_PLACEHOLDER


def get_outlook_account_token_lock(account: Any) -> threading.Lock:
    """同一 Outlook 账号的邮件与主动刷新共用一把进程内令牌锁。"""
    if isinstance(account, dict):
        account_id = str(account.get('id') or '').strip()
        email_addr = str(account.get('email') or '').strip().lower()
        key = account_id or email_addr or str(id(account))
    else:
        key = str(account or '').strip() or str(id(account))
    with _outlook_account_token_locks_guard:
        return _outlook_account_token_locks.setdefault(key, threading.Lock())


def _get_access_token_for_account(
    token_getter: Any,
    client_id: str,
    refresh_token: str,
    proxy_url: str,
    fallback_proxy_urls: Optional[List[str]],
    account: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    if account is None:
        return token_getter(client_id, refresh_token, proxy_url, fallback_proxy_urls)

    with get_outlook_account_token_lock(account):
        account_id = int(account.get('id') or 0)
        current_refresh_token = str(account.get('refresh_token') or refresh_token).strip()
        if account_id > 0:
            try:
                stored = get_db().execute(
                    'SELECT refresh_token FROM accounts WHERE id = ?', (account_id,)
                ).fetchone()
                if stored and stored['refresh_token']:
                    current_refresh_token = decrypt_data(stored['refresh_token'])
                    account['refresh_token'] = current_refresh_token
            except Exception:
                pass

        result = token_getter(client_id, current_refresh_token, proxy_url, fallback_proxy_urls)
        new_refresh_token = str(result.get('refresh_token') or '').strip()
        if result.get('success') and account_id > 0 and new_refresh_token and new_refresh_token != current_refresh_token:
            try:
                saved = persist_rotated_refresh_token(
                    account_id,
                    new_refresh_token,
                    refresh_token_expires_in=result.get('refresh_token_expires_in'),
                    expected_refresh_token=current_refresh_token,
                )
                if not saved:
                    raise RuntimeError('Refresh Token 写回未成功')
                account['refresh_token'] = new_refresh_token
                account['refresh_token_updated_at'] = format_refresh_token_datetime(
                    datetime.now(OUTLOOK_REFRESH_TIMEZONE)
                )
                account['refresh_token_expires_at'] = build_refresh_token_expiry(
                    refresh_token_expires_in=result.get('refresh_token_expires_in'),
                    default_lifetime_days=get_refresh_token_default_lifetime_days(),
                )
            except Exception as exc:
                app.logger.warning(
                    '取信后保存轮换 Refresh Token 失败：account_id=%s error=%s',
                    account_id,
                    sanitize_error_details(str(exc)),
                )
        return result


def prepare_proxy_url_for_transport(proxy_url: str) -> str:
    """把代理 URL 转成底层客户端可用的形式（修复 SOCKS 空密码不发认证）。"""
    value = str(proxy_url or "").strip()
    if not value or value == DIRECT_PROXY_SENTINEL:
        return value

    parsed = urlparse(value)
    scheme = (parsed.scheme or "").lower()
    if not scheme.startswith("socks"):
        return value

    username = unquote(parsed.username) if parsed.username else None
    if not username:
        return value

    raw_password = unquote(parsed.password) if parsed.password is not None else None
    auth_user, auth_pass = resolve_socks_proxy_auth(username, raw_password)
    if not auth_user or auth_pass is None:
        return value
    # 已有非空密码且无需改写
    if raw_password:
        return value

    host = parsed.hostname or ""
    if not host:
        return value
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    userinfo = f"{quote(auth_user, safe='')}:{quote(auth_pass, safe='')}"
    if parsed.port is not None:
        netloc = f"{userinfo}@{host}:{parsed.port}"
    else:
        netloc = f"{userinfo}@{host}"
    rebuilt = f"{parsed.scheme}://{netloc}"
    if parsed.path:
        rebuilt += parsed.path
    if parsed.query:
        rebuilt += f"?{parsed.query}"
    if parsed.fragment:
        rebuilt += f"#{parsed.fragment}"
    return rebuilt


def build_proxies(proxy_url: str) -> Optional[Dict[str, str]]:
    """构建 requests 的 proxies 参数"""
    if not proxy_url:
        return None
    transport_url = prepare_proxy_url_for_transport(proxy_url)
    return {"http": transport_url, "https": transport_url}


def build_direct_proxies() -> Dict[str, None]:
    """显式禁用 requests 的环境代理，确保走直连"""
    return {"http": None, "https": None, "all": None}


def normalize_proxy_candidate(proxy_value: Any) -> str:
    value = str(proxy_value or '').strip()
    if not value:
        return ''
    if value.lower() == 'direct' or value == '直连':
        return DIRECT_PROXY_SENTINEL
    return value


def get_proxy_failover_candidates(primary_proxy_url: str = '',
                                  fallback_proxy_urls: Optional[List[str]] = None) -> List[tuple[str, str]]:
    primary = normalize_proxy_candidate(primary_proxy_url)
    if not primary:
        return []

    candidates: List[tuple[str, str]] = [('primary', primary)]
    seen = {primary}

    for index, raw_candidate in enumerate(fallback_proxy_urls or [], start=1):
        candidate = normalize_proxy_candidate(raw_candidate)
        if not candidate or candidate in seen:
            continue
        seen.add(candidate)
        candidates.append((f'fallback{index}', candidate))

    return candidates


def is_proxy_connection_error(exc: Exception) -> bool:
    if isinstance(exc, requests.exceptions.ProxyError):
        return True
    if isinstance(exc, requests.exceptions.ConnectTimeout):
        return True
    if not isinstance(exc, requests.exceptions.ConnectionError):
        return False
    message = str(exc).lower()
    return any(marker in message for marker in (
        'socks',
        'proxy',
        'tunnel connection failed',
        'connection refused',
        'host unreachable',
    ))


def should_retry_next_proxy(exc: Exception, proxy_candidate: str) -> bool:
    if proxy_candidate == DIRECT_PROXY_SENTINEL:
        return isinstance(exc, (requests.exceptions.ConnectionError, requests.exceptions.Timeout))
    return is_proxy_connection_error(exc)


def build_mail_fetch_error(exc: Exception, proxy_url: str = '', operation: str = '获取邮件',
                           legacy_code: str = '', legacy_message: str = '',
                           legacy_type: str = '', legacy_status: Optional[int] = None) -> Dict[str, Any]:
    """把代理、网络和超时异常转换成前端可直接展示的错误。"""
    error_type = type(exc).__name__
    raw_details = sanitize_error_details(str(exc)).strip()
    details_lower = raw_details.lower()
    proxy_configured = bool(str(proxy_url or '').strip())
    proxy_failures = getattr(exc, 'proxy_failures', None) or []
    last_proxy_attempt = proxy_failures[-1] if proxy_failures else {}
    proxy_route_available = proxy_configured and last_proxy_attempt.get('proxy', True) is not False
    proxy_related = (
        isinstance(exc, requests.exceptions.ProxyError)
        or any(marker in details_lower for marker in ('proxy', 'socks', 'tunnel connection failed'))
        or (proxy_route_available and is_proxy_connection_error(exc))
    )
    timeout_related = (
        isinstance(exc, (requests.exceptions.Timeout, TimeoutError, socket.timeout))
        or any(marker in details_lower for marker in ('timed out', 'timeout', '超时'))
    )
    tls_related = isinstance(exc, requests.exceptions.SSLError) or any(
        marker in details_lower for marker in ('ssl', 'tls', 'certificate verify failed')
    )
    connection_related = (
        isinstance(exc, (requests.exceptions.ConnectionError, socket.gaierror, ConnectionError))
        or any(marker in details_lower for marker in (
            'connection refused',
            'connection reset',
            'host unreachable',
            'name or service not known',
            'temporary failure in name resolution',
            'network is unreachable',
        ))
    )

    if proxy_related:
        reason_code = 'MAIL_PROXY_FAILED'
        category = 'proxy'
        status = 502
        message = '代理连接失败：无法通过当前代理访问邮件服务，请检查代理地址、端口、认证信息和回退代理设置'
    elif timeout_related:
        reason_code = 'MAIL_NETWORK_TIMEOUT'
        category = 'network'
        status = 504
        message = '网络连接超时：邮件服务未在规定时间内响应，请检查网络、代理和服务地址'
    elif tls_related:
        reason_code = 'MAIL_TLS_FAILED'
        category = 'network'
        status = 502
        message = 'TLS/SSL 连接失败：请检查邮件服务地址、端口和系统证书'
    elif connection_related:
        reason_code = 'MAIL_NETWORK_FAILED'
        category = 'network'
        status = 502
        message = '网络连接失败：无法连接邮件服务，请检查 DNS、防火墙、代理和服务地址'
    else:
        reason_code = 'MAIL_FETCH_EXCEPTION'
        category = 'mail'
        status = 500
        message = legacy_message or f'{operation}失败，请查看详细错误信息'

    if proxy_failures:
        error_details: Any = {
            'exception': raw_details,
            'proxy_attempts': proxy_failures,
        }
    else:
        error_details = raw_details

    payload = build_error_payload(
        legacy_code or reason_code,
        message,
        legacy_type or error_type,
        legacy_status if legacy_status is not None else status,
        error_details,
    )
    payload['reason_code'] = reason_code
    payload['category'] = category
    payload['proxy_configured'] = proxy_configured
    payload['retryable'] = category in {'proxy', 'network'}
    return payload


def format_proxy_for_log(proxy_value: Any) -> str:
    """控制台/日志用代理展示：保留用户名（Resin Platform.Account），隐藏密码。"""
    value = str(proxy_value or '').strip()
    if not value:
        return '直连(未配置应用代理)'
    if value == DIRECT_PROXY_SENTINEL or value.lower() in ('direct', '直连'):
        return 'direct'
    parsed = urlparse(value)
    if not parsed.scheme or not parsed.hostname:
        return sanitize_error_details(value)
    host = parsed.hostname
    if ':' in host and not host.startswith('['):
        host = f'[{host}]'
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is not None:
        host = f'{host}:{port}'
    username = unquote(parsed.username) if parsed.username else None
    if username is not None:
        if parsed.password is not None:
            host = f'{username}:***@{host}'
        else:
            host = f'{username}@{host}'
    return f'{parsed.scheme}://{host}'


def parse_resin_proxy_identity(proxy_value: Any) -> tuple[str, str]:
    """按 Resin V1 规则从代理 URL 用户名解析 Platform / Account（第一个 '.' 分割）。"""
    value = str(proxy_value or '').strip()
    if not value or value == DIRECT_PROXY_SENTINEL:
        return '', ''
    parsed = urlparse(value)
    username = unquote(parsed.username) if parsed.username else ''
    if not username:
        return '', ''
    if '.' in username:
        platform, account = username.split('.', 1)
        return platform, account
    return username, ''


def log_outbound_proxy_usage(context: str, proxy_value: Any = '', *, label: str = '') -> None:
    """记录本次实际使用的代理（受 LOG_LEVEL 控制，默认 INFO 可见）。"""
    display = format_proxy_for_log(proxy_value)
    suffix = f' ({label})' if label else ''
    platform, account = parse_resin_proxy_identity(proxy_value)
    identity = ''
    if platform or account:
        identity = f' | Resin身份 Platform={platform or "(空)"} Account={account or "(空-无粘性租约)"}'
    message = f'[代理] {context}{suffix}: {display}{identity}'
    try:
        app.logger.info(message)
    except Exception:
        pass


def build_request_kwargs_for_proxy(kwargs: Dict[str, Any], proxy_candidate: str) -> Dict[str, Any]:
    request_kwargs = dict(kwargs)
    if proxy_candidate == DIRECT_PROXY_SENTINEL:
        request_kwargs['proxies'] = build_direct_proxies()
        return request_kwargs

    proxies = build_proxies(proxy_candidate)
    if proxies:
        request_kwargs['proxies'] = proxies
    return request_kwargs


def request_with_proxy_failover(method: str, url: str, *, proxy_url: str = None,
                                fallback_proxy_urls: Optional[List[str]] = None,
                                sensitive_url: bool = False, **kwargs):
    logged_url = '[通知地址已隐藏]' if sensitive_url else url
    candidates = get_proxy_failover_candidates(proxy_url or '', fallback_proxy_urls)
    if not candidates:
        log_outbound_proxy_usage(f'{method.upper()} {logged_url}', '')
        return requests.request(method, url, **kwargs)

    last_exc = None
    proxy_failures = []
    for index, (label, candidate) in enumerate(candidates):
        log_outbound_proxy_usage(f'{method.upper()} {logged_url}', candidate, label=label)
        request_kwargs = build_request_kwargs_for_proxy(kwargs, candidate)
        try:
            response = requests.request(method, url, **request_kwargs)
            if index > 0:
                app.logger.warning(
                    "Proxy candidate %s succeeded for %s %s after previous failures",
                    label,
                    method.upper(),
                    logged_url,
                )
            return response
        except Exception as exc:
            last_exc = exc
            proxy_failures.append({
                'candidate': label,
                'proxy': candidate != DIRECT_PROXY_SENTINEL,
                'type': type(exc).__name__,
                'details': sanitize_error_details(str(exc)),
            })
            try:
                exc.proxy_failures = list(proxy_failures)
            except Exception:
                pass
            if index == len(candidates) - 1 or not should_retry_next_proxy(exc, candidate):
                raise
            app.logger.warning(
                "Proxy candidate %s failed for %s %s: %s",
                label,
                method.upper(),
                logged_url,
                type(exc).__name__ if sensitive_url else sanitize_error_details(str(exc)),
            )

    if last_exc:
        raise last_exc
    raise RuntimeError(f"请求失败: {method.upper()} {url}")


def post_with_proxy_fallback(url: str, *, proxy_url: str = None,
                             fallback_proxy_urls: Optional[List[str]] = None, **kwargs):
    return request_with_proxy_failover(
        'post',
        url,
        proxy_url=proxy_url,
        fallback_proxy_urls=fallback_proxy_urls,
        **kwargs
    )


GRAPH_DEFAULT_TOKEN_SCOPE = "https://graph.microsoft.com/.default"

# 每个账号最近一次成功的 token scope 缓存（进程内）。键为 client_id + refresh_token 的摘要，
# 避免在内存中明文保存 refresh_token。显式配置的 scope 优先级高于自动回退。
GRAPH_TOKEN_SCOPE_CACHE_LIMIT = 2048
_graph_token_scope_preferences: Dict[str, str] = {}
_graph_token_scope_last_success: Dict[str, str] = {}
_graph_token_scope_cache_lock = threading.Lock()


def _graph_token_scope_cache_key(client_id: str, refresh_token: str) -> str:
    payload = f"{client_id or ''}\n{refresh_token or ''}".encode('utf-8')
    return hashlib.sha256(payload).hexdigest()


def _trim_graph_token_scope_cache(cache: Dict[str, str]) -> None:
    while len(cache) > GRAPH_TOKEN_SCOPE_CACHE_LIMIT:
        cache.pop(next(iter(cache)), None)


def register_graph_token_scope_preference(client_id: str, refresh_token: str, scope: str) -> None:
    """登记账号显式选择的 scope；空字符串表示自动模式（清除旧选择）。"""
    normalized = ' '.join(str(scope or '').split())
    if not client_id or not refresh_token:
        return
    key = _graph_token_scope_cache_key(client_id, refresh_token)
    with _graph_token_scope_cache_lock:
        # 配置变化后不再沿用旧 scope；重复读取自动账号仍保留成功项以加速拉信。
        if _graph_token_scope_preferences.get(key, '') != normalized:
            _graph_token_scope_last_success.pop(key, None)
        if normalized:
            _graph_token_scope_preferences[key] = normalized
            _trim_graph_token_scope_cache(_graph_token_scope_preferences)
        else:
            _graph_token_scope_preferences.pop(key, None)


def remember_graph_token_scope(client_id: str, refresh_token: str, scope: str) -> None:
    """记录一次实际成功的 scope，下次优先尝试。"""
    normalized = ' '.join(str(scope or '').split())
    if not client_id or not refresh_token or not normalized:
        return
    key = _graph_token_scope_cache_key(client_id, refresh_token)
    with _graph_token_scope_cache_lock:
        _graph_token_scope_last_success[key] = normalized
        _trim_graph_token_scope_cache(_graph_token_scope_last_success)


def reset_graph_token_scope_cache() -> None:
    """清空进程内 scope 缓存（测试或配置变更后使用）。"""
    with _graph_token_scope_cache_lock:
        _graph_token_scope_preferences.clear()
        _graph_token_scope_last_success.clear()


def get_preferred_graph_token_scope(client_id: str, refresh_token: str) -> str:
    """返回显式选择或最近一次成功的 scope，未命中返回空字符串。"""
    if not client_id or not refresh_token:
        return ''
    key = _graph_token_scope_cache_key(client_id, refresh_token)
    with _graph_token_scope_cache_lock:
        return _graph_token_scope_preferences.get(key) or _graph_token_scope_last_success.get(key) or ''


def prioritize_graph_token_scope_candidates(candidates: List[tuple[str, str]],
                                            preferred_scope: str = '') -> List[tuple[str, str]]:
    """把首选 scope 提到最前，其余候选保持原顺序。"""
    preferred = ' '.join(str(preferred_scope or '').split())
    if not preferred:
        return candidates
    ordered = [('preferred', preferred)]
    ordered.extend((label, scope) for label, scope in candidates if scope != preferred)
    return ordered


def build_graph_refresh_scope(graph_scopes: List[str]) -> str:
    scopes = [scope for scope in graph_scopes if scope]
    if 'offline_access' in OAUTH_SCOPES:
        scopes.append('offline_access')
    return ' '.join(scopes)


def get_graph_token_scope_candidates(include_original_scope_fallback: bool = False) -> List[tuple[str, str]]:
    if include_original_scope_fallback:
        return [('default', GRAPH_DEFAULT_TOKEN_SCOPE), ('original', '')]

    configured_graph_scopes = [
        scope for scope in OAUTH_GRAPH_SCOPES
        if str(scope or '').startswith('https://graph.microsoft.com/')
    ]
    read_write_graph_scopes = [
        scope for scope in configured_graph_scopes
        if scope != 'https://graph.microsoft.com/Mail.Send'
    ]
    read_graph_scopes = [
        scope for scope in read_write_graph_scopes
        if scope != 'https://graph.microsoft.com/Mail.ReadWrite'
    ]
    raw_candidates = [
        ('configured', build_graph_refresh_scope(configured_graph_scopes)),
        ('read_write', build_graph_refresh_scope(read_write_graph_scopes)),
        ('read', build_graph_refresh_scope(read_graph_scopes)),
        ('default', GRAPH_DEFAULT_TOKEN_SCOPE),
    ]
    candidates = []
    seen_scopes = set()
    for label, scope in raw_candidates:
        if scope in seen_scopes:
            continue
        seen_scopes.add(scope)
        candidates.append((label, scope))
    return candidates


def is_graph_token_scope_retryable_response(response) -> bool:
    if response.status_code not in {400, 401, 403}:
        return False
    details = get_response_details(response)
    if isinstance(details, dict):
        error_code = str(details.get('error') or '').strip().lower()
        details_text = json.dumps(details, ensure_ascii=True).lower()
    else:
        error_code = ''
        details_text = str(details or '').lower()

    if error_code in {'invalid_scope', 'consent_required', 'interaction_required'}:
        return True
    return any(marker in details_text for marker in (
        'aadsts90023',
        'aadsts70000',
        'aadsts70011',
        'no applicable permissions',
        'requested are unauthorized or expired',
        'consent',
        'invalid scope',
    ))


def extract_refresh_token_from_response(response) -> str:
    """只提取响应中非空的 refresh_token，未返回时保留已有 token。"""
    try:
        payload = response.json()
    except ValueError:
        return ''
    token = payload.get('refresh_token') if isinstance(payload, dict) else None
    return token.strip() if isinstance(token, str) else ''


def request_graph_token_response(client_id: str, refresh_token: str, proxy_url: str = None,
                                 fallback_proxy_urls: Optional[List[str]] = None,
                                 include_original_scope_fallback: bool = False,
                                 preferred_scope: Optional[str] = None, *, required_scope: str = ''):
    """拉信优先显式 scope；刷新优先 .default，缺少 refresh_token 时尝试原始 scope。"""
    last_response = None
    successful_response = None
    candidates = get_graph_token_scope_candidates(include_original_scope_fallback)
    if not include_original_scope_fallback:
        scope_hint = ' '.join(str(preferred_scope or '').split())
        if not scope_hint:
            scope_hint = get_preferred_graph_token_scope(client_id, refresh_token)
        candidates = prioritize_graph_token_scope_candidates(candidates, scope_hint)
        if required_scope:
            # 写操作不能使用缺少对应权限的只读缓存或回退项；.default 由已有授权决定权限。
            compatible_scopes = {
                required_scope, required_scope.rsplit('/', 1)[-1], GRAPH_DEFAULT_TOKEN_SCOPE, '.default',
            }
            candidates = [
                (label, scope) for label, scope in candidates
                if compatible_scopes.intersection(scope.split())
            ]
    for index, (_label, scope) in enumerate(candidates):
        data = {
            "client_id": client_id,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        }
        if scope:
            data["scope"] = scope

        try:
            response = post_with_proxy_fallback(
                TOKEN_URL_GRAPH,
                data=data,
                timeout=HTTP_REQUEST_TIMEOUT,
                proxy_url=proxy_url,
                fallback_proxy_urls=fallback_proxy_urls,
            )
        except requests.exceptions.RequestException:
            if successful_response is not None:
                return successful_response
            raise
        last_response = response
        if response.status_code == 200:
            if not include_original_scope_fallback:
                remember_graph_token_scope(client_id, refresh_token, scope)
                rotated_refresh_token = extract_refresh_token_from_response(response)
                if rotated_refresh_token and rotated_refresh_token != refresh_token:
                    remember_graph_token_scope(client_id, rotated_refresh_token, scope)
                return response
            rotated_refresh_token = extract_refresh_token_from_response(response)
            if rotated_refresh_token and rotated_refresh_token != refresh_token:
                return response
            if successful_response is None:
                successful_response = response
            if index == len(candidates) - 1:
                return successful_response
            continue
        if successful_response is not None:
            return successful_response
        if index == len(candidates) - 1 or not is_graph_token_scope_retryable_response(response):
            return response

    return last_response


def get_with_proxy_fallback(url: str, *, proxy_url: str = None,
                            fallback_proxy_urls: Optional[List[str]] = None, **kwargs):
    return request_with_proxy_failover(
        'get',
        url,
        proxy_url=proxy_url,
        fallback_proxy_urls=fallback_proxy_urls,
        **kwargs
    )


@contextmanager
def proxy_socket_context(proxy_url: str):
    if not proxy_url or not socks:
        log_outbound_proxy_usage('IMAP socket', proxy_url or '')
        yield
        return

    parsed = urlparse(proxy_url)
    scheme = (parsed.scheme or '').lower()
    proxy_type_map = {
        'socks5': socks.SOCKS5,
        'socks5h': socks.SOCKS5,
        'socks4': socks.SOCKS4,
        'http': socks.HTTP,
        'https': socks.HTTP,
    }
    proxy_type = proxy_type_map.get(scheme)
    if not proxy_type or not parsed.hostname or not parsed.port:
        log_outbound_proxy_usage('IMAP socket(无效代理,回退直连)', proxy_url)
        yield
        return

    username = unquote(parsed.username) if parsed.username else None
    # 区分「无密码字段」与「空密码」：password 可能是 ''
    password = unquote(parsed.password) if parsed.password is not None else None
    username, password = resolve_socks_proxy_auth(username, password)
    rdns = scheme == 'socks5h'
    log_outbound_proxy_usage('IMAP socket', proxy_url)

    with proxy_socket_lock:
        original_socket = socket.socket
        try:
            socks.set_default_proxy(
                proxy_type,
                parsed.hostname,
                parsed.port,
                username=username,
                password=password,
                rdns=rdns
            )
            socket.socket = socks.socksocket
            yield
        finally:
            socket.socket = original_socket
            socks.set_default_proxy()


def _get_access_token_graph_result_core(client_id: str, refresh_token: str, proxy_url: str = None,
                                        fallback_proxy_urls: Optional[List[str]] = None, *,
                                        required_scope: str = '') -> Dict[str, Any]:
    """获取 Graph API access_token（包含错误详情）"""
    try:
        res = request_graph_token_response(
            client_id,
            refresh_token,
            proxy_url,
            fallback_proxy_urls,
            required_scope=required_scope,
        )

        if res.status_code != 200:
            details = get_response_details(res)
            return {
                "success": False,
                "error": build_error_payload(
                    "GRAPH_TOKEN_FAILED",
                    "获取访问令牌失败",
                    "GraphAPIError",
                    res.status_code,
                    details
                )
            }

        payload = res.json()
        access_token = payload.get("access_token")
        if not access_token:
            return {
                "success": False,
                "error": build_error_payload(
                    "GRAPH_TOKEN_MISSING",
                    "获取访问令牌失败",
                    "GraphAPIError",
                    res.status_code,
                    payload
                )
            }

        try:
            refresh_token_expires_in = int(payload.get('refresh_token_expires_in') or 0)
        except (TypeError, ValueError):
            refresh_token_expires_in = 0
        return {
            "success": True,
            "access_token": access_token,
            "refresh_token": str(payload.get('refresh_token') or '').strip(),
            "refresh_token_expires_in": max(0, refresh_token_expires_in),
        }
    except Exception as exc:
        return {
            "success": False,
            "error": build_mail_fetch_error(
                exc,
                proxy_url,
                '获取访问令牌',
                legacy_code='GRAPH_TOKEN_EXCEPTION',
                legacy_message='获取访问令牌失败',
                legacy_status=500,
            )
        }


def get_access_token_graph_result(client_id: str, refresh_token: str, proxy_url: str = None,
                                  fallback_proxy_urls: Optional[List[str]] = None, *,
                                  required_scope: str = '',
                                  account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    token_getter = lambda cid, token, proxy, fallbacks: _get_access_token_graph_result_core(
        cid, token, proxy, fallbacks, required_scope=required_scope,
    )
    if account is None:
        return token_getter(client_id, refresh_token, proxy_url, fallback_proxy_urls)
    return _get_access_token_for_account(
        token_getter, client_id, refresh_token, proxy_url or '', fallback_proxy_urls, account,
    )


def get_access_token_graph(client_id: str, refresh_token: str, proxy_url: str = None,
                           fallback_proxy_urls: Optional[List[str]] = None, *,
                           required_scope: str = '',
                           account: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """获取 Graph API access_token"""
    if account is None:
        result = get_access_token_graph_result(
            client_id, refresh_token, proxy_url, fallback_proxy_urls,
            required_scope=required_scope,
        )
    else:
        result = get_access_token_graph_result(
            client_id, refresh_token, proxy_url, fallback_proxy_urls,
            required_scope=required_scope, account=account,
        )
    if result.get("success"):
        return result.get("access_token")
    return None


_GRAPH_SEND_RECIPIENT_PATTERN = re.compile(r'^[^\s@]+@[^\s@]+\.[^\s@]+$')
_GRAPH_SEND_REAUTH_MARKERS = (
    'invalid_grant',
    'invalid_scope',
    'consent_required',
    'interaction_required',
    'mail.send',
    'insufficient privileges',
    'access is denied',
    'authorization has been denied',
    'token has expired',
    'token is expired',
)


def post_once_with_primary_proxy(url: str, *, proxy_url: str = None, **kwargs):
    """通过主代理仅提交一次 POST，避免结果不确定时重复写入远端服务。"""
    proxy_candidate = normalize_proxy_candidate(proxy_url)
    if proxy_candidate:
        log_outbound_proxy_usage(f'POST {url}', proxy_candidate, label='primary')
        request_kwargs = build_request_kwargs_for_proxy(kwargs, proxy_candidate)
    else:
        log_outbound_proxy_usage(f'POST {url}', '')
        request_kwargs = dict(kwargs)
    request_kwargs['allow_redirects'] = False
    return requests.request('post', url, **request_kwargs)


def normalize_graph_send_mail_payload(recipients: Any, subject: Any, body: Any) -> tuple[Optional[Dict[str, Any]], str]:
    """校验并规范化 Graph 基础发信字段。"""
    if not isinstance(recipients, list):
        return None, '收件人格式无效'

    normalized_recipients = []
    seen = set()
    for raw_recipient in recipients:
        if not isinstance(raw_recipient, str):
            return None, '收件人格式无效'
        address = raw_recipient.strip()
        normalized_address = address.lower()
        if not _GRAPH_SEND_RECIPIENT_PATTERN.fullmatch(address):
            return None, '收件人邮箱地址无效'
        if normalized_address not in seen:
            seen.add(normalized_address)
            normalized_recipients.append(normalized_address)

    if not normalized_recipients:
        return None, '请至少填写一个收件人'
    if not isinstance(subject, str) or not isinstance(body, str):
        return None, '主题和正文必须为文本'
    if '\x00' in subject or '\x00' in body:
        return None, '主题和正文不能包含空字符'
    if '\r' in subject or '\n' in subject:
        return None, '主题不能包含换行符'
    if not subject.strip() and not body.strip():
        return None, '主题和正文不能同时为空'

    return {
        'recipients': normalized_recipients,
        'subject': subject,
        'body': body,
    }, ''


def is_graph_send_reauthorization_error(status: Any, details: Any) -> bool:
    """判断发信失败是否需要用户重新完成 Graph 授权。"""
    try:
        status_code = int(status or 0)
    except (TypeError, ValueError):
        status_code = 0
    if status_code in {401, 403}:
        return True
    try:
        details_text = json.dumps(details, ensure_ascii=True).lower()
    except Exception:
        details_text = str(details or '').lower()
    return any(marker in details_text for marker in _GRAPH_SEND_REAUTH_MARKERS)


def build_graph_send_error_result(code: str, message: str, status: int, details: Any = None,
                                  *, retryable: bool = False, submission_unknown: bool = False,
                                  retry_after: Optional[int] = None) -> Dict[str, Any]:
    """构造基础发信的稳定失败结果，避免向客户端暴露敏感凭据。"""
    result = {
        'success': False,
        'submitted': False,
        'retryable': retryable,
        'submission_unknown': submission_unknown,
        'error': build_error_payload(code, message, 'GraphSendError', status, details),
    }
    if retry_after is not None:
        result['retry_after'] = retry_after
    return result


def _get_access_token_imap_for_optional_account(
    client_id: str,
    refresh_token: str,
    proxy_url: str,
    fallback_proxy_urls: Optional[List[str]],
    account_record: Optional[Dict[str, Any]],
) -> Optional[str]:
    if account_record is None:
        return get_access_token_imap(client_id, refresh_token, proxy_url, fallback_proxy_urls)
    return get_access_token_imap(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account=account_record,
    )


def _get_access_token_imap_result_for_optional_account(
    client_id: str,
    refresh_token: str,
    proxy_url: str,
    fallback_proxy_urls: Optional[List[str]],
    account_record: Optional[Dict[str, Any]],
) -> Dict[str, Any]:
    if account_record is None:
        return get_access_token_imap_result(client_id, refresh_token, proxy_url, fallback_proxy_urls)
    return get_access_token_imap_result(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account=account_record,
    )


def get_graph_send_retry_after(response) -> Optional[int]:
    """读取 Graph 429 响应中的秒级 Retry-After；非秒值交给用户稍后重试。"""
    try:
        raw_value = str((response.headers or {}).get('Retry-After') or '').strip()
        retry_after = int(raw_value)
    except (AttributeError, TypeError, ValueError):
        return None
    return retry_after if retry_after >= 0 else None


def send_graph_mail_result(client_id: str, refresh_token: str, recipients: Any, subject: Any, body: Any,
                           proxy_url: str = None,
                           fallback_proxy_urls: Optional[List[str]] = None,
                           account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """以当前 Graph 委托账号单次提交一封基础纯文本邮件。"""
    payload, validation_error = normalize_graph_send_mail_payload(recipients, subject, body)
    if validation_error:
        return build_graph_send_error_result(
            'GRAPH_SEND_INVALID_REQUEST',
            validation_error,
            400,
        )

    token_kwargs = {'required_scope': 'https://graph.microsoft.com/Mail.Send'}
    if account is not None:
        token_kwargs['account'] = account
    token_result = get_access_token_graph_result(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, **token_kwargs,
    )
    if not token_result.get('success'):
        token_error = token_result.get('error') or {}
        token_status = token_error.get('status', 502) if isinstance(token_error, dict) else 502
        token_details = token_error.get('details', '') if isinstance(token_error, dict) else token_error
        if is_graph_send_reauthorization_error(token_status, token_details):
            return build_graph_send_error_result(
                'GRAPH_SEND_REAUTH_REQUIRED',
                '发信权限不足或授权已失效，请重新完成 Graph 授权后再试',
                403,
                token_details,
            )
        return build_graph_send_error_result(
            'GRAPH_SEND_TOKEN_FAILED',
            '获取发信访问令牌失败，请稍后重试',
            int(token_status or 502),
            token_details,
            retryable=bool(token_error.get('retryable')) if isinstance(token_error, dict) else False,
        )

    graph_payload = {
        'message': {
            'subject': payload['subject'],
            'body': {
                'contentType': 'Text',
                'content': payload['body'],
            },
            'toRecipients': [
                {'emailAddress': {'address': recipient}}
                for recipient in payload['recipients']
            ],
        },
    }
    headers = {
        'Authorization': f"Bearer {token_result.get('access_token')}",
        'Content-Type': 'application/json',
    }

    try:
        response = post_once_with_primary_proxy(
            'https://graph.microsoft.com/v1.0/me/sendMail',
            headers=headers,
            json=graph_payload,
            timeout=HTTP_REQUEST_TIMEOUT,
            proxy_url=proxy_url,
        )
    except Exception as exc:
        return build_graph_send_error_result(
            'GRAPH_SEND_RESULT_UNKNOWN',
            '邮件提交结果不确定，请确认后再决定是否重新发送',
            503,
            sanitize_error_details(str(exc)),
            submission_unknown=True,
        )

    if response.status_code == 202:
        return {
            'success': True,
            'submitted': True,
            'message': '邮件已提交发送',
        }

    response_status = int(response.status_code or 502)
    response_details = get_response_details(response)
    if response_status == 429:
        retry_after = get_graph_send_retry_after(response)
        return build_graph_send_error_result(
            'GRAPH_SEND_THROTTLED',
            '发送请求过于频繁，请稍后重试',
            429,
            response_details,
            retryable=True,
            retry_after=retry_after,
        )
    if 300 <= response_status < 400 or response_status == 408 or response_status >= 500:
        return build_graph_send_error_result(
            'GRAPH_SEND_RESULT_UNKNOWN',
            '邮件提交结果不确定，请确认后再决定是否重新发送',
            response_status,
            response_details,
            submission_unknown=True,
        )
    if is_graph_send_reauthorization_error(response_status, response_details):
        return build_graph_send_error_result(
            'GRAPH_SEND_REAUTH_REQUIRED',
            '发信权限不足或授权已失效，请重新完成 Graph 授权后再试',
            403,
            response_details,
        )
    return build_graph_send_error_result(
        'GRAPH_SEND_FAILED',
        '邮件提交失败，请检查收件人和账号状态后重试',
        response_status,
        response_details,
    )


def get_emails_graph(client_id: str, refresh_token: str, folder: str = 'inbox', skip: int = 0,
                     top: int = 20, proxy_url: str = None,
                     fallback_proxy_urls: Optional[List[str]] = None,
                     account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """使用 Graph API 获取邮件列表（支持分页和文件夹选择）"""
    token_result = (
        get_access_token_graph_result(client_id, refresh_token, proxy_url, fallback_proxy_urls)
        if account is None else get_access_token_graph_result(
            client_id, refresh_token, proxy_url, fallback_proxy_urls, account=account,
        )
    )
    if not token_result.get("success"):
        return {"success": False, "error": token_result.get("error")}

    access_token = token_result.get("access_token")

    try:
        # 根据文件夹类型选择 API 端点
        # 使用 Well-known folder names，这些是 Microsoft Graph API 的标准文件夹名称
        folder_map = {
            'inbox': 'inbox',
            'junkemail': 'junkemail',  # 垃圾邮件的标准名称
            'deleteditems': 'deleteditems',  # 已删除邮件的标准名称
            'trash': 'deleteditems'  # 垃圾箱的别名
        }
        folder_name = folder_map.get(folder.lower(), 'inbox')

        url = f"https://graph.microsoft.com/v1.0/me/mailFolders/{folder_name}/messages"
        params = {
            "$top": top,
            "$skip": skip,
            "$select": "id,subject,from,toRecipients,ccRecipients,internetMessageHeaders,receivedDateTime,isRead,hasAttachments,bodyPreview",
            "$orderby": "receivedDateTime desc"
        }
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Prefer": "outlook.body-content-type='text'"
        }

        res = get_with_proxy_fallback(
            url,
            headers=headers,
            params=params,
            timeout=HTTP_REQUEST_TIMEOUT,
            proxy_url=proxy_url,
            fallback_proxy_urls=fallback_proxy_urls,
        )

        if res.status_code != 200:
            details = get_response_details(res)
            return {
                "success": False,
                "error": build_error_payload(
                    "EMAIL_FETCH_FAILED",
                    "获取邮件失败，请检查账号配置",
                    "GraphAPIError",
                    res.status_code,
                    details
                )
            }

        return {"success": True, "emails": res.json().get("value", [])}
    except Exception as exc:
        return {
            "success": False,
            "error": build_mail_fetch_error(
                exc,
                proxy_url,
                '获取邮件',
                legacy_code='EMAIL_FETCH_FAILED',
                legacy_message='获取邮件失败，请检查账号配置',
                legacy_status=500,
            )
        }


def get_raw_email_graph(client_id: str, refresh_token: str, message_id: str, proxy_url: str = None,
                        fallback_proxy_urls: Optional[List[str]] = None,
                        account: Optional[Dict[str, Any]] = None) -> Optional[bytes]:
    """使用 Graph API 获取原始 MIME 邮件源码。"""
    access_token = get_access_token_graph(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account=account,
    )
    if not access_token:
        return None

    try:
        url = f"https://graph.microsoft.com/v1.0/me/messages/{message_id}/$value"
        headers = {
            "Authorization": f"Bearer {access_token}",
        }
        res = get_with_proxy_fallback(
            url,
            headers=headers,
            timeout=HTTP_REQUEST_TIMEOUT,
            proxy_url=proxy_url,
            fallback_proxy_urls=fallback_proxy_urls,
        )
        if res.status_code != 200:
            return None
        return res.content
    except Exception:
        return None


def get_email_detail_graph_result(client_id: str, refresh_token: str, message_id: str, proxy_url: str = None,
                                  fallback_proxy_urls: Optional[List[str]] = None,
                                  account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """使用 Graph API 获取邮件详情（包含结构化错误）"""
    token_result = (
        get_access_token_graph_result(client_id, refresh_token, proxy_url, fallback_proxy_urls)
        if account is None else get_access_token_graph_result(
            client_id, refresh_token, proxy_url, fallback_proxy_urls, account=account,
        )
    )
    if not token_result.get('success'):
        return {'success': False, 'error': token_result.get('error')}

    access_token = token_result.get('access_token')
    try:
        url = f"https://graph.microsoft.com/v1.0/me/messages/{message_id}"
        params = {
            "$select": "id,subject,from,toRecipients,ccRecipients,internetMessageHeaders,receivedDateTime,isRead,hasAttachments,body,bodyPreview"
        }
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Prefer": "outlook.body-content-type='html'"
        }

        res = get_with_proxy_fallback(
            url,
            headers=headers,
            params=params,
            timeout=HTTP_REQUEST_TIMEOUT,
            proxy_url=proxy_url,
            fallback_proxy_urls=fallback_proxy_urls,
        )

        if res.status_code != 200:
            details = get_response_details(res)
            return {
                'success': False,
                'error': build_error_payload(
                    'EMAIL_DETAIL_FETCH_FAILED',
                    '获取邮件详情失败',
                    'GraphAPIError',
                    res.status_code,
                    details,
                ),
            }

        return {'success': True, 'detail': res.json()}
    except Exception as exc:
        return {
            'success': False,
            'error': build_mail_fetch_error(
                exc,
                proxy_url,
                '获取邮件详情',
                legacy_code='EMAIL_DETAIL_FETCH_FAILED',
                legacy_message='获取邮件详情失败',
                legacy_status=500,
            ),
        }


def get_email_detail_graph(client_id: str, refresh_token: str, message_id: str, proxy_url: str = None,
                           fallback_proxy_urls: Optional[List[str]] = None,
                           account: Optional[Dict[str, Any]] = None) -> Optional[Dict]:
    """使用 Graph API 获取邮件详情"""
    if account is None:
        result = get_email_detail_graph_result(
            client_id, refresh_token, message_id, proxy_url, fallback_proxy_urls,
        )
    else:
        result = get_email_detail_graph_result(
            client_id, refresh_token, message_id, proxy_url, fallback_proxy_urls, account=account,
        )
    if result.get('success'):
        return result.get('detail')
    return None


def mark_emails_read_graph_result(client_id: str, refresh_token: str, message_ids: List[str],
                                  proxy_url: str = None,
                                  fallback_proxy_urls: Optional[List[str]] = None,
                                  account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """使用 Graph API 批量标记邮件为已读"""
    normalized_ids = [str(message_id or '').strip() for message_id in (message_ids or []) if str(message_id or '').strip()]
    if not normalized_ids:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': 0,
            'updated_ids': [],
            'errors': ['message_ids 不能为空'],
        }

    token_kwargs = {'required_scope': 'https://graph.microsoft.com/Mail.ReadWrite'}
    if account is not None:
        token_kwargs['account'] = account
    token_result = get_access_token_graph_result(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, **token_kwargs,
    )
    if not token_result.get('success'):
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(normalized_ids),
            'updated_ids': [],
            'errors': [token_result.get('error')],
        }

    access_token = token_result.get('access_token')
    headers = {
        'Authorization': f'Bearer {access_token}',
        'Content-Type': 'application/json',
    }

    batch_size = 20
    updated_ids: List[str] = []
    errors: List[Any] = []

    for index in range(0, len(normalized_ids), batch_size):
        batch = normalized_ids[index:index + batch_size]
        batch_requests = []
        for batch_index, message_id in enumerate(batch):
            batch_requests.append({
                'id': str(batch_index),
                'method': 'PATCH',
                'url': f'/me/messages/{message_id}',
                'headers': {
                    'Content-Type': 'application/json',
                },
                'body': {
                    'isRead': True,
                },
            })

        try:
            response = request_with_proxy_failover(
                'post',
                'https://graph.microsoft.com/v1.0/$batch',
                headers=headers,
                json={'requests': batch_requests},
                timeout=HTTP_REQUEST_TIMEOUT,
                proxy_url=proxy_url,
                fallback_proxy_urls=fallback_proxy_urls,
            )
        except Exception as exc:
            errors.extend({
                'id': message_id,
                'error': build_error_payload(
                    'EMAIL_MARK_READ_FAILED',
                    '标记邮件已读失败',
                    type(exc).__name__,
                    500,
                    str(exc)
                )
            } for message_id in batch)
            continue

        if response.status_code != 200:
            error_payload = build_error_payload(
                'EMAIL_MARK_READ_FAILED',
                '标记邮件已读失败',
                'GraphAPIError',
                response.status_code,
                get_response_details(response)
            )
            errors.extend({'id': message_id, 'error': error_payload} for message_id in batch)
            continue

        response_items = response.json().get('responses', [])
        response_map = {str(item.get('id')): item for item in response_items}

        for batch_index, message_id in enumerate(batch):
            item = response_map.get(str(batch_index))
            status_code = int(item.get('status', 0) or 0) if item else 0
            if status_code in {200, 202, 204}:
                updated_ids.append(message_id)
                continue

            error_body = item.get('body') if item else ''
            errors.append({
                'id': message_id,
                'error': build_error_payload(
                    'EMAIL_MARK_READ_FAILED',
                    '标记邮件已读失败',
                    'GraphAPIError',
                    status_code or 500,
                    error_body or '批处理返回空响应'
                )
            })

    success_count = len(updated_ids)
    failed_count = len(normalized_ids) - success_count
    return {
        'success': failed_count == 0,
        'success_count': success_count,
        'failed_count': failed_count,
        'updated_ids': updated_ids,
        'errors': errors,
    }


def get_email_attachments_graph(client_id: str, refresh_token: str, message_id: str, proxy_url: str = None,
                                fallback_proxy_urls: Optional[List[str]] = None,
                                account: Optional[Dict[str, Any]] = None) -> Optional[List[Dict[str, Any]]]:
    """使用 Graph API 获取邮件附件列表"""
    access_token = get_access_token_graph(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account=account,
    )
    if not access_token:
        return None

    try:
        url = f"https://graph.microsoft.com/v1.0/me/messages/{message_id}/attachments"
        headers = {
            "Authorization": f"Bearer {access_token}",
        }
        params = {
            "$select": "id,name,contentType,size,isInline"
        }

        res = get_with_proxy_fallback(
            url,
            headers=headers,
            params=params,
            timeout=HTTP_REQUEST_TIMEOUT,
            proxy_url=proxy_url,
            fallback_proxy_urls=fallback_proxy_urls,
        )

        if res.status_code != 200:
            return None

        attachments = []
        for index, item in enumerate(res.json().get("value", []), start=1):
            attachments.append({
                "id": item.get("id", ""),
                "name": sanitize_attachment_filename(item.get("name", ""), f"attachment-{index}"),
                "content_type": item.get("contentType", "application/octet-stream") or "application/octet-stream",
                "size": int(item.get("size", 0) or 0),
                "is_inline": bool(item.get("isInline", False)),
                "content_id": str(item.get("contentId", "") or "").strip("<>"),
            })

        return attachments
    except Exception:
        return None


def download_email_attachment_graph_result(client_id: str, refresh_token: str, message_id: str, attachment_id: str,
                                           proxy_url: str = None,
                                           fallback_proxy_urls: Optional[List[str]] = None,
                                           account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """使用 Graph API 下载邮件附件"""
    if account is None:
        token_result = get_access_token_graph_result(client_id, refresh_token, proxy_url, fallback_proxy_urls)
    else:
        token_result = get_access_token_graph_result(
            client_id, refresh_token, proxy_url, fallback_proxy_urls, account=account,
        )
    if not token_result.get("success"):
        return {"success": False, "error": token_result.get("error")}

    access_token = token_result.get("access_token")
    headers = {
        "Authorization": f"Bearer {access_token}",
    }

    try:
        metadata_url = f"https://graph.microsoft.com/v1.0/me/messages/{message_id}/attachments/{attachment_id}"
        metadata_res = get_with_proxy_fallback(
            metadata_url,
            headers=headers,
            timeout=HTTP_REQUEST_TIMEOUT,
            proxy_url=proxy_url,
            fallback_proxy_urls=fallback_proxy_urls,
        )
        if metadata_res.status_code != 200:
            return {
                "success": False,
                "error": build_error_payload(
                    "ATTACHMENT_FETCH_FAILED",
                    "获取附件失败",
                    "GraphAPIError",
                    metadata_res.status_code,
                    get_response_details(metadata_res)
                )
            }

        metadata = metadata_res.json()
        raw_content = metadata.get("contentBytes")
        if raw_content:
            try:
                content = base64.b64decode(raw_content)
            except Exception as exc:
                return {
                    "success": False,
                    "error": build_error_payload(
                        "ATTACHMENT_DECODE_FAILED",
                        "解析附件内容失败",
                        type(exc).__name__,
                        500,
                        str(exc)
                    )
                }
        else:
            content_url = f"{metadata_url}/$value"
            content_res = get_with_proxy_fallback(
                content_url,
                headers=headers,
                timeout=HTTP_REQUEST_TIMEOUT,
                proxy_url=proxy_url,
                fallback_proxy_urls=fallback_proxy_urls,
            )
            if content_res.status_code != 200:
                return {
                    "success": False,
                    "error": build_error_payload(
                        "ATTACHMENT_FETCH_FAILED",
                        "获取附件失败",
                        "GraphAPIError",
                        content_res.status_code,
                        get_response_details(content_res)
                    )
                }
            content = content_res.content

        return {
            "success": True,
            "filename": sanitize_attachment_filename(metadata.get("name", ""), "attachment"),
            "content_type": metadata.get("contentType", "application/octet-stream") or "application/octet-stream",
            "content": content,
        }
    except Exception as exc:
        return {
            "success": False,
            "error": build_error_payload(
                "ATTACHMENT_FETCH_FAILED",
                "获取附件失败",
                type(exc).__name__,
                500,
                str(exc)
            )
        }


# ==================== IMAP 方式 ====================

IMAP_TOKEN_SCOPE = "https://outlook.office.com/IMAP.AccessAsUser.All offline_access"


def request_imap_token_response(client_id: str, refresh_token: str, proxy_url: str = None,
                                fallback_proxy_urls: Optional[List[str]] = None):
    return post_with_proxy_fallback(
        TOKEN_URL_IMAP,
        data={
            "client_id": client_id,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "scope": IMAP_TOKEN_SCOPE
        },
        timeout=HTTP_REQUEST_TIMEOUT,
        proxy_url=proxy_url,
        fallback_proxy_urls=fallback_proxy_urls,
    )


def _get_access_token_imap_result_core(client_id: str, refresh_token: str, proxy_url: str = None,
                                       fallback_proxy_urls: Optional[List[str]] = None) -> Dict[str, Any]:
    """获取 IMAP access_token（包含错误详情）"""
    try:
        res = request_imap_token_response(client_id, refresh_token, proxy_url, fallback_proxy_urls)

        if res.status_code != 200:
            details = get_response_details(res)
            return {
                "success": False,
                "error": build_error_payload(
                    "IMAP_TOKEN_FAILED",
                    "获取访问令牌失败",
                    "IMAPError",
                    res.status_code,
                    details
                )
            }

        payload = res.json()
        access_token = payload.get("access_token")
        if not access_token:
            return {
                "success": False,
                "error": build_error_payload(
                    "IMAP_TOKEN_MISSING",
                    "获取访问令牌失败",
                    "IMAPError",
                    res.status_code,
                    payload
                )
            }

        try:
            refresh_token_expires_in = int(payload.get('refresh_token_expires_in') or 0)
        except (TypeError, ValueError):
            refresh_token_expires_in = 0
        return {
            "success": True,
            "access_token": access_token,
            "refresh_token": str(payload.get('refresh_token') or '').strip(),
            "refresh_token_expires_in": max(0, refresh_token_expires_in),
        }
    except Exception as exc:
        return {
            "success": False,
            "error": build_mail_fetch_error(
                exc,
                proxy_url,
                '获取 IMAP 访问令牌',
                legacy_code='IMAP_TOKEN_EXCEPTION',
                legacy_message='获取访问令牌失败',
                legacy_status=500,
            )
        }


def get_access_token_imap_result(client_id: str, refresh_token: str, proxy_url: str = None,
                                 fallback_proxy_urls: Optional[List[str]] = None,
                                 account: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if account is None:
        return _get_access_token_imap_result_core(
            client_id, refresh_token, proxy_url, fallback_proxy_urls,
        )
    return _get_access_token_for_account(
        _get_access_token_imap_result_core,
        client_id,
        refresh_token,
        proxy_url or '',
        fallback_proxy_urls,
        account,
    )




def get_access_token_imap(client_id: str, refresh_token: str, proxy_url: str = None,
                          fallback_proxy_urls: Optional[List[str]] = None,
                          account: Optional[Dict[str, Any]] = None) -> Optional[str]:
    """获取 IMAP access_token"""
    if account is None:
        result = get_access_token_imap_result(client_id, refresh_token, proxy_url, fallback_proxy_urls)
    else:
        result = get_access_token_imap_result(
            client_id, refresh_token, proxy_url, fallback_proxy_urls, account=account,
        )
    if result.get("success"):
        return result.get("access_token")
    return None


def get_emails_imap(account: str, client_id: str, refresh_token: str, folder: str = 'inbox', skip: int = 0,
                    top: int = 20, proxy_url: str = None,
                    fallback_proxy_urls: Optional[List[str]] = None) -> Dict[str, Any]:
    """使用 IMAP 获取邮件列表（支持分页和文件夹选择）- 默认使用新版服务器"""
    return get_emails_imap_with_server(
        account,
        client_id,
        refresh_token,
        folder,
        skip,
        top,
        IMAP_SERVER_NEW,
        proxy_url,
        fallback_proxy_urls,
    )


def get_emails_imap_with_server(account: str, client_id: str, refresh_token: str, folder: str = 'inbox',
                                skip: int = 0, top: int = 20, server: str = IMAP_SERVER_NEW,
                                proxy_url: str = None,
                                fallback_proxy_urls: Optional[List[str]] = None,
                                account_record: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """使用 IMAP 获取邮件列表（支持分页、文件夹选择和服务器选择）"""
    require_stable_ids = email_share_stable_ids_context.get()
    timing = new_imap_timing_context(account, server, folder, 'list')
    connection = None
    try:
        with imap_timed_stage(timing, 'token'):
            token_result = _get_access_token_imap_result_for_optional_account(
                client_id, refresh_token, proxy_url, fallback_proxy_urls, account_record,
            )
        if not token_result.get("success"):
            return {"success": False, "error": token_result.get("error")}
        access_token = token_result.get("access_token")

        with imap_timed_stage(timing, 'connect'):
            with proxy_socket_context(proxy_url):
                connection = imaplib.IMAP4_SSL(server, IMAP_PORT, timeout=IMAP_TIMEOUT)
        auth_string = f"user={account}\1auth=Bearer {access_token}\1\1".encode('utf-8')
        with imap_timed_stage(timing, 'login'):
            connection.authenticate('XOAUTH2', lambda x: auth_string)

        with imap_timed_stage(timing, 'select'):
            selected_folder, folder_diagnostics = resolve_imap_folder(connection, 'outlook', folder, readonly=True)
        if not selected_folder:
            return {
                "success": False,
                "error": build_error_payload(
                    "EMAIL_FETCH_FAILED",
                    f"无法访问文件夹，请检查账号配置",
                    "IMAPSelectError",
                    500,
                    folder_diagnostics
                )
            }

        with imap_timed_stage(timing, 'search'):
            if require_stable_ids:
                message_ids, search_attempts = search_imap_message_uids_by_arrival(connection)
                if message_ids is None:
                    return {
                        "success": False,
                        "error": build_error_payload(
                            "EMAIL_FETCH_FAILED",
                            "无法验证分享链接可访问邮件范围",
                            "IMAPStableIdError",
                            502,
                            {'attempts': search_attempts[:10]}
                        )
                    }
                search_mode = 'uid'
            else:
                status, messages = connection.search(None, 'ALL')
                if status != 'OK':
                    return {
                        "success": False,
                        "error": build_error_payload(
                            "EMAIL_FETCH_FAILED",
                            "获取邮件失败，请检查账号配置",
                            "IMAPSearchError",
                            500,
                            f"search status={status}"
                        )
                    }
                message_ids = messages[0].split() if messages and messages[0] else []
                search_mode = 'sequence'

        if not message_ids:
            return {"success": True, "emails": []}

        # 计算分页范围
        total = len(message_ids)
        if require_stable_ids:
            start_idx = min(total, skip)
            end_idx = min(total, skip + top)
            paged_ids = message_ids[start_idx:end_idx]
        else:
            start_idx = max(0, total - skip - top)
            end_idx = total - skip
            paged_ids = message_ids[start_idx:end_idx][::-1]  # 倒序，最新的在前

        if start_idx >= end_idx:
            return {"success": True, "emails": []}

        emails = fetch_imap_list_items(connection, paged_ids, search_mode, timing)
        response = {"success": True, "emails": emails}
        if require_stable_ids:
            response['has_more'] = end_idx < total
        return response
    except ImapMessageIdentityError as exc:
        return imap_identity_error_result(exc)
    except Exception as exc:
        return {
            "success": False,
            "error": build_mail_fetch_error(
                exc,
                proxy_url,
                '获取邮件',
                legacy_code='EMAIL_FETCH_FAILED',
                legacy_message='获取邮件失败，请检查账号配置',
                legacy_status=500,
            )
        }
    finally:
        if connection:
            try:
                with imap_timed_stage(timing, 'logout'):
                    connection.logout()
            except Exception:
                pass
        log_imap_stage(timing, 'total', timing['started_at'], timing.get('error_type', '-'))


def get_raw_email_imap(account: str, client_id: str, refresh_token: str, message_id: str,
                       folder: str = 'inbox', proxy_url: str = None,
                       fallback_proxy_urls: Optional[List[str]] = None,
                       account_record: Optional[Dict[str, Any]] = None) -> Optional[bytes]:
    """使用 Outlook IMAP 获取原始 MIME 邮件源码。"""
    access_token = _get_access_token_imap_for_optional_account(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account_record,
    )
    if not access_token:
        return None

    connection = None
    try:
        with proxy_socket_context(proxy_url):
            connection = imaplib.IMAP4_SSL(IMAP_SERVER_NEW, IMAP_PORT, timeout=IMAP_TIMEOUT)
        auth_string = f"user={account}\1auth=Bearer {access_token}\1\1".encode('utf-8')
        connection.authenticate('XOAUTH2', lambda x: auth_string)

        selected_folder, _ = resolve_imap_folder(connection, 'outlook', folder, readonly=True)
        if not selected_folder:
            return None

        status, msg_data, _mode, _attempts = fetch_imap_message(connection, message_id, '(RFC822)')
        if status != 'OK' or not msg_data or not msg_data[0]:
            return None
        return msg_data[0][1]
    except Exception:
        return None
    finally:
        if connection:
            try:
                connection.logout()
            except Exception:
                pass


EMAIL_DETAIL_IMAP_MAX_ATTEMPTS = 2
EMAIL_DETAIL_IMAP_RETRY_DELAY_SECONDS = 0.4


def is_retryable_email_detail_error(error_payload: Any) -> bool:
    """仅对代理/网络/超时等传输类错误允许详情重试。"""
    if not isinstance(error_payload, dict):
        return False
    if error_payload.get('retryable') is True:
        return True
    if str(error_payload.get('category') or '').strip().lower() in {'proxy', 'network'}:
        return True

    reason_code = str(error_payload.get('reason_code') or '').strip()
    if reason_code in {
        'MAIL_PROXY_FAILED',
        'MAIL_NETWORK_TIMEOUT',
        'MAIL_TLS_FAILED',
        'MAIL_NETWORK_FAILED',
    }:
        return True

    code = str(error_payload.get('code') or '').strip()
    if code in {'IMAP_CONNECT_FAILED', 'EMAIL_DETAIL_CONNECT_FAILED'}:
        return True

    error_type = str(error_payload.get('type') or '').strip()
    return error_type in {
        'ProxyError',
        'ConnectionError',
        'ConnectTimeout',
        'ReadTimeout',
        'Timeout',
        'TimeoutError',
        'SSLError',
        'OSError',
        'socket.timeout',
        'gaierror',
    }


def annotate_email_detail_retry(error_payload: Any, attempts: int, retried: bool) -> Any:
    if not isinstance(error_payload, dict):
        return error_payload
    annotated = dict(error_payload)
    annotated['attempts'] = attempts
    annotated['retried'] = bool(retried)
    return annotated


def _get_email_detail_imap_result_once(account: str, client_id: str, refresh_token: str, message_id: str,
                                       folder: str = 'inbox', proxy_url: str = None,
                                       fallback_proxy_urls: Optional[List[str]] = None,
                                       preferred_id_mode: str = 'uid',
                                       strict_id_mode: bool = False,
                                       account_record: Optional[Dict[str, Any]] = None,
                                       server: str = IMAP_SERVER_NEW) -> Dict[str, Any]:
    """单次 IMAP 详情获取（不含重试）。"""
    imap_server = server if server in {IMAP_SERVER_NEW, IMAP_SERVER_OLD} else IMAP_SERVER_NEW
    token_result = _get_access_token_imap_result_for_optional_account(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account_record,
    )
    if not token_result.get('success'):
        return {'success': False, 'error': token_result.get('error')}

    access_token = token_result.get('access_token')
    connection = None
    try:
        with proxy_socket_context(proxy_url):
            connection = imaplib.IMAP4_SSL(imap_server, IMAP_PORT, timeout=IMAP_TIMEOUT)
        auth_string = f"user={account}\1auth=Bearer {access_token}\1\1".encode('utf-8')
        try:
            connection.authenticate('XOAUTH2', lambda x: auth_string)
        except imaplib.IMAP4.error as exc:
            return {
                'success': False,
                'error': build_error_payload(
                    'IMAP_AUTH_FAILED',
                    sanitize_error_details(str(exc)) or 'IMAP 认证失败',
                    'IMAPAuthError',
                    401,
                    '',
                ),
            }

        selected_folder, folder_diagnostics = resolve_imap_folder(
            connection, 'outlook', folder, readonly=True
        )
        if not selected_folder:
            return {
                'success': False,
                'error': build_error_payload(
                    'IMAP_FOLDER_NOT_FOUND',
                    'IMAP 文件夹不存在或无权访问',
                    'IMAPSelectError',
                    400,
                    folder_diagnostics,
                ),
            }

        preferred_mode = str(preferred_id_mode or 'uid').strip().lower()
        if preferred_mode not in {'uid', 'sequence'}:
            preferred_mode = 'uid'
        status, msg_data, _fetch_mode, _fetch_attempts = fetch_imap_message(
            connection,
            message_id,
            '(RFC822)',
            preferred_mode=preferred_mode,
            allow_id_mode_fallback=not strict_id_mode,
        )
        if status != 'OK' or not msg_data:
            return {
                'success': False,
                'error': build_error_payload(
                    'EMAIL_DETAIL_FETCH_FAILED',
                    '获取邮件详情失败',
                    'IMAPFetchError',
                    502,
                    {
                        'status': status,
                        'folder': selected_folder,
                        'message_id': str(message_id),
                        'preferred_id_mode': preferred_mode,
                        'fetch_attempts': (_fetch_attempts or [])[:10],
                    },
                ),
            }

        raw_email, fetch_response_text = parse_imap_fetch_response(msg_data)
        if not raw_email:
            return {
                'success': False,
                'error': build_error_payload(
                    'EMAIL_DETAIL_FETCH_FAILED',
                    '获取邮件详情失败',
                    'IMAPFetchError',
                    502,
                    {
                        'folder': selected_folder,
                        'message_id': str(message_id),
                        'preferred_id_mode': preferred_mode,
                        'fetch_attempts': (_fetch_attempts or [])[:10],
                    },
                ),
            }
        msg = email.message_from_bytes(raw_email)
        return {
            'success': True,
            'email': build_email_detail_from_message(
                msg,
                str(message_id),
                extract_imap_internaldate(fetch_response_text)
            ),
        }
    except ImapMessageIdentityError as exc:
        return imap_identity_error_result(exc)
    except Exception as exc:
        return {
            'success': False,
            'error': build_mail_fetch_error(
                exc,
                proxy_url,
                '获取邮件详情',
                legacy_code='EMAIL_DETAIL_FETCH_FAILED',
                legacy_message='获取邮件详情失败',
                legacy_status=500,
            ),
        }
    finally:
        if connection:
            try:
                connection.logout()
            except Exception:
                pass


def get_email_detail_imap_result(account: str, client_id: str, refresh_token: str, message_id: str,
                                 folder: str = 'inbox', proxy_url: str = None,
                                 fallback_proxy_urls: Optional[List[str]] = None,
                                 preferred_id_mode: str = 'uid',
                                 strict_id_mode: bool = False,
                                 account_record: Optional[Dict[str, Any]] = None,
                                 server: str = IMAP_SERVER_NEW) -> Dict[str, Any]:
    """使用 IMAP 获取邮件详情（包含结构化错误；传输类失败会有限重试一次）。

    server 仅接受 Outlook 的 IMAP 主机常量；列表阶段若回退到旧服务器，详情应沿用同一服务器。
    """
    max_attempts = max(1, int(EMAIL_DETAIL_IMAP_MAX_ATTEMPTS or 1))
    last_result: Dict[str, Any] = {'success': False, 'error': '获取邮件详情失败'}
    attempt = 0

    for attempt in range(1, max_attempts + 1):
        result = _get_email_detail_imap_result_once(
            account,
            client_id,
            refresh_token,
            message_id,
            folder,
            proxy_url,
            fallback_proxy_urls,
            preferred_id_mode,
            strict_id_mode,
            account_record,
            server=server,
        )
        if result.get('success'):
            if attempt > 1:
                result = dict(result)
                result['retried'] = True
                result['attempts'] = attempt
            return result

        last_result = result
        error_payload = result.get('error')
        if attempt >= max_attempts or not is_retryable_email_detail_error(error_payload):
            break
        time.sleep(EMAIL_DETAIL_IMAP_RETRY_DELAY_SECONDS)

    if isinstance(last_result, dict) and last_result.get('error') is not None:
        annotated = dict(last_result)
        # attempt 记录实际执行次数；不可重试失败为 1，重试后仍失败为 max_attempts
        annotated['error'] = annotate_email_detail_retry(
            last_result.get('error'),
            max(1, attempt),
            bool(attempt > 1),
        )
        return annotated
    return last_result


def get_email_detail_imap(account: str, client_id: str, refresh_token: str, message_id: str,
                          folder: str = 'inbox', proxy_url: str = None,
                          fallback_proxy_urls: Optional[List[str]] = None,
                          preferred_id_mode: str = 'uid') -> Optional[Dict]:
    """使用 IMAP 获取邮件详情"""
    result = get_email_detail_imap_result(
        account,
        client_id,
        refresh_token,
        message_id,
        folder,
        proxy_url,
        fallback_proxy_urls,
        preferred_id_mode,
    )
    if result.get('success'):
        return result.get('email')
    return None


# ==================== 登录验证 ====================

def extract_imap_internaldate(fetch_metadata: Any) -> str:
    if isinstance(fetch_metadata, (bytes, bytearray)):
        metadata_text = fetch_metadata.decode('utf-8', errors='ignore')
    else:
        metadata_text = str(fetch_metadata or '')

    match = re.search(r'INTERNALDATE "([^"]+)"', metadata_text)
    if not match:
        return ''
    return match.group(1).strip()


def strip_html_content(html_text: str) -> str:
    if not html_text:
        return ''
    text = re.sub(r'(?is)<script.*?>.*?</script>', ' ', html_text)
    text = re.sub(r'(?is)<style.*?>.*?</style>', ' ', text)
    text = re.sub(r'(?s)<[^>]+>', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def extract_text_and_html(msg) -> tuple[str, str]:
    text_part = ''
    html_part = ''

    def decode_part(part) -> str:
        try:
            payload = part.get_payload(decode=True)
            charset = part.get_content_charset() or 'utf-8'
            if isinstance(payload, (bytes, bytearray)):
                return payload.decode(charset, errors='replace')
            return str(payload) if payload is not None else ''
        except Exception:
            try:
                return str(part.get_payload())
            except Exception:
                return ''

    if msg.is_multipart():
        for part in msg.walk():
            disposition = str(part.get('Content-Disposition', '') or '').lower()
            if 'attachment' in disposition:
                continue
            content_type = (part.get_content_type() or '').lower()
            if content_type == 'text/plain' and not text_part:
                text_part = decode_part(part)
            elif content_type == 'text/html' and not html_part:
                html_part = decode_part(part)
            if text_part and html_part:
                break
    else:
        content_type = (msg.get_content_type() or '').lower()
        if content_type == 'text/html':
            html_part = decode_part(msg)
        else:
            text_part = decode_part(msg)

    return text_part or '', html_part or ''


def sanitize_attachment_filename(filename: str, fallback: str = 'attachment') -> str:
    decoded = decode_header_value(filename or '').strip()
    if not decoded:
        return fallback

    cleaned = re.sub(r'[\r\n]+', ' ', decoded).strip()
    cleaned = cleaned.replace('/', '_').replace('\\', '_')
    return cleaned or fallback


def extract_message_attachments(msg, include_content: bool = False) -> List[Dict[str, Any]]:
    attachments: List[Dict[str, Any]] = []
    attachment_number = 0

    if not msg.is_multipart():
        return attachments

    for part in msg.walk():
        if part.is_multipart():
            continue

        disposition = str(part.get('Content-Disposition', '') or '').lower()
        filename = part.get_filename()
        has_filename = bool(filename)
        is_attachment = 'attachment' in disposition
        is_inline = 'inline' in disposition

        if not (is_attachment or is_inline or has_filename):
            continue

        attachment_number += 1
        payload = part.get_payload(decode=True) or b''
        item = {
            'id': f'attachment-{attachment_number}',
            'name': sanitize_attachment_filename(filename or '', f'attachment-{attachment_number}'),
            'content_type': (part.get_content_type() or 'application/octet-stream').lower(),
            'size': len(payload),
            'is_inline': bool(is_inline and not is_attachment),
            'content_id': str(part.get('Content-ID', '') or '').strip('<>'),
        }
        if include_content:
            item['content'] = payload
        attachments.append(item)

    return attachments


def get_message_attachment_by_id(msg, attachment_id: str) -> Optional[Dict[str, Any]]:
    for attachment in extract_message_attachments(msg, include_content=True):
        if attachment.get('id') == attachment_id:
            return attachment
    return None


def get_raw_email_imap_generic(email_addr: str, imap_password: str, imap_host: str,
                               imap_port: int, message_id: str, folder: str = 'inbox',
                               provider: str = 'custom', proxy_url: str = '',
                               preferred_id_mode: str = 'uid') -> Optional[bytes]:
    """使用通用 IMAP 获取原始 MIME 邮件源码。"""
    if not message_id:
        return None

    connection = None
    try:
        connection = create_imap_connection(imap_host, imap_port, proxy_url)
        connection.login(email_addr, imap_password)
        selected_folder, _folder_diagnostics = resolve_imap_folder(connection, provider, folder, readonly=True)
        if not selected_folder:
            return None

        status, msg_data, _fetch_mode, _fetch_attempts = fetch_imap_message(
            connection,
            str(message_id),
            '(RFC822)',
            preferred_mode=preferred_id_mode
        )
        if status != 'OK' or not msg_data or not msg_data[0]:
            return None
        return msg_data[0][1]
    except Exception:
        return None
    finally:
        if connection:
            try:
                connection.logout()
            except Exception:
                pass


def build_email_detail_from_message(msg, message_id: str, date_value: str = '') -> Dict[str, Any]:
    body_text, body_html = extract_text_and_html(msg)
    return {
        'id': str(message_id),
        'subject': decode_header_value(msg.get('Subject', '无主题')),
        'from': decode_header_value(msg.get('From', '未知发件人')),
        'recipient_headers': message_recipient_headers(msg),
        'to': decode_header_value(msg.get('To', '')),
        'cc': decode_header_value(msg.get('Cc', '')),
        'date': date_value or msg.get('Date', ''),
        'body': body_html or body_text,
        'body_type': 'html' if body_html else 'text',
        'attachments': extract_message_attachments(msg),
    }


def has_message_attachments(msg) -> bool:
    return len(extract_message_attachments(msg)) > 0


def create_imap_connection(imap_host: str, imap_port: int = 993, proxy_url: str = ''):
    host = (imap_host or '').strip()
    port = int(imap_port or 993)
    if not host:
        raise ValueError('IMAP host 不能为空')
    try:
        with proxy_socket_context(proxy_url):
            return imaplib.IMAP4_SSL(host, port, timeout=IMAP_TIMEOUT)
    except TypeError:
        old_timeout = socket.getdefaulttimeout()
        socket.setdefaulttimeout(IMAP_TIMEOUT)
        try:
            with proxy_socket_context(proxy_url):
                return imaplib.IMAP4_SSL(host, port)
        finally:
            socket.setdefaulttimeout(old_timeout)


def quote_imap_id_value(value: str) -> str:
    return str(value or '').replace('\\', '\\\\').replace('"', r'\"')


def build_imap_id_payload() -> Optional[str]:
    parts = []
    for key, value in IMAP_IDENTITY_FIELDS.items():
        if not value:
            continue
        parts.append(f'"{quote_imap_id_value(key)}"')
        parts.append(f'"{quote_imap_id_value(value)}"')
    if not parts:
        return None
    return f'({" ".join(parts)})'


def send_imap_id(mail, provider: str, imap_host: str) -> Dict[str, Any]:
    payload = build_imap_id_payload()
    if not payload:
        return {'attempted': False, 'reason': 'empty_payload'}
    if not hasattr(mail, 'xatom'):
        return {'attempted': False, 'reason': 'xatom_not_supported'}

    try:
        status, response = mail.xatom('ID', payload)
        return {
            'attempted': True,
            'status': str(status),
            'response': sanitize_error_details(str(response or ''))[:300],
            'fields': [key for key, value in IMAP_IDENTITY_FIELDS.items() if value],
            'provider': provider,
            'imap_host': imap_host,
        }
    except Exception as exc:
        return {
            'attempted': True,
            'status': type(exc).__name__,
            'response': sanitize_error_details(str(exc))[:300],
            'fields': [key for key, value in IMAP_IDENTITY_FIELDS.items() if value],
            'provider': provider,
            'imap_host': imap_host,
        }


def build_imap_select_variants(folder_name: str) -> List[str]:
    raw_name = str(folder_name or '').strip()
    if not raw_name:
        return []

    unquoted_name = raw_name[1:-1] if raw_name.startswith('"') and raw_name.endswith('"') and len(raw_name) >= 2 else raw_name
    variants = []
    for candidate in (raw_name, unquoted_name, f'"{unquoted_name}"'):
        if candidate and candidate not in variants:
            variants.append(candidate)
    return variants


def try_select_imap_folder(mail, folder_name: str, readonly: bool = True) -> tuple[Optional[str], List[Dict[str, Any]]]:
    if not folder_name:
        return None, []

    attempts = []
    readonly_modes = [readonly]
    if readonly:
        readonly_modes.append(False)

    for use_readonly in readonly_modes:
        for candidate in build_imap_select_variants(folder_name):
            try:
                status, response = mail.select(candidate, readonly=use_readonly)
                attempts.append({
                    'folder': candidate,
                    'readonly': use_readonly,
                    'status': str(status),
                    'response': sanitize_error_details(str(response or ''))[:200],
                })
                if status == 'OK':
                    return candidate, attempts
            except imaplib.IMAP4.readonly:
                attempts.append({
                    'folder': candidate,
                    'readonly': use_readonly,
                    'status': 'READONLY',
                    'response': 'mailbox selected as read-only',
                })
                return candidate, attempts
            except Exception as exc:
                attempts.append({
                    'folder': candidate,
                    'readonly': use_readonly,
                    'status': type(exc).__name__,
                    'response': sanitize_error_details(str(exc))[:200],
                })
    return None, attempts


def extract_imap_exists_count(select_response: Any) -> int:
    if isinstance(select_response, (list, tuple)):
        for item in select_response:
            if isinstance(item, (bytes, bytearray)):
                text = item.decode('utf-8', errors='ignore').strip()
            else:
                text = str(item or '').strip()
            if text.isdigit():
                try:
                    return int(text)
                except ValueError:
                    continue
    text = str(select_response or '')
    match = re.search(r"\b(\d+)\b", text)
    if match:
        try:
            return int(match.group(1))
        except ValueError:
            return 0
    return 0


def resolve_imap_folder(mail, provider: str, folder: str, readonly: bool = True) -> tuple[Optional[str], Dict[str, Any]]:
    candidates = []
    for folder_name in get_imap_folder_candidates(provider, folder):
        if folder_name and folder_name not in candidates:
            candidates.append(folder_name)

    select_attempts = []
    for folder_name in candidates:
        selected, attempts = try_select_imap_folder(mail, folder_name, readonly=readonly)
        select_attempts.extend(attempts)
        if selected:
            diagnostics = {'tried_folders': candidates}
            if attempts and any(not item.get('readonly', True) for item in attempts):
                diagnostics['fallback_mode'] = 'select'
            if select_attempts:
                diagnostics['select_attempts'] = select_attempts[-10:]
            return selected, diagnostics

    available_folders = list_imap_mailboxes(mail)
    ranked_folders = rank_imap_listed_mailboxes(folder, candidates, available_folders)
    for folder_name in ranked_folders:
        selected, attempts = try_select_imap_folder(mail, folder_name, readonly=readonly)
        select_attempts.extend(attempts)
        if selected:
            return selected, {
                'tried_folders': candidates,
                'available_folders': available_folders[:20],
                'matched_folders': ranked_folders[:10],
                'fallback_mode': 'select' if any(not item.get('readonly', True) for item in attempts) else '',
                'select_attempts': select_attempts[-10:],
            }

    diagnostics = {'tried_folders': candidates}
    if available_folders:
        diagnostics['available_folders'] = available_folders[:20]
    if ranked_folders:
        diagnostics['matched_folders'] = ranked_folders[:10]
    if select_attempts:
        diagnostics['select_attempts'] = select_attempts[-10:]
    return None, diagnostics


def normalize_imap_auth_error(provider: str, imap_host: str, raw_message: str) -> str:
    message = sanitize_error_details(str(raw_message or '')).strip() or 'IMAP 认证失败'
    if 'unsafe login' in message.lower():
        if (provider or '').strip().lower() in {'126', '163'}:
            return '网易邮箱拦截了当前 IMAP 登录（Unsafe Login），请在网页端开启 IMAP 并使用客户端授权码；若仍失败，说明当前网络或服务器 IP 被风控'
        return '邮箱服务商拦截了当前 IMAP 登录（Unsafe Login），请检查是否已开启 IMAP 并改用授权码'
    if (provider or '').strip().lower() == 'gmail':
        return 'IMAP 认证失败，请使用 Gmail 应用专用密码并确认已开启 IMAP'
    if ((provider or '').strip().lower() == 'outlook' or (imap_host or '').strip().lower() in {IMAP_SERVER_NEW, IMAP_SERVER_OLD}) and 'basicauthblocked' in message.lower():
        return 'Outlook 已阻止 Basic Auth，请改用 Outlook OAuth 导入'
    return message


def get_imap_access_block_error(provider: str, folder: str, diagnostics: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    attempts = diagnostics.get('select_attempts') or []
    unsafe_attempts = []
    for item in attempts:
        response_text = str(item.get('response') or '')
        status_text = str(item.get('status') or '')
        if 'unsafe login' in response_text.lower() or 'unsafe login' in status_text.lower():
            unsafe_attempts.append(item)

    if not unsafe_attempts:
        return None

    provider_key = (provider or '').strip().lower()
    if provider_key in {'126', '163'}:
        message = '网易邮箱拦截了当前 IMAP 登录（Unsafe Login），请在网页端开启 IMAP 并使用客户端授权码；若仍失败，说明当前网络或服务器 IP 被网易风控'
    else:
        message = '邮箱服务商拦截了当前 IMAP 登录（Unsafe Login），请确认已开启 IMAP、使用授权码，并检查当前网络或代理是否被风控'

    return build_error_payload(
        'IMAP_UNSAFE_LOGIN_BLOCKED',
        message,
        'IMAPSecurityError',
        403,
        {
            'provider': provider,
            'folder': folder,
            **diagnostics,
        }
    )


def search_imap_message_ids(mail) -> tuple[Optional[List[bytes]], str, List[Dict[str, Any]]]:
    attempts: List[Dict[str, Any]] = []

    try:
        status, data = mail.uid('SEARCH', None, 'ALL')
        attempts.append({
            'mode': 'uid',
            'status': str(status),
            'response': sanitize_error_details(str(data or ''))[:200],
        })
        if status == 'OK':
            payload = data[0] if data else b''
            return payload.split() if payload else [], 'uid', attempts
    except Exception as exc:
        attempts.append({
            'mode': 'uid',
            'status': type(exc).__name__,
            'response': sanitize_error_details(str(exc))[:200],
        })

    try:
        status, data = mail.search(None, 'ALL')
        attempts.append({
            'mode': 'sequence',
            'status': str(status),
            'response': sanitize_error_details(str(data or ''))[:200],
        })
        if status == 'OK':
            payload = data[0] if data else b''
            return payload.split() if payload else [], 'sequence', attempts
    except Exception as exc:
        attempts.append({
            'mode': 'sequence',
            'status': type(exc).__name__,
            'response': sanitize_error_details(str(exc))[:200],
        })

    return None, '', attempts


def is_imap_search_protocol_rejection(attempts: List[Dict[str, Any]]) -> bool:
    """判断 SEARCH 失败是否全部为服务器协议级拒绝（NO/BAD）。

    协议级拒绝意味着服务器明确回了错误响应、连接本身仍然可用，
    此时可以安全回退到按 SELECT EXISTS 的序列号枚举；
    超时/连接中断等异常（status 为异常类名）则不行，回退 FETCH 也必挂。
    """
    if not attempts:
        return False
    return all(str(item.get('status') or '') in ('NO', 'BAD') for item in attempts)


def is_imap_search_response_too_large(attempts: List[Dict[str, Any]]) -> bool:
    """判断 SEARCH 失败是否因响应超过 imaplib 单行读取上限（imaplib._MAXLINE = 1MB）。

    SEARCH ALL 把全部邮件 ID 放在一行返回，超大邮箱（约十几万封）会超限抛
    imaplib.IMAP4.error("got more than 1000000 bytes")；且响应残留使连接失步，
    后续命令会读到脏数据，只能重连后改按序列号枚举。
    """
    for item in attempts:
        response = str(item.get('response') or '')
        if 'got more than' in response and 'bytes' in response:
            return True
    return False


def reopen_imap_session_for_sequence_fetch(email_addr: str, imap_password: str, imap_host: str,
                                           imap_port: int, proxy_url: str, provider: str,
                                           folder_name: str) -> tuple[Optional[Any], int]:
    """连接因 SEARCH 响应超限失步后，重连并重新 SELECT 同一文件夹。

    返回 (新连接, 新的 EXISTS 数)；任一步失败返回 (None, 0)，由调用方维持原报错。
    """
    mail = None
    try:
        mail = create_imap_connection(imap_host, imap_port, proxy_url)
        mail.login(email_addr, imap_password)
        send_imap_id(mail, provider, imap_host)
        selected, attempts = try_select_imap_folder(mail, folder_name, readonly=True)
        if not selected:
            return None, 0
        exists = 0
        for attempt in reversed(attempts):
            if str(attempt.get('status') or '') == 'OK':
                exists = extract_imap_exists_count(attempt.get('response'))
                if exists > 0:
                    break
        return mail, exists
    except Exception:
        if mail is not None:
            try:
                mail.logout()
            except Exception:
                pass
        return None, 0


IMAP_SHARE_METADATA_BATCH_SIZE = 500


def search_imap_message_uids_by_arrival(mail) -> tuple[Optional[List[bytes]], List[Dict[str, Any]]]:
    """返回按 INTERNALDATE 倒序排列的 UID，不能用 UID 大小替代分享的时间边界。"""
    attempts: List[Dict[str, Any]] = []

    def record(mode, status, response):
        attempts.append({'mode': mode, 'status': str(status),
                         'response': sanitize_error_details(str(response or ''))[:200]})

    capabilities = getattr(mail, 'capabilities', None)
    known_capabilities = isinstance(capabilities, (tuple, list, set)) and bool(capabilities)
    supports_sort = not known_capabilities or 'SORT' in {
        (item.decode('ascii', errors='ignore') if isinstance(item, bytes) else str(item)).upper()
        for item in capabilities
    }
    if supports_sort:
        try:
            status, data = mail.uid('SORT', '(REVERSE ARRIVAL)', 'UTF-8', 'ALL')
            record('uid-arrival-sort', status, data)
            if status == 'OK':
                payload = data[0] if data else b''
                return (payload.split() if payload else []), attempts
            if status not in {'NO', 'BAD'}:
                return None, attempts
        except Exception as exc:
            record('uid-arrival-sort', type(exc).__name__, str(exc))
            # 仅协议级“不支持”可复用连接；断线、超时和超长响应后不能继续发命令。
            if (
                isinstance(exc, (imaplib.IMAP4.abort, OSError))
                or not isinstance(exc, imaplib.IMAP4.error)
                or not any(marker in str(exc).lower() for marker in (
                    'command error: bad', 'unsupported', 'unknown imap4 uid command',
                ))
            ):
                return None, attempts
    else:
        record('uid-arrival-sort', 'UNSUPPORTED', 'SORT not advertised')

    deadline = time.monotonic() + IMAP_TIMEOUT
    sock = getattr(mail, 'sock', None)
    original_timeout = sock.gettimeout() if sock is not None else None

    def check_budget():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('IMAP share metadata scan exceeded its total time budget')
        if sock is not None:
            sock.settimeout(min(original_timeout, remaining) if original_timeout is not None else remaining)

    mode = 'uid-search-all'
    try:
        check_budget()
        status, data = mail.uid('SEARCH', None, 'ALL')
        record(mode, status, data)
        if status != 'OK':
            return None, attempts
        payload = data[0] if data else b''
        uids = payload.split() if payload else []
        if len(set(uids)) != len(uids) or any(not re.fullmatch(rb'[1-9][0-9]*', uid) for uid in uids):
            raise ValueError('Invalid UID SEARCH response')
        check_budget()
        dates = {}
        mode = 'uid-arrival-metadata'
        for offset in range(0, len(uids), IMAP_SHARE_METADATA_BATCH_SIZE):
            check_budget()
            batch = uids[offset:offset + IMAP_SHARE_METADATA_BATCH_SIZE]
            expected = {uid.decode('ascii') for uid in batch}
            status, data = mail.uid('FETCH', ','.join(uid.decode('ascii') for uid in batch), '(UID INTERNALDATE)')
            record(mode, status, f'{len(batch)} requested UIDs')
            if status != 'OK':
                return None, attempts
            found = {}
            for item in data or []:
                metadata = item[0] if isinstance(item, tuple) else item
                if not isinstance(metadata, bytes):
                    continue
                match = re.search(rb'\bUID\s+([1-9][0-9]*)\b', metadata, re.IGNORECASE)
                uid = match.group(1).decode('ascii') if match else ''
                if uid not in expected:
                    continue
                received_at = parse_email_datetime(extract_imap_internaldate(metadata))
                if received_at is not None:
                    if uid in found and found[uid] != received_at:
                        raise ValueError('Conflicting INTERNALDATE values')
                    found[uid] = received_at
            if found.keys() != expected:
                raise ValueError('Incomplete UID/INTERNALDATE metadata')
            dates.update(found)
        check_budget()
        ordered = sorted(dates, key=lambda uid: (dates[uid], int(uid)), reverse=True)
        return [uid.encode('ascii') for uid in ordered], attempts
    except Exception as exc:
        record(mode, type(exc).__name__, str(exc))
        return None, attempts
    finally:
        if sock is not None:
            try:
                sock.settimeout(original_timeout)
            except OSError:
                pass


def build_sequence_message_ids(total_messages: int) -> List[bytes]:
    if total_messages <= 0:
        return []
    return [str(index).encode('utf-8') for index in range(1, total_messages + 1)]


def has_imap_fetch_payload(data: Any) -> bool:
    if not data:
        return False

    items = data if isinstance(data, (list, tuple)) else [data]
    for item in items:
        if not isinstance(item, tuple) or len(item) < 2:
            continue
        payload = item[1]
        if payload is None:
            continue
        if isinstance(payload, memoryview):
            payload = payload.tobytes()
        if isinstance(payload, (bytes, bytearray)):
            if payload:
                return True
            continue
        if str(payload):
            return True
    return False


def parse_imap_fetch_response(data: Any) -> tuple[bytes | None, str]:
    raw_email = None
    response_fragments: List[str] = []
    items = data if isinstance(data, (list, tuple)) else [data]

    for item in items:
        if item is None:
            continue

        if isinstance(item, tuple):
            tuple_items = list(item)
            if tuple_items:
                head = tuple_items[0]
                if isinstance(head, memoryview):
                    head = head.tobytes()
                if isinstance(head, (bytes, bytearray)):
                    response_fragments.append(head.decode('utf-8', errors='ignore'))
                elif head is not None:
                    response_fragments.append(str(head))

            for payload in tuple_items[1:]:
                if isinstance(payload, memoryview):
                    payload = payload.tobytes()
                if raw_email is None and isinstance(payload, (bytes, bytearray)) and payload:
                    raw_email = bytes(payload)
                    continue
                if isinstance(payload, (bytes, bytearray)):
                    response_fragments.append(payload.decode('utf-8', errors='ignore'))
                elif payload is not None:
                    response_fragments.append(str(payload))
            continue

        if isinstance(item, memoryview):
            item = item.tobytes()
        if isinstance(item, (bytes, bytearray)):
            response_fragments.append(item.decode('utf-8', errors='ignore'))
        else:
            response_fragments.append(str(item))

    return raw_email, ' '.join(fragment for fragment in response_fragments if fragment).strip()


class ImapMessageIdentityError(ValueError):
    def __init__(self, message='邮件标识已失效，请刷新邮件列表后重试', code='IMAP_MESSAGE_ID_EXPIRED'):
        super().__init__(message)
        self.code = code


def imap_identity_error_result(error: ImapMessageIdentityError) -> Dict[str, Any]:
    return {'success': False, 'error': build_error_payload(
        error.code, str(error), 'IMAPMessageIdentityError',
        {'IMAP_MESSAGE_ID_EXPIRED': 409, 'EMAIL_NOT_FOUND': 404}.get(error.code, 502), '',
    )}


def get_imap_uidvalidity(mail) -> str:
    responses = getattr(mail, 'untagged_responses', {})
    values = responses.get('UIDVALIDITY') if isinstance(responses, dict) else None
    value = values[-1] if isinstance(values, (list, tuple)) and values else values
    value = value.decode('ascii', errors='ignore') if isinstance(value, bytes) else str(value or '')
    return str(int(value)) if value.isdigit() and int(value) > 0 else ''


def encode_imap_message_id(uid: str, uidvalidity: str) -> str:
    return f'imap:{uidvalidity}:{uid}' if uidvalidity else uid


def resolve_imap_message_uid(mail, message_id: Any, id_mode: str = 'uid') -> str:
    if str(id_mode or 'uid').strip().lower() != 'uid':
        raise ImapMessageIdentityError()
    value = message_id.decode('ascii', errors='ignore') if isinstance(message_id, bytes) else str(message_id)
    match = re.fullmatch(r'imap:([1-9]\d*):([1-9]\d*)', value)
    if match:
        validity, uid = match.groups()
        if validity != get_imap_uidvalidity(mail):
            raise ImapMessageIdentityError('邮箱标识已变化，请重新同步邮件列表后重试')
        return uid
    if re.fullmatch(r'[1-9]\d*', value):
        # 兼容既有裸 UID；调用方不得将旧 sequence ID 改标为 uid。
        return value
    raise ImapMessageIdentityError()


def imap_response_uids(data: Any) -> set[str]:
    uids = set()
    for item in data or []:
        metadata = item[0] if isinstance(item, tuple) else item
        if isinstance(metadata, bytes):
            uids.update(uid.decode('ascii') for uid in re.findall(rb'\bUID\s+([1-9]\d*)\b', metadata, re.IGNORECASE))
    return uids


def fetch_imap_message(mail, message_id: Any, query: str, preferred_mode: str = 'uid',
                       allow_id_mode_fallback: bool = True) -> tuple[str, Any, str, List[Dict[str, Any]]]:
    """仅按 UID 取信；保留旧参数，但禁止将同一个数字回退为序列号。"""
    uid = resolve_imap_message_uid(mail, message_id, preferred_mode)
    attempts: List[Dict[str, Any]] = []
    try:
        status, data = mail.uid('FETCH', uid, query)
        payload_present = has_imap_fetch_payload(data)
        attempts.append({
            'mode': 'uid', 'status': str(status),
            'response': sanitize_error_details(str(data or ''))[:200],
            'payload_present': payload_present,
        })
        if status == 'OK':
            if not payload_present:
                raise ImapMessageIdentityError('邮件已不存在，请刷新列表后重试', 'EMAIL_NOT_FOUND')
            if imap_response_uids(data) != {uid}:
                raise ImapMessageIdentityError('无法确认返回邮件的 UID，请刷新列表后重试')
            return status, data, 'uid', attempts
    except ImapMessageIdentityError:
        raise
    except Exception as exc:
        attempts.append({'mode': 'uid', 'status': type(exc).__name__,
                         'response': sanitize_error_details(str(exc))[:200]})
    return 'NO', None, '', attempts


def store_imap_message_flags(mail, message_id: Any, action: str = '+FLAGS.SILENT',
                             flags: str = r'(\Seen)',
                             preferred_mode: str = 'uid') -> tuple[bool, str, List[Dict[str, Any]]]:
    attempts: List[Dict[str, Any]] = []
    try:
        uid = resolve_imap_message_uid(mail, message_id, preferred_mode)
        # UID STORE 对不存在的 UID 也可返回 OK；先确认目标存在，避免随后误做 EXPUNGE。
        status, data = mail.uid('FETCH', uid, '(UID)')
        if status != 'OK':
            attempts.append({'mode': 'uid', 'command': 'FETCH', 'status': str(status),
                             'response': sanitize_error_details(str(data or ''))[:200]})
            return False, '', attempts
        if uid not in imap_response_uids(data):
            raise ImapMessageIdentityError('邮件已不存在，请刷新列表后重试', 'EMAIL_NOT_FOUND')
        status, data = mail.uid('STORE', uid, action, flags)
        attempts.append({'mode': 'uid', 'status': str(status),
                         'response': sanitize_error_details(str(data or ''))[:200]})
        if status == 'OK':
            return True, 'uid', attempts
    except ImapMessageIdentityError as exc:
        attempts.append({'mode': 'uid', 'status': 'IDENTITY_EXPIRED',
                         'error': imap_identity_error_result(exc)['error']})
    except Exception as exc:
        attempts.append({'mode': 'uid', 'status': type(exc).__name__,
                         'response': sanitize_error_details(str(exc))[:200]})
    return False, '', attempts


def mark_email_items_seen_imap(mail, items: List[Dict[str, Any]], provider: str,
                               default_mode: str = 'uid') -> Dict[str, Any]:
    successful_items = []
    errors: List[Any] = []
    grouped_items: Dict[str, List[Dict[str, Any]]] = {}

    for item in items or []:
        message_id = str(item.get('id', '') or '').strip()
        folder = str(item.get('folder', 'inbox') or 'inbox').strip().lower()
        if not message_id:
            errors.append({
                'id': '',
                'error': build_error_payload(
                    'EMAIL_MARK_READ_INVALID',
                    'message_id 不能为空',
                    'ValidationError',
                    400,
                    item
                )
            })
            continue
        grouped_items.setdefault(folder, []).append({
            'id': message_id,
            'folder': folder,
            'id_mode': str(item.get('id_mode', '') or '').strip().lower(),
        })

    for folder, folder_items in grouped_items.items():
        selected_folder, folder_diagnostics = resolve_imap_folder(mail, provider, folder, readonly=False)
        if not selected_folder:
            folder_error = build_error_payload(
                'IMAP_FOLDER_NOT_FOUND',
                'IMAP 文件夹不存在或无权访问',
                'IMAPFolderError',
                400,
                {
                    'provider': provider,
                    'folder': folder,
                    **folder_diagnostics,
                }
            )
            errors.extend({'id': item['id'], 'error': folder_error} for item in folder_items)
            continue

        for item in folder_items:
            preferred_mode = item.get('id_mode') or default_mode
            success, used_mode, attempts = store_imap_message_flags(
                mail,
                item['id'],
                preferred_mode=preferred_mode
            )
            if success:
                item['id_mode'] = used_mode
                successful_items.append(item)
                continue

            errors.append({
                'id': item['id'],
                'error': (attempts[0].get('error') if attempts else None) or build_error_payload(
                    'EMAIL_MARK_READ_FAILED',
                    '标记邮件已读失败',
                    'IMAPStoreError',
                    502,
                    {
                        'provider': provider,
                        'folder': selected_folder,
                        'message_id': item['id'],
                        'store_attempts': attempts[:10],
                    }
                )
            })

    total_count = sum(len(group) for group in grouped_items.values())
    success_count = len(successful_items)
    failed_count = total_count - success_count + sum(1 for item in errors if not item.get('id'))
    return {
        'success': failed_count == 0,
        'success_count': success_count,
        'failed_count': failed_count,
        'updated_ids': [item['id'] for item in successful_items],
        'successful_items': successful_items,
        'errors': errors,
        'error': errors[0]['error'] if errors else None,
    }


def mark_emails_read_imap_batch(email_addr: str, client_id: str, refresh_token: str,
                                items: List[Dict[str, Any]], server: str = IMAP_SERVER_NEW,
                                proxy_url: str = None,
                                fallback_proxy_urls: Optional[List[str]] = None,
                                account_record: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    access_token = _get_access_token_imap_for_optional_account(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account_record,
    )
    if not access_token:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'updated_ids': [],
            'errors': [build_error_payload('IMAP_TOKEN_FAILED', '获取访问令牌失败', 'IMAPError', 401, '')],
        }

    connection = None
    try:
        with proxy_socket_context(proxy_url):
            connection = imaplib.IMAP4_SSL(server, IMAP_PORT, timeout=IMAP_TIMEOUT)
        auth_string = f"user={email_addr}\1auth=Bearer {access_token}\1\1".encode('utf-8')
        connection.authenticate('XOAUTH2', lambda x: auth_string)
        return mark_email_items_seen_imap(connection, items, 'outlook', default_mode='sequence')
    except Exception as exc:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'updated_ids': [],
            'errors': [build_error_payload('IMAP_CONNECT_FAILED', 'IMAP 连接失败', type(exc).__name__, 502, str(exc))],
        }
    finally:
        if connection:
            try:
                connection.logout()
            except Exception:
                pass


def mark_emails_read_imap_generic_result(email_addr: str, imap_password: str, imap_host: str,
                                         items: List[Dict[str, Any]], imap_port: int = 993,
                                         provider: str = 'custom', proxy_url: str = '') -> Dict[str, Any]:
    mail = None
    try:
        mail = create_imap_connection(imap_host, imap_port, proxy_url)
        try:
            mail.login(email_addr, imap_password)
        except imaplib.IMAP4.error as exc:
            return {
                'success': False,
                'success_count': 0,
                'failed_count': len(items or []),
                'updated_ids': [],
                'errors': [build_error_payload(
                    'IMAP_AUTH_FAILED',
                    normalize_imap_auth_error(provider, imap_host, str(exc)),
                    'IMAPAuthError',
                    401,
                    ''
                )],
            }

        send_imap_id(mail, provider, imap_host)
        return mark_email_items_seen_imap(mail, items, provider, default_mode='uid')
    except Exception as exc:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'updated_ids': [],
            'errors': [build_error_payload('IMAP_CONNECT_FAILED', sanitize_error_details(str(exc)) or 'IMAP 连接失败', 'IMAPConnectError', 502, '')],
        }
    finally:
        if mail:
            try:
                mail.logout()
            except Exception:
                pass


def delete_email_items_imap(mail, items: List[Dict[str, Any]], provider: str,
                            default_mode: str = 'uid') -> Dict[str, Any]:
    """通过 IMAP 永久删除邮件：标记 \\Deleted 后 EXPUNGE。"""
    successful_items = []
    errors: List[Any] = []
    grouped_items: Dict[str, List[Dict[str, Any]]] = {}

    for item in items or []:
        message_id = str(item.get('id', '') or '').strip()
        folder = str(item.get('folder', 'inbox') or 'inbox').strip().lower()
        if not message_id:
            errors.append({
                'id': '',
                'error': build_error_payload(
                    'EMAIL_DELETE_INVALID',
                    'message_id 不能为空',
                    'ValidationError',
                    400,
                    item
                )
            })
            continue
        grouped_items.setdefault(folder, []).append({
            'id': message_id,
            'folder': folder,
            'id_mode': str(item.get('id_mode', '') or '').strip().lower(),
        })

    for folder, folder_items in grouped_items.items():
        selected_folder, folder_diagnostics = resolve_imap_folder(mail, provider, folder, readonly=False)
        if not selected_folder:
            folder_error = build_error_payload(
                'IMAP_FOLDER_NOT_FOUND',
                'IMAP 文件夹不存在或无权访问',
                'IMAPFolderError',
                400,
                {
                    'provider': provider,
                    'folder': folder,
                    **folder_diagnostics,
                }
            )
            errors.extend({'id': item['id'], 'error': folder_error} for item in folder_items)
            continue

        pending_deletes = []
        for item in folder_items:
            preferred_mode = item.get('id_mode') or default_mode
            success, used_mode, attempts = store_imap_message_flags(
                mail,
                item['id'],
                action='+FLAGS.SILENT',
                flags=r'(\Deleted)',
                preferred_mode=preferred_mode,
            )
            if success:
                item['id_mode'] = used_mode
                pending_deletes.append(item)
                continue

            errors.append({
                'id': item['id'],
                'error': (attempts[0].get('error') if attempts else None) or build_error_payload(
                    'EMAIL_DELETE_FAILED',
                    '删除邮件失败',
                    'IMAPStoreError',
                    502,
                    {
                        'provider': provider,
                        'folder': selected_folder,
                        'message_id': item['id'],
                        'store_attempts': attempts[:10],
                    }
                )
            })

        if not pending_deletes:
            continue

        try:
            expunge_status, expunge_data = mail.expunge()
            if expunge_status != 'OK':
                raise imaplib.IMAP4.error(str(expunge_data or expunge_status))
            successful_items.extend(pending_deletes)
        except Exception as exc:
            folder_deleted_ids = [item['id'] for item in pending_deletes]
            expunge_error = build_error_payload(
                'EMAIL_DELETE_EXPUNGE_FAILED',
                '邮件已标记删除，但永久清除失败',
                type(exc).__name__,
                502,
                {
                    'provider': provider,
                    'folder': selected_folder,
                    'message_ids': folder_deleted_ids[:20],
                    'details': sanitize_error_details(str(exc))[:200],
                }
            )
            errors.extend({'id': message_id, 'error': expunge_error} for message_id in folder_deleted_ids)

    total_count = sum(len(group) for group in grouped_items.values())
    deleted_ids = [item['id'] for item in successful_items]
    success_count = len(successful_items)
    failed_count = total_count - success_count + sum(1 for item in errors if not item.get('id'))
    return {
        'success': failed_count == 0,
        'success_count': success_count,
        'failed_count': failed_count,
        'successful_items': successful_items,
        'deleted_ids': deleted_ids,
        'updated_ids': deleted_ids,
        'errors': errors,
        'error': errors[0]['error'] if errors else None,
    }


def delete_emails_imap_batch(email_addr: str, client_id: str, refresh_token: str,
                             items: List[Dict[str, Any]], server: str = IMAP_SERVER_NEW,
                             proxy_url: str = None,
                             fallback_proxy_urls: Optional[List[str]] = None,
                             account_record: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    access_token = _get_access_token_imap_for_optional_account(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account_record,
    )
    if not access_token:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'deleted_ids': [],
            'updated_ids': [],
            'errors': [build_error_payload('IMAP_TOKEN_FAILED', '获取访问令牌失败', 'IMAPError', 401, '')],
        }

    connection = None
    try:
        with proxy_socket_context(proxy_url):
            connection = imaplib.IMAP4_SSL(server, IMAP_PORT, timeout=IMAP_TIMEOUT)
        auth_string = f"user={email_addr}\1auth=Bearer {access_token}\1\1".encode('utf-8')
        connection.authenticate('XOAUTH2', lambda x: auth_string)
        return delete_email_items_imap(connection, items, 'outlook', default_mode='sequence')
    except Exception as exc:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'deleted_ids': [],
            'updated_ids': [],
            'errors': [build_error_payload('IMAP_CONNECT_FAILED', 'IMAP 连接失败', type(exc).__name__, 502, str(exc))],
        }
    finally:
        if connection:
            try:
                connection.logout()
            except Exception:
                pass


def delete_emails_imap_generic_result(email_addr: str, imap_password: str, imap_host: str,
                                      items: List[Dict[str, Any]], imap_port: int = 993,
                                      provider: str = 'custom', proxy_url: str = '') -> Dict[str, Any]:
    mail = None
    try:
        mail = create_imap_connection(imap_host, imap_port, proxy_url)
        try:
            mail.login(email_addr, imap_password)
        except imaplib.IMAP4.error as exc:
            return {
                'success': False,
                'success_count': 0,
                'failed_count': len(items or []),
                'deleted_ids': [],
                'updated_ids': [],
                'errors': [build_error_payload(
                    'IMAP_AUTH_FAILED',
                    normalize_imap_auth_error(provider, imap_host, str(exc)),
                    'IMAPAuthError',
                    401,
                    ''
                )],
            }

        send_imap_id(mail, provider, imap_host)
        return delete_email_items_imap(mail, items, provider, default_mode='uid')
    except Exception as exc:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'deleted_ids': [],
            'updated_ids': [],
            'errors': [build_error_payload('IMAP_CONNECT_FAILED', sanitize_error_details(str(exc)) or 'IMAP 连接失败', 'IMAPConnectError', 502, '')],
        }
    finally:
        if mail:
            try:
                mail.logout()
            except Exception:
                pass


MOVE_IMAP_MAX_MESSAGE_BYTES = 25 * 1024 * 1024


def _imap_fetch_message_bytes(data: Any) -> bytes:
    for part in data or []:
        if isinstance(part, tuple) and len(part) > 1 and isinstance(part[1], bytes):
            return part[1]
    return b''


def _imap_fetch_internal_date(data: Any) -> str:
    """读取 INTERNALDATE，搬到收件箱后保留原收信时间。"""
    for part in data or []:
        metadata = part[0] if isinstance(part, tuple) else part
        if isinstance(metadata, bytes):
            match = re.search(rb'INTERNALDATE "([^"]+)"', metadata)
            if match:
                return '"%s"' % match.group(1).decode('ascii', 'ignore')
    return ''


def _imap_fetch_message_size(data: Any) -> int:
    for part in data or []:
        metadata = part[0] if isinstance(part, tuple) else part
        if isinstance(metadata, bytes):
            match = re.search(rb'RFC822\.SIZE\s+(\d+)', metadata, re.IGNORECASE)
            if match:
                return int(match.group(1))
    return 0


def resolve_imap_item_uid(mail, item: Dict[str, Any]) -> str:
    """把列表里的邮件标识解析成当前连接可用的 UID（兼容 uid / sequence 两种 id_mode）。"""
    message_id = str(item.get('id') or '').strip()
    id_mode = str(item.get('id_mode') or '').strip().lower()
    if not message_id:
        raise ImapMessageIdentityError('邮件标识不能为空', 'EMAIL_NOT_FOUND')
    if id_mode in {'', 'uid'}:
        return resolve_imap_message_uid(mail, message_id, 'uid')

    # 序列号只在当前会话有效：先用 MSN 反查 UID，后续命令统一走 UID。
    status, data = mail.fetch(message_id, '(UID)')
    if status != 'OK':
        raise ImapMessageIdentityError('邮件已不存在，请刷新列表后重试', 'EMAIL_NOT_FOUND')
    uids = imap_response_uids(data)
    if len(uids) != 1:
        raise ImapMessageIdentityError('无法定位邮件 UID，请刷新邮件列表后重试')
    return next(iter(uids))


def move_email_items_imap(mail, items: List[Dict[str, Any]], destination: str = 'inbox',
                          provider: str = 'outlook', default_mode: str = 'uid') -> Dict[str, Any]:
    """通过 APPEND + 删除源邮件的方式把邮件搬到目标文件夹。

    不用 IMAP COPY：部分服务商（如阿里云企业邮）的 COPY 语义异常，会删除源邮件却不产生副本。
    APPEND 成功后再标记删除，最坏情况只会重复、不会丢信。
    """
    normalized_items: List[Dict[str, Any]] = []
    errors: List[Any] = []
    for raw_item in items or []:
        message_id = str((raw_item or {}).get('id') or '').strip()
        if not message_id:
            errors.append({
                'id': '',
                'error': build_error_payload(
                    'EMAIL_MOVE_INVALID', 'message_id 不能为空', 'ValidationError', 400, raw_item
                )
            })
            continue
        normalized_items.append({
            'id': message_id,
            'folder': str((raw_item or {}).get('folder') or 'junkemail').strip().lower() or 'junkemail',
            'id_mode': str((raw_item or {}).get('id_mode') or default_mode or '').strip().lower(),
        })

    destination_folder, destination_diagnostics = resolve_imap_folder(
        mail, provider, destination, readonly=True
    )
    if not destination_folder:
        folder_error = build_error_payload(
            'IMAP_FOLDER_NOT_FOUND',
            'IMAP 目标文件夹不存在或无权访问',
            'IMAPFolderError',
            400,
            {'provider': provider, 'folder': destination, **destination_diagnostics},
        )
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(normalized_items) + len(errors),
            'moved_ids': [],
            'new_message_ids': [],
            'errors': errors + [{'id': item['id'], 'error': folder_error} for item in normalized_items],
            'error': folder_error,
        }

    grouped_items: Dict[str, List[Dict[str, Any]]] = {}
    for item in normalized_items:
        grouped_items.setdefault(item['folder'], []).append(item)

    success_count = 0
    moved_ids: List[str] = []
    for source_folder, folder_items in grouped_items.items():
        selected_folder, folder_diagnostics = resolve_imap_folder(
            mail, provider, source_folder, readonly=False
        )
        if not selected_folder:
            folder_error = build_error_payload(
                'IMAP_FOLDER_NOT_FOUND',
                'IMAP 源文件夹不存在或无权访问',
                'IMAPFolderError',
                400,
                {'provider': provider, 'folder': source_folder, **folder_diagnostics},
            )
            errors.extend({'id': item['id'], 'error': folder_error} for item in folder_items)
            continue

        pending_moves: List[Dict[str, str]] = []
        for item in folder_items:
            try:
                uid = resolve_imap_item_uid(mail, item)
            except ImapMessageIdentityError as exc:
                errors.append({'id': item['id'], 'error': imap_identity_error_result(exc)['error']})
                continue
            except Exception as exc:
                errors.append({'id': item['id'], 'error': build_error_payload(
                    'EMAIL_MOVE_FAILED', '定位邮件失败', type(exc).__name__, 502,
                    sanitize_error_details(str(exc))[:200],
                )})
                continue

            size_status, size_data = ('OK', [])
            try:
                size_status, size_data = mail.uid('FETCH', uid, '(RFC822.SIZE)')
            except Exception:
                size_status = 'NO'
            message_size = _imap_fetch_message_size(size_data) if size_status == 'OK' else 0
            if message_size > MOVE_IMAP_MAX_MESSAGE_BYTES:
                errors.append({'id': item['id'], 'error': build_error_payload(
                    'EMAIL_MOVE_TOO_LARGE',
                    '邮件过大（%.1f MB），超过搬移上限，请在邮箱网页版处理'
                    % (message_size / 1024.0 / 1024.0),
                    'EmailTooLargeError', 413, {'size': message_size},
                )})
                continue

            try:
                fetch_status, fetch_data = mail.uid('FETCH', uid, '(INTERNALDATE RFC822)')
            except Exception as exc:
                errors.append({'id': item['id'], 'error': build_error_payload(
                    'EMAIL_MOVE_FAILED', '读取原邮件失败', type(exc).__name__, 502,
                    sanitize_error_details(str(exc))[:200],
                )})
                continue
            raw_message = _imap_fetch_message_bytes(fetch_data) if fetch_status == 'OK' else b''
            if not raw_message:
                errors.append({'id': item['id'], 'error': build_error_payload(
                    'EMAIL_MOVE_FAILED', '读取原邮件失败，请刷新后重试', 'IMAPFetchError', 502, '',
                )})
                continue

            internal_date = _imap_fetch_internal_date(fetch_data)
            try:
                append_status, append_response = mail.append(
                    destination_folder, None, internal_date or None, raw_message
                )
            except Exception as exc:
                errors.append({'id': item['id'], 'error': build_error_payload(
                    'EMAIL_MOVE_FAILED', '写入目标文件夹失败', type(exc).__name__, 502,
                    sanitize_error_details(str(exc))[:200],
                )})
                continue
            if append_status != 'OK':
                errors.append({'id': item['id'], 'error': build_error_payload(
                    'EMAIL_MOVE_FAILED', '写入目标文件夹失败', 'IMAPAppendError', 502,
                    sanitize_error_details(str(append_response))[:200],
                )})
                continue

            flagged, _mode, attempts = store_imap_message_flags(
                mail, uid, action='+FLAGS.SILENT', flags=r'(\Deleted)', preferred_mode='uid'
            )
            if not flagged:
                errors.append({'id': item['id'], 'error': build_error_payload(
                    'EMAIL_MOVE_SOURCE_NOT_DELETED',
                    '邮件已放入收件箱，但从垃圾箱删除失败，可能产生重复，请稍后重试',
                    'IMAPStoreError', 502, {'store_attempts': attempts[:3]},
                )})
                continue

            pending_moves.append({'id': item['id'], 'uid': uid})

        if pending_moves:
            try:
                expunge_status, expunge_data = mail.expunge()
                if expunge_status != 'OK':
                    raise imaplib.IMAP4.error(str(expunge_data or expunge_status))
                success_count += len(pending_moves)
                moved_ids.extend(item['id'] for item in pending_moves)
            except Exception as exc:
                app.logger.warning('[imap] move expunge failed folder=%s: %s', selected_folder, exc)
                for item in pending_moves:
                    restored, _mode, attempts = store_imap_message_flags(
                        mail,
                        item['uid'],
                        action='-FLAGS.SILENT',
                        flags=r'(\Deleted)',
                        preferred_mode='uid',
                    )
                    details = {
                        'expunge_error': sanitize_error_details(str(exc))[:200],
                        'source_delete_flag_restored': bool(restored),
                        'store_attempts': attempts[:3],
                    }
                    errors.append({'id': item['id'], 'error': build_error_payload(
                        'EMAIL_MOVE_EXPUNGE_FAILED',
                        '邮件已放入收件箱，但垃圾箱源邮件未能完成删除，请检查两边文件夹后重试',
                        'IMAPExpungeError', 502, details,
                    )})

    failed_count = len(normalized_items) - success_count + sum(1 for item in errors if not item.get('id'))
    return {
        'success': failed_count == 0 and success_count > 0,
        'success_count': success_count,
        'failed_count': max(0, failed_count),
        'moved_ids': moved_ids,
        'new_message_ids': [],
        'errors': errors,
        'error': errors[0]['error'] if errors else None,
    }


def move_emails_imap_batch(email_addr: str, client_id: str, refresh_token: str,
                           items: List[Dict[str, Any]], destination: str = 'inbox',
                           server: str = IMAP_SERVER_NEW, proxy_url: str = None,
                           fallback_proxy_urls: Optional[List[str]] = None,
                           account_record: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """通过 OAuth IMAP 搬移邮件（Outlook 账号 IMAP 回退场景）。"""
    access_token = _get_access_token_imap_for_optional_account(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account_record,
    )
    if not access_token:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'moved_ids': [],
            'new_message_ids': [],
            'errors': [build_error_payload('IMAP_TOKEN_FAILED', '获取访问令牌失败', 'IMAPError', 401, '')],
        }

    connection = None
    try:
        with proxy_socket_context(proxy_url):
            connection = imaplib.IMAP4_SSL(server, IMAP_PORT, timeout=IMAP_TIMEOUT)
        auth_string = f"user={email_addr}\1auth=Bearer {access_token}\1\1".encode('utf-8')
        connection.authenticate('XOAUTH2', lambda x: auth_string)
        return move_email_items_imap(
            connection, items, destination=destination, provider='outlook', default_mode='sequence'
        )
    except Exception as exc:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'moved_ids': [],
            'new_message_ids': [],
            'errors': [build_error_payload(
                'IMAP_CONNECT_FAILED', 'IMAP 连接失败', type(exc).__name__, 502,
                sanitize_error_details(str(exc))[:200],
            )],
        }
    finally:
        if connection:
            try:
                connection.logout()
            except Exception:
                pass


def move_emails_imap_generic_result(email_addr: str, imap_password: str, imap_host: str,
                                    items: List[Dict[str, Any]], destination: str = 'inbox',
                                    imap_port: int = 993, provider: str = 'custom',
                                    proxy_url: str = '') -> Dict[str, Any]:
    """通过账号密码 IMAP 搬移邮件（GMX / 阿里云企业邮等自建账号）。"""
    mail = None
    try:
        mail = create_imap_connection(imap_host, imap_port, proxy_url)
        try:
            mail.login(email_addr, imap_password)
        except imaplib.IMAP4.error as exc:
            return {
                'success': False,
                'success_count': 0,
                'failed_count': len(items or []),
                'moved_ids': [],
                'new_message_ids': [],
                'errors': [build_error_payload(
                    'IMAP_AUTH_FAILED',
                    normalize_imap_auth_error(provider, imap_host, str(exc)),
                    'IMAPAuthError',
                    401,
                    '',
                )],
            }
        send_imap_id(mail, provider, imap_host)
        return move_email_items_imap(
            mail, items, destination=destination, provider=provider, default_mode='uid'
        )
    except Exception as exc:
        return {
            'success': False,
            'success_count': 0,
            'failed_count': len(items or []),
            'moved_ids': [],
            'new_message_ids': [],
            'errors': [build_error_payload(
                'IMAP_CONNECT_FAILED', 'IMAP 连接失败', type(exc).__name__, 502,
                sanitize_error_details(str(exc))[:200],
            )],
        }
    finally:
        if mail:
            try:
                mail.logout()
            except Exception:
                pass


def new_imap_timing_context(account: str, host: str, folder: str, operation: str) -> Dict[str, Any]:
    return {
        'request_id': generate_trace_id(), 'account': account, 'host': host,
        'folder': folder, 'operation': operation, 'started_at': time.perf_counter(),
        'fetch_commands': 0, 'response_bytes': 0, 'message_count': 0,
    }


def log_imap_stage(context: Dict[str, Any], stage: str, started_at: float, error_type: str = '-') -> None:
    app.logger.info(
        '[imap] request_id=%s operation=%s account=%s host=%s folder=%s stage=%s '
        'elapsed_ms=%.2f fetch_commands=%s response_bytes=%s message_count=%s error_type=%s',
        context['request_id'], context['operation'], context['account'], context['host'],
        context['folder'], stage, (time.perf_counter() - started_at) * 1000,
        context['fetch_commands'], context['response_bytes'], context['message_count'], error_type,
    )


@contextmanager
def imap_timed_stage(context: Dict[str, Any], stage: str):
    started_at = time.perf_counter()
    error_type = '-'
    try:
        yield
    except Exception as exc:
        error_type = type(exc).__name__
        context['error_type'] = error_type
        raise
    finally:
        log_imap_stage(context, stage, started_at, error_type)


def parse_imap_list_fetch_data(data: Any, id_mode: str, uidvalidity: str = '') -> List[Dict[str, Any]]:
    records = []
    current = None
    for item in data or []:
        metadata = item[0] if isinstance(item, tuple) else item
        if not isinstance(metadata, bytes):
            continue
        if re.match(rb'^\d+ \(', metadata):
            current = {'metadata': [], 'header': None}
            records.append(current)
        if current is None:
            continue
        current['metadata'].append(metadata.decode('utf-8', errors='replace'))
        if isinstance(item, tuple) and len(item) > 1 and isinstance(item[1], bytes):
            if re.search(rb'(?:BODY\[HEADER\]|RFC822(?:\.HEADER)?)\s+\{\d+\}$', metadata, re.IGNORECASE):
                current['header'] = item[1]
            else:
                # BODYSTRUCTURE 的文件名等也可能通过 IMAP literal 单独返回。
                current['metadata'][-1] = re.sub(r'\{\d+\}$', '', current['metadata'][-1])
                current['metadata'].append(json.dumps(item[1].decode('utf-8', errors='replace')))

    def has_attachments(value):
        if not isinstance(value, list):
            return False
        if value and isinstance(value[0], str) and value[0].upper() in {'ATTACHMENT', 'INLINE'}:
            return True
        if any(isinstance(key, str) and key.upper() in {'NAME', 'FILENAME'} and value[index + 1]
               for index, key in enumerate(value[:-1])):
            return True
        return any(has_attachments(part) for part in value)

    items = []
    for record in records:
        if record['header'] is None:
            continue
        root, stack = [], []
        target = root
        for token in re.findall(r'"(?:[^"\\]|\\.)*"|[()]|[^\s()]+', ' '.join(record['metadata'])):
            if token == '(':
                child = []
                target.append(child)
                stack.append(target)
                target = child
            elif token == ')':
                if stack:
                    target = stack.pop()
            else:
                target.append(re.sub(r'\\(.)', r'\1', token[1:-1]) if token.startswith('"')
                              else None if token.upper() == 'NIL' else token)
        if len(root) < 2 or not isinstance(root[1], list):
            continue
        fields = {key.upper(): value for key, value in zip(root[1][::2], root[1][1::2])
                  if isinstance(key, str)}
        identifier = fields.get('UID')
        if not identifier or not str(identifier).isdigit():
            if id_mode == 'uid':
                # UID FETCH 的无 UID 未请求响应不能作为邮件返回。
                continue
            raise ImapMessageIdentityError('服务器未返回邮件 UID，无法安全读取列表', 'IMAP_STABLE_ID_UNAVAILABLE')
        msg = email.message_from_bytes(record['header'])
        items.append({
            'id': encode_imap_message_id(str(identifier), uidvalidity), 'id_mode': 'uid',
            '_imap_fetch_id': str(identifier) if id_mode == 'uid' else str(root[0]),
            'subject': decode_header_value(msg.get('Subject', '无主题')),
            'from': decode_header_value(msg.get('From', '未知发件人')),
            'recipient_headers': message_recipient_headers(msg),
            'to': decode_header_value(msg.get('To', '')),
            'date': fields.get('INTERNALDATE') or msg.get('Date', ''),
            'is_read': any(str(flag).lower() == r'\seen' for flag in fields.get('FLAGS', []) or []),
            'has_attachments': has_attachments(fields.get('BODYSTRUCTURE', [])),
            'body_preview': '',
        })
    return items


def fetch_imap_list_items(mail, message_ids: List[bytes], id_mode: str,
                          timing: Dict[str, Any]) -> List[Dict[str, Any]]:
    identifiers = [identifier.decode() if isinstance(identifier, bytes) else str(identifier)
                   for identifier in message_ids]
    query = '(UID FLAGS INTERNALDATE BODYSTRUCTURE BODY.PEEK[HEADER])'

    def fetch(message_set):
        timing['fetch_commands'] += 1
        if id_mode == 'uid':
            return mail.uid('FETCH', message_set.encode(), query)
        return mail.fetch(message_set, query)

    with imap_timed_stage(timing, 'fetch'):
        try:
            status, data = fetch(','.join(identifiers))
        except imaplib.IMAP4.error as exc:
            if isinstance(exc, imaplib.IMAP4.abort) or 'command error: BAD' not in str(exc):
                raise
            status, data = 'BAD', []
        if status in {'NO', 'BAD'} and len(identifiers) > 1:
            app.logger.warning('[imap] request_id=%s batch_rejected status=%s; fetching individual headers',
                               timing['request_id'], status)
            data = []
            for identifier in identifiers:
                item_status, item_data = fetch(identifier)
                if item_status != 'OK':
                    raise imaplib.IMAP4.error(f'List FETCH status={item_status}')
                data.extend(item_data or [])
        elif status != 'OK':
            raise imaplib.IMAP4.error(f'List FETCH status={status}')
        timing['response_bytes'] = sum(
            len(part) for item in data or []
            for part in (item if isinstance(item, tuple) else [item]) if isinstance(part, bytes)
        )
    with imap_timed_stage(timing, 'parse'):
        requested = set(identifiers)
        items = []
        for item in parse_imap_list_fetch_data(data, id_mode, get_imap_uidvalidity(mail)):
            if item.pop('_imap_fetch_id') in requested:
                items.append(item)
        timing['message_count'] = len(items)
        items.sort(key=lambda item: parse_email_datetime(item.get('date')) or datetime.min, reverse=True)
        return items


def close_imap_list_connection(mail, timing: Dict[str, Any], discard: bool = False) -> None:
    try:
        if not discard:
            sock = getattr(mail, 'sock', None)
            if sock is not None:
                timeout = sock.gettimeout()
                sock.settimeout(min(timeout, 1) if timeout is not None else 1)
            with imap_timed_stage(timing, 'logout'):
                mail.logout()
    except Exception:
        pass
    finally:
        if hasattr(mail, 'shutdown'):
            try:
                mail.shutdown()
            except Exception:
                pass


def get_emails_imap_generic(email_addr: str, imap_password: str, imap_host: str,
                            imap_port: int = 993, folder: str = 'inbox',
                            provider: str = 'custom', skip: int = 0, top: int = 20,
                            proxy_url: str = '', recipient_address: str = '') -> Dict[str, Any]:
    require_stable_ids = email_share_stable_ids_context.get()
    mail = None
    imap_id_info = {}
    timing = new_imap_timing_context(email_addr, imap_host, folder, 'list')
    is_gmail = str(imap_host or '').strip().lower().rstrip('.') in {'imap.gmail.com', 'imap.googlemail.com'}
    try:
        skip = max(0, int(skip or 0))
        top = max(1, int(top or 20))
        for attempt in range(2 if is_gmail else 1):
            with imap_timed_stage(timing, 'connect'):
                mail = create_imap_connection(imap_host, imap_port, proxy_url)
            login_socket = getattr(mail, 'sock', None) if is_gmail else None
            if login_socket is not None:
                login_timeout = login_socket.gettimeout()
                login_socket.settimeout(min(login_timeout, 15) if login_timeout is not None else 15)
            try:
                with imap_timed_stage(timing, 'login'):
                    mail.login(email_addr, imap_password)
            except (TimeoutError, imaplib.IMAP4.abort) as exc:
                # 超时后 imaplib 的读取缓冲区可能失步，必须丢弃会话再登录。
                close_imap_list_connection(mail, timing, discard=True)
                mail = None
                if not is_gmail or attempt > 0:
                    raise
                app.logger.warning('[imap] request_id=%s login_retry=1 error_type=%s',
                                   timing['request_id'], type(exc).__name__)
                continue
            except imaplib.IMAP4.error as exc:
                return {
                    'success': False,
                    'error': build_error_payload(
                        'IMAP_AUTH_FAILED',
                        normalize_imap_auth_error(provider, imap_host, str(exc)),
                        'IMAPAuthError',
                        401,
                        ''
                    ),
                    'error_code': 'IMAP_AUTH_FAILED'
                }
            if login_socket is not None:
                login_socket.settimeout(login_timeout)
            timing.pop('error_type', None)
            break

        with imap_timed_stage(timing, 'identify'):
            # Gmail 不要求 ID；126/163 等依赖客户端标识的服务仍保留原行为。
            if not is_gmail:
                imap_id_info = send_imap_id(mail, provider, imap_host)
        with imap_timed_stage(timing, 'select'):
            selected, folder_diagnostics = resolve_imap_folder(mail, provider, folder, readonly=True)
        if not selected:
            if imap_id_info:
                folder_diagnostics = {**folder_diagnostics, 'imap_id': imap_id_info}
            blocked_error = get_imap_access_block_error(provider, folder, folder_diagnostics)
            if blocked_error:
                return {
                    'success': False,
                    'error': blocked_error,
                    'error_code': 'IMAP_UNSAFE_LOGIN_BLOCKED'
                }
            return {
                'success': False,
                'error': build_error_payload(
                    'IMAP_FOLDER_NOT_FOUND',
                    'IMAP 文件夹不存在或无权访问',
                    'IMAPFolderError',
                    400,
                    {
                        'provider': provider,
                        'folder': folder,
                        **folder_diagnostics,
                    }
                ),
                'error_code': 'IMAP_FOLDER_NOT_FOUND'
            }

        selected_exists = 0
        for attempt in reversed(folder_diagnostics.get('select_attempts') or []):
            if str(attempt.get('status') or '') == 'OK':
                selected_exists = extract_imap_exists_count(attempt.get('response'))
                if selected_exists > 0:
                    break

        with imap_timed_stage(timing, 'search'):
            if recipient_address:
                safe_address = recipient_address.replace('\\', '\\\\').replace('"', '\\"')
                criteria = '(OR OR OR HEADER To "{0}" HEADER Cc "{0}" HEADER Delivered-To "{0}" HEADER X-Original-To "{0}")'.format(safe_address)
                status, data = mail.uid('SEARCH', None, criteria)
                if status != 'OK':
                    return {'success': False, 'error': 'IMAP 收件人候选搜索失败', 'scan_incomplete': True}
                message_ids = data[0].split() if data and data[0] else []
                search_mode = 'uid'
            elif require_stable_ids:
                message_ids, search_attempts = search_imap_message_uids_by_arrival(mail)
                if message_ids is None:
                    return {
                        'success': False,
                        'error': build_error_payload(
                            'IMAP_STABLE_ID_UNAVAILABLE',
                            '无法验证分享链接可访问邮件范围',
                            'IMAPStableIdError',
                            502,
                            {'attempts': search_attempts[:10]}
                        ),
                        'error_code': 'IMAP_STABLE_ID_UNAVAILABLE'
                    }
                search_mode = 'uid'
            else:
                message_ids, search_mode, search_attempts = search_imap_message_ids(mail)
                if message_ids is None:
                    # 服务器明确拒绝 SEARCH（如阿里云 IMAP 返回 BAD）但连接仍可用时，
                    # 回退为按 SELECT EXISTS 的序列号枚举，避免整个邮箱无法浏览
                    sequence_ids = None
                    if selected_exists > 0 and is_imap_search_protocol_rejection(search_attempts):
                        sequence_ids = build_sequence_message_ids(selected_exists)
                        search_mode = 'sequence'
                    elif selected_exists > 0 and is_imap_search_response_too_large(search_attempts):
                        # 超大邮箱 SEARCH ALL 单行响应超 imaplib 1MB 读取上限，连接已失步：
                        # 重连后按序列号 1..EXISTS 枚举（SEARCH ALL 的结果本就是 1..N），
                        # 只 FETCH 当前页，避开超限问题
                        new_mail, new_exists = reopen_imap_session_for_sequence_fetch(
                            email_addr, imap_password, imap_host, imap_port, proxy_url, provider, selected)
                        if new_mail is not None:
                            try:
                                mail.logout()
                            except Exception:
                                pass
                            mail = new_mail
                            selected_exists = new_exists
                            sequence_ids = build_sequence_message_ids(new_exists)
                            search_mode = 'sequence'
                    if sequence_ids is None:
                        return {
                            'success': False,
                            'error': build_error_payload(
                                'IMAP_SEARCH_FAILED',
                                'IMAP 搜索邮件失败',
                                'IMAPSearchError',
                                502,
                                {'attempts': search_attempts[:10]}
                            ),
                            'error_code': 'IMAP_SEARCH_FAILED'
                        }
                    message_ids = sequence_ids

                if not message_ids and selected_exists > 0:
                    message_ids = build_sequence_message_ids(selected_exists)
                    search_mode = 'sequence'

        if not message_ids:
            return {'success': True, 'emails': [], 'method': 'IMAP (Generic)', 'has_more': False}

        total = len(message_ids)
        if require_stable_ids:
            start_idx = min(total, skip)
            end_idx = min(total, skip + top)
            paged_uids = message_ids[start_idx:end_idx]
        else:
            start_idx = max(0, total - skip - top)
            end_idx = total - skip
            paged_uids = message_ids[start_idx:end_idx][::-1]
        if start_idx >= end_idx:
            return {'success': True, 'emails': [], 'method': 'IMAP (Generic)', 'has_more': False}

        emails_data = fetch_imap_list_items(mail, paged_uids, search_mode or 'uid', timing)
        return {
            'success': True,
            'emails': emails_data,
            'method': 'IMAP (Generic)',
            'has_more': end_idx < total if require_stable_ids else start_idx > 0
        }
    except ImapMessageIdentityError as exc:
        return imap_identity_error_result(exc)
    except Exception as exc:
        return {
            'success': False,
            'error': build_mail_fetch_error(
                exc,
                proxy_url,
                '获取邮件',
                legacy_code='IMAP_CONNECT_FAILED',
                legacy_message=sanitize_error_details(str(exc)) or 'IMAP 连接失败',
                legacy_type='IMAPConnectError',
                legacy_status=502,
            ),
            'error_code': 'IMAP_CONNECT_FAILED'
        }
    finally:
        if mail:
            close_imap_list_connection(mail, timing)
        log_imap_stage(timing, 'total', timing['started_at'], timing.get('error_type', '-'))


def get_email_detail_imap_generic_result(email_addr: str, imap_password: str, imap_host: str,
                                         imap_port: int = 993, message_id: str = '',
                                         folder: str = 'inbox', provider: str = 'custom',
                                         proxy_url: str = '', strict_id_mode: bool = False,
                                         preferred_id_mode: str = 'uid') -> Dict[str, Any]:
    if not message_id:
        return {'success': False, 'error': build_error_payload('EMAIL_DETAIL_INVALID', 'message_id 不能为空', 'ValidationError', 400, '')}

    mail = None
    imap_id_info = {}
    timing = new_imap_timing_context(email_addr, imap_host, folder, 'detail')
    try:
        with imap_timed_stage(timing, 'connect'):
            mail = create_imap_connection(imap_host, imap_port, proxy_url)
        try:
            with imap_timed_stage(timing, 'login'):
                mail.login(email_addr, imap_password)
        except imaplib.IMAP4.error as exc:
            return {
                'success': False,
                'error': build_error_payload(
                    'IMAP_AUTH_FAILED',
                    normalize_imap_auth_error(provider, imap_host, str(exc)),
                    'IMAPAuthError',
                    401,
                    ''
                )
            }

        with imap_timed_stage(timing, 'identify'):
            imap_id_info = send_imap_id(mail, provider, imap_host)
        with imap_timed_stage(timing, 'select'):
            selected, folder_diagnostics = resolve_imap_folder(mail, provider, folder, readonly=True)
        if not selected:
            if imap_id_info:
                folder_diagnostics = {**folder_diagnostics, 'imap_id': imap_id_info}
            blocked_error = get_imap_access_block_error(provider, folder, folder_diagnostics)
            if blocked_error:
                return {
                    'success': False,
                    'error': blocked_error
                }
            return {
                'success': False,
                'error': build_error_payload(
                    'IMAP_FOLDER_NOT_FOUND',
                    'IMAP 文件夹不存在或无权访问',
                    'IMAPFolderError',
                    400,
                    {
                        'provider': provider,
                        'folder': folder,
                        **folder_diagnostics,
                    }
                )
            }

        with imap_timed_stage(timing, 'fetch'):
            status, msg_data, _fetch_mode, _fetch_attempts = fetch_imap_message(
                mail,
                str(message_id),
                '(RFC822)',
                preferred_mode=preferred_id_mode,
                allow_id_mode_fallback=not strict_id_mode,
            )
        timing['fetch_commands'] = len(_fetch_attempts)
        if status != 'OK' or not msg_data:
            return {
                'success': False,
                'error': build_error_payload(
                    'EMAIL_DETAIL_FETCH_FAILED',
                    '获取邮件详情失败',
                    'IMAPFetchError',
                    502,
                    {
                        'status': status,
                        'provider': provider,
                        'folder': selected,
                        'message_id': str(message_id),
                        'fetch_attempts': _fetch_attempts[:10],
                    }
                )
            }

        raw_email = None
        for item in msg_data:
            if isinstance(item, tuple) and len(item) >= 2:
                raw_email = item[1]
                break
        if not raw_email:
            return {
                'success': False,
                'error': build_error_payload(
                    'EMAIL_DETAIL_FETCH_FAILED',
                    '获取邮件详情失败',
                    'IMAPFetchError',
                    502,
                    {
                        'provider': provider,
                        'folder': selected,
                        'message_id': str(message_id),
                        'fetch_attempts': _fetch_attempts[:10],
                    }
                )
            }

        timing['response_bytes'] = len(raw_email)
        with imap_timed_stage(timing, 'parse'):
            msg = email.message_from_bytes(raw_email)
            detail = build_email_detail_from_message(msg, str(message_id))
            timing['message_count'] = 1
        return {'success': True, 'email': detail}
    except ImapMessageIdentityError as exc:
        return imap_identity_error_result(exc)
    except Exception as exc:
        return {'success': False, 'error': build_error_payload('IMAP_CONNECT_FAILED', sanitize_error_details(str(exc)) or 'IMAP 连接失败', 'IMAPConnectError', 502, '')}
    finally:
        if mail:
            try:
                with imap_timed_stage(timing, 'logout'):
                    mail.logout()
            except Exception:
                pass
        log_imap_stage(timing, 'total', timing['started_at'], timing.get('error_type', '-'))


def download_email_attachment_imap_result(account: str, client_id: str, refresh_token: str, message_id: str,
                                          attachment_id: str, folder: str = 'inbox', proxy_url: str = None,
                                          fallback_proxy_urls: Optional[List[str]] = None,
                                          preferred_id_mode: str = 'uid',
                                          account_record: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """使用 Outlook IMAP 下载邮件附件"""
    access_token = _get_access_token_imap_for_optional_account(
        client_id, refresh_token, proxy_url, fallback_proxy_urls, account_record,
    )
    if not access_token:
        return {
            'success': False,
            'error': build_error_payload(
                'IMAP_TOKEN_FAILED',
                '获取访问令牌失败',
                'IMAPError',
                401,
                ''
            )
        }

    connection = None
    try:
        with proxy_socket_context(proxy_url):
            connection = imaplib.IMAP4_SSL(IMAP_SERVER_NEW, IMAP_PORT, timeout=IMAP_TIMEOUT)
        auth_string = f"user={account}\1auth=Bearer {access_token}\1\1".encode('utf-8')
        connection.authenticate('XOAUTH2', lambda x: auth_string)

        selected_folder, _ = resolve_imap_folder(connection, 'outlook', folder, readonly=True)
        if not selected_folder:
            return {
                'success': False,
                'error': build_error_payload(
                    'IMAP_FOLDER_NOT_FOUND',
                    'IMAP 文件夹不存在或无权访问',
                    'IMAPFolderError',
                    400,
                    {'folder': folder}
                )
            }

        preferred_mode = str(preferred_id_mode or 'uid').strip().lower()
        if preferred_mode not in {'uid', 'sequence'}:
            preferred_mode = 'uid'
        status, msg_data, _fetch_mode, fetch_attempts = fetch_imap_message(
            connection,
            message_id,
            '(RFC822)',
            preferred_mode=preferred_mode,
        )
        if status != 'OK' or not msg_data:
            return {
                'success': False,
                'error': build_error_payload(
                    'ATTACHMENT_FETCH_FAILED',
                    '获取附件失败',
                    'IMAPFetchError',
                    502,
                    {'message_id': str(message_id), 'fetch_attempts': fetch_attempts[:10]}
                )
            }

        raw_email, _fetch_response_text = parse_imap_fetch_response(msg_data)
        if not raw_email:
            return {
                'success': False,
                'error': build_error_payload(
                    'ATTACHMENT_FETCH_FAILED',
                    '获取附件失败',
                    'IMAPFetchError',
                    502,
                    {'message_id': str(message_id), 'fetch_attempts': fetch_attempts[:10]}
                )
            }
        msg = email.message_from_bytes(raw_email)
        attachment = get_message_attachment_by_id(msg, attachment_id)
        if not attachment:
            return {
                'success': False,
                'error': build_error_payload(
                    'ATTACHMENT_NOT_FOUND',
                    '附件不存在',
                    'NotFoundError',
                    404,
                    {'attachment_id': attachment_id}
                )
            }

        return {
            'success': True,
            'filename': attachment.get('name', 'attachment'),
            'content_type': attachment.get('content_type', 'application/octet-stream'),
            'content': attachment.get('content', b''),
        }
    except ImapMessageIdentityError as exc:
        return imap_identity_error_result(exc)
    except Exception as exc:
        return {
            'success': False,
            'error': build_error_payload(
                'ATTACHMENT_FETCH_FAILED',
                '获取附件失败',
                type(exc).__name__,
                500,
                str(exc)
            )
        }
    finally:
        if connection:
            try:
                connection.logout()
            except Exception:
                pass


def download_email_attachment_imap_generic_result(email_addr: str, imap_password: str, imap_host: str,
                                                  imap_port: int = 993, message_id: str = '',
                                                  attachment_id: str = '', folder: str = 'inbox',
                                                  provider: str = 'custom', proxy_url: str = '',
                                                  preferred_id_mode: str = 'uid') -> Dict[str, Any]:
    """使用通用 IMAP 下载邮件附件"""
    if not message_id or not attachment_id:
        return {'success': False, 'error': build_error_payload('ATTACHMENT_INVALID', '附件参数不完整', 'ValidationError', 400, '')}

    mail = None
    try:
        mail = create_imap_connection(imap_host, imap_port, proxy_url)
        try:
            mail.login(email_addr, imap_password)
        except imaplib.IMAP4.error as exc:
            return {
                'success': False,
                'error': build_error_payload(
                    'IMAP_AUTH_FAILED',
                    normalize_imap_auth_error(provider, imap_host, str(exc)),
                    'IMAPAuthError',
                    401,
                    ''
                )
            }

        send_imap_id(mail, provider, imap_host)
        selected, folder_diagnostics = resolve_imap_folder(mail, provider, folder, readonly=True)
        if not selected:
            blocked_error = get_imap_access_block_error(provider, folder, folder_diagnostics)
            if blocked_error:
                return {
                    'success': False,
                    'error': blocked_error
                }
            return {
                'success': False,
                'error': build_error_payload(
                    'IMAP_FOLDER_NOT_FOUND',
                    'IMAP 文件夹不存在或无权访问',
                    'IMAPFolderError',
                    400,
                    {
                        'provider': provider,
                        'folder': folder,
                        **folder_diagnostics,
                    }
                )
            }

        status, msg_data, _fetch_mode, fetch_attempts = fetch_imap_message(
            mail, str(message_id), '(RFC822)', preferred_mode=preferred_id_mode
        )
        if status != 'OK' or not msg_data:
            return {
                'success': False,
                'error': build_error_payload(
                    'ATTACHMENT_FETCH_FAILED',
                    '获取附件失败',
                    'IMAPFetchError',
                    502,
                    {
                        'provider': provider,
                        'folder': selected,
                        'message_id': str(message_id),
                        'fetch_attempts': fetch_attempts[:10],
                    }
                )
            }

        raw_email = None
        for item in msg_data:
            if isinstance(item, tuple) and len(item) >= 2:
                raw_email = item[1]
                break
        if not raw_email:
            return {
                'success': False,
                'error': build_error_payload(
                    'ATTACHMENT_FETCH_FAILED',
                    '获取附件失败',
                    'IMAPFetchError',
                    502,
                    {
                        'provider': provider,
                        'folder': selected,
                        'message_id': str(message_id),
                    }
                )
            }

        msg = email.message_from_bytes(raw_email)
        attachment = get_message_attachment_by_id(msg, attachment_id)
        if not attachment:
            return {
                'success': False,
                'error': build_error_payload(
                    'ATTACHMENT_NOT_FOUND',
                    '附件不存在',
                    'NotFoundError',
                    404,
                    {'attachment_id': attachment_id}
                )
            }

        return {
            'success': True,
            'filename': attachment.get('name', 'attachment'),
            'content_type': attachment.get('content_type', 'application/octet-stream'),
            'content': attachment.get('content', b''),
        }
    except ImapMessageIdentityError as exc:
        return imap_identity_error_result(exc)
    except Exception as exc:
        return {
            'success': False,
            'error': build_error_payload(
                'IMAP_CONNECT_FAILED',
                sanitize_error_details(str(exc)) or 'IMAP 连接失败',
                'IMAPConnectError',
                502,
                ''
            )
        }
    finally:
        if mail:
            try:
                mail.logout()
            except Exception:
                pass


def parse_email_datetime(value: str) -> Optional[datetime]:
    """兼容旧共享全局名，实际实现位于 outlook_web.mail_datetime。"""
    return parse_mail_datetime(value)


def login_required(f):
    """登录验证装饰器"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not is_web_login_session_valid():
            if session.get('logged_in'):
                clear_web_login_session()
            if request.is_json or request.path.startswith('/api/'):
                return jsonify({'success': False, 'error': '请先登录', 'need_login': True}), 401
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    decorated_function._requires_login = True
    return decorated_function


def normalize_api_key(value: Any) -> str:
    """规范化 API Key，确保比较输入为稳定字符串。"""
    return str(value or '').strip()


def api_key_required(f):
    """API Key 验证装饰器（用于对外 API）"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        # 从 Header 或查询参数获取 API Key
        api_key = normalize_api_key(
            request.headers.get('X-API-Key')
            or request.args.get('api_key')
            or request.args.get('apikey')
        )
        if not api_key:
            return jsonify({'success': False, 'error': '缺少 API Key，请通过 Header X-API-Key 或查询参数 api_key 提供'}), 401

        # 验证 API Key
        stored_key = normalize_api_key(get_external_api_key())
        if not stored_key:
            return jsonify({'success': False, 'error': '未配置对外 API Key，请在系统设置中配置'}), 403

        if not secrets.compare_digest(api_key, stored_key):
            return jsonify({'success': False, 'error': 'API Key 无效'}), 401

        return f(*args, **kwargs)
    decorated_function._requires_api_key = True
    return decorated_function


def api_key_write_required(f):
    """API Key 写权限验证装饰器（只读权限时拒绝对外写操作）"""
    def permission_gate(*args, **kwargs):
        if get_external_api_key_permission() != 'readwrite':
            return jsonify({
                'success': False,
                'error': '当前对外 API Key 权限为只读（readonly），无权执行该写操作；'
                         '请在 Web 系统设置的「对外 API Key 权限」切换为读写（readwrite）后重试'
            }), 403
        return f(*args, **kwargs)

    decorated_function = api_key_required(permission_gate)
    decorated_function = wraps(f)(decorated_function)
    decorated_function._requires_api_key = True
    decorated_function._requires_api_key_write = True
    return decorated_function


def assert_endpoint_protection(endpoint: str, protection_attr: str, protection_name: str):
    """确保动态替换后的 endpoint 仍然保留必须的鉴权保护。"""
    view_func = app.view_functions.get(endpoint)
    if view_func is None:
        raise RuntimeError(f'Endpoint 未注册: {endpoint}')
    if not getattr(view_func, protection_attr, False):
        raise RuntimeError(f'Endpoint {endpoint} 缺少 {protection_name} 保护')


# ==================== Flask 路由 ====================
