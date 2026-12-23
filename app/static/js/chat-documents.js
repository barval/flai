// app/static/js/chat-documents.js
// Document management functions with index status, processing time display,
// periodic updates, and blinking animation for indexing documents.

// The virtual group for documents that live in the root of the Documents tab.
// It behaves like a folder: the group checkbox selects all root documents and
// the search scope can pick it together with any folders.
const ROOT_GROUP = '__root__';

let currentView = 'sessions'; // 'sessions' or 'documents'
let documentsData = {};
let foldersData = {}; // folder_id → folder (from GET /api/documents)
let documentTimerInterval = null;
let documentQueuePositions = {};
let selectedDocIds = new Set(); // documents checked for bulk operations
let activeFolderPicker = null; // open folder picker menu element
let draggedDocId = null;
let previewDocId = null; // document open in the main-window preview
let previewDocName = '';

// Documents selected for the RLM "Deep analysis" toggle and for the chat/task
// corpus. Clicking a document in the sidebar list toggles it; the set is the
// single source of truth every submit reads through window.getSelectedDocIds().
let rlmSelectedDocs = new Set();

// Apply the current view to the UI: update tab active state and show/hide the correct list
function applyCurrentView() {
    const view = currentView;
    // The preview lives in the main window and belongs to the Documents tab:
    // any other tab (or a task/session) restores the chat/task window.
    if (view !== 'documents') closeDocumentPreview();
    // The Tasks tab owns the main window too: the empty task state when no
    // task is selected (chat-tasks.js), the task conversation otherwise.
    // Only the Sessions tab restores the chat conversation — the Documents
    // tab is a sidebar view, so the main window keeps whatever was open
    // (an active task stays open, a chat stays the chat) until a document
    // is clicked.
    if (typeof enterTasksEmptyState === 'function' && typeof leaveTasksView === 'function') {
        if (view === 'tasks') {
            if (!window.currentTaskId) {
                // Reopen the last task (tab switch or page reload); the empty
                // state is the fallback when there is nothing to restore.
                if (typeof restoreTasksView === 'function') restoreTasksView();
                else enterTasksEmptyState();
            }
        } else if (view === 'sessions' && typeof isTaskViewActive === 'function' && isTaskViewActive()) {
            leaveTasksView();
        }
    }
    // Update tab styling
    document.querySelectorAll('.header-tab').forEach(tab => {
        tab.classList.remove('active');
        if (tab.dataset.view === view) {
            tab.classList.add('active');
        }
    });
    // The folder/search toolbar belongs to the Sessions list only.
    const sessionToolbar = document.querySelector('.session-toolbar');
    if (sessionToolbar) {
        sessionToolbar.classList.toggle('hidden', view !== 'sessions');
    }
    // Show/hide lists
    const sessionsList = document.getElementById('sessions-list');
    const documentsList = document.getElementById('documents-list');
    const tasksList = document.getElementById('tasks-list');
    if (view === 'sessions') {
        sessionsList.classList.add('active');
        sessionsList.style.display = 'block';
        documentsList.classList.remove('active');
        documentsList.classList.add('hidden');
        if (tasksList) {
            tasksList.classList.remove('active');
            tasksList.classList.add('hidden');
        }
    } else if (view === 'documents') {
        sessionsList.classList.remove('active');
        sessionsList.style.display = 'none';
        documentsList.classList.remove('hidden');
        documentsList.classList.add('active');
        if (tasksList) {
            tasksList.classList.remove('active');
            tasksList.classList.add('hidden');
        }
        loadDocuments(); // immediate load (no polling — SSE handles updates)
    } else if (view === 'tasks') {
        sessionsList.classList.remove('active');
        sessionsList.style.display = 'none';
        documentsList.classList.remove('active');
        documentsList.classList.add('hidden');
        if (tasksList) {
            tasksList.classList.remove('hidden');
            tasksList.classList.add('active');
        }
        if (typeof loadTasksFromServer === 'function') {
            loadTasksFromServer(); // immediate load (no polling — SSE handles updates)
        }
    }
}

function switchView(view) {
    // A tab is navigation: the graph is a destination, so opening a section
    // must show that section instead of leaving the cloud on screen.
    if (typeof window.isGraphViewActive === 'function' && window.isGraphViewActive()) {
        window.closeGraphView();
    }
    if (window.isMobileViewport && window.isMobileViewport()) {
        // Mobile: clicking a tab opens its list as a full-screen panel;
        // clicking the tab of the already-open panel returns to the chat.
        const sidebar = document.querySelector('.sessions-sidebar');
        const panelOpen = sidebar && sidebar.classList.contains('panel-open');
        const currentTabActive = document.querySelector(`.header-tab[data-view="${view}"]`);
        const isTabActive = currentTabActive && currentTabActive.classList.contains('active');
        if (panelOpen && isTabActive) {
            sidebar.classList.remove('panel-open');
            return;
        }
        if (sidebar) {
            sidebar.classList.add('panel-open');
        }
    }
    if (view === currentView) {
        // Desktop: clicking the active tab keeps the view unchanged.
        return;
    }

    currentView = view;
    applyCurrentView();

    // Save preference
    const login = window.CURRENT_USER_LOGIN;
    if (login) {
        localStorage.setItem(`current_view_${login}`, view);
    }
}

function loadDocuments(showLoading = true) {
    if (showLoading) {
        // Optional: show a loading indicator
    }
    fetch('/api/documents')
        .then(res => {
            if (!res.ok) {
                throw new Error(`HTTP error ${res.status}`);
            }
            return res.json();
        })
        .then(payload => {
            documentsData = {};
            (payload.documents || []).forEach(doc => {
                documentsData[doc.id] = doc;
            });
            updateDocumentsList(payload.documents || [], payload.folders || []);
            updateDocumentProcessingTimers();
            if (typeof fetchQueueStatus === 'function') fetchQueueStatus();
        })
        .catch(err => {
            console.error('Error loading documents:', err);
        });
}

function updateDocumentProcessingTimers() {
    const timers = document.querySelectorAll('.doc-live-timer[data-index-status="indexing"]');
    if (timers.length === 0) {
        if (documentTimerInterval) {
            clearInterval(documentTimerInterval);
            documentTimerInterval = null;
        }
        return;
    }
    timers.forEach(timer => {
        const elapsed = Number(timer.dataset.processingSeconds || 0) +
            Math.floor((performance.now() - Number(timer.dataset.timerStartedAt || performance.now())) / 1000);
        const seconds = Math.max(0, Math.round(elapsed));
        timer.textContent = ` ⏱️ ${seconds}${t('seconds_suffix')}`;
    });
}

function updateDocumentQueueStatus(queueStatus) {
    documentQueuePositions = {};
    (queueStatus.queued || []).forEach(item => {
        const position = Number(item.position_info?.position || 0);
        if (item.doc_id && position > 0) {
            const current = documentQueuePositions[item.doc_id];
            documentQueuePositions[item.doc_id] = current ? Math.min(current, position) : position;
        }
    });

    document.querySelectorAll('.document-item[data-index-status="pending"]').forEach(item => {
        const statusIcon = item.querySelector('.document-status-icon');
        if (!statusIcon) return;
        const position = documentQueuePositions[item.dataset.documentId] || 0;
        statusIcon.textContent = position > 0 ? `⏳ ${position}` : '⏳';
        statusIcon.classList.toggle('queued', position > 0);
        statusIcon.classList.toggle('blink', position > 0);
        statusIcon.title = t('status_pending') + (position > 0 ? ` (#${position})` : '');
    });
}

function getStatusIcon(status) {
    switch (status) {
        case 'pending':
            return '⏳'; // pending
        case 'indexing':
            return '⚡'; // indexing
        case 'indexed':
            return '✅'; // indexed
        case 'failed':
            return '❌'; // failed
        default:
            return '📄'; // unknown
    }
}

function getStatusTitle(status) {
    // Use translated strings from window.TRANSLATIONS
    switch (status) {
        case 'pending':
            return t('status_pending');
        case 'indexing':
            return t('status_indexing');
        case 'indexed':
            return t('status_indexed');
        case 'failed':
            return t('status_failed');
        default:
            return t('status_unknown');
    }
}

