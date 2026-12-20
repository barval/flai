// app/static/js/chat-branches.js
// Message editing, answer regeneration and variant switching on the active branch.

function messageActionHeader(msgEl) {
    return msgEl ? msgEl.querySelector('.message-header') : null;
}

function addRegenerateButton(header, msgEl) {
    if (!header || header.querySelector('.regenerate-message-button')) return;
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'regenerate-message-button';
    button.title = t('regenerate_answer');
    button.textContent = '🔄';
    button.addEventListener('click', function(e) {
        e.preventDefault();
        regenerateMessage(msgEl);
    });
    header.appendChild(button);
}

// Only the last answer on the active branch may be regenerated: an earlier
// answer still has later messages below it, and a new sibling branch would
// hide that whole tail from the active conversation.
function refreshRegenerateButtons() {
    const container = document.getElementById('chat-messages');
    if (!container) return;
    const messages = Array.from(container.querySelectorAll('.user-message, .assistant-message, .bot-message'));
    const last = messages.length ? messages[messages.length - 1] : null;
    messages.forEach(function(msgEl) {
        const header = messageActionHeader(msgEl);
        if (!header) return;
        const existing = header.querySelector('.regenerate-message-button');
        const eligible = msgEl === last
            && msgEl.classList.contains('assistant-message')
            && msgEl.dataset.modelName !== 'system'
            && msgEl.dataset.modelName !== 'whisper'
            && !msgEl.dataset.schedulerKind;
        if (!eligible) {
            if (existing) existing.remove();
            return;
        }
        if (!existing) addRegenerateButton(header, msgEl);
    });
}

function ensureMessageActions(msgEl) {
    if (!msgEl) return;
    const header = messageActionHeader(msgEl);
    if (!header) return;
    if (msgEl.classList.contains('user-message') && !header.querySelector('.edit-message-button')) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'edit-message-button';
        button.title = t('edit_message');
        button.textContent = '✏️';
        button.addEventListener('click', function(e) {
            e.preventDefault();
            startEditMessage(msgEl);
        });
        header.appendChild(button);
    }
    refreshRegenerateButtons();
}

function applyBranchMetadata(msgEl, meta) {
    if (!msgEl || !meta) return;
    if (meta.parent_id !== undefined && meta.parent_id !== null) {
        msgEl.dataset.parentId = String(meta.parent_id);
    }
    const count = Number(meta.branch_count || 0);
    const siblings = Array.isArray(meta.sibling_ids) ? meta.sibling_ids : [];
    if (count <= 1 || siblings.length <= 1) return;
    const header = messageActionHeader(msgEl);
    if (!header) return;
    const existing = header.querySelector('.branch-switcher');
    if (existing) existing.remove();
    const index = Math.max(1, Number(meta.branch_index || 1));
    const wrap = document.createElement('span');
    wrap.className = 'branch-switcher';
    wrap.dataset.branchIndex = String(index);
    wrap.dataset.branchCount = String(count);

    const prev = document.createElement('button');
    prev.type = 'button';
    prev.className = 'branch-prev';
    prev.textContent = '◀';
    prev.title = t('branch_previous');
    prev.disabled = index <= 1;
    prev.addEventListener('click', function(e) {
        e.preventDefault();
        e.stopPropagation();
        switchBranch(siblings[index - 2]);
    });

    const label = document.createElement('span');
    label.className = 'branch-label';
    label.textContent = index + ' / ' + count;

    const next = document.createElement('button');
    next.type = 'button';
    next.className = 'branch-next';
    next.textContent = '▶';
    next.title = t('branch_next');
    next.disabled = index >= count;
    next.addEventListener('click', function(e) {
        e.preventDefault();
        e.stopPropagation();
        switchBranch(siblings[index]);
    });

    wrap.append(prev, label, next);
    header.appendChild(wrap);
}

async function switchBranch(messageId) {
    if (!messageId || !currentSessionId) return;
    try {
        const response = await fetchWithCSRF('/api/sessions/' + encodeURIComponent(currentSessionId) + '/branch', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ message_id: Number(messageId) })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok) {
            alert(data.error || t('branch_failed'));
            return;
        }
        if (window.IS_RELOADING) return;
        if (typeof window.loadMessages === 'function') window.loadMessages(currentSessionId);
    } catch (e) {
        alert(t('branch_failed'));
    }
}

