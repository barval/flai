// app/static/js/chat-sessions.js
// Session management functions

let sessionsReloadPending = false;
let sessionGroups = [];
let sessionSearchQuery = '';
let sessionGroupFilter = '';
let sessionSearchTimer = null;
let sessionSearchResults = null;
const NEW_GROUP_VALUE = '__new_group__';

// A scheduler chat is created on the server the first time it delivers something, so the
// sidebar has no row for it: the reminder arrived, the popup closed, and the chat stayed
// invisible until a manual refresh. Reload the list once per burst, not once per message.
function reloadSessionsForIncomingMessage() {
    if (sessionsReloadPending || typeof loadSessionsFromServer !== 'function') return;
    sessionsReloadPending = true;
    Promise.resolve(loadSessionsFromServer()).finally(() => {
        sessionsReloadPending = false;
    });
}

// A scheduler chat is a delivery channel, not a conversation: the model is not asked
// anything there, so the scope picker, the deep-analysis toggle and the whole composer
// (input, microphone, attachment, Send) have nothing to act on.
function applyServiceChatMode(kind) {
    document.body.classList.toggle('service-chat', Boolean(kind));
}

function updateChatModeForSession(sessionId) {
    const info = (typeof sessionsData !== 'undefined' && sessionId) ? sessionsData[sessionId] : null;
    if (info) {
        applyServiceChatMode(info.scheduler_kind);
        return;
    }
    // Before the list arrives the server's own value is the only truth: without this
    // the class would be dropped for a moment and the composer would flash.
    const initial = (window.initialSessionId && sessionId === window.initialSessionId)
        ? window.CURRENT_SESSION_KIND : null;
    applyServiceChatMode(initial);
}

// A title that already carries its own mark — the scheduler's 🔔/⚙️ — keeps it.
// Prefixing 📝 there reads as two icons for one thing (an envelope next to the
// scheduler's bell).
function sessionTitleMark(title) {
    const text = String(title || '');
    return /^\p{Extended_Pictographic}/u.test(text) ? '' : '📝 ';
}

// The leading mark and the rest of the title, apart: the mark is an element of its own so
// a delivery chat can pulse its own bell instead of showing an envelope.
function splitTitleMark(title) {
    const text = String(title || '');
    const match = text.match(/^(\p{Extended_Pictographic}\uFE0F?)\s*/u);
    if (match) {
        // One space after the mark, always: a title saved with two (a migration that kept the
        // original separator) would render as a gap wider than the ones beside it.
        return { mark: match[1], rest: text.slice(match[0].length).trimStart() };
    }
    return { mark: '📝', rest: text };
}

function setNewMessageIndicator(sessionId, show) {
    if (show) {
        newMessageIndicators[sessionId] = true;
    } else {
        delete newMessageIndicators[sessionId];
    }
    updateSessionsListFromData();
}