function renderDocItem(doc) {
    // Use indexed_at if available, otherwise uploaded_at
    const dateStr = doc.indexed_at ? formatFullDateTime(doc.indexed_at) : (doc.uploaded_at ? formatFullDateTime(doc.uploaded_at) : '');
    const fileSizeFormatted = doc.file_size ? formatFileSize(doc.file_size) : '';
    const statusIcon = getStatusIcon(doc.index_status);
    const statusTitle = getStatusTitle(doc.index_status);
    const isIndexing = doc.index_status === 'indexing';
    const isPending = doc.index_status === 'pending';
    const queuePosition = isPending ? documentQueuePositions[doc.id] || 0 : 0;
    const existingTimer = document.querySelector(
        `.doc-live-timer[data-document-id="${doc.id}"][data-index-status="indexing"]`
    );
    // Add blink class if indexing for the main status icon
    const iconClass = isIndexing
        ? 'document-status-icon blink'
        : queuePosition > 0
            ? 'document-status-icon queued blink'
            : 'document-status-icon';

    // Show a live elapsed timer while indexing and the server duration when complete.
    let statusIndicator = '';
    let indexingStartTimestamp = '';
    if (isIndexing) {
        const processingSeconds = Math.round(doc.processing_time || 0);
        statusIndicator = ` ⏱️ ${processingSeconds}${t('seconds_suffix')}`;
        const timerStartedAt = existingTimer?.dataset.timerStartedAt || performance.now();
        indexingStartTimestamp = ` data-document-id="${doc.id}" data-index-status="indexing" data-processing-seconds="${processingSeconds}" data-timer-started-at="${timerStartedAt}"`;
    } else if (isPending) {
        indexingStartTimestamp = ` data-document-id="${doc.id}" data-index-status="pending"`;
    } else if (doc.index_status) {
        indexingStartTimestamp = ` data-document-id="${doc.id}" data-index-status="${escapeHtml(doc.index_status)}"`;
    }

    // Show processing_time for completed documents
    let processingTimeStr = '';
    if (doc.processing_time !== null && doc.processing_time !== undefined) {
        const processingSeconds = Math.round(doc.processing_time);
        processingTimeStr = ` ⏱️ ${processingSeconds}${t('seconds_suffix')}`;
    }

    // Embedding model is the search index model; only show it after indexing.
    let displayModel = doc.embedding_model || '';
    let embeddingLine = '';
    if (displayModel) {
        embeddingLine = `<div class="document-embedding"><span class="document-status-icon">🔄</span> ${escapeHtml(displayModel)}</div>`;
    }

    // Recognition model is the multimodal model used to read image content.
    let descriptionLine = '';
    if (doc.description_model) {
        descriptionLine = `<div class="document-description-model"><span class="document-status-icon">🖼️</span> ${escapeHtml(doc.description_model)}</div>`;
    }

    const showRlm = isRlmMode() && rlmSelectedDocs.has(doc.id);
    const docChecked = selectedDocIds.has(doc.id);
    // A document shared with this account belongs to somebody else: it is read
    // only, so it carries no move/delete/share actions and cannot be dragged.
    const sharedBy = doc.shared_by || '';
    const shareCount = Array.isArray(doc.shared_with) ? doc.shared_with.length : (doc.shared_count || 0);
    // The recipient sees who owns the document; the owner sees how many people
    // can read it.
    const sharedBadge = sharedBy
        ? `<span class="document-shared-badge" title="${t('documents_shared_by')} ${escapeHtml(sharedBy)}">👥 ${escapeHtml(sharedBy)}</span>`
        : (shareCount > 0
            ? `<span class="document-shared-badge document-share-count" title="${t('documents_shared_with')}: ${escapeHtml((doc.shared_with || []).join(', '))}">👥 ${shareCount}</span>`
            : '');
    // The graph is built from an indexed document's chunks, and the graph API asks
    // for `index_status = 'indexed'`. A generated SVG is stored `not_indexed` and
    // has no entities at all, so the button opened an empty canvas on every drawing.
    const graphAvailable = doc.index_status === 'indexed' || doc.index_status === 'stale';
    // The graph is readable for a shared document too, so its button sits
    // outside the owner-only block.
    // First row: status, document name and the delete action at the end.
    const deleteAction = sharedBy
        ? ''
        : `<button class="delete-document-button" title="${t('delete_document')}">🗑️</button>`;
    // Third row: embedding/description model, share audience, graph, share,
    // versions, move, and the index switch of a generated document.
    const documentActions = `<div class="document-actions">
                ${graphAvailable ? `<button class="graph-document-button" data-graph-doc="${doc.id}" title="${t('documents_view_in_graph')}">🕸️</button>` : ''}
                ${doc.source === 'generated' && !sharedBy ? `<button class="versions-document-button" title="${t('documents_versions')}">🕘</button>` : ''}
                ${sharedBy ? '' : `<button class="share-document-button" title="${t('documents_share')}">👥</button>
                <button class="move-document-button" title="${t('folder_move')}">➤ 📂</button>`}
            </div>`;
    const indexToggle = doc.source === 'generated' && !String(doc.filename || '').toLowerCase().endsWith('.svg')
        ? `<label class="doc-index-toggle" title="${escapeHtml(t('documents_index_hint'))}">
                    <input type="checkbox" class="doc-index-check" data-document-id="${escapeHtml(doc.id)}"${doc.index_status && doc.index_status !== 'not_indexed' ? ' checked' : ''}>
                    ${escapeHtml(t('documents_index_toggle'))}${doc.index_status === 'stale' ? ` · ${escapeHtml(t('documents_index_stale'))}` : ''}
                </label>`
        : '';

    return `
    <div class="document-item${showRlm ? ' rlm-selected' : ''}${sharedBy ? ' document-shared' : ''}" data-document-id="${doc.id}" data-document-name="${escapeHtml(doc.filename)}" data-index-status="${escapeHtml(doc.index_status || '')}" data-folder-id="${escapeHtml(doc.folder_id || '')}" draggable="${sharedBy ? 'false' : 'true'}">
        <div class="document-content">
            <label class="document-checkbox" title="${isRlmMode() ? t('documents_select_for_analysis') : t('documents_select_for_move')}">
                <input type="checkbox" class="doc-check" data-document-id="${doc.id}"${docChecked ? ' checked' : ''}>
            </label>
            <div class="document-info">
                <div class="document-row document-row-title document-title">
                    <span class="${iconClass}" title="${statusTitle}${queuePosition > 0 ? ` (#${queuePosition})` : ''}">${isPending && queuePosition > 0 ? `⏳ ${queuePosition}` : statusIcon}</span>
                    <span class="document-name">${escapeHtml(doc.filename)}</span>
                    <span class="rlm-marker">${showRlm ? ' ✓' : ''}</span>
                    ${deleteAction}
                </div>
                <div class="document-row document-row-meta">
                    <span class="document-date">📅 ${dateStr}</span>
                    ${fileSizeFormatted ? `<span class="document-size">[${fileSizeFormatted}]</span>` : ''}
                    <span class="doc-live-timer"${indexingStartTimestamp}>${statusIndicator || processingTimeStr}</span>
                </div>
                <div class="document-row document-row-footer document-side">
                    ${embeddingLine}
                    ${descriptionLine}
                    ${sharedBadge}
                    ${indexToggle}
                    ${documentActions}
                </div>
            </div>
        </div>
    </div>
    `;
}

function renderDocItems(docs) {
    return docs.map(doc => renderDocItem(doc)).join('');
}

function isFolderCollapsed(folderId) {
    const login = window.CURRENT_USER_LOGIN || '';
    return localStorage.getItem(`docfolder_collapsed_${login}_${folderId}`) === '1';
}

function setFolderCollapsed(folderId, collapsed) {
    const login = window.CURRENT_USER_LOGIN || '';
    localStorage.setItem(`docfolder_collapsed_${login}_${folderId}`, collapsed ? '1' : '0');
}

function renderFolderItem(folder) {
    const collapsed = isFolderCollapsed(folder.id);
    const docs = Object.values(documentsData).filter(d => d.folder_id === folder.id);
    const meta = folder.count > 0 ? `${folder.count} · ${formatFileSize(folder.size)}` : '';
    return `
    <div class="document-folder" data-folder-id="${folder.id}">
        <div class="document-folder-header${collapsed ? ' collapsed' : ''}" data-folder-id="${folder.id}">
            <label class="document-checkbox" title="${t('documents_select_folder')}">
                <input type="checkbox" class="folder-check" data-folder-id="${folder.id}">
            </label>
            <span class="folder-chevron">${collapsed ? '📁' : '📂'}</span>
            <span class="folder-name">${escapeHtml(folder.name)}</span>
            <span class="folder-meta">${meta}</span>
            <button class="rename-folder-button" title="${t('folder_rename')}">✏️</button>
            <button class="delete-folder-button" title="${t('folder_delete')}">🗑️</button>
        </div>
        <div class="document-folder-docs${collapsed ? ' hidden' : ''}">
            ${renderDocItems(docs)}
        </div>
    </div>
    `;
}

function updateDocumentsList(documents, folders = []) {
    const documentsList = document.getElementById('documents-list');
    const documentsCount = document.getElementById('documents-count');

    foldersData = {};
    folders.forEach(folder => {
        foldersData[folder.id] = folder;
    });

    // Drop RLM selections pointing to documents that no longer exist
    // (e.g. deleted while selected).
    const liveIds = new Set(documents.map(d => d.id));
    for (const id of rlmSelectedDocs) {
        if (!liveIds.has(id)) rlmSelectedDocs.delete(id);
    }
    // Same for bulk selections.
    for (const id of selectedDocIds) {
        if (!liveIds.has(id)) selectedDocIds.delete(id);
    }

    documents.sort((a, b) => new Date(b.uploaded_at) - new Date(a.uploaded_at));

    const folderDocs = folders.map(folder => renderFolderItem(folder)).join('');
    const rootDocs = documents.filter(d => !d.folder_id);

    let html = `
    <div class="documents-graph-bar">
        <button type="button" id="documents-graph-button" class="documents-graph-button" title="${t('documents_view_in_graph')}">
            <span class="documents-graph-icon">🕸️</span><span class="documents-graph-label">${t('graph_title')}</span>
        </button>
    </div>
    <div class="bulk-documents-bar hidden" id="bulk-documents-bar">
        <span id="bulk-selected-count" class="bulk-label"></span>
        <button id="bulk-move-button" class="bulk-move-button" title="${t('folder_move')}">➤ 📂</button>
        <button id="bulk-clear-button" class="bulk-clear-button" title="${t('folder_clear_selection')}">✖</button>
        <button id="bulk-delete-button" class="bulk-delete-button" title="${t('delete_selected')}">🗑️</button>
    </div>
    `;
    html += folderDocs;
    if (rootDocs.length > 0) {
        // The root is a real selection group, not a leftover: the scope can pick
        // "Unfiled" (root) together with any folders, so it needs the same
        // group checkbox the folders have.
        html += `
        <div class="document-folder" data-folder-id="${ROOT_GROUP}">
            <div class="document-folder-header" data-folder-id="${ROOT_GROUP}">
                <label class="document-checkbox" title="${t('documents_select_folder')}">
                    <input type="checkbox" class="folder-check" data-folder-id="${ROOT_GROUP}">
                </label>
                <span class="folder-chevron">📂</span>
                <span class="folder-name">${t('Unfiled')}</span>
                <span class="folder-meta">${rootDocs.length}</span>
            </div>
            <div class="document-folder-docs">${renderDocItems(rootDocs)}</div>
        </div>`;
    }

    documentsList.innerHTML = html;
    if (documentTimerInterval) clearInterval(documentTimerInterval);
    if (documents.some(doc => doc.index_status === 'indexing')) {
        documentTimerInterval = setInterval(updateDocumentProcessingTimers, 1000);
    } else {
        documentTimerInterval = null;
    }
    if (documentsCount) {
        documentsCount.textContent = documents.length;
    }

    attachDocumentEventHandlers();
    updateRlmToggleCount();
    updateBulkBar();
    updateFolderCheckboxes();
    if (typeof window.renderCorpusChip === 'function') window.renderCorpusChip();
}

// Show the count of documents selected for the RLM toggle, e.g. "Deep analysis (2)".
// The count is visible only while the toggle is on.
function updateRlmToggleCount() {
    const countEl = document.getElementById('rlm-count');
    if (!countEl) return;
    const n = isRlmMode() ? rlmSelectedDocs.size : 0;
    countEl.textContent = n > 0 ? ` (${n})` : '';
}

function attachDocumentEventHandlers() {
    // A click on the document card (not on the checkbox or the action buttons)
    // opens the read-only preview in the main window.
    document.querySelectorAll('.document-item').forEach(item => {
        item.addEventListener('click', function(e) {
            if (e.target.closest('.document-checkbox, .document-actions, button, input, label')) return;
            openDocumentPreview(this.dataset.documentId, this.dataset.documentName || '');
        });
    });
    // The indexing switch exists only on documents the assistant wrote; it is the
    // one place that puts such a document into RAG and the graph.
    document.querySelectorAll('.doc-index-check').forEach(box => {
        box.addEventListener('change', async function(e) {
            e.stopPropagation();
            const docId = this.dataset.documentId;
            box.disabled = true;
            try {
                const response = await fetchWithCSRF(`/api/documents/${encodeURIComponent(docId)}/index`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ enabled: box.checked })
                });
                if (!response.ok) {
                    const payload = await response.json().catch(() => ({}));
                    throw new Error(payload.error || 'HTTP ' + response.status);
                }
                await loadDocuments();
            } catch (err) {
                box.checked = !box.checked;
                alert(err.message || String(err));
            } finally {
                box.disabled = false;
            }
        });
    });
    document.querySelectorAll('.delete-document-button').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            const docItem = this.closest('.document-item');
            const docId = docItem.dataset.documentId;
            const docName = docItem.dataset.documentName;
            deleteDocument(docId, docName);
        });
    });
    document.querySelectorAll('.share-document-button').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            const docItem = this.closest('.document-item');
            openShareDialog(docItem.dataset.documentId, docItem.dataset.documentName || '');
        });
    });
    document.querySelectorAll('.versions-document-button').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            const item = this.closest('.document-item');
            openDocumentVersions(item.dataset.documentId, item.dataset.documentName || '');
        });
    });
    document.querySelectorAll('.move-document-button').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            const docId = this.closest('.document-item').dataset.documentId;
            showFolderPicker(this, function(folderId) {
                setDocFolder(docId, folderId);
            });
        });
    });
    // Checkboxes are the single document picker. With the "Deep analysis"
    // toggle on they drive the RLM selection (setDocChecked mirrors it).
    document.querySelectorAll('.doc-check').forEach(cb => {
        cb.addEventListener('change', function(e) {
            e.stopPropagation();
            setDocChecked(this.dataset.documentId, this.checked);
            updateBulkBar();
            updateFolderCheckboxes();
        });
    });
    // Checkboxes on folders pick every document in the folder (tristate).
    document.querySelectorAll('.folder-check').forEach(cb => {
        cb.addEventListener('change', function(e) {
            e.stopPropagation();
            const folderId = this.dataset.folderId;
            const ids = folderDocIds(folderId);
            ids.forEach(id => setDocChecked(id, this.checked));
            document.querySelectorAll(`.doc-check[data-document-id]`).forEach(docCb => {
                if (ids.includes(docCb.dataset.documentId)) {
                    docCb.checked = this.checked;
                }
            });
            updateBulkBar();
            updateFolderCheckboxes();
        });
    });
    // Bulk operations bar.
    const bulkMoveBtn = document.getElementById('bulk-move-button');
    if (bulkMoveBtn) {
        bulkMoveBtn.addEventListener('click', function(e) {
            e.stopPropagation();
            showFolderPicker(this, function(folderId) {
                moveSelectedDocuments(folderId);
            });
        });
    }
    const bulkClearBtn = document.getElementById('bulk-clear-button');
    if (bulkClearBtn) {
        bulkClearBtn.addEventListener('click', function(e) {
            e.stopPropagation();
            clearDocumentSelection();
        });
    }
    const bulkDeleteBtn = document.getElementById('bulk-delete-button');
    if (bulkDeleteBtn) {
        bulkDeleteBtn.addEventListener('click', function(e) {
            e.stopPropagation();
            deleteSelectedDocuments();
        });
    }
    // Folders: collapse toggle, rename, delete.
    document.querySelectorAll('.document-folder-header').forEach(header => {
        header.addEventListener('click', function(e) {
            if (e.target.closest('button, .document-checkbox, .folder-check')) return;
            toggleFolderCollapse(this.dataset.folderId);
        });
    });
    document.querySelectorAll('.rename-folder-button').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            renameFolder(this.closest('.document-folder-header').dataset.folderId);
        });
    });
    document.querySelectorAll('.delete-folder-button').forEach(btn => {
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            deleteFolder(this.closest('.document-folder-header').dataset.folderId);
        });
    });
    attachDocumentDragAndDrop();
}

function folderDocIds(folderId) {
    return Object.values(documentsData)
        .filter(doc => (doc.folder_id || ROOT_GROUP) === folderId)
        .map(doc => doc.id);
}

function updateFolderCheckboxes() {
    document.querySelectorAll('.folder-check').forEach(cb => {
        const id = folderDocIds(cb.dataset.folderId);
        const selectedCount = id.filter(docId => selectedDocIds.has(docId)).length;
        cb.checked = id.length > 0 && selectedCount === id.length;
        cb.indeterminate = selectedCount > 0 && selectedCount < id.length;
    });
}

function updateBulkBar() {
    const bar = document.getElementById('bulk-documents-bar');
    if (!bar) return;
    const n = selectedDocIds.size;
    bar.classList.toggle('hidden', n === 0);
    // Hiding the bar also drops the stale checkbox refs below, so always
    // recompute the total size from the live selection.
    let totalSize = 0;
    selectedDocIds.forEach(id => {
        const doc = documentsData[id];
        if (doc && doc.file_size) totalSize += doc.file_size;
    });
    const label = document.getElementById('bulk-selected-count');
    if (label) {
        label.textContent = formatString(t('documents_selected_count'), { count: n, size: formatFileSize(totalSize) });
    }
    // Moving makes no sense while the checkboxes drive the analysis selection.
    const moveBtn = document.getElementById('bulk-move-button');
    if (moveBtn) moveBtn.classList.toggle('hidden', isRlmMode());
}

function clearDocumentSelection() {
    selectedDocIds = new Set();
    // The analysis set mirrors the checkboxes in every mode, so it is cleared
    // unconditionally here; the marker pass hides any leftover tint.
    rlmSelectedDocs = new Set();
    applyRlmMarkers();
    updateRlmToggleCount();
    document.querySelectorAll('.doc-check').forEach(cb => {
        cb.checked = false;
    });
    document.querySelectorAll('.folder-check').forEach(cb => {
        cb.checked = false;
        cb.indeterminate = false;
    });
    updateBulkBar();
    if (typeof window.renderCorpusChip === 'function') window.renderCorpusChip();
}

function toggleFolderCollapse(folderId) {
    const folderEl = document.querySelector(`.document-folder[data-folder-id="${folderId}"]`);
    if (!folderEl) return;
    const collapsed = !folderEl.querySelector('.document-folder-docs').classList.contains('hidden');
    const header = folderEl.querySelector('.document-folder-header');
    const docsWrap = folderEl.querySelector('.document-folder-docs');
    header.classList.toggle('collapsed', collapsed);
    docsWrap.classList.toggle('hidden', collapsed);
    header.querySelector('.folder-chevron').textContent = collapsed ? '📁' : '📂';
    setFolderCollapsed(folderId, collapsed);
}

let folderNameDialogTarget = null; // null → create; folder_id → rename

function showFolderNameError(message) {
    const err = document.getElementById('folder-name-error');
    if (!err) return;
    if (message) {
        err.textContent = message;
        err.hidden = false;
    } else {
        err.hidden = true;
        err.textContent = '';
    }
}

function openFolderNameDialog(mode, folderId) {
    const modal = document.getElementById('folder-name-modal');
    if (!modal) return;
    folderNameDialogTarget = mode === 'rename' ? folderId : null;
    const title = document.getElementById('folder-name-title');
    const submit = document.getElementById('folder-name-submit');
    const input = document.getElementById('folder-name-input');
    if (!title || !submit || !input) return;
    if (mode === 'rename') {
        const folder = foldersData[folderId];
        if (!folder) return;
        title.textContent = t('folder_rename_title');
        submit.textContent = t('save');
        input.value = folder.name;
    } else {
        title.textContent = t('folder_create_title');
        submit.textContent = t('create');
        input.value = '';
    }
    showFolderNameError(null);
    modal.hidden = false;
    input.focus();
    input.select();
    document.addEventListener('keydown', onFolderNameDialogKeydown);
}

function closeFolderNameDialog() {
    const modal = document.getElementById('folder-name-modal');
    if (!modal) return;
    modal.hidden = true;
    folderNameDialogTarget = null;
    document.removeEventListener('keydown', onFolderNameDialogKeydown);
}

function onFolderNameDialogKeydown(e) {
    if (e.key === 'Escape') {
        closeFolderNameDialog();
    } else if (e.key === 'Enter') {
        submitFolderNameDialog();
    }
}

function submitFolderNameDialog() {
    const input = document.getElementById('folder-name-input');
    if (!input) return;
    const name = (input.value || '').trim();
    if (!name) {
        showFolderNameError(t('folder_name_label'));
        return;
    }
    if (folderNameDialogTarget === null) {
        createFolderWithName(name);
    } else {
        const folder = foldersData[folderNameDialogTarget];
        if (folder && name === folder.name) {
            closeFolderNameDialog();
            return;
        }
        renameFolderWithName(folderNameDialogTarget, name);
    }
}

function createFolderWithName(name) {
    fetchWithCSRF('/api/document-folders', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name })
    })
        .then(res => res.json())
        .then(data => {
            if (data.status === 'ok') {
                closeFolderNameDialog();
                loadDocuments();
            } else {
                showFolderNameError(data.error || t('unknown_error'));
            }
        })
        .catch(err => showFolderNameError(err.message));
}

function renameFolderWithName(folderId, name) {
    fetchWithCSRF(`/api/document-folders/${folderId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: name })
    })
        .then(res => res.json())
        .then(data => {
            if (data.status === 'ok') {
                closeFolderNameDialog();
                loadDocuments();
            } else {
                showFolderNameError(data.error || t('unknown_error'));
            }
        })
        .catch(err => showFolderNameError(err.message));
}

