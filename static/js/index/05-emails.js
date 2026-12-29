        /* global EMAIL_DETAIL_REQUEST_TIMEOUT_MS, EMAIL_LIST_REQUEST_TIMEOUT_MS, adjustIframeHeight, applyEmailListCache, closeMobilePanels, closeNavbarActionsMenu, copyCurrentEmail, currentAccount, currentAccountSummary, currentEmailDetail, currentEmailId, currentEmails, currentFolder, currentMethod, currentSkip, emailListCache, escapeHtml, fetchWithTimeout, formatDate, getEmailListCacheEntry, getFolderDisplayName, getNextEmailSkipFromCache, handleApiError, hasMoreEmails, hideModal, invalidateEmailListCache, isNormalMailLocalRetentionEnabled, isTempEmailGroup, isTimeoutAbortError, loadCloudflareGlobalMessages, mergeFolderSummaries, normalizeFolderSummaries, renderCloudflareGlobalFilterBar, renderEmptyStateMarkup, scheduleEmailListLoadCheck, showEmailFetchErrorModal, showMobileEmailDetail, showModal, showReauthorizeAccountModal, showToast, updateMobileContext, updateModalBodyState */

        // ==================== 邮件相关 ====================

        function isNormalMailboxListRequest() {
            return !isTempEmailGroup && currentMethod !== 'cloudflare-admin';
        }

        const backgroundMailboxSyncs = new Map();
        const pendingNewMailSyncs = new Map();
        const BACKGROUND_MAIL_ERROR_MODAL_COOLDOWN_MS = 5 * 60 * 1000;
        let lastBackgroundMailErrorModal = { key: '', shownAt: 0 };
        const normalDetailIframeResizeResources = { timers: [], observer: null };
        const fullscreenIframeResizeResources = { timers: [], observer: null };
        const NEW_EMAIL_HIGHLIGHT_CLEAR_DELAY_MS = 3500;
        const GRAPH_SEND_MAIL_REQUEST_TIMEOUT_MS = 45000;
        const GRAPH_SEND_MAIL_RECIPIENT_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
        let graphSendMailAccountSnapshot = null;
        let isGraphSendMailSubmitting = false;

        function getGraphSendMailCandidate() {
            const account = currentAccountSummary;
            const accountId = Number(account?.id || 0);
            const accountEmail = String(account?.email || '').trim();
            const currentEmail = String(currentAccount || '').trim();
            if (
                isTempEmailGroup
                || !Number.isInteger(accountId)
                || accountId <= 0
                || !accountEmail
                || accountEmail.toLowerCase() !== currentEmail.toLowerCase()
                || String(account?.account_type || '').toLowerCase() !== 'outlook'
                || String(account?.provider || '').toLowerCase() !== 'outlook'
                || String(account?.authorization_type || '').toLowerCase() === 'imap'
                || String(account?.status || '').toLowerCase() !== 'active'
            ) {
                return null;
            }
            return { id: accountId, email: accountEmail };
        }

        function updateGraphSendMailAvailability() {
            const button = document.getElementById('composeGraphMailBtn');
            const available = !!getGraphSendMailCandidate();
            if (button) {
                button.hidden = !available;
                button.disabled = !available || isGraphSendMailSubmitting;
            }
            return available;
        }

        function parseGraphSendMailRecipients(value) {
            const rawRecipients = String(value || '').split(/[,;\n，；]+/)
                .map(recipient => recipient.trim())
                .filter(Boolean);
            if (!rawRecipients.length) {
                return { recipients: [], error: '请至少填写一个收件人' };
            }

            const recipients = [];
            const seenRecipients = new Set();
            for (const rawRecipient of rawRecipients) {
                if (!GRAPH_SEND_MAIL_RECIPIENT_PATTERN.test(rawRecipient)) {
                    return { recipients: [], error: '请填写有效的收件人邮箱地址' };
                }
                const normalizedRecipient = rawRecipient.toLowerCase();
                if (!seenRecipients.has(normalizedRecipient)) {
                    seenRecipients.add(normalizedRecipient);
                    recipients.push(normalizedRecipient);
                }
            }
            return { recipients, error: '' };
        }

        function setGraphSendMailValidation(message = '') {
            const validation = document.getElementById('graphSendMailRecipientsError');
            const input = document.getElementById('graphSendMailRecipients');
            if (!validation || !input) {
                return;
            }
            validation.textContent = message;
            validation.hidden = !message;
            input.setAttribute('aria-invalid', message ? 'true' : 'false');
        }

        function validateGraphSendMailRecipients() {
            const input = document.getElementById('graphSendMailRecipients');
            const result = parseGraphSendMailRecipients(input?.value || '');
            setGraphSendMailValidation(result.error);
            return !result.error;
        }

        function clearGraphSendMailFeedback() {
            const status = document.getElementById('graphSendMailStatus');
            const reauthorizeButton = document.getElementById('graphSendMailReauthorizeBtn');
            if (status) {
                status.textContent = '';
                status.className = 'graph-send-mail-status';
                status.hidden = true;
            }
            if (reauthorizeButton) {
                reauthorizeButton.hidden = true;
            }
        }

        function showGraphSendMailFeedback(message, type = 'error', options = {}) {
            const status = document.getElementById('graphSendMailStatus');
            const reauthorizeButton = document.getElementById('graphSendMailReauthorizeBtn');
            if (status) {
                status.textContent = message;
                status.className = `graph-send-mail-status ${type}`;
                status.hidden = false;
            }
            if (reauthorizeButton) {
                reauthorizeButton.hidden = options.reauthorizationRequired !== true;
            }
        }

        function setGraphSendMailSubmitting(submitting) {
            isGraphSendMailSubmitting = submitting;
            const submitButton = document.getElementById('graphSendMailSubmitBtn');
            if (submitButton) {
                submitButton.disabled = submitting;
                submitButton.textContent = submitting ? '提交中...' : '提交发送';
            }
            updateGraphSendMailAvailability();
        }

        function resetGraphSendMailFormForAccount(account) {
            const accountIdInput = document.getElementById('graphSendMailAccountId');
            const accountEmailInput = document.getElementById('graphSendMailAccountEmail');
            const recipientsInput = document.getElementById('graphSendMailRecipients');
            const subjectInput = document.getElementById('graphSendMailSubject');
            const bodyInput = document.getElementById('graphSendMailBody');
            const previousAccountId = Number(accountIdInput?.value || 0);
            const accountChanged = previousAccountId !== account.id;
            if (accountIdInput) accountIdInput.value = String(account.id);
            if (accountEmailInput) accountEmailInput.value = account.email;
            if (accountChanged) {
                if (recipientsInput) recipientsInput.value = '';
                if (subjectInput) subjectInput.value = '';
                if (bodyInput) bodyInput.value = '';
                setGraphSendMailValidation('');
            }
        }

        function openGraphSendMailModal() {
            const account = getGraphSendMailCandidate();
            if (!account) {
                updateGraphSendMailAvailability();
                showToast('当前账号不支持 Graph 基础发信', 'error');
                return;
            }
            graphSendMailAccountSnapshot = account;
            resetGraphSendMailFormForAccount(account);
            clearGraphSendMailFeedback();
            showModal('graphSendMailModal');
            document.getElementById('graphSendMailRecipients')?.focus();
        }

        function hideGraphSendMailModal() {
            if (isGraphSendMailSubmitting) {
                showToast('邮件正在提交，请等待结果返回', 'info');
                return;
            }
            hideModal('graphSendMailModal');
        }

        function isGraphSendMailSnapshotCurrent() {
            const currentAccount = getGraphSendMailCandidate();
            return !!(
                graphSendMailAccountSnapshot
                && currentAccount
                && graphSendMailAccountSnapshot.id === currentAccount.id
                && graphSendMailAccountSnapshot.email.toLowerCase() === currentAccount.email.toLowerCase()
            );
        }

        function reauthorizeGraphSendMailAccount() {
            const account = graphSendMailAccountSnapshot || getGraphSendMailCandidate();
            if (!account) {
                showGraphSendMailFeedback('当前账号已变化，请重新选择账号后再授权', 'error');
                return;
            }
            showReauthorizeAccountModal({ id: account.id, email: account.email });
        }

        function getGraphSendMailFailureFeedback(data, responseStatus) {
            const error = data?.error && typeof data.error === 'object' ? data.error : {};
            const code = String(error.code || '');
            if (code === 'GRAPH_SEND_REAUTH_REQUIRED') {
                return {
                    message: '发信权限不足或授权已失效，请重新完成 Graph 授权后再试',
                    type: 'error',
                    reauthorizationRequired: true,
                };
            }
            if (code === 'GRAPH_SEND_THROTTLED' || responseStatus === 429) {
                const retryAfter = Number(data?.retry_after);
                const waitMessage = Number.isFinite(retryAfter) && retryAfter >= 0
                    ? `发送请求过于频繁，请在 ${retryAfter} 秒后重试`
                    : '发送请求过于频繁，请稍后重试';
                return { message: waitMessage, type: 'warning' };
            }
            if (code === 'GRAPH_SEND_RESULT_UNKNOWN') {
                return {
                    message: '邮件提交结果不确定，请确认后再决定是否重新发送',
                    type: 'warning',
                };
            }
            return {
                message: String(error.message || '邮件提交失败，请检查收件人和账号状态后重试'),
                type: 'error',
            };
        }

        async function sendGraphMail() {
            if (isGraphSendMailSubmitting) {
                return;
            }
            if (!isGraphSendMailSnapshotCurrent()) {
                showGraphSendMailFeedback('当前账号已变化，请重新打开写邮件窗口后再提交', 'error');
                return;
            }

            const recipientsInput = document.getElementById('graphSendMailRecipients');
            const subjectInput = document.getElementById('graphSendMailSubject');
            const bodyInput = document.getElementById('graphSendMailBody');
            const recipientResult = parseGraphSendMailRecipients(recipientsInput?.value || '');
            if (recipientResult.error) {
                setGraphSendMailValidation(recipientResult.error);
                return;
            }
            setGraphSendMailValidation('');

            const subject = String(subjectInput?.value || '');
            const body = String(bodyInput?.value || '');
            if (!subject.trim() && !body.trim()) {
                showGraphSendMailFeedback('主题和正文不能同时为空', 'error');
                return;
            }
            if (/\r|\n/.test(subject)) {
                showGraphSendMailFeedback('主题不能包含换行符', 'error');
                return;
            }

            clearGraphSendMailFeedback();
            setGraphSendMailSubmitting(true);
            try {
                const response = await fetchWithTimeout('/api/outlook/send-mail', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        account_id: graphSendMailAccountSnapshot.id,
                        recipients: recipientResult.recipients,
                        subject,
                        body,
                    }),
                    timeoutMs: GRAPH_SEND_MAIL_REQUEST_TIMEOUT_MS,
                    timeoutMessage: '邮件提交结果不确定，请确认后再决定是否重新发送',
                });
                const data = await response.json().catch(() => ({}));
                if (response.status === 202 && data?.success === true && data?.submitted === true) {
                    if (recipientsInput) recipientsInput.value = '';
                    if (subjectInput) subjectInput.value = '';
                    if (bodyInput) bodyInput.value = '';
                    showGraphSendMailFeedback('邮件已提交发送', 'success');
                    showToast('邮件已提交发送', 'success');
                    return;
                }

                const feedback = getGraphSendMailFailureFeedback(data, response.status);
                showGraphSendMailFeedback(feedback.message, feedback.type, feedback);
            } catch (error) {
                showGraphSendMailFeedback(
                    '邮件提交结果不确定，请确认后再决定是否重新发送',
                    'warning',
                );
            } finally {
                setGraphSendMailSubmitting(false);
            }
        }

        function cleanupIframeResizeResources(resources) {
            (resources.timers || []).forEach(timerId => window.clearTimeout(timerId));
            resources.timers = [];
            if (resources.observer) {
                resources.observer.disconnect();
                resources.observer = null;
            }
        }

        function cleanupNormalDetailIframeResizeResources() {
            cleanupIframeResizeResources(normalDetailIframeResizeResources);
        }

        function cleanupFullscreenIframeResizeResources() {
            cleanupIframeResizeResources(fullscreenIframeResizeResources);
        }

        function getNormalMailboxRemoteMethod() {
            const cacheMethod = getEmailListCacheEntry(currentAccount, currentFolder)?.remote_method;
            return cacheMethod || currentMethod;
        }

        function getRemoteMailboxMethodFallback() {
            const method = String(getNormalMailboxRemoteMethod() || '').trim().toLowerCase();
            return ['graph', 'imap'].includes(method) ? method : 'graph';
        }

        function getCurrentEmailRemoteActionMethod(emailItem = {}) {
            const idMode = String(emailItem?.id_mode || emailItem?.idMode || '').trim().toLowerCase();
            if (idMode === 'graph') {
                return 'graph';
            }
            if (idMode === 'uid' || idMode === 'sequence') {
                return 'imap';
            }
            return getRemoteMailboxMethodFallback();
        }

        function buildEmailListRequestUrl(email, params = {}) {
            const query = new URLSearchParams(params);
            return `/api/emails/${encodeURIComponent(email)}?${query.toString()}`;
        }

        function setEmailListLoadingState(isLoading, options = {}) {
            const refreshBtn = document.querySelector('.refresh-btn');
            const folderTabs = document.querySelectorAll('.folder-tab');
            const isBackgroundSync = options.background === true;

            if (refreshBtn) {
                refreshBtn.disabled = isLoading && !isBackgroundSync;
                refreshBtn.classList.toggle('spinning', isLoading);
                refreshBtn.title = isLoading
                    ? (isBackgroundSync ? '本地保留邮件已显示，正在后台同步远程邮件' : '正在获取邮件...')
                    : '获取邮件';
                refreshBtn.toggleAttribute('aria-busy', isLoading);
            }
            folderTabs.forEach(tab => {
                tab.disabled = isLoading && !isBackgroundSync;
                tab.title = isLoading && isBackgroundSync
                    ? '本地保留邮件已显示，后台同步进行中'
                    : '';
            });
        }

        function isCurrentMailboxContext(context) {
            if (!context) {
                return false;
            }
            if (context.requestId !== undefined && context.requestId !== emailListRequestSeq) {
                return false;
            }
            return currentAccount === context.account && currentFolder === context.folder;
        }

        let activeEmailDetail = null;

        function invalidateEmailDetail() {
            activeEmailDetail?.controller.abort();
            activeEmailDetail = null;
            currentEmailId = null;
            currentEmailDetail = null;
        }

        function setDetailActionsDisabled(disabled) {
            document.querySelectorAll(
                '#emailDetailToolbar button:not(.back-btn):not(.toggle-list-btn), #emailDetailToolbar input'
            ).forEach(control => { control.disabled = disabled; });
        }

        function beginEmailDetail(message, index) {
            invalidateEmailDetail();
            currentEmailId = message.id;
            activeEmailDetail = {
                account: currentAccount, folder: currentFolder,
                key: getEmailMessageStableKey(message),
                controller: new AbortController()
            };
            document.querySelectorAll('.email-item').forEach((item, i) => {
                item.classList.toggle('active', i === index);
            });
            const trustCheckbox = document.getElementById('trustEmailCheckbox');
            trustCheckbox.checked = false;
            isTrustedMode = false;
            updateTrustToggleState(trustCheckbox);
            syncRemoteImageToggle();
            resetRemoteImagesAllowance();
            setDetailActionsDisabled(true);
            document.getElementById('emailDetailToolbar').style.display = 'flex';
            const deleteBtn = document.querySelector('#emailDetailToolbar .batch-btn.danger');
            if (deleteBtn) deleteBtn.style.display = isTempEmailGroup ? 'none' : '';
            showMobileEmailDetail();
            return activeEmailDetail;
        }

        function isCurrentEmailDetail(context) {
            return context === activeEmailDetail && isCurrentMailboxContext(context);
        }

        function beginMailboxListContextChange() {
            invalidateEmailDetail();
            isLoadingMore = false;
            setEmailListLoadingState(false);
            emailListRequestSeq += 1;
            currentEmails = [];
            currentSkip = 0;
            hasMoreEmails = false;
            pendingNewMailSyncs.clear();
            backgroundMailboxSyncs.clear();
            selectedEmailIds.clear();
            if (typeof updateEmailBatchActionBar === 'function') {
                updateEmailBatchActionBar();
            }
            hideNewMailNotice();
            setMailSyncStatus('');
        }

        function updateEmailListHeader(methodLabel, emailCount) {
            const methodTag = document.getElementById('methodTag');
            if (methodTag) {
                methodTag.textContent = methodLabel;
                methodTag.style.display = 'inline';
            }

            const emailCountEl = document.getElementById('emailCount');
            if (emailCountEl) {
                emailCountEl.textContent = `(${emailCount})`;
            }
        }

        function setMailSyncStatus(message = '') {
            const status = document.getElementById('mailSyncStatus');
            if (!status) {
                return;
            }

            status.textContent = message;
            status.hidden = !message;
        }

        function getEmailListMethodMetadata(data, options = {}) {
            const requestMethod = String(data.request_method || '').trim().toLowerCase();
            const optionMethod = String(options.method || '').trim().toLowerCase();
            const method = requestMethod || optionMethod || (data.method === 'Graph API' ? 'graph' : 'imap');
            return {
                method,
                remoteMethod: method === 'local' ? getRemoteMailboxMethodFallback() : method,
                methodLabel: options.methodLabel || data.method || method,
                disableLoadMore: options.disableLoadMore === true
            };
        }

        function getEmailMessageStableKey(emailItem, fallbackFolder = currentFolder) {
            const id = String(emailItem?.id || '').trim();
            if (!id) {
                return '';
            }

            const folder = String(emailItem?.folder || (fallbackFolder === 'all' ? 'inbox' : fallbackFolder) || '').trim().toLowerCase();
            const idMode = String(emailItem?.id_mode || emailItem?.idMode || '').trim().toLowerCase();
            return `${folder}::${idMode}::${id}`;
        }

        function getEmailListTimestamp(emailItem) {
            const timestamp = Date.parse(emailItem?.date || emailItem?.received_at || '');
            return Number.isNaN(timestamp) ? 0 : timestamp;
        }

        function mergeEmailListByStableKey(existingEmails, incomingEmails, fallbackFolder = currentFolder) {
            const mergedEmails = [];
            const indexByKey = new Map();
            const newEmails = [];

            (existingEmails || []).forEach(emailItem => {
                const key = getEmailMessageStableKey(emailItem, fallbackFolder);
                if (key) {
                    indexByKey.set(key, mergedEmails.length);
                }
                mergedEmails.push(emailItem);
            });

            (incomingEmails || []).forEach(emailItem => {
                const key = getEmailMessageStableKey(emailItem, fallbackFolder);
                if (key && indexByKey.has(key)) {
                    const index = indexByKey.get(key);
                    mergedEmails[index] = {
                        ...mergedEmails[index], ...emailItem,
                        body_preview: emailItem.body_preview || mergedEmails[index].body_preview || ''
                    };
                    return;
                }

                if (key) {
                    indexByKey.set(key, mergedEmails.length);
                }
                mergedEmails.push(emailItem);
                newEmails.push(emailItem);
            });

            mergedEmails.sort((left, right) => getEmailListTimestamp(right) - getEmailListTimestamp(left));
            return { emails: mergedEmails, newEmails };
        }

        function cacheEmailListResponse(cacheKey, data, method, methodLabel, options = {}) {
            const emails = Array.isArray(data.emails) ? data.emails : [];
            const disableLoadMore = options.disableLoadMore === true;
            const folderSummaries = options.folderSummaries || data.folder_summaries;
            emailListCache[cacheKey] = {
                emails,
                has_more: disableLoadMore ? false : data.has_more === true,
                skip: emails.length,
                method,
                method_label: methodLabel,
                derived_from: null,
                local_retention: data.local_retention === true,
                local_retention_count: Number(data.count) || emails.length,
                folder_summaries: currentFolder === 'all'
                    ? normalizeFolderSummaries(folderSummaries)
                    : undefined
            };

            if (options.remoteMethod) {
                emailListCache[cacheKey].remote_method = options.remoteMethod;
            }
        }

        function applyEmailListResponse(cacheKey, data, options = {}) {
            if (options.context && !isCurrentMailboxContext(options.context)) {
                return false;
            }
            const emails = Array.isArray(data.emails) ? data.emails : [];
            const { method, remoteMethod, methodLabel, disableLoadMore } = getEmailListMethodMetadata(data, options);

            currentEmails = emails;
            currentMethod = method;
            hasMoreEmails = disableLoadMore ? false : data.has_more === true;
            currentSkip = currentEmails.length;

            cacheEmailListResponse(cacheKey, data, method, methodLabel, {
                disableLoadMore,
                remoteMethod
            });
            updateEmailListHeader(methodLabel, currentEmails.length);
            renderEmailList(currentEmails);
            scheduleEmailListLoadCheck(80);
            return true;
        }

        function getPendingNewMailSyncKey(account = currentAccount, folder = currentFolder) {
            return `${account || ''}_${folder || 'all'}`;
        }

        function hasPendingNewMailSync(account = currentAccount, folder = currentFolder) {
            return pendingNewMailSyncs.has(getPendingNewMailSyncKey(account, folder));
        }

        function updateEmailListCacheRemoteMetadata(cacheKey, data, options = {}) {
            const existingCache = emailListCache[cacheKey];
            if (!existingCache) {
                return;
            }

            const { method, remoteMethod } = getEmailListMethodMetadata(data, options);
            existingCache.remote_method = remoteMethod || method;
            if (currentFolder === 'all' && data.folder_summaries) {
                existingCache.folder_summaries = mergeFolderSummaries(
                    existingCache.folder_summaries,
                    data.folder_summaries
                );
            }
        }

        function queuePendingNewMailSync(syncKey, cacheKey, data, options = {}) {
            const existingEmails = Array.isArray(currentEmails) ? currentEmails : [];
            const incomingEmails = Array.isArray(data.emails) ? data.emails : [];
            const mergedResult = mergeEmailListByStableKey(existingEmails, incomingEmails, options.folder);
            const newlySyncedRows = collectNewlySyncedEmailRows(data, mergedResult, options.folder);

            updateEmailListCacheRemoteMetadata(cacheKey, data, options);
            pendingNewMailSyncs.set(syncKey, {
                cacheKey,
                data,
                options: { ...options },
                context: options.context || null,
                newlySyncedRows
            });
            announceNewlySyncedEmailRows(data, newlySyncedRows, options.folder, syncKey);
            return mergedResult;
        }


        function applyPendingNewMailSync(syncKey = getPendingNewMailSyncKey()) {
            const pending = pendingNewMailSyncs.get(syncKey);
            if (!pending) {
                hideNewMailNotice();
                return false;
            }
            const pendingContext = pending.context || pending.options?.context || null;
            if (pendingContext && !isCurrentMailboxContext(pendingContext)) {
                pendingNewMailSyncs.delete(syncKey);
                hideNewMailNotice();
                return false;
            }

            const listElement = document.getElementById('emailList');
            const previousScrollTop = listElement ? listElement.scrollTop : null;
            const mergeResult = mergeEmailListByStableKey(
                Array.isArray(currentEmails) ? currentEmails : [],
                pending.data.emails,
                pending.options.folder
            );
            const newlySyncedRows = collectNewlySyncedEmailRows(
                pending.data,
                mergeResult,
                pending.options.folder
            );
            const { method, remoteMethod, methodLabel } = getEmailListMethodMetadata(
                pending.data,
                pending.options
            );
            markNewlySyncedEmailRows(newlySyncedRows, pending.options.folder);
            currentEmails = mergeResult.emails;
            currentMethod = method;
            hasMoreEmails = pending.data.has_more === true;
            currentSkip = currentEmails.length;

            cacheEmailListResponse(pending.cacheKey, { ...pending.data, emails: currentEmails }, method, methodLabel, {
                remoteMethod
            });
            updateEmailListHeader(methodLabel, currentEmails.length);
            renderEmailList(currentEmails);
            if (previousScrollTop !== null) {
                const currentListElement = document.getElementById('emailList');
                if (currentListElement) {
                    currentListElement.scrollTop = previousScrollTop;
                }
            }
            scheduleEmailListLoadCheck(80);
            if (newlySyncedRows.length > 0) {
                scheduleNewEmailHighlightClear();
            }
            pendingNewMailSyncs.delete(syncKey);
            hideNewMailNotice();
            return true;
        }


        function applyMergedRemoteEmailSync(cacheKey, data, options = {}) {
            if (options.context && !isCurrentMailboxContext(options.context)) {
                return { emails: Array.isArray(currentEmails) ? currentEmails : [], newEmails: [] };
            }
            const syncKey = getPendingNewMailSyncKey(options.context?.account, options.context?.folder);
            if (options.announceNewRows === true && Number(data.new_count || 0) > 0) {
                return queuePendingNewMailSync(syncKey, cacheKey, data, options);
            }

            pendingNewMailSyncs.delete(syncKey);
            hideNewMailNotice();
            const mergedResult = mergeEmailListByStableKey(currentEmails, data.emails, options.folder);
            const { method, remoteMethod, methodLabel } = getEmailListMethodMetadata(data, options);
            currentEmails = mergedResult.emails;
            currentMethod = method;
            hasMoreEmails = data.has_more === true;
            currentSkip = currentEmails.length;
            cacheEmailListResponse(cacheKey, { ...data, emails: currentEmails }, method, methodLabel, { remoteMethod });
            updateEmailListHeader(methodLabel, currentEmails.length);
            renderEmailList(currentEmails);
            scheduleEmailListLoadCheck(80);
            return mergedResult;
        }

        async function tryRenderLocalRetainedEmails(email, cacheKey, context = null) {
            if (!isNormalMailLocalRetentionEnabled()) {
                setMailSyncStatus('本地存储未启用');
                return false;
            }
            const requestContext = context || {
                account: email,
                folder: currentFolder,
                requestId: emailListRequestSeq
            };
            try {
                const response = await fetchWithTimeout(
                    buildEmailListRequestUrl(email, {
                        source: 'local',
                        folder: requestContext.folder,
                        skip: 0,
                        top: 20
                    }),
                    {
                        timeoutMs: EMAIL_LIST_REQUEST_TIMEOUT_MS,
                        timeoutMessage: '读取本地保留邮件超时'
                    }
                );
                const data = await response.json();
                if (!isCurrentMailboxContext(requestContext)) {
                    return false;
                }
                const retainedEmails = Array.isArray(data.emails) ? data.emails : [];
                if (!data.success || retainedEmails.length === 0) {
                    return false;
                }

                applyEmailListResponse(cacheKey, data, {
                    method: 'local',
                    methodLabel: data.method || 'Local Retention',
                    context: requestContext
                });
                return true;
            } catch (error) {
                return false;
            }
        }

        function buildBrowserMailFetchError(error) {
            const isTimeout = isTimeoutAbortError(error);
            const message = isTimeout
                ? '网络连接超时：邮件服务未在规定时间内响应，请检查网络、代理和服务地址'
                : '网络连接失败：浏览器无法连接邮件接口，请检查当前网络、代理和服务是否正常';
            return {
                code: isTimeout ? 'MAIL_NETWORK_TIMEOUT' : 'MAIL_NETWORK_FAILED',
                message,
                type: error?.name || 'NetworkError',
                status: isTimeout ? 504 : 0,
                category: 'network',
                details: error?.message || String(error || ''),
                trace_id: '-'
            };
        }

        function getFetchErrorMessage(error) {
            return buildBrowserMailFetchError(error).message;
        }

        function showBackgroundMailFetchErrorModal(context, details) {
            const errorFingerprint = Object.entries(details || {}).map(([method, error]) => {
                const value = error && typeof error === 'object'
                    ? (error.reason_code || error.code || error.type || error.message || 'unknown')
                    : String(error || 'unknown');
                return `${method}:${value}`;
            }).sort().join('|');
            const key = `${context?.account || ''}_${context?.folder || ''}:${errorFingerprint}`;
            const now = Date.now();
            if (
                key === lastBackgroundMailErrorModal.key
                && now - lastBackgroundMailErrorModal.shownAt < BACKGROUND_MAIL_ERROR_MODAL_COOLDOWN_MS
            ) {
                return;
            }

            lastBackgroundMailErrorModal = { key, shownAt: now };
            showEmailFetchErrorModal(details);
        }

        async function fetchRemoteEmails(email, cacheKey, options = {}) {
            const requestFolder = options.folder || currentFolder;
            const requestMethod = options.method || getRemoteMailboxMethodFallback();
            const response = await fetchWithTimeout(
                buildEmailListRequestUrl(email, {
                    method: requestMethod,
                    folder: requestFolder,
                    skip: 0,
                    top: 20
                }),
                {
                    timeoutMs: EMAIL_LIST_REQUEST_TIMEOUT_MS,
                    timeoutMessage: '获取邮件超时，请检查网络、代理或账号配置后重试'
                }
            );
            const data = await response.json();

            if (data.success) {
                if (!options.context || isCurrentMailboxContext(options.context)) {
                    setMailSyncStatus('');
                    if (options.mergeWithCurrentList === true) {
                        applyMergedRemoteEmailSync(cacheKey, data, options);
                    } else {
                        applyEmailListResponse(cacheKey, data, options);
                    }
                }
                return data;
            }

            const fetchErrorDetails = data.details || (data.error ? { error: data.error } : {});
            if (options.context && !isCurrentMailboxContext(options.context)) {
                return false;
            }
            if (options.preserveCurrentListOnError === true) {
                window._lastFetchErrorDetails = fetchErrorDetails;
                if (!options.context || isCurrentMailboxContext(options.context)) {
                    const errorMessage = data.error?.message
                        || (typeof data.error === 'string' ? data.error : '')
                        || '后台同步失败，已保留本地邮件列表';
                    setMailSyncStatus(`后台同步失败：${errorMessage}`);
                    showToast(errorMessage, 'error');
                    showBackgroundMailFetchErrorModal(options.context, fetchErrorDetails);
                }
                return false;
            }

            if (Object.keys(fetchErrorDetails).length > 0) {
                showEmailFetchErrorModal(fetchErrorDetails);
            } else {
                handleApiError(data, '获取邮件失败');
            }
            document.getElementById('emailList').innerHTML = renderEmptyStateMarkup(
                '⚠️',
                '获取邮件失败，<a href="javascript:void(0)" onclick="showEmailFetchErrorModal(window._lastFetchErrorDetails)" style="color:#409eff;text-decoration:underline;">点击查看详情</a>',
                {
                    allowHtml: true,
                    onAction: 'refreshEmails()',
                    actionTitle: '刷新邮件列表'
                }
            );
            window._lastFetchErrorDetails = fetchErrorDetails;
            return false;
        }

        function startBackgroundRemoteMailboxSync(email, cacheKey, mailboxContext = null) {
            const context = mailboxContext || {
                account: email,
                folder: currentFolder,
                requestId: emailListRequestSeq
            };
            const syncKey = `${context.account}_${context.folder}`;
            if (backgroundMailboxSyncs.has(syncKey)) {
                return;
            }
            const syncToken = { context };
            backgroundMailboxSyncs.set(syncKey, syncToken);

            setEmailListLoadingState(true, { background: true });
            fetchRemoteEmails(email, cacheKey, {
                folder: context.folder,
                method: getRemoteMailboxMethodFallback(),
                context,
                mergeWithCurrentList: true,
                announceNewRows: true,
                preserveCurrentListOnError: true
            }).catch(error => {
                if (isCurrentMailboxContext(context)) {
                    const browserError = buildBrowserMailFetchError(error);
                    const errorMessage = getFetchErrorMessage(error);
                    setMailSyncStatus(`后台同步失败：${errorMessage}`);
                    showToast(errorMessage, 'error');
                    showBackgroundMailFetchErrorModal(context, { browser: browserError });
                }
            }).finally(() => {
                if (backgroundMailboxSyncs.get(syncKey) === syncToken) {
                    backgroundMailboxSyncs.delete(syncKey);
                }
                if (isCurrentMailboxContext(context)) {
                    setEmailListLoadingState(false);
                }
            });
        }

        // 加载邮件列表
        async function loadEmails(email, forceRefresh = false, { remoteOnly = false } = {}) {
            const container = document.getElementById('emailList');
            if (currentAccount !== email) {
                return;
            }
            isLoadingMore = false;
            const context = {
                account: email,
                folder: currentFolder,
                requestId: ++emailListRequestSeq
            };

            // 切换账号/刷新时清除选中状态
            selectedEmailIds.clear();
            updateEmailBatchActionBar();
            hideNewMailNotice();
            pendingNewMailSyncs.delete(getPendingNewMailSyncKey(email, context.folder));
            setMailSyncStatus('');

            const cacheKey = `${email}_${context.folder}`;
            const cache = !forceRefresh ? getEmailListCacheEntry(email, context.folder) : null;
            if (cache) {
                applyEmailListCache(cache, { scheduleLoadCheck: false, account: email, folder: context.folder });
                return;
            }

            setEmailListLoadingState(true);
            currentEmails = [];
            currentSkip = 0;
            hasMoreEmails = true;
            container.innerHTML = '<div class="loading"><div class="loading-spinner"></div></div>';
            let startedBackgroundSync = false;

            try {
                if (!remoteOnly && isNormalMailboxListRequest() && await tryRenderLocalRetainedEmails(email, cacheKey, context)) {
                    if (!isCurrentMailboxContext(context)) {
                        return;
                    }
                    startBackgroundRemoteMailboxSync(email, cacheKey, context);
                    startedBackgroundSync = true;
                    return;
                }
                if (!isCurrentMailboxContext(context)) {
                    return;
                }
                await fetchRemoteEmails(email, cacheKey, {
                    folder: context.folder,
                    context
                });
            } catch (error) {
                if (!isCurrentMailboxContext(context)) {
                    return;
                }
                const browserError = buildBrowserMailFetchError(error);
                const errorMessage = getFetchErrorMessage(error);
                setMailSyncStatus('');
                showEmailFetchErrorModal({ browser: browserError });
                container.innerHTML = renderEmptyStateMarkup('⚠️', errorMessage, {
                    onAction: 'refreshEmails()',
                    actionTitle: '刷新邮件列表'
                });
            } finally {
                if (!startedBackgroundSync && isCurrentMailboxContext(context)) {
                    setEmailListLoadingState(false);
                }
            }
        }

        // 渲染邮件列表
        // Selected email IDs
        let selectedEmailIds = new Set();
        let pendingReadEmailIds = new Set();
        let isBatchSelectMode = false;
        let highlightedNewEmailKeys = new Set();

        function hideNewMailNotice() {
            const notice = document.getElementById('newMailNotice');
            if (!notice) {
                return;
            }

            notice.hidden = true;
            notice.innerHTML = '';
            notice.dataset.syncKey = '';
            notice.removeAttribute('role');
            notice.removeAttribute('tabindex');
            notice.onclick = null;
            notice.onkeydown = null;
        }

        function getNewMessageIdKeys(newMessageIds, fallbackFolder = currentFolder) {
            return new Set(
                (newMessageIds || [])
                    .map(item => getEmailMessageStableKey(item, fallbackFolder))
                    .filter(Boolean)
            );
        }

        function collectNewlySyncedEmailRows(data, mergeResult, fallbackFolder = currentFolder) {
            const newMessageKeys = getNewMessageIdKeys(data.new_message_ids, fallbackFolder);
            const candidateRows = Array.isArray(data.emails) ? data.emails : [];
            const rows = candidateRows.filter(emailItem => {
                const key = getEmailMessageStableKey(emailItem, fallbackFolder);
                return key && newMessageKeys.has(key);
            });

            if (rows.length > 0) {
                return rows;
            }
            return Number(data.new_count || 0) > 0 ? mergeResult.newEmails : [];
        }

        function showNewMailNotice(newCount, syncKey = getPendingNewMailSyncKey()) {
            const notice = document.getElementById('newMailNotice');
            if (!notice || newCount <= 0) {
                hideNewMailNotice();
                return;
            }

            const acceptPendingSync = () => applyPendingNewMailSync(syncKey);
            notice.hidden = false;
            notice.setAttribute('role', 'button');
            notice.setAttribute('tabindex', '0');
            notice.dataset.syncKey = syncKey;
            notice.onclick = acceptPendingSync;
            notice.onkeydown = event => {
                if (event.key === 'Enter' || event.key === ' ') {
                    event.preventDefault();
                    acceptPendingSync();
                }
            };
            notice.replaceChildren();
            const message = document.createElement('span');
            message.textContent = `有 ${Number(newCount)} 封新邮件已同步`;
            const hint = document.createElement('span');
            hint.className = 'new-mail-notice__hint';
            hint.textContent = '点击显示';
            notice.append(message, hint);
        }


        function markNewlySyncedEmailRows(rows, fallbackFolder = currentFolder) {
            highlightedNewEmailKeys = new Set();
            rows.forEach(emailItem => {
                const key = getEmailMessageStableKey(emailItem, fallbackFolder);
                if (key) {
                    highlightedNewEmailKeys.add(key);
                }
            });
        }

        function scheduleNewEmailHighlightClear() {
            window.setTimeout(() => {
                highlightedNewEmailKeys = new Set();
                document.querySelectorAll('.email-item.newly-synced').forEach(item => {
                    item.classList.remove('newly-synced');
                });
            }, NEW_EMAIL_HIGHLIGHT_CLEAR_DELAY_MS);
        }

        function announceNewlySyncedEmailRows(data, rows, fallbackFolder = currentFolder, syncKey = getPendingNewMailSyncKey()) {
            const reportedCount = Number(data.new_count || 0);
            const visibleCount = reportedCount > 0 ? reportedCount : rows.length;
            if (visibleCount <= 0) {
                hideNewMailNotice();
                return;
            }

            showNewMailNotice(visibleCount, syncKey);
        }

        function buildEmailDetailRequestUrl(messageId, folder, selectedEmail = {}) {
            const query = new URLSearchParams({
                method: getCurrentEmailRemoteActionMethod(selectedEmail),
                folder
            });
            if (isNormalMailboxListRequest() && isNormalMailLocalRetentionEnabled()) {
                query.set('prefer_local', '1');
            }
            appendEmailIdModeParam(query, selectedEmail);
            return `/api/email/${encodeURIComponent(currentAccount)}/${encodeURIComponent(messageId)}?${query.toString()}`;
        }

        function getRecipientDisplayLabel(emailItem) {
            if (isTempEmailGroup && currentMethod !== 'cloudflare-admin') {
                return '';
            }

            const normalizedCurrentAccount = String(currentAccount || '').trim().toLowerCase();
            const toValue = String(emailItem?.to || '').trim();
            if (!normalizedCurrentAccount || !toValue) {
                return '';
            }

            const recipientCandidates = toValue.match(/[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}/gi) || [];
            const recipients = recipientCandidates.length > 0
                ? recipientCandidates.map(recipient => recipient.trim().toLowerCase())
                : [toValue.toLowerCase()];

            if (recipients.includes(normalizedCurrentAccount)) {
                return '';
            }

            return `to: ${toValue}`;
        }

        function getEmailSourceLabel(emailItem) {
            if (currentMethod === 'cloudflare-admin') {
                return 'Cloudflare';
            }
            if (isTempEmailGroup || currentFolder !== 'all' || !emailItem?.folder) {
                return '';
            }
            return getFolderDisplayName(emailItem?.folder);
        }

        function formatAttachmentSize(size) {
            const numericSize = Number(size) || 0;
            if (numericSize < 1024) {
                return `${numericSize} B`;
            }
            if (numericSize < 1024 * 1024) {
                return `${(numericSize / 1024).toFixed(1).replace(/\.0$/, '')} KB`;
            }
            return `${(numericSize / (1024 * 1024)).toFixed(1).replace(/\.0$/, '')} MB`;
        }

        function appendEmailIdModeParam(query, email) {
            const idMode = String(email?.id_mode || email?.idMode || '').trim().toLowerCase();
            if (idMode) {
                query.set('id_mode', idMode);
            }
        }

        function buildAttachmentDownloadUrl(email, attachment) {
            const query = new URLSearchParams();
            query.set('method', getCurrentEmailRemoteActionMethod(email));
            query.set('folder', email?.folder || currentFolder || 'inbox');
            appendEmailIdModeParam(query, email);
            return `/api/email/${encodeURIComponent(currentAccount)}/${encodeURIComponent(email.id)}/attachments/${encodeURIComponent(attachment.id)}?${query.toString()}`;
        }

        function buildAllAttachmentsDownloadUrl(email) {
            const query = new URLSearchParams();
            query.set('method', getCurrentEmailRemoteActionMethod(email));
            query.set('folder', email?.folder || currentFolder || 'inbox');
            appendEmailIdModeParam(query, email);
            return `/api/email/${encodeURIComponent(currentAccount)}/${encodeURIComponent(email.id)}/attachments/download-all?${query.toString()}`;
        }

        function parseDownloadFilename(response, fallbackFilename) {
            const disposition = response.headers.get('content-disposition') || '';
            const encodedMatch = disposition.match(/filename\*=UTF-8''([^;]+)/i);
            if (encodedMatch) {
                try {
                    return decodeURIComponent(encodedMatch[1].trim().replace(/^"|"$/g, '')) || fallbackFilename;
                } catch (error) {
                    return fallbackFilename;
                }
            }

            const filenameMatch = disposition.match(/filename="?([^";]+)"?/i);
            return filenameMatch ? filenameMatch[1] : fallbackFilename;
        }

        function triggerAttachmentDownload(blob, filename) {
            const url = window.URL.createObjectURL(blob);
            const link = document.createElement('a');
            link.href = url;
            link.download = filename || 'attachment';
            link.style.display = 'none';
            document.body.appendChild(link);
            link.click();
            link.remove();
            window.setTimeout(() => window.URL.revokeObjectURL(url), 1000);
        }

        function setAttachmentDownloadState(link, isDownloading) {
            link.dataset.downloading = isDownloading ? 'true' : 'false';
            link.classList.toggle('is-downloading', isDownloading);
            link.setAttribute('aria-busy', isDownloading ? 'true' : 'false');

            if (link.classList.contains('email-attachments__download-all')) {
                if (!link.dataset.defaultLabel) {
                    link.dataset.defaultLabel = link.textContent.trim() || '全部下载';
                }
                link.textContent = isDownloading ? '打包中...' : link.dataset.defaultLabel;
                return;
            }

            const action = link.querySelector('.email-attachment-item__action');
            if (action) {
                action.textContent = isDownloading ? '下载中...' : '下载';
            }
        }

        async function downloadEmailAttachmentFile(event, link) {
            event.preventDefault();
            if (!link || link.dataset.downloading === 'true') {
                return;
            }

            const isDownloadAll = link.classList.contains('email-attachments__download-all');
            const fallbackFilename = link.getAttribute('download') || (isDownloadAll ? 'attachments.zip' : 'attachment');
            const pendingMessage = isDownloadAll ? '正在打包附件...' : '正在下载附件...';
            const failureMessage = isDownloadAll ? '全部附件下载失败' : '附件下载失败';
            const successMessage = isDownloadAll ? '附件已打包，下载已开始' : '附件下载已开始';

            setAttachmentDownloadState(link, true);
            showToast(pendingMessage, 'info');

            try {
                const response = await fetch(link.href, {
                    method: 'GET',
                    cache: 'no-store',
                    credentials: 'same-origin'
                });
                const contentType = response.headers.get('content-type') || '';
                const disposition = response.headers.get('content-disposition') || '';
                const isFileResponse = /attachment/i.test(disposition);

                if (!response.ok || (!isFileResponse && contentType.includes('application/json'))) {
                    const data = contentType.includes('application/json')
                        ? await response.json().catch(() => null)
                        : null;
                    if (data) {
                        handleApiError(data, failureMessage);
                    } else {
                        showToast(`${failureMessage}（HTTP ${response.status}）`, 'error');
                    }
                    return;
                }

                const blob = await response.blob();
                triggerAttachmentDownload(blob, parseDownloadFilename(response, fallbackFilename));
                showToast(successMessage, 'success');
            } catch (error) {
                showToast(`${failureMessage}，请检查网络后重试`, 'error');
            } finally {
                setAttachmentDownloadState(link, false);
            }
        }

        function renderAttachmentSection(email) {
            const attachments = Array.isArray(email?.attachments) ? email.attachments : [];
            if (attachments.length === 0) {
                return '';
            }

            return `
                <section class="email-attachments" aria-label="邮件附件">
                    <div class="email-attachments__header">
                        <div class="email-attachments__summary">
                            <div class="email-attachments__title">附件</div>
                            <div class="email-attachments__count">${attachments.length} 个</div>
                        </div>
                        ${attachments.length > 1 ? `
                            <a class="email-attachments__download-all"
                               href="${buildAllAttachmentsDownloadUrl(email)}"
                               download="attachments.zip"
                               onclick="downloadEmailAttachmentFile(event, this)">全部下载</a>
                        ` : ''}
                    </div>
                    <div class="email-attachments__list">
                        ${attachments.map(attachment => `
                            <a class="email-attachment-item"
                               href="${buildAttachmentDownloadUrl(email, attachment)}"
                               download="${escapeHtml(attachment.name || 'attachment')}"
                               onclick="downloadEmailAttachmentFile(event, this)">
                                <span class="email-attachment-item__icon" aria-hidden="true">📎</span>
                                <span class="email-attachment-item__content">
                                    <span class="email-attachment-item__name">${escapeHtml(attachment.name || 'attachment')}</span>
                                    <span class="email-attachment-item__meta">
                                        ${attachment.is_inline ? '<span class="email-attachment-item__badge">内联</span>' : ''}
                                        <span>${formatAttachmentSize(attachment.size)}</span>
                                        <span>${escapeHtml(attachment.content_type || 'application/octet-stream')}</span>
                                    </span>
                                </span>
                                <span class="email-attachment-item__action">下载</span>
                            </a>
                        `).join('')}
                    </div>
                </section>
            `;
        }

        function renderEmailList(emails, appendFrom = 0) {
            const container = document.getElementById('emailList');

            if (emails.length === 0) {
                const emptyStateText = isTempEmailGroup
                    ? '暂无邮件'
                    : `${getFolderDisplayName(currentFolder)}为空`;
                const emptyPrefix = currentMethod === 'cloudflare-admin' && typeof renderCloudflareGlobalFilterBar === 'function'
                    ? renderCloudflareGlobalFilterBar()
                    : '';
                container.innerHTML = emptyPrefix + renderEmptyStateMarkup('📭', emptyStateText, {
                    onAction: 'refreshEmails()',
                    actionTitle: '刷新邮件列表'
                });
                // Reset selection
                selectedEmailIds.clear();
                invalidateEmailDetail();
                updateEmailBatchActionBar();
                return;
            }

            bindEmailListDelegatedEvents();
            const listPrefix = currentMethod === 'cloudflare-admin' && typeof renderCloudflareGlobalFilterBar === 'function'
                ? renderCloudflareGlobalFilterBar()
                : '';

            const rows = appendFrom ? emails.slice(appendFrom) : emails;
            const markup = rows.map((email, offset) => {
                const index = appendFrom + offset;
                const key = getEmailMessageStableKey(email);
                const isChecked = selectedEmailIds.has(key);
                const isActive = activeEmailDetail?.key === key;
                const recipientDisplayLabel = getRecipientDisplayLabel(email);
                const sourceLabel = getEmailSourceLabel(email);
                const hasAttachments = Boolean(email.has_attachments);
                const isNewlySynced = highlightedNewEmailKeys.has(key);
                return `
                <div class="email-item ${email.is_read === false ? 'unread' : ''} ${isActive ? 'active' : ''} ${isNewlySynced ? 'newly-synced' : ''}"
                     data-email-id="${escapeHtml(String(email.id || ''))}"
                     data-email-index="${index}">
                    <div class="email-checkbox-wrapper" data-email-id="${escapeHtml(key)}">
                        <input type="checkbox" class="email-checkbox" ${isChecked ? 'checked' : ''} style="pointer-events: none;">
                    </div>
                    <div class="email-body">
                        <div class="email-top-row">
                            <div class="email-top-main">
                                ${email.is_read === false ? '<span class="email-unread-dot" title="未读" aria-label="未读"></span>' : ''}
                                <div class="email-sender-block">
                                    <div class="email-from" title="${escapeHtml(email.from || '未知发件人')}">${escapeHtml(email.from || '未知发件人')}</div>
                                    ${recipientDisplayLabel ? `<div class="email-recipient" title="${escapeHtml(recipientDisplayLabel)}">${escapeHtml(recipientDisplayLabel)}</div>` : ''}
                                </div>
                                ${hasAttachments ? '<span class="email-attachment-indicator" title="含附件" aria-label="含附件">📎</span>' : ''}
                                ${sourceLabel ? `<span class="email-folder-badge email-folder-badge--${escapeHtml(String(email.folder || '').toLowerCase())}">${escapeHtml(sourceLabel)}</span>` : ''}
                            </div>
                            <div class="email-date">${formatDate(email.date)}</div>
                        </div>
                        <div class="email-subject">${escapeHtml(email.subject || '无主题')}</div>
                        <div class="email-preview">${escapeHtml((email.body_preview || '').trim() || '暂无预览内容')}</div>
                    </div>
                </div>
            `}).join('');
            if (appendFrom) container.insertAdjacentHTML('beforeend', markup);
            else container.innerHTML = listPrefix + markup;

            updateEmailBatchActionBar();
        }

        function handleEmailListClick(event) {
            const checkboxWrapper = event.target.closest('.email-checkbox-wrapper[data-email-id]');
            if (checkboxWrapper) {
                event.stopPropagation();
                toggleEmailSelection(checkboxWrapper.dataset.emailId);
                return;
            }

            const emailItem = event.target.closest('.email-item[data-email-id]');
            if (!emailItem || !emailItem.parentElement?.contains(event.target)) {
                return;
            }

            const emailId = emailItem.dataset.emailId || '';
            const emailIndex = Number(emailItem.dataset.emailIndex || 0);
            if (currentMethod === 'cloudflare-admin') {
                getCloudflareGlobalMessageDetail(emailId, emailIndex);
            } else if (isTempEmailGroup) {
                getTempEmailDetail(emailId, emailIndex);
            } else {
                selectEmail(emailId, emailIndex);
            }
        }

        function bindEmailListDelegatedEvents() {
            const container = document.getElementById('emailList');
            if (!container || container.dataset.emailListClickBound === 'true') {
                return;
            }
            container.dataset.emailListClickBound = 'true';
            container.addEventListener('click', handleEmailListClick);
        }

        function getSelectedEmailItems() {
            if (!selectedEmailIds.size) return [];
            return currentEmails.filter(email => selectedEmailIds.has(getEmailMessageStableKey(email)));
        }

        function successfulEmailKeys(items, ids, result, account) {
            const receipts = result.successful_items;
            const complete = result.success && !result.failed_count;
            if (Array.isArray(receipts) && !(result.success_count > receipts.length)) {
                const keys = new Set(receipts.map(item => getEmailMessageStableKey(item)));
                // 历史列表可能缺少 id_mode，完整成功时也同步这些原始行。
                if (complete && receipts.length === items.length) {
                    items.forEach(item => keys.add(getEmailMessageStableKey(item)));
                }
                return keys;
            }

            const succeeded = new Set(Array.from(ids, String));
            const keys = new Set();
            const seen = new Set();
            for (const item of items) {
                const id = String(item.id);
                if (!succeeded.has(id)) continue;
                if (!complete && seen.has(id)) {
                    // 旧接口只给出 ID，部分成功时不能猜测是哪一个文件夹。
                    const folders = new Set(items.map(row => row.folder));
                    folders.forEach(folder => invalidateEmailListCache(account, folder));
                    if (currentAccount === account && !isTempEmailGroup
                        && (currentFolder === 'all' || folders.has(currentFolder))) {
                        void loadEmails(account, true, { remoteOnly: true });
                    }
                    return new Set();
                }
                seen.add(id);
                keys.add(getEmailMessageStableKey(item));
            }
            return keys;
        }

        function forEachMailboxCache(account, visit) {
            for (const [key, cache] of Object.entries(emailListCache)) {
                const separator = key.lastIndexOf('_');
                if (key.slice(0, separator) === account && Array.isArray(cache?.emails)) {
                    visit(cache, key.slice(separator + 1));
                }
            }
        }

        function applyEmailReadState(account, keys) {
            function markRead(email, folder) {
                if (keys.has(getEmailMessageStableKey(email, folder))) email.is_read = true;
            }
            forEachMailboxCache(account, (cache, folder) => {
                cache.emails.forEach(email => markRead(email, folder));
            });
            if (currentAccount !== account) return;
            currentEmails.forEach(email => markRead(email, currentFolder));
            if (currentEmailDetail) markRead(currentEmailDetail, currentFolder);
            document.querySelectorAll('#emailList .email-item.unread').forEach(row => {
                const email = currentEmails[Number(row.dataset.emailIndex)];
                if (email?.is_read) {
                    row.classList.remove('unread');
                    row.querySelector('.email-unread-dot')?.remove();
                }
            });
            updateEmailBatchActionBar();
        }

        async function requestMarkEmailsAsRead(items, { silent = false } = {}) {
            const account = currentAccount;
            const pendingKey = item => JSON.stringify([account, getEmailMessageStableKey(item)]);
            const normalizedItems = (items || [])
                .map(item => {
                    if (!item?.id) {
                        return null;
                    }
                    return {
                        id: String(item.id),
                        folder: String(item.folder || currentFolder || 'inbox'),
                        id_mode: String(item.id_mode || '')
                    };
                })
                .filter(Boolean)
                .filter(item => !pendingReadEmailIds.has(pendingKey(item)));

            if (!normalizedItems.length) {
                return {
                    success: true,
                    success_count: 0,
                    failed_count: 0,
                    updated_ids: [],
                    errors: []
                };
            }

            normalizedItems.forEach(item => pendingReadEmailIds.add(pendingKey(item)));

            try {
                const response = await fetch('/api/emails/mark-read', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        email: currentAccount,
                        method: getRemoteMailboxMethodFallback(),
                        folder: currentFolder,
                        items: normalizedItems
                    })
                });
                const result = await response.json();
                const updatedIds = Array.isArray(result.updated_ids) ? result.updated_ids : [];

                if (updatedIds.length > 0) {
                    applyEmailReadState(account, successfulEmailKeys(normalizedItems, updatedIds, result, account));
                }

                if (!silent) {
                    if (result.success_count > 0 && result.failed_count === 0) {
                        showToast(`已将 ${result.success_count} 封邮件设为已读`);
                    } else if (result.success_count > 0) {
                        showToast(`已设为已读 ${result.success_count} 封，失败 ${result.failed_count} 封`, 'warning');
                    } else {
                        handleApiError(result, '设为已读失败');
                    }
                }

                if (result.failed_count > 0 && Array.isArray(result.errors) && result.errors.length > 0) {
                    console.warn('Mark read errors:', result.errors);
                }

                return result;
            } catch (error) {
                if (!silent) {
                    showToast('设为已读失败，请检查网络后重试', 'error');
                }
                return {
                    success: false,
                    success_count: 0,
                    failed_count: normalizedItems.length,
                    updated_ids: [],
                    errors: [error]
                };
            } finally {
                normalizedItems.forEach(item => pendingReadEmailIds.delete(pendingKey(item)));
            }
        }

        function syncEmailCheckboxes() {
            document.querySelectorAll('#emailList .email-checkbox-wrapper').forEach(wrapper => {
                wrapper.querySelector('input').checked = selectedEmailIds.has(wrapper.dataset.emailId);
            });
            updateEmailBatchActionBar();
        }

        function toggleEmailSelection(key) {
            if (!selectedEmailIds.delete(key)) selectedEmailIds.add(key);
            syncEmailCheckboxes();
        }

        function updateEmailBatchActionBar() {
            const bar = document.getElementById('emailBatchActionBar');
            const selectAllBtn = document.getElementById('emailSelectAllBtn');
            const markReadBtn = document.getElementById('batchMarkReadBtn');
            const panel = document.getElementById('emailListPanel');
            const selectedEmails = getSelectedEmailItems();
            const unreadSelectedCount = selectedEmails.filter(email => email.is_read === false).length;
            if (isTempEmailGroup) {
                bar.style.display = 'none';
                panel?.classList.remove('batch-toolbar-active');
                if (markReadBtn) {
                    markReadBtn.disabled = false;
                    markReadBtn.dataset.loading = 'false';
                    markReadBtn.textContent = '设为已读';
                    markReadBtn.title = '';
                }
                return;
            }
            if (selectedEmailIds.size > 0) {
                bar.style.display = 'flex';
                panel?.classList.add('batch-toolbar-active');
                document.getElementById('emailSelectedCount').textContent = `已选 ${selectedEmailIds.size} 项`;
                if (selectAllBtn) {
                    selectAllBtn.textContent = currentEmails.length > 0 && selectedEmailIds.size === currentEmails.length
                        ? '取消全选'
                        : '全选';
                }
                if (markReadBtn) {
                    const isMarking = markReadBtn.dataset.loading === 'true';
                    markReadBtn.disabled = unreadSelectedCount === 0 || isMarking;
                    markReadBtn.title = unreadSelectedCount === 0 ? '所选邮件已全部为已读' : '';
                    if (!isMarking) {
                        markReadBtn.textContent = unreadSelectedCount > 0
                            ? `设为已读${unreadSelectedCount !== selectedEmails.length ? ` (${unreadSelectedCount})` : ''}`
                            : '设为已读';
                    }
                }
            } else {
                bar.style.display = 'none';
                panel?.classList.remove('batch-toolbar-active');
                if (markReadBtn) {
                    markReadBtn.disabled = false;
                    markReadBtn.dataset.loading = 'false';
                    markReadBtn.textContent = '设为已读';
                    markReadBtn.title = '';
                }
            }
        }

        function toggleSelectAllEmails() {
            if (!currentEmails.length) return;

            const shouldClear = selectedEmailIds.size === currentEmails.length;
            if (shouldClear) {
                selectedEmailIds.clear();
            } else {
                currentEmails.forEach(email => selectedEmailIds.add(getEmailMessageStableKey(email)));
            }
            syncEmailCheckboxes();
        }

        function clearEmailSelection() {
            if (selectedEmailIds.size === 0) return;
            selectedEmailIds.clear();
            syncEmailCheckboxes();
        }

        async function markSelectedEmailsAsRead() {
            const btn = document.getElementById('batchMarkReadBtn');
            if (!btn || btn.disabled) return;

            const unreadItems = getSelectedEmailItems()
                .filter(email => email.is_read === false)
                .map(email => ({
                    id: email.id,
                    folder: email.folder || currentFolder || 'inbox',
                    id_mode: email.id_mode || ''
                }));

            if (!unreadItems.length) {
                showToast('所选邮件已全部为已读');
                return;
            }

            btn.disabled = true;
            btn.dataset.loading = 'true';
            btn.textContent = '设置中...';

            try {
                await requestMarkEmailsAsRead(unreadItems);
            } finally {
                btn.dataset.loading = 'false';
                updateEmailBatchActionBar();
            }
        }

        function buildEmailDeleteItems(sourceItems) {
            return (sourceItems || [])
                .map(item => {
                    if (!item) {
                        return null;
                    }
                    if (typeof item !== 'object') {
                        const messageId = String(item || '').trim();
                        if (!messageId) {
                            return null;
                        }
                        return {
                            id: messageId,
                            folder: currentFolder || 'inbox',
                            id_mode: ''
                        };
                    }
                    const messageId = String(item.id || item.message_id || '').trim();
                    if (!messageId) {
                        return null;
                    }
                    return {
                        id: messageId,
                        folder: String(item.folder || currentFolder || 'inbox'),
                        id_mode: String(item.id_mode || item.idMode || '').trim()
                    };
                })
                .filter(Boolean);
        }

        async function confirmBatchDeleteEmails() {
            const account = currentAccount;
            const keys = new Set(selectedEmailIds);
            if (!keys.size || isTempEmailGroup) return;
            if (!(await showConfirmModal(`确定要永久删除 ${account} 选中的 ${keys.size} 封邮件吗？此操作不可恢复！`, { title: '批量删除邮件', confirmText: '确认删除' }))) {
                return;
            }
            if (currentAccount !== account || selectedEmailIds.size !== keys.size
                || [...keys].some(key => !selectedEmailIds.has(key))) return;
            await deleteEmails(getSelectedEmailItems());
        }

        async function confirmDeleteCurrentEmail() {
            if (isTempEmailGroup) return;
            if (!currentEmailDetail || !currentEmailDetail.id) return;

            const target = currentEmailDetail;
            const context = activeEmailDetail;
            if (!(await showConfirmModal(`确定要永久删除 ${currentAccount} 中的「${target.subject || '无主题'}」吗？此操作不可恢复！`, { title: '删除邮件', confirmText: '确认删除' }))) {
                return;
            }

            if (target !== currentEmailDetail || !isCurrentEmailDetail(context)) return;
            await deleteEmails([currentEmailDetail]);
        }

        function removeMailboxRows(account, keys, emptyMessage) {
            forEachMailboxCache(account, (cache, folder) => {
                const originalCount = cache.emails.length;
                cache.emails = cache.emails.filter(email => !keys.has(getEmailMessageStableKey(email, folder)));
                const removed = originalCount - cache.emails.length;
                if (!removed) return;
                cache.skip = cache.emails.length;
                if (typeof cache.local_retention_count === 'number') {
                    cache.local_retention_count = Math.max(0, cache.local_retention_count - removed);
                }
            });
            if (currentAccount !== account) return;
            const remaining = currentEmails.filter(email => !keys.has(getEmailMessageStableKey(email)));
            if (remaining.length === currentEmails.length) return;
            currentSkip = Math.max(0, currentSkip - (currentEmails.length - remaining.length));
            currentEmails = remaining;
            keys.forEach(key => selectedEmailIds.delete(key));
            if (activeEmailDetail && keys.has(activeEmailDetail.key)) {
                invalidateEmailDetail();
                document.getElementById('emailDetail').innerHTML = renderEmptyStateMarkup('📄', emptyMessage);
                document.getElementById('emailDetailToolbar').style.display = 'none';
            }
            document.getElementById('emailCount').textContent = `(${currentEmails.length})`;
            renderEmailList(currentEmails);
        }

        async function deleteEmails(sourceItems) {
            const account = currentAccount;
            const items = buildEmailDeleteItems(sourceItems);
            if (!items.length) {
                return;
            }

            showToast('正在删除...', 'info');

            try {
                const response = await fetch('/api/emails/delete', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        email: currentAccount,
                        method: getRemoteMailboxMethodFallback(),
                        folder: currentFolder,
                        items
                    })
                });

                const result = await response.json();
                const deletedIdList = Array.isArray(result.deleted_ids) && result.deleted_ids.length
                    ? result.deleted_ids
                    : (Array.isArray(result.updated_ids) ? result.updated_ids : []);
                const deletedIds = new Set(
                    (deletedIdList.length ? deletedIdList : (result.success ? items.map(item => item.id) : []))
                        .map(id => String(id))
                );

                if (result.success || deletedIds.size > 0) {
                    if (result.success && result.failed_count === 0) {
                        showToast(`成功删除 ${result.success_count || deletedIds.size} 封邮件`);
                    } else if (deletedIds.size > 0) {
                        showToast(`已删除 ${result.success_count || deletedIds.size} 封，失败 ${result.failed_count || 0} 封`, 'warning');
                    }

                    removeMailboxRows(account, successfulEmailKeys(items, deletedIds, result, account), '邮件已删除');

                    // If errors
                    if (result.failed_count > 0) {
                        console.warn('Deletion errors:', result.errors);
                    }
                } else {
                    const errorMessage = result.error && result.error.message
                        ? result.error.message
                        : (result.error || '未知错误');
                    showToast('删除失败: ' + errorMessage, 'error');
                }
            } catch (e) {
                showToast('网络错误', 'error');
                console.error(e);
            }
        }

        // 选择邮件
        async function selectEmail(messageId, index) {
            const selectedEmail = currentEmails[index];
            if (!selectedEmail || String(selectedEmail.id) !== String(messageId)) return;
            const requestFolder = currentFolder === 'all'
                ? (selectedEmail.folder || 'inbox')
                : currentFolder;
            const context = beginEmailDetail(selectedEmail, index);
            const container = document.getElementById('emailDetail');
            container.innerHTML = '<div class="loading"><div class="loading-spinner"></div></div>';

            try {
                const response = await fetchWithTimeout(
                    buildEmailDetailRequestUrl(messageId, requestFolder, selectedEmail),
                    {
                        signal: context.controller.signal,
                        timeoutMs: EMAIL_DETAIL_REQUEST_TIMEOUT_MS,
                        timeoutMessage: '加载邮件详情超时，请稍后重试'
                    }
                );
                const data = await response.json();
                if (!isCurrentEmailDetail(context)) return;

                if (data.success) {
                    currentEmailDetail = {
                        ...data.email,
                        id: data.email?.id || messageId,
                        folder: requestFolder,
                        id_mode: data.email?.id_mode || selectedEmail?.id_mode || ''
                    };
                    renderEmailDetail(currentEmailDetail);
                    setDetailActionsDisabled(false);
                    if (selectedEmail?.is_read === false) {
                        void requestMarkEmailsAsRead([{
                            id: messageId,
                            folder: requestFolder,
                            id_mode: selectedEmail.id_mode || ''
                        }], { silent: true });
                    }
                } else {
                    handleApiError(data, '加载邮件详情失败');
                    const detailErrorMessage = data.error?.message
                        || (typeof data.error === 'string' ? data.error : '')
                        || '加载失败';
                    const hasProtocolDetails = data.details
                        && typeof data.details === 'object'
                        && Object.keys(data.details).length > 0;
                    if (hasProtocolDetails) {
                        window._lastFetchErrorDetails = data.details;
                    }
                    container.innerHTML = `
                        <div class="empty-state">
                            <div class="empty-state-icon">⚠️</div>
                            <div class="empty-state-text"></div>
                            ${hasProtocolDetails ? '<div class="empty-state-actions" style="margin-top:12px;"><a href="javascript:void(0)" class="email-detail-error-link" style="color:#409eff;text-decoration:underline;">点击查看详情</a></div>' : ''}
                        </div>
                    `;
                    const errorText = container.querySelector('.empty-state-text');
                    if (errorText) {
                        errorText.textContent = detailErrorMessage;
                    }
                    const detailLink = container.querySelector('.email-detail-error-link');
                    if (detailLink) {
                        detailLink.addEventListener('click', () => {
                            showEmailFetchErrorModal(window._lastFetchErrorDetails);
                        });
                    }
                }
            } catch (error) {
                if (!isCurrentEmailDetail(context)) return;
                const errorMessage = isTimeoutAbortError(error)
                    ? '加载邮件详情超时，请重试'
                    : '网络错误，请重试';
                container.innerHTML = `
                    <div class="empty-state">
                        <div class="empty-state-icon">⚠️</div>
                        <div class="empty-state-text">${errorMessage}</div>
                    </div>
                `;
            }
        }

        // 渲染邮件详情
        function renderEmailDetail(email) {
            cleanupNormalDetailIframeResizeResources();
            if (remoteImagesEmail !== email) { // 换了一封，上一封的「加载此封图片」作废
                remoteImagesEmail = email;
                remoteImagesAllowed = false;
                // 全屏里是上一封的文档（可能放行过）：开着就关掉，并销毁
                if (document.getElementById('fullscreenEmailModal')?.classList.contains('show')) closeFullscreenEmail();
                document.getElementById('fullscreenEmailContent')?.replaceChildren();
            }
            syncRemoteImageToggle();
            const container = document.getElementById('emailDetail');
            const compactMobileMeta = typeof isMobileLayout === 'function' && isMobileLayout();

            const isHtml = email.body_type === 'html' ||
                (email.body && (email.body.includes('<html') || email.body.includes('<div') || email.body.includes('<p>')));

            const bodyContent = isHtml
                ? `<iframe id="emailBodyFrame" sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox" onload="adjustIframeHeight(this)"></iframe>`
                : `<div class="email-body-text">${escapeHtml(email.body)}</div>`;

            const detailMetaRows = `
                <div class="email-detail-meta-row">
                    <span class="email-detail-meta-label">发件人</span>
                    <span class="email-detail-meta-value">${escapeHtml(email.from)}</span>
                </div>
                <div class="email-detail-meta-row">
                    <span class="email-detail-meta-label">收件人</span>
                    <span class="email-detail-meta-value">${escapeHtml(email.to || '-')}</span>
                </div>
                ${email.cc ? `
                <div class="email-detail-meta-row">
                    <span class="email-detail-meta-label">抄送</span>
                    <span class="email-detail-meta-value">${escapeHtml(email.cc)}</span>
                </div>
                ` : ''}
                <div class="email-detail-meta-row">
                    <span class="email-detail-meta-label">时间</span>
                    <span class="email-detail-meta-value">${formatDate(email.date)}</span>
                </div>
            `;

            const detailHeader = compactMobileMeta
                ? `
                <div class="email-detail-header email-detail-header--compact">
                    <div class="email-detail-subject">${escapeHtml(email.subject || '无主题')}</div>
                    <div class="email-detail-meta-inline">
                        <span class="email-detail-meta-inline__from">${escapeHtml(email.from || '未知发件人')}</span>
                        <span class="email-detail-meta-inline__dot"></span>
                        <span class="email-detail-meta-inline__time">${formatDate(email.date)}</span>
                    </div>
                    <details class="email-detail-meta-collapsible">
                        <summary class="email-detail-meta-collapsible__summary">查看邮件信息</summary>
                        <div class="email-detail-meta email-detail-meta--compact">
                            ${detailMetaRows}
                        </div>
                    </details>
                </div>
                `
                : `
                <div class="email-detail-header">
                    <div class="email-detail-subject">${escapeHtml(email.subject || '无主题')}</div>
                    <div class="email-detail-meta">
                        ${detailMetaRows}
                    </div>
                </div>
                `;

            container.innerHTML = `
                ${detailHeader}
                <div class="email-detail-body">
                    ${renderAttachmentSection(email)}
                    ${bodyContent}
                </div>
            `;

            // 如果是 HTML 内容，设置 iframe 内容
            if (isHtml) {
                const iframe = document.getElementById('emailBodyFrame');
                if (iframe) {
                    // 信任模式（null）：不过滤；否则使用 DOMPurify 净化 HTML 内容，防止 XSS 攻击
                    const purifyConfig = isTrustedMode ? null : {
                        ALLOWED_TAGS: ['a', 'b', 'i', 'u', 'strong', 'em', 'p', 'br', 'div', 'span', 'img', 'table', 'tr', 'td', 'th', 'thead', 'tbody', 'ul', 'ol', 'li', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'pre', 'code'],
                        ALLOWED_ATTR: ['href', 'src', 'alt', 'title', 'style', 'class', 'width', 'height', 'align', 'border', 'cellpadding', 'cellspacing'],
                        ALLOW_DATA_ATTR: false,
                        FORBID_TAGS: ['script', 'style', 'iframe', 'object', 'embed', 'form', 'input', 'button'],
                        FORBID_ATTR: ['onerror', 'onload', 'onclick', 'onmouseover', 'onfocus', 'onblur']
                    };
                    const blockRemote = isRemoteImageBlockingEnabled() && !remoteImagesAllowed;
                    const { html: sanitizedBody, blocked: blockedRemoteCount } =
                        RemoteContentPolicy.prepareEmailContent(email.body, purifyConfig, blockRemote);
                    if (blockedRemoteCount > 0) {
                        const notice = document.createElement('div');
                        notice.className = 'remote-images-notice';
                        notice.innerHTML = `<span>已拦截 ${blockedRemoteCount} 处远程图片或样式</span><button type="button">加载此封图片</button>`;
                        notice.querySelector('button').addEventListener('click', () => {
                            remoteImagesAllowed = true;
                            renderEmailDetail(email);
                        });
                        iframe.before(notice);
                    }

                    const htmlContent = `
                        <!DOCTYPE html>
                        <html>
                        <head>
                            <meta charset="UTF-8">
                            ${blockRemote ? RemoteContentPolicy.BLOCKING_CSP_META : ''}
                            <style>
                                body {
                                    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'Helvetica Neue', Arial, sans-serif;
                                    font-size: 15px;
                                    line-height: 1.6;
                                    color: #333;
                                    margin: 0;
                                    padding: 0;
                                    background-color: #ffffff;
                                }
                                img {
                                    max-width: 100%;
                                    height: auto;
                                }
                                a {
                                    color: #0078d4;
                                }
                            </style>
                        </head>
                        <body>${sanitizedBody}</body>
                        </html>
                    `;
                    iframe.srcdoc = htmlContent;
                }
            }
            updateNotJunkButton(email);
        }

        function updateNotJunkButton(email = currentEmailDetail) {
            const button = document.getElementById('markNotJunkBtn');
            if (!button) return;
            const folder = String((email && email.folder) || currentFolder || '').toLowerCase();
            button.style.display = folder === 'junkemail' ? '' : 'none';
        }

        async function markCurrentEmailNotJunk() {
            if (!currentAccount || !currentEmailId) return;
            const account = currentAccount;
            const email = currentEmailDetail;
            if (!email) return;
            const folder = String(email.folder || currentFolder || 'junkemail').toLowerCase();
            if (folder !== 'junkemail') {
                showToast('当前邮件不在垃圾箱', 'warning');
                return;
            }
            const button = document.getElementById('markNotJunkBtn');
            if (button && button.disabled) return;
            if (button) button.disabled = true;
            showToast('正在移回收件箱...', 'info');
            try {
                const response = await fetch('/api/emails/not-junk', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        email: currentAccount,
                        method: getRemoteMailboxMethodFallback(),
                        folder: 'junkemail',
                        items: [{
                            id: email.id,
                            folder: 'junkemail',
                            id_mode: email.id_mode || ''
                        }]
                    })
                });
                const result = await response.json();
                const movedIds = new Set(
                    (result.moved_ids || (result.success ? [email.id] : [])).map(id => String(id))
                );
                if (result.success || movedIds.size > 0) {
                    showToast(movedIds.size > 1 ? `已移回收件箱（${movedIds.size} 封）` : '已移回收件箱');
                    removeMailboxRows(account, successfulEmailKeys([email], movedIds, result, account), '邮件已移回收件箱');
                    invalidateEmailListCache(account, 'all');
                } else {
                    const errorMessage = result.error && result.error.message
                        ? result.error.message
                        : (result.error || '未知错误');
                    showToast('移动失败: ' + errorMessage, 'error');
                }
            } catch (error) {
                console.error(error);
                showToast('网络错误', 'error');
            } finally {
                if (button) button.disabled = false;
            }
        }

        // 动态调整 iframe 高度
        function adjustIframeHeight(iframe) {
            cleanupNormalDetailIframeResizeResources();
            try {
                let followsViewport = false;
                const adjustHeight = () => {
                    if (!iframe.isConnected) {
                        return;
                    }
                    if (!followsViewport && iframe.contentDocument && iframe.contentDocument.body) {
                        // 只在内容超出 iframe 时加高：不能拿随 iframe 一起变高的值再 +100，否则每调一次就多 100px 空白。
                        // 加高后溢出至少减半就再试（最多 4 次）；没有减半说明内容跟着 iframe 变高（100vh 之类），停止调整，保留内部滚动。
                        const root = iframe.contentDocument.scrollingElement || iframe.contentDocument.documentElement;
                        let overflow = root.scrollHeight - root.clientHeight;
                        for (let tries = 0; overflow > 0 && tries < 4; tries += 1) {
                            iframe.style.height = (root.scrollHeight + 100) + 'px';
                            const remaining = root.scrollHeight - root.clientHeight;
                            if (remaining > overflow / 2) {
                                followsViewport = true;
                                break;
                            }
                            overflow = remaining;
                        }
                    }
                };

                adjustHeight();
                [100, 300, 500, 1000, 2000].forEach(delay => {
                    normalDetailIframeResizeResources.timers.push(window.setTimeout(adjustHeight, delay));
                });

                if (iframe.contentDocument) {
                    normalDetailIframeResizeResources.observer = new MutationObserver(adjustHeight);
                    normalDetailIframeResizeResources.observer.observe(iframe.contentDocument.body, {
                        childList: true,
                        subtree: true,
                        attributes: true
                    });

                    const images = iframe.contentDocument.querySelectorAll('img');
                    images.forEach(img => {
                        img.addEventListener('load', adjustHeight);
                        img.addEventListener('error', adjustHeight);
                    });
                }
            } catch (e) {
                console.log('Cannot adjust iframe height:', e);
            }
        }

        // 全屏查看邮件
        let currentFullscreenEmail = null;
        let currentRawEmailSource = '';
        let currentRawEmailFilename = 'message.eml';

        function openFullscreenEmail() {
            const emailDetail = document.getElementById('emailDetail');
            const modal = document.getElementById('fullscreenEmailModal');
            const content = document.getElementById('fullscreenEmailContent');
            const title = document.getElementById('fullscreenEmailTitle');

            // 获取当前邮件的标题
            const subjectElement = emailDetail.querySelector('.email-detail-subject');
            if (subjectElement) {
                title.textContent = subjectElement.textContent;
            }

            // 克隆邮件内容
            const emailHeader = emailDetail.querySelector('.email-detail-header');
            const emailBody = emailDetail.querySelector('.email-detail-body');

            if (emailHeader && emailBody) {
                cleanupFullscreenIframeResizeResources();
                // 清空内容
                content.innerHTML = '';

                // 克隆头部信息
                const headerClone = emailHeader.cloneNode(true);
                content.appendChild(headerClone);

                // 处理邮件正文
                const iframe = emailBody.querySelector('iframe');
                const textContent = emailBody.querySelector('.email-body-text');

                if (iframe) {
                    // 拦截提示也带进全屏；点「加载此封图片」后在普通视图重渲染，全屏换成同一份正文
                    const notice = emailBody.querySelector('.remote-images-notice');
                    if (notice) {
                        const noticeClone = notice.cloneNode(true);
                        noticeClone.querySelector('button').addEventListener('click', () => {
                            // 普通视图放行并重渲染（同步生成新的 srcdoc），全屏直接换成同一份正文，图片各自加载
                            notice.querySelector('button').click();
                            const fresh = document.getElementById('emailBodyFrame');
                            const fullscreenFrame = document.getElementById('fullscreenEmailBodyFrame');
                            if (fresh && fullscreenFrame) {
                                fullscreenFrame.style.height = ''; // 高度只会加高，放行后正文可能变短，从初始高度重新量
                                fullscreenFrame.srcdoc = fresh.srcdoc;
                                noticeClone.remove();
                            }
                        });
                        content.appendChild(noticeClone);
                    }

                    // 如果是 HTML 邮件，创建新的 iframe
                    const newIframe = document.createElement('iframe');
                    newIframe.id = 'fullscreenEmailBodyFrame';
                    newIframe.style.width = '100%';
                    newIframe.style.border = 'none';
                    newIframe.style.backgroundColor = '#ffffff';

                    // 复用同一份正文及沙箱，避免重新序列化或在原 iframe 加载完成前读到空文档。
                    newIframe.setAttribute('sandbox', iframe.getAttribute('sandbox'));
                    newIframe.srcdoc = iframe.srcdoc;
                    newIframe.onload = function () {
                        adjustFullscreenIframeHeight(newIframe);
                    };
                    content.appendChild(newIframe);
                } else if (textContent) {
                    // 如果是纯文本邮件，直接克隆
                    const textClone = textContent.cloneNode(true);
                    content.appendChild(textClone);
                }

                // 显示模态框
                modal.classList.add('show');
                updateModalBodyState();
            }
        }

        // 切换信任模式
        function updateTrustToggleState(checkbox) {
            checkbox?.closest('.email-trust-toggle')?.classList.toggle('is-active', !!checkbox?.checked);
        }

        async function toggleTrustMode(checkbox) {
            updateTrustToggleState(checkbox);
            if (checkbox.checked) {
                if (await showConfirmModal('⚠️ 警告：启用信任模式将直接显示邮件原始内容，不进行任何安全过滤。\n\n这可能包含恶意脚本或不安全的内容。您确定要继续吗？', { title: '启用信任模式', confirmText: '确认启用' })) {
                    isTrustedMode = true;
                    if (currentEmailDetail) {
                        renderEmailDetail(currentEmailDetail);
                    }
                } else {
                    checkbox.checked = false;
                    updateTrustToggleState(checkbox);
                }
            } else {
                isTrustedMode = false;
                if (currentEmailDetail) {
                    renderEmailDetail(currentEmailDetail);
                }
            }
        }

        // 不加载邮件中的远程图片：本机偏好，默认关闭
        const BLOCK_REMOTE_IMAGES_STORAGE_KEY = 'outlook_block_remote_images';
        let remoteImagesEmail = null; // 最近渲染的那一封
        let remoteImagesAllowed = false; // 这一封是否点过「加载此封图片」

        let remoteImageBlockingOverride = null; // localStorage 写不进去时，本页按这个值生效
        function isRemoteImageBlockingEnabled() {
            if (remoteImageBlockingOverride !== null) return remoteImageBlockingOverride;
            try {
                return localStorage.getItem(BLOCK_REMOTE_IMAGES_STORAGE_KEY) === 'true';
            } catch {
                return false; // 读不了存储时按默认（关闭）
            }
        }

        // 当前这封按开关重新渲染；全屏里是旧内容，直接关掉
        // 选了另一封（详情还没回来，也可能加载失败）：上一封的放行立即作废，关掉的全屏里的旧文档一并销毁
        function resetRemoteImagesAllowance() {
            remoteImagesEmail = null;
            remoteImagesAllowed = false;
            if (!document.getElementById('fullscreenEmailModal')?.classList.contains('show')) {
                document.getElementById('fullscreenEmailContent')?.replaceChildren();
            }
        }

        function rerenderRemoteImagesEmail() {
            // 全屏里可能是之前放行过的旧文档（关掉全屏后仍留在页面里），先关掉、销毁，再看当前正文
            if (document.getElementById('fullscreenEmailModal')?.classList.contains('show')) closeFullscreenEmail();
            document.getElementById('fullscreenEmailContent')?.replaceChildren();
            if (!remoteImagesEmail || !document.getElementById('emailBodyFrame')) return;
            renderEmailDetail(remoteImagesEmail);
        }

        let remoteImageStorageListening = false;
        function syncRemoteImageToggle() {
            if (!remoteImageStorageListening) {
                remoteImageStorageListening = true;
                // 其他标签页改了设置：同步复选框；改为开启时作废放行，并立即按新设置重新渲染当前正文
                window.addEventListener('storage', (event) => {
                    if (event.key !== BLOCK_REMOTE_IMAGES_STORAGE_KEY && event.key !== null) return;
                    remoteImageBlockingOverride = null; // 其他页面已写入新设置，本页之前写入失败留下的值作废
                    syncRemoteImageToggle();
                    if (!isRemoteImageBlockingEnabled()) return;
                    remoteImagesAllowed = false;
                    rerenderRemoteImagesEmail();
                });
            }
            const checkbox = document.getElementById('blockRemoteImagesCheckbox');
            if (!checkbox) return;
            checkbox.checked = isRemoteImageBlockingEnabled();
            updateTrustToggleState(checkbox);
        }

        function toggleRemoteImageBlocking(checkbox) {
            try {
                localStorage.setItem(BLOCK_REMOTE_IMAGES_STORAGE_KEY, String(checkbox.checked));
                remoteImageBlockingOverride = null;
            } catch {
                remoteImageBlockingOverride = checkbox.checked;
                showToast('设置未能保存，只在当前页面生效', 'warning');
            }
            updateTrustToggleState(checkbox);
            remoteImagesAllowed = false;
            // 临时邮箱详情不更新 currentEmailDetail，这里用最近渲染的那一封；正文已被清空或替换时不重渲染
            rerenderRemoteImagesEmail();
        }

        function closeFullscreenEmail() {
            cleanupFullscreenIframeResizeResources();
            const modal = document.getElementById('fullscreenEmailModal');
            if (!modal) return;
            modal.classList.remove('show');
            updateModalBodyState();
        }

        async function openRawEmailModal() {
            if (!currentEmailDetail || !currentEmailDetail.id || !currentAccount) {
                showToast('请先选择一封邮件', 'warning');
                return;
            }

            const modal = document.getElementById('rawEmailModal');
            const content = document.getElementById('rawEmailContent');
            const title = document.getElementById('rawEmailTitle');
            const warning = document.getElementById('rawEmailWarning');
            if (!modal || !content) return;

            const target = currentEmailDetail;
            currentRawEmailSource = '';
            currentRawEmailFilename = `${currentEmailDetail.id || 'message'}.eml`;
            title.textContent = currentEmailDetail.subject ? `原始邮件：${currentEmailDetail.subject}` : '原始邮件';
            warning.textContent = '原始邮件包含完整邮件头和路由信息，请谨慎分享。';
            content.textContent = '正在加载原始邮件源码...';
            modal.classList.add('show');
            updateModalBodyState();

            const folder = encodeURIComponent(currentEmailDetail.folder || currentFolder || 'inbox');
            const method = encodeURIComponent(getCurrentEmailRemoteActionMethod(currentEmailDetail));
            try {
                const response = await fetchWithTimeout(
                    `/api/email/${encodeURIComponent(currentAccount)}/${encodeURIComponent(currentEmailDetail.id)}/raw?method=${method}&folder=${folder}`,
                    {
                        timeoutMs: EMAIL_DETAIL_REQUEST_TIMEOUT_MS,
                        timeoutMessage: '加载原始邮件超时，请稍后重试'
                    }
                );
                const data = await response.json();
                if (currentEmailDetail !== target) return;
                if (!data.success) {
                    handleApiError(data, '加载原始邮件失败');
                    content.textContent = data.error && data.error.message ? data.error.message : (data.error || '加载原始邮件失败');
                    return;
                }
                currentRawEmailSource = data.raw || '';
                currentRawEmailFilename = data.filename || currentRawEmailFilename;
                if (data.warning) {
                    warning.textContent = data.warning;
                }
                content.textContent = currentRawEmailSource || '原始邮件为空';
            } catch (error) {
                if (currentEmailDetail !== target) return;
                const errorMessage = isTimeoutAbortError(error)
                    ? '加载原始邮件超时，请重试'
                    : '网络错误，请重试';
                content.textContent = errorMessage;
                showToast(errorMessage, 'error');
            }
        }

        function closeRawEmailModal() {
            const modal = document.getElementById('rawEmailModal');
            if (!modal) return;
            modal.classList.remove('show');
            updateModalBodyState();
        }

        function closeRawEmailOnBackdrop(event) {
            if (event.target.id === 'rawEmailModal') {
                closeRawEmailModal();
            }
        }

        async function copyRawEmailSource() {
            if (!currentRawEmailSource) {
                showToast('暂无可复制的原始邮件内容', 'warning');
                return;
            }
            try {
                await navigator.clipboard.writeText(currentRawEmailSource);
                showToast('原始邮件已复制');
            } catch (error) {
                showToast('复制失败，请手动选择复制', 'error');
            }
        }

        function downloadRawEmailSource() {
            if (!currentRawEmailSource) {
                showToast('暂无可下载的原始邮件内容', 'warning');
                return;
            }
            const blob = new Blob([currentRawEmailSource], { type: 'message/rfc822;charset=utf-8' });
            triggerAttachmentDownload(blob, currentRawEmailFilename || 'message.eml');
            showToast('原始邮件下载已开始');
        }

        function closeFullscreenEmailOnBackdrop(event) {
            // 只有点击背景时才关闭，点击内容区域不关闭
            if (event.target.id === 'fullscreenEmailModal') {
                closeFullscreenEmail();
            }
        }

        function adjustFullscreenIframeHeight(iframe) {
            cleanupFullscreenIframeResizeResources();
            try {
                let followsViewport = false;
                const adjustHeight = () => {
                    if (!iframe.isConnected) {
                        return;
                    }
                    if (!followsViewport && iframe.contentDocument && iframe.contentDocument.body) {
                        // 只在内容超出 iframe 时加高：不能拿随 iframe 一起变高的值再 +100，否则每调一次就多 100px 空白。
                        // 加高后溢出至少减半就再试（最多 4 次）；没有减半说明内容跟着 iframe 变高（100vh 之类），停止调整，保留内部滚动。
                        const root = iframe.contentDocument.scrollingElement || iframe.contentDocument.documentElement;
                        let overflow = root.scrollHeight - root.clientHeight;
                        for (let tries = 0; overflow > 0 && tries < 4; tries += 1) {
                            iframe.style.height = (root.scrollHeight + 100) + 'px';
                            const remaining = root.scrollHeight - root.clientHeight;
                            if (remaining > overflow / 2) {
                                followsViewport = true;
                                break;
                            }
                            overflow = remaining;
                        }
                    }
                };

                adjustHeight();
                [100, 300, 500, 1000].forEach(delay => {
                    fullscreenIframeResizeResources.timers.push(window.setTimeout(adjustHeight, delay));
                });

                if (iframe.contentDocument) {
                    fullscreenIframeResizeResources.observer = new MutationObserver(adjustHeight);
                    fullscreenIframeResizeResources.observer.observe(iframe.contentDocument.body, {
                        childList: true,
                        subtree: true,
                        attributes: true
                    });

                    const images = iframe.contentDocument.querySelectorAll('img');
                    images.forEach(img => {
                        img.addEventListener('load', adjustHeight);
                        img.addEventListener('error', adjustHeight);
                    });
                }
            } catch (e) {
                console.log('Cannot adjust fullscreen iframe height:', e);
            }
        }
        // 显示邮件列表（移动端）
        function showEmailList({ scheduleLoadCheck = true } = {}) {
            if (activeEmailDetail && isMobileLayout()) {
                invalidateEmailDetail();
                document.getElementById('emailDetailToolbar').style.display = 'none';
                document.getElementById('emailDetail').innerHTML = renderEmptyStateMarkup('📄', '选择一封邮件查看详情');
            }
            document.getElementById('emailListPanel').classList.remove('hidden');
            isListVisible = true;
            document.getElementById('toggleListText').textContent = '隐藏列表';
            closeMobilePanels();
            closeNavbarActionsMenu();
            updateMobileContext();
            if (scheduleLoadCheck) {
                scheduleEmailListLoadCheck(0);
            }
        }

        // 刷新邮件
        function refreshEmails() {
            if (currentAccount) {
                if (isTempEmailGroup) {
                    if (currentMethod === 'cloudflare-admin') {
                        loadCloudflareGlobalMessages();
                    } else {
                        loadTempEmailMessages(currentAccount);
                    }
                } else {
                    // 清除当前缓存并强制刷新
                    invalidateEmailListCache(currentAccount, currentFolder);
                    loadEmails(currentAccount, true);
                }
            } else {
                showToast('请先选择一个邮箱账号', 'error');
            }
        }

        function copyTextToClipboard(text, successMessage = '内容已复制') {
            const fallbackCopy = () => {
                const textarea = document.createElement('textarea');
                textarea.value = text;
                document.body.appendChild(textarea);
                textarea.select();
                document.execCommand('copy');
                document.body.removeChild(textarea);
                showToast(successMessage, 'success');
            };

            if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
                return navigator.clipboard.writeText(text).then(() => {
                    showToast(successMessage, 'success');
                }).catch(() => {
                    fallbackCopy();
                });
            }

            fallbackCopy();
            return Promise.resolve();
        }

        // 复制邮箱地址
        function copyEmail(email) {
            copyTextToClipboard(email, '邮箱地址已复制');
        }

        // 复制当前邮箱
        function copyCurrentEmail() {
            const emailElement = document.getElementById('currentAccountEmail');
            if (emailElement && emailElement.textContent) {
                const email = emailElement.textContent.replace(' (临时)', '').trim();
                copyEmail(email);
            }
        }

        // 退出登录
        async function logout() {
            if (await showConfirmModal('确定要退出登录吗？', { title: '退出登录', confirmText: '确认退出', danger: false })) {
                window.location.href = '/logout';
            }
        }
