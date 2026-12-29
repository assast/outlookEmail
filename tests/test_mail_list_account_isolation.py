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


DETAIL_SETUP = """
const pending = [], rendered = [], read = [];
currentAccount = 'box@example.com';
currentFolder = 'all';
currentEmails = [
    {id: '1', folder: 'inbox', id_mode: 'uid', is_read: false},
    {id: '2', folder: 'junkemail', id_mode: 'uid', is_read: false},
];
updateTrustToggleState = syncRemoteImageToggle = resetRemoteImagesAllowance = noop;
renderEmailDetail = email => rendered.push(email.subject);
requestMarkEmailsAsRead = items => read.push(...items);
fetchWithTimeout = (url, opts) => new Promise((resolve, reject) => {
    pending.push({url, signal: opts.signal, reject, send(id, subject) {
        resolve({json: async () => ({success:true, email:{id, subject}})});
    }});
});
"""


def test_late_detail_cannot_replace_selection_or_mark_old_message_read(tmp_path):
    run_node(tmp_path, DETAIL_SETUP + """
(async () => {
    const first = selectEmail('1', 0);
    const second = selectEmail('2', 1);
    pending[1].send('2', 'B');
    await second;
    pending[0].send('1', 'A');
    await first;
    assert.equal(currentEmailDetail.subject, 'B');
    assert.deepEqual(rendered, ['B']);
    assert.deepEqual(read, [{id: '2', folder: 'junkemail', id_mode: 'uid'}]);
    assert.equal(pending[0].signal.aborted, true);
})();
""")


def test_detail_rejects_stale_error_and_mailbox_switch_even_after_switch_back(tmp_path):
    run_node(tmp_path, DETAIL_SETUP + """
(async () => {
    const first = selectEmail('1', 0);
    const second = selectEmail('2', 1);
    pending[1].send('2', 'B');
    await second;
    const pane = document.getElementById('emailDetail');
    pane.innerHTML = 'B';
    pending[0].reject(new Error('stale'));
    await first;
    assert.equal(pane.innerHTML, 'B');
    const next = selectEmail('1', 0);
    assert.equal(currentEmailDetail, null);
    beginMailboxListContextChange();
    currentAccount = 'another@example.com';
    beginMailboxListContextChange();
    currentAccount = 'box@example.com';
    pending[2].send('1', 'old inbox');
    await next;
    assert.deepEqual(rendered, ['B']);
})();
""")


def test_same_id_in_two_folders_and_selection_changed_while_confirming(tmp_path):
    run_node(tmp_path, DETAIL_SETUP + """
(async () => {
    currentEmails[1].id = '1';
    const selected = selectEmail('1', 1);
    assert.match(pending[0].url, /folder=junkemail/);
    pending[0].send('1', 'junk');
    await selected;
    assert.equal(currentEmailDetail.folder, 'junkemail');
    const deleted = [];
    deleteEmails = items => deleted.push(items);
    let confirm;
    showConfirmModal = message => {
        assert.match(message, /box@example.com/);
        assert.match(message, /junk/);
        return new Promise(resolve => {confirm = resolve;});
    };
    const deletion = confirmDeleteCurrentEmail();
    const other = selectEmail('1', 0);
    pending[1].send('1', 'inbox');
    await other;
    confirm(true);
    await deletion;
    assert.equal(deleted.length, 0);
    assert.equal(currentEmailDetail.subject, 'inbox');
})();
""")


def test_temp_detail_and_mobile_back_invalidate_pending_request(tmp_path):
    temp_js = (ROOT_DIR / 'static/js/index/03-temp-emails.js').read_text(encoding='utf-8')
    run_node(tmp_path, temp_js + DETAIL_SETUP + """
(async () => {
    isTempEmailGroup = true;
    currentMethod = 'gptmail';
    global.fetch = (url, opts = {}) => fetchWithTimeout(url, opts);
    isMobileLayout = () => true;
    const first = getTempEmailDetail('1', 0);
    const second = getTempEmailDetail('2', 1);
    pending[1].send('2', 'second');
    await second;
    pending[0].send('1', 'first');
    await first;
    assert.deepEqual(rendered, ['second']);
    const third = getTempEmailDetail('1', 0);
    showEmailList();
    pending[2].send('1', 'closed');
    await third;
    assert.deepEqual(rendered, ['second']);
})();
""")


