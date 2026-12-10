"""SQLite by default, with a PostgreSQL adapter for the application's SQL."""

import os
import re
import sqlite3
from contextlib import contextmanager


_SQL_LITERAL = r"'(?:[^']|'')*'|\"(?:[^\"]|\"\")*\""
_BIND_MARKER = re.compile(_SQL_LITERAL + r'|\?|(?<!:):[a-zA-Z_]\w*')
_LIKE_OPERATOR = re.compile(_SQL_LITERAL + r'|\bLIKE\b', re.IGNORECASE)
_IGNORE = re.compile(r'^\s*INSERT OR IGNORE\s+INTO\b', re.IGNORECASE)
_NOCASE = re.compile(r'([\w.]+)\s+COLLATE\s+NOCASE\b', re.IGNORECASE)
_COLUMN_TYPE = re.compile(r'((?:[(,]|\bADD COLUMN)\s*\w+\s+)(INTEGER|TIMESTAMP|REAL)\b', re.IGNORECASE)
_POSTGRES_TYPES = {'INTEGER': 'BIGINT', 'TIMESTAMP': 'TEXT', 'REAL': 'DOUBLE PRECISION'}
_CREATE_TRIGGER = re.compile(
    r'^CREATE TRIGGER IF NOT EXISTS (?P<name>\w+) (?P<action>.*?) ON (?P<table>\w+)'
    r'(?:\s+WHEN (?P<when>.+?))?\s+BEGIN\s+(?P<body>.+)\s+END$',
    re.IGNORECASE | re.DOTALL,
)
_UTC_NOW = "to_char(statement_timestamp() AT TIME ZONE 'UTC', 'YYYY-MM-DD HH24:MI:SS')"
_WRITE_LOCK = "SELECT pg_advisory_xact_lock(518238171, hashtext(current_schema()))"

SETTING_UPSERT_SQL = '''
    INSERT INTO settings (key, value, updated_at)
    VALUES (?, ?, CURRENT_TIMESTAMP)
    ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
'''


def postgres_configured():
    return bool(os.getenv('OUTLOOKEMAIL_DATABASE_URL', '').strip())


def connect_database(path, *, timeout=5, busy_timeout=None, rows=True):
    url = os.getenv('OUTLOOKEMAIL_DATABASE_URL', '').strip()
    if not url:
        db = sqlite3.connect(path, timeout=timeout)
        db.execute('PRAGMA foreign_keys = ON')
        if busy_timeout is not None:
            db.execute(f'PRAGMA busy_timeout = {int(busy_timeout)}')
        if rows:
            db.row_factory = sqlite3.Row
        return db

    if not url.startswith(('postgresql://', 'postgres://')):
        raise ValueError('OUTLOOKEMAIL_DATABASE_URL must be a PostgreSQL URI (postgresql:// or postgres://)')
    try:
        import psycopg
    except ImportError:
        raise RuntimeError('Install requirements-postgres.txt to enable OUTLOOKEMAIL_DATABASE_URL') from None

    try:
        connection = psycopg.connect(url, connect_timeout=int(timeout), cursor_factory=psycopg.ClientCursor)
    except (psycopg.Error, ValueError):
        raise RuntimeError('Could not connect to PostgreSQL. Check OUTLOOKEMAIL_DATABASE_URL and server access.') from None
    return _PostgresConnection(connection, psycopg, rows)


def is_postgres(db):
    return isinstance(db, (_PostgresConnection, _PostgresCursor))


def table_info(db, table):
    """Read column metadata with the name and nullability fields used by migrations."""
    if is_postgres(db):
        return db.execute('''
            SELECT ordinal_position - 1 AS cid, column_name AS name, data_type AS type,
                   CASE WHEN is_nullable = 'NO' THEN 1 ELSE 0 END AS "notnull"
            FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = ?
            ORDER BY ordinal_position
        ''', (table,)).fetchall()
    return db.execute(f'PRAGMA table_info("{table}")').fetchall()


def insert_id(db, query, params):
    """Return the generated id, or None when a duplicate insert is ignored."""
    if is_postgres(db):
        row = db.execute(query.rstrip().rstrip(';') + ' RETURNING id', params).fetchone()
        return row[0] if row else None
    cursor = db.execute(query, params)
    return cursor.lastrowid if cursor.rowcount else None


@contextmanager
def recoverable_write(db):
    """Isolate an expected per-row failure while the caller keeps the batch transaction."""
    if not is_postgres(db):
        yield
        return
    db.execute('SAVEPOINT recoverable_write')
    try:
        yield
    except Exception:
        db.execute('ROLLBACK TO SAVEPOINT recoverable_write')
        raise
    finally:
        db.execute('RELEASE SAVEPOINT recoverable_write')


class _Row(tuple):
    """Support both positional access and dict(row), like sqlite3.Row."""

    def __new__(cls, values, columns):
        row = super().__new__(cls, values)
        row._columns = columns
        return row

    def keys(self):
        return list(self._columns)

    def __getitem__(self, key):
        if isinstance(key, str):
            try:
                key = self._columns.index(key)
            except ValueError:
                raise IndexError('No item with that key') from None
        return super().__getitem__(key)