function createFolder() {
    openFolderNameDialog('create');
}

function renameFolder(folderId) {
    openFolderNameDialog('rename', folderId);
}

function deleteFolder(folderId) {
    const folder = foldersData[folderId];
    if (!folder) return;
    if (!confirm(formatString(t('folder_delete_confirm'), { name: folder.name }))) return;
    if (folder.count > 0) {
        const sizeText = formatFileSize(folder.size || 0);
        if (!confirm(formatString(t('folder_delete_cascade_confirm'), { count: folder.count, size: sizeText }))) return;
    }
    fetchWithCSRF(`/api/document-folders/${folderId}`, { method: 'DELETE' })
        .then(res => res.json())
        .then(data => {
            if (data.status === 'ok') {
                loadDocuments();
            } else {
                alert(t('error') + ': ' + (data.error || t('unknown_error')));
            }
        })
        .catch(err => alert(t('error') + ': ' + err.message));
}

function setDocFolder(docId, folderId) {
    fetchWithCSRF(`/api/documents/${docId}/folder`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ folder_id: folderId })
    })
        .then(res => res.json())
        .then(data => {
            if (data.status === 'ok') {
                loadDocuments();
            } else {
                alert(t('error') + ': ' + (data.error || t('unknown_error')));
            }
        })
        .catch(err => alert(t('error') + ': ' + err.message));
}