def test_read_and_delete_results_stay_with_the_original_account_and_folder(tmp_path):
    run_node(tmp_path, """
(async () => {
    currentAccount = 'one@example.com';
    currentFolder = 'all';
    currentEmails = [
        {id: '7', folder: 'inbox', id_mode: 'uid', is_read: false},
        {id: '7', folder: 'junkemail', id_mode: 'uid', is_read: false},
    ];
    const firstPage = currentEmails;
    emailListCache['one@example.com_all'] = {emails: firstPage};
    const readResponse = {json: async () => ({success: true, updated_ids:['7']})};
    global.fetch = async () => readResponse;
    await requestMarkEmailsAsRead([firstPage[1]], {silent: true});
    assert.deepEqual(firstPage.map(m => m.is_read), [false, true]);

    const pending = [];
    global.fetch = () => new Promise(resolve => pending.push(resolve));
    const reading = requestMarkEmailsAsRead([firstPage[0]], {silent: true});
    const deleting = deleteEmails([firstPage[1]]);
    currentAccount = 'two@example.com';
    beginMailboxListContextChange();
    currentEmails = [{id:'7', folder:'inbox', id_mode:'uid', is_read:false}];
    pending[0](readResponse);
    pending[1]({json: async () => ({success:true, deleted_ids:['7']})});
    await Promise.all([reading, deleting]);
    assert.equal(currentEmails.length, 1);
    assert.equal(currentEmails[0].is_read, false);
    assert.deepEqual(emailListCache['one@example.com_all'].emails.map(m => m.folder), ['inbox']);
})();
""")


def test_old_pagination_cannot_block_or_clear_new_mailbox_pagination(tmp_path):
    run_node(tmp_path, """
(async () => {
    const pending = [];
    fetchWithTimeout = () => new Promise(resolve => pending.push(resolve));
    currentAccount = 'a@example.com';
    hasMoreEmails = true;
    const first = loadMoreEmails();
    currentAccount = 'b@example.com';
    beginMailboxListContextChange();
    hasMoreEmails = true;
    const second = loadMoreEmails();
    assert.equal(pending.length, 2);
    const page = {json: async () => ({success:true, emails: [], has_more:false})};
    pending[0](page);
    await first;
    assert.equal(isLoadingMore, true);
    pending[1](page);
    await second;
    assert.equal(isLoadingMore, false);
})();
""")


def test_partial_action_uses_folder_and_id_mode_in_success_receipts(tmp_path):
    run_node(tmp_path, """
(async () => {
    currentAccount = 'test@example.com';
    currentFolder = 'all';
    currentEmails = [
        {id:'7', folder:'inbox', id_mode:'uid', is_read:false},
        {id:'7', folder:'junkemail', id_mode:'uid', is_read:false},
        {id:'7', folder:'inbox', id_mode:'graph', is_read:false},
    ];
    const cache = emailListCache[currentAccount + '_all'] = {emails:currentEmails.map(m => ({...m}))};
    selectedEmailIds = new Set(currentEmails.map(m => getEmailMessageStableKey(m)));
    const partial = {success:false, success_count:1, failed_count:2, updated_ids:['7'],
        deleted_ids:['7'], successful_items:[{id:'7', folder:'inbox', id_mode:'uid'}]};
    global.fetch = async () => ({json:async () => partial});
    await requestMarkEmailsAsRead(currentEmails, {silent:true});
    for (const rows of [currentEmails, cache.emails]) {
        assert.deepEqual(rows.map(m => m.is_read), [true, false, false]);
    }
    await deleteEmails(currentEmails);
    for (const rows of [currentEmails, cache.emails, getSelectedEmailItems()]) {
        assert.deepEqual(rows.map(m => [m.folder,m.id_mode]), [['junkemail','uid'],['inbox','graph']]);
    }
})();
""")


def test_ambiguous_legacy_partial_result_reloads_without_guessing(tmp_path):
    run_node(tmp_path, """
(async () => {
    currentAccount = 'test@example.com';
    currentFolder = 'all';
    currentEmails = [
        {id:'7', folder:'inbox', id_mode:'uid', is_read:false},
        {id:'7', folder:'junkemail', id_mode:'uid', is_read:false},
    ];
    const reloads = [];
    loadEmails = async (email, force) => reloads.push([email,force]);
    global.fetch = async () => ({json:async () => ({success:false,success_count:1,failed_count:1,
        deleted_ids:['7'], updated_ids:['7']})});
    await requestMarkEmailsAsRead(currentEmails, {silent:true});
    assert.deepEqual(currentEmails.map(m=>m.is_read), [false,false]);
    await deleteEmails(currentEmails);
    assert.equal(currentEmails.length, 2);
    assert.deepEqual(reloads, [[currentAccount,true],[currentAccount,true]]);
})();
""")