def _row_factory(cursor):
    columns = tuple(column.name for column in cursor.description or ())
    return lambda values: _Row(values, columns)


def _bind_pg_params(query):
    def replace(token):
        if token[0] == '?':
            return '%s'
        if token[0].startswith(':'):
            return f'%({token[0][1:]})s'
        return token[0]

    return _BIND_MARKER.sub(replace, query.replace('%', '%%'))


def _postgres_query(query):
    query = query.strip().rstrip(';')
    if _IGNORE.match(query):
        query = _IGNORE.sub('INSERT INTO', query, count=1)
        returning = re.search(r'\s+RETURNING\s', query, flags=re.IGNORECASE)
        position = returning.start() if returning else len(query)
        query = query[:position] + ' ON CONFLICT DO NOTHING' + query[position:]

    if query.upper().startswith(('CREATE TABLE ', 'ALTER TABLE ')):
        # Existing Python code consumes SQLite timestamps as ISO strings and REAL as 64-bit floats.
        query = re.sub(r'\bid INTEGER PRIMARY KEY(?: AUTOINCREMENT)?\b',
                       'id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY', query, flags=re.IGNORECASE)
        query = _COLUMN_TYPE.sub(lambda column: column[1] + _POSTGRES_TYPES[column[2].upper()], query)
        query = re.sub(r'\s+COLLATE\s+NOCASE\b', '', query, flags=re.IGNORECASE)
    else:
        query = _NOCASE.sub(r'LOWER(\1)', query)
        query = _LIKE_OPERATOR.sub(lambda token: 'ILIKE' if token[0].upper() == 'LIKE' else token[0], query)

    query = re.sub(r'\bCURRENT_TIMESTAMP\b', _UTC_NOW, query, flags=re.IGNORECASE)
    query = query.replace("datetime('now', '-6 months')", "to_char((statement_timestamp() AT TIME ZONE 'UTC') - interval '6 months', 'YYYY-MM-DD HH24:MI:SS')")
    return query


def _postgres_trigger(query):
    trigger = _CREATE_TRIGGER.fullmatch(query)
    if trigger is None:
        raise ValueError('Unsupported application trigger definition')
    name, action, table, when, body = (trigger[key] for key in ('name', 'action', 'table', 'when', 'body'))
    body = re.sub(r"SELECT RAISE\(ABORT, ('[^']*')\)",
                  r"RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = \1", body)
    if body.startswith('INSERT OR REPLACE INTO forwarding_account_boundaries'):
        body = body.replace('INSERT OR REPLACE INTO', 'INSERT INTO', 1)
        body = body.replace("(julianday('now')-2440587.5)*86400.0", 'extract(epoch from clock_timestamp())')
        body = body.rstrip().rstrip(';') + ' ON CONFLICT(account_id) DO UPDATE SET changed_at=excluded.changed_at;'
    if when:
        when = when.replace(' IS NOT NEW.', ' IS DISTINCT FROM NEW.')
        body = f'IF {when} THEN\n{body}\nEND IF;'
    result = 'OLD' if action.upper().endswith('DELETE') else 'NEW'
    return (
        f'CREATE OR REPLACE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$\n'
        f'BEGIN\n{body}\nRETURN {result};\nEND;\n$$',
        f'CREATE OR REPLACE TRIGGER {name} {action} ON {table} '
        f'FOR EACH ROW EXECUTE FUNCTION {name}()',
    )


class _PostgresConnection:
    def __init__(self, connection, driver, rows):
        self._connection = connection
        self._driver = driver
        self.row_factory = sqlite3.Row if rows else None

    def cursor(self):
        factory = _row_factory if self.row_factory else self._driver.rows.tuple_row
        return _PostgresCursor(self._connection.cursor(row_factory=factory), self._driver)

    def execute(self, query, params=()):
        return self.cursor().execute(query, params)

    def executemany(self, query, params):
        return self.cursor().executemany(query, params)

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type is not None:
            self.rollback()
            return
        try:
            self.commit()
        except Exception:
            self.rollback()
            raise


class _PostgresCursor:
    def __init__(self, cursor, driver):
        self._cursor = cursor
        self._driver = driver

    def execute(self, query, params=()):
        query = _postgres_query(query)
        try:
            if query.upper() == 'BEGIN IMMEDIATE':
                self._cursor.execute(_WRITE_LOCK)
            elif query.upper().startswith('CREATE TRIGGER '):
                for statement in _postgres_trigger(query):
                    self._cursor.execute(statement)
            else:
                self._cursor.execute(_bind_pg_params(query) if params else query, params or None)
        except self._driver.IntegrityError as exc:
            # Existing callers translate SQLite integrity errors into domain/API errors.
            raise sqlite3.IntegrityError(exc.diag.message_primary) from None
        return self

    def executemany(self, query, params):
        try:
            self._cursor.executemany(_bind_pg_params(_postgres_query(query)), params)
        except self._driver.IntegrityError as exc:
            raise sqlite3.IntegrityError(exc.diag.message_primary) from None
        return self

    @property
    def rowcount(self):
        return self._cursor.rowcount

    def fetchone(self):
        return self._cursor.fetchone()

    def fetchall(self):
        return self._cursor.fetchall()

    def __iter__(self):
        return iter(self._cursor)
