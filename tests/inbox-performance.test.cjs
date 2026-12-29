// 使用项目 Python 环境和 Playwright 运行 node --test tests/inbox-performance.test.cjs。
const assert = require('node:assert/strict');
const { test } = require('node:test');
const { execFileSync } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const playwright = require('playwright');

const root = path.resolve(__dirname, '..');
const origin = 'https://inbox.test';

async function openInbox(t) {
    const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'outlook-inbox-'));
    t.after(() => fs.rmSync(tmp, { recursive: true, force: true }));
    execFileSync(process.env.PYTHON || 'python3', ['-B', '-c', `
from pathlib import Path
import os
import web_outlook_app as web
out = Path(os.environ['OUTLOOK_EMAIL_HOME'])
with web.app.test_request_context('/'):
    web.establish_web_login_session()
    web.set_setting('show_project_management', 'true')
    out.joinpath('inbox.html').write_bytes(web.index().get_data())
    out.joinpath('index.css').write_bytes(web.bundled_index_css().get_data())
`], {cwd: root, env: {...process.env, DATABASE_PATH: path.join(tmp, 'test.db'),
        OUTLOOKEMAIL_DATABASE_URL: '', OUTLOOK_EMAIL_HOME: tmp, WERKZEUG_RUN_MAIN: 'false', SECRET_KEY: 'test-inbox'}});
    const browser = await playwright[process.env.BROWSER || 'chromium'].launch({
        executablePath: process.env.BROWSER_EXECUTABLE,
    });
    t.after(() => browser.close());
    const page = await browser.newPage();
    page.setDefaultTimeout(6000);
    const requests = [], errors = [];
    page.on('pageerror', e => errors.push(e.message));
    t.after(() => assert.deepEqual(errors, []));
    const accounts = Array.from({length: 410}, (_, i) => ({
        id: i + 1, email: 'mail' + (i + 1) + '@example.com', account_type: 'outlook',
        group_id: 1, sort_order: i + 1, created_at: '2026-01-01 12:00:00',
    }));
    await page.addInitScript(() => localStorage.setItem('outlook_last_group_id', '1'));
    await page.route('**/*', route => {
        const url = new URL(route.request().url());
        if (url.origin !== origin) return route.abort();
        const p = url.pathname;
        requests.push(p);
        if (['/', '/forwarding', '/refresh-strategy'].includes(p)) {
            return route.fulfill({path: path.join(tmp, 'inbox.html')});
        }
        if (p.startsWith('/static/')) return route.fulfill({path: path.join(root, p)});
        if (p === '/assets/index.css') return route.fulfill({path: path.join(tmp, 'index.css')});
        if (p.endsWith('.css')) return route.fulfill({contentType: 'text/css', body: ''});
        const data = {success: true, csrf_token: 'fixture', tags: [{id:1, name:'示例'}], projects: [], channels: [],
            rules: [], policies: [], mailboxes: [], accounts: [], settings: {enable_scheduled_refresh:'false', webdav_backup_cron:'0 3 * * *'}, version_status: {},
            strategy:{mode:'expiry',legacy_available:false,legacy_retired:true},
            emails:[{id:1, email:'temp@example.com', provider:'gptmail'}],
            groups: [{id: 1, name: '默认分组', level: 1, account_count: accounts.length},
                {id:2, name:'临时邮箱', is_system:1, level:1, account_count:1},
                {id:3, name:'第三组', level:1, account_count:1}]};
        if (p === '/api/accounts' || p === '/api/accounts/search') {
            const offset = Number(url.searchParams.get('offset'));
            const limit = Number(url.searchParams.get('limit'));
            data.accounts = accounts.slice(offset, offset + limit);
            data.total = accounts.length;
            data.has_more = offset + limit < data.total;
        }
        return route.fulfill({json: data});
    });
    await page.goto(origin);
    await page.waitForSelector('#accountList .account-item');
    return {page, requests};
}