function moveSelectedDocuments(folderId) {
    const docIds = Array.from(selectedDocIds);
    if (docIds.length === 0) return;
    fetchWithCSRF('/api/documents/move', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ doc_ids: docIds, folder_id: folderId })
    })
        .then(res => res.json())
        .then(data => {
            if (data.status === 'ok') {
                clearDocumentSelection();
                loadDocuments();
            } else {
                alert(t('error') + ': ' + (data.error || t('unknown_error')));
            }
        })
        .catch(err => alert(t('error') + ': ' + err.message));
}

let activeShareDialog = null;

function closeShareDialog() {
    if (activeShareDialog) {
        activeShareDialog.remove();
        activeShareDialog = null;
    }
}

// Sharing is read-only access: the owner picks who may read the document, and
// the recipient finds it in their own list marked with the owner's name.
function openShareDialog(docId, docName) {
    closeShareDialog();
    const overlay = document.createElement('div');
    overlay.className = 'doc-share-overlay';
    overlay.dataset.testid = 'doc-share-dialog';

    const box = document.createElement('div');
    box.className = 'doc-share-box';

    const heading = document.createElement('h3');
    heading.textContent = `${t('documents_share_title')}: ${docName}`;
    box.appendChild(heading);

    const list = document.createElement('div');
    list.className = 'doc-share-list';
    box.appendChild(list);

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'doc-share-close';
    closeBtn.textContent = t('documents_share_close');
    box.appendChild(closeBtn);

    overlay.appendChild(box);
    document.body.appendChild(overlay);
    activeShareDialog = overlay;

    // One checkbox per user: a checked box means the document is shared with
    // that account, and the change is saved the moment it is clicked.
    function toggleShare(login, shared, checkbox) {
        checkbox.disabled = true;
        const base = '/api/documents/' + encodeURIComponent(docId);
        const request = shared
            ? fetchWithCSRF(base + '/share', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ login: login })
            })
            : fetchWithCSRF(base + '/share/' + encodeURIComponent(login), { method: 'DELETE' });
        request
            .then(res => res.json())
            .then(data => {
                if (data.error) {
                    checkbox.checked = !shared;
                    alert(data.error);
                }
            })
            .catch(err => {
                checkbox.checked = !shared;
                alert(t('error') + ': ' + err.message);
            })
            .finally(() => {
                checkbox.disabled = false;
            });
    }

    function refresh() {
        Promise.all([
            fetchWithCSRF('/api/documents/shareable-users').then(res => res.json()),
            fetchWithCSRF('/api/documents/' + encodeURIComponent(docId) + '/shares').then(res => res.json())
        ]).then(([usersData, sharesData]) => {
            const shared = new Set((sharesData.shares || []).map(share => share.shared_with));
            const users = usersData.users || [];
            list.innerHTML = '';
            if (!users.length) {
                const empty = document.createElement('div');
                empty.className = 'doc-share-empty';
                empty.textContent = t('documents_share_none_available');
                list.appendChild(empty);
                return;
            }
            users.forEach(login => {
                const option = document.createElement('label');
                option.className = 'doc-share-option';
                const checkbox = document.createElement('input');
                checkbox.type = 'checkbox';
                checkbox.className = 'doc-share-check';
                checkbox.checked = shared.has(login);
                checkbox.addEventListener('change', () => toggleShare(login, checkbox.checked, checkbox));
                const name = document.createElement('span');
                name.textContent = login;
                option.appendChild(checkbox);
                option.appendChild(name);
                list.appendChild(option);
            });
            if (!shared.size) {
                const note = document.createElement('div');
                note.className = 'doc-share-empty';
                note.textContent = t('documents_share_empty');
                list.appendChild(note);
            }
        }).catch(err => alert(t('error') + ': ' + err.message));
    }

    closeBtn.addEventListener('click', closeShareDialog);
    overlay.addEventListener('click', event => {
        if (event.target === overlay) closeShareDialog();
    });
    const onKeyDown = event => {
        if (event.key === 'Escape') {
            closeShareDialog();
            document.removeEventListener('keydown', onKeyDown);
        }
    };
    document.addEventListener('keydown', onKeyDown);

    refresh();
}