function loadSessionsFromServer() {
    return fetch('/api/sessions')
        .then(res => {
            if (!res.ok) {
                throw new Error(`HTTP error ${res.status}`);
            }
            return res.json();
        })
        .then(sessions => {
            let titleChanged = false;
            let countChanged = false;
            let currentSessionMessageCountChanged = false;

            // Clear sessionsData for sessions that no longer exist
            const currentSessionIds = new Set(sessions.map(s => s.id));
            Object.keys(sessionsData).forEach(id => {
                if (!currentSessionIds.has(id)) {
                    delete sessionsData[id];
                    delete newMessageIndicators[id];
                    titleChanged = true;
                }
            });

            sessions.forEach(s => {
                if (!sessionsData[s.id]) {
                    sessionsData[s.id] = {
                        title: s.title,
                        scheduler_kind: s.scheduler_kind,
                        group_id: s.group_id || null,
                        pinned: Boolean(s.pinned),
                        updated_at: s.updated_at,
                        message_count: s.message_count,
                        total_prompt_tokens: s.total_prompt_tokens,
                        total_completion_tokens: s.total_completion_tokens
                    };
                    titleChanged = true;
                } else {
                    if (sessionsData[s.id].title !== s.title) {
                        sessionsData[s.id].title = s.title;
                        sessionsData[s.id].scheduler_kind = s.scheduler_kind;
                        sessionsData[s.id].updated_at = s.updated_at;
                        sessionsData[s.id].message_count = s.message_count;
                        sessionsData[s.id].total_prompt_tokens = s.total_prompt_tokens;
                        sessionsData[s.id].total_completion_tokens = s.total_completion_tokens;
                        titleChanged = true;
                    }
                    if (sessionsData[s.id].group_id !== (s.group_id || null)
                        || Boolean(sessionsData[s.id].pinned) !== Boolean(s.pinned)) {
                        sessionsData[s.id].group_id = s.group_id || null;
                        sessionsData[s.id].pinned = Boolean(s.pinned);
                        titleChanged = true;
                    }
                    // Only update message_count if it actually differs — don't use
                    // updated_at as a trigger since it changes constantly during processing
                    if (sessionsData[s.id].message_count !== s.message_count) {
                        sessionsData[s.id].message_count = s.message_count;
                        sessionsData[s.id].updated_at = s.updated_at;
                        sessionsData[s.id].total_prompt_tokens = s.total_prompt_tokens;
                        sessionsData[s.id].total_completion_tokens = s.total_completion_tokens;
                        countChanged = true;
                        if (s.id === currentSessionId) {
                            currentSessionMessageCountChanged = true;
                        }
                    }
                }
                // Update unread indicators from server data
                // NEVER show for current active session
                if (s.id === currentSessionId) {
                    delete newMessageIndicators[s.id];
                } else if (s.has_unread) {
                    newMessageIndicators[s.id] = true;
                } else {
                    delete newMessageIndicators[s.id];
                }
            });

            // If current session was deleted on server, switch to first available
            if (currentSessionId && !sessionsData[currentSessionId] && sessions.length > 0) {
                dlog('loadSessionsFromServer: current session deleted, switching to', sessions[0].id);
                currentSessionId = sessions[0].id;
                delete newMessageIndicators[currentSessionId];
                if (typeof loadMessages === 'function') {
                    loadMessages(currentSessionId);
                }
            }

            // Only rebuild sessions list HTML if something VISIBLE changed
            // (title or count — not just updated_at which changes constantly during processing)
            if (titleChanged || countChanged) {
                if (sessionSearchQuery || sessionGroupFilter) {
                    runSessionSearch();
                } else {
                    const sessionsList = sessionsForRender();
                    updateSessionsList(sessionsList);
                    // Update dedup cache so updateUIFromQueueStatus doesn't rebuild again
                    window._lastSessionsJson = JSON.stringify(sessionsList);
                }
            }

            // Don't call loadMessages here — syncMessagesForCurrentSession already
            // appends new messages incrementally. loadMessages does innerHTML=''
            // which causes full chat redraw and flickering on mobile/slow connections.

            // The active chat's kind is authoritative now, whatever the first paint said.
            if (typeof updateChatModeForSession === 'function') updateChatModeForSession(currentSessionId);

            return sessions;
        })
        .catch(err => {
            console.error('Error loading sessions:', err);
            return [];
        });
}

// One shape for every renderer. Three places rebuild this list — the polling refresh, the
// full reload and the queue-status refresh — and the actions chat showed an envelope instead
// of its own gear because the queue-status copy had been built before scheduler_kind existed
// and nobody added it there. A field is added here once, or it is lost somewhere.
function sessionsForRender() {
    return Object.keys(sessionsData).map(id => ({
        id: id,
        title: sessionsData[id].title,
        scheduler_kind: sessionsData[id].scheduler_kind,
        group_id: sessionsData[id].group_id || null,
        pinned: Boolean(sessionsData[id].pinned),
        updated_at: sessionsData[id].updated_at,
        message_count: sessionsData[id].message_count,
        total_prompt_tokens: sessionsData[id].total_prompt_tokens,
        total_completion_tokens: sessionsData[id].total_completion_tokens,
        has_unread: (sessionsData[id].has_unread || newMessageIndicators[id]) ? true : false,
        queue_info: sessionQueueInfo[id] || null,
        ttsPlaying: currentPlayingSessionId === id
    }));
}

function updateSessionsListFromData() {
    if (sessionsUpdateTimeout) {
        clearTimeout(sessionsUpdateTimeout);
    }
    if (sessionSearchQuery || sessionGroupFilter) {
        sessionsUpdateTimeout = null;
        return;
    }
    // Restore pending requests from sessionStorage before rebuilding UI
    restorePendingRequests();
    // FIX: Increased timeout to prevent excessive updates
    sessionsUpdateTimeout = setTimeout(() => {
        const sessions = sessionsForRender();
        
        // Only update if queue info or session data changed
        const sessionsJson = JSON.stringify(sessions);
        if (window._lastSessionsJson === sessionsJson) {
            sessionsUpdateTimeout = null;
            return;
        }
        window._lastSessionsJson = sessionsJson;
        
        updateSessionsList(sessions);
        sessionsUpdateTimeout = null;
    }, 300);
}

function sessionGroupOptions(selectedId) {
    let html = '<option value="">' + escapeHtml(t('No group')) + '</option>';
    sessionGroups.forEach(group => {
        const selected = group.id === selectedId ? ' selected' : '';
        html += '<option value="' + escapeHtml(group.id) + '"' + selected + '>' + escapeHtml(group.name) + '</option>';
    });
    html += '<option value="' + NEW_GROUP_VALUE + '">➕ ' + escapeHtml(t('group_new')) + '</option>';
    return html;
}