test('翻页保留账号节点、选择和焦点，切换分组清空批量目标', async t => {
    const {page} = await openInbox(t);
    const result = await page.evaluate(async () => {
        const first = document.querySelector('#accountList .account-item');
        const box = first.querySelector('input');
        box.click();
        box.focus();
        await loadMoreAccounts();
        const after = [first.isConnected, box.checked, document.activeElement === box,
            getSelectedAccountIds(), document.querySelectorAll('#accountList .account-item').length];
        await loadMoreAccounts();
        toggleSelectAllAccounts();
        const all = getSelectedAccountIds().length;
        await loadAccountsByGroup(2);
        return [after, all, getSelectedAccountIds()];
    });
    assert.deepEqual(result, [[true, true, true, [1], 400], 410, []]);
});

test('首屏跳过敏感设置和管理脚本，首次加载失败可重试并复用', async t => {
    const {page, requests} = await openInbox(t);
    assert.ok(!requests.includes('/api/settings'));
    assert.ok(!requests.some(p => /\/1[1-6]-.*\.js$/.test(p)));
    assert.equal(await page.locator('#projectManagementModal').count(), 0);
    assert.equal(await page.evaluate(() => shouldShowProjectManagement()), true);
    await page.route('**/13-projects.js*', r => r.abort(), {times: 1});
    await page.evaluate(() => showProjectManagementModal());
    assert.equal(await page.locator('#projectManagementModal').count(), 0);
    await page.evaluate(() => Promise.all([showProjectManagementModal(), showProjectManagementModal()]));
    await page.waitForSelector('#projectManagementModal', {state: 'visible'});
    await page.evaluate(() => { hideProjectManagementModal(); showProjectManagementModal(); });
    assert.equal(requests.filter(p => p.endsWith('/13-projects.js')).length, 1);
    assert.equal(await page.locator('#projectManagementModal').count(), 1);
});

test('邮件增量渲染保留节点，同 ID 不同文件夹独立选择', async t => {
    const {page} = await openInbox(t);
    const result = await page.evaluate(() => {
        currentAccount = 'mail1@example.com';
        currentFolder = 'all';
        currentEmails = [{id:'7', folder:'inbox', id_mode:'uid', subject:'A'}];
        renderEmailList(currentEmails);
        const first = document.querySelector('.email-item');
        first.querySelector('.email-checkbox-wrapper').click();
        currentEmails.push({id:'7', folder:'junkemail', id_mode:'uid', subject:'B'});
        renderEmailList(currentEmails, 1);
        const second = document.querySelectorAll('.email-item')[1];
        return [first.isConnected, first.querySelector('input').checked, second.querySelector('input').checked,
            second.dataset.emailIndex, getSelectedEmailItems().map(item => item.subject)];
    });
    assert.deepEqual(result, [true, true, false, '1', ['A']]);
});

test('独立工作区直达、切换和浏览器返回', async t => {
    const {page} = await openInbox(t);
    await page.goto(origin + '/forwarding');
    await page.waitForSelector('#forwardingManagementView', {state:'visible'});
    await page.evaluate(() => showRefreshStrategyManagement());
    await page.waitForSelector('#refreshStrategyManagementView', {state:'visible'});
    await page.goBack();
    await page.waitForSelector('#forwardingManagementView', {state:'visible'});
    await page.waitForSelector('#refreshStrategyManagementView', {state:'hidden'});
    await page.goto(origin + '/refresh-strategy');
    await page.waitForSelector('#refreshStrategyManagementView', {state:'visible'});
});

test('临时邮箱加载期间、失败和恢复时不会沿用普通账号选择', async t => {
    const {page, requests} = await openInbox(t);
    const first = page.locator('#accountList .account-select-checkbox').first();
    await first.check();
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    await page.route('**/api/temp-emails', async route => {
        await gate;
        await route.fulfill({json:{success:false, error:'模拟失败'}});
    }, {times:1});
    await page.locator('.group-item[data-group-id="2"]').first().click();
    await page.waitForSelector('#accountList .loading');
    const pending = await page.evaluate(() => getSelectedAccountIds());
    release();
    await page.waitForSelector('#accountList .empty-state');
    const failed = await page.evaluate(async () => {
        showConfirmModal = async () => true;
        await deleteSelectedAccounts();
        await showBatchTagModal('add');
        return [getSelectedAccountIds(), document.getElementById('batchTagModal').classList.contains('show')];
    });
    assert.deepEqual([pending, ...failed], [[], [], false]);
    assert.equal(await page.locator('#batchActionBar').isVisible(), false);
    assert.ok(!requests.some(p => p.endsWith('batch-delete')));
    await page.evaluate(() => loadTempEmails(true));
    assert.equal(await first.isChecked(), false);
    await first.check();
    assert.deepEqual(await page.evaluate(() => getMainAccountBatchSelectionContext().selectedEmails),
        ['temp@example.com']);
});