function closeFolderPicker() {
    if (activeFolderPicker) {
        activeFolderPicker.remove();
        activeFolderPicker = null;
    }
}

function showFolderPicker(anchor, onPick) {
    closeFolderPicker();
    const picker = document.createElement('div');
    picker.className = 'folder-picker-menu';
    picker.dataset.testid = 'folder-picker';

    const rootBtn = document.createElement('button');
    rootBtn.type = 'button';
    rootBtn.className = 'folder-picker-item folder-picker-root';
    rootBtn.textContent = t('folder_move_to_root');
    rootBtn.addEventListener('click', function(e) {
        e.stopPropagation();
        closeFolderPicker();
        onPick(null);
    });
    picker.appendChild(rootBtn);

    Object.values(foldersData).forEach(folder => {
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'folder-picker-item folder-picker-folder';
        btn.textContent = `📁 ${folder.name}`;
        btn.dataset.folderId = folder.id;
        btn.addEventListener('click', function(e) {
            e.stopPropagation();
            closeFolderPicker();
            onPick(folder.id);
        });
        picker.appendChild(btn);
    });

    document.body.appendChild(picker);
    activeFolderPicker = picker;

    const rect = anchor.getBoundingClientRect();
    picker.style.top = Math.min(rect.bottom + 4, window.innerHeight - picker.offsetHeight - 8) + 'px';
    picker.style.left = Math.max(8, Math.min(rect.left, window.innerWidth - picker.offsetWidth - 8)) + 'px';

    const onDocumentClick = function(e) {
        if (!picker.contains(e.target)) closeFolderPicker();
        document.removeEventListener('click', onDocumentClick);
    };
    const onKeyDown = function(e) {
        if (e.key === 'Escape') closeFolderPicker();
        document.removeEventListener('keydown', onKeyDown);
    };
    setTimeout(() => document.addEventListener('click', onDocumentClick), 0);
    document.addEventListener('keydown', onKeyDown);
}

// ---------------------------------------------------------------------------
// Document preview (main window, Documents tab)
// ---------------------------------------------------------------------------

function setPreviewMode(active, name) {
    const chatTitle = document.getElementById('chat-title-text');
    const taskTitle = document.getElementById('task-title-text');
    const previewTitle = document.getElementById('preview-title-text');
    const contextInfo = document.getElementById('context-info');
    const statusCounter = document.getElementById('status-counter');
    const styleLabel = document.querySelector('.response-style-label');
    const styleDropdown = document.querySelector('.response-style-dropdown');
    const divider = document.querySelector('.header-divider');
    const saveChat = document.getElementById('save-chat-button');
    const closePreview = document.getElementById('close-document-preview-button');
    const saveDocument = document.getElementById('save-document-button');
    const stopTask = document.getElementById('stop-task-button');
    const retryTask = document.getElementById('retry-task-button');
    const cancelStream = document.getElementById('cancel-stream-header');
    const messages = document.getElementById('chat-messages');
    const preview = document.getElementById('document-preview');
    const rlmControls = document.querySelector('.rlm-controls');
    const inputArea = document.querySelector('.message-input');

    if (active) {
        if (typeof window.closeVoiceDialog === 'function' && typeof window.isVoiceDialogActive === 'function' && window.isVoiceDialogActive()) {
            window.closeVoiceDialog(true);
        }
        document.body.classList.add('document-preview-mode');
        if (chatTitle) chatTitle.classList.add('hidden');
        if (taskTitle) taskTitle.classList.add('hidden');
        if (previewTitle) {
            previewTitle.classList.remove('hidden');
            previewTitle.textContent = formatString(t('document_preview_title'), { name });
            previewTitle.title = name;
        }
        if (contextInfo) contextInfo.style.display = 'none';
        if (statusCounter) statusCounter.style.display = 'none';
        if (styleLabel) styleLabel.style.display = 'none';
        if (styleDropdown) styleDropdown.style.display = 'none';
        if (divider) divider.style.display = 'none';
        if (saveChat) saveChat.style.display = 'none';
        if (closePreview) closePreview.classList.remove('hidden');
        if (saveDocument) saveDocument.style.display = 'inline-flex';
        if (stopTask) stopTask.style.display = 'none';
        if (retryTask) retryTask.style.display = 'none';
        if (cancelStream) cancelStream.style.display = 'none';
        if (messages) messages.classList.add('hidden');
        if (preview) preview.classList.remove('hidden');
        if (rlmControls) rlmControls.style.display = 'none';
        if (inputArea) inputArea.style.display = 'none';
    } else {
        document.body.classList.remove('document-preview-mode');
        if (chatTitle) chatTitle.classList.remove('hidden');
        if (taskTitle) taskTitle.classList.add('hidden');
        if (previewTitle) {
            previewTitle.classList.add('hidden');
            previewTitle.textContent = '';
            previewTitle.title = '';
        }
        if (contextInfo) contextInfo.style.display = '';
        if (statusCounter) statusCounter.style.display = '';
        if (styleLabel) styleLabel.style.display = '';
        if (styleDropdown) styleDropdown.style.display = '';
        if (divider) divider.style.display = '';
        if (saveChat) saveChat.style.display = '';
        if (closePreview) closePreview.classList.add('hidden');
        if (saveDocument) saveDocument.style.display = 'none';
        if (stopTask) stopTask.style.display = '';
        if (retryTask) retryTask.style.display = 'none';
        if (cancelStream) cancelStream.style.display = '';
        if (messages) messages.classList.remove('hidden');
        if (preview) {
            preview.classList.add('hidden');
            preview.innerHTML = '';
        }
        if (rlmControls) rlmControls.style.display = '';
        if (inputArea) inputArea.style.display = '';
    }
}

function closeDocumentPreview() {
    if (!previewDocId) return;
    previewDocId = null;
    previewDocName = '';
    setPreviewMode(false, '');
}

// The header buttons belong to the preview while a document is open; the chat
// stream callbacks must not re-show the chat 💾 next to the preview's own 💾.
function isDocumentPreviewActive() {
    return !!previewDocId;
}
window.isDocumentPreviewActive = isDocumentPreviewActive;

// The library keeps the last ten states of a generated document. The dialog
// lists them and shows what changed between two neighbours, because "restore"
// without "what changed" is a guess.
// The server stores version notes as stable English codes; the panel shows the
// reader's language. An unknown note stays verbatim rather than disappearing.
function documentVersionNote(note) {
    const text = String(note || '');
    if (text === 'created') return t('documents_version_created');
    if (text === 'edited') return t('documents_version_edited');
    if (text === 'replaced by a task') return t('documents_version_replaced');
    const restored = text.match(/^restored from v(\d+)$/);
    if (restored) return formatString(t('documents_version_restored'), { version: restored[1] });
    return text;
}