function createSessionGroupFromPrompt() {
    const name = prompt(t('group_name_label'));
    if (!name || !name.trim()) return Promise.resolve(null);
    return fetchWithCSRF('/api/session-groups', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name.trim() })
    }).then(res => res.json().then(data => {
        if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
        return loadSessionGroups().then(() => data);
    }));
}

function moveSessionToGroup(sessionId, groupId) {
    return fetchWithCSRF('/api/sessions/' + sessionId + '/group', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ group_id: groupId })
    }).then(res => {
        if (!res.ok) throw new Error('HTTP ' + res.status);
        if (sessionsData[sessionId]) sessionsData[sessionId].group_id = groupId;
        if (sessionSearchQuery || sessionGroupFilter) runSessionSearch();
        else updateSessionsList(sessionsForRender());
    });
}

function updateSessionGroupDeleteButton() {
    const button = document.getElementById('delete-session-group-button');
    if (!button) return;
    button.classList.toggle(
        'hidden',
        !sessionGroupFilter || sessionGroupFilter === '__ungrouped__' || sessionGroupFilter === NEW_GROUP_VALUE
    );
}

function escapeRegExp(text) {
    return String(text || '').replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function highlightSessionQuery(text, query) {
    const source = String(text || '');
    const needle = String(query || '').trim();
    if (!needle) return escapeHtml(source);
    const regex = new RegExp(escapeRegExp(needle), 'gi');
    let result = '';
    let last = 0;
    let match;
    while ((match = regex.exec(source)) !== null) {
        if (match.index > last) result += escapeHtml(source.slice(last, match.index));
        result += '<mark class="search-hit">' + escapeHtml(match[0]) + '</mark>';
        last = match.index + match[0].length;
        if (match[0].length === 0) break;
    }
    return result + escapeHtml(source.slice(last));
}

// Session-search highlighting in the chat window (variant A+B).
let pendingSearchHighlight = null; // {query, messageId}
let searchHitElements = [];
let searchHitIndex = 0;

function updateSearchBar() {
    const bar = document.getElementById('chat-search-bar');
    const count = document.getElementById('chat-search-count');
    if (!bar || !count) return;
    if (!searchHitElements.length) {
        bar.classList.add('hidden');
        count.textContent = '';
        return;
    }
    bar.classList.remove('hidden');
    count.textContent = formatString(t('session_search_found'), {
        n: (searchHitIndex + 1) + ' / ' + searchHitElements.length
    });
}

function selectSearchHit(index, scroll) {
    if (!searchHitElements.length) return;
    searchHitIndex = (index + searchHitElements.length) % searchHitElements.length;
    searchHitElements.forEach(el => el.classList.remove('search-hit-current'));
    const current = searchHitElements[searchHitIndex];
    current.classList.add('search-hit-current');
    if (scroll) current.scrollIntoView({ block: 'center', behavior: 'smooth' });
    updateSearchBar();
}

function clearChatSearchHighlights() {
    document.querySelectorAll('#chat-messages mark.search-hit').forEach(mark => {
        const parent = mark.parentNode;
        if (!parent) return;
        parent.replaceChild(document.createTextNode(mark.textContent || ''), mark);
        parent.normalize();
    });
    searchHitElements = [];
    searchHitIndex = 0;
    updateSearchBar();
}

function highlightChatQuery(query, targetMessageId) {
    clearChatSearchHighlights();
    const needle = String(query || '').trim();
    if (!needle) return;
    const container = document.getElementById('chat-messages');
    if (!container) return;
    const regex = new RegExp(escapeRegExp(needle), 'gi');
    const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, {
        acceptNode(node) {
            if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
            const parent = node.parentElement;
            if (!parent || !parent.closest('.message-content')) return NodeFilter.FILTER_REJECT;
            if (parent.closest('script, style, textarea, mark.search-hit')) return NodeFilter.FILTER_REJECT;
            return NodeFilter.FILTER_ACCEPT;
        }
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    nodes.forEach(node => {
        const text = node.nodeValue || '';
        regex.lastIndex = 0;
        if (!regex.test(text)) return;
        regex.lastIndex = 0;
        const fragment = document.createDocumentFragment();
        let last = 0;
        let match;
        while ((match = regex.exec(text)) !== null) {
            if (match.index > last) fragment.appendChild(document.createTextNode(text.slice(last, match.index)));
            const mark = document.createElement('mark');
            mark.className = 'search-hit';
            mark.textContent = match[0];
            fragment.appendChild(mark);
            last = match.index + match[0].length;
            if (match[0].length === 0) break;
        }
        if (last < text.length) fragment.appendChild(document.createTextNode(text.slice(last)));
        if (node.parentNode) node.parentNode.replaceChild(fragment, node);
    });
    searchHitElements = Array.from(container.querySelectorAll('mark.search-hit'));
    if (!searchHitElements.length) {
        updateSearchBar();
        return;
    }
    let targetIndex = 0;
    if (targetMessageId) {
        const escaped = (window.CSS && CSS.escape) ? CSS.escape(String(targetMessageId)) : String(targetMessageId).replace(/["\\]/g, '\\$&');
        const message = container.querySelector('[data-message-id="' + escaped + '"]');
        if (message) {
            const inside = Array.from(message.querySelectorAll('mark.search-hit'));
            if (inside.length) {
                targetIndex = searchHitElements.indexOf(inside[0]);
                inside.forEach(el => el.classList.add('search-hit-target'));
            } else {
                message.scrollIntoView({ block: 'center', behavior: 'smooth' });
            }
        }
    }
    selectSearchHit(targetIndex < 0 ? 0 : targetIndex, true);
}

window.applyPendingSearchHighlight = function() {
    if (!pendingSearchHighlight) return;
    const target = pendingSearchHighlight;
    pendingSearchHighlight = null;
    highlightChatQuery(target.query, target.messageId);
};

function runSessionSearch() {
    if (!sessionSearchQuery && !sessionGroupFilter) {
        sessionSearchResults = null;
        clearChatSearchHighlights();
        updateSessionsList(sessionsForRender());
        return Promise.resolve([]);
    }
    if (!sessionSearchQuery) clearChatSearchHighlights();
    const params = new URLSearchParams();
    if (sessionSearchQuery) params.set('q', sessionSearchQuery);
    if (sessionGroupFilter) params.set('group_id', sessionGroupFilter);
    return fetch('/api/sessions?' + params.toString())
        .then(res => res.json())
        .then(list => {
            const rows = Array.isArray(list) ? list.map(s => ({
                id: s.id,
                title: s.title,
                scheduler_kind: s.scheduler_kind,
                group_id: s.group_id || null,
                pinned: Boolean(s.pinned),
                updated_at: s.updated_at,
                message_count: s.message_count,
                total_prompt_tokens: s.total_prompt_tokens,
                total_completion_tokens: s.total_completion_tokens,
                matches: Array.isArray(s.matches) ? s.matches : [],
                match_count: s.match_count || 0,
                has_unread: (s.has_unread || newMessageIndicators[s.id]) ? true : false,
                queue_info: sessionQueueInfo[s.id] || null,
                ttsPlaying: currentPlayingSessionId === s.id
            })) : [];
            sessionSearchResults = rows;
            updateSessionsList(rows);
            return rows;
        })
        .catch(() => []);
}

function loadSessionGroups() {
    return fetch('/api/session-groups')
        .then(res => res.json())
        .then(groups => {
            sessionGroups = Array.isArray(groups) ? groups : [];
            const filter = document.getElementById('session-group-filter');
            if (filter) {
                const previous = filter.value || sessionGroupFilter;
                let html = '<option value="">' + escapeHtml(t('all_groups')) + '</option>';
                html += '<option value="__ungrouped__">' + escapeHtml(t('No group')) + '</option>';
                sessionGroups.forEach(group => {
                    html += '<option value="' + escapeHtml(group.id) + '">' + escapeHtml(group.name) + '</option>';
                });
                html += '<option value="' + NEW_GROUP_VALUE + '">➕ ' + escapeHtml(t('group_new')) + '</option>';
                filter.innerHTML = html;
                filter.value = previous;
                if (filter.value !== previous) {
                    filter.value = '';
                    sessionGroupFilter = '';
                }
            }
            updateSessionGroupDeleteButton();
        })
        .catch(() => {});
}

function updateSessionsList(sessions) {
    const sessionsList = document.getElementById('sessions-list');
    if (!sessionsList) return;
    
    const currentActiveId = currentSessionId;
    sessions.sort((a, b) => {
        const pinDiff = Number(Boolean(b.pinned)) - Number(Boolean(a.pinned));
        if (pinDiff !== 0) return pinDiff;
        return new Date(b.updated_at) - new Date(a.updated_at);
    });
    
    let html = '';
    sessions.forEach(s => {
        const isActive = s.id === currentActiveId ? 'active' : '';
        let unreadMark = false;
        const dateStr = s.updated_at ? formatFullDateTime(s.updated_at) : '';
        
        // Build status icons with proper priority
        let statusIcons = '';
        const transcribing = localTranscribingSessions[s.id];
        // Use queue_info from session data (synced from server) OR global sessionQueueInfo
        const info = s.queue_info || sessionQueueInfo[s.id];

        // CRITICAL FIX: Transcribing icon has HIGHEST priority
        if (transcribing) {
            statusIcons = '<span class="session-status-icon transcribing blink" title="' + t('transcribing') + '">🎤</span>';
        } else if (info && info.has_transcribing) {
            // Server-side transcribing flag (for other clients)
            statusIcons = '<span class="session-status-icon transcribing blink" title="' + t('transcribing') + '">🎤</span>';
        } else if (info && info.processing) {
            // Currently being processed - show lightning (ONLY ONE session can have this)
            statusIcons = '<span class="session-status-icon processing blink" title="' + t('processing') + '">⚡</span>';
        } else if (info && info.queued > 0) {
            // In queue - show hourglass with position number (when known)
            const position = info.queue_position ?? 0;
            statusIcons = '<span class="session-status-icon queued blink" title="' + t('queued') + (position > 0 ? ' ( #' + position + ')' : '') + '">⏳' + (position > 0 ? ' ' + position : '') + '</span>';
        } else {
            // No queue status - show unread indicator if needed (only for non-active sessions)
            // Use s.has_unread from server data OR local newMessageIndicators
            if ((s.has_unread || newMessageIndicators[s.id]) && s.id !== currentActiveId) {
                if (s.scheduler_kind) {
                    // A delivery chat says "new" with its own mark: an envelope there reads
                    // as an unanswered letter, and there is nobody to answer.
                    unreadMark = true;
                } else {
                    statusIcons = '<span class="session-status-icon unread blink" title="' + t('new_response') + '">✉️</span>';
                }
            }
        }
        
        // TTS icon (independent, can show with other statuses)
        let ttsIcon = '';
        if (currentPlayingSessionId === s.id) {
            ttsIcon = '<span class="session-status-icon tts playing" title="' + t('speak') + '">🗣️</span>';
        }
        
        const pinned = Boolean(s.pinned);
        const pinTitle = pinned ? t('unpin_session') : t('pin_session');
        const matchBadge = sessionSearchQuery && s.match_count ? ' · 🔎 ' + s.match_count : '';
        let matchesHtml = '';
        if (sessionSearchQuery && Array.isArray(s.matches) && s.matches.length) {
            const snippets = s.matches.slice(0, 3).map(m => `
            <button type="button" class="session-match" data-session-id="${escapeHtml(s.id)}" data-message-id="${escapeHtml(String(m.message_id))}">${highlightSessionQuery(m.snippet || '', sessionSearchQuery)}</button>`).join('');
            matchesHtml = `<div class="session-matches">${snippets}</div>`;
        }
        html += `
<div class="session-item ${isActive}" data-session-id="${s.id}" data-session-title="${escapeHtml(s.title)}" data-pinned="${pinned ? 'true' : 'false'}">
    <div class="session-content">
        <div class="session-info">
            <div class="session-title">
                ${ttsIcon}${statusIcons}
                <span class="session-title-mark${unreadMark ? ' unread' : ''}"${unreadMark ? ' title="' + t('new_response') + '"' : ''}>${escapeHtml(splitTitleMark(s.title).mark)}</span>
                <span class="session-title-text">${escapeHtml(splitTitleMark(s.title).rest)}</span>
                <button class="delete-session-button" title="${escapeHtml(t('delete_session'))}">🗑️</button>
            </div>
            <div class="session-date">📅 ${dateStr} [${s.message_count}]${matchBadge}${sessionTokenStatsHTML(s.total_prompt_tokens, s.total_completion_tokens)}</div>
        </div>
        ${matchesHtml}
        <div class="session-actions">
            <button class="pin-session-button" type="button" title="${escapeHtml(pinTitle)}">${pinned ? '📌' : '📍'}</button>
            <select class="session-group-select" title="${escapeHtml(t('Group'))}">
                ${sessionGroupOptions(s.group_id)}
            </select>
        </div>
    </div>
</div>
`;
    });
    
    sessionsList.innerHTML = html;
    document.getElementById('sessions-count').textContent = sessions.length;
    attachSessionEventHandlers();
}

// ===== Mobile full-screen panel for sessions =====
function isMobileViewport() {
    return window.innerWidth <= 768;
}

// Close the mobile full-screen panel and return to the chat view
function closeMobilePanel() {
    if (!isMobileViewport()) return;
    const sidebar = document.querySelector('.sessions-sidebar');
    if (sidebar && sidebar.classList.contains('panel-open')) {
        sidebar.classList.remove('panel-open');
    }
}

function attachSessionEventHandlers() {
    document.querySelectorAll('.session-item').forEach(el => {
        el.addEventListener('click', function(e) {
            if (e.target.closest('.delete-session-button, .pin-session-button, .session-group-select, .session-match')) return;
            const sessionId = this.dataset.sessionId;
            if (typeof closeDocumentPreview === 'function') closeDocumentPreview();
            const searchQuery = sessionSearchQuery.trim();
            pendingSearchHighlight = searchQuery ? { query: searchQuery, messageId: null } : null;
            if (!pendingSearchHighlight) clearChatSearchHighlights();
            if (sessionId === currentSessionId) {
                dlog('Session already active, reloading messages');
                loadMessages(sessionId);
                closeMobilePanel();
                return;
            }
            setNewMessageIndicator(sessionId, false);
            document.querySelectorAll('.session-item').forEach(i => i.classList.remove('active'));
            this.classList.add('active');
            switchSession(sessionId);
            closeMobilePanel();
        });
    });

    document.querySelectorAll('.session-match').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            const sessionId = this.dataset.sessionId;
            const messageId = this.dataset.messageId || null;
            if (typeof closeDocumentPreview === 'function') closeDocumentPreview();
            pendingSearchHighlight = sessionSearchQuery.trim()
                ? { query: sessionSearchQuery.trim(), messageId }
                : null;
            if (sessionId === currentSessionId) {
                loadMessages(sessionId);
            } else {
                setNewMessageIndicator(sessionId, false);
                document.querySelectorAll('.session-item').forEach(item => {
                    item.classList.toggle('active', item.dataset.sessionId === sessionId);
                });
                switchSession(sessionId);
            }
            closeMobilePanel();
        });
    });
    
    document.querySelectorAll('.delete-session-button').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            const sessionItem = this.closest('.session-item');
            const sessionId = sessionItem.dataset.sessionId;
            const sessionTitle = sessionItem.dataset.sessionTitle;
            const sessionDate = sessionItem.querySelector('.session-date').textContent;
            deleteSession(sessionId, sessionTitle, sessionDate);
        });
    });

    document.querySelectorAll('.pin-session-button').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            const sessionItem = this.closest('.session-item');
            const sessionId = sessionItem.dataset.sessionId;
            const pinned = sessionItem.dataset.pinned !== 'true';
            fetchWithCSRF('/api/sessions/' + sessionId + '/pin', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ pinned: pinned })
            }).then(res => {
                if (!res.ok) throw new Error('HTTP ' + res.status);
                if (sessionsData[sessionId]) sessionsData[sessionId].pinned = pinned;
                if (sessionSearchQuery || sessionGroupFilter) runSessionSearch();
                else updateSessionsList(sessionsForRender());
            }).catch(err => alert(t('error') + ': ' + err.message));
        });
    });

    document.querySelectorAll('.session-group-select').forEach(select => {
        select.addEventListener('change', function(e) {
            e.stopPropagation();
            const selectEl = this;
            const sessionId = selectEl.closest('.session-item').dataset.sessionId;
            if (selectEl.value === NEW_GROUP_VALUE) {
                const previous = (sessionsData[sessionId] && sessionsData[sessionId].group_id) || '';
                createSessionGroupFromPrompt().then(group => {
                    if (!group) {
                        selectEl.value = previous;
                        return;
                    }
                    return moveSessionToGroup(sessionId, group.id);
                }).catch(err => {
                    selectEl.value = previous;
                    alert(t('error') + ': ' + err.message);
                });
                return;
            }
            moveSessionToGroup(sessionId, selectEl.value || null)
                .catch(err => alert(t('error') + ': ' + err.message));
        });
    });
}