test('删除确认和标签弹窗不能跨分组复用同号账号', async t => {
    const {page, requests} = await openInbox(t);
    await page.evaluate(async () => {
        const select = () => document.querySelector('#accountList .account-select-checkbox').click();
        select();
        await showBatchTagModal('add');
        let approve;
        showConfirmModal = () => new Promise(resolve => { approve = resolve; });
        const deletion = deleteSelectedAccounts();
        await selectGroup(2);
        select();
        approve(true);
        await deletion;
        document.getElementById('batchTagSelect').value = '1';
        await confirmBatchTag();
    });
    assert.deepEqual(requests.filter(p => /\/(?:accounts|temp-emails)\/(?:batch-delete|tags)$/.test(p)), []);
});

test('普通列表与搜索追加失败保留可见行、选择和重试入口', async t => {
    const {page} = await openInbox(t);
    for (const search of [false, true]) {
        if (search) await page.evaluate(async () => {
            document.getElementById('globalSearch').value = 'mail';
            await searchAccounts('mail');
        });
        const pattern = search ? '**/api/accounts/search?*' : '**/api/accounts?*';
        await page.locator('#accountList .account-select-checkbox').first().check();
        for (const fail of [r => r.fulfill({json:{success:false, error:'模拟失败'}}), r => r.abort()]) {
            await page.route(pattern, fail, {times:1});
            await page.evaluate(() => loadMoreAccounts());
            assert.equal(await page.locator('#accountList .account-item').count(), 200);
            assert.deepEqual(await page.evaluate(() => getSelectedAccountIds()), [1]);
            assert.equal(await page.locator('#accountPaginationFooter button').isEnabled(), true);
        }
        await page.evaluate(() => loadMoreAccounts());
        assert.equal(await page.locator('#accountList .account-item').count(), 400);
        assert.deepEqual(await page.evaluate(() => getSelectedAccountIds()), [1]);
    }
});

test('滚动后切组，首页完成之前不能用上一组的偏移量追加', async t => {
    const {page} = await openInbox(t);
    const offsets = [];
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    await page.route('**/api/accounts?*', async route => {
        const offset = Number(new URL(route.request().url()).searchParams.get('offset'));
        offsets.push(offset);
        if (!offset) await gate;
        await route.fulfill({json:{success:true, total:1, has_more:false,
            accounts:offset ? [] : [{id:501, group_id:3, email:'new@example.com'}]}});
    });
    await page.locator('#accountList').evaluate(el => { el.scrollTop = 780; });
    const started = page.waitForRequest(r => r.url().includes('/api/accounts?'));
    await page.locator('.group-item[data-group-id="3"]').first().click();
    await started;
    await page.evaluate(() => {
        document.getElementById('accountList').dispatchEvent(new Event('scroll'));
    });
    release();
    await page.waitForSelector('#accountList .account-item');
    assert.deepEqual(offsets, [0]);
    assert.deepEqual(await page.evaluate(() => currentAccountListSource.map(row => row.id)), [501]);
});

test('单账号首次加入自动授权，脚本失败可重试且不依赖先打开上传窗口', async t => {
    const {page, requests} = await openInbox(t);
    const clickAction = async () => {
        await page.locator('#accountList [data-account-menu-toggle]').first().click();
        await page.locator('#accountList [data-account-action="outlookAutoAuth"]').first().click();
    };
    await page.route('**/12-outlook-upload-accounts.js*', r => r.abort(), {times:1});
    await clickAction();
    await page.waitForFunction(() => document.getElementById('toast').textContent.includes('加载失败'));
    const submitted = page.waitForResponse(r => r.url().endsWith('/outlook-auto-auth'));
    await clickAction();
    assert.equal((await submitted).request().method(), 'POST');
    assert.deepEqual(requests.filter(p => p.endsWith('/outlook-auto-auth')), ['/api/accounts/1/outlook-auto-auth']);
    assert.equal(await page.locator('#outlookUploadAccountsModal').isVisible(), false);
});