function openDocumentVersions(docId, docName) {
    if (!docId) return;
    const existing = document.getElementById('doc-versions-dialog');
    if (existing) existing.remove();
    const overlay = document.createElement('div');
    overlay.id = 'doc-versions-dialog';
    overlay.className = 'doc-versions-overlay';
    overlay.innerHTML = `
        <div class="doc-versions-panel" role="dialog" aria-modal="true">
            <div class="doc-versions-head">
                <span>🕘 ${escapeHtml(docName)}</span>
                <button type="button" class="doc-versions-close" title="${escapeHtml(t('close'))}">✕</button>
            </div>
            <div class="doc-versions-body">…</div>
        </div>`;
    document.body.appendChild(overlay);
    const close = () => overlay.remove();
    overlay.addEventListener('click', ev => { if (ev.target === overlay) close(); });
    overlay.querySelector('.doc-versions-close').addEventListener('click', close);
    document.addEventListener('keydown', function onEsc(ev) {
        if (ev.key === 'Escape') { close(); document.removeEventListener('keydown', onEsc); }
    });

    const body = overlay.querySelector('.doc-versions-body');
    fetch('/api/documents/' + encodeURIComponent(docId) + '/versions')
        .then(res => res.json().catch(() => ({})))
        .then(data => {
            const versions = data.versions || [];
            if (!versions.length) {
                body.textContent = t('documents_no_versions');
                return;
            }
            body.innerHTML = versions.map((v, index) => `
                <div class="doc-version-row" data-version="${v.version}">
                    <span class="doc-version-number">v${v.version}</span>
                    <span class="doc-version-note">${escapeHtml(documentVersionNote(v.note))}</span>
                    <span class="doc-version-size">${formatFileSize(v.bytes || 0)}</span>
                    ${index + 1 < versions.length
                        ? `<button type="button" class="doc-version-diff" data-old="${versions[index + 1].version}" data-new="${v.version}">${escapeHtml(t('documents_version_compare'))}</button>`
                        : ''}
                </div>`).join('') + '<pre class="doc-diff" hidden></pre>';
            body.querySelectorAll('.doc-version-diff').forEach(btn => {
                btn.addEventListener('click', function() {
                    const out = body.querySelector('.doc-diff');
                    out.hidden = false;
                    out.textContent = '…';
                    const url = '/api/documents/' + encodeURIComponent(docId)
                        + '/versions/' + encodeURIComponent(this.dataset.old)
                        + '/diff/' + encodeURIComponent(this.dataset.new);
                    fetch(url).then(res => res.json().catch(() => ({}))).then(diff => {
                        if (!diff.supported) { out.textContent = t('documents_diff_unsupported'); return; }
                        out.innerHTML = String(diff.diff || '').split('\n').map(line => {
                            const cls = line.startsWith('+') ? 'add' : line.startsWith('-') ? 'del' : '';
                            return `<span class="${cls}">${escapeHtml(line)}</span>`;
                        }).join('\n');
                    }).catch(() => { out.textContent = t('documents_diff_unsupported'); });
                });
            });
        })
        .catch(() => { body.textContent = t('documents_no_versions'); });
}

function openDocumentPreview(docId, docName, highlightChunk) {
    if (!docId) return;
    // The preview is its own main-window mode; a task view must release it.
    if (typeof closeTaskView === 'function') closeTaskView(true);
    const sidebar = document.querySelector('.sessions-sidebar');
    if (sidebar) sidebar.classList.remove('panel-open');
    previewDocId = docId;
    previewDocName = docName;
    const chunkNumber = (highlightChunk === undefined || highlightChunk === null || highlightChunk === '')
        ? null : Number(highlightChunk);
    const targetChunk = chunkNumber !== null && !Number.isNaN(chunkNumber) ? chunkNumber : null;
    setPreviewMode(true, docName);
    const saveButton = document.getElementById('save-document-button');
    if (saveButton) {
        saveButton.onclick = function() {
            if (previewDocId) window.location.href = '/api/documents/' + encodeURIComponent(previewDocId);
        };
    }
    const backButton = document.getElementById('close-document-preview-button');
    if (backButton) {
        backButton.onclick = function() {
            closeDocumentPreview();
        };
    }
    const box = document.getElementById('document-preview');
    if (box) box.textContent = '…';
    fetch('/api/documents/' + encodeURIComponent(docId) + '/preview')
        .then(res => res.json().catch(() => ({})))
        .then(data => {
            if (!previewDocId || previewDocId !== docId) return; // another doc opened meanwhile
            if (!previewDocName && data.filename) {
                previewDocName = data.filename;
                setPreviewMode(true, data.filename);
            }
            renderDocumentPreview(data, targetChunk);
        })
        .catch(err => {
            if (box) box.textContent = t('document_preview_failed') + ': ' + err.message;
        });
}

function renderDocumentPreview(data, highlightChunk = null) {
    const box = document.getElementById('document-preview');
    if (!box) return;
    box.innerHTML = '';
    if (data.error) {
        box.textContent = data.error;
        return;
    }
    if (data.kind === 'text') {
        if (data.extracted) {
            const note = document.createElement('div');
            note.className = 'document-preview-note';
            note.textContent = 'ℹ️ ' + t('document_extracted_text');
            box.appendChild(note);
        }
        const pre = document.createElement('pre');
        pre.className = 'document-preview-text';
        pre.textContent = data.text || '';
        box.appendChild(pre);
    } else if (data.kind === 'pdf') {
        const content = document.createElement('div');
        content.className = 'document-preview-content';
        const docIdForText = previewDocId;
        const citedChunk = (highlightChunk === null || highlightChunk === undefined)
            ? null : Number(highlightChunk);
        const showPdf = () => {
            content.innerHTML = '';
            const openLink = document.createElement('a');
            openLink.className = 'document-preview-open';
            openLink.href = data.url;
            openLink.target = '_blank';
            openLink.rel = 'noopener';
            openLink.textContent = '↗ ' + t('document_open_pdf');
            content.appendChild(openLink);
            const pages = Number(data.pages) || 0;
            const maxPages = Number(data.max_pages) || pages;
            const mobile = typeof window.isMobileViewport === 'function' && window.isMobileViewport();
            if (mobile) {
                // Chrome for Android cannot render a PDF in an iframe (it shows
                // «This content is blocked»); the server renders page images.
                if (pages > 0) {
                    const pagesBox = document.createElement('div');
                    pagesBox.className = 'document-preview-pages';
                    const last = Math.min(pages, maxPages);
                    for (let n = 1; n <= last; n += 1) {
                        const pageImg = document.createElement('img');
                        pageImg.className = 'document-preview-page';
                        pageImg.loading = 'lazy';
                        pageImg.src = (data.page_url || '') + n;
                        pageImg.alt = (data.filename || '') + ' — ' + n;
                        pagesBox.appendChild(pageImg);
                    }
                    content.appendChild(pagesBox);
                    if (pages > last) {
                        const note = document.createElement('div');
                        note.className = 'document-preview-note';
                        note.textContent = 'ℹ️ ' + formatString(t('document_preview_pages_capped'), { n: last });
                        content.appendChild(note);
                    }
                } else {
                    const note = document.createElement('div');
                    note.className = 'document-preview-note';
                    note.textContent = t('document_preview_unavailable');
                    content.appendChild(note);
                }
            } else {
                const frame = document.createElement('iframe');
                frame.className = 'document-preview-frame';
                frame.src = data.url;
                frame.title = data.filename || '';
                content.appendChild(frame);
            }
        };
        const showText = () => {
            content.textContent = '…';
            fetch(data.text_url)
                .then(res => res.json().catch(() => ({})))
                .then(payload => {
                    if (!previewDocId || previewDocId !== docIdForText) return;
                    content.innerHTML = '';
                    if (payload.error) {
                        content.textContent = payload.error;
                        return;
                    }
                    if (!String(payload.text || '').trim() && !(Array.isArray(payload.chunks) && payload.chunks.length)) {
                        content.textContent = t('document_preview_unavailable');
                        return;
                    }
                    const note = document.createElement('div');
                    note.className = 'document-preview-note';
                    note.textContent = citedChunk !== null && !Number.isNaN(citedChunk)
                        ? 'ℹ️ ' + formatString(t('document_citation_chunk'), { n: citedChunk + 1 })
                        : 'ℹ️ ' + t('document_extracted_text');
                    content.appendChild(note);
                    const chunks = Array.isArray(payload.chunks) ? payload.chunks : [];
                    if (chunks.length) {
                        chunks.forEach(chunk => {
                            const block = document.createElement('div');
                            block.className = 'document-preview-chunk';
                            block.dataset.chunkIndex = String(chunk.index);
                            const isCited = citedChunk !== null && !Number.isNaN(citedChunk)
                                && Number(chunk.index) === citedChunk;
                            if (isCited) block.classList.add('document-citation-hit');
                            const pre = document.createElement('pre');
                            pre.className = 'document-preview-text';
                            pre.textContent = chunk.text || '';
                            block.appendChild(pre);
                            content.appendChild(block);
                        });
                        if (citedChunk !== null && !Number.isNaN(citedChunk)) {
                            setTimeout(() => {
                                const hit = content.querySelector('.document-citation-hit');
                                if (hit) hit.scrollIntoView({ block: 'center', behavior: 'smooth' });
                            }, 0);
                        }
                    } else {
                        const pre = document.createElement('pre');
                        pre.className = 'document-preview-text';
                        pre.textContent = payload.text;
                        content.appendChild(pre);
                    }
                    if (payload.truncated) {
                        const truncated = document.createElement('div');
                        truncated.className = 'document-preview-note';
                        truncated.textContent = 'ℹ️ ' + t('document_preview_truncated');
                        content.appendChild(truncated);
                    }
                })
                .catch(err => {
                    content.textContent = t('document_preview_failed') + ': ' + err.message;
                });
        };
        const startInText = citedChunk !== null && !Number.isNaN(citedChunk);
        if (data.text_url) {
            const tabs = document.createElement('div');
            tabs.className = 'document-preview-tabs';
            const pdfTab = document.createElement('button');
            pdfTab.type = 'button';
            pdfTab.className = 'document-preview-tab' + (startInText ? '' : ' active');
            pdfTab.textContent = t('document_preview_pdf');
            const textTab = document.createElement('button');
            textTab.type = 'button';
            textTab.className = 'document-preview-tab' + (startInText ? ' active' : '');
            textTab.textContent = t('document_extracted_text');
            pdfTab.addEventListener('click', () => {
                pdfTab.classList.add('active');
                textTab.classList.remove('active');
                showPdf();
            });
            textTab.addEventListener('click', () => {
                textTab.classList.add('active');
                pdfTab.classList.remove('active');
                showText();
            });
            tabs.appendChild(pdfTab);
            tabs.appendChild(textTab);
            box.appendChild(tabs);
        }
        box.appendChild(content);
        if (startInText && data.text_url) showText();
        else showPdf();
    } else if (data.kind === 'html') {
        // The panel shows the page's source; running stored HTML inside the
        // logged-in panel would be stored XSS. ▶ opens the saved file in its own
        // tab (relaxed CSP, frame-ancestors 'none'), like the chat's preview.
        const wrapper = document.createElement('div');
        wrapper.className = 'code-block-wrapper';

        const pre = document.createElement('pre');
        pre.className = 'document-preview-text';
        pre.textContent = data.text || '';
        wrapper.appendChild(pre);

        const copyButton = document.createElement('button');
        copyButton.className = 'copy-code-button';
        copyButton.innerHTML = '📋';
        copyButton.title = t('copy_code');
        copyButton.addEventListener('click', (e) => {
            e.preventDefault();
            handleCopyClick(copyButton, pre);
        });
        wrapper.appendChild(copyButton);

        if (data.url) {
            const openButton = document.createElement('button');
            openButton.className = 'open-html-button';
            openButton.innerHTML = '&#9654;';
            openButton.title = t('open_html');
            openButton.addEventListener('click', (e) => {
                e.preventDefault();
                window.open(data.url, '_blank', 'noopener');
            });
            wrapper.insertBefore(openButton, copyButton);
        }
        box.appendChild(wrapper);
    } else if (data.kind === 'binary' && data.url) {
        if (String(data.mime || '').startsWith('image/')) {
            const img = document.createElement('img');
            img.className = 'document-preview-image';
            img.src = data.url;
            img.alt = data.filename || '';
            box.appendChild(img);
        } else {
            const frame = document.createElement('iframe');
            frame.className = 'document-preview-frame';
            frame.src = data.url;
            frame.title = data.filename || '';
            box.appendChild(frame);
        }
    } else {
        box.textContent = t('document_preview_unavailable');
    }
    if (data.truncated) {
        const note = document.createElement('div');
        note.className = 'document-preview-note';
        note.textContent = 'ℹ️ ' + t('document_preview_truncated');
        box.appendChild(note);
    }
}

