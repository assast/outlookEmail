"""Mail list responses must stay bound to the mailbox that requested them (issue #126)."""

import subprocess
from pathlib import Path


ROOT_DIR = Path(__file__).resolve().parents[1]
CORE_JS = (ROOT_DIR / 'static' / 'js' / 'index' / '01-core.js').read_text(encoding='utf-8')
EMAILS_JS = (ROOT_DIR / 'static' / 'js' / 'index' / '05-emails.js').read_text(encoding='utf-8')

PRELUDE = """
const assert = require('node:assert/strict');
function noop() {}
function fakeElement() {
    return {
        innerHTML: '', textContent: '', title: '', hidden: false, disabled: false,
        style: {}, dataset: {},
        classList: { add: noop, remove: noop, toggle: noop, toggleAttribute: noop, contains: () => false },
        appendChild: noop, append: noop, remove: noop,
        setAttribute: noop, removeAttribute: noop,
        querySelector: () => null, querySelectorAll: () => [],
        addEventListener: noop,
    };
}
const fakeElements = {};
global.window = {
    setTimeout: () => 0,
    clearTimeout: noop,
    requestAnimationFrame: (callback) => callback(),
    addEventListener: noop,
    fetch: () => {},
    location: { href: '' },
};
global.document = {
    getElementById: (id) => fakeElements[id] || (fakeElements[id] = fakeElement()),
    querySelector: () => fakeElement(),
    querySelectorAll: () => [],
    createElement: () => fakeElement(),
    addEventListener: noop,
    body: fakeElement(),
};
global.localStorage = { getItem: () => null, setItem: noop, removeItem: noop };
global.navigator = {};
"""

STUBS = """
renderEmailList = noop;
updateEmailListHeader = noop;
scheduleEmailListLoadCheck = noop;
hideNewMailNotice = noop;
setMailSyncStatus = noop;
setEmailListLoadingState = noop;
updateEmailBatchActionBar = noop;
showToast = noop;
showEmailFetchErrorModal = noop;
showBackgroundMailFetchErrorModal = noop;
handleApiError = noop;
renderEmptyStateMarkup = () => '<empty>';
scheduleNewEmailHighlightClear = noop;
markNewlySyncedEmailRows = noop;
collectNewlySyncedEmailRows = (data, merged) => merged.newEmails;
announceNewlySyncedEmailRows = noop;
updateGraphSendMailAvailability = noop;
updateMobileContext = noop;
closeMobilePanels = noop;
closeNavbarActionsMenu = noop;
isNormalMailLocalRetentionEnabled = () => false;
isNormalMailboxListRequest = () => true;
getRemoteMailboxMethodFallback = () => 'graph';
getEmailListCacheEntry = () => null;
getNextEmailSkipFromCache = () => 0;
showMobileEmailDetail = noop;
"""