function createNewSession() {
    // A new chat session also leaves any open task view.
    if (typeof window.closeTaskView === 'function' && window.currentTaskId) {
        window.closeTaskView(true);
    }
    if (typeof closeDocumentPreview === 'function') closeDocumentPreview();
    pendingSearchHighlight = null;
    clearChatSearchHighlights();
    fetchWithCSRF('/api/sessions/new', { method: 'POST' })
        .then(res => {
            if (!res.ok) {
                throw new Error(`HTTP error ${res.status}`);
            }
            return res.json();
        })
        .then(data => {
            const oldSessionId = currentSessionId;
            
            sessionsData[data.id] = {
                title: data.title,
                group_id: null,
                pinned: false,
                updated_at: new Date().toISOString(),
                message_count: 0,
                total_prompt_tokens: 0,
                total_completion_tokens: 0
            };
            document.querySelectorAll('.session-item').forEach(el => el.classList.remove('active'));
            currentSessionId = data.id;
            if (typeof applyServiceChatMode === 'function') applyServiceChatMode(null);
            
            // Clear unread indicator for OLD session (we're leaving it)
            if (oldSessionId) {
                delete newMessageIndicators[oldSessionId];
            }
            
            loadSessionsFromServer().then(() => {
                document.getElementById('chat-messages').innerHTML = '';
                updateMessageCount();
                // A fresh chat has no prompt yet: without this the previous
                // conversation's filled-context badge stayed on screen.
                if (typeof window.updateContextUsage === 'function') {
                    window.updateContextUsage(0);
                }
                defaultModelName = 'qwen3-vl:8b-instruct';
                setNewMessageIndicator(data.id, false);
            });
        })
        .catch(err => {
            console.error('Error creating new session:', err);
            alert(t('error') + ': ' + err.message);
        });
}