function trackBranchQueuedRequest(data) {
    if (!data || !data.request_id || !currentSessionId) return;
    if (typeof trackPendingRequest === 'function') {
        trackPendingRequest(data.request_id, currentSessionId);
    }
    if (typeof sessionQueueInfo !== 'undefined') {
        sessionQueueInfo[currentSessionId] = {
            processing: false,
            queued: 1,
            queue_position: data.position ?? 0,
            has_transcribing: false
        };
    }
    if (typeof updateSessionsListFromData === 'function') updateSessionsListFromData();
    if (typeof updateStatusCounter === 'function') updateStatusCounter();
    if (typeof fetchQueueStatus === 'function') fetchQueueStatus();
}

function startEditMessage(msgEl) {
    if (!msgEl || msgEl.querySelector('.message-edit-box')) return;
    const messageId = msgEl.dataset.messageId;
    if (!messageId || !currentSessionId) return;
    const text = msgEl.dataset.cleanText !== undefined
        ? msgEl.dataset.cleanText
        : (msgEl.dataset.rawText || '');

    const box = document.createElement('div');
    box.className = 'message-edit-box';
    const input = document.createElement('textarea');
    input.className = 'message-edit-input';
    input.value = text;
    input.rows = Math.max(2, Math.min(8, String(text).split('\n').length + 1));
    input.setAttribute('aria-label', t('edit_message'));

    const actions = document.createElement('div');
    actions.className = 'message-edit-actions';
    const saveButton = document.createElement('button');
    saveButton.type = 'button';
    saveButton.className = 'message-edit-save';
    saveButton.textContent = t('save');
    const cancelButton = document.createElement('button');
    cancelButton.type = 'button';
    cancelButton.className = 'message-edit-cancel';
    cancelButton.textContent = t('cancel');
    const error = document.createElement('span');
    error.className = 'message-edit-error';
    error.hidden = true;
    actions.append(saveButton, cancelButton, error);
    box.append(input, actions);
    msgEl.appendChild(box);
    input.focus();

    cancelButton.addEventListener('click', function() { box.remove(); });
    saveButton.addEventListener('click', async function() {
        const edited = input.value.trim();
        if (!edited) {
            error.hidden = false;
            error.textContent = t('edit_message_empty');
            return;
        }
        saveButton.disabled = true;
        try {
            const response = await fetchWithCSRF(
                '/api/sessions/' + encodeURIComponent(currentSessionId) + '/messages/' + encodeURIComponent(messageId) + '/edit',
                {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ text: edited })
                }
            );
            const data = await response.json().catch(() => ({}));
            if (!response.ok || data.error) {
                error.hidden = false;
                error.textContent = data.error || t('edit_message_failed');
                saveButton.disabled = false;
                return;
            }
            box.remove();
            trackBranchQueuedRequest(data);
            if (window.IS_RELOADING) return;
            if (typeof window.loadMessages === 'function') {
                Promise.resolve(window.loadMessages(currentSessionId)).catch(function() {});
            }
        } catch (e) {
            error.hidden = false;
            error.textContent = t('edit_message_failed');
            saveButton.disabled = false;
        }
    });
}

async function regenerateMessage(msgEl) {
    if (!msgEl || msgEl.dataset.regenerating === 'true') return;
    const container = document.getElementById('chat-messages');
    if (container) {
        const messages = Array.from(container.querySelectorAll('.user-message, .assistant-message, .bot-message'));
        if (!messages.length || messages[messages.length - 1] !== msgEl) {
            refreshRegenerateButtons();
            alert(t('regenerate_latest_only'));
            return;
        }
    }
    const messageId = msgEl.dataset.messageId;
    if (!messageId || !currentSessionId) return;
    msgEl.dataset.regenerating = 'true';
    try {
        const response = await fetchWithCSRF(
            '/api/sessions/' + encodeURIComponent(currentSessionId) + '/messages/' + encodeURIComponent(messageId) + '/regenerate',
            {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({})
            }
        );
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.error) {
            msgEl.dataset.regenerating = 'false';
            alert(data.error || t('regenerate_failed'));
            return;
        }
        const container = document.getElementById('chat-messages');
        if (container) {
            const nodes = Array.from(container.querySelectorAll(
                '.user-message, .assistant-message, .bot-message, .task-progress'
            ));
            let remove = false;
            nodes.forEach(function(node) {
                if (node === msgEl) remove = true;
                if (remove) node.remove();
            });
        }
        if (typeof displayedMessageIds !== 'undefined') displayedMessageIds.delete(Number(messageId));
        trackBranchQueuedRequest(data);
        refreshRegenerateButtons();
    } catch (e) {
        msgEl.dataset.regenerating = 'false';
        alert(t('regenerate_failed'));
    }
}

window.ensureMessageActions = ensureMessageActions;
window.applyBranchMetadata = applyBranchMetadata;
window.startEditMessage = startEditMessage;
window.regenerateMessage = regenerateMessage;
window.refreshRegenerateButtons = refreshRegenerateButtons;