def run_node(tmp_path, body):
    script_path = tmp_path / 'mail-list-isolation.js'
    script_path.write_text(PRELUDE + CORE_JS + '\n' + EMAILS_JS + '\n' + STUBS + body, encoding='utf-8')
    result = subprocess.run(['node', str(script_path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr or result.stdout


def test_stale_account_remote_fetch_is_ignored(tmp_path):
    run_node(tmp_path, """
(async () => {
    let resolveFetch;
    fetchWithTimeout = () => new Promise(resolve => { resolveFetch = resolve; });
    const rendered = [];
    renderEmailList = (emails) => rendered.push(emails);
    let cachedKey = null;
    cacheEmailListResponse = (cacheKey) => { cachedKey = cacheKey; };

    currentAccount = 'b@example.com';
    currentFolder = 'all';
    emailListRequestSeq = 2;
    currentEmails = [{ id: 'b-mail' }];
    currentMethod = 'graph';

    const stalePromise = fetchRemoteEmails('a@example.com', 'a@example.com_all', {
        folder: 'all',
        context: { account: 'a@example.com', folder: 'all', requestId: 1 },
    });
    resolveFetch({
        json: async () => ({
            success: true, emails: [{ id: 'a-mail' }], has_more: false, request_method: 'graph',
        }),
    });
    const staleData = await stalePromise;
    assert.equal(staleData.success, true);
    assert.deepEqual(currentEmails, [{ id: 'b-mail' }]);
    assert.equal(cachedKey, null);
    assert.equal(rendered.length, 0);

    let resolveCurrent;
    fetchWithTimeout = () => new Promise(resolve => { resolveCurrent = resolve; });
    const currentPromise = fetchRemoteEmails('b@example.com', 'b@example.com_all', {
        folder: 'all',
        context: { account: 'b@example.com', folder: 'all', requestId: 2 },
    });
    resolveCurrent({
        json: async () => ({
            success: true, emails: [{ id: 'b-new-mail' }], has_more: false, request_method: 'graph',
        }),
    });
    await currentPromise;
    assert.deepEqual(currentEmails, [{ id: 'b-new-mail' }]);
    assert.equal(rendered.length, 1);
    console.log('ok');
})();
""")


def test_switching_account_ignores_previous_load_emails_response(tmp_path):
    run_node(tmp_path, """
(async () => {
    const pendingFetches = [];
    fetchWithTimeout = (url) => new Promise(resolve => { pendingFetches.push({ url, resolve }); });
    const rendered = [];
    renderEmailList = (emails) => rendered.push(emails);

    currentAccount = 'a@example.com';
    currentFolder = 'all';
    currentEmails = [];
    const loadA = loadEmails('a@example.com');
    await new Promise(resolve => setImmediate(resolve));

    currentAccount = 'b@example.com';
    currentFolder = 'all';
    beginMailboxListContextChange();
    assert.deepEqual(currentEmails, []);
    assert.equal(pendingNewMailSyncs.size, 0);
    assert.equal(backgroundMailboxSyncs.size, 0);
    const loadB = loadEmails('b@example.com');
    await new Promise(resolve => setImmediate(resolve));

    assert.equal(pendingFetches.length, 2);
    pendingFetches[1].resolve({
        json: async () => ({
            success: true, emails: [{ id: 'b-mail' }], has_more: false, request_method: 'graph',
        }),
    });
    await loadB;
    assert.deepEqual(currentEmails, [{ id: 'b-mail' }]);

    pendingFetches[0].resolve({
        json: async () => ({
            success: true, emails: [{ id: 'a-mail' }], has_more: false, request_method: 'graph',
        }),
    });
    await loadA;
    assert.deepEqual(currentEmails, [{ id: 'b-mail' }]);
    assert.equal(rendered.some(rows => rows.some(row => row.id === 'a-mail')), false);
    console.log('ok');
})();
""")


def test_load_more_and_pending_sync_ignore_previous_account_context(tmp_path):
    run_node(tmp_path, """
(async () => {
    let resolveLoadMore;
    fetchWithTimeout = () => new Promise(resolve => { resolveLoadMore = resolve; });
    const rendered = [];
    renderEmailList = (emails) => rendered.push(emails);

    currentAccount = 'a@example.com';
    currentFolder = 'inbox';
    currentMethod = 'imap';
    currentEmails = [{ id: 'a-old' }];
    currentSkip = 1;
    hasMoreEmails = true;
    emailListRequestSeq = 5;
    const loadMorePromise = loadMoreEmails();

    currentAccount = 'b@example.com';
    currentFolder = 'all';
    beginMailboxListContextChange();
    currentEmails = [{ id: 'b-mail' }];
    hasMoreEmails = true;

    resolveLoadMore({
        json: async () => ({
            success: true, emails: [{ id: 'a-next' }], has_more: true, method: 'IMAP',
        }),
    });
    await loadMorePromise;
    assert.deepEqual(currentEmails, [{ id: 'b-mail' }]);
    assert.equal(isLoadingMore, false);

    pendingNewMailSyncs.set('a@example.com_inbox', {
        cacheKey: 'a@example.com_inbox',
        options: { folder: 'inbox' },
        context: { account: 'a@example.com', folder: 'inbox', requestId: 5 },
        data: { emails: [{ id: 'a-new' }] },
    });
    assert.equal(applyPendingNewMailSync('a@example.com_inbox'), false);
    assert.deepEqual(currentEmails, [{ id: 'b-mail' }]);
    assert.equal(pendingNewMailSyncs.has('a@example.com_inbox'), false);
    console.log('ok');
})();
""")