test('首次打开通用设置正确锁定已退役的刷新策略，读取失败保持只读', async t => {
    const {page, requests} = await openInbox(t);
    await page.evaluate(() => showSettingsModal());
    assert.equal(requests.filter(p => p === '/api/refresh-strategy').length, 1);
    const enabled = page.locator('#enableScheduledRefresh');
    assert.equal(await enabled.isDisabled(), true);
    assert.equal(await page.locator('#refreshIntervalDays').isDisabled(), true);
    assert.match(await page.locator('#legacyRefreshStrategyStatus').textContent(), /永久关闭/);
    await page.route('**/api/refresh-strategy', r => r.fulfill({json:{success:true,
        strategy:{mode:'legacy',legacy_available:true}}}), {times:1});
    await page.evaluate(() => showSettingsModal());
    assert.equal(await enabled.isEnabled(), true);
    await page.route('**/api/refresh-strategy', r => r.abort(), {times:1});
    await page.evaluate(() => showSettingsModal());
    assert.equal(await enabled.isDisabled(), true);
    assert.equal(await page.locator('#refreshDelaySeconds').isEnabled(), true);
    const saved = page.waitForRequest(r => r.method() === 'PUT' && r.url().endsWith('/api/settings'));
    await page.evaluate(async () => {
        document.getElementById('refreshDelaySeconds').value = '7';
        await saveSettings();
    });
    const payload = (await saved).postDataJSON();
    assert.equal(payload.refresh_delay_seconds, 7);
    for (const key of ['enable_scheduled_refresh', 'refresh_interval_days', 'use_cron_schedule', 'refresh_cron']) {
        assert.ok(!Object.hasOwn(payload, key));
    }
});

test('慢脚本不能覆盖后打开的工作区，包括已加载过的工作区', async t => {
    const {page} = await openInbox(t);
    for (const slow of ['forwarding','strategy']) {
        if (slow === 'strategy') {
            await page.goto(origin);
            await page.evaluate(() => showForwardingManagement());
        }
        const pattern = slow === 'forwarding' ? '**/15-forwarding.js*' : '**/16-refresh-strategy.js*';
        let release;
        const gate = new Promise(resolve => { release = resolve; });
        await page.route(pattern, async r => { await gate; await r.fallback(); }, {times:1});
        await page.evaluate(slow => {
            window.earlierOpen = slow === 'forwarding' ? showForwardingManagement() : showRefreshStrategyManagement();
        }, slow);
        await page.evaluate(slow => slow === 'forwarding' ? showRefreshStrategyManagement() : showForwardingManagement(), slow);
        release();
        await page.evaluate(() => window.earlierOpen);
        const expected = slow === 'forwarding' ? '/refresh-strategy' : '/forwarding';
        assert.equal(new URL(page.url()).pathname, expected);
        assert.equal(await page.locator('#forwardingManagementView').isVisible(), slow !== 'forwarding');
    }
});

test('初次写入直接使用首页令牌，令牌失效后只重取一次', async t => {
    const {page, requests} = await openInbox(t);
    assert.ok(!requests.includes('/api/csrf-token'));
    const headers = [];
    await page.route('**/api/test-write', r => {
        headers.push(r.request().headers()['x-csrftoken']);
        return r.fulfill(headers.length === 1 ? {status:400,json:{csrf_error:true}} : {json:{success:true}});
    });
    const result = await page.evaluate(async () => (await fetch('/api/test-write', {method:'POST'})).ok);
    assert.equal(result, true);
    assert.equal(headers.length, 2);
    assert.ok(headers[0] && headers[0] !== 'fixture');
    assert.equal(headers[1], 'fixture');
    assert.equal(requests.filter(p => p === '/api/csrf-token').length, 1);
});
