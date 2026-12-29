        /* global accountSelectionMode, applyPendingNewMailSync, closeAllModals, debounce, ensureForwardingSettingsUI, handleGlobalGroupPointerMove, handleGlobalGroupPointerUp, hasPendingNewMailSync, initAccountListScroll, initAccountPageSizeSelect, initAccountSearchInput, initAccountSearchScopeSelect, initAccountSelectionGestures, initColorPicker, initEmailListScroll, loadGroups, loadMoreCloudflareGlobalMessages, loadTags, renderEmailList, saveAccountSearchQueryPreference, scheduleEmailListLoadCheck, searchAccounts */

        // 全局状态
        let csrfToken = window.OUTLOOK_EMAIL_CONFIG?.csrfToken || null;
        let currentAccount = null;
        let currentAccountSummary = null;
        let currentGroupId = null;
        let currentEmails = [];
        let emailListRequestSeq = 0;
        let currentMethod = 'graph';
        let currentFolder = 'all'; // 当前文件夹：all / inbox / junkemail / deleteditems
        let isListVisible = true;
        let groups = [];
        let accountsCache = {}; // 缓存各分组的邮箱列表
        let currentAccountListSource = []; // 当前账号列表的原始数据源（分组或搜索结果）
        const ACCOUNT_LIST_DEFAULT_PAGE_SIZE = 200;
        const ACCOUNT_LIST_MAX_PAGE_SIZE = 10000;
        let accountListPageSize = ACCOUNT_LIST_DEFAULT_PAGE_SIZE;
        let accountPaginationState = {
            mode: '',
            key: '',
            total: 0,
            loaded: 0,
            hasMore: false,
            loading: false
        };
        let accountListRequestSeq = 0;
        let currentForwardingLogAccountId = null;
        let currentForwardingLogAccountEmail = '';
        let editingGroupId = null;
        let selectedColor = '#1a1a1a';
        let isTempEmailGroup = false; // 是否是临时邮箱分组
        let tempEmailGroupId = null; // 临时邮箱分组 ID
        let isLoadingMore = false; // 是否正在加载更多邮件
        let hasMoreEmails = true; // 是否还有更多邮件
        let currentSkip = 0; // 当前分页偏移量

        // 缓存与信任模式
        let emailListCache = {}; // 结构: { "account_folder": { emails: [], hasMore: bool, skip: int, method: str, count: int } }
        let currentEmailId = null; // 当前选中的邮件 ID
        let currentEmailDetail = null; // 当前查看的邮件详细数据
        let isTrustedMode = false; // 是否处于信任模式（不过滤 HTML）
        let oauthPreviewAccount = null;
        let selectedTagFilters = new Set();
        let excludedTagFilters = new Set();
        let tagFilterKeyword = '';
        let responsiveUiResizeTimer = null;
        const DEFAULT_MAIL_FETCH_TIMEOUT_SECONDS = 120;
        const MAIL_FETCH_TIMEOUT_MIN_SECONDS = 30;
        const MAIL_FETCH_TIMEOUT_MAX_SECONDS = 300;
        const EMAIL_LIST_REQUEST_TIMEOUT_BUFFER_MS = 10000;
        function normalizeMailFetchTimeoutSeconds(value) {
            const seconds = Number.parseInt(String(value ?? '').trim(), 10);
            if (!Number.isFinite(seconds)) return DEFAULT_MAIL_FETCH_TIMEOUT_SECONDS;
            return Math.max(MAIL_FETCH_TIMEOUT_MIN_SECONDS, Math.min(MAIL_FETCH_TIMEOUT_MAX_SECONDS, seconds));
        }
        function buildEmailListRequestTimeoutMs(value) {
            return normalizeMailFetchTimeoutSeconds(value) * 1000 + EMAIL_LIST_REQUEST_TIMEOUT_BUFFER_MS;
        }
        let mailFetchTimeoutSeconds = normalizeMailFetchTimeoutSeconds(window.OUTLOOK_EMAIL_CONFIG?.mailFetchTimeoutSeconds);
        let EMAIL_LIST_REQUEST_TIMEOUT_MS = buildEmailListRequestTimeoutMs(mailFetchTimeoutSeconds);
        function setMailFetchTimeoutSeconds(value) {
            mailFetchTimeoutSeconds = normalizeMailFetchTimeoutSeconds(value);
            EMAIL_LIST_REQUEST_TIMEOUT_MS = buildEmailListRequestTimeoutMs(mailFetchTimeoutSeconds);
        }
        function getMailFetchTimeoutSeconds() {
            return mailFetchTimeoutSeconds;
        }
        const EMAIL_DETAIL_REQUEST_TIMEOUT_MS = 45000;
        const EMAIL_LIST_LOAD_MORE_THRESHOLD_PX = 96;
        const TOKEN_REFRESH_REQUEST_TIMEOUT_MS = 70000;
        const BULK_REFRESH_BASE_TIMEOUT_MS = 30000;
        const BULK_REFRESH_PER_ACCOUNT_TIMEOUT_MS = 35000;
        const BULK_REFRESH_MAX_TIMEOUT_MS = 180000;
        const REFRESH_STREAM_STALL_TIMEOUT_MS = 70000;
        const VERSION_STATUS_REQUEST_TIMEOUT_MS = 12000;
        const DOCKER_UPDATE_REQUEST_TIMEOUT_MS = 20000;
        const WINDOWS_UPDATE_REQUEST_TIMEOUT_MS = 20000;
        const WINDOWS_UPDATE_POLL_INTERVAL_MS = 500;
        const WINDOWS_UPDATE_RESTART_TIMEOUT_MS = 75000;
        const UPDATE_NOTICE_SEEN_VERSION_KEY = 'outlook_update_notice_seen_latest_version';
        const WINDOWS_UPDATE_PENDING_VERSION_KEY = 'outlook_windows_update_pending_version';
        const WINDOWS_UPDATE_COMPLETED_VERSION_KEY = 'outlook_windows_update_completed_version';
        const DEFAULT_APP_TIME_ZONE = 'Asia/Shanghai';
        const FALLBACK_APP_TIME_ZONES = [
            'Asia/Shanghai',
            'UTC',
            'Asia/Tokyo',
            'Asia/Singapore',
            'Europe/London',
            'America/Los_Angeles',
            'America/New_York',
        ];
        let versionStatusRequest = null;
        let dockerUpdateStatusRequest = null;
        let windowsUpdateStatusRequest = null;
        let currentVersionStatusState = 'unknown';
        let currentVersionStatus = null;
        let dockerUpdateStatus = null;
        let windowsUpdateStatus = null;
        let windowsUpdateMonitorTimer = null;
        let windowsUpdateRestartProbeRunning = false;
        let windowsUpdateInteractionActive = false;
        let emailListLoadCheckTimer = null;
        let appTimeZone = DEFAULT_APP_TIME_ZONE;
        let showAccountCreatedAt = true;
        let showAccountSortOrder = false;
        let showGroupId = true;
        let showProjectManagement = false;
        let normalMailLocalRetentionEnabled = false;

        function normalizeTagFilterSelectionValue(value) {
            const normalized = Number.parseInt(String(value ?? '').trim(), 10);
            return Number.isFinite(normalized) && normalized > 0 ? normalized : null;
        }

        function hasActiveTagFilters() {
            return selectedTagFilters.size > 0 || excludedTagFilters.size > 0;
        }

        function matchesSelectedTagFilters(tags) {
            const safeTags = Array.isArray(tags) ? tags : [];
            const selectedTagIds = Array.from(selectedTagFilters)
                .map(value => normalizeTagFilterSelectionValue(value))
                .filter(value => value !== null);
            const excludedTagIds = Array.from(excludedTagFilters)
                .map(value => normalizeTagFilterSelectionValue(value))
                .filter(value => value !== null);
            const matchesIncludedTags = !selectedTagIds.length || safeTags.some(tag => (
                selectedTagIds.includes(normalizeTagFilterSelectionValue(tag?.id))
            ));
            const matchesExcludedTags = !safeTags.some(tag => (
                excludedTagIds.includes(normalizeTagFilterSelectionValue(tag?.id))
            ));

            return matchesIncludedTags && matchesExcludedTags;
        }

        function isMobileLayout() {
            return window.matchMedia('(max-width: 768px)').matches;
        }

        function isValidAppTimeZone(timeZone) {
            const candidate = String(timeZone || '').trim();
            if (!candidate) {
                return false;
            }

            try {
                Intl.DateTimeFormat('zh-CN', { timeZone: candidate }).format(new Date());
                return true;
            } catch (error) {
                return false;
            }
        }

        function normalizeAppTimeZone(timeZone) {
            const candidate = String(timeZone || '').trim();
            if (isValidAppTimeZone(candidate)) {
                return candidate;
            }
            if (isValidAppTimeZone(DEFAULT_APP_TIME_ZONE)) {
                return DEFAULT_APP_TIME_ZONE;
            }
            return 'UTC';
        }

        let absoluteDateFormatter = null;

        function setAppTimeZone(timeZone) {
            absoluteDateFormatter = null;
            appTimeZone = normalizeAppTimeZone(timeZone);
            return appTimeZone;
        }

        function getAppTimeZone() {
            return normalizeAppTimeZone(appTimeZone);
        }

        function setShowAccountCreatedAt(enabled) {
            showAccountCreatedAt = enabled !== false;
            return showAccountCreatedAt;
        }

        function shouldShowAccountCreatedAt() {
            return showAccountCreatedAt !== false;
        }

        function setShowAccountSortOrder(enabled) {
            showAccountSortOrder = enabled !== false;
            return showAccountSortOrder;
        }

        function shouldShowAccountSortOrder() {
            return showAccountSortOrder !== false;
        }

        function setShowGroupId(enabled) {
            showGroupId = enabled !== false;
            return showGroupId;
        }

        function shouldShowGroupId() {
            return showGroupId !== false;
        }

        function applyProjectManagementVisibility() {
            const visible = typeof shouldShowProjectManagement === 'function' && shouldShowProjectManagement();
            const mobileBtn = document.getElementById('projectManagementBtn');
            const desktopBtn = document.getElementById('desktopProjectManagementBtn');
            if (mobileBtn) {
                mobileBtn.style.display = visible ? '' : 'none';
            }
            if (desktopBtn) {
                desktopBtn.style.display = visible ? '' : 'none';
            }
        }

        function setShowProjectManagement(enabled) {
            showProjectManagement = enabled === true;
            applyProjectManagementVisibility();
            return showProjectManagement;
        }

        function shouldShowProjectManagement() {
            return showProjectManagement === true;
        }

        function setNormalMailLocalRetentionEnabled(enabled) {
            normalMailLocalRetentionEnabled = enabled === true;
            return normalMailLocalRetentionEnabled;
        }

        function isNormalMailLocalRetentionEnabled() {
            return normalMailLocalRetentionEnabled === true;
        }

        function parseDateInput(dateInput) {
            if (!dateInput) {
                return null;
            }

            if (dateInput instanceof Date) {
                return Number.isNaN(dateInput.getTime()) ? null : dateInput;
            }

            if (typeof dateInput === 'number' || /^\d+$/.test(String(dateInput))) {
                const timestamp = Number(dateInput);
                const parsed = new Date(timestamp < 1000000000000 ? timestamp * 1000 : timestamp);
                return Number.isNaN(parsed.getTime()) ? null : parsed;
            }

            let normalizedInput = String(dateInput).trim();
            if (!normalizedInput) {
                return null;
            }

            if (!normalizedInput.includes('Z') && !normalizedInput.includes('+') && !normalizedInput.includes('-', 10)) {
                normalizedInput += 'Z';
            }

            const parsed = new Date(normalizedInput);
            return Number.isNaN(parsed.getTime()) ? null : parsed;
        }

        function formatAbsoluteDateTime(dateInput) {
            const date = parseDateInput(dateInput);
            if (!date) {
                return '-';
            }

            if (!absoluteDateFormatter) {
                absoluteDateFormatter = new Intl.DateTimeFormat('zh-CN', {
                    timeZone: getAppTimeZone(),
                    year: 'numeric',
                    month: '2-digit',
                    day: '2-digit',
                    hour: '2-digit',
                    minute: '2-digit',
                });
            }
            return absoluteDateFormatter.format(date);
        }

        function getAvailableAppTimeZones() {
            const browserTimeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
            const supportedTimeZones = typeof Intl.supportedValuesOf === 'function'
                ? Intl.supportedValuesOf('timeZone')
                : [];
            const merged = [...FALLBACK_APP_TIME_ZONES, browserTimeZone, ...supportedTimeZones];
            const unique = [];
            const seen = new Set();

            merged.forEach(timeZone => {
                const candidate = String(timeZone || '').trim();
                if (!candidate || seen.has(candidate) || !isValidAppTimeZone(candidate)) {
                    return;
                }
                seen.add(candidate);
                unique.push(candidate);
            });

            return unique;
        }

        function isTimeoutAbortError(error) {
            return error?.name === 'AbortError';
        }

        function getNextEmailSkipFromCache(cache) {
            const cachedEmailCount = Array.isArray(cache?.emails) ? cache.emails.length : 0;
            const cachedSkip = Number(cache?.skip);

            if (!Number.isFinite(cachedSkip) || cachedSkip < 0) {
                return cachedEmailCount;
            }

            return Math.max(cachedSkip, cachedEmailCount);
        }

        function normalizeFolderSummaries(rawSummaries) {
            const normalizedSummaries = {};
            Object.entries(rawSummaries || {}).forEach(([folder, summary]) => {
                const normalizedFolder = String(folder || '').trim().toLowerCase();
                if (!normalizedFolder || !summary || typeof summary !== 'object') {
                    return;
                }

                const fetchedCount = Number(summary.fetched_count);
                const requestMethod = String(summary.request_method || '').trim().toLowerCase();
                const methodLabel = String(summary.method || '').trim();
                normalizedSummaries[normalizedFolder] = {
                    success: summary.success === true,
                    fetched_count: Number.isFinite(fetchedCount) && fetchedCount >= 0 ? fetchedCount : 0,
                    has_more: summary.has_more === true,
                    request_method: requestMethod === 'graph' || requestMethod === 'imap' ? requestMethod : '',
                    method: methodLabel,
                };
                if (Object.prototype.hasOwnProperty.call(summary, 'error')) {
                    normalizedSummaries[normalizedFolder].error = summary.error;
                }
            });
            return normalizedSummaries;
        }

        function mergeFolderSummaries(currentSummaries, incomingSummaries, { appendFetchedCount = false } = {}) {
            const mergedSummaries = normalizeFolderSummaries(currentSummaries);
            const normalizedIncoming = normalizeFolderSummaries(incomingSummaries);

            Object.entries(normalizedIncoming).forEach(([folder, summary]) => {
                const existingSummary = mergedSummaries[folder];
                if (!existingSummary) {
                    mergedSummaries[folder] = summary;
                    return;
                }

                if (appendFetchedCount && existingSummary.success === true && summary.success === true) {
                    mergedSummaries[folder] = {
                        ...existingSummary,
                        ...summary,
                        fetched_count: existingSummary.fetched_count + summary.fetched_count,
                    };
                    return;
                }

                if (summary.success === false) {
                    mergedSummaries[folder] = {
                        ...existingSummary,
                        ...summary,
                        fetched_count: existingSummary.fetched_count,
                    };
                    return;
                }

                mergedSummaries[folder] = {
                    ...existingSummary,
                    ...summary,
                };
            });

            return mergedSummaries;
        }

        function buildDerivedEmailListCache(account, folder) {
            const normalizedAccount = String(account || '').trim();
            const normalizedFolder = String(folder || '').trim().toLowerCase();

            if (!normalizedAccount || !['inbox', 'junkemail'].includes(normalizedFolder)) {
                return null;
            }

            const allCache = emailListCache[`${normalizedAccount}_all`];
            if (!allCache || !Array.isArray(allCache.emails)) {
                return null;
            }

            const folderSummaries = normalizeFolderSummaries(allCache.folder_summaries);
            const folderSummary = folderSummaries[normalizedFolder];
            if (!folderSummary || folderSummary.success !== true) {
                return null;
            }

            const filteredEmails = allCache.emails.filter(email => String(email?.folder || '').trim().toLowerCase() === normalizedFolder);
            const fetchedCount = Number(folderSummary.fetched_count);
            return {
                emails: filteredEmails,
                has_more: folderSummary.has_more === true,
                skip: Number.isFinite(fetchedCount) && fetchedCount >= 0
                    ? Math.max(fetchedCount, filteredEmails.length)
                    : filteredEmails.length,
                method: folderSummary.request_method || allCache.method || 'graph',
                method_label: folderSummary.method || allCache.method_label || allCache.method || 'graph',
                derived_from: 'all',
                folder_summaries: {
                    [normalizedFolder]: folderSummary,
                }
            };
        }

        function getEmailListCacheEntry(account, folder = 'all') {
            const normalizedAccount = String(account || '').trim();
            const normalizedFolder = String(folder || 'all').trim().toLowerCase() || 'all';

            if (!normalizedAccount) {
                return null;
            }

            const cacheKey = `${normalizedAccount}_${normalizedFolder}`;
            const directCache = emailListCache[cacheKey];
            if (directCache && directCache.derived_from !== 'all') {
                return directCache;
            }

            const derivedCache = buildDerivedEmailListCache(normalizedAccount, normalizedFolder);
            if (derivedCache) {
                emailListCache[cacheKey] = derivedCache;
                return derivedCache;
            }

            if (directCache) {
                delete emailListCache[cacheKey];
            }

            return null;
        }

        function applyEmailListCache(cache, { scheduleLoadCheck = true, account = '', folder = '' } = {}) {
            if (account && !isCurrentMailboxContext({ account, folder })) {
                return false;
            }
            currentEmails = Array.isArray(cache?.emails) ? cache.emails : [];
            hasMoreEmails = cache?.has_more === true;
            currentSkip = getNextEmailSkipFromCache(cache);
            currentMethod = cache?.method || 'graph';

            const methodTag = document.getElementById('methodTag');
            if (methodTag) {
                methodTag.textContent = cache?.method_label || currentMethod;
                methodTag.style.display = 'inline';
            }

            const emailCount = document.getElementById('emailCount');
            if (emailCount) {
                emailCount.textContent = `(${currentEmails.length})`;
            }

            renderEmailList(currentEmails);
            if (scheduleLoadCheck) {
                scheduleEmailListLoadCheck(0);
            }
            return true;
        }

        function invalidateEmailListCache(account, folder = 'all') {
            const normalizedAccount = String(account || '').trim();
            const normalizedFolder = String(folder || 'all').trim().toLowerCase() || 'all';

            if (!normalizedAccount) {
                return;
            }

            const cacheKeys = new Set([`${normalizedAccount}_${normalizedFolder}`]);
            if (normalizedFolder === 'all') {
                cacheKeys.add(`${normalizedAccount}_inbox`);
                cacheKeys.add(`${normalizedAccount}_junkemail`);
            } else if (['inbox', 'junkemail'].includes(normalizedFolder)) {
                cacheKeys.add(`${normalizedAccount}_all`);
            }

            cacheKeys.forEach(cacheKey => {
                delete emailListCache[cacheKey];
            });
        }

        function isNormalMailRetentionCache(cache) {
            const method = String(cache?.method || '').trim().toLowerCase();
            const methodLabel = String(cache?.method_label || '').trim().toLowerCase();
            return cache?.local_retention === true
                || method === 'local'
                || methodLabel === 'local retention';
        }

        function invalidateNormalMailRetentionCaches(options = {}) {
            Object.entries(emailListCache).forEach(([cacheKey, cacheValue]) => {
                if (isNormalMailRetentionCache(cacheValue)) {
                    delete emailListCache[cacheKey];
                }
            });

            if (options.resetCurrentView === true && isNormalMailRetentionCache({
                method: currentMethod,
                local_retention: currentMethod === 'local'
            })) {
                currentEmails = [];
                currentSkip = 0;
                hasMoreEmails = false;
                renderEmailList(currentEmails);
                const methodTag = document.getElementById('methodTag');
                if (methodTag) {
                    methodTag.style.display = 'none';
                }
                const emailCount = document.getElementById('emailCount');
                if (emailCount) {
                    emailCount.textContent = '';
                }
            }
        }

        function canLoadMoreEmails() {
            const isCloudflareGlobalList = currentMethod === 'cloudflare-admin';
            if (isLoadingMore || !hasMoreEmails || !currentAccount || (isTempEmailGroup && !isCloudflareGlobalList)) {
                return false;
            }

            const listPanel = document.getElementById('emailListPanel');
            return !listPanel || !listPanel.classList.contains('hidden');
        }

        function isEmailListNearBottom(emailList) {
            if (!emailList) {
                return false;
            }

            const remainingScroll = emailList.scrollHeight - emailList.scrollTop - emailList.clientHeight;
            return remainingScroll <= EMAIL_LIST_LOAD_MORE_THRESHOLD_PX;
        }

        function maybeLoadMoreEmails() {
            if (!canLoadMoreEmails()) {
                return;
            }

            const emailList = document.getElementById('emailList');
            if (isEmailListNearBottom(emailList)) {
                loadMoreEmails();
            }
        }

        function scheduleEmailListLoadCheck(delayMs = 0) {
            if (emailListLoadCheckTimer) {
                window.clearTimeout(emailListLoadCheckTimer);
                emailListLoadCheckTimer = null;
            }

            const runCheck = () => {
                emailListLoadCheckTimer = null;
                window.requestAnimationFrame(() => {
                    maybeLoadMoreEmails();
                });
            };

            if (delayMs > 0) {
                emailListLoadCheckTimer = window.setTimeout(runCheck, delayMs);
                return;
            }

            runCheck();
        }

        function fetchWithTimeout(url, options = {}) {
            const fetchOptions = { ...(options || {}) };
            const timeoutMs = Number(fetchOptions.timeoutMs || 0);
            const timeoutMessage = fetchOptions.timeoutMessage || '请求超时，请稍后重试';
            delete fetchOptions.timeoutMs;
            delete fetchOptions.timeoutMessage;

            if (!timeoutMs || timeoutMs <= 0) {
                return window.fetch(url, fetchOptions);
            }

            const controller = new AbortController();
            const originalSignal = fetchOptions.signal;
            const timer = window.setTimeout(() => {
                controller.abort(new DOMException(timeoutMessage, 'AbortError'));
            }, timeoutMs);

            if (originalSignal) {
                if (originalSignal.aborted) {
                    controller.abort(originalSignal.reason);
                } else {
                    originalSignal.addEventListener('abort', () => controller.abort(originalSignal.reason), { once: true });
                }
            }

            fetchOptions.signal = controller.signal;
            return window.fetch(url, fetchOptions).finally(() => {
                window.clearTimeout(timer);
            });
        }

        function createEventSourceWatchdog(eventSource, timeoutMs, onTimeout) {
            let timer = null;

            function stop() {
                if (timer) {
                    window.clearTimeout(timer);
                    timer = null;
                }
            }

            function reset() {
                stop();
                timer = window.setTimeout(() => {
                    try {
                        eventSource.close();
                    } catch (error) {
                        console.warn('关闭超时 EventSource 失败:', error);
                    }
                    if (typeof onTimeout === 'function') {
                        onTimeout();
                    }
                }, timeoutMs);
            }

            reset();
            return { reset, stop };
        }

        function getFolderDisplayName(folder) {
            const names = {
                all: '全部邮件',
                inbox: '收件箱',
                junkemail: '垃圾邮件',
                deleteditems: '已删除邮件'
            };
            return names[String(folder || '').trim().toLowerCase()] || '邮件';
        }

        function normalizeGroupName(groupName, fallbackName = '未命名分组') {
            const normalizedName = String(groupName || '').trim();
            return normalizedName || fallbackName;
        }

        function formatGroupIdBadgeText(groupId) {
            if (!shouldShowGroupId()) {
                return '';
            }
            const normalizedId = Number.parseInt(String(groupId ?? ''), 10);
            return Number.isFinite(normalizedId) ? String(normalizedId) : '';
        }

        function updateMobileQuickbarState() {
            const groupBtn = document.getElementById('mobileGroupBtn');
            const accountBtn = document.getElementById('mobileAccountBtn');
            const listBtn = document.getElementById('mobileListBtn');
            const groupOpen = document.getElementById('groupPanel')?.classList.contains('show');
            const accountOpen = document.getElementById('accountPanel')?.classList.contains('show');
            const listHidden = document.getElementById('emailListPanel')?.classList.contains('hidden');

            groupBtn?.classList.toggle('is-active', !!groupOpen);
            accountBtn?.classList.toggle('is-active', !!accountOpen);
            listBtn?.classList.toggle('is-active', !groupOpen && !accountOpen && !listHidden);
        }

        function updateMobileContext() {
            const groupText = document.getElementById('mobileCurrentGroup');
            const accountText = document.getElementById('mobileCurrentAccount');
            const listText = document.getElementById('mobileListButtonHint');
            const listHidden = document.getElementById('emailListPanel')?.classList.contains('hidden');
            const currentGroup = Array.isArray(groups) ? groups.find(group => group.id === currentGroupId) : null;
            const mobileActive = isMobileLayout();

            if (groupText) {
                groupText.textContent = currentGroup
                    ? normalizeGroupName(currentGroup.name)
                    : '未选择';
            }

            if (accountText) {
                accountText.textContent = currentAccount
                    ? `${currentAccount}${isTempEmailGroup ? ' (临时)' : ''}`
                    : '未选择';
            }

            if (listText) {
                listText.textContent = listHidden ? '返回列表' : '当前列表';
            }

            document.body.classList.toggle('mobile-email-detail-open', !!mobileActive && !!listHidden);
            document.body.classList.toggle('mobile-has-current-account', !!mobileActive && !!currentAccount);
            updateMobileQuickbarState();
        }

        function syncMobilePanels() {
            const scrim = document.getElementById('mobilePanelScrim');
            const hasOpenPanel = isMobileLayout()
                && !!document.querySelector('#groupPanel.show, #accountPanel.show');

            scrim?.classList.toggle('show', hasOpenPanel);
            document.body.classList.toggle('mobile-panels-open', hasOpenPanel);
            updateMobileQuickbarState();
        }

        function closeMobilePanels() {
            document.getElementById('groupPanel')?.classList.remove('show');
            document.getElementById('accountPanel')?.classList.remove('show');
            syncMobilePanels();
        }

        function openMobilePanel(panelName) {
            if (!isMobileLayout()) return;

            const targetPanel = document.getElementById(panelName === 'account' ? 'accountPanel' : 'groupPanel');
            const otherPanel = document.getElementById(panelName === 'account' ? 'groupPanel' : 'accountPanel');
            if (!targetPanel) return;

            closeNavbarActionsMenu();
            otherPanel?.classList.remove('show');
            targetPanel.classList.add('show');
            syncMobilePanels();
        }

        function toggleMobilePanel(panelName) {
            if (!isMobileLayout()) return;

            const targetPanel = document.getElementById(panelName === 'account' ? 'accountPanel' : 'groupPanel');
            if (!targetPanel) return;

            if (targetPanel.classList.contains('show')) {
                closeMobilePanels();
                return;
            }

            openMobilePanel(panelName);
        }

        function closeNavbarActionsMenu() {
            const container = document.querySelector('.navbar-actions');
            if (!container) return;

            container.classList.remove('is-open');
            document.getElementById('mobileNavMenuBtn')?.setAttribute('aria-expanded', 'false');
        }

        function closeVersionPopover() {
            const versionRoot = document.getElementById('appVersion');
            const versionPopover = document.getElementById('appVersionPopover');
            if (!versionRoot || !versionPopover) return;

            versionRoot.classList.remove('is-open');
            document.getElementById('appVersionChip')?.setAttribute('aria-expanded', 'false');
            versionPopover.setAttribute('aria-hidden', 'true');
            versionPopover.hidden = true;
        }

        function toggleVersionPopover() {
            const versionRoot = document.getElementById('appVersion');
            const versionPopover = document.getElementById('appVersionPopover');
            if (!versionRoot || !versionPopover) return false;

            const willOpen = !versionRoot.classList.contains('is-open');
            closeNavbarActionsMenu();
            versionRoot.classList.toggle('is-open', willOpen);
            document.getElementById('appVersionChip')?.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
            versionPopover.setAttribute('aria-hidden', willOpen ? 'false' : 'true');
            versionPopover.hidden = !willOpen;
            return false;
        }

        function copyAppVersion() {
            const versionText = document.getElementById('appVersionValue')?.textContent?.trim();
            if (!versionText) return;

            if (typeof copyTextToClipboard === 'function') {
                Promise.resolve(copyTextToClipboard(versionText, '版本号已复制')).finally(closeVersionPopover);
                return;
            }

            if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
                navigator.clipboard.writeText(versionText).then(() => {
                    showToast('版本号已复制', 'success');
                    closeVersionPopover();
                }).catch(() => {
                    showToast('复制失败，请手动复制', 'error');
                });
            }
        }

        function refreshOnlineUpdateHint() {
            const dockerHint = document.getElementById('releaseNoticeDockerHint');
            if (!dockerHint) return;

            const updateAvailable = currentVersionStatusState === 'update_available';
            const dockerAvailable = dockerUpdateStatus?.available === true;
            const windowsEnabled = windowsUpdateStatus?.enabled === true;
            const windowsStatusLoaded = windowsUpdateStatus !== null;
            dockerHint.hidden = !updateAvailable
                || dockerAvailable
                || windowsEnabled
                || !windowsStatusLoaded;
        }

        function refreshDockerUpdateButton() {
            const updateButtons = [
                document.getElementById('appVersionDockerUpdateBtn'),
                document.getElementById('releaseNoticeDockerUpdateBtn'),
            ].filter(Boolean);
            if (!updateButtons.length) return;

            const enabled = dockerUpdateStatus?.enabled === true;
            const available = dockerUpdateStatus?.available === true;
            const running = dockerUpdateStatus?.state?.running === true;
            const updateAvailable = currentVersionStatusState === 'update_available';

            updateButtons.forEach(updateButton => {
                const defaultLabel = updateButton.dataset.defaultLabel || 'Docker 更新';
                const unavailableLabel = updateButton.dataset.unavailableLabel || '不可在线更新';

                updateButton.hidden = !(enabled && updateAvailable);
                updateButton.disabled = !available || running;
                updateButton.textContent = running ? '更新中...' : (available ? defaultLabel : unavailableLabel);
                updateButton.title = available
                    ? '启动 Docker 在线更新'
                    : (dockerUpdateStatus?.reason || 'Docker 更新不可用');
            });

            refreshOnlineUpdateHint();
        }

        async function loadDockerUpdateStatus(forceRefresh = false) {
            if (dockerUpdateStatusRequest && !forceRefresh) {
                return dockerUpdateStatusRequest;
            }

            dockerUpdateStatusRequest = fetchWithTimeout('/api/docker-update/status', {
                timeoutMs: DOCKER_UPDATE_REQUEST_TIMEOUT_MS,
                timeoutMessage: 'Docker 更新状态获取超时',
                cache: 'no-store',
                credentials: 'same-origin'
            })
                .then(async (response) => {
                    const payload = await response.json().catch(() => ({}));
                    if (!response.ok || !payload.success || !payload.docker_update) {
                        throw new Error(payload.error || 'Docker 更新状态获取失败');
                    }
                    dockerUpdateStatus = payload.docker_update;
                    refreshDockerUpdateButton();
                    return dockerUpdateStatus;
                })
                .catch(() => {
                    dockerUpdateStatus = { enabled: false, available: false };
                    refreshDockerUpdateButton();
                    return dockerUpdateStatus;
                })
                .finally(() => {
                    dockerUpdateStatusRequest = null;
                });

            return dockerUpdateStatusRequest;
        }

        async function monitorDockerUpdateResult(attempt = 0) {
            const status = await loadDockerUpdateStatus(true);
            const state = status?.state || {};

            if (state.running) {
                if (attempt < 20) {
                    window.setTimeout(() => monitorDockerUpdateResult(attempt + 1), 2000);
                }
                return;
            }

            if (state.success === null || typeof state.success === 'undefined') {
                showToast(
                    state.message || '服务可能已重启，请刷新并核对当前版本/镜像',
                    'warning'
                );
                return;
            }

            if (state.success === false) {
                showToast(state.error || state.message || 'Docker 更新未完成', 'error');
                return;
            }

            if (state.success === true) {
                showToast(state.message || 'Docker 更新已完成', 'success');
            }
        }

        async function startDockerUpdate() {
            const updateButton = document.getElementById('appVersionDockerUpdateBtn');
            if (updateButton?.disabled) return;

            const confirmed = window.confirm('将启动 Docker 在线更新，容器可能会自动重启。确认继续？');
            if (!confirmed) return;

            document.querySelectorAll('#appVersionDockerUpdateBtn, #releaseNoticeDockerUpdateBtn').forEach(button => {
                button.disabled = true;
                button.textContent = '更新中...';
            });

            try {
                const response = await fetchWithTimeout('/api/docker-update', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({}),
                    timeoutMs: DOCKER_UPDATE_REQUEST_TIMEOUT_MS,
                    timeoutMessage: 'Docker 更新启动超时',
                    credentials: 'same-origin'
                });
                const payload = await response.json().catch(() => ({}));
                if (!response.ok || !payload.success) {
                    throw new Error(payload.error || 'Docker 更新启动失败');
                }
                dockerUpdateStatus = payload.docker_update || dockerUpdateStatus;
                refreshDockerUpdateButton();
                showToast(payload.message || 'Docker 更新任务已启动，正在等待结果', 'info');
                window.setTimeout(() => monitorDockerUpdateResult(0), 2000);
            } catch (error) {
                await loadDockerUpdateStatus(true);
                showToast(error?.message || 'Docker 更新启动失败', 'error');
            }
        }

        function formatWindowsUpdateBytes(value) {
            const bytes = Math.max(0, Number(value) || 0);
            if (bytes < 1024) return `${Math.round(bytes)} B`;
            if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
            if (bytes < 1024 * 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
            return `${(bytes / (1024 * 1024 * 1024)).toFixed(2)} GB`;
        }

        function windowsUpdateStageLabel(state = {}) {
            const labels = {
                idle: '等待开始',
                queued: '准备升级',
                resolving: '正在查找更新包',
                downloading: '正在下载',
                extracting: '正在解压',
                restarting: '正在重启',
                completed: '升级完成',
                cancelled: '已取消',
                failed: '升级失败',
            };
            return labels[String(state.stage || 'idle')] || String(state.message || '处理中');
        }

        function renderWindowsUpdateProgress(state = {}) {
            const progressPanel = document.getElementById('windowsUpdateProgress');
            const stageEl = document.getElementById('windowsUpdateStage');
            const barEl = document.getElementById('windowsUpdateProgressBar');
            const amountEl = document.getElementById('windowsUpdateAmount');
            const speedEl = document.getElementById('windowsUpdateSpeed');
            const messageEl = document.getElementById('windowsUpdateMessage');
            const cancelButton = document.getElementById('windowsUpdateCancelBtn');
            if (!progressPanel) return;

            const running = state.running === true;
            const stage = String(state.stage || 'idle');
            const shouldShow = windowsUpdateInteractionActive
                || running
                || ['restarting', 'completed', 'cancelled', 'failed'].includes(stage);
            progressPanel.hidden = !shouldShow;
            if (!shouldShow) return;

            const downloadedBytes = Math.max(0, Number(state.downloaded_bytes) || 0);
            const totalBytes = Math.max(0, Number(state.total_bytes) || 0);
            const percentValue = Number(state.percent);
            const hasPercent = Number.isFinite(percentValue) && totalBytes > 0;
            const normalizedPercent = hasPercent ? Math.max(0, Math.min(100, percentValue)) : 0;

            if (stageEl) {
                stageEl.textContent = windowsUpdateStageLabel(state);
            }
            if (barEl) {
                barEl.classList.toggle('is-indeterminate', running && !hasPercent && stage === 'downloading');
                barEl.style.width = hasPercent ? `${normalizedPercent}%` : '0%';
                barEl.setAttribute('aria-valuenow', hasPercent ? String(normalizedPercent) : '0');
            }
            if (amountEl) {
                if (stage === 'downloading') {
                    const totalText = totalBytes > 0 ? ` / ${formatWindowsUpdateBytes(totalBytes)}` : '';
                    const percentText = hasPercent ? `${normalizedPercent.toFixed(1)}% · ` : '';
                    amountEl.textContent = `${percentText}${formatWindowsUpdateBytes(downloadedBytes)}${totalText}`;
                } else {
                    amountEl.textContent = state.target_version ? `目标版本 ${state.target_version}` : '';
                }
            }
            if (speedEl) {
                const bytesPerSecond = Math.max(0, Number(state.bytes_per_second) || 0);
                speedEl.textContent = stage === 'downloading' && bytesPerSecond > 0
                    ? `${formatWindowsUpdateBytes(bytesPerSecond)}/s`
                    : '';
            }
            if (messageEl) {
                messageEl.textContent = String(state.error || state.message || '');
                messageEl.dataset.state = state.success === false ? 'error' : stage;
            }
            if (cancelButton) {
                cancelButton.hidden = !(running && state.cancelable === true);
                cancelButton.disabled = !(running && state.cancelable === true);
            }
        }

        function scrollWindowsUpdateProgressIntoView() {
            const progressPanel = document.getElementById('windowsUpdateProgress');
            if (!progressPanel || progressPanel.hidden) return;

            window.requestAnimationFrame(() => {
                const modalContent = progressPanel.closest('.release-notice-modal-content');
                if (modalContent) {
                    modalContent.scrollTo({ top: 0, behavior: 'smooth' });
                    return;
                }
                progressPanel.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            });
        }

        function refreshWindowsUpdateButton() {
            const buttons = [
                document.getElementById('appVersionWindowsUpdateBtn'),
                document.getElementById('releaseNoticeWindowsUpdateBtn'),
            ].filter(Boolean);
            const enabled = windowsUpdateStatus?.enabled === true;
            const available = windowsUpdateStatus?.available === true;
            const running = windowsUpdateStatus?.state?.running === true;
            const updateAvailable = currentVersionStatusState === 'update_available';

            buttons.forEach(button => {
                button.hidden = !(enabled && updateAvailable);
                button.disabled = !available || running;
                button.textContent = running ? '升级中...' : '立即升级';
                button.title = available
                    ? '下载更新并重启应用'
                    : (windowsUpdateStatus?.reason || 'Windows 在线升级不可用');
            });

            const manualUpdateLink = document.getElementById('releaseNoticeUpdateLink');
            if (manualUpdateLink) {
                manualUpdateLink.textContent = enabled && updateAvailable ? '手动下载' : '前往下载';
            }
            refreshOnlineUpdateHint();
            renderWindowsUpdateProgress(windowsUpdateStatus?.state || {});
        }

        async function loadWindowsUpdateStatus(forceRefresh = false) {
            if (windowsUpdateStatusRequest && !forceRefresh) {
                return windowsUpdateStatusRequest;
            }
            windowsUpdateStatusRequest = fetchWithTimeout('/api/windows-update/status', {
                timeoutMs: WINDOWS_UPDATE_REQUEST_TIMEOUT_MS,
                timeoutMessage: 'Windows 升级状态获取超时',
                cache: 'no-store',
                credentials: 'same-origin'
            })
                .then(async response => {
                    const payload = await response.json().catch(() => ({}));
                    if (!response.ok || !payload.success || !payload.windows_update) {
                        throw new Error(payload.error || 'Windows 升级状态获取失败');
                    }
                    windowsUpdateStatus = payload.windows_update;
                    refreshWindowsUpdateButton();
                    return windowsUpdateStatus;
                })
                .finally(() => {
                    windowsUpdateStatusRequest = null;
                });
            return windowsUpdateStatusRequest;
        }

        function rememberPendingWindowsUpdate(version) {
            try {
                localStorage.setItem(WINDOWS_UPDATE_PENDING_VERSION_KEY, String(version || ''));
            } catch (error) {
                // localStorage 不可用时仍可完成升级，只是不自动展示成功提示。
            }
        }

        function clearPendingWindowsUpdate() {
            try {
                localStorage.removeItem(WINDOWS_UPDATE_PENDING_VERSION_KEY);
            } catch (error) {
                // 忽略浏览器存储异常。
            }
        }

        async function waitForWindowsUpdateRestart(targetVersion) {
            if (windowsUpdateRestartProbeRunning) return;
            windowsUpdateRestartProbeRunning = true;
            const startedAt = Date.now();

            const probe = async () => {
                try {
                    const response = await fetchWithTimeout('/api/version-status?refresh=1', {
                        timeoutMs: 1800,
                        timeoutMessage: '等待应用重启',
                        cache: 'no-store',
                        credentials: 'same-origin'
                    });
                    const payload = await response.json().catch(() => ({}));
                    const currentVersion = String(payload?.version_status?.current_version || '').trim();
                    if (response.ok && currentVersion === String(targetVersion || '').trim()) {
                        try {
                            localStorage.setItem(WINDOWS_UPDATE_COMPLETED_VERSION_KEY, currentVersion);
                        } catch (error) {
                            // 忽略浏览器存储异常。
                        }
                        clearPendingWindowsUpdate();
                        window.location.reload();
                        return;
                    }

                    if (response.ok) {
                        const updateResponse = await fetchWithTimeout('/api/windows-update/status', {
                            timeoutMs: 1800,
                            timeoutMessage: '读取升级结果超时',
                            cache: 'no-store',
                            credentials: 'same-origin'
                        });
                        const updatePayload = await updateResponse.json().catch(() => ({}));
                        const state = updatePayload?.windows_update?.state || {};
                        if (updateResponse.ok && state.success === false && state.running !== true) {
                            windowsUpdateRestartProbeRunning = false;
                            clearPendingWindowsUpdate();
                            windowsUpdateStatus = updatePayload.windows_update;
                            renderWindowsUpdateProgress(state);
                            refreshWindowsUpdateButton();
                            showToast(state.error || state.message || '升级失败，已恢复旧版本', 'error');
                            return;
                        }
                    }
                } catch (error) {
                    // 服务重启期间连接失败属于预期行为。
                }

                if (Date.now() - startedAt >= WINDOWS_UPDATE_RESTART_TIMEOUT_MS) {
                    windowsUpdateRestartProbeRunning = false;
                    showToast('应用重启超时，请检查程序目录中的旧版本备份', 'warning');
                    return;
                }
                window.setTimeout(probe, 1000);
            };

            window.setTimeout(probe, 700);
        }

        async function monitorWindowsUpdateResult() {
            if (windowsUpdateMonitorTimer) {
                window.clearTimeout(windowsUpdateMonitorTimer);
                windowsUpdateMonitorTimer = null;
            }
            try {
                const status = await loadWindowsUpdateStatus(true);
                const state = status?.state || {};
                renderWindowsUpdateProgress(state);
                if (state.stage === 'restarting') {
                    waitForWindowsUpdateRestart(state.target_version || currentVersionStatus?.latest_version || '');
                    return;
                }
                if (state.running) {
                    windowsUpdateMonitorTimer = window.setTimeout(
                        monitorWindowsUpdateResult,
                        WINDOWS_UPDATE_POLL_INTERVAL_MS
                    );
                    return;
                }
                if (state.success === false) {
                    showToast(state.error || state.message || 'Windows 在线升级失败', 'error');
                }
            } catch (error) {
                const targetVersion = String(
                    windowsUpdateStatus?.state?.target_version
                    || currentVersionStatus?.latest_version
                    || ''
                ).trim();
                if (windowsUpdateInteractionActive && targetVersion) {
                    waitForWindowsUpdateRestart(targetVersion);
                    return;
                }
                showToast(error?.message || 'Windows 升级状态获取失败', 'error');
            }
        }

        async function startWindowsUpdate() {
            const updateButton = document.getElementById('appVersionWindowsUpdateBtn');
            if (updateButton?.disabled) return;
            const targetVersion = String(currentVersionStatus?.latest_version || '').trim();
            if (!targetVersion) {
                showToast('未获取到目标版本', 'error');
                return;
            }
            if (!window.confirm(`将下载 ${targetVersion} 并自动重启应用，确认继续？`)) {
                return;
            }

            windowsUpdateInteractionActive = true;
            rememberPendingWindowsUpdate(targetVersion);
            markCurrentReleaseNoticeSeen();
            closeVersionPopover();
            if (currentVersionStatus) {
                renderReleaseNotice(currentVersionStatus);
            }
            showModal('releaseNoticeModal');
            renderWindowsUpdateProgress({
                running: true,
                stage: 'queued',
                target_version: targetVersion,
                message: '正在启动 Windows 在线升级',
            });
            scrollWindowsUpdateProgressIntoView();

            try {
                const response = await fetchWithTimeout('/api/windows-update', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({}),
                    timeoutMs: WINDOWS_UPDATE_REQUEST_TIMEOUT_MS,
                    timeoutMessage: 'Windows 在线升级启动超时',
                    credentials: 'same-origin'
                });
                const payload = await response.json().catch(() => ({}));
                if (!response.ok || !payload.success) {
                    throw new Error(payload.error || 'Windows 在线升级启动失败');
                }
                windowsUpdateStatus = payload.windows_update || windowsUpdateStatus;
                refreshWindowsUpdateButton();
                monitorWindowsUpdateResult();
            } catch (error) {
                clearPendingWindowsUpdate();
                windowsUpdateInteractionActive = false;
                renderWindowsUpdateProgress({
                    running: false,
                    stage: 'failed',
                    success: false,
                    target_version: targetVersion,
                    error: error?.message || 'Windows 在线升级启动失败',
                });
                showToast(error?.message || 'Windows 在线升级启动失败', 'error');
            }
        }

        async function cancelWindowsUpdate() {
            try {
                const response = await fetchWithTimeout('/api/windows-update/cancel', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({}),
                    timeoutMs: WINDOWS_UPDATE_REQUEST_TIMEOUT_MS,
                    timeoutMessage: '取消 Windows 在线升级超时',
                    credentials: 'same-origin'
                });
                const payload = await response.json().catch(() => ({}));
                if (!response.ok || !payload.success) {
                    throw new Error(payload.error || '当前升级阶段不能取消');
                }
                windowsUpdateStatus = payload.windows_update || windowsUpdateStatus;
                clearPendingWindowsUpdate();
                refreshWindowsUpdateButton();
                monitorWindowsUpdateResult();
            } catch (error) {
                showToast(error?.message || '取消 Windows 在线升级失败', 'error');
            }
        }

        function showCompletedWindowsUpdateNotice() {
            let completedVersion = '';
            try {
                completedVersion = localStorage.getItem(WINDOWS_UPDATE_COMPLETED_VERSION_KEY) || '';
                localStorage.removeItem(WINDOWS_UPDATE_COMPLETED_VERSION_KEY);
            } catch (error) {
                return;
            }
            if (completedVersion) {
                markReleaseNoticeSeen(completedVersion);
                showToast(`已升级到 ${completedVersion}`, 'success');
            }
        }

        window.startWindowsUpdate = startWindowsUpdate;
        window.cancelWindowsUpdate = cancelWindowsUpdate;

        function applyVersionStatus(versionStatus = {}) {
            const statusBadge = document.getElementById('appVersionStatus');
            const hintEl = document.getElementById('appVersionHint');
            const actionLink = document.getElementById('appVersionActionLink');
            const upgradeBadgeEl = document.getElementById('appVersionUpgradeBadge');
            const state = String(versionStatus.status || 'unknown').trim() || 'unknown';
            const badgeLabel = String(versionStatus.badge_label || '检查失败').trim() || '检查失败';
            const hint = String(versionStatus.hint || '暂时无法获取仓库版本信息').trim() || '暂时无法获取仓库版本信息';
            const updateUrl = String(versionStatus.update_url || '').trim();
            const defaultLabel = actionLink?.dataset.defaultLabel || '查看更新日志';
            currentVersionStatusState = state;
            currentVersionStatus = versionStatus;

            if (statusBadge) {
                statusBadge.dataset.state = state;
                statusBadge.textContent = badgeLabel;
            }

            if (hintEl) {
                hintEl.textContent = hint;
            }

            if (upgradeBadgeEl) {
                const shouldShowUpgradeBadge = state === 'update_available';
                upgradeBadgeEl.hidden = !shouldShowUpgradeBadge;
            }

            if (actionLink) {
                actionLink.href = updateUrl || actionLink.href;
                actionLink.textContent = state === 'update_available' ? '前往更新' : defaultLabel;
            }

            refreshDockerUpdateButton();
            refreshWindowsUpdateButton();
        }

        async function loadVersionStatus(forceRefresh = false) {
            if (versionStatusRequest && !forceRefresh) {
                return versionStatusRequest;
            }

            applyVersionStatus({
                status: 'checking',
                badge_label: '检查中',
                hint: '正在检查仓库版本...',
            });

            const requestUrl = forceRefresh ? '/api/version-status?refresh=1' : '/api/version-status';
            versionStatusRequest = fetchWithTimeout(requestUrl, {
                timeoutMs: VERSION_STATUS_REQUEST_TIMEOUT_MS,
                timeoutMessage: '检查更新超时',
            })
                .then(async (response) => {
                    const payload = await response.json().catch(() => ({}));
                    if (!response.ok || !payload.success || !payload.version_status) {
                        throw new Error(payload.error || '版本状态获取失败');
                    }
                    applyVersionStatus(payload.version_status);
                    showUpdateNoticeIfNeeded(payload.version_status);
                    return payload.version_status;
                })
                .catch(() => {
                    const fallbackStatus = {
                        status: 'unknown',
                        badge_label: '检查失败',
                        hint: '暂时无法获取仓库版本信息',
                    };
                    applyVersionStatus(fallbackStatus);
                    return fallbackStatus;
                })
                .finally(() => {
                    versionStatusRequest = null;
                });

            return versionStatusRequest;
        }

        window.toggleVersionPopover = toggleVersionPopover;
        window.copyAppVersion = copyAppVersion;
        window.startDockerUpdate = startDockerUpdate;

        function toggleNavbarActionsMenu() {
            if (!isMobileLayout()) return;

            const container = document.querySelector('.navbar-actions');
            if (!container) return;

            const willOpen = !container.classList.contains('is-open');
            closeMobilePanels();
            closeVersionPopover();
            container.classList.toggle('is-open', willOpen);
            document.getElementById('mobileNavMenuBtn')?.setAttribute('aria-expanded', willOpen ? 'true' : 'false');
        }

        function handleGlobalChromeClick(event) {
            if (!event.target.closest('.navbar-actions')) {
                closeNavbarActionsMenu();
            }
            if (!event.target.closest('.app-version')) {
                closeVersionPopover();
            }
        }

        function showMobileEmailDetail() {
            if (!isMobileLayout()) return;

            const panel = document.getElementById('emailListPanel');
            if (!panel) return;

            panel.classList.add('hidden');
            isListVisible = false;
            const toggleText = document.getElementById('toggleListText');
            if (toggleText) {
                toggleText.textContent = '显示列表';
            }
            closeMobilePanels();
            closeNavbarActionsMenu();
            updateMobileContext();
        }

        function syncResponsiveUI() {
            if (!isMobileLayout()) {
                closeMobilePanels();
                closeNavbarActionsMenu();

                const listPanel = document.getElementById('emailListPanel');
                if (listPanel) {
                    listPanel.classList.remove('hidden');
                }
                isListVisible = true;
                const toggleText = document.getElementById('toggleListText');
                if (toggleText) {
                    toggleText.textContent = '隐藏列表';
                }
            }

            updateMobileContext();
            scheduleEmailListLoadCheck(0);
        }

        // ==================== CSRF 防护 ====================

        const originalFetch = window.fetch.bind(window);

        // 初始化 CSRF Token
        let csrfRequest = null;

        function initCSRFToken(forceRefresh = false) {
            if (csrfToken && !forceRefresh) return Promise.resolve(csrfToken);
            if (!csrfRequest) {
                csrfRequest = requestCSRFToken().finally(() => { csrfRequest = null; });
            }
            return csrfRequest;
        }

        async function requestCSRFToken() {
            try {
                const response = await originalFetch('/api/csrf-token', {
                    cache: 'no-store',
                    credentials: 'same-origin',
                    headers: {
                        'Cache-Control': 'no-cache'
                    }
                });
                if (!response.ok) {
                    throw new Error(`CSRF token request failed: ${response.status}`);
                }
                const data = await response.json();
                csrfToken = data.csrf_token || null;
                if (data.csrf_disabled) {
                    console.warn('CSRF protection is disabled. Install flask-wtf for better security.');
                }
                return csrfToken;
            } catch (error) {
                console.error('Failed to initialize CSRF token:', error);
                return null;
            }
        }

        function appendCSRFHeader(options, token) {
            if (!token) {
                return;
            }

            if (options.headers instanceof Headers) {
                options.headers.set('X-CSRFToken', token);
                return;
            }

            options.headers = {
                ...(options.headers || {}),
                'X-CSRFToken': token
            };
        }

        async function isCSRFFailureResponse(response) {
            if (!response || response.status !== 400) {
                return false;
            }

            try {
                const contentType = response.headers.get('content-type') || '';
                if (contentType.includes('application/json')) {
                    const payload = await response.clone().json();
                    const errorMessage = String(
                        payload?.error || payload?.message || payload?.description || ''
                    );
                    return Boolean(payload?.csrf_error) || /csrf/i.test(errorMessage);
                }

                const bodyText = await response.clone().text();
                return /csrf/i.test(bodyText);
            } catch (error) {
                console.warn('Failed to inspect CSRF error response:', error);
                return false;
            }
        }

        async function fetchWithCSRF(url, options = {}, retrying = false) {
            const requestOptions = {
                credentials: 'same-origin',
                ...(options || {})
            };
            const method = String(requestOptions.method || 'GET').toUpperCase();

            if (method !== 'GET') {
                if (!csrfToken) {
                    await initCSRFToken();
                }
                appendCSRFHeader(requestOptions, csrfToken);
            }

            const response = await originalFetch(url, requestOptions);
            if (retrying || method === 'GET') {
                return response;
            }

            if (await isCSRFFailureResponse(response)) {
                csrfToken = null;
                const refreshedToken = await initCSRFToken(true);
                if (refreshedToken) {
                    const retryOptions = {
                        credentials: 'same-origin',
                        ...(options || {})
                    };
                    appendCSRFHeader(retryOptions, refreshedToken);
                    return fetchWithCSRF(url, retryOptions, true);
                }
            }

            return response;
        }

        // 包装 fetch 请求，自动添加 CSRF Token
        window.fetch = function (url, options = {}) {
            return fetchWithCSRF(url, options);
        };

        function applyInboxPreferences(settings) {
            setAppTimeZone(settings.app_timezone);
            setShowAccountCreatedAt(String(settings.show_account_created_at) !== 'false');
            setShowAccountSortOrder(String(settings.show_account_sort_order) === 'true');
            setShowGroupId(String(settings.show_group_id) !== 'false');
            setShowProjectManagement(String(settings.show_project_management) === 'true');
            setNormalMailLocalRetentionEnabled(String(settings.normal_mail_local_retention_enabled) === 'true');
        }

        const managementScripts = new Map();
        // 两个工作区共用一次导航选择，脚本下载仍分别缓存。
        const workspaceNavigation = { pending: null };

        function loadManagementScript(name) {
            const module = managementScripts.get(name);
            if (module.loading) return module.loading;
            module.loading = new Promise(resolve => {
                const script = document.createElement('script');
                script.src = module.src;
                script.onload = () => {
                    if (module.panel) {
                        const template = document.getElementById(module.panel);
                        template.replaceWith(template.content);
                    }
                    if (module.bind) window[module.bind]();
                    resolve(true);
                };
                script.onerror = () => {
                    script.remove();
                    module.loading = null;
                    showToast('管理功能加载失败，请重试', 'error');
                    resolve(false);
                };
                document.head.appendChild(script);
            });
            return module.loading;
        }

        function initManagementScripts() {
            // 保留模板上的入口名称，经典脚本加载后会以实际函数替换入口。
            const scripts = document.getElementById('managementScripts').content.querySelectorAll('script');
            for (const script of scripts) {
                const { module, actions, panel, bind } = script.dataset;
                const state = { src: script.getAttribute('src'), panel, bind };
                managementScripts.set(module, state);
                const navigation = module === 'forwarding' || module === 'strategy' ? workspaceNavigation : state;
                for (const name of actions.split(' ')) {
                    const open = async (...args) => {
                        const request = {};
                        navigation.pending = request;
                        if (!await loadManagementScript(module) || navigation.pending !== request) return;
                        if (window[name] === open) {
                            showToast('管理脚本版本不匹配，请刷新页面', 'error');
                            return;
                        }
                        return window[name](...args);
                    };
                    window[name] = open;
                }
            }

            function restoreWorkspace() {
                // 浏览器返回时让尚未加载完的旧页面入口失效。
                workspaceNavigation.pending = null;
                managementScripts.forEach(state => { state.pending = null; });
                const { pathname, searchParams } = new URL(window.location.href);
                if (pathname === '/forwarding') {
                    showForwardingManagement(searchParams.get('forwarding_tab') || 'policies', false);
                } else if (pathname === '/refresh-strategy') {
                    showRefreshStrategyManagement(false);
                } else {
                    if (typeof hideForwardingManagement === 'function') hideForwardingManagement(false);
                    if (typeof hideRefreshStrategyManagement === 'function') hideRefreshStrategyManagement(false);
                }
            }
            window.addEventListener('popstate', restoreWorkspace);
            restoreWorkspace();
        }

        // 初始化
        document.addEventListener('DOMContentLoaded', function () {
            initTheme();
            void initCSRFToken();
            applyInboxPreferences(window.OUTLOOK_EMAIL_CONFIG.preferences);
            initManagementScripts();
            ensureForwardingSettingsUI();
            bindPersistentButtonHandlers();
            document.addEventListener('click', closeAccountActionMenus);
            document.addEventListener('click', handleGlobalChromeClick);
            document.addEventListener('click', handleGlobalTagFilterClick);
            document.addEventListener('click', handleGlobalImportTagClick);
            document.addEventListener('click', handleGlobalEditTagClick);
            
            // Dropdown menu click handling (for batch actions and navbar settings)
            document.addEventListener('click', function(e) {
                // Batch action dropdowns
                const activeBatchDropdown = e.target.closest('.batch-dropdown');
                const batchToggle = e.target.closest('.batch-dropdown .dropdown-toggle');
                
                document.querySelectorAll('.batch-dropdown').forEach(dropdown => {
                    if (dropdown !== activeBatchDropdown) {
                        dropdown.classList.remove('is-open');
                    }
                });
                
                if (batchToggle && activeBatchDropdown) {
                    activeBatchDropdown.classList.toggle('is-open');
                    e.stopPropagation();
                }

                // Navbar dropdowns
                const activeNavDropdown = e.target.closest('.navbar-dropdown');
                const navToggle = e.target.closest('.navbar-dropdown .dropdown-toggle');
                
                document.querySelectorAll('.navbar-dropdown').forEach(dropdown => {
                    if (dropdown !== activeNavDropdown) {
                        dropdown.classList.remove('is-open');
                    }
                });
                
                if (navToggle && activeNavDropdown) {
                    activeNavDropdown.classList.toggle('is-open');
                    e.stopPropagation();
                }
            });

            document.getElementById('importImapHost')?.addEventListener('input', updateImportHint);
            document.getElementById('importImapPort')?.addEventListener('input', updateImportHint);
            document.getElementById('oauthEmailInput')?.addEventListener('input', invalidateRefreshTokenPreview);
            document.getElementById('oauthPasswordInput')?.addEventListener('input', invalidateRefreshTokenPreview);
            document.getElementById('redirectUrlInput')?.addEventListener('input', invalidateRefreshTokenPreview);
            document.getElementById('navbarActionsMenu')?.addEventListener('click', function (event) {
                if (event.target.closest('.navbar-btn')) {
                    closeNavbarActionsMenu();
                }
            });
            document.getElementById('mobileNavMenuBtn')?.addEventListener('click', function () {
                toggleNavbarActionsMenu();
            });
            document.getElementById('mobileGroupBtn')?.addEventListener('click', function () {
                toggleMobilePanel('group');
            });
            document.getElementById('mobileAccountBtn')?.addEventListener('click', function () {
                toggleMobilePanel('account');
            });
            document.getElementById('mobileListBtn')?.addEventListener('click', function () {
                showEmailList();
            });
            document.getElementById('mobilePanelScrim')?.addEventListener('click', function () {
                closeMobilePanels();
            });
            window.addEventListener('resize', function () {
                clearTimeout(responsiveUiResizeTimer);
                responsiveUiResizeTimer = window.setTimeout(syncResponsiveUI, 120);
            });
            document.addEventListener('keydown', function (event) {
                if (event.key === 'Escape') {
                    closeVersionPopover();
                }
            });

            closeAllModals(); // 修复：应用启动时关闭所有模态框，防止浏览器缓存导致残留的模态框背景层
            loadVersionStatus();
            loadDockerUpdateStatus();
            loadWindowsUpdateStatus().then(status => {
                let pendingVersion = '';
                try {
                    pendingVersion = localStorage.getItem(WINDOWS_UPDATE_PENDING_VERSION_KEY) || '';
                } catch (error) {
                    pendingVersion = '';
                }
                if (pendingVersion && status?.state?.running) {
                    windowsUpdateInteractionActive = true;
                    showModal('releaseNoticeModal');
                    monitorWindowsUpdateResult();
                }
            }).catch(() => {});
            showCompletedWindowsUpdateNotice();
            loadGroups();
            if (typeof loadTags === 'function') {
                loadTags();
            }
            initColorPicker();
            initEmailListScroll();
            initAccountListScroll();
            initAccountPageSizeSelect();
            initAccountSearchScopeSelect();
            initAccountSearchInput();
            if (typeof initAccountSelectionGestures === 'function') {
                initAccountSelectionGestures();
            }
            window.addEventListener('pointermove', handleGlobalGroupPointerMove, { passive: false });
            window.addEventListener('pointerup', handleGlobalGroupPointerUp);
            window.addEventListener('pointercancel', handleGlobalGroupPointerUp);

            // 绑定搜索框事件
            const searchInput = document.getElementById('globalSearch');
            if (searchInput) {
                const debouncedSearch = debounce((value) => {
                    searchAccounts(value);
                }, 300);
                searchInput.addEventListener('input', function (event) {
                    accountListRequestSeq++;
                    saveAccountSearchQueryPreference(event.target.value);
                    debouncedSearch(event.target.value);
                });
            }

            // 初始化折叠状态和极简模式状态
            initGroupPanelCollapseState();
            initAccountMinimalModeState();

            syncResponsiveUI();
            handleExtensionLaunchHash();
        });

        function handleExtensionLaunchHash() {
            const action = String(window.location.hash || '').replace(/^#/, '').trim().toLowerCase();
            if (!action) {
                return;
            }

            const actions = {
                'settings': () => typeof showSettingsModal === 'function' && showSettingsModal(),
                'refresh': () => typeof showRefreshModal === 'function' && showRefreshModal(true),
                'export': () => typeof showExportModal === 'function' && showExportModal(),
                'import': () => typeof showAddAccountModal === 'function' && showAddAccountModal(),
                'oauth': () => typeof showGetRefreshTokenModal === 'function' && showGetRefreshTokenModal(),
                'tags': () => typeof showTagManagementModal === 'function' && showTagManagementModal(),
            };

            const openAction = actions[action];
            if (!openAction) {
                return;
            }

            window.setTimeout(openAction, 250);
        }

        function getCurrentReleaseNoticeVersion() {
            const modalVersion = document.getElementById('releaseNoticeModal')?.dataset?.latestVersion;
            return String(modalVersion || '').trim();
        }

        function getSeenReleaseNoticeVersion() {
            try {
                return localStorage.getItem(UPDATE_NOTICE_SEEN_VERSION_KEY) || '';
            } catch (error) {
                return '';
            }
        }

        function markReleaseNoticeSeen(version) {
            try {
                localStorage.setItem(UPDATE_NOTICE_SEEN_VERSION_KEY, String(version || ''));
            } catch (error) {
                // localStorage 不可用时不阻断主界面。
            }
        }

        function renderReleaseNotice(versionStatus = {}) {
            const modal = document.getElementById('releaseNoticeModal');
            if (!modal) {
                return false;
            }

            const currentVersion = String(versionStatus.current_version || '').trim();
            const latestVersion = String(versionStatus.latest_version || '').trim();
            const updateUrl = String(versionStatus.update_url || versionStatus.changelog_url || '').trim();
            const changelogUrl = String(versionStatus.changelog_url || updateUrl || '').trim();
            const releaseNotes = versionStatus.release_notes || {};
            const noteEntries = Array.isArray(releaseNotes.entries) && releaseNotes.entries.length > 0
                ? releaseNotes.entries.slice(0, 3)
                : [{
                    title: releaseNotes.title || latestVersion || '更新内容',
                    items: Array.isArray(releaseNotes.items) ? releaseNotes.items : [],
                }];
            const hint = String(versionStatus.hint || '发现新版本').trim();

            modal.dataset.latestVersion = latestVersion;

            const summaryEl = document.getElementById('releaseNoticeVersionSummary');
            if (summaryEl) {
                summaryEl.textContent = `当前版本：${currentVersion || '-'} / 最新版本：${latestVersion || '-'}`;
            }

            const listEl = document.getElementById('releaseNoticeNotesList');
            if (listEl) {
                const cards = noteEntries
                    .map((entry, index) => {
                        const entryTitle = String(entry?.title || (index === 0 ? latestVersion : '更新内容')).trim();
                        const entryItems = Array.isArray(entry?.items) ? entry.items : [];
                        const itemsMarkup = entryItems.length > 0
                            ? entryItems.map(item => `<li>${escapeHtml(String(item || ''))}</li>`).join('')
                            : '<li>暂时无法获取更新内容，可查看完整更新日志。</li>';
                        const badgeMarkup = index === 0 ? '<span class="release-notice-badge">最新</span>' : '';
                        return `
                            <div class="release-notice-card release-notice-entry">
                                <div class="release-notice-entry-header">
                                    <div class="release-notice-card-title">${escapeHtml(entryTitle)}</div>
                                    ${badgeMarkup}
                                </div>
                                <ul>${itemsMarkup}</ul>
                            </div>
                        `;
                    })
                    .join('');
                listEl.innerHTML = cards || `
                    <div class="release-notice-card release-notice-entry">
                        <div class="release-notice-entry-header">
                            <div class="release-notice-card-title">更新内容</div>
                            <span class="release-notice-badge">最新</span>
                        </div>
                        <ul><li>暂时无法获取更新内容，可查看完整更新日志。</li></ul>
                    </div>
                `;
            }

            const hintEl = document.getElementById('releaseNoticeHint');
            if (hintEl) {
                hintEl.textContent = `${hint}。此提示每个新版本只会显示一次。`;
            }

            const changelogLink = document.getElementById('releaseNoticeChangelogLink');
            if (changelogLink && changelogUrl) {
                changelogLink.href = changelogUrl;
            }

            const updateLink = document.getElementById('releaseNoticeUpdateLink');
            if (updateLink && updateUrl) {
                updateLink.href = updateUrl;
            }

            return true;
        }

        function showUpdateNoticeIfNeeded(versionStatus = {}) {
            const latestVersion = String(versionStatus.latest_version || '').trim();
            if (String(versionStatus.status || '') !== 'update_available' || !latestVersion) {
                return;
            }

            if (getSeenReleaseNoticeVersion() === latestVersion) {
                return;
            }

            if (!renderReleaseNotice(versionStatus)) {
                return;
            }
            showModal('releaseNoticeModal');
        }

        function markCurrentReleaseNoticeSeen() {
            const currentVersion = getCurrentReleaseNoticeVersion();
            if (currentVersion) {
                markReleaseNoticeSeen(currentVersion);
            }
        }

        function dismissReleaseNotice() {
            markCurrentReleaseNoticeSeen();
            hideModal('releaseNoticeModal');
        }

        window.dismissReleaseNotice = dismissReleaseNotice;
        window.markCurrentReleaseNoticeSeen = markCurrentReleaseNoticeSeen;

        function closeAccountActionMenus() {
            document.querySelectorAll('.account-item.menu-open').forEach(item => {
                item.classList.remove('menu-open');
            });
        }

        function closeTagFilterDropdown() {
            document.getElementById('tagFilterDropdown')?.classList.remove('open');
        }

        function handleGlobalTagFilterClick(event) {
            if (!event.target.closest('#tagFilterDropdown')) {
                closeTagFilterDropdown();
            }
        }

        function closeImportTagDropdown() {
            document.getElementById('importTagFilterDropdown')?.classList.remove('open');
        }

        function handleGlobalImportTagClick(event) {
            if (!event.target.closest('#importTagFilterDropdown')) {
                closeImportTagDropdown();
            }
        }

        function closeEditTagDropdown() {
            document.getElementById('editTagFilterDropdown')?.classList.remove('open');
        }

        function handleGlobalEditTagClick(event) {
            if (!event.target.closest('#editTagFilterDropdown')) {
                closeEditTagDropdown();
            }
        }

        function toggleAccountActionMenu(toggleBtn) {
            const accountItem = toggleBtn?.closest('.account-item');
            if (!accountItem) return;

            const shouldOpen = !accountItem.classList.contains('menu-open');
            closeAccountActionMenus();
            if (shouldOpen) {
                accountItem.classList.add('menu-open');
            }
        }

        function bindPersistentButtonHandlers() {
            const accountList = document.getElementById('accountList');
            if (accountList && !accountList.dataset.boundActions) {
                accountList.dataset.boundActions = 'true';
                accountList.addEventListener('click', async function (event) {
                    const menuToggle = event.target.closest('[data-account-menu-toggle]');
                    if (menuToggle) {
                        event.preventDefault();
                        event.stopPropagation();
                        toggleAccountActionMenu(menuToggle);
                        return;
                    }

                    const actionBtn = event.target.closest('[data-account-action]');
                    if (!actionBtn) return;

                    event.preventDefault();
                    event.stopPropagation();
                    closeAccountActionMenus();

                    const action = actionBtn.dataset.accountAction;
                    const accountId = parseInt(actionBtn.dataset.accountId || '0', 10);
                    const accountEmail = actionBtn.dataset.accountEmail || '';
                    const accountStatus = actionBtn.dataset.accountStatus || 'active';

                    if (action === 'copy') {
                        copyEmail(accountEmail);
                    } else if (action === 'share') {
                        showCreateEmailShareModal(accountId, accountEmail);
                    } else if (action === 'forwardingLogs') {
                        showAccountForwardingLogs(accountId, accountEmail);
                    } else if (action === 'toggleStatus') {
                        toggleAccountStatus(accountId, accountStatus);
                    } else if (action === 'outlookAutoAuth') {
                        if (await loadManagementScript('uploads')) {
                            await queueAccountForOutlookAutoAuth(accountId, accountEmail);
                        }
                    } else if (action === 'edit') {
                        showEditAccountModal(accountId);
                    } else if (action === 'delete') {
                        deleteAccount(accountId, accountEmail);
                    }
                });
            }
        }

        // 初始化颜色选择器
        function initColorPicker() {
            document.querySelectorAll('.color-option').forEach(option => {
                if (option.dataset.colorPickerBound === 'true') {
                    return;
                }

                option.dataset.colorPickerBound = 'true';
                option.addEventListener('click', function () {
                    document.querySelectorAll('.color-option').forEach(o => o.classList.remove('selected'));
                    this.classList.add('selected');
                    selectedColor = this.dataset.color;
                    // 同步更新自定义颜色输入框
                    document.getElementById('customColorInput').value = selectedColor;
                    document.getElementById('customColorHex').value = selectedColor;
                });
            });
        }

        // 初始化邮件列表滚动监听
        function initEmailListScroll() {
            const emailList = document.getElementById('emailList');
            if (!emailList) return;

            emailList.addEventListener('scroll', maybeLoadMoreEmails, { passive: true });
        }

        // 加载更多邮件
        function buildLoadMoreEmailsUrl(nextSkip) {
            const query = new URLSearchParams({
                method: currentMethod,
                folder: currentFolder,
                skip: String(nextSkip),
                top: '20'
            });
            const cache = getEmailListCacheEntry(currentAccount, currentFolder);
            if (currentMethod === 'local' || cache?.local_retention === true) {
                query.set('source', 'local');
            }
            return `/api/emails/${encodeURIComponent(currentAccount)}?${query.toString()}`;
        }

        async function loadMoreEmails() {
            if (isLoadingMore || !hasMoreEmails) return;
            if (currentMethod === 'cloudflare-admin') {
                if (typeof loadMoreCloudflareGlobalMessages === 'function') {
                    return loadMoreCloudflareGlobalMessages();
                }
                return;
            }

            if (typeof hasPendingNewMailSync === 'function'
                && typeof applyPendingNewMailSync === 'function'
                && hasPendingNewMailSync(currentAccount, currentFolder)) {
                applyPendingNewMailSync();
            }

            const requestContext = {
                account: currentAccount,
                folder: currentFolder,
                requestId: emailListRequestSeq
            };
            isLoadingMore = true;
            const nextSkip = Math.max(Number(currentSkip) || 0, Array.isArray(currentEmails) ? currentEmails.length : 0);
            currentSkip = nextSkip;

            // 在列表底部显示加载状态
            const emailList = document.getElementById('emailList');
            const loadingDiv = document.createElement('div');
            loadingDiv.className = 'loading loading-small';
            loadingDiv.id = 'loadingMore';
            loadingDiv.innerHTML = '<div class="loading-spinner"></div>';
            emailList.appendChild(loadingDiv);

            // 禁用按钮
            const refreshBtn = document.querySelector('.refresh-btn');
            const folderTabs = document.querySelectorAll('.folder-tab');
            if (refreshBtn) {
                refreshBtn.disabled = true;
            }
            folderTabs.forEach(tab => tab.disabled = true);

            try {
                const response = await fetchWithTimeout(
                    buildLoadMoreEmailsUrl(nextSkip),
                    {
                        timeoutMs: EMAIL_LIST_REQUEST_TIMEOUT_MS,
                        timeoutMessage: '加载更多邮件超时，请稍后重试'
                    }
                );
                const data = await response.json();

                if (!isCurrentMailboxContext(requestContext)) return;

                if (data.success && data.emails.length > 0) {
                    // 追加新邮件到列表
                    const appendFrom = currentEmails.length;
                    currentEmails = currentEmails.concat(data.emails);
                    hasMoreEmails = data.has_more;
                    currentSkip = currentEmails.length;

                    // 移除加载状态
                    const loadingEl = document.getElementById('loadingMore');
                    if (loadingEl) loadingEl.remove();

                    renderEmailList(currentEmails, appendFrom);

                    // 更新邮件数量
                    document.getElementById('emailCount').textContent = `(${currentEmails.length})`;

                    // 更新缓存
                    if (currentAccount && !isTempEmailGroup) {
                        const cacheKey = `${currentAccount}_${currentFolder}`;
                        if (emailListCache[cacheKey]) {
                            emailListCache[cacheKey].emails = currentEmails;
                            emailListCache[cacheKey].has_more = hasMoreEmails;
                            emailListCache[cacheKey].skip = currentSkip;
                            emailListCache[cacheKey].derived_from = null;
                            emailListCache[cacheKey].method = currentMethod;
                            if (data.method) {
                                emailListCache[cacheKey].method_label = data.method;
                            }
                            if (data.local_retention === true) {
                                emailListCache[cacheKey].local_retention = true;
                                emailListCache[cacheKey].local_retention_count = Number(data.count) || currentEmails.length;
                            }
                            if (currentFolder === 'all' && data.folder_summaries) {
                                emailListCache[cacheKey].folder_summaries = mergeFolderSummaries(
                                    emailListCache[cacheKey].folder_summaries,
                                    data.folder_summaries,
                                    { appendFetchedCount: true }
                                );
                            }
                        } else {
                            emailListCache[cacheKey] = {
                                emails: currentEmails,
                                has_more: hasMoreEmails,
                                skip: currentSkip,
                                method: currentMethod,
                                method_label: data.method || currentMethod,
                                derived_from: null,
                                local_retention: data.local_retention === true,
                                local_retention_count: Number(data.count) || currentEmails.length,
                                folder_summaries: currentFolder === 'all'
                                    ? normalizeFolderSummaries(data.folder_summaries)
                                    : undefined
                            };
                        }
                    }

                    scheduleEmailListLoadCheck(80);
                } else {
                    hasMoreEmails = false;
                    currentSkip = Array.isArray(currentEmails) ? currentEmails.length : nextSkip;
                    // 显示"没有更多邮件"
                    const loadingEl = document.getElementById('loadingMore');
                    if (loadingEl) {
                        loadingEl.innerHTML = '<div style="text-align:center;padding:20px;color:#999;font-size:13px;">没有更多邮件了</div>';
                    }
                }
            } catch (error) {
                if (isCurrentMailboxContext(requestContext)) {
                    loadingDiv.remove();
                    showToast(isTimeoutAbortError(error) ? '加载更多邮件超时' : '加载失败', 'error');
                }
            } finally {
                if (isCurrentMailboxContext(requestContext)) {
                    isLoadingMore = false;
                    // 启用按钮
                    if (refreshBtn) {
                        refreshBtn.disabled = false;
                    }
                    folderTabs.forEach(tab => tab.disabled = false);
                }
            }
        }

        // 切换文件夹（自动触发查询）
        function switchFolder(folder) {
            if (currentFolder === folder) return;

            currentFolder = folder;
            currentEmailId = null;
            currentEmailDetail = null;
            beginMailboxListContextChange();

            // 更新按钮状态
            document.querySelectorAll('.folder-tab').forEach(tab => {
                tab.classList.toggle('active', tab.dataset.folder === folder);
            });

            const cache = getEmailListCacheEntry(currentAccount, folder);

            // 检查是否有缓存
            if (cache) {
                applyEmailListCache(cache, { scheduleLoadCheck: false, account: currentAccount, folder });
            } else {
                // 清空邮件列表，显示提示
                document.getElementById('emailList').innerHTML = `
                    <div class="empty-state">
                        <div class="empty-state-icon">📬</div>
                        <div class="empty-state-text">正在自动刷新${getFolderDisplayName(folder)}...</div>
                    </div>
                `;
                document.getElementById('emailCount').textContent = '';
                document.getElementById('methodTag').style.display = 'none';

                // 重置分页状态
                currentEmails = [];
                currentSkip = 0;
                hasMoreEmails = true;
            }

            document.getElementById('emailDetail').innerHTML = `
                <div class="empty-state">
                    <div class="empty-state-icon">📄</div>
                    <div class="empty-state-text">选择一封邮件查看详情</div>
                </div>
            `;
            document.getElementById('emailDetailToolbar').style.display = 'none';

            // 切换文件夹后自动刷新对应列表
            if (currentAccount && !isTempEmailGroup && !cache) {
                loadEmails(currentAccount);
            }
        }

        // 选择自定义颜色（颜色选择器）
        function selectCustomColor(color) {
            selectedColor = color;
            document.getElementById('customColorHex').value = color;
            // 取消预设颜色的选中状态
            document.querySelectorAll('.color-option').forEach(o => o.classList.remove('selected'));
        }

        // 选择自定义颜色（十六进制输入）
        function selectCustomColorHex(value) {
            // 验证十六进制颜色格式
            const hexPattern = /^#[0-9A-Fa-f]{6}$/;
            if (hexPattern.test(value)) {
                selectedColor = value;
                document.getElementById('customColorInput').value = value;
                // 取消预设颜色的选中状态
                document.querySelectorAll('.color-option').forEach(o => o.classList.remove('selected'));
            } else {
                showToast('请输入有效的十六进制颜色（如 #FF5500）', 'error');
            }
        }

        // 显示消息提示
        function showToast(message, type = 'info', errorDetail = null) {
            const toast = document.getElementById('toast');
            toast.innerHTML = '';

            // Message span
            const messageSpan = document.createElement('span');
            messageSpan.textContent = message;
            toast.appendChild(messageSpan);

            if (errorDetail && type === 'error') {
                const detailLink = document.createElement('a');
                detailLink.href = 'javascript:void(0)';
                detailLink.textContent = ' [详情]';
                detailLink.style.color = '#ffdddd';
                detailLink.style.textDecoration = 'underline';
                detailLink.style.marginLeft = '8px';
                detailLink.onclick = function (e) {
                    e.stopPropagation();
                    showErrorDetailModal(errorDetail);
                };
                toast.appendChild(detailLink);

                // Ensure the toast remains visible long enough for the user to click the link
                clearTimeout(toast.timer);
                toast.timer = setTimeout(() => {
                    toast.className = 'toast';
                }, 8000); // 8 seconds for errors with details
            } else {
                clearTimeout(toast.timer);
                toast.timer = setTimeout(() => {
                    toast.className = 'toast';
                }, 3000); // 3 seconds for regular messages
            }
            toast.className = 'toast show ' + type;
        }

        function updateModalBodyState() {
            const hasVisibleModal = !!document.querySelector('.modal.show, .fullscreen-email-modal.show');
            document.body.style.overflow = hasVisibleModal ? 'hidden' : '';
        }

        function setModalVisible(modalId, visible) {
            const modal = document.getElementById(modalId);
            if (!modal) return null;
            modal.classList.toggle('show', visible);
            modal.style.display = visible ? 'flex' : 'none';
            modal.setAttribute('aria-hidden', visible ? 'false' : 'true');
            updateModalBodyState();
            return modal;
        }

        function hideModal(modalId) {
            return setModalVisible(modalId, false);
        }

        // 通用确认模态框 - 替代原生 confirm()
        let _genericConfirmResolve = null;

        function showConfirmModal(message, { title = "确认操作", confirmText = "确认", danger = true } = {}) {
            return new Promise((resolve) => {
                _genericConfirmResolve = resolve;
                document.getElementById('genericConfirmTitle').textContent = title;
                document.getElementById('genericConfirmMsg').textContent = message;
                const btn = document.getElementById('genericConfirmBtn');
                btn.textContent = confirmText;
                btn.className = danger ? 'btn btn-danger' : 'btn btn-primary';
                closeNavbarActionsMenu();
                closeMobilePanels();
                setModalVisible('genericConfirmModal', true);
            });
        }

        function resolveGenericConfirm() {
            hideModal('genericConfirmModal');
            if (_genericConfirmResolve) {
                _genericConfirmResolve(true);
                _genericConfirmResolve = null;
            }
        }

        function hideGenericConfirmModal() {
            hideModal('genericConfirmModal');
            if (_genericConfirmResolve) {
                _genericConfirmResolve(false);
                _genericConfirmResolve = null;
            }
        }
        function showModal(modalId) {
            closeNavbarActionsMenu();
            closeMobilePanels();
            closeAllModals();
            return setModalVisible(modalId, true);
        }

        // 显示刷新错误信息
        function showRefreshError(accountId, errorMessage, accountEmail, accountType = 'outlook') {
            showModal('refreshErrorModal');
            document.getElementById('refreshErrorEmail').textContent = `账号：${accountEmail || '未知'}`;
            document.getElementById('refreshErrorMessage').textContent = errorMessage;
            const reauthorizeBtn = document.getElementById('reauthorizeAccountFromErrorBtn');
            const canReauthorize = !!accountId && String(accountType || 'outlook').toLowerCase() !== 'imap';
            if (reauthorizeBtn) {
                reauthorizeBtn.style.display = canReauthorize ? '' : 'none';
                reauthorizeBtn.onclick = function () {
                    hideRefreshErrorModal();
                    showReauthorizeAccountModal({ id: accountId, email: accountEmail || '' });
                };
            }
            document.getElementById('editAccountFromErrorBtn').onclick = function () {
                hideRefreshErrorModal();
                showEditAccountModal(accountId);
            };
        }

        async function triggerForwardingCheck() {
            const triggerBtn = document.getElementById('triggerForwardingCheckBtn');
            if (!triggerBtn || triggerBtn.disabled) return;

            const originalText = triggerBtn.textContent;
            triggerBtn.disabled = true;
            triggerBtn.textContent = '触发中...';

            try {
                if (!csrfToken) {
                    await initCSRFToken();
                }

                const response = await fetch('/api/accounts/trigger-forwarding-check', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({})
                });
                const data = await response.json();

                if (data.success) {
                    showToast(data.message || '已触发一次转发检查', 'success');
                    loadForwardingLogs();
                    loadFailedForwardingLogs();
                } else {
                    showToast(data.error || data.message || '触发转发检查失败', 'error');
                }
            } catch (error) {
                showToast('触发转发检查失败', 'error');
            } finally {
                triggerBtn.disabled = false;
                triggerBtn.textContent = originalText;
            }
        }

        async function showAccountForwardingLogs(accountId, accountEmail) {
            currentForwardingLogAccountId = accountId;
            currentForwardingLogAccountEmail = accountEmail || '';
            const title = document.getElementById('accountForwardingLogsTitle');
            title.textContent = `${accountEmail || '该账号'} 的转发日志`;
            showModal('accountForwardingLogsModal');
            await loadAccountForwardingLogs();
        }

        async function loadAccountForwardingLogs() {
            const listEl = document.getElementById('accountForwardingLogsList');
            const failedOnly = !!document.getElementById('accountForwardingLogsFailedOnly')?.checked;
            const cursorValueEl = document.getElementById('accountForwardingCursorValue');
            const cursorHintEl = document.getElementById('accountForwardingCursorHint');
            if (!currentForwardingLogAccountId) {
                listEl.innerHTML = '<div style="padding: 20px; text-align: center; color: #666;">未选择账号</div>';
                if (cursorValueEl) {
                    cursorValueEl.textContent = '-';
                }
                return;
            }

            listEl.innerHTML = '<div style="padding: 20px; text-align: center; color: #666;">加载中...</div>';

            try {
                const suffix = failedOnly ? '&failed_only=1' : '';
                const response = await fetch(`/api/accounts/${currentForwardingLogAccountId}/forwarding-logs?limit=100${suffix}`);
                const data = await response.json();
                if (!data.success || !Array.isArray(data.logs)) {
                    throw new Error('加载失败');
                }
                let account = data.account || {};
                if (!Object.keys(account).length) {
                    try {
                        const accountResp = await fetch(`/api/accounts/${currentForwardingLogAccountId}`);
                        const accountData = await accountResp.json();
                        if (accountData.success && accountData.account) {
                            account = accountData.account;
                        }
                    } catch (fallbackError) {
                        console.warn('加载账号转发元信息失败:', fallbackError);
                    }
                }
                if (cursorValueEl) {
                    cursorValueEl.textContent = account.forward_last_checked_at
                        ? formatDateTime(account.forward_last_checked_at)
                        : '未设置';
                }
                if (cursorHintEl) {
                    cursorHintEl.textContent = '回退游标后，按当前通知来源规则与时间范围补扫最近邮件；已成功投递的邮件仍会去重。';
                }
                if (data.logs.length === 0) {
                    listEl.innerHTML = `<div style="padding: 20px; text-align: center; color: #666;">${failedOnly ? '该账号暂无失败转发日志' : '该账号暂无转发日志'}</div>`;
                    return;
                }

                let html = '';
                data.logs.forEach(log => {
                    const statusColor = log.status === 'success' ? '#28a745' : '#dc3545';
                    const statusText = log.status === 'success' ? '成功' : '失败';
                    html += `
                        <div style="padding: 12px; border-bottom: 1px solid #e5e5e5;">
                            <div style="display: flex; justify-content: space-between; gap: 8px; margin-bottom: 6px;">
                                <div style="font-weight: 600;">${escapeHtml(log.account_email || currentForwardingLogAccountEmail || '-')}</div>
                                <div style="font-size: 12px; color: ${statusColor}; font-weight: 600;">${statusText}</div>
                            </div>
                            <div style="font-size: 12px; color: #666; line-height: 1.7;">
                                <div>渠道：${escapeHtml(log.channel || '-')}</div>
                                <div>邮件 ID：${escapeHtml(log.message_id || '-')}</div>
                                <div>时间：${formatDateTime(log.created_at)}</div>
                            </div>
                            ${log.error_message ? `<div style="font-size: 12px; color: #dc3545; margin-top: 6px; padding: 6px; background-color: #fff5f5; border-radius: 4px;">${escapeHtml(log.error_message)}</div>` : ''}
                        </div>
                    `;
                });
                listEl.innerHTML = html;
            } catch (error) {
                if (cursorValueEl) {
                    cursorValueEl.textContent = '加载失败';
                }
                listEl.innerHTML = '<div style="padding: 20px; text-align: center; color: #dc3545;">加载账号转发日志失败</div>';
            }
        }

        async function resetAccountForwardCursor() {
            if (!currentForwardingLogAccountId) return;

            const btn = document.getElementById('resetAccountForwardingCursorBtn');
            const originalText = btn?.textContent || '回退游标并重扫';

            if (!(await showConfirmModal(`确定要回退 ${currentForwardingLogAccountEmail || '该账号'} 的转发游标，并立即重扫最近邮件吗？\n\n已成功转发过的邮件仍会因为去重记录被跳过。`, { title: '回退转发游标', confirmText: '确认回退' }))) {
                return;
            }

            if (btn) {
                btn.disabled = true;
                btn.textContent = '处理中...';
            }

            try {
                if (!csrfToken) {
                    await initCSRFToken();
                }

                const response = await fetch(`/api/accounts/${currentForwardingLogAccountId}/forwarding/reset-cursor`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        mode: 'window',
                        trigger_check: true
                    })
                });
                const data = await response.json();
                if (!data.success) {
                    throw new Error(data.error || '重置转发游标失败');
                }

                showToast(data.message || '已回退转发游标并触发检查', 'success');
                await loadAccountForwardingLogs();
                loadForwardingLogs();
                loadFailedForwardingLogs();
            } catch (error) {
                showToast(error.message || '重置转发游标失败', 'error');
            } finally {
                if (btn) {
                    btn.disabled = false;
                    btn.textContent = originalText;
                }
            }
        }

        function toggleAccountForwardingLogFilter() {
            if (!currentForwardingLogAccountId) return;
            loadAccountForwardingLogs();
        }

        function hideAccountForwardingLogs() {
            hideModal('accountForwardingLogsModal');
        }

        // 隐藏刷新错误模态框
        function hideRefreshErrorModal() {
            hideModal('refreshErrorModal');
        }

        // ==================== 统一错误处理相关 ====================

        function escapeHtml(value) {
            return String(value || '')
                .replace(/&/g, '&amp;')
                .replace(/</g, '&lt;')
                .replace(/>/g, '&gt;')
                .replace(/"/g, '&quot;')
                .replace(/'/g, '&#39;');
        }

        function renderEmptyStateMarkup(icon, text, options = {}) {
            const {
                allowHtml = false,
                actionLabel = '刷新',
                actionTitle = '刷新列表',
                onAction = ''
            } = options;

            const content = allowHtml ? String(text || '') : escapeHtml(text || '');
            const hasAction = typeof onAction === 'string' && onAction.trim() !== '';

            return `
                <div class="empty-state">
                    <div class="empty-state-icon">${icon}</div>
                    <div class="empty-state-text">${content}</div>
                    ${hasAction ? `
                        <button
                            class="empty-state-refresh-btn"
                            type="button"
                            onclick="${onAction}"
                            title="${escapeHtml(actionTitle)}"
                            aria-label="${escapeHtml(actionTitle)}"
                        >
                            <svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true">
                                <path d="M13.5 3.5v3h-3"></path>
                                <path d="M2.5 12.5v-3h3"></path>
                                <path d="M4 6.25A4.75 4.75 0 0 1 12.05 4"></path>
                                <path d="M12 9.75A4.75 4.75 0 0 1 3.95 12"></path>
                            </svg>
                            <span>${escapeHtml(actionLabel)}</span>
                        </button>
                    ` : ''}
                </div>
            `;
        }

        function parseJsonLike(value) {
            if (typeof value !== 'string') return value;
            const text = value.trim();
            if (!text || (!text.startsWith('{') && !text.startsWith('['))) return value;
            try {
                return JSON.parse(text);
            } catch (err) {
                return value;
            }
        }

        function formatFetchErrorDetails(value) {
            const normalized = parseJsonLike(value);
            if (normalized === undefined || normalized === null || normalized === '') return '';
            if (typeof normalized === 'string') return normalized;
            try {
                return JSON.stringify(normalized, null, 2);
            } catch (err) {
                return String(normalized);
            }
        }

        function normalizeMethodError(err) {
            if (err && typeof err === 'object' && err.error && typeof err.error === 'object') {
                return err.error;
            }
            return err;
        }

        function resolveFetchErrorMethodName(method, methodNames) {
            if (methodNames[method]) return methodNames[method];
            if (typeof method === 'string' && method.includes('.')) {
                return method
                    .split('.')
                    .map((part) => methodNames[part] || part)
                    .join(' / ');
            }
            return method;
        }

        function expandFolderProtocolFetchErrors(details) {
            if (!details || typeof details !== 'object' || Array.isArray(details)) {
                return details;
            }
            if (details.message && details.code) {
                return details;
            }

            const protocolKeys = ['graph', 'imap_new', 'imap_old', 'imap_generic', 'browser'];
            const hasTopLevelProtocol = protocolKeys.some((key) => details[key] !== undefined);
            if (hasTopLevelProtocol) {
                return details;
            }

            const expanded = {};
            Object.keys(details).forEach((key) => {
                const err = normalizeMethodError(details[key]);
                const nested = err && typeof err === 'object'
                    ? parseJsonLike(err.details)
                    : null;
                const nestedProtocols = (nested && typeof nested === 'object' && !Array.isArray(nested))
                    ? protocolKeys.filter((protocolKey) => nested[protocolKey] !== undefined)
                    : [];

                if (nestedProtocols.length > 0) {
                    nestedProtocols.forEach((protocolKey) => {
                        expanded[`${key}.${protocolKey}`] = nested[protocolKey];
                    });
                    if (err && typeof err === 'object') {
                        const summary = { ...err };
                        delete summary.details;
                        expanded[key] = summary;
                    } else {
                        expanded[key] = err;
                    }
                    return;
                }

                expanded[key] = details[key];
            });
            return expanded;
        }

        // 显示统一错误详情模态框
        function showErrorDetailModal(error) {
            showModal('errorDetailModal');
            document.getElementById('errorModalUserMessage').textContent = error.message || '发生未知错误';
            document.getElementById('errorModalCode').textContent = error.code || '-';
            document.getElementById('errorModalType').textContent = error.type || '-';
            document.getElementById('errorModalStatus').textContent = error.status || '-';
            document.getElementById('errorModalTraceId').textContent = error.trace_id || '-';

            const detailsEl = document.getElementById('errorModalDetails');
            const detailsContainer = document.getElementById('errorModalDetailsContainer');
            const toggleBtn = document.getElementById('toggleTraceBtn');

            detailsEl.textContent = formatFetchErrorDetails(error && error.details) || '暂无详细技术堆栈信息';

            // 重置堆栈显示状态
            detailsContainer.style.display = 'none';
            toggleBtn.textContent = '显示堆栈/细节';
        }

        // 隐藏统一错误详情模态框
        function hideErrorDetailModal() {
            hideModal('errorDetailModal');
        }

        // 邮件获取失败详情弹框
        function showEmailFetchErrorModal(details) {
            if (!details) return;

            const methodNames = {
                'graph': 'Graph API',
                'imap_new': 'IMAP（新服务器）',
                'imap_old': 'IMAP（旧服务器）',
                'imap_generic': '标准 IMAP',
                'browser': '浏览器到服务端',
                'inbox': '收件箱',
                'junkemail': '垃圾邮件',
                'deleteditems': '已删除邮件',
                'all': '全部邮件'
            };

            function translateError(err) {
                if (!err) return '未知错误';
                // err 可能是 string 或 object
                if (typeof err === 'string') return err;

                const code = err.code || '';
                const reasonCode = err.reason_code || code;
                const details = formatFetchErrorDetails(err.details);
                const msg = err.message || '';

                // 翻译常见错误
                if (reasonCode === 'MAIL_PROXY_FAILED') {
                    return msg || '代理连接失败：请检查代理地址、端口、认证信息和回退代理设置';
                }
                if (reasonCode === 'MAIL_NETWORK_TIMEOUT' || code === 'EMAIL_FETCH_TIMEOUT') {
                    return msg || '网络连接超时：请检查网络、代理和邮件服务地址';
                }
                if (reasonCode === 'MAIL_NETWORK_FAILED') {
                    return msg || '网络连接失败：请检查 DNS、防火墙、代理和邮件服务地址';
                }
                if (reasonCode === 'MAIL_TLS_FAILED') {
                    return msg || 'TLS/SSL 连接失败：请检查邮件服务地址、端口和系统证书';
                }
                if (code === 'GRAPH_TOKEN_EXCEPTION' && details.includes('ProxyError')) {
                    return '代理连接失败：无法连接到代理服务器，请检查代理地址是否正确以及代理是否在运行';
                }
                if (code === 'GRAPH_TOKEN_FAILED' || code === 'IMAP_TOKEN_FAILED') {
                    if (details.includes('invalid_grant')) {
                        return 'Token 已失效或权限不足：请重新授权登录或更换 refresh_token';
                    }
                    if (details.includes('invalid_client')) {
                        return 'Client ID 无效：请检查 client_id 配置是否正确';
                    }
                    return `令牌获取失败：${msg}`;
                }
                if (code === 'EMAIL_FETCH_FAILED') {
                    return `获取邮件失败：${msg}`;
                }
                if (code === 'IMAP_CONNECTION_FAILED') {
                    return 'IMAP 连接失败：无法连接到邮件服务器';
                }
                if (code === 'IMAP_FOLDER_NOT_FOUND') {
                    return `IMAP 文件夹不存在或无权访问：${msg || '请检查邮箱服务端的实际文件夹名称'}`;
                }
                if (code === 'IMAP_AUTH_FAILED') {
                    return `IMAP 认证失败：${msg || '请检查邮箱密码或授权码'}`;
                }
                if (code === 'IMAP_UNSAFE_LOGIN_BLOCKED') {
                    return msg || '邮箱服务商拦截了当前 IMAP 登录（Unsafe Login），请检查 IMAP 开关、授权码和当前网络环境';
                }
                if (code === 'IMAP_CONNECT_FAILED') {
                    return `IMAP 连接失败：${msg || '请检查 IMAP 主机、端口和网络连通性'}`;
                }
                return msg || details || '未知错误';
            }

            const expandedDetails = expandFolderProtocolFetchErrors(details);
            const detailEntries = (typeof expandedDetails === 'object' && !Array.isArray(expandedDetails) && !(expandedDetails.message && expandedDetails.code))
                ? expandedDetails
                : { error: expandedDetails };
            const preferredOrder = ['browser', 'graph', 'imap_new', 'imap_old', 'imap_generic', 'inbox', 'junkemail', 'deleteditems', 'all', 'error'];
            const methods = [
                ...preferredOrder.filter(method => detailEntries[method] !== undefined),
                ...Object.keys(detailEntries)
                    .filter(method => !preferredOrder.includes(method))
                    .sort((left, right) => String(left).localeCompare(String(right)))
            ];

            const summaryEl = document.getElementById('emailFetchErrorSummary');
            if (summaryEl) {
                summaryEl.textContent = methods.length > 1
                    ? '所有获取方式均失败，以下是各方式的详细错误信息：'
                    : '获取邮件失败，以下是详细错误信息：';
            }

            let html = '';
            methods.forEach(method => {
                const err = normalizeMethodError(detailEntries[method]);
                if (err !== undefined) {
                    const name = resolveFetchErrorMethodName(method, methodNames);
                    const reason = translateError(err);
                    const codeText = (err && typeof err === 'object') ? (err.code || '-') : '-';
                    const typeText = (err && typeof err === 'object') ? (err.type || '-') : '-';
                    const statusText = (err && typeof err === 'object') ? (err.status || '-') : '-';
                    const traceIdText = (err && typeof err === 'object') ? (err.trace_id || '-') : '-';
                    const detailText = (err && typeof err === 'object')
                        ? formatFetchErrorDetails(err.details)
                        : formatFetchErrorDetails(detailEntries[method]);
                    html += `
                        <div style="background: #fff5f5; border: 1px solid #fde2e2; border-radius: 8px; padding: 14px 16px; margin-bottom: 12px;">
                            <div style="font-weight: 600; color: #dc3545; margin-bottom: 6px; font-size: 14px;">${escapeHtml(name)}</div>
                            <div style="color: #333; font-size: 13px; line-height: 1.6;">${escapeHtml(reason)}</div>
                            <div style="color: #999; font-size: 12px; margin-top: 6px; line-height: 1.6;">
                                错误代码: ${escapeHtml(String(codeText))}<br>
                                类型: ${escapeHtml(String(typeText))}<br>
                                状态码: ${escapeHtml(String(statusText))}<br>
                                Trace ID: ${escapeHtml(String(traceIdText))}
                            </div>
                            ${detailText ? `<pre style="margin-top:10px; padding:10px 12px; background:#fff; border:1px solid #f3caca; border-radius:6px; color:#444; font-size:12px; line-height:1.5; white-space:pre-wrap; word-break:break-word; max-height:240px; overflow:auto;">${escapeHtml(detailText)}</pre>` : ''}
                        </div>
                    `;
                }
            });

            if (!html) {
                html = '<div style="color:#666;">无详细错误信息</div>';
            }

            document.getElementById('emailFetchErrorContent').innerHTML = html;
            showModal('emailFetchErrorModal');
        }

        function hideEmailFetchErrorModal() {
            hideModal('emailFetchErrorModal');
        }

        // 切换堆栈信息的显示/隐藏
        function toggleStackTrace() {
            const container = document.getElementById('errorModalDetailsContainer');
            const btn = document.getElementById('toggleTraceBtn');

            if (container.style.display === 'none') {
                container.style.display = 'block';
                btn.textContent = '隐藏堆栈/细节';
            } else {
                container.style.display = 'none';
                btn.textContent = '显示堆栈/细节';
            }
        }

        // 复制错误详情到剪贴板
        function copyErrorDetails() {
            const userMessage = document.getElementById('errorModalUserMessage').textContent;
            const details = document.getElementById('errorModalDetails').textContent;
            const code = document.getElementById('errorModalCode').textContent;
            const type = document.getElementById('errorModalType').textContent;
            const status = document.getElementById('errorModalStatus').textContent;
            const traceId = document.getElementById('errorModalTraceId').textContent;

            const fullErrorText = `
【用户错误信息】
${userMessage}

【错误详情】
Code: ${code}
Type: ${type}
Status: ${status}
Trace ID: ${traceId}

【技术堆栈/细节】
${details}
            `.trim();

            navigator.clipboard.writeText(fullErrorText).then(() => {
                showToast('错误详情已复制', 'success');
            }).catch(() => {
                // 降级方案
                const textarea = document.createElement('textarea');
                textarea.value = fullErrorText;
                document.body.appendChild(textarea);
                textarea.select();
                document.execCommand('copy');
                document.body.removeChild(textarea);
                showToast('错误详情已复制', 'success');
            });
        }

        // 统一处理 API 响应错误
        function handleApiError(data, defaultMessage = '请求失败') {
            if (!data.success) {
                // 检查是否是统一错误格式
                if (data.error && data.error.message) {
                    const error = data.error;
                    // 使用后端提供的 message 作为用户友好信息
                    const userMessage = error.message;

                    // 调用 showToast 携带完整的错误对象
                    showToast(userMessage, 'error', error);
                } else {
                    // 兼容旧的或非标准错误格式
                    const errorMessage = data.error || defaultMessage;
                    showToast(errorMessage, 'error');
                }
                return true;
            }
            return false;
        }

        function escapeJs(str) {
            if (!str) return '';
            return str.replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/"/g, '\\"').replace(/\n/g, '\\n').replace(/\r/g, '\\r');
        }

        function updateCurrentGroupHeader(group = null, titleOverride = '') {
            const nameEl = document.getElementById('currentGroupName');
            const idBadgeEl = document.getElementById('currentGroupIdBadge');
            if (!nameEl || !idBadgeEl) {
                return;
            }

            if (titleOverride) {
                nameEl.textContent = titleOverride;
                idBadgeEl.textContent = '';
                idBadgeEl.style.display = 'none';
                return;
            }

            if (!group) {
                nameEl.textContent = '选择分组';
                idBadgeEl.textContent = '';
                idBadgeEl.style.display = 'none';
                return;
            }

            nameEl.textContent = '';
            idBadgeEl.textContent = '';
            idBadgeEl.style.display = 'none';
        }

        // ------------------ 折叠分组栏 & 极简模式 ------------------
        function initGroupPanelCollapseState() {
            const isCollapsed = localStorage.getItem('outlook_group_panel_collapsed') === 'true';
            document.body.classList.toggle('group-panel-collapsed', isCollapsed);

            const collapseBtn = document.getElementById('collapseGroupPanelBtn');
            const expandBtn = document.getElementById('expandGroupPanelBtn');
            if (collapseBtn) collapseBtn.setAttribute('aria-expanded', !isCollapsed);
            if (expandBtn) expandBtn.setAttribute('aria-expanded', isCollapsed);
        }

        function toggleGroupPanelCollapse() {
            const isCollapsed = !document.body.classList.contains('group-panel-collapsed');
            document.body.classList.toggle('group-panel-collapsed', isCollapsed);
            localStorage.setItem('outlook_group_panel_collapsed', String(isCollapsed));

            const collapseBtn = document.getElementById('collapseGroupPanelBtn');
            const expandBtn = document.getElementById('expandGroupPanelBtn');
            if (collapseBtn) collapseBtn.setAttribute('aria-expanded', !isCollapsed);
            if (expandBtn) expandBtn.setAttribute('aria-expanded', isCollapsed);

            if (typeof syncResponsiveUI === 'function') {
                syncResponsiveUI();
            }
        }

        function syncAccountMoreActiveDot() {
            const btn = document.getElementById('accountMoreBtn');
            if (!btn) return;
            const panel = document.getElementById('accountPanel');
            const minimalActive = !!panel && panel.classList.contains('minimal-mode');
            const selectionActive = typeof accountSelectionMode !== 'undefined' && accountSelectionMode === true;
            btn.classList.toggle('has-active', selectionActive || minimalActive);
        }

        function syncAccountMinimalMenuItem(isMinimal) {
            const label = isMinimal ? '切换详细展示' : '切换极简展示';
            document.querySelectorAll('.account-menu-item--minimal').forEach(item => {
                item.classList.toggle('active', isMinimal);
                item.setAttribute('aria-pressed', isMinimal ? 'true' : 'false');
                item.title = label;
                const labelEl = item.querySelector('.account-menu-item-label');
                if (labelEl) {
                    labelEl.textContent = label;
                }
            });
        }

        function initAccountMinimalModeState() {
            const isMinimal = localStorage.getItem('outlook_account_list_minimal') === 'true';
            const panel = document.getElementById('accountPanel');
            if (panel) {
                panel.classList.toggle('minimal-mode', isMinimal);
            }
            syncAccountMinimalMenuItem(isMinimal);
            syncAccountMoreActiveDot();
        }

        function toggleAccountMinimalMode() {
            const panel = document.getElementById('accountPanel');
            if (!panel) return;

            const isMinimal = !panel.classList.contains('minimal-mode');
            panel.classList.toggle('minimal-mode', isMinimal);
            localStorage.setItem('outlook_account_list_minimal', String(isMinimal));

            syncAccountMinimalMenuItem(isMinimal);
            syncAccountMoreActiveDot();
        }

        // ==================== 主题与列表刷新相关 ====================
        function initTheme() {
            const savedTheme = localStorage.getItem('theme');
            const currentTheme = savedTheme || 'light';
            document.documentElement.setAttribute('data-theme', currentTheme);
            updateThemeToggleIcons(currentTheme);
        }

        function toggleTheme() {
            const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
            const newTheme = isDark ? 'light' : 'dark';
            document.documentElement.setAttribute('data-theme', newTheme);
            localStorage.setItem('theme', newTheme);
            updateThemeToggleIcons(newTheme);
        }

        function updateThemeToggleIcons(theme) {
            const sunIcon = document.querySelector('#desktopThemeToggleBtn .sun-icon');
            const moonIcon = document.querySelector('#desktopThemeToggleBtn .moon-icon');
            if (sunIcon && moonIcon) {
                if (theme === 'dark') {
                    sunIcon.style.display = 'block';
                    moonIcon.style.display = 'none';
                } else {
                    sunIcon.style.display = 'none';
                    moonIcon.style.display = 'block';
                }
            }
        }

        async function refreshCurrentAccountList() {
            const refreshBtn = document.getElementById('refreshAccountListBtn');
            if (refreshBtn) {
                refreshBtn.classList.add('spinning');
                refreshBtn.disabled = true;
            }
            try {
                if (typeof refreshVisibleAccountList === 'function') {
                    await refreshVisibleAccountList(true);
                } else if (isTempEmailGroup && typeof loadTempEmails === 'function') {
                    await loadTempEmails(true);
                } else if (currentGroupId && typeof loadAccountsByGroup === 'function') {
                    await loadAccountsByGroup(currentGroupId, true);
                }
            } catch (e) {
                console.error(e);
            } finally {
                if (refreshBtn) {
                    refreshBtn.classList.remove('spinning');
                    refreshBtn.disabled = false;
                }
            }
        }

        window.toggleTheme = toggleTheme;
        window.refreshCurrentAccountList = refreshCurrentAccountList;
