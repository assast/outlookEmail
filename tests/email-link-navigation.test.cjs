// 安装 Playwright 和对应浏览器后运行 node --test tests/email-link-navigation.test.cjs
const assert = require('node:assert/strict');
const { test } = require('node:test');
const playwright = require('playwright');

test('邮件外链在独立页面打开，正文保留且来源不泄露', async (t) => {
    const browser = await playwright[process.env.BROWSER || 'chromium'].launch({
        executablePath: process.env.BROWSER_EXECUTABLE,
    });
    t.after(() => browser.close());
    const context = await browser.newContext();
    context.setDefaultTimeout(5000);
    const destination = 'https://site.test/help';
    let imageRequests = 0;
    await context.route('**/*', (route) => {
        const url = route.request().url();
        if (url === destination) return route.fulfill({
            contentType: 'text/html',
            headers: { 'Content-Security-Policy': "frame-ancestors 'none'", 'X-Frame-Options': 'DENY' },
            body: '<script>document.title = "loaded"</script>',
        });
        if (url === 'https://reader.test/mail') return route.fulfill({
            contentType: 'text/html',
            body: '<main id="emailDetail"></main><div id="fullscreenEmailModal">' +
                '<b id="fullscreenEmailTitle"></b><div id="fullscreenEmailContent"></div></div>',
        });
        if (url === 'https://site.test/logo.png') imageRequests++;
        return route.abort();
    });
    const page = await context.newPage();
    await page.goto('https://reader.test/mail');
    for (const path of ['static/vendor/dompurify/purify.min.js', 'static/js/remote-content-policy.js', 'static/js/index/05-emails.js']) {
        await page.addScriptTag({ path });
    }
    await page.evaluate(() => {
        window.formatDate = window.escapeHtml = () => '';
        window.updateModalBodyState = () => {};
    });
    for (const trusted of [false, true]) {
        const count = imageRequests;
        await page.evaluate(({ trusted, destination }) => {
            window.isTrustedMode = trusted;
            localStorage.setItem('outlook_block_remote_images', 'true');
            renderEmailDetail({ body_type: 'html', body:
                '<base target="_top"><p id="section">Mail</p><a href="' + destination + '" target="_self" rel="opener">Help</a>' +
                '<a href="//site.test/info">Info</a><a href="#section">Section</a>' +
                '<a href="mailto:a@example.test">Mail</a><a href="tel:123">Phone</a>' +
                '<img src="https://site.test/logo.png">' });
        }, { trusted, destination });
        for (const id of ['emailBodyFrame', 'fullscreenEmailBodyFrame']) {
            if (id === 'fullscreenEmailBodyFrame') await page.evaluate(() => openFullscreenEmail());
            const frame = page.frameLocator('#' + id);
            const links = frame.locator('a');
            await links.first().waitFor();
            assert.deepEqual(await links.evaluateAll(nodes => nodes.map(a => a.target)), ['_blank', '_blank', '', '', '']);
            assert.equal(imageRequests, count);
            assert.deepEqual((await page.locator('#' + id).getAttribute('sandbox')).split(' ').sort(),
                ['allow-popups', 'allow-popups-to-escape-sandbox', 'allow-same-origin']);
            if (id === 'fullscreenEmailBodyFrame') {
                await Promise.all([
                    page.waitForRequest('https://site.test/logo.png'),
                    page.locator('#fullscreenEmailContent .remote-images-notice button').click(),
                ]);
                await frame.locator('img[src]').waitFor({ state: 'attached' });
            }
            const [popup] = await Promise.all([context.waitForEvent('page'), links.first().click()]);
            await popup.waitForLoadState();
            assert.equal(popup.url(), destination);
            assert.equal(await popup.title(), 'loaded');
            assert.deepEqual(await popup.evaluate(() => [window.opener, document.referrer]), [null, '']);
            assert.equal(await frame.locator('p').textContent(), 'Mail');
            await popup.close();
        }
        await page.evaluate(() => closeFullscreenEmail());
    }
});
