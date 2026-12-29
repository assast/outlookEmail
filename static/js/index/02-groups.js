        /* global ACCOUNT_LIST_DEFAULT_PAGE_SIZE, ACCOUNT_LIST_MAX_PAGE_SIZE, accountListPageSize, accountListRequestSeq, accountPaginationState, accountSelectionMode, accountsCache, closeAllModals, currentAccount, currentAccountListSource, currentAccountSummary, currentEmailDetail, currentEmailId, currentEmails, currentGroupId, currentSkip, currentSortBy, currentSortOrder, deleteAccount, editingGroupId, escapeHtml, excludedTagFilters, formatAbsoluteDateTime, generateTempEmail, groups, handleAccountRowSelectionClick, handleAccountSelectionCheckboxClick, handleApiError, hasActiveTagFilters, hasMoreEmails, hideModal, isMobileLayout, isTempEmailGroup, loadCloudflareChannelsForImport, loadTempEmails, localStorage, matchesSelectedTagFilters, normalizeTagFilterSelectionValue, openMobilePanel, renderEmptyStateMarkup, renderTempEmailList, resetSelectedAccountView, selectedColor, selectedTagFilters, setModalVisible, shouldShowAccountCreatedAt, shouldShowAccountSortOrder, showAddAccountModal, showGetRefreshTokenModal, showModal, showRefreshError, showTagManagementModal, showToast, suppressGroupClickUntil, syncAccountMoreActiveDot, syncAccountTagFilterOptions, tempEmailGroupId, toggleAccountSelectionMode, updateCurrentGroupHeader, updateGraphSendMailAvailability, updateMobileContext, updateTagFilterSummary */

        // ==================== 分组相关 ====================

        const ACCOUNT_SEARCH_MAX_TERMS = 200;
        const ACCOUNT_SEARCH_QUERY_STORAGE_KEY = 'outlook_account_search_query';
        const ACCOUNT_SORT_STORAGE_KEY = 'outlook_account_sort';
        const ACCOUNT_TAG_FILTER_STORAGE_KEY = 'outlook_account_tag_filters';
        const ACCOUNT_TAG_EXCLUDE_FILTER_STORAGE_KEY = 'outlook_account_tag_exclude_filters';
        const GROUP_COLLAPSED_STORAGE_PREFIX = 'outlook_group_collapsed_';
        const GROUP_DESCRIPTION_VISIBILITY_STORAGE_KEY = 'outlook_group_descriptions_visible';
        let groupTree = [];

        function shouldShowGroupDescriptions() {
            return localStorage.getItem(GROUP_DESCRIPTION_VISIBILITY_STORAGE_KEY) === 'true';
        }

        function syncGroupDescriptionVisibilityButton() {
            const button = document.getElementById('groupDescriptionVisibilityBtn');
            if (!button) return;

            const visible = shouldShowGroupDescriptions();
            button.classList.toggle('active', visible);
            button.setAttribute('aria-pressed', visible ? 'true' : 'false');
            button.title = visible ? '隐藏分组描述' : '显示分组描述';
        }

        function toggleGroupDescriptionVisibility() {
            const visible = !shouldShowGroupDescriptions();
            localStorage.setItem(GROUP_DESCRIPTION_VISIBILITY_STORAGE_KEY, String(visible));
            syncGroupDescriptionVisibilityButton();
            renderGroupList(groups);
        }

        function normalizeGroupLevel(group) {
            const level = Number(group?.level || 1);
            return Math.max(1, Math.min(3, Number.isFinite(level) ? level : 1));
        }

        function normalizeGroupParentId(value) {
            const parentId = Number(value);
            return Number.isFinite(parentId) && parentId > 0 ? parentId : null;
        }

        function isSystemGroup(group) {
            return !!(group && (group.is_system === 1 || group.name === '临时邮箱'));
        }

        function getGroupById(groupId) {
            return groups.find(group => Number(group.id) === Number(groupId)) || null;
        }

        function sortGroupsForTree(left, right) {
            if (left.name === '临时邮箱' && right.name !== '临时邮箱') return -1;
            if (right.name === '临时邮箱' && left.name !== '临时邮箱') return 1;
            const leftOrder = Number(left.sort_order || 0);
            const rightOrder = Number(right.sort_order || 0);
            if (leftOrder !== rightOrder) return leftOrder - rightOrder;
            return Number(left.id) - Number(right.id);
        }

        function buildGroupTree(flatGroups) {
            const nodeMap = new Map();
            (flatGroups || []).forEach(group => {
                nodeMap.set(Number(group.id), { ...group, children: [] });
            });

            const roots = [];
            nodeMap.forEach(node => {
                const parentId = normalizeGroupParentId(node.parent_id);
                const parent = parentId ? nodeMap.get(parentId) : null;
                if (parent) {
                    parent.children.push(node);
                } else {
                    roots.push(node);
                }
            });

            function sortNodeChildren(nodes) {
                nodes.sort(sortGroupsForTree);
                nodes.forEach(node => sortNodeChildren(node.children));
            }

            sortNodeChildren(roots);
            return roots;
        }

        function flattenGroupTree(nodes = groupTree) {
            const result = [];
            function visit(nodeList) {
                nodeList.forEach(node => {
                    result.push(node);
                    if (node.children?.length) {
                        visit(node.children);
                    }
                });
            }
            visit(nodes || []);
            return result;
        }

        function getGroupChildren(groupId) {
            return groups
                .filter(group => normalizeGroupParentId(group.parent_id) === Number(groupId))
                .sort(sortGroupsForTree);
        }

        function getGroupDescendantIds(groupId) {
            const result = [];
            function visit(currentId) {
                getGroupChildren(currentId).forEach(child => {
                    result.push(Number(child.id));
                    visit(Number(child.id));
                });
            }
            visit(Number(groupId));
            return result;
        }

        function getGroupSubtreeDepth(groupId) {
            const children = getGroupChildren(groupId);
            if (!children.length) {
                return 1;
            }
            return 1 + Math.max(...children.map(child => getGroupSubtreeDepth(Number(child.id))));
        }

        function isGroupCollapsed(groupId) {
            return localStorage.getItem(`${GROUP_COLLAPSED_STORAGE_PREFIX}${groupId}`) === '1';
        }

        function setGroupCollapsed(groupId, collapsed) {
            const key = `${GROUP_COLLAPSED_STORAGE_PREFIX}${groupId}`;
            if (collapsed) {
                localStorage.setItem(key, '1');
            } else {
                localStorage.removeItem(key);
            }
        }

        function expandAncestors(groupId) {
            let changed = false;
            let current = getGroupById(groupId);
            const visited = new Set();
            while (current && normalizeGroupParentId(current.parent_id) && !visited.has(Number(current.id))) {
                visited.add(Number(current.id));
                const parentId = normalizeGroupParentId(current.parent_id);
                if (isGroupCollapsed(parentId)) {
                    setGroupCollapsed(parentId, false);
                    changed = true;
                }
                current = getGroupById(parentId);
            }
            return changed;
        }

        function toggleGroupCollapsed(event, groupId) {
            event.stopPropagation();
            setGroupCollapsed(groupId, !isGroupCollapsed(groupId));
            renderGroupList(groups);
        }

        function canMoveGroupToParent(groupId, targetParentId) {
            const source = getGroupById(groupId);
            if (!source || isSystemGroup(source) || Number(source.id) === 1) {
                return false;
            }
            const normalizedTargetParentId = normalizeGroupParentId(targetParentId);
            if (!normalizedTargetParentId) {
                return true;
            }
            if (Number(groupId) === normalizedTargetParentId) {
                return false;
            }
            const targetParent = getGroupById(normalizedTargetParentId);
            if (!targetParent || isSystemGroup(targetParent) || normalizeGroupLevel(targetParent) >= 3) {
                return false;
            }
            if (getGroupDescendantIds(groupId).includes(normalizedTargetParentId)) {
                return false;
            }
            return normalizeGroupLevel(targetParent) + getGroupSubtreeDepth(groupId) <= 3;
        }

        function getSiblingGroupIds(parentId, excludeGroupId = null) {
            const normalizedParentId = normalizeGroupParentId(parentId);
            return groups
                .filter(group => {
                    if (isSystemGroup(group)) return false;
                    if (Number(group.id) === 1) return false;
                    if (excludeGroupId !== null && Number(group.id) === Number(excludeGroupId)) return false;
                    return normalizeGroupParentId(group.parent_id) === normalizedParentId;
                })
                .sort(sortGroupsForTree)
                .map(group => Number(group.id));
        }

        function isLastChild(group) {
            const parentId = normalizeGroupParentId(group.parent_id);
            const siblings = groups
                .filter(g => !isSystemGroup(g) && Number(g.id) !== 1 && normalizeGroupParentId(g.parent_id) === parentId)
                .sort(sortGroupsForTree);
            if (siblings.length === 0) return true;
            return Number(siblings[siblings.length - 1].id) === Number(group.id);
        }

        function getGroupOptionLabel(group) {
            if (isSystemGroup(group) || Number(group.id) === 1) {
                return normalizeGroupName(group.name);
            }

            const level = normalizeGroupLevel(group);
            if (level === 1) {
                return normalizeGroupName(group.name);
            }

            let prefix = '';
            if (level === 3) {
                const parent = getGroupById(group.parent_id);
                if (parent) {
                    if (isLastChild(parent)) {
                        prefix += '\u00A0\u00A0\u00A0';
                    } else {
                        prefix += '│\u00A0\u00A0';
                    }
                }
            }

            if (isLastChild(group)) {
                prefix += '└─\u00A0';
            } else {
                prefix += '├─\u00A0';
            }

            return `${prefix}${normalizeGroupName(group.name)}`;
        }

        function renderGroupOptions({ includeTemp = true, placeholder = '' } = {}) {
            const optionGroups = flattenGroupTree(groupTree).filter(group => includeTemp || !isSystemGroup(group));
            const options = optionGroups.map(group =>
                `<option value="${group.id}">${escapeHtml(getGroupOptionLabel(group))}</option>`
            );
            if (placeholder) {
                options.unshift(`<option value="">${escapeHtml(placeholder)}</option>`);
            }
            return options.join('');
        }

        // 加载分组列表
        async function loadGroups() {
            const container = document.getElementById('groupList');
            syncGroupDescriptionVisibilityButton();
            container.innerHTML = '<div class="loading loading-small"><div class="loading-spinner"></div></div>';

            try {
                const response = await fetch('/api/groups');
                const data = await response.json();

                if (data.success) {
                    groups = data.groups;
                    groupTree = buildGroupTree(groups);

                    // 找到临时邮箱分组
                    const tempGroup = groups.find(g => g.name === '临时邮箱');
                    if (tempGroup) {
                        tempEmailGroupId = tempGroup.id;
                    }

                    // 获取本地缓存的分组 ID（如果有的话）
                    if (!currentGroupId) {
                        const savedGroupId = localStorage.getItem('outlook_last_group_id');
                        if (savedGroupId) {
                            currentGroupId = parseInt(savedGroupId);
                        } else if (groups.length > 0) {
                            // 如果没有缓存，默认选中"临时邮箱"或者首个分组
                            const tempMatch = groups.find(g => g.name === '临时邮箱');
                            currentGroupId = tempMatch ? tempMatch.id : groups[0].id;
                        }
                    }

                    if (currentGroupId) {
                        expandAncestors(currentGroupId);
                    }

                    renderGroupList(data.groups);
                    updateGroupSelects();
                    if (document.getElementById('addGroupModal').classList.contains('show')) {
                        const currentSortValue = parseInt(document.getElementById('groupSortPosition')?.value || '');
                        const parentId = normalizeGroupParentId(document.getElementById('groupParentSelect')?.value);
                        updateParentGroupSelect(parentId, editingGroupId);
                        updateGroupSortPositionOptions(editingGroupId, Number.isNaN(currentSortValue) ? null : currentSortValue, parentId);
                    }

                    // 如果有了选中的分组，高亮分组并刷新邮箱面板
                    if (currentGroupId) {
                        let group = groups.find(g => g.id === currentGroupId);
                        // 兜底：如果缓存的组已经被删了，回退到第一个组
                        if (!group && groups.length > 0) {
                            currentGroupId = groups[0].id;
                            group = groups[0];
                        }

                        if (group) {
                            selectGroup(currentGroupId);
                        }
                    }

                    updateMobileContext();
                } else {
                    container.innerHTML = renderEmptyStateMarkup('⚠️', data.error || '加载失败', {
                        onAction: 'loadGroups()',
                        actionTitle: '刷新分组列表'
                    });
                }
            } catch (error) {
                container.innerHTML = renderEmptyStateMarkup('⚠️', '加载失败', {
                    onAction: 'loadGroups()',
                    actionTitle: '刷新分组列表'
                });
                showToast('加载分组失败', 'error');
            }
        }

        // 渲染分组列表
        function renderGroupList(flatGroups) {
            const container = document.getElementById('groupList');
            const sourceGroups = Array.isArray(flatGroups) ? flatGroups : groups;

            groupTree = buildGroupTree(sourceGroups);
            if (!sourceGroups.length) {
                container.innerHTML = renderEmptyStateMarkup('📁', '暂无分组', {
                    onAction: 'loadGroups()',
                    actionTitle: '刷新分组列表'
                });
                return;
            }

            const showGroupDescriptions = shouldShowGroupDescriptions();
            container.innerHTML = renderGroupTree(groupTree, showGroupDescriptions);
        }

        function renderGroupTree(nodes, showGroupDescriptions = shouldShowGroupDescriptions()) {
            return nodes.map(group => {
                const isSystem = isSystemGroup(group);
                const isTempGroup = group.name === '临时邮箱';
                const isDefault = group.id === 1;
                const isMovable = !isSystem && !isDefault;
                const isDragging = groupDragState.isDragging && groupDragState.groupId === group.id;
                const level = normalizeGroupLevel(group);
                const hasChildren = Array.isArray(group.children) && group.children.length > 0;
                const collapsed = hasChildren && isGroupCollapsed(group.id);
                const groupName = normalizeGroupName(group.name);
                const groupIdBadgeText = formatGroupIdBadgeText(group.id);
                const count = group.descendant_account_count ?? group.account_count ?? 0;
                const groupDescription = String(group.description || '').trim();

                return `
                    <div class="group-item level-${level} ${currentGroupId === group.id ? 'active' : ''} ${isTempGroup ? 'temp-email-group' : ''} ${isMovable ? 'draggable' : ''} ${isDragging ? 'dragging' : ''}"
                          data-group-id="${group.id}"
                          data-parent-id="${normalizeGroupParentId(group.parent_id) || ''}"
                          data-level="${level}"
                          ${isMovable ? `onpointerdown="handleGroupPointerDown(event, ${group.id})"` : ''}
                          onclick="handleGroupClick(event, ${group.id})">
                        <div class="group-row-1">
                            ${hasChildren && !isTempGroup ? `<button type="button" class="group-toggle ${collapsed ? 'collapsed' : ''}" onclick="toggleGroupCollapsed(event, ${group.id})" title="${collapsed ? '展开' : '折叠'}">▾</button>` : '<span class="group-toggle-spacer"></span>'}
                            <div class="group-color" style="background-color: ${group.color || '#666'}"></div>
                            <span class="group-name">${escapeHtml(groupName)}${isTempGroup ? ' ⚡' : ''}</span>
                            <span class="group-count">${count || 0}</span>
                            <div class="group-actions">
                                ${!isSystem ? `<button class="group-action-btn" onclick="event.stopPropagation(); editGroup(${group.id})" title="编辑">✏️</button>` : ''}
                                ${!isDefault && !isSystem ? `<button class="group-action-btn" onclick="event.stopPropagation(); deleteGroup(${group.id})" title="删除">🗑️</button>` : ''}
                            </div>
                        </div>
                        ${showGroupDescriptions && groupDescription ? `
                        <div class="group-row-2">
                            <span class="group-description" title="${escapeHtml(groupDescription)}">${escapeHtml(groupDescription)}</span>
                        </div>
                        ` : ''}
                    </div>
                    ${hasChildren && !collapsed ? renderGroupTree(group.children, showGroupDescriptions) : ''}
                `;
            }).join('');
        }

        function getMovableGroups() {
            return groups.filter(group => !isSystemGroup(group) && Number(group.id) !== 1);
        }

        function reorderGroupData(orderIds, parentId = null) {
            const orderMap = new Map(orderIds.map((id, index) => [Number(id), index + 1]));
            groups = groups.map(group => {
                if (normalizeGroupParentId(group.parent_id) !== normalizeGroupParentId(parentId) || !orderMap.has(Number(group.id))) {
                    return group;
                }
                return { ...group, sort_order: orderMap.get(Number(group.id)) };
            });
            groupTree = buildGroupTree(groups);
        }

        function getGroupSortPositionCount(editingId = null, parentId = null) {
            const normalizedParentId = normalizeGroupParentId(parentId);
            const movableGroups = groups.filter(group =>
                !isSystemGroup(group)
                && Number(group.id) !== 1
                && Number(group.id) !== Number(editingId)
                && normalizeGroupParentId(group.parent_id) === normalizedParentId
            );
            return movableGroups.length + 1;
        }

        function updateGroupSortPositionOptions(editingId = null, selectedPosition = null, parentId = null) {
            const select = document.getElementById('groupSortPosition');
            if (!select) {
                return;
            }

            const optionCount = getGroupSortPositionCount(editingId, parentId);
            let html = '';
            for (let position = 1; position <= optionCount; position += 1) {
                let label = `第 ${position} 位`;
                if (position === 1) {
                    label += '（最前）';
                } else if (position === optionCount) {
                    label += '（最后）';
                }
                html += `<option value="${position}">${label}</option>`;
            }
            select.innerHTML = html;
            select.value = String(selectedPosition || optionCount);
        }

        function handleGroupClick(event, groupId) {
            if (Date.now() < suppressGroupClickUntil || groupDragState.isDragging) {
                event.preventDefault();
                return;
            }
            selectGroup(groupId);
        }

        function resetGroupDragState() {
            if (groupDragState.pressTimer) {
                clearTimeout(groupDragState.pressTimer);
            }

            if (groupDragState.placeholderEl && groupDragState.placeholderEl.parentNode) {
                groupDragState.placeholderEl.parentNode.removeChild(groupDragState.placeholderEl);
            }

            if (groupDragState.sourceEl) {
                groupDragState.sourceEl.classList.remove('dragging');
                groupDragState.sourceEl.style.position = '';
                groupDragState.sourceEl.style.left = '';
                groupDragState.sourceEl.style.top = '';
                groupDragState.sourceEl.style.width = '';
                groupDragState.sourceEl.style.zIndex = '';
                groupDragState.sourceEl.style.pointerEvents = '';
            }

            document.querySelectorAll('.group-item.drop-target, .group-item.drop-rejected').forEach(item => {
                item.classList.remove('drop-target', 'drop-rejected');
            });

            document.body.style.userSelect = '';
            groupDragState = createGroupDragState();
        }

        function getDragTargetItem(clientY) {
            const container = document.getElementById('groupList');
            const sourceEl = groupDragState.sourceEl;
            if (!container || !sourceEl) {
                return null;
            }
            return Array.from(container.querySelectorAll('.group-item.draggable'))
                .filter(item => item !== sourceEl);
        }

        function findClosestGroupItem(clientY) {
            const items = getDragTargetItem(clientY);
            if (!items?.length) {
                return null;
            }
            return items.find(item => {
                const rect = item.getBoundingClientRect();
                return clientY >= rect.top && clientY <= rect.bottom;
            }) || items.find(item => {
                const rect = item.getBoundingClientRect();
                return clientY < rect.top + (rect.height / 2);
            }) || items[items.length - 1];
        }

        function moveGroupPlaceholder(clientY) {
            const container = document.getElementById('groupList');
            const sourceEl = groupDragState.sourceEl;
            const placeholderEl = groupDragState.placeholderEl;
            if (!container || !sourceEl || !placeholderEl) {
                return;
            }

            document.querySelectorAll('.group-item.drop-target, .group-item.drop-rejected').forEach(item => {
                item.classList.remove('drop-target', 'drop-rejected');
            });

            const targetItem = findClosestGroupItem(clientY);
            if (!targetItem) {
                return;
            }

            const targetGroupId = Number(targetItem.dataset.groupId);
            const targetGroup = getGroupById(targetGroupId);
            const rect = targetItem.getBoundingClientRect();

            const relativeY = clientY - rect.top;
            const height = rect.height;
            const canNest = canMoveGroupToParent(groupDragState.groupId, targetGroupId);

            let isNestZone = false;
            let insertAfter = false;

            if (canNest) {
                if (relativeY >= height * 0.2 && relativeY <= height * 0.8) {
                    isNestZone = true;
                } else {
                    insertAfter = relativeY > height * 0.5;
                }
            } else {
                insertAfter = relativeY > height * 0.5;
            }

            if (isNestZone) {
                targetItem.classList.add('drop-target');
                placeholderEl.style.display = 'none';
                groupDragState.targetMode = 'move';
                groupDragState.targetGroupId = targetGroupId;
                groupDragState.targetParentId = targetGroupId;
                groupDragState.dropAllowed = true;
                return;
            }

            const targetParentId = normalizeGroupParentId(targetGroup?.parent_id);
            const sourceParentId = normalizeGroupParentId(getGroupById(groupDragState.groupId)?.parent_id);
            if (sourceParentId !== targetParentId) {
                targetItem.classList.add('drop-rejected');
                placeholderEl.style.display = 'none';
                groupDragState.targetMode = 'sort';
                groupDragState.targetGroupId = targetGroupId;
                groupDragState.targetParentId = targetParentId;
                groupDragState.dropAllowed = false;
                return;
            }

            placeholderEl.style.display = '';
            if (insertAfter) {
                targetItem.parentNode.insertBefore(placeholderEl, targetItem.nextSibling);
            } else {
                targetItem.parentNode.insertBefore(placeholderEl, targetItem);
            }

            groupDragState.targetMode = 'sort';
            groupDragState.targetGroupId = targetGroupId;
            groupDragState.targetParentId = targetParentId;
            groupDragState.insertAfter = insertAfter;
            groupDragState.dropAllowed = true;
        }

        function autoScrollGroupList(clientY) {
            const container = document.getElementById('groupList');
            if (!container) {
                return;
            }

            const rect = container.getBoundingClientRect();
            const edgeSize = 40;
            if (clientY < rect.top + edgeSize) {
                container.scrollTop -= 12;
            } else if (clientY > rect.bottom - edgeSize) {
                container.scrollTop += 12;
            }
        }

        function startGroupDrag(clientX, clientY) {
            const sourceEl = groupDragState.sourceEl;
            if (!sourceEl || groupDragState.isDragging) {
                return;
            }

            const rect = sourceEl.getBoundingClientRect();
            const placeholderEl = document.createElement('div');
            placeholderEl.className = 'group-placeholder';
            placeholderEl.style.height = `${rect.height}px`;

            sourceEl.parentNode.insertBefore(placeholderEl, sourceEl.nextSibling);
            sourceEl.classList.add('dragging');
            sourceEl.style.position = 'fixed';
            sourceEl.style.left = `${rect.left}px`;
            sourceEl.style.top = `${rect.top}px`;
            sourceEl.style.width = `${rect.width}px`;
            sourceEl.style.zIndex = '1200';
            sourceEl.style.pointerEvents = 'none';

            groupDragState.isDragging = true;
            groupDragState.placeholderEl = placeholderEl;
            groupDragState.offsetY = clientY - rect.top;
            groupDragState.fixedLeft = rect.left;
            suppressGroupClickUntil = Date.now() + 400;
            document.body.style.userSelect = 'none';

            moveGroupPlaceholder(clientY);
        }

        function handleGroupPointerDown(event, groupId) {
            if (event.button !== undefined && event.button !== 0) {
                return;
            }
            if (event.target.closest('.group-action-btn, .group-toggle')) {
                return;
            }

            const sourceEl = event.currentTarget;
            groupDragState = createGroupDragState();
            groupDragState.groupId = groupId;
            groupDragState.pointerId = event.pointerId;
            groupDragState.pointerType = event.pointerType || 'mouse';
            groupDragState.sourceEl = sourceEl;
            groupDragState.startX = event.clientX;
            groupDragState.startY = event.clientY;

            if (groupDragState.pointerType === 'touch') {
                groupDragState.pressTimer = window.setTimeout(() => {
                    startGroupDrag(groupDragState.startX, groupDragState.startY);
                }, 280);
            }
        }

        function handleGlobalGroupPointerMove(event) {
            if (!groupDragState.sourceEl || event.pointerId !== groupDragState.pointerId) {
                return;
            }

            const deltaX = event.clientX - groupDragState.startX;
            const deltaY = event.clientY - groupDragState.startY;
            const distance = Math.hypot(deltaX, deltaY);

            if (!groupDragState.isDragging) {
                if (groupDragState.pointerType === 'touch') {
                    if (distance > 8) {
                        resetGroupDragState();
                    }
                    return;
                }

                if (distance > 4) {
                    startGroupDrag(event.clientX, event.clientY);
                }
                return;
            }

            event.preventDefault();
            groupDragState.sourceEl.style.left = `${groupDragState.fixedLeft}px`;
            groupDragState.sourceEl.style.top = `${event.clientY - groupDragState.offsetY}px`;
            autoScrollGroupList(event.clientY);
            moveGroupPlaceholder(event.clientY);
        }

        async function finishGroupDrag() {
            if (!groupDragState.sourceEl) {
                resetGroupDragState();
                return;
            }

            const sourceGroupId = Number(groupDragState.groupId);
            const targetMode = groupDragState.targetMode;
            const targetGroupId = Number(groupDragState.targetGroupId);
            const targetParentId = normalizeGroupParentId(groupDragState.targetParentId);
            const insertAfter = !!groupDragState.insertAfter;
            const dropAllowed = groupDragState.dropAllowed !== false;

            resetGroupDragState();

            if (!dropAllowed) {
                showToast(targetMode === 'move' ? '移动后层级深度将超过 3 级' : '只能在同父级内排序', 'error');
                return;
            }

            if (targetMode === 'move') {
                await persistGroupMove(sourceGroupId, targetGroupId);
                return;
            }

            if (targetMode !== 'sort' || !targetGroupId) {
                return;
            }

            const newOrder = getSiblingGroupIds(targetParentId, sourceGroupId);
            const targetIndex = newOrder.indexOf(targetGroupId);
            if (targetIndex === -1) {
                return;
            }
            newOrder.splice(targetIndex + (insertAfter ? 1 : 0), 0, sourceGroupId);

            const previousOrder = getSiblingGroupIds(targetParentId);
            if (JSON.stringify(newOrder) === JSON.stringify(previousOrder)) {
                return;
            }

            reorderGroupData(newOrder, targetParentId);
            await persistGroupOrder(newOrder, targetParentId);
        }

        async function handleGlobalGroupPointerUp(event) {
            if (!groupDragState.sourceEl || event.pointerId !== groupDragState.pointerId) {
                return;
            }

            if (!groupDragState.isDragging) {
                resetGroupDragState();
                return;
            }

            suppressGroupClickUntil = Date.now() + 250;
            await finishGroupDrag();
        }

        async function persistGroupOrder(groupIds, parentId = null) {
            try {
                const response = await fetch('/api/groups/reorder', {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        group_ids: groupIds,
                        parent_id: parentId
                    })
                });
                const data = await response.json();

                if (data.success) {
                    showToast(data.message, 'success');
                    await loadGroups();
                } else {
                    handleApiError(data, '更新分组排序失败');
                    await loadGroups();
                }
            } catch (error) {
                showToast('更新分组排序失败', 'error');
                await loadGroups();
            }
        }

        async function persistGroupMove(groupId, parentId) {
            const group = getGroupById(groupId);
            if (!group) {
                return;
            }

            try {
                const response = await fetch(`/api/groups/${groupId}`, {
                    method: 'PUT',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        name: group.name,
                        description: group.description || '',
                        color: group.color || '#1a1a1a',
                        proxy_url: group.proxy_url || '',
                        fallback_proxy_url_1: group.fallback_proxy_url_1 || '',
                        fallback_proxy_url_2: group.fallback_proxy_url_2 || '',
                        parent_id: parentId,
                        sort_position: null
                    })
                });
                const data = await response.json();
                if (data.success) {
                    showToast(data.message || '分组已移动', 'success');
                } else {
                    handleApiError(data, '移动分组失败');
                }
                await loadGroups();
            } catch (error) {
                showToast('移动分组失败', 'error');
                await loadGroups();
            }
        }

        // 选择分组
        async function selectGroup(groupId) {
            if (Date.now() < suppressGroupClickUntil) {
                return;
            }

            currentGroupId = groupId;
            localStorage.setItem('outlook_last_group_id', groupId);

            // 检查是否是临时邮箱分组
            const group = groups.find(g => g.id === groupId);
            isTempEmailGroup = group && group.name === '临时邮箱';

            const expandedAncestors = expandAncestors(groupId);

            // 更新分组列表 UI
            if (expandedAncestors) {
                renderGroupList(groups);
            } else {
                document.querySelectorAll('.group-item').forEach(item => {
                    item.classList.toggle('active', parseInt(item.dataset.groupId) === groupId);
                });
            }

            // 更新邮箱面板标题
            if (group) {
                updateCurrentGroupHeader(group);
                document.getElementById('currentGroupColor').style.backgroundColor = group.color || '#666';

                // 更新导入邮箱时的默认分组
                const importSelect = document.getElementById('importGroupSelect');
                if (importSelect) {
                    importSelect.value = groupId;
                }
            }
            // 临时邮箱：先应用上次保存的筛选渠道，再更新面板（按钮样式依赖 filter 值）
            if (isTempEmailGroup) {
                // 读取缓存，如果没有或者无效（被设为all），则给默认值 gptmail 
                let storedFilter = localStorage.getItem('outlook_temp_email_filter');
                if (!storedFilter || storedFilter === 'all') {
                    storedFilter = 'gptmail';
                }
                window.tempEmailProviderFilter = storedFilter;
                localStorage.setItem('outlook_temp_email_filter', storedFilter);
            }
            // 更新账号面板头部动作
            updateAccountPanelActions();
            const shouldAdvanceToAccounts = isMobileLayout()
                && document.getElementById('groupPanel')?.classList.contains('show');

            // 加载该分组的邮箱
            if (isTempEmailGroup) {
                await loadTempEmails();
            } else {
                const searchQuery = getAccountSearchQuery();
                if (searchQuery) {
                    await searchAccounts(searchQuery);
                } else {
                    await loadAccountsByGroup(groupId);
                }
            }

            if (shouldAdvanceToAccounts) {
                openMobilePanel('account');
            }
            updateMobileContext();
        }

        // 刷新按钮（复用 refreshCurrentAccountList 功能）
        function renderAccountRefreshButton() {
            return `
                <button class="panel-action-btn" id="refreshAccountListBtn" onclick="refreshCurrentAccountList()" title="刷新邮箱列表">
                    <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                        <path d="M1 8a7 7 0 0 1 13.22-3.22M15 8a7 7 0 0 1-13.22 3.22"/>
                        <path d="M14 1v3.5H10.5M2 15v-3.5h3.5"/>
                    </svg>
                </button>
            `;
        }

        function closeAccountMoreMenu() {
            document.querySelectorAll('.account-more-dropdown').forEach(dropdown => {
                dropdown.classList.remove('is-open');
            });
        }

        function renderAccountSelectionMenuItem() {
            const active = accountSelectionMode === true;
            const label = active ? '退出批量选择' : '批量选择';
            return `
                <button class="dropdown-item account-menu-item account-menu-item--selection${active ? ' active' : ''}" role="menuitem"
                        onclick="toggleAccountSelectionMode(); closeAccountMoreMenu()"
                        title="${label}" aria-pressed="${active ? 'true' : 'false'}">
                    <span class="account-menu-item-icon">
                        <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                            <rect x="2" y="2" width="12" height="12" rx="2"></rect>
                            <path d="M5 8l2 2 4-4"></path>
                        </svg>
                    </span>
                    <span class="account-menu-item-label">${label}</span>
                    <span class="account-menu-item-check">
                        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M3 8.5l3.5 3.5L13 5"></path>
                        </svg>
                    </span>
                </button>
            `;
        }

        function renderAccountMinimalMenuItem() {
            const isMinimal = localStorage.getItem('outlook_account_list_minimal') === 'true';
            const label = isMinimal ? '切换详细展示' : '切换极简展示';
            return `
                <button class="dropdown-item account-menu-item account-menu-item--minimal${isMinimal ? ' active' : ''}" role="menuitem"
                        onclick="toggleAccountMinimalMode(); closeAccountMoreMenu()"
                        title="${label}" aria-pressed="${isMinimal ? 'true' : 'false'}">
                    <span class="account-menu-item-icon">
                        <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                            <rect x="2" y="2.5" width="12" height="2.5" rx="0.5"></rect>
                            <rect x="2" y="6.75" width="12" height="2.5" rx="0.5"></rect>
                            <rect x="2" y="11" width="12" height="2.5" rx="0.5"></rect>
                        </svg>
                    </span>
                    <span class="account-menu-item-label">${label}</span>
                    <span class="account-menu-item-check">
                        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M3 8.5l3.5 3.5L13 5"></path>
                        </svg>
                    </span>
                </button>
            `;
        }

        // 更多操作下拉（批量选择/管理标签/切换极简展示）
        function renderAccountMoreDropdown() {
            return `
                <div class="navbar-dropdown account-more-dropdown">
                    <button class="panel-action-btn account-more-btn dropdown-toggle" id="accountMoreBtn" title="更多操作" aria-haspopup="menu">
                        <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor">
                            <circle cx="3" cy="8" r="1.6"></circle>
                            <circle cx="8" cy="8" r="1.6"></circle>
                            <circle cx="13" cy="8" r="1.6"></circle>
                        </svg>
                    </button>
                    <div class="navbar-dropdown-menu" role="menu">
                        ${renderAccountSelectionMenuItem()}
                        <button class="dropdown-item account-menu-item account-menu-item--tags" role="menuitem"
                                onclick="showTagManagementModal(); closeAccountMoreMenu()" title="管理标签">
                            <span class="account-menu-item-icon">
                                <svg width="15" height="15" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                                    <path d="M7 1.5h6v6L6.5 14 2 9.5 7 1.5z"></path>
                                    <circle cx="9.5" cy="5" r="1.2" fill="currentColor"></circle>
                                </svg>
                            </span>
                            <span class="account-menu-item-label">管理标签</span>
                        </button>
                        ${renderAccountMinimalMenuItem()}
                    </div>
                </div>
            `;
        }

        function updateAccountPanelActions() {
            const actions = document.querySelector('.account-panel-header-actions');
            const searchInput = document.getElementById('globalSearch');
            if (!actions) return;
            if (isTempEmailGroup) {
                actions.innerHTML = `
                    ${renderAccountRefreshButton()}
                    <button class="panel-action-btn panel-action-btn-accent" onclick="generateTempEmail()" title="生成临时邮箱">
                        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                            <polygon points="9 1 2 9 8 9 7 15 14 7 8 7 9 1"></polygon>
                        </svg>
                    </button>
                    <button class="panel-action-btn panel-action-btn-primary" onclick="showAddAccountModal()" title="导入邮箱账号">
                        <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor">
                            <path fill-rule="evenodd"
                                d="M8 2a.75.75 0 01.75.75v4.5h4.5a.75.75 0 010 1.5h-4.5v4.5a.75.75 0 01-1.5 0v-4.5h-4.5a.75.75 0 010-1.5h4.5v-4.5A.75.75 0 018 2z" />
                        </svg>
                    </button>
                    ${renderAccountMoreDropdown()}
                `;
                const manualHelp = document.getElementById('accountManualSortHelp');
                if (manualHelp) manualHelp.hidden = true;
                // 显示渠道筛选、隐藏排序
                document.getElementById('tempEmailProviderFilter').style.display = 'flex';
                document.querySelector('.sort-control').style.display = 'none';
                document.getElementById('accountPageSizeContainer').style.display = 'none';
                syncAccountSearchScopeVisibility();
                updateTagFilter();
                // 同步筛选按钮样式
                const currentFilter = localStorage.getItem('outlook_temp_email_filter') || 'all';
                document.querySelectorAll('.provider-filter-btn').forEach(btn => {
                    btn.classList.toggle('active', btn.dataset.provider === currentFilter);
                });
                if (searchInput) {
                    searchInput.placeholder = '搜索临时邮箱地址或标签...';
                }
            } else {
                actions.innerHTML = `
                    ${renderAccountRefreshButton()}
                    <button class="panel-action-btn panel-action-btn-accent" onclick="showGetRefreshTokenModal()" title="授权并保存 Outlook 账号">
                        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
                            <circle cx="5.5" cy="10.5" r="3.5"></circle>
                            <path d="M8 8l5-5M13 3h2v2M11 5h2v2"></path>
                        </svg>
                    </button>
                    <button class="panel-action-btn panel-action-btn-primary" onclick="showAddAccountModal()" title="导入邮箱账号">
                        <svg width="16" height="16" viewBox="0 0 16 16" fill="currentColor">
                            <path fill-rule="evenodd"
                                d="M8 2a.75.75 0 01.75.75v4.5h4.5a.75.75 0 010 1.5h-4.5v4.5a.75.75 0 01-1.5 0v-4.5h-4.5a.75.75 0 010-1.5h4.5v-4.5A.75.75 0 018 2z" />
                        </svg>
                    </button>
                    ${renderAccountMoreDropdown()}
                `;
                // 隐藏渠道筛选、显示排序、恢复标签筛选
                document.getElementById('tempEmailProviderFilter').style.display = 'none';
                document.querySelector('.sort-control').style.display = 'flex';
                document.getElementById('accountPageSizeContainer').style.display = 'flex';
                syncAccountSearchScopeVisibility();
                syncAccountPageSizeSelect();
                syncAccountSortButtons();
                updateTagFilter();
                if (searchInput) {
                    searchInput.placeholder = '邮箱|别名|备注|标签';
                }
            }
            if (typeof syncAccountMoreActiveDot === 'function') {
                syncAccountMoreActiveDot();
            }
        }

        // 筛选临时邮箱渠道（点击已激活的按钮取消筛选）
        function filterTempEmailByProvider(provider) {
            if (provider === 'all') {
                localStorage.setItem('outlook_temp_email_filter', 'all');
            } else if (localStorage.getItem('outlook_temp_email_filter') === provider) {
                // 点击已激活的按钮取消筛选（显示全部）
                localStorage.setItem('outlook_temp_email_filter', 'all');
            } else {
                localStorage.setItem('outlook_temp_email_filter', provider);
            }

            // 更新按钮样式
            const currentFilter = localStorage.getItem('outlook_temp_email_filter') || 'all';
            document.querySelectorAll('.provider-filter-btn').forEach(btn => {
                btn.classList.toggle('active', btn.dataset.provider === currentFilter);
            });
            if (accountsCache['temp']) {
                renderTempEmailList(accountsCache['temp']);
            }
        }

        function getAccountTagFilterParams() {
            const tagIds = Array.from(selectedTagFilters || [])
                .map(value => normalizeTagFilterSelectionValue(value))
                .filter(value => value !== null);
            const excludeTagIds = Array.from(excludedTagFilters || [])
                .map(value => normalizeTagFilterSelectionValue(value))
                .filter(value => value !== null);
            return { tagIds, excludeTagIds };
        }

        function hasAccountServerSideFilters() {
            const filters = getAccountTagFilterParams();
            return filters.tagIds.length > 0 || filters.excludeTagIds.length > 0;
        }

        function loadStoredAccountTagFilterValues(storageKey) {
            try {
                const storedValue = localStorage.getItem(storageKey);
                const values = storedValue ? JSON.parse(storedValue) : [];
                if (!Array.isArray(values)) {
                    return new Set();
                }
                const normalizedValues = Array.from(new Set(
                    values
                        .map(value => normalizeTagFilterSelectionValue(value))
                        .filter(value => value !== null)
                ));
                if (JSON.stringify(values) !== JSON.stringify(normalizedValues)) {
                    try {
                        localStorage.setItem(storageKey, JSON.stringify(normalizedValues));
                    } catch (error) {
                        // 内存中的规范化状态仍可用于当前会话。
                    }
                }
                return new Set(normalizedValues);
            } catch (error) {
                return new Set();
            }
        }

        function saveAccountTagFilterPreferenceValues(storageKey, values) {
            const normalizedValues = Array.from(values || [])
                .map(value => normalizeTagFilterSelectionValue(value))
                .filter(value => value !== null);
            localStorage.setItem(storageKey, JSON.stringify(Array.from(new Set(normalizedValues))));
        }

        function loadAccountTagFilterPreference() {
            return loadStoredAccountTagFilterValues(ACCOUNT_TAG_FILTER_STORAGE_KEY);
        }

        function saveAccountTagFilterPreference() {
            saveAccountTagFilterPreferenceValues(ACCOUNT_TAG_FILTER_STORAGE_KEY, selectedTagFilters);
        }

        function loadAccountTagExcludeFilterPreference() {
            return loadStoredAccountTagFilterValues(ACCOUNT_TAG_EXCLUDE_FILTER_STORAGE_KEY);
        }

        function saveAccountTagExcludeFilterPreference() {
            saveAccountTagFilterPreferenceValues(ACCOUNT_TAG_EXCLUDE_FILTER_STORAGE_KEY, excludedTagFilters);
        }

        selectedTagFilters = loadAccountTagFilterPreference();
        excludedTagFilters = loadAccountTagExcludeFilterPreference();

        function normalizeAccountPageSize(value) {
            const parsed = parseInt(value, 10);
            if (!Number.isFinite(parsed)) {
                return ACCOUNT_LIST_DEFAULT_PAGE_SIZE;
            }
            return Math.max(1, Math.min(parsed, ACCOUNT_LIST_MAX_PAGE_SIZE));
        }

        function getAccountPageSize() {
            accountListPageSize = normalizeAccountPageSize(accountListPageSize);
            return accountListPageSize;
        }

        function syncAccountPageSizeSelect() {
            const select = document.getElementById('accountPageSizeSelect');
            if (select) {
                const hasMatchingOption = Array.from(select.options)
                    .some(option => option.value === String(getAccountPageSize()));
                if (!hasMatchingOption) {
                    accountListPageSize = ACCOUNT_LIST_DEFAULT_PAGE_SIZE;
                    localStorage.setItem('outlook_account_page_size', String(accountListPageSize));
                }
                select.value = String(getAccountPageSize());
            }
        }

        function initAccountPageSizeSelect() {
            accountListPageSize = normalizeAccountPageSize(
                localStorage.getItem('outlook_account_page_size') || ACCOUNT_LIST_DEFAULT_PAGE_SIZE
            );
            syncAccountPageSizeSelect();
        }

        function getAccountSearchScope() {
            const select = document.getElementById('accountSearchScopeSelect');
            return select?.value === 'group' ? 'group' : 'all';
        }

        function getAccountSearchScopeKey() {
            return getAccountSearchScope() === 'group' && currentGroupId
                ? `group:${currentGroupId}`
                : 'all';
        }

        function getAccountSearchQuery() {
            return (document.getElementById('globalSearch')?.value || '').trim();
        }

        function saveAccountSearchQueryPreference(value) {
            const query = String(value || '');
            if (query.trim()) {
                localStorage.setItem(ACCOUNT_SEARCH_QUERY_STORAGE_KEY, query);
            } else {
                localStorage.removeItem(ACCOUNT_SEARCH_QUERY_STORAGE_KEY);
            }
        }

        function initAccountSearchInput() {
            const input = document.getElementById('globalSearch');
            if (!input) {
                return;
            }
            const savedQuery = localStorage.getItem(ACCOUNT_SEARCH_QUERY_STORAGE_KEY);
            if (savedQuery !== null) {
                input.value = savedQuery;
            }
        }

        function setAccountSearchScope(value, persist = true) {
            const normalizedScope = value === 'all' ? 'all' : 'group';
            const select = document.getElementById('accountSearchScopeSelect');
            if (select) {
                select.value = normalizedScope;
            }
            if (persist) {
                localStorage.setItem('outlook_account_search_scope', normalizedScope);
            }
            return normalizedScope;
        }

        function initAccountSearchScopeSelect() {
            const select = document.getElementById('accountSearchScopeSelect');
            if (!select) {
                return;
            }
            const savedScope = localStorage.getItem('outlook_account_search_scope');
            select.value = savedScope === 'all' ? 'all' : 'group';
        }

        function syncAccountSearchScopeVisibility() {
            const container = document.querySelector('.search-container');
            const wrap = document.getElementById('accountSearchScopeWrap');
            const select = document.getElementById('accountSearchScopeSelect');
            const hidden = !!isTempEmailGroup;

            if (container) {
                container.classList.toggle('search-container--single', hidden);
            }
            if (wrap) {
                wrap.hidden = hidden;
            }
            if (select) {
                select.disabled = hidden;
            }
        }

        function handleAccountSearchScopeChange(value) {
            setAccountSearchScope(value);
            const searchQuery = getAccountSearchQuery();
            if (searchQuery && !isTempEmailGroup) {
                searchAccounts(searchQuery, true);
            } else if (!isTempEmailGroup && hasAccountServerSideFilters()) {
                invalidateAccountCaches();
                refreshVisibleAccountList(true);
            }
        }

        function handleAccountPageSizeChange(value) {
            accountListPageSize = normalizeAccountPageSize(value);
            localStorage.setItem('outlook_account_page_size', String(accountListPageSize));
            syncAccountPageSizeSelect();
            invalidateAccountCaches();
            if (!isTempEmailGroup) {
                refreshVisibleAccountList(true);
            }
        }

        function appendAccountListParams(params) {
            params.set('limit', String(getAccountPageSize()));
            params.set('sort_by', currentSortBy || 'created_at');
            params.set('sort_order', currentSortOrder || 'desc');

            const filters = getAccountTagFilterParams();
            if (filters.tagIds.length) {
                params.set('tag_ids', filters.tagIds.join(','));
            }
            filters.excludeTagIds.forEach(tagId => {
                params.append('exclude_tag_ids', String(tagId));
            });
            return params;
        }

        function updateAccountPaginationState(mode, key, data, loadedCount, loading = false) {
            accountPaginationState = {
                mode,
                key,
                total: Number.isFinite(Number(data?.total)) ? Number(data.total) : loadedCount,
                loaded: loadedCount,
                hasMore: data?.has_more === true,
                loading
            };
        }

        function resetAccountListSource(isTemp = false) {
            // 替换列表会触发滚动事件，先让旧分页和批量选择失效。
            currentAccountListSource = [];
            updateAccountPaginationState('', '', null, 0);
            resetAccountListView(isTemp);
        }

        function showAccountAppendError() {
            const button = document.querySelector('#accountPaginationFooter .account-pagination-btn');
            if (button) button.textContent = '重试';
            showToast('加载更多账号失败，请重试', 'error');
        }

        function setAccountPaginationLoading(loading) {
            accountPaginationState.loading = loading;
            const footer = document.getElementById('accountPaginationFooter');
            if (footer) {
                footer.classList.toggle('is-loading', loading);
                const text = footer.querySelector('.account-pagination-text');
                if (text) {
                    if (loading) {
                        text.textContent = '加载中...';
                    } else {
                        const total = Number(accountPaginationState.total) || 0;
                        const loaded = Math.min(Number(accountPaginationState.loaded) || 0, total || Number(accountPaginationState.loaded) || 0);
                        text.textContent = accountPaginationState.hasMore
                            ? `已加载 ${loaded} / ${total} 个邮箱`
                            : `已加载全部 ${total} 个邮箱`;
                    }
                }
            }
        }

        function renderAccountPaginationFooter(visibleCount) {
            if (!accountPaginationState.total && !accountPaginationState.hasMore) {
                return '';
            }

            const total = Math.max(Number(accountPaginationState.total) || 0, visibleCount);
            const loaded = Math.max(Number(accountPaginationState.loaded) || visibleCount, visibleCount);
            if (!accountPaginationState.hasMore && total <= getAccountPageSize()) {
                return '';
            }

            const text = accountPaginationState.hasMore
                ? `已加载 ${Math.min(loaded, total)} / ${total} 个邮箱`
                : `已加载全部 ${total} 个邮箱`;
            const action = accountPaginationState.hasMore
                ? '<button class="account-pagination-btn" type="button" onclick="loadMoreAccounts()">加载更多</button>'
                : '';

            return `
                <div class="account-pagination-footer ${accountPaginationState.loading ? 'is-loading' : ''}" id="accountPaginationFooter">
                    <span class="account-pagination-text">${escapeHtml(accountPaginationState.loading ? '加载中...' : text)}</span>
                    ${action}
                </div>
            `;
        }

        function maybeLoadMoreAccounts() {
            if (accountDragState || accountSortSaving) return;
            const container = document.getElementById('accountList');
            if (!container || accountPaginationState.loading || !accountPaginationState.hasMore) {
                return;
            }
            const distanceToBottom = container.scrollHeight - container.scrollTop - container.clientHeight;
            if (distanceToBottom < 180) {
                loadMoreAccounts();
            }
        }

        function initAccountListScroll() {
            const accountList = document.getElementById('accountList');
            if (!accountList || accountList.dataset.boundPaging) return;
            accountList.dataset.boundPaging = 'true';
            accountList.addEventListener('scroll', maybeLoadMoreAccounts, { passive: true });
        }

        async function loadMoreAccounts() {
            if (accountDragState || accountSortSaving) return;
            if (accountPaginationState.loading || !accountPaginationState.hasMore) {
                return;
            }

            const searchQuery = getAccountSearchQuery();
            const mode = searchQuery ? 'search' : 'group';
            const key = searchQuery ? `${getAccountSearchScopeKey()}:${searchQuery}` : String(currentGroupId);
            if (isTempEmailGroup || accountPaginationState.mode !== mode || accountPaginationState.key !== key
                || accountPaginationState.loaded !== currentAccountListSource.length) return;
            if (searchQuery) {
                await searchAccounts(searchQuery, false, true);
            } else if (currentGroupId) {
                await loadAccountsByGroup(currentGroupId, false, true);
            }
        }

        // 加载分组下的账号
        async function loadAccountsByGroup(groupId, forceRefresh = false, append = false) {
            const requestId = ++accountListRequestSeq;
            if (!append) resetAccountListSource();
            const container = document.getElementById('accountList');
            const cacheAllowed = !hasAccountServerSideFilters();

            // 如果有缓存且不强制刷新，直接使用缓存
            if (!append && !forceRefresh && cacheAllowed && accountsCache[groupId]) {
                updateAccountPaginationState('group', String(groupId), {
                    total: accountsCache[groupId].length,
                    has_more: false
                }, accountsCache[groupId].length);
                renderFilteredAccountList(accountsCache[groupId]);
                return;
            }

            const offset = append ? currentAccountListSource.length : 0;
            if (append) {
                setAccountPaginationLoading(true);
            } else {
                container.innerHTML = '<div class="loading loading-small"><div class="loading-spinner"></div></div>';
            }

            const params = new URLSearchParams({
                offset: String(offset)
            });
            if (getAccountSearchScope() === 'group' || !hasAccountServerSideFilters()) {
                params.set('group_id', String(groupId));
            }
            appendAccountListParams(params);

            try {
                const response = await fetch(`/api/accounts?${params.toString()}`);
                const data = await response.json();
                if (requestId !== accountListRequestSeq) {
                    return;
                }

                if (data.success) {
                    const nextAccounts = append
                        ? currentAccountListSource.concat(data.accounts || [])
                        : (data.accounts || []);
                    if (cacheAllowed && !data.has_more && nextAccounts.length <= getAccountPageSize()) {
                        accountsCache[groupId] = nextAccounts;
                    } else if (!append) {
                        delete accountsCache[groupId];
                    } else if (nextAccounts.length > getAccountPageSize()) {
                        delete accountsCache[groupId];
                    }
                    updateAccountPaginationState('group', String(groupId), data, nextAccounts.length);
                    renderFilteredAccountList(nextAccounts, append);
                } else if (append) {
                    showAccountAppendError();
                } else {
                    container.innerHTML = renderEmptyStateMarkup('⚠️', data.error || '加载失败', {
                        onAction: `loadAccountsByGroup(${Number(groupId)}, true)`,
                        actionTitle: '刷新账号列表'
                    });
                }
            } catch (error) {
                if (requestId !== accountListRequestSeq) return;
                if (append) {
                    showAccountAppendError();
                } else {
                    container.innerHTML = renderEmptyStateMarkup('⚠️', '加载失败', {
                        onAction: `loadAccountsByGroup(${Number(groupId)}, true)`,
                        actionTitle: '刷新账号列表'
                    });
                }
            } finally {
                if (requestId === accountListRequestSeq) {
                    setAccountPaginationLoading(false);
                }
            }
        }

        function renderAccountTagSummary(tags, accountId) {
            const safeTags = Array.isArray(tags) ? tags : [];
            const visibleTags = safeTags.slice(0, 2);
            const hiddenCount = Math.max(0, safeTags.length - visibleTags.length);
            const canRemoveTags = Number.isFinite(Number(accountId)) && Number(accountId) > 0;

            let html = visibleTags.map(tag => `
                <span class="account-status-pill tag" style="--pill-accent: ${tag.color}">
                    ${escapeHtml(tag.name)}
                    ${canRemoveTags ? `<span class="tag-delete-btn" onclick="handleRemoveAccountTag(event, ${Number(accountId)}, ${Number(tag.id)}, '${escapeHtml(tag.name)}')">&times;</span>` : ''}
                </span>
            `).join('');

            if (hiddenCount > 0) {
                html += `<span class="account-status-pill outline">+${hiddenCount}</span>`;
            }

            return html;
        }

        async function handleRemoveAccountTag(event, accountId, tagId, tagName) {
            if (event) {
                event.stopPropagation();
                event.preventDefault();
            }
            if (!(await showConfirmModal(`确定要从该邮箱移除标签 "${tagName}" 吗？`, { title: '移除标签', confirmText: '确认移除', danger: true }))) {
                return;
            }
            try {
                const response = await fetch('/api/accounts/tags', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        account_ids: [accountId],
                        tag_id: tagId,
                        action: 'remove'
                    })
                });
                const data = await response.json();
                if (data.success) {
                    showToast('标签已成功移除', 'success');
                    if (typeof invalidateAccountCaches === 'function') {
                        invalidateAccountCaches();
                    }
                    if (typeof refreshVisibleAccountList === 'function') {
                        refreshVisibleAccountList(true);
                    }
                } else {
                    handleApiError(data, '移除标签失败');
                }
            } catch (error) {
                showToast('移除标签失败: ' + error.message, 'error');
            }
        }

        function renderAccountAliasSummary(aliases) {
            const safeAliases = Array.isArray(aliases) ? aliases.filter(Boolean) : [];
            if (!safeAliases.length) return '';

            const visibleAliases = safeAliases.slice(0, 2);
            const hiddenCount = Math.max(0, safeAliases.length - visibleAliases.length);
            const aliasText = visibleAliases.join(' / ');
            const suffix = hiddenCount > 0 ? ` +${hiddenCount}` : '';
            return `<div class="account-aliases" title="${escapeHtml(safeAliases.join('\n'))}">别名: ${escapeHtml(aliasText)}${suffix}</div>`;
        }

        function renderAccountGroupSummary(account, showGroupInfo = false) {
            if (!showGroupInfo) return '';

            const groupColor = account.group_color || '#666666';
            const groupName = normalizeGroupName(account.group_name, '默认分组');
            const groupIdBadgeText = formatGroupIdBadgeText(account.group_id);
            return `
                <div class="account-group-summary" title="所属分组: ${escapeHtml(groupName)}">
                    <span class="account-group-dot" style="background-color: ${escapeHtml(groupColor)}"></span>
                    <span class="account-group-name">${escapeHtml(groupName)}</span>
                    ${groupIdBadgeText ? `<span class="group-id-badge account-group-id-badge">${escapeHtml(groupIdBadgeText)}</span>` : ''}
                </div>
            `;
        }

        function isAccountRowInteractiveTarget(target) {
            if (!target || typeof target.closest !== 'function') {
                return false;
            }
            return !!target.closest(
                '.account-menu-wrap, .account-action-btn, .account-menu-trigger, .account-menu-panel, .account-select-checkbox, .account-error-btn, button, input, a'
            );
        }

        function handleAccountItemClick(event, email, isTemp = false, accountId = 0) {
            if (Date.now() < suppressAccountClickUntil) {
                event?.preventDefault();
                return;
            }
            if (isAccountRowInteractiveTarget(event?.target)) {
                return;
            }
            if (accountSelectionMode || event?.shiftKey) {
                handleAccountRowSelectionClick(event);
                return;
            }
            if (isTemp) {
                selectTempEmail(email);
            } else {
                selectAccount(email, accountId);
            }
        }

        // 渲染邮箱列表
        function renderAccountList(accounts, append = false) {
            cancelAccountDrag();
            const container = document.getElementById('accountList');
            const previous = accountListView.rows;
            const footer = append && document.getElementById('accountPaginationFooter');
            // 客户端筛选与排序可能改变分页边界，只有旧行顺序未变时才复用。
            const reuse = footer && previous.every((row, i) => accounts[i] === row);
            accountListView.rows = accounts;
            if (!reuse && accountListView.selectedIds.size) {
                const visible = new Set(accounts.map(row => String(row.id)));
                accountListView.selectedIds.forEach(id => {
                    if (!visible.has(id)) accountListView.selectedIds.delete(id);
                });
            }
            const isSearchMode = !!(document.getElementById('globalSearch')?.value || '').trim();
            const hasTagFilters = hasAccountServerSideFilters();
            const showSearchGroupInfo = (isSearchMode || hasTagFilters) && getAccountSearchScope() === 'all';
            const normalizedGroupId = Number(currentGroupId);
            const refreshAction = Number.isFinite(normalizedGroupId) && normalizedGroupId > 0
                ? `loadAccountsByGroup(${normalizedGroupId}, true)`
                : '';

            if (accounts.length === 0) {
                container.innerHTML = isSearchMode
                    ? renderEmptyStateMarkup('📭', '未找到匹配邮箱')
                    : renderEmptyStateMarkup('📭', '该分组暂无邮箱', {
                        onAction: refreshAction,
                        actionTitle: '刷新账号列表'
                    });
                updateBatchActionBar();
                return;
            }

            const rows = reuse ? accounts.slice(previous.length) : accounts;
            const markup = rows.map(acc => `
                <div class="account-item ${currentSortBy === 'manual' ? 'account-manual-sort' : ''} ${currentAccount === acc.email ? 'active' : ''} ${acc.status === 'inactive' ? 'inactive' : ''}"
                     data-account-id="${acc.id}"
                     onclick="handleAccountItemClick(event, '${escapeJs(acc.email)}', false, ${Number(acc.id) || 0})">
                    <input type="checkbox" class="account-select-checkbox" value="${acc.id}"
                           ${accountListView.selectedIds.has(String(acc.id)) ? 'checked' : ''}
                           data-account-email="${escapeHtml(acc.email)}"
                           data-account-type="${escapeHtml(acc.account_type || 'outlook')}"
                           data-refreshable="${acc.account_type !== 'imap' ? 'true' : 'false'}"
                           data-forward-enabled="${acc.forward_enabled ? 'true' : 'false'}"
                           onclick="handleAccountSelectionCheckboxClick(event)">
                    <div class="account-body">
                        <div class="account-title-row">
                            <div class="account-email-wrap">
                                <div class="account-email" ${renderAccountSortNameAttributes(acc)} title="${escapeHtml(acc.email)}" style="${acc.last_refresh_status === 'failed' ? 'color: #b42318;' : ''}">
                                    ${escapeHtml(acc.email)}
                                </div>
                            </div>
                        </div>
                        <div class="account-meta-row">
                            <span class="account-status-pill provider"
                                style="--pill-accent: ${acc.account_type === 'imap' ? '#0ea5e9' : '#2563eb'}">
                                ${escapeHtml(getProviderLabel(acc.provider || (acc.account_type === 'imap' ? 'custom' : 'outlook')))}
                            </span>
                            ${acc.status === 'inactive' ? '<span class="account-status-pill muted">已停用</span>' : ''}
                            ${acc.last_refresh_status === 'failed' ? '<span class="account-status-pill danger">刷新失败</span>' : ''}
                        </div>
                        ${renderAccountGroupSummary(acc, showSearchGroupInfo)}
                        ${renderAccountAliasSummary(acc.aliases)}
                        ${acc.remark && acc.remark.trim() ? `<div class="account-remark" title="${escapeHtml(acc.remark)}">${escapeHtml(acc.remark)}</div>` : ''}
                        ${(acc.tags || []).length ? `<div class="account-tags">${renderAccountTagSummary(acc.tags, acc.id)}</div>` : ''}
                        ${renderAccountFooter(acc)}
                    </div>
                    <div class="account-menu-wrap">
                        <button class="account-menu-trigger" type="button" data-account-menu-toggle="true" title="更多操作">⋯</button>
                        <div class="account-menu-panel">
                            ${currentSortBy === 'manual' ? `
                                <button class="account-action-btn" type="button" onclick="event.stopPropagation(); moveAccountByOffset(${Number(acc.id)}, -1)">上移</button>
                                <button class="account-action-btn" type="button" onclick="event.stopPropagation(); moveAccountByOffset(${Number(acc.id)}, 1)">下移</button>
                            ` : ''}
                            <button class="account-action-btn" type="button" data-account-action="copy" data-account-email="${escapeHtml(acc.email)}">复制邮箱</button>
                            <button class="account-action-btn" type="button" data-account-action="share" data-account-id="${acc.id}" data-account-email="${escapeHtml(acc.email)}">分享邮箱</button>
                            <button class="account-action-btn" type="button" data-account-action="forwardingLogs" data-account-id="${acc.id}" data-account-email="${escapeHtml(acc.email)}">转发日志</button>
                            <button class="account-action-btn" type="button" data-account-action="toggleStatus" data-account-id="${acc.id}" data-account-status="${escapeHtml(acc.status || 'active')}">${acc.status === 'inactive' ? '启用账号' : '停用账号'}</button>
                            ${(acc.account_type || 'outlook') !== 'imap' ? `<button class="account-action-btn" type="button" data-account-action="outlookAutoAuth" data-account-id="${acc.id}" data-account-email="${escapeHtml(acc.email)}">加入自动授权</button>` : ''}
                            <button class="account-action-btn" type="button" data-account-action="edit" data-account-id="${acc.id}">编辑账号</button>
                            <button class="account-action-btn delete" type="button" data-account-action="delete" data-account-id="${acc.id}" data-account-email="${escapeHtml(acc.email)}">删除账号</button>
                        </div>
                    </div>
                </div>
            `).join('') + renderAccountPaginationFooter(accounts.length);
            if (reuse) footer.outerHTML = markup;
            else container.innerHTML = markup;
            updateBatchActionBar();
            maybeLoadMoreAccounts();
        }

        // 排序相关变量
        const ACCOUNT_SORT_DEFAULT_BY = 'sort_order';
        const ACCOUNT_SORT_DEFAULT_ORDERS = {
            sort_order: 'asc',
            manual: 'asc',
            created_at: 'desc',
            email: 'asc'
        };

        function normalizeAccountSortBy(value) {
            const candidate = String(value || '').trim();
            return Object.prototype.hasOwnProperty.call(ACCOUNT_SORT_DEFAULT_ORDERS, candidate)
                ? candidate
                : ACCOUNT_SORT_DEFAULT_BY;
        }

        function normalizeAccountSortOrder(value, sortBy = ACCOUNT_SORT_DEFAULT_BY) {
            if (sortBy === 'manual') return 'asc';
            if (value === 'asc' || value === 'desc') {
                return value;
            }
            return ACCOUNT_SORT_DEFAULT_ORDERS[normalizeAccountSortBy(sortBy)] || 'asc';
        }

        function loadAccountSortPreference() {
            try {
                const saved = JSON.parse(localStorage.getItem(ACCOUNT_SORT_STORAGE_KEY) || '{}');
                const by = normalizeAccountSortBy(saved?.by);
                return {
                    by,
                    order: normalizeAccountSortOrder(saved?.order, by)
                };
            } catch (error) {
                return {
                    by: ACCOUNT_SORT_DEFAULT_BY,
                    order: ACCOUNT_SORT_DEFAULT_ORDERS[ACCOUNT_SORT_DEFAULT_BY]
                };
            }
        }

        function saveAccountSortPreference() {
            currentSortBy = normalizeAccountSortBy(currentSortBy);
            currentSortOrder = normalizeAccountSortOrder(currentSortOrder, currentSortBy);
            localStorage.setItem(ACCOUNT_SORT_STORAGE_KEY, JSON.stringify({
                by: currentSortBy,
                order: currentSortOrder
            }));
        }

        function syncAccountSortButtons() {
            const manualHelp = document.getElementById('accountManualSortHelp');
            if (manualHelp && (currentSortBy !== 'manual' || isTempEmailGroup)) {
                clearTimeout(accountSortHelpTimer);
                manualHelp.hidden = true;
            }
            document.querySelectorAll('.sort-btn').forEach(btn => {
                btn.classList.remove('active');
                btn.style.backgroundColor = '#ffffff';
                btn.style.color = '#666';
                btn.style.borderColor = '#e5e5e5';
            });

            const activeBtn = document.querySelector(`[data-sort="${currentSortBy}"]`);
            if (activeBtn) {
                activeBtn.classList.add('active');
                activeBtn.style.backgroundColor = '#1a1a1a';
                activeBtn.style.color = '#ffffff';
                activeBtn.style.borderColor = '#1a1a1a';
            }
        }

        const savedAccountSort = loadAccountSortPreference();
        let currentSortBy = savedAccountSort.by;
        let currentSortOrder = savedAccountSort.order;
        let suppressGroupClickUntil = 0;
        function createGroupDragState() {
            return {
                groupId: null,
                pointerId: null,
                pointerType: 'mouse',
                sourceEl: null,
                placeholderEl: null,
                targetMode: null,
                targetGroupId: null,
                targetParentId: null,
                insertAfter: false,
                dropAllowed: true,
                pressTimer: null,
                isDragging: false,
                startX: 0,
                startY: 0,
                offsetY: 0,
                fixedLeft: 0
            };
        }
        let groupDragState = createGroupDragState();

        function renderAccountFooter(acc) {
            const footerParts = [];
            const sortOrder = getAccountSortOrderValue(acc);
            if (shouldShowAccountSortOrder() && sortOrder !== null) {
                footerParts.push(`<span class="account-sort-order">排序值 ${escapeHtml(String(sortOrder))}</span>`);
            }
            if (shouldShowAccountCreatedAt() && acc.created_at) {
                footerParts.push(`<span class="account-created-at" title="${escapeHtml(acc.created_at || '')}">${escapeHtml(formatAbsoluteDateTime(acc.created_at))}</span>`);
            }
            if (acc.last_refresh_status === 'failed') {
                footerParts.push('<button class="account-error-btn" onclick="event.stopPropagation(); showRefreshError(' + acc.id + ', \'' + escapeJs(acc.last_refresh_error || '未知错误') + '\', \'' + escapeJs(acc.email) + '\', \'' + escapeJs(acc.account_type || 'outlook') + '\')">查看错误</button>');
            }
            if (!footerParts.length) {
                return '';
            }
            return `<div class="account-refresh-row">${footerParts.join('')}</div>`;
        }

        function getAccountSortOrderValue(account) {
            const value = parseInt(account?.sort_order, 10);
            return Number.isFinite(value) && value > 0 ? value : null;
        }

        function getAccountCreatedAtValue(account) {
            const value = Date.parse(account?.created_at || '');
            return Number.isNaN(value) ? 0 : value;
        }

        function compareAccountsByCreatedAt(a, b, order = 'desc') {
            const createdA = getAccountCreatedAtValue(a);
            const createdB = getAccountCreatedAtValue(b);
            return order === 'asc' ? createdA - createdB : createdB - createdA;
        }

        function compareAccountsByEmail(a, b, order = 'asc') {
            const emailA = String(a?.email || '').toLowerCase();
            const emailB = String(b?.email || '').toLowerCase();
            return order === 'asc'
                ? emailA.localeCompare(emailB)
                : emailB.localeCompare(emailA);
        }

        let accountDragState = null;
        let accountSortSaving = false;
        let accountSortHelpTimer = null;
        let suppressAccountClickUntil = 0;

        function showAccountSortHelp() {
            const help = document.getElementById('accountManualSortHelp');
            if (!help || currentSortBy !== 'manual' || isTempEmailGroup) return;
            clearTimeout(accountSortHelpTimer);
            const optionsRow = document.getElementById('accountListOptionsRow');
            const panel = help.closest('.account-panel');
            help.hidden = false;
            if (optionsRow && panel) {
                const rowBounds = optionsRow.getBoundingClientRect();
                help.style.top = `${rowBounds.top - panel.getBoundingClientRect().top + (rowBounds.height - help.offsetHeight) / 2}px`;
            }
            accountSortHelpTimer = setTimeout(() => { help.hidden = true; }, 3000);
        }

        function renderAccountSortNameAttributes(account) {
            if (currentSortBy !== 'manual' || isTempEmailGroup) return '';
            return `data-account-sort-name="true" tabindex="0" role="button"
                aria-label="${escapeHtml(account.email)}，长按拖动排序，也可按上下方向键调整"
                aria-disabled="${accountSortSaving}" aria-describedby="accountManualSortHelp"
                onpointerdown="startAccountDrag(event, ${Number(account.id)})"
                onkeydown="handleAccountSortKey(event, ${Number(account.id)})"
                oncontextmenu="event.preventDefault()"`;
        }

        function cancelAccountDrag() {
            const state = accountDragState;
            if (!state) return;
            accountDragState = null;
            clearTimeout(state.pressTimer);
            state.controller.abort();
            cancelAnimationFrame(state.frame);
            state.source.classList.remove('account-sort-dragging');
            state.target?.classList.remove('account-sort-before', 'account-sort-after');
            if (state.active) suppressAccountClickUntil = Date.now() + 400;
            if (state.nameEl.hasPointerCapture(state.pointerId)) {
                state.nameEl.releasePointerCapture(state.pointerId);
            }
        }

        function updateAccountDropTarget() {
            const state = accountDragState;
            if (!state?.active || !state.moved) return;
            state.target?.classList.remove('account-sort-before', 'account-sort-after');
            state.target = null;
            const bounds = state.container.getBoundingClientRect();
            if (state.x < bounds.left || state.x > bounds.right
                || state.y < Math.max(0, bounds.top) || state.y > Math.min(window.innerHeight, bounds.bottom)) return;
            const rows = Array.from(state.container.querySelectorAll('.account-item[data-account-id]'))
                .filter(row => row !== state.source);
            const nextRow = rows.find(row => {
                const rect = row.getBoundingClientRect();
                return state.y < rect.top + rect.height / 2;
            });
            state.target = nextRow || rows[rows.length - 1];
            if (!state.target) return;
            state.position = nextRow ? 'before' : 'after';
            state.target.classList.add(`account-sort-${state.position}`);
        }

        function scrollAccountDrag() {
            const state = accountDragState;
            if (!state?.active) return;
            if (state.moved) {
                const rect = state.container.getBoundingClientRect();
                if (state.x >= rect.left && state.x <= rect.right) {
                    const top = Math.max(0, rect.top);
                    const bottom = Math.min(window.innerHeight, rect.bottom);
                    let delta = 0;
                    if (state.y >= top && state.y < top + 40) delta = -12;
                    if (state.y <= bottom && state.y > bottom - 40) delta = 12;
                    state.container.scrollTop += delta;
                    updateAccountDropTarget();
                }
            }
            state.frame = requestAnimationFrame(scrollAccountDrag);
        }

        function startAccountDrag(event, accountId) {
            if (currentSortBy !== 'manual' || isTempEmailGroup || accountSortSaving
                || accountPaginationState.loading || event.isPrimary === false
                || (event.pointerType === 'mouse' && event.button !== 0)) return;
            event.stopPropagation();
            cancelAccountDrag();
            const nameEl = event.currentTarget;
            const source = nameEl.closest('.account-item');
            const container = document.getElementById('accountList');
            if (!source || !container) return;
            const controller = new AbortController();
            const state = {
                accountId, nameEl, source, container, controller,
                pointerId: event.pointerId, x: event.clientX, y: event.clientY,
                startX: event.clientX, startY: event.clientY, moved: false, active: false,
                target: null, position: 'before', frame: 0, pressTimer: null
            };
            accountDragState = state;
            state.pressTimer = setTimeout(() => {
                if (accountDragState !== state || !nameEl.isConnected) return;
                state.active = true;
                nameEl.focus({ preventScroll: true });
                nameEl.setPointerCapture(state.pointerId);
                source.classList.add('account-sort-dragging');
                state.frame = requestAnimationFrame(scrollAccountDrag);
            }, 400);
            const options = { signal: controller.signal };
            document.addEventListener('pointermove', move => {
                if (accountDragState !== state || move.pointerId !== state.pointerId) return;
                state.x = move.clientX;
                state.y = move.clientY;
                const distance = Math.hypot(state.x - state.startX, state.y - state.startY);
                if (!state.active) {
                    if (distance >= 8) cancelAccountDrag();
                    return;
                }
                move.preventDefault();
                state.moved = state.moved || distance >= 5;
                updateAccountDropTarget();
            }, { ...options, passive: false });
            document.addEventListener('pointerup', up => {
                if (accountDragState !== state || up.pointerId !== state.pointerId) return;
                state.x = up.clientX;
                state.y = up.clientY;
                updateAccountDropTarget();
                const targetId = Number(state.target?.dataset.accountId);
                const position = state.position;
                cancelAccountDrag();
                if (targetId) persistAccountMove(accountId, targetId, position);
            }, options);
            document.addEventListener('pointercancel', cancelled => {
                if (cancelled.pointerId === accountDragState?.pointerId) cancelAccountDrag();
            }, options);
            document.addEventListener('keydown', key => {
                if (key.key === 'Escape') cancelAccountDrag();
            }, options);
            window.addEventListener('blur', cancelAccountDrag, options);
            nameEl.addEventListener('lostpointercapture', cancelAccountDrag, options);
        }

        function handleAccountSortKey(event, accountId) {
            if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                event.currentTarget.click();
                return;
            }
            if (!['ArrowUp', 'ArrowDown'].includes(event.key)) return;
            event.preventDefault();
            event.stopPropagation();
            if (currentSortBy !== 'manual' || accountSortSaving || accountDragState) return;
            moveAccountByOffset(accountId, event.key === 'ArrowUp' ? -1 : 1);
        }

        function moveAccountByOffset(accountId, offset) {
            if (currentSortBy !== 'manual' || accountSortSaving || accountDragState) return;
            const rows = Array.from(document.querySelectorAll('#accountList .account-item[data-account-id]'));
            const index = rows.findIndex(row => Number(row.dataset.accountId) === accountId);
            const target = index >= 0 ? rows[index + offset] : null;
            if (target) persistAccountMove(accountId, Number(target.dataset.accountId),
                offset < 0 ? 'before' : 'after', true);
        }

        async function persistAccountMove(accountId, targetId, position, keepInView = false) {
            if (accountSortSaving || currentSortBy !== 'manual') return;
            const container = document.getElementById('accountList');
            const scrollTop = container.scrollTop;
            const groupId = currentGroupId;
            accountSortSaving = true;
            container.setAttribute('aria-busy', 'true');
            let saved = false;
            const sourceRow = container.querySelector(`.account-item[data-account-id="${accountId}"]`);
            const targetRow = container.querySelector(`.account-item[data-account-id="${targetId}"]`);
            if (sourceRow && targetRow && sourceRow !== targetRow) {
                container.insertBefore(sourceRow, position === 'before' ? targetRow : targetRow.nextSibling);
                container.scrollTop = scrollTop;
            }
            container.querySelectorAll('[data-account-sort-name]').forEach(name => name.setAttribute('aria-disabled', 'true'));
            try {
                const response = await fetch('/api/accounts/reorder', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ account_id: accountId, target_id: targetId, position })
                });
                const data = await response.json();
                if (!response.ok || !data.success) {
                    handleApiError(data, '保存自定义排序失败');
                    return;
                }
                saved = true;
                const order = new Map((data.manual_order || []).map(item => [Number(item.id), item.manual_sort_order]));
                currentAccountListSource = currentAccountListSource.map(account => order.has(Number(account.id))
                    ? { ...account, manual_sort_order: order.get(Number(account.id)) } : account);
                invalidateAccountCaches();
                renderFilteredAccountList(currentAccountListSource);
                if (currentGroupId === groupId && currentSortBy === 'manual') {
                    container.scrollTop = scrollTop;
                }
                showToast('自定义排序已保存', 'success');
            } catch (error) {
                showToast('保存自定义排序失败，请刷新确认后重试', 'error');
            } finally {
                accountSortSaving = false;
                container.removeAttribute('aria-busy');
                if (!saved && currentGroupId === groupId && currentSortBy === 'manual') {
                    renderFilteredAccountList(currentAccountListSource);
                    container.scrollTop = scrollTop;
                }
                container.querySelectorAll('[data-account-sort-name]').forEach(name => name.setAttribute('aria-disabled', 'false'));
                if (currentGroupId === groupId && currentSortBy === 'manual') {
                    const name = container.querySelector(`.account-item[data-account-id="${accountId}"] [data-account-sort-name]`);
                    name?.focus({ preventScroll: true });
                    if (keepInView) name?.scrollIntoView({ block: 'nearest' });
                }
                maybeLoadMoreAccounts();
            }
        }

        // 排序账号列表
        function sortAccounts(sortBy) {
            sortBy = normalizeAccountSortBy(sortBy);
            // 如果点击同一个排序按钮，切换排序顺序
            if (accountSortSaving) return;
            cancelAccountDrag();
            if (currentSortBy === sortBy && sortBy === 'manual') {
                showAccountSortHelp();
                return;
            }
            if (currentSortBy === sortBy) {
                currentSortOrder = currentSortOrder === 'asc' ? 'desc' : 'asc';
            } else {
                currentSortBy = sortBy;
                currentSortOrder = ACCOUNT_SORT_DEFAULT_ORDERS[sortBy] || 'asc';
            }

            saveAccountSortPreference();
            syncAccountSortButtons();
            if (sortBy === 'manual') showAccountSortHelp();

            invalidateAccountCaches();
            if (isTempEmailGroup) {
                if (currentAccountListSource.length) {
                    renderTempEmailList(currentAccountListSource);
                }
                return;
            }

            refreshVisibleAccountList(true);
        }

        function renderFilteredAccountList(accounts, append = false) {
            currentAccountListSource = Array.isArray(accounts) ? accounts : [];
            const filteredAccounts = applyFiltersAndSort(currentAccountListSource);
            renderAccountList(filteredAccounts, append);

            const searchQuery = (document.getElementById('globalSearch')?.value || '').trim();
            if (searchQuery) {
                if (getAccountSearchScope() === 'group') {
                    const currentGroup = groups.find(group => group.id === currentGroupId);
                    updateCurrentGroupHeader(currentGroup || null);
                } else {
                    updateCurrentGroupHeader(null);
                }
            } else {
                if (hasAccountServerSideFilters() && getAccountSearchScope() === 'all') {
                    updateCurrentGroupHeader(null);
                } else {
                    const currentGroup = groups.find(group => group.id === currentGroupId);
                    if (currentGroup && Number(accountPaginationState.total) > 0) {
                        updateCurrentGroupHeader(currentGroup);
                    }
                }
            }
        }

        function refreshVisibleAccountList(forceRefresh = false) {
            if (currentGroupId && isTempEmailGroup) {
                return loadTempEmails(forceRefresh);
            }

            const searchQuery = (document.getElementById('globalSearch')?.value || '').trim();
            if (searchQuery) {
                return searchAccounts(searchQuery, forceRefresh);
            }
            if (currentGroupId) {
                return loadAccountsByGroup(currentGroupId, forceRefresh);
            }
            return Promise.resolve();
        }

        function invalidateAccountCaches() {
            Object.keys(accountsCache).forEach(key => {
                if (key !== 'temp') {
                    delete accountsCache[key];
                }
            });
        }

        function resetSelectedAccountView() {
            currentAccount = null;
            currentAccountSummary = null;
            if (typeof updateGraphSendMailAvailability === 'function') {
                updateGraphSendMailAvailability();
            }
            currentEmailId = null;
            currentEmailDetail = null;
            beginMailboxListContextChange();
            currentEmails = [];
            currentSkip = 0;
            hasMoreEmails = true;

            document.getElementById('currentAccount').classList.remove('show');
            document.getElementById('currentAccountEmail').textContent = '';
            document.getElementById('emailCount').textContent = '';
            document.getElementById('methodTag').style.display = 'none';
            document.getElementById('folderTabs').style.display = 'none';
            document.getElementById('emailDetailToolbar').style.display = 'none';
            document.getElementById('emailList').innerHTML = `
                <div class="empty-state">
                    <div class="empty-state-icon">📬</div>
                    <div class="empty-state-text">请从左侧选择一个邮箱账号</div>
                </div>
            `;
            document.getElementById('emailDetail').innerHTML = `
                <div class="empty-state">
                    <div class="empty-state-icon">📄</div>
                    <div class="empty-state-text">选择一封邮件查看详情</div>
                </div>
            `;
            showEmailList();
            updateMobileContext();
        }

        function resetSelectedAccountViewIfDeleted(deletedEmails) {
            const emailSet = new Set((deletedEmails || []).map(email => String(email || '').toLowerCase()));
            if (currentAccount && emailSet.has(String(currentAccount).toLowerCase())) {
                resetSelectedAccountView();
            }
        }

        function getAccountSearchTerms(query) {
            const normalizedQuery = String(query || '').trim().toLowerCase();
            if (!normalizedQuery) {
                return [];
            }

            const splitTerms = normalizedQuery.split(/\s+/).filter(Boolean);
            return Array.from(new Set(splitTerms));
        }

        function matchesAccountSearchTerms(fields, query) {
            const terms = getAccountSearchTerms(query);
            if (!terms.length) {
                return true;
            }

            const normalizedFields = fields.map(value => String(value || '').toLowerCase());
            return terms.some(term => normalizedFields.some(value => value.includes(term)));
        }

        // 应用筛选和排序
        function applyFiltersAndSort(accounts) {
            let result = [...accounts];

            const searchQuery = (document.getElementById('globalSearch')?.value || '').trim();

            if (searchQuery) {
                result = result.filter(acc => {
                    const aliasText = Array.isArray(acc.aliases) ? acc.aliases.join('\n') : '';
                    const tagText = Array.isArray(acc.tags) ? acc.tags.map(tag => String(tag.name || '')).join('\n') : '';
                    return matchesAccountSearchTerms([
                        acc.email,
                        aliasText,
                        acc.remark,
                        tagText
                    ], searchQuery);
                });
            }

            // 1. Tag 筛选
            if (hasActiveTagFilters()) {
                result = result.filter(acc => matchesSelectedTagFilters(acc.tags));
            }

            // 2. 排序
            return result.sort((a, b) => {
                if (currentSortBy === 'manual') {
                    const manualA = Number(a.manual_sort_order) || 0;
                    const manualB = Number(b.manual_sort_order) || 0;
                    if (!!manualA !== !!manualB) return manualA ? -1 : 1;
                    if (manualA !== manualB) return manualA - manualB;
                    const sortA = getAccountSortOrderValue(a);
                    const sortB = getAccountSortOrderValue(b);
                    if ((sortA !== null) !== (sortB !== null)) return sortA !== null ? -1 : 1;
                    if (sortA !== null && sortB !== null && sortA !== sortB) return sortA - sortB;
                    return compareAccountsByCreatedAt(a, b, 'desc')
                        || compareAccountsByEmail(a, b, 'asc') || Number(b.id) - Number(a.id);
                }
                if (currentSortBy === 'sort_order') {
                    const sortA = getAccountSortOrderValue(a);
                    const sortB = getAccountSortOrderValue(b);
                    const hasSortA = sortA !== null;
                    const hasSortB = sortB !== null;

                    if (hasSortA !== hasSortB) {
                        return hasSortA ? -1 : 1;
                    }

                    if (hasSortA && hasSortB && sortA !== sortB) {
                        return currentSortOrder === 'asc' ? sortA - sortB : sortB - sortA;
                    }

                    const createdCompare = compareAccountsByCreatedAt(a, b, 'desc');
                    if (createdCompare !== 0) {
                        return createdCompare;
                    }
                    return compareAccountsByEmail(a, b, 'asc');
                }

                if (currentSortBy === 'created_at') {
                    const createdCompare = compareAccountsByCreatedAt(a, b, currentSortOrder);
                    if (createdCompare !== 0) {
                        return createdCompare;
                    }
                    return compareAccountsByEmail(a, b, 'asc');
                }

                const emailCompare = compareAccountsByEmail(a, b, currentSortOrder);
                if (emailCompare !== 0) {
                    return emailCompare;
                }
                return compareAccountsByCreatedAt(a, b, 'desc');
            });
        }

        function applyAccountTagFilterChange() {
            saveAccountTagFilterPreference();
            saveAccountTagExcludeFilterPreference();
            if (typeof syncAccountTagFilterOptions === 'function') {
                syncAccountTagFilterOptions();
            } else {
                updateTagFilterSummary();
            }
            invalidateAccountCaches();
            if (isTempEmailGroup) {
                if (currentAccountListSource.length) {
                    renderTempEmailList(currentAccountListSource);
                }
                return;
            }
            if (currentGroupId) {
                refreshVisibleAccountList(true);
                return;
            }

            if (currentAccountListSource.length) {
                renderFilteredAccountList(currentAccountListSource);
            }
        }

        function handleTagFilterChange() {
            applyAccountTagFilterChange();
        }

        function setAccountTagFilterSelection(value, state, event) {
            event?.stopPropagation();
            const tagId = normalizeTagFilterSelectionValue(value);
            if (tagId === null) {
                return;
            }

            if (state === 'include') {
                if (selectedTagFilters.has(tagId)) {
                    selectedTagFilters.delete(tagId);
                } else {
                    selectedTagFilters.add(tagId);
                    excludedTagFilters.delete(tagId);
                }
            } else if (state === 'exclude') {
                if (excludedTagFilters.has(tagId)) {
                    excludedTagFilters.delete(tagId);
                } else {
                    excludedTagFilters.add(tagId);
                    selectedTagFilters.delete(tagId);
                }
            }

            applyAccountTagFilterChange();
        }

        // 防抖函数
        function debounce(func, wait) {
            let timeout;
            return function (...args) {
                clearTimeout(timeout);
                timeout = setTimeout(() => func.apply(this, args), wait);
            };
        }

        // 全局搜索函数
        async function searchAccounts(query, forceRefresh = false, append = false) {
            const requestId = ++accountListRequestSeq;
            const container = document.getElementById('accountList');
            if (!append) {
                resetAccountListSource(!!isTempEmailGroup);
                saveAccountSearchQueryPreference(query);
            }

            if (!query.trim()) {
                const currentGroup = groups.find(group => group.id === currentGroupId);
                updateCurrentGroupHeader(currentGroup);
                if (isTempEmailGroup) {
                    loadTempEmails();
                } else {
                    loadAccountsByGroup(currentGroupId, forceRefresh);
                }
                return;
            }

            if (getAccountSearchTerms(query).length > ACCOUNT_SEARCH_MAX_TERMS) {
                const message = '搜索关键词最多支持 200 个';
                if (append) {
                    showToast(message, 'warning');
                } else {
                    container.innerHTML = `<div class="empty-state"><div class="empty-state-text">${escapeHtml(message)}</div></div>`;
                }
                return;
            }

            if (isTempEmailGroup) {
                if (accountsCache['temp']) {
                    renderTempEmailList(accountsCache['temp']);
                } else {
                    await loadTempEmails();
                }
                return;
            }

            const offset = append ? currentAccountListSource.length : 0;
            if (append) {
                setAccountPaginationLoading(true);
            } else {
                container.innerHTML = '<div class="loading loading-small"><div class="loading-spinner"></div></div>';
            }

            const params = appendAccountListParams(new URLSearchParams({
                q: query,
                offset: String(offset)
            }));
            if (getAccountSearchScope() === 'group' && currentGroupId) {
                params.set('group_id', String(currentGroupId));
            }

            try {
                const response = await fetch(`/api/accounts/search?${params.toString()}`);
                const data = await response.json();
                if (requestId !== accountListRequestSeq) {
                    return;
                }

                if (data.success) {
                    const nextAccounts = append
                        ? currentAccountListSource.concat(data.accounts || [])
                        : (data.accounts || []);
                    updateAccountPaginationState('search', `${getAccountSearchScopeKey()}:${query.trim()}`, data, nextAccounts.length);
                    renderFilteredAccountList(nextAccounts, append);
                } else if (append) {
                    showAccountAppendError();
                } else {
                    const message = data.error || '搜索失败';
                    container.innerHTML = `<div class="empty-state"><div class="empty-state-text">${escapeHtml(message)}</div></div>`;
                }
            } catch (error) {
                if (requestId !== accountListRequestSeq) return;
                console.error('搜索失败:', error);
                if (append) {
                    showAccountAppendError();
                } else {
                    container.innerHTML = '<div class="empty-state"><div class="empty-state-text">搜索失败，请重试</div></div>';
                }
            } finally {
                if (requestId === accountListRequestSeq) {
                    setAccountPaginationLoading(false);
                }
            }
        }

        // 更新分组下拉选择框
        function updateGroupSelects() {
            const selects = ['importGroupSelect', 'editGroupSelect', 'tokenSaveGroupSelect', 'addUploadAccountGroupSelect'];
            selects.forEach(selectId => {
                const select = document.getElementById(selectId);
                if (select) {
                    const currentValue = select.value;
                    const includeTemp = !(selectId === 'editGroupSelect'
                        || selectId === 'tokenSaveGroupSelect'
                        || selectId === 'addUploadAccountGroupSelect');
                    const filteredGroups = includeTemp ? groups : groups.filter(g => !isSystemGroup(g));

                    select.innerHTML = renderGroupOptions({ includeTemp });
                    // 恢复之前的选择
                    if (currentValue && filteredGroups.find(g => g.id === parseInt(currentValue))) {
                        select.value = currentValue;
                    } else if (selectId === 'tokenSaveGroupSelect' || selectId === 'addUploadAccountGroupSelect') {
                        const preferredGroupId = (!isTempEmailGroup && currentGroupId && filteredGroups.find(g => g.id === currentGroupId))
                            ? currentGroupId
                            : (filteredGroups[0]?.id || '');
                        if (preferredGroupId) {
                            select.value = preferredGroupId;
                        }
                    } else if (currentGroupId && filteredGroups.find(g => g.id === currentGroupId)) {
                        select.value = currentGroupId;
                    }
                }
            });

            // 绑定导入分组切换事件，动态更新提示
            const importSelect = document.getElementById('importGroupSelect');
            if (importSelect) {
                importSelect.onchange = function () {
                    updateImportHint();
                };
            }
        }

        function getAvailableParentGroups(editingId = null) {
            const editingGroupIdValue = editingId === null ? null : Number(editingId);
            const excludedIds = editingGroupIdValue
                ? new Set([editingGroupIdValue, ...getGroupDescendantIds(editingGroupIdValue)])
                : new Set();
            return flattenGroupTree(groupTree).filter(group =>
                !isSystemGroup(group)
                && normalizeGroupLevel(group) < 3
                && !excludedIds.has(Number(group.id))
            );
        }

        function updateParentGroupSelect(selectedParentId = null, editingId = null) {
            const select = document.getElementById('groupParentSelect');
            if (!select) {
                return;
            }

            const normalizedSelectedParentId = normalizeGroupParentId(selectedParentId);
            const options = ['<option value="">无（一级分组）</option>'];
            getAvailableParentGroups(editingId).forEach(group => {
                options.push(`<option value="${group.id}">${escapeHtml(getGroupOptionLabel(group))}</option>`);
            });
            select.innerHTML = options.join('');
            select.value = normalizedSelectedParentId && getAvailableParentGroups(editingId).some(group => Number(group.id) === normalizedSelectedParentId)
                ? String(normalizedSelectedParentId)
                : '';
        }

        function handleGroupParentChange() {
            const parentId = normalizeGroupParentId(document.getElementById('groupParentSelect')?.value);
            updateGroupSortPositionOptions(editingGroupId, null, parentId);
        }

        // 显示添加分组模态框
        const MAIL_PROVIDER_LABELS = {
            icloud: 'iCloud',
            outlook: 'Outlook',
            gmail: 'Gmail',
            qq: 'QQ',
            '163': '163',
            '126': '126',
            yahoo: 'Yahoo',
            aliyun: 'Aliyun',
            '2925': '2925邮箱',
            custom: 'Custom IMAP'
        };

        function getProviderLabel(provider) {
            return MAIL_PROVIDER_LABELS[provider] || (provider || 'Outlook');
        }

        function isTempImportGroup() {
            const importSelect = document.getElementById('importGroupSelect');
            const selectedGroup = groups.find(g => g.id === parseInt(importSelect?.value || '0'));
            return !!(selectedGroup && selectedGroup.name === '临时邮箱');
        }

        function normalizeForwardChannels(rawChannels) {
            const aliases = {
                email: 'smtp',
                smtp: 'smtp',
                tg: 'telegram',
                telegram: 'telegram',
                wecom: 'wecom',
                wechatwork: 'wecom',
                qywx: 'wecom',
                feishu: 'feishu'
            };
            const values = Array.isArray(rawChannels)
                ? rawChannels
                : String(rawChannels || '').split(',');

            return [...new Set(
                values
                    .map(channel => aliases[String(channel || '').trim().toLowerCase()])
                    .filter(Boolean)
            )];
        }

        const FORWARD_CHANNEL_CHECKBOX_IDS = {
            smtp: 'forwardChannelSmtp',
            telegram: 'forwardChannelTelegram',
            wecom: 'forwardChannelWecom',
            feishu: 'forwardChannelFeishu',
        };

        function getSelectedForwardChannels() {
            return Object.keys(FORWARD_CHANNEL_CHECKBOX_IDS).filter(channel =>
                document.getElementById(FORWARD_CHANNEL_CHECKBOX_IDS[channel])?.checked
            );
        }

        function setSelectedForwardChannels(rawChannels) {
            const channels = normalizeForwardChannels(rawChannels);
            Object.entries(FORWARD_CHANNEL_CHECKBOX_IDS).forEach(([channel, id]) => {
                const checkbox = document.getElementById(id);
                if (checkbox) checkbox.checked = channels.includes(channel);
            });
            syncForwardChannelUI();
        }

        function syncForwardChannelUI() {
            const selectedChannels = new Set(getSelectedForwardChannels());

            document.querySelectorAll('#forwardChannelPicker .forward-channel-option').forEach(option => {
                const input = option.querySelector('input');
                option.classList.toggle('is-selected', !!input?.checked);
            });

            document.querySelectorAll('#forwardChannelPanels .forward-channel-panel').forEach(panel => {
                const channel = panel.dataset.channel;
                panel.hidden = !selectedChannels.has(channel);
            });

            const emptyState = document.getElementById('forwardChannelEmptyState');
            if (emptyState) {
                emptyState.hidden = selectedChannels.size > 0;
            }
        }

        const SMTP_FORWARD_PROVIDER_OPTIONS = ['outlook', 'qq', '163', '126', 'yahoo', 'aliyun', 'custom'];

        function normalizeSmtpForwardProvider(value) {
            const provider = String(value || '').trim().toLowerCase();
            return SMTP_FORWARD_PROVIDER_OPTIONS.includes(provider) ? provider : 'custom';
        }

        const SMTP_PROVIDER_PRESETS = {
            outlook: { host: 'smtp-mail.outlook.com', port: '587', useTls: true, useSsl: false, hint: 'Outlook 推荐使用 SMTP + STARTTLS（587）。' },
            qq: { host: 'smtp.qq.com', port: '465', useTls: false, useSsl: true, hint: 'QQ 邮箱通常使用 SMTP 授权码，默认 SSL 465。' },
            '163': { host: 'smtp.163.com', port: '465', useTls: false, useSsl: true, hint: '163 邮箱通常使用 SMTP 授权码，默认 SSL 465。' },
            '126': { host: 'smtp.126.com', port: '465', useTls: false, useSsl: true, hint: '126 邮箱通常使用 SMTP 授权码，默认 SSL 465。' },
            yahoo: { host: 'smtp.mail.yahoo.com', port: '465', useTls: false, useSsl: true, hint: 'Yahoo 默认 SSL 465。' },
            aliyun: { host: 'smtp.aliyun.com', port: '465', useTls: false, useSsl: true, hint: '阿里邮箱默认 SSL 465。' },
            custom: { host: '', port: '465', useTls: false, useSsl: true, hint: '自定义模式下，请手动填写 SMTP 主机、端口和连接方式。' }
        };

        function ensureForwardingSettingsUI() {
            if (!document.getElementById('forwardingSettingsSection')) return;
            syncForwardChannelUI();
            syncSmtpProviderUI(false);
        }

        function syncSmtpProviderUI(applyPreset = false) {
            const providerSelect = document.getElementById('settingsSmtpProvider');
            const hostInput = document.getElementById('settingsSmtpHost');
            const portInput = document.getElementById('settingsSmtpPort');
            const useTlsInput = document.getElementById('settingsSmtpUseTls');
            const useSslInput = document.getElementById('settingsSmtpUseSsl');
            const providerHint = document.getElementById('settingsSmtpProviderHint');
            const fromHint = document.getElementById('settingsSmtpFromEmailHint');
            if (!providerSelect || !hostInput || !portInput || !useTlsInput || !useSslInput || !providerHint || !fromHint) return;

            const provider = normalizeSmtpForwardProvider(providerSelect.value || 'custom');
            providerSelect.value = provider;
            const preset = SMTP_PROVIDER_PRESETS[provider] || SMTP_PROVIDER_PRESETS.custom;

            if (applyPreset) {
                hostInput.value = preset.host;
                portInput.value = preset.port;
                useTlsInput.checked = !!preset.useTls;
                useSslInput.checked = !!preset.useSsl;
            }

            providerHint.textContent = preset.hint;
            fromHint.textContent = '可选。留空时默认使用 SMTP 用户名作为发件人邮箱。';
        }

        function updateEditAccountFields() {
            const provider = document.getElementById('editProviderSelect')?.value || 'outlook';
            const isOutlook = provider === 'outlook';
            const passwordGroup = document.getElementById('editPassword')?.closest('.form-group');
            const clientIdGroup = document.getElementById('editClientId')?.closest('.form-group');
            const refreshTokenGroup = document.getElementById('editRefreshToken')?.closest('.form-group');
            const authorizationTypeGroup = document.getElementById('editAuthorizationType')?.closest('.form-group');
            const authorizationTypeSelect = document.getElementById('editAuthorizationType');
            const graphScopeGroup = document.getElementById('editGraphScopeGroup');
            const imapFields = document.getElementById('editImapFields');
            const customImapFields = document.getElementById('editCustomImapFields');
            const reauthorizeGroup = document.getElementById('editReauthorizeGroup');

            if (passwordGroup) passwordGroup.style.display = isOutlook ? '' : 'none';
            if (clientIdGroup) clientIdGroup.style.display = isOutlook ? '' : 'none';
            if (refreshTokenGroup) refreshTokenGroup.style.display = isOutlook ? '' : 'none';
            if (authorizationTypeGroup) authorizationTypeGroup.style.display = isOutlook ? '' : 'none';
            if (authorizationTypeSelect) authorizationTypeSelect.disabled = !isOutlook;
            if (graphScopeGroup) graphScopeGroup.style.display = isOutlook ? '' : 'none';
            if (imapFields) imapFields.style.display = isOutlook ? 'none' : '';
            if (customImapFields) customImapFields.style.display = provider === 'custom' ? '' : 'none';
            if (reauthorizeGroup) reauthorizeGroup.style.display = isOutlook ? '' : 'none';
        }

        function updateImportHint() {
            const hintEl = document.getElementById('importFormatHint');
            const inputEl = document.getElementById('accountInput');
            const channelGroup = document.getElementById('importChannelGroup');
            const channelSelect = document.getElementById('importChannelSelect');
            const cloudflareChannelGroup = document.getElementById('importCloudflareChannelGroup');
            const cloudflareModeGroup = document.getElementById('importCloudflareModeGroup');
            const cloudflareModeSelect = document.getElementById('importCloudflareImportMode');
            const providerGroup = document.getElementById('importProviderGroup');
            const providerSelect = document.getElementById('importProviderSelect');
            const exampleEl = document.getElementById('importFormatExample');
            const importSource = document.querySelector('#addAccountModal .import-account-source');
            const customImapSettings = document.getElementById('customImapSettings');
            const customHost = document.getElementById('importImapHost');
            const customPort = document.getElementById('importImapPort');
            const accountDefaultFields = document.querySelectorAll('#addAccountModal .import-account-default-field');
            const graphScopeGroup = document.getElementById('importGraphScopeGroup');
            if (!hintEl || !inputEl) return;

            const isTempGroup = isTempImportGroup();
            if (channelGroup) channelGroup.style.display = isTempGroup ? '' : 'none';
            if (providerGroup) providerGroup.style.display = isTempGroup ? 'none' : '';
            if (!isTempGroup) {
                if (cloudflareChannelGroup) cloudflareChannelGroup.style.display = 'none';
                if (cloudflareModeGroup) cloudflareModeGroup.style.display = 'none';
                if (importSource) importSource.style.display = '';
            }
            accountDefaultFields.forEach(field => {
                const isTagField = !!field.querySelector('#importTagFilterDropdown');
                field.style.display = isTempGroup ? (isTagField ? '' : 'none') : '';
            });

            if (isTempGroup) {
                if (graphScopeGroup) graphScopeGroup.style.display = 'none';
                if (customImapSettings) customImapSettings.style.display = 'none';
                const channel = channelSelect ? channelSelect.value : 'gptmail';
                const isCloudflare = channel === 'cloudflare';
                const cloudflareMode = cloudflareModeSelect ? cloudflareModeSelect.value : 'auto';
                if (cloudflareChannelGroup) cloudflareChannelGroup.style.display = isCloudflare ? '' : 'none';
                if (cloudflareModeGroup) cloudflareModeGroup.style.display = isCloudflare ? '' : 'none';
                if (importSource) importSource.style.display = isCloudflare && cloudflareMode === 'auto' ? 'none' : '';
                if (isCloudflare && typeof loadCloudflareChannelsForImport === 'function') {
                    loadCloudflareChannelsForImport();
                }
                if (channel === 'duckmail') {
                    hintEl.textContent = '格式：邮箱----密码，每行一个。';
                    inputEl.placeholder = '邮箱----密码';
                    if (exampleEl) {
                        exampleEl.style.display = '';
                        exampleEl.textContent = '示例：\nuser@duck.com----mypassword\nuser2@duck.com----password2';
                    }
                    return;
                }
                if (channel === 'cloudflare') {
                    if (cloudflareMode === 'auto') {
                        hintEl.textContent = '自动从所选 Cloudflare 渠道拉取邮箱地址并导入，不拉取 JWT。';
                        inputEl.placeholder = '';
                        if (exampleEl) {
                            exampleEl.style.display = 'none';
                            exampleEl.textContent = '';
                        }
                        return;
                    }
                    hintEl.textContent = '格式：每行一个邮箱地址。手动导入不再支持 邮箱----JWT。';
                    inputEl.placeholder = 'user@example.com\nuser2@example.com';
                    if (exampleEl) {
                        exampleEl.style.display = '';
                        exampleEl.textContent = '示例：\nuser@example.com\nuser2@example.com';
                    }
                    return;
                }
                hintEl.textContent = '格式：每行一个邮箱地址。';
                inputEl.placeholder = '每行一个邮箱地址';
                if (exampleEl) {
                    exampleEl.style.display = '';
                    exampleEl.textContent = '示例：\nuser1@gptmail.com\nuser2@gptmail.com';
                }
                return;
            }

            const provider = providerSelect ? providerSelect.value : 'outlook';
            const isOutlook = provider === 'outlook';
            if (graphScopeGroup) graphScopeGroup.style.display = isOutlook ? '' : 'none';
            if (customImapSettings) customImapSettings.style.display = provider === 'custom' ? '' : 'none';
            if (exampleEl) exampleEl.style.display = '';

            if (isOutlook) {
                hintEl.textContent = 'Outlook 支持两种格式并自动识别：邮箱----密码----client_id----refresh_token 或 邮箱----密码----refresh_token----client_id。';
                inputEl.placeholder = '邮箱----密码----client_id----refresh_token';
                if (exampleEl) {
                    exampleEl.textContent = '示例：\nuser@outlook.com----password123----24d9a0ed-8787-4584-883c-2fd79308940a----0.AXEA...\nuser@outlook.com----password123----0.AXEA...----24d9a0ed-8787-4584-883c-2fd79308940a';
                }
                return;
            }

            if (provider === 'custom') {
                hintEl.textContent = '格式：邮箱----IMAP密码。也支持兼容格式：邮箱----IMAP密码----imap_host----imap_port。';
                inputEl.placeholder = '邮箱----IMAP密码';
                if (exampleEl) {
                    const host = customHost?.value?.trim() || 'imap.example.com';
                    const port = customPort?.value?.trim() || '993';
                    exampleEl.textContent = `示例：\nuser@example.com----app-password\nuser@example.com----app-password----${host}----${port}`;
                }
                return;
            }

            hintEl.textContent = `格式：邮箱----IMAP授权码/应用密码，每行一个。当前类型：${getProviderLabel(provider)}。`;
            inputEl.placeholder = '邮箱----IMAP授权码/应用密码';
            if (exampleEl) {
                exampleEl.textContent = '示例：\nuser@gmail.com----app-password\nuser2@qq.com----imap-auth-code';
            }
        }

        function showAddGroupModal() {
            closeAllModals();
            editingGroupId = null;
            document.getElementById('groupModalTitle').textContent = '添加分组';
            document.getElementById('groupName').value = '';
            document.getElementById('groupDescription').value = '';
            const currentGroup = getGroupById(currentGroupId);
            const defaultParentId = currentGroup && !isSystemGroup(currentGroup) && normalizeGroupLevel(currentGroup) < 3
                ? currentGroup.id
                : null;
            updateParentGroupSelect(defaultParentId, null);
            updateGroupSortPositionOptions(null, null, defaultParentId);
            selectedColor = '#1a1a1a';
            document.querySelectorAll('.color-option').forEach(o => {
                o.classList.toggle('selected', o.dataset.color === selectedColor);
            });
            document.getElementById('customColorInput').value = selectedColor;
            document.getElementById('customColorHex').value = selectedColor;
            document.getElementById('groupProxyUrl').value = '';
            document.getElementById('groupFallbackProxyUrl1').value = '';
            document.getElementById('groupFallbackProxyUrl2').value = '';
            setModalVisible('addGroupModal', true);
        }

        // 隐藏添加分组模态框
        function hideAddGroupModal() {
            hideModal('addGroupModal');
        }

        // 编辑分组
        async function editGroup(groupId) {
            try {
                const response = await fetch(`/api/groups/${groupId}`);
                const data = await response.json();

                if (data.success) {
                    editingGroupId = groupId;
                    document.getElementById('groupModalTitle').textContent = '编辑分组';
                    document.getElementById('groupName').value = data.group.name;
                    document.getElementById('groupDescription').value = data.group.description || '';
                    updateParentGroupSelect(data.group.parent_id, groupId);
                    updateGroupSortPositionOptions(groupId, data.group.sort_position, data.group.parent_id);
                    selectedColor = data.group.color || '#1a1a1a';

                    // 检查是否是预设颜色
                    let isPresetColor = false;
                    document.querySelectorAll('.color-option').forEach(o => {
                        if (o.dataset.color === selectedColor) {
                            o.classList.add('selected');
                            isPresetColor = true;
                        } else {
                            o.classList.remove('selected');
                        }
                    });

                    // 更新自定义颜色输入框
                    document.getElementById('customColorInput').value = selectedColor;
                    document.getElementById('customColorHex').value = selectedColor;

                    // 填充代理设置
                    document.getElementById('groupProxyUrl').value = data.group.proxy_url || '';
                    document.getElementById('groupFallbackProxyUrl1').value = data.group.fallback_proxy_url_1 || '';
                    document.getElementById('groupFallbackProxyUrl2').value = data.group.fallback_proxy_url_2 || '';

                    showModal('addGroupModal');
                }
            } catch (error) {
                showToast('加载分组信息失败', 'error');
            }
        }

        // 保存分组
        async function saveGroup() {
            const name = document.getElementById('groupName').value.trim();
            const description = document.getElementById('groupDescription').value.trim();
            const sortPositionRaw = document.getElementById('groupSortPosition').value;
            const sortPosition = sortPositionRaw ? parseInt(sortPositionRaw, 10) : null;
            const parentId = normalizeGroupParentId(document.getElementById('groupParentSelect')?.value);

            if (!name) {
                showToast('请输入分组名称', 'error');
                return;
            }

            try {
                const url = editingGroupId ? `/api/groups/${editingGroupId}` : '/api/groups';
                const method = editingGroupId ? 'PUT' : 'POST';

                const response = await fetch(url, {
                    method: method,
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        name,
                        description,
                        color: selectedColor,
                        proxy_url: document.getElementById('groupProxyUrl').value.trim(),
                        fallback_proxy_url_1: document.getElementById('groupFallbackProxyUrl1').value.trim(),
                        fallback_proxy_url_2: document.getElementById('groupFallbackProxyUrl2').value.trim(),
                        sort_position: sortPosition,
                        parent_id: parentId
                    })
                });

                const data = await response.json();

                if (data.success) {
                    showToast(data.message, 'success');
                    hideAddGroupModal();
                    loadGroups();
                } else {
                    handleApiError(data, '保存分组失败');
                }
            } catch (error) {
                showToast('保存失败', 'error');
            }
        }

        // 删除分组
        async function deleteGroup(groupId) {
            const childCount = getGroupDescendantIds(groupId).length;
            const message = childCount > 0
                ? `该分组下有 ${childCount} 个子分组，删除后子分组将一并删除，所有邮箱将移至默认分组`
                : '确定要删除该分组吗？分组下的邮箱将移至默认分组。';
            if (!(await showConfirmModal(message, { title: '删除分组', confirmText: '确认删除' }))) {
                return;
            }

            try {
                const response = await fetch(`/api/groups/${groupId}`, { method: 'DELETE' });
                const data = await response.json();

                if (data.success) {
                    showToast(data.message, 'success');
                    // 清除缓存
                    delete accountsCache[groupId];
                    // 如果删除的是当前选中的分组，切换到默认分组
                    if (currentGroupId === groupId) {
                        currentGroupId = 1;
                        localStorage.setItem('outlook_last_group_id', 1);
                    }
                    loadGroups();
                } else {
                    handleApiError(data, '删除分组失败');
                }
            } catch (error) {
                showToast('删除失败', 'error');
            }
        }