function updateSessionTitle(sessionId, newTitle) {
    if (sessionsData[sessionId]) {
        sessionsData[sessionId].title = newTitle;
        sessionsData[sessionId].updated_at = new Date().toISOString();
    }
    const sessionItem = document.querySelector('.session-item[data-session-id="' + sessionId + '"]');
    if (!sessionItem) return;
    const titleElement = sessionItem.querySelector('.session-title');
    if (titleElement) titleElement.innerHTML = sessionTitleMark(newTitle) + escapeHtml(newTitle);
    const now = new Date();
    const formattedDate = formatFullDateTime(now.toISOString());
    const dateElement = sessionItem.querySelector('.session-date');
    if (dateElement) dateElement.textContent = '📅 ' + formattedDate;
    const sessionsList = document.getElementById('sessions-list');
    if (sessionsList.firstChild !== sessionItem) {
        sessionsList.insertBefore(sessionItem, sessionsList.firstChild);
    }
}

function deleteSession(sessionId, sessionTitle, sessionDate) {
    // Stop TTS if playing in this session
    if (currentPlayingSessionId === sessionId) {
        if (typeof window.resetTtsState === 'function') {
            window.resetTtsState();
        }
    }
    
    const confirmMessage = formatString(t('delete_session_confirm'), {
        title: sessionTitle,
        date: sessionDate
    });
    if (!confirm(confirmMessage)) return;

    delete newMessageIndicators[sessionId];
    delete localTranscribingSessions[sessionId];

    fetchWithCSRF('/api/sessions/' + sessionId + '/delete', { method: 'POST' })
        .then(res => res.json())
        .then(data => {
            if (data.status === 'ok') {
                delete sessionsData[sessionId];
                const sessionItem = document.querySelector('.session-item[data-session-id="' + sessionId + '"]');
                if (sessionItem) sessionItem.remove();
                const sessionsCount = document.querySelectorAll('.session-item').length;
                document.getElementById('sessions-count').textContent = sessionsCount;
                if (sessionId === currentSessionId) {
                    const remainingSessions = document.querySelectorAll('.session-item');
                    if (remainingSessions.length > 0) {
                        switchSession(remainingSessions[0].dataset.sessionId);
                    } else {
                        setTimeout(() => createNewSession(), 50);
                    }
                }
                if (sessionSearchQuery || sessionGroupFilter) runSessionSearch();
            }
        })
        .catch(err => alert(t('error') + ': ' + err.message));
}