document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape' && previewDocId) closeDocumentPreview();
});

function attachDocumentDragAndDrop() {
    document.removeEventListener('dragstart', onDocumentDragStart);
    document.removeEventListener('dragend', onDocumentDragEnd);
    document.removeEventListener('dragover', onDocumentDragOver);
    document.removeEventListener('drop', onDocumentDrop);
    document.addEventListener('dragstart', onDocumentDragStart);
    document.addEventListener('dragend', onDocumentDragEnd);
    document.addEventListener('dragover', onDocumentDragOver);
    document.addEventListener('drop', onDocumentDrop);
}

function onDocumentDragStart(e) {
    const item = e.target.closest('.document-item');
    if (!item) return;
    draggedDocId = item.dataset.documentId;
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', draggedDocId);
}

function onDocumentDragEnd() {
    draggedDocId = null;
    document.querySelectorAll('.document-folder-header.drag-over').forEach(el => el.classList.remove('drag-over'));
}

function onDocumentDragOver(e) {
    if (!draggedDocId) return;
    const header = e.target.closest('.document-folder-header');
    if (!header) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    header.classList.add('drag-over');
}

function onDocumentDrop(e) {
    if (!e.target.closest('.document-folder-header')) return;
    const header = e.target.closest('.document-folder-header');
    header.classList.remove('drag-over');
    e.preventDefault();
    if (draggedDocId) {
        setDocFolder(draggedDocId, header.dataset.folderId);
    }
}

// True while the "Deep analysis" toggle is on: checkboxes then drive the
// RLM selection instead of the document-move selection.
function isRlmMode() {
    const toggle = document.getElementById('rlm-toggle');
    return !!(toggle && toggle.checked);
}

// Mark/unmark every rendered document according to the RLM selection set.
// The highlight is shown only while the "Deep analysis" toggle is on, so a
// cleared selection or an off toggle can never leave a stale green tint.
function applyRlmMarkers() {
    document.querySelectorAll('.document-item').forEach(item => {
        const id = item.dataset.documentId;
        const selected = rlmSelectedDocs.has(id);
        const show = isRlmMode() && selected;
        item.classList.toggle('rlm-selected', show);
        const marker = item.querySelector('.rlm-marker');
        if (marker) marker.textContent = show ? ' ✓' : '';
    });
}

// Pick a document with the single checkbox set. The pick is mirrored into the
// deep-analysis set in EVERY mode, so the analysis corpus always equals the
// visible checkbox selection and cannot drift apart from it.
function setDocChecked(docId, checked) {
    if (checked) {
        selectedDocIds.add(docId);
        rlmSelectedDocs.add(docId);
    } else {
        selectedDocIds.delete(docId);
        rlmSelectedDocs.delete(docId);
    }
    applyRlmMarkers();
    updateRlmToggleCount();
    if (typeof window.renderCorpusChip === 'function') window.renderCorpusChip();
}

// The corpus chip: how many documents are ticked and, when the ticked set is
// exactly whole folders (one or more), which groups those are.
window.getCorpusSummary = function() {
    const count = rlmSelectedDocs.size;
    const groups = [];
    if (count > 0) {
        const byGroup = {};
        Object.values(documentsData).forEach(doc => {
            const key = doc.folder_id || ROOT_GROUP;
            (byGroup[key] = byGroup[key] || []).push(doc.id);
        });
        Object.keys(byGroup).forEach(key => {
            const ids = byGroup[key];
            if (ids.length && ids.every(id => rlmSelectedDocs.has(id))) {
                const name = key === ROOT_GROUP ? t('Unfiled') : (foldersData[key] ? foldersData[key].name : key);
                groups.push({ key: key, name: name, size: ids.length });
            }
        });
    }
    const grouped = groups.reduce((total, group) => total + group.size, 0);
    return {
        count: count,
        groups: grouped === count ? groups.map(group => group.name) : [],
    };
};

// Bulk selection used by the scope popover: tick every document of the chosen
// folders (plus the root when asked) uploaded inside the date range. The
// selection is a snapshot of document ids; a document added to the folder
// later is not included until the filter is applied again.
window.getSelectedDocIds = function() {
    return Array.from(rlmSelectedDocs);
};

// Replace the whole corpus with an explicit id set. The scope popover uses it
// for live folder/date edits: the Documents checkboxes, the bulk bar and the
// chip all follow immediately, with no «Apply» step.
window.setCorpusSelection = function(ids) {
    const wanted = new Set((ids || []).map(String));
    clearDocumentSelection();
    // Ids come from the scope's own /api/documents payload; the Documents
    // panel may not have rendered yet, so do not require documentsData.
    wanted.forEach(id => setDocChecked(id, true));
    document.querySelectorAll('.doc-check[data-document-id]').forEach(box => {
        box.checked = rlmSelectedDocs.has(box.dataset.documentId);
    });
    updateBulkBar();
    updateFolderCheckboxes();
    if (typeof window.renderCorpusChip === 'function') window.renderCorpusChip();
    return rlmSelectedDocs.size;
};