function switchSession(sessionId) {
    if (!sessionId) {
        console.error('switchSession called with empty sessionId');
        return;
    }

    // Leave any open task view: the main window goes back to chat mode and
    // the session switch loads its own messages (silent = no reload here).
    if (typeof window.closeTaskView === 'function' && window.currentTaskId) {
        window.closeTaskView(true);
    }
    // A document preview hides the chat window; switching a session must bring
    // the conversation back instead of leaving the preview on screen.
    if (typeof closeDocumentPreview === 'function') closeDocumentPreview();
    if (!pendingSearchHighlight) clearChatSearchHighlights();

    // Don't switch if already on this session
    if (sessionId === currentSessionId) {
        dlog('switchSession: Already on this session, skipping');
        return;
    }

    dlog('switchSession: Switching from', currentSessionId, 'to', sessionId);

    // Block all sync operations during session switch
    isSwitchingSession = true;

    const previousSessionId = currentSessionId;

    // Clear chat area immediately to show loading state
    const container = document.getElementById('chat-messages');
    if (container) {
        container.innerHTML = '';
        if (typeof showMessagesLoadingIndicator === 'function') {
            showMessagesLoadingIndicator();
        }
    }

    fetchWithCSRF('/api/sessions/' + sessionId + '/switch', { method: 'POST' })
        .then(res => res.json())
        .then(() => {
            currentSessionId = sessionId;
            if (typeof updateChatModeForSession === 'function') updateChatModeForSession(sessionId);
            // Clear unread indicator for NEW current session
            delete newMessageIndicators[sessionId];
            // Also clear unread indicator for PREVIOUS session
            if (previousSessionId) {
                delete newMessageIndicators[previousSessionId];
            }

            // Load messages for new session
            loadMessages(sessionId).catch(err => {
                console.error('Error loading messages in switchSession:', err);
            }).finally(() => {
                // Unblock sync
                isSwitchingSession = false;
                // Restore pending request IDs from sessionStorage
                restorePendingRequests();
                // Restore progress bars from Redis
                if (typeof restoreTaskProgress === 'function') {
                    restoreTaskProgress();
                }
                // Update status counter
                window.updateStatusCounter();
                // Fetch queue status to update session statuses
                if (typeof fetchQueueStatus === 'function') {
                    fetchQueueStatus();
                }
                // Restore TTS button state if TTS is playing
                if (typeof restoreTTSButtonState === 'function') {
                    restoreTTSButtonState();
                }
            });
            // Update active class in DOM
            document.querySelectorAll('.session-item').forEach(el => {
                if (el.dataset.sessionId === sessionId) {
                    el.classList.add('active');
                } else {
                    el.classList.remove('active');
                }
            });
            // Don't call updateSessionsListFromData here - it causes flickering
        })
        .catch(err => {
            console.error('Error switching session:', err);
        });
}

function updateLastVisit(sessionId) {
    if (!sessionId) return;
    fetchWithCSRF(`/api/sessions/${sessionId}/visit`, { method: 'POST' })
        .then(res => {
            if (!res.ok && res.status === 404) return; // Session deleted — silently ignore
            return res.json().catch(() => {});
        })
        .catch(() => {});
}

// Make functions globally accessible for cross-client sync
window.loadSessionsFromServer = loadSessionsFromServer;
window.switchSession = switchSession;
window.closeMobilePanel = closeMobilePanel;
window.isMobileViewport = isMobileViewport;
window.runSessionSearch = runSessionSearch;
window.loadSessionGroups = loadSessionGroups;

document.addEventListener('DOMContentLoaded', function() {
    const searchInput = document.getElementById('session-search-input');
    if (searchInput) {
        searchInput.addEventListener('input', function() {
            if (sessionSearchTimer) clearTimeout(sessionSearchTimer);
            sessionSearchTimer = setTimeout(() => {
                sessionSearchQuery = this.value.trim();
                runSessionSearch();
                sessionSearchTimer = null;
            }, 200);
        });
    }

    const groupFilter = document.getElementById('session-group-filter');
    if (groupFilter) {
        groupFilter.addEventListener('change', function() {
            const filterEl = this;
            if (filterEl.value === NEW_GROUP_VALUE) {
                createSessionGroupFromPrompt().then(group => {
                    if (!group) {
                        filterEl.value = sessionGroupFilter || '';
                        updateSessionGroupDeleteButton();
                        return;
                    }
                    sessionGroupFilter = group.id;
                    filterEl.value = group.id;
                    updateSessionGroupDeleteButton();
                    runSessionSearch();
                }).catch(err => {
                    filterEl.value = sessionGroupFilter || '';
                    updateSessionGroupDeleteButton();
                    alert(t('error') + ': ' + err.message);
                });
                return;
            }
            sessionGroupFilter = filterEl.value;
            updateSessionGroupDeleteButton();
            runSessionSearch();
        });
    }

    const newGroupButton = document.getElementById('new-session-group-button');
    if (newGroupButton) {
        newGroupButton.addEventListener('click', function() {
            createSessionGroupFromPrompt().then(group => {
                if (!group) return;
                if (sessionSearchQuery || sessionGroupFilter) runSessionSearch();
                else updateSessionsList(sessionsForRender());
            }).catch(err => alert(t('error') + ': ' + err.message));
        });
    }

    const deleteGroupButton = document.getElementById('delete-session-group-button');
    if (deleteGroupButton) {
        deleteGroupButton.addEventListener('click', function() {
            if (!sessionGroupFilter || sessionGroupFilter === '__ungrouped__') return;
            const group = sessionGroups.find(item => item.id === sessionGroupFilter);
            if (!group) return;
            if (!confirm(formatString(t('group_delete_confirm'), { name: group.name }))) return;
            fetchWithCSRF('/api/session-groups/' + encodeURIComponent(group.id), {
                method: 'DELETE'
            }).then(res => {
                if (!res.ok) throw new Error('HTTP ' + res.status);
                sessionGroupFilter = '';
                return loadSessionGroups();
            }).then(() => {
                const filter = document.getElementById('session-group-filter');
                if (filter) filter.value = '';
                updateSessionGroupDeleteButton();
                runSessionSearch();
            }).catch(err => alert(t('error') + ': ' + err.message));
        });
    }

    const searchPrev = document.getElementById('chat-search-prev');
    if (searchPrev) {
        searchPrev.addEventListener('click', function() {
            selectSearchHit(searchHitIndex - 1, true);
        });
    }
    const searchNext = document.getElementById('chat-search-next');
    if (searchNext) {
        searchNext.addEventListener('click', function() {
            selectSearchHit(searchHitIndex + 1, true);
        });
    }
    const searchClear = document.getElementById('chat-search-clear');
    if (searchClear) {
        searchClear.addEventListener('click', clearChatSearchHighlights);
    }

    loadSessionGroups();
});