window.clearCorpusFilter = function() {
    clearDocumentSelection();
    if (typeof window.renderCorpusChip === 'function') window.renderCorpusChip();
};

// When the toggle is switched on, the current checkbox selection becomes the
// deep-analysis corpus (previously-selected RLM docs are not dropped).
function syncRlmFromSelection() {
    rlmSelectedDocs = new Set(selectedDocIds);
    applyRlmMarkers();
    updateRlmToggleCount();
    if (typeof window.renderCorpusChip === 'function') window.renderCorpusChip();
}

// Delete every selected document. Confirms with the count and total size,
// then issues one DELETE per id and reloads the list once all settle.
function deleteSelectedDocuments() {
    const ids = Array.from(selectedDocIds);
    if (ids.length === 0) return;
    let totalSize = 0;
    ids.forEach(id => {
        const doc = documentsData[id];
        if (doc && doc.file_size) totalSize += doc.file_size;
    });
    const confirmMessage = formatString(t('delete_selected_confirm'), { count: ids.length, size: formatFileSize(totalSize) });
    if (!confirm(confirmMessage)) return;

    let failures = 0;
    let done = 0;
    ids.forEach(id => {
        fetchWithCSRF(`/api/documents/${id}`, { method: 'DELETE' })
            .then(res => res.json())
            .then(data => {
                if (data.status !== 'ok') failures++;
            })
            .catch(() => failures++)
            .finally(() => {
                done++;
                if (done === ids.length) {
                    clearDocumentSelection();
                    loadDocuments(false);
                    if (failures > 0) {
                        alert(t('error') + ': ' + t('delete_selected_failure'));
                    }
                }
            });
    });
}

function deleteDocument(docId, docName) {
    const confirmMessage = formatString(t('delete_document_confirm'), {
        filename: docName
    });
    if (!confirm(confirmMessage)) return;

    fetchWithCSRF(`/api/documents/${docId}`, { method: 'DELETE' })
        .then(res => res.json())
        .then(data => {
            if (data.status === 'ok') {
                delete documentsData[docId];
                const docItem = document.querySelector(`.document-item[data-document-id="${docId}"]`);
                if (docItem) docItem.remove();
                const documentsCount = document.querySelectorAll('.document-item').length;
                document.getElementById('documents-count').textContent = documentsCount;
            } else {
                alert(t('error') + ': ' + (data.error || t('unknown_error')));
            }
        })
        .catch(err => alert(t('error') + ': ' + err.message));
}

// What the picker offers. The server validates for real (extension plus magic
// bytes); this list only spares the user from picking a file that is refused.
const DOCUMENT_ACCEPT = [
    '.pdf', '.doc', '.docx', '.txt', '.md', '.markdown', '.html', '.htm', '.odt', '.rtf',
    '.csv', '.json', '.epub', '.xlsx', '.xls', '.pptx', '.fb2', '.xml',
    '.yaml', '.yml', '.toml', '.ini', '.cfg', '.log', '.eml', 'image/*'
].join(',');

// The server states why it refused an upload: quota, size cap, unsupported
// format, an unreadable or password-protected file, the folder limit. Dropping
// that reason left every refusal reading as the same generic sentence. Its text
// already carries the warning marker, which turns into a stutter inside an
// alert that has just named the failure.
function uploadReason(message) {
    const text = typeof message === 'string' ? message.replace(/^\s*⚠️\s*/, '').trim() : '';
    return text || t('unknown_error');
}

// Upload files one after another: a bulk pick must not open N parallel requests
// that each re-read the quota, and the list reloads once at the end.
function uploadDocuments(files, folderId) {
    const queue = Array.from(files || []);
    if (!queue.length) return;
    const button = document.getElementById('new-document-button');
    const original = button ? button.textContent : '';
    const total = queue.length;
    let done = 0;
    const failed = [];

    const next = () => {
        const file = queue.shift();
        if (!file) {
            if (button && original) button.textContent = original;
            loadDocuments();
            if (failed.length) {
                alert(t('error') + ': ' + t('document_upload_failed') + '\n' + failed.join('\n'));
            }
            return;
        }
        if (button) button.textContent = (done + 1) + '/' + total;

        // Names are first come, first served: when the assistant already wrote a document
        // with this name, the uploader is asked for another one instead of getting a
        // silently suffixed copy.
        const send = (uploadFile) => {
            const formData = new FormData();
            formData.append('file', uploadFile);
            if (folderId) formData.append('folder_id', folderId);
            return fetchWithCSRF('/api/documents/upload', { method: 'POST', body: formData });
        };
        checkUploadName(file.name, file).then(renamed => send(renamed || file))
            .then(res => res.json())
            .then(data => {
                if (data.status !== 'ok') failed.push(file.name + ': ' + uploadReason(data.error));
            })
            .catch(() => failed.push(file.name + ': ' + t('unknown_error')))
            .finally(() => {
                done++;
                next();
            });
    };
    next();
}


// Ask the server whether the assistant already holds this name; offer a rename if so.
async function checkUploadName(name, file) {
    try {
        const response = await fetchWithCSRF('/api/documents/check-name', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ filename: name })
        });
        if (response.status !== 409) return null;
        const payload = await response.json();
        // The name is taken; the server answered with a free one. Take it instead of
        // asking: this panel has its own dialogs, and a native prompt here was the one
        // place that bypassed them.
        const chosen = String(payload.suggested || '').trim();
        if (!chosen || chosen === name) return null;
        return new File([file], chosen, { type: file.type });
    } catch (err) {
        return null;
    }
}

// Open the file picker and upload into the chosen folder (null = root).
function openFilePickerForFolder(folderId) {
    const fileInput = document.createElement('input');
    fileInput.type = 'file';
    fileInput.multiple = true;
    fileInput.accept = DOCUMENT_ACCEPT;
    fileInput.onchange = function(e) {
        uploadDocuments(e.target.files, folderId);
    };
    fileInput.click();
}

function initDocumentsView() {
    // Load saved view preference
    const login = window.CURRENT_USER_LOGIN;
    if (login) {
        const savedView = localStorage.getItem(`current_view_${login}`);
        if (savedView && ['sessions', 'documents', 'tasks'].includes(savedView)) {
            currentView = savedView;
        }
    }

    // Set up tab click handlers
    document.querySelectorAll('.header-tab').forEach(tab => {
        tab.addEventListener('click', function() {
            switchView(this.dataset.view);
        });
    });

    // Set up new document button (opens the folder-target menu when folders exist)
    const newDocBtn = document.getElementById('new-document-button');
    if (newDocBtn) {
        newDocBtn.addEventListener('click', function(e) {
            e.stopPropagation();
            if (Object.keys(foldersData).length === 0) {
                openFilePickerForFolder(null);
                return;
            }
            showFolderPicker(e.currentTarget, function(folderId) {
                openFilePickerForFolder(folderId);
            });
        });
    }

    // Set up new folder button
    const addFolderBtn = document.getElementById('add-folder-button');
    if (addFolderBtn) {
        addFolderBtn.addEventListener('click', function(e) {
            e.stopPropagation();
            createFolder();
        });
    }

    // Folder name dialog wiring (create/rename)
    const folderNameModal = document.getElementById('folder-name-modal');
    if (folderNameModal) {
        folderNameModal.querySelectorAll('[data-folder-name-close]').forEach(el => {
            el.addEventListener('click', closeFolderNameDialog);
        });
        const cancelBtn = document.getElementById('folder-name-cancel');
        if (cancelBtn) {
            cancelBtn.textContent = t('cancel');
            cancelBtn.addEventListener('click', closeFolderNameDialog);
        }
        const submitBtn = document.getElementById('folder-name-submit');
        if (submitBtn) {
            submitBtn.addEventListener('click', submitFolderNameDialog);
        }
    }

    // "Deep analysis" toggle: switching it on turns the current checkbox
    // selection into the RLM corpus; switching it off immediately clears the
    // green highlight and the count (the corpus is re-derived on re-enable).
    const rlmToggleEl = document.getElementById('rlm-toggle');
    if (rlmToggleEl) {
        rlmToggleEl.addEventListener('change', function() {
            if (rlmToggleEl.checked) {
                syncRlmFromSelection();
            } else {
                // The tool changes, the corpus does not: the ticked documents
                // keep scoping chat RAG and tasks when deep analysis is off.
                applyRlmMarkers();
                updateRlmToggleCount();
                updateBulkBar();
            }
            if (typeof window.renderCorpusChip === 'function') window.renderCorpusChip();
        });
    }

    // Apply the initial view (synchronizes UI with currentView)
    applyCurrentView();
}
