// app/static/js/chat-init.js
// Main chat initialization and send message logic
const originalLoadMessages = loadMessages;
const originalDisplayMessage = displayMessage;

// ===== Multi-attachment helpers =====
// attachedFiles[] carries every attachment except the legacy single-slot pair
// (one image + optional voice blob). Images and audio may be many — up to
// MAX_CHAT_IMAGES queued files and MAX_CHAT_AUDIO audio items in total (a
// recorded voice counts as one audio item); a document stays single.
const MAX_CHAT_IMAGES = window.FLAI_MAX_CHAT_IMAGES || 4;
const MAX_CHAT_AUDIO = window.FLAI_MAX_CHAT_AUDIO || 4;
// A clip above this goes up in 8 MB pieces (/api/uploads/*), because one request
// body cannot carry a phone video. The server stores only the re-encoded copy.
const CHUNKED_UPLOAD_THRESHOLD = 24 * 1024 * 1024;

function isClipFile(file) {
    if (!file) return false;
    if (String(file.type || '').startsWith('video/')) return true;
    return /\.(mp4|m4v|mov|mkv|avi|mpg|mpeg|3gp|ts|flv|wmv|webm)$/i.test(String(file.name || ''));
}

async function uploadClipInChunks(file, onProgress) {
    const startResponse = await fetchWithCSRF('/api/uploads/init', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: file.name, size: file.size, type: file.type || 'video/mp4' })
    });
    const start = await startResponse.json();
    if (!startResponse.ok) {
        throw new Error(start.error || t('unknown_error'));
    }
    const chunkSize = start.chunk_size || 8 * 1024 * 1024;
    const pieces = Math.max(1, Math.ceil(file.size / chunkSize));
    for (let index = 0; index < pieces; index++) {
        const piece = file.slice(index * chunkSize, Math.min(file.size, (index + 1) * chunkSize));
        const response = await fetchWithCSRF(
            '/api/uploads/' + encodeURIComponent(start.upload_id) + '/chunk?index=' + index,
            { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: piece }
        );
        if (!response.ok) {
            const body = await response.json().catch(() => ({}));
            // A refused piece leaves the whole upload useless: drop it.
            fetchWithCSRF('/api/uploads/' + encodeURIComponent(start.upload_id), { method: 'DELETE' }).catch(() => {});
            throw new Error(body.error || t('unknown_error'));
        }
        if (onProgress) onProgress(Math.round(((index + 1) / pieces) * 100));
    }
    return start.upload_id;
}

// ===== Session expiry =====
// The Flask session lives 8 hours and refreshes on every request, so an idle
// tab can lose it while a message is being typed. The chat asks /api/session
// every minute and on tab focus: on 401 the typed text is kept in
// sessionStorage, the browser leaves for the login page immediately, and the
// text comes back after signing in. Before this, the expiry was discovered only
// when Send was pressed, and the composed message was lost with it.
const SESSION_CHECK_MS = 60000;
const SESSION_FOCUS_CHECK_MIN_MS = 10000;
const EXPIRED_DRAFT_KEY = 'flai:expired-draft';

function saveDraftForLogin() {
    const input = document.getElementById('message-input');
    if (input && input.value && input.value.trim()) {
        try {
            sessionStorage.setItem(EXPIRED_DRAFT_KEY, input.value);
        } catch (e) {
            dwarn('Could not keep the draft across the login redirect:', e);
        }
    }
}

let leavingForLogin = false;

function leaveForLogin() {
    if (leavingForLogin) return;
    leavingForLogin = true;
    saveDraftForLogin();
    window.location.href = '/login?expired=1';
}

function restoreDraftAfterLogin() {
    let draft = null;
    try {
        draft = sessionStorage.getItem(EXPIRED_DRAFT_KEY);
    } catch (e) {
        return;
    }
    if (!draft) return;
    const input = document.getElementById('message-input');
    if (!input) return;
    input.value = draft;
    input.dispatchEvent(new Event('input'));
    input.focus();
    try {
        sessionStorage.removeItem(EXPIRED_DRAFT_KEY);
    } catch (e) {
        /* storage unavailable: the text is already in the input */
    }
}

let lastSessionCheckAt = 0;

function checkSessionAlive() {
    lastSessionCheckAt = Date.now();
    return fetch('/api/session', { credentials: 'same-origin', cache: 'no-store' })
        .then(function (response) {
            if (response.status === 401) {
                leaveForLogin();
                return false;
            }
            return true;
        })
        .catch(function () {
            // Offline or a transient failure is not an expiry; the next tick retries.
            return true;
        });
}

function checkSessionOnReturn() {
    if (Date.now() - lastSessionCheckAt < SESSION_FOCUS_CHECK_MIN_MS) return;
    checkSessionAlive();
}

document.addEventListener('DOMContentLoaded', function () {
    setTimeout(restoreDraftAfterLogin, 500);
    checkSessionAlive();
    setInterval(checkSessionAlive, SESSION_CHECK_MS);
    document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'visible') checkSessionAlive();
    });
    // Timers are frozen while the device sleeps and a bfcache restore does not
    // fire DOMContentLoaded. Check as soon as the page becomes active again so
    // the user does not type into a dead chat.
    window.addEventListener('focus', checkSessionOnReturn);
    window.addEventListener('pageshow', function (event) {
        if (event.persisted) checkSessionAlive();
    });
    window.addEventListener('online', function () {
        checkSessionAlive();
    });
    const messageInput = document.getElementById('message-input');
    if (messageInput) messageInput.addEventListener('focus', checkSessionOnReturn);
});

function isImageFile(f) {
    return !!f && !!f.type && f.type.startsWith('image/');
}

function isAudioTypeFile(f) {
    return !!f && !!f.type && f.type.startsWith('audio/');
}

// The browser reports a .webm (or .ogg) picked from disk as video/*, even when the
// file carries only a microphone track — measured 2026-11-26: the upload arrived as
// video/webm, and the server stored it as audio/webm. The optimistic message must
// classify the attachment the same way the server does, otherwise the first render
// builds a player a reload replaces with another. Only a browser recording is a
// voice note here: a video-first extension (mp4, mov, mkv, avi ...) is a CLIP even
// when the browser labels it audio/mp4 — the server has treated it as one since the
// lone-clip demotion was removed (measured 2026-12-14: a .mp4 drew an <audio> player
// until the page was reloaded, because this list still demoted it).
const AUDIO_CONTAINER_EXTENSIONS = ['webm', 'ogg', 'oga', 'm4a'];

function displayFileType(file) {
    const type = (file && file.type) || '';
    if (!type.startsWith('video/')) return type;
    const name = (file && file.name) || '';
    const dot = name.lastIndexOf('.');
    const ext = dot === -1 ? '' : name.slice(dot + 1).toLowerCase();
    return AUDIO_CONTAINER_EXTENSIONS.includes(ext) ? 'audio/' + type.split('/')[1] : type;
}

function isDocumentFile(f) {
    return !!f && !isImageFile(f) && !isAudioTypeFile(f);
}

function docEmoji(f) {
    if (!f) return '📄';
    if (isAudioTypeFile(f)) return '🎵';
    if (isDocumentFile(f)) return '📄';
    return '📄';
}

function renderAttachmentChips() {
    const container = document.getElementById('file-preview-container');
    if (!container) return;
    container.innerHTML = '';
    const total = attachedFiles.length + (attachedFile ? 1 : 0);
    if (total === 0) {
        container.classList.add('hidden');
        return;
    }
    container.classList.remove('hidden');

    const makeChip = (f, isLegacy) => {
        const chip = document.createElement('div');
        chip.className = 'attachment-chip' + (isImageFile(f) ? ' attachment-chip-image' : '');
        if (isImageFile(f)) {
            const img = document.createElement('img');
            img.className = 'attachment-chip-thumb';
            img.alt = f.name || 'image';
            if (f._thumbDataUrl) {
                img.src = f._thumbDataUrl;
            } else {
                img.src = URL.createObjectURL(f);
                img.onload = function () {
                    // Downscale the preview to the chip height to keep memory sane
                    try {
                        const canvas = document.createElement('canvas');
                        const scale = 40 / Math.max(this.naturalHeight || 1, 1);
                        canvas.width = Math.max(1, Math.round((this.naturalWidth || 1) * scale));
                        canvas.height = 40;
                        canvas.getContext('2d').drawImage(this, 0, 0, canvas.width, canvas.height);
                        f._thumbDataUrl = canvas.toDataURL('image/jpeg', 0.7);
                        img.src = f._thumbDataUrl;
                    } catch (e) { /* keep object URL */ }
                };
            }
            chip.appendChild(img);
        } else {
            const icon = document.createElement('span');
            icon.className = 'attachment-chip-icon';
            icon.textContent = docEmoji(f);
            chip.appendChild(icon);
        }
        const name = document.createElement('span');
        name.className = 'attachment-chip-name';
        name.textContent = f.name || t('image');
        chip.appendChild(name);
        const size = document.createElement('span');
        size.className = 'attachment-chip-size';
        size.textContent = formatFileSize(f.size || 0);
        chip.appendChild(size);
        const remove = document.createElement('button');
        remove.className = 'attachment-chip-remove';
        remove.textContent = '✕';
        remove.title = t('remove_file');
        remove.addEventListener('click', function (e) {
            e.stopPropagation();
            if (isLegacy) {
                attachedFile = null;
                document.getElementById('file-input').value = '';
            } else {
                const idx = attachedFiles.indexOf(f);
                if (idx >= 0) attachedFiles.splice(idx, 1);
            }
            renderAttachmentChips();
        });
        chip.appendChild(remove);
        return chip;
    };

    if (attachedFile) container.appendChild(makeChip(attachedFile, true));
    attachedFiles.forEach((f) => container.appendChild(makeChip(f, false)));
}

function addAttachedFile(file) {
    if (!file) return;
    if (attachedFiles.length >= MAX_CHAT_IMAGES) {
        showAttachmentToast(t('max_images_reached').replace('{max}', String(MAX_CHAT_IMAGES)));
        return;
    }
    // Audio items are capped separately and a recorded voice counts as one:
    // 1 voice + 3 audio files, or 4 audio files.
    if (isAudioTypeFile(file) && audioAttachmentCount() + (hasRecordedVoice() ? 1 : 0) >= MAX_CHAT_AUDIO) {
        showAttachmentToast(t('max_audio_reached').replace('{max}', String(MAX_CHAT_AUDIO)));
        return;
    }
    attachedFiles.push(file);
    renderAttachmentChips();
}

// Toast when the page provides one, alert otherwise.
function showAttachmentToast(message) {
    if (typeof showToast === 'function') {
        showToast(message);
    } else {
        alert(message);
    }
}

// Audio files already queued (the multi queue plus the legacy single slot).
function audioAttachmentCount() {
    let count = (typeof attachedFiles !== 'undefined' ? attachedFiles : []).filter(isAudioTypeFile).length;
    if (typeof attachedFile !== 'undefined' && attachedFile && isAudioTypeFile(attachedFile)) count += 1;
    return count;
}

// A recorded voice is the fourth audio item when three files are attached.
function hasRecordedVoice() {
    return (
        (typeof attachedVoiceBlob !== 'undefined' && !!attachedVoiceBlob) ||
        (typeof isVoiceRecorded !== 'undefined' && !!isVoiceRecorded)
    );
}

function clearAllAttachments() {
    attachedFiles = [];
    attachedFile = null;
    const input = document.getElementById('file-input');
    if (input) input.value = '';
    renderAttachmentChips();
}

// The corpus is the Documents-panel selection. It lives in the chat-documents
// state, so a folder picked from the scope popover counts even when the
// Documents panel has never been opened. Sending it as doc_ids makes the chat
// RAG use the same snapshot as deep analysis and tasks.
function corpusDocIds() {
    return (typeof window.getSelectedDocIds === 'function') ? window.getSelectedDocIds() : [];
}

// Attached documents join the corpus: save them as full user documents first
// (Documents parity, same as tasks), then pass their ids to the RLM request.
async function uploadCorpusDocuments(files) {
    const ids = [];
    for (const file of files) {
        const formData = new FormData();
        formData.append('file', file);
        const response = await fetchWithCSRF('/api/documents/upload', { method: 'POST', body: formData });
        const payload = await response.json().catch(() => ({}));
        if (!response.ok || payload.status !== 'ok' || !payload.id) {
            throw new Error(payload.error || t('document_upload_failed'));
        }
        ids.push(payload.id);
    }
    return ids;
}

// RLM deep-analysis submit: branches off the normal send flow when the
// "Deep analysis" toggle is checked. Question text comes from the shared
// message input; documents are the shared corpus picked in the Documents panel
// or the scope popover (chat-documents.js). An attached image is sent along and
// the backend describes it with the multimodal model, then treats the
// description as one of the corpus documents.
async function sendRlmAnalysis(questionOverride) {
    const sendButton = document.getElementById('send-button');
    const input = document.getElementById('message-input');
    // Voice-triggered deep analysis passes the transcribed text explicitly;
    // otherwise the question comes from the shared message input.
    const question = (questionOverride !== undefined && questionOverride !== null)
        ? String(questionOverride).trim()
        : input.value.trim();
    const docIds = corpusDocIds();
    // Multi-image deep analysis: every attached image goes into the corpus.
    // The legacy single slot (voice+image combo) is included too.
    const rlmImages = [...attachedFiles.filter(isImageFile)];
    if (attachedFile && attachedFile.type && attachedFile.type.startsWith('image/')) {
        rlmImages.push(attachedFile);
    }
    // A voice request with an attached image cleared the attachment during the
    // normal voice send flow; the image captured when the voice was queued
    // lives in rlmAwaitingVoiceImage until the transcription triggers RLM.
    if (window.rlmAwaitingVoiceImage && !rlmImages.includes(window.rlmAwaitingVoiceImage)) {
        rlmImages.push(window.rlmAwaitingVoiceImage);
    }

    const unlockSendButton = () => {
        if (sendButton) {
            sendButton.disabled = false;
            sendButton.innerHTML = t('send');
        }
        isSending = false;
    };

    const clearPreparedMessage = () => {
        input.value = '';
        clearAllAttachments();
        window.rlmAwaitingVoiceImage = null;
    };

    if (isSending) return;
    isSending = true;
    sendButton.disabled = true;
    sendButton.innerHTML = '⏳ ' + t('sending');

    const timestamp = new Date().toISOString();

    try {
        // Read every attached image as base64 for the optimistic render and
        // the files[] upload.
        const imagePayloads = [];
        for (const img of rlmImages) {
            const fileData = await new Promise((resolve, reject) => {
                const reader = new FileReader();
                reader.onload = () => resolve(reader.result.split(',')[1] || '');
                reader.onerror = reject;
                reader.readAsDataURL(img);
            });
            imagePayloads.push({ data: fileData, type: img.type, name: img.name });
        }
        const first = imagePayloads[0] || null;

        // Render the question (+ attached images) immediately, before the
        // upload round trip. Progress events (e.g. "Deep analysis: phase 1")
        // can arrive while the request is still in flight; if the user message
        // were appended afterwards the status would end up above the image.
        // This mirrors the normal send flow, which renders optimistically too.
        const userContent = [{ type: 'text', text: question }];
        for (const p of imagePayloads) {
            userContent.push({ type: 'image', file_data: p.data, file_type: p.type, file_name: p.name });
        }
        const optimisticMessage = originalDisplayMessage(
            'user', JSON.stringify(userContent),
            first ? first.data : null, first ? first.type : null, first ? first.name : null, null, timestamp
        );
        if (optimisticMessage) {
            optimisticMessage.dataset.tempId = `temp-${timestamp}`;
            optimisticMessage.dataset.sessionId = currentSessionId;
        }
        lastMessageTimestamp = timestamp;

        // Set the session title from the first user message (mirrors the normal
        // send flow). A resize notice saved by the backend is not a user
        // message, so count user messages only.
        const userMessageCount = document.querySelectorAll('.user-message').length;
        if (userMessageCount === 1 && question) {
            const newTitle = question.slice(0, 40) + (question.length > 40 ? '...' : '');
            if (typeof updateSessionTitle === 'function') updateSessionTitle(currentSessionId, newTitle);
        }

        const rlmDocs = [...attachedFiles.filter(isDocumentFile)];
        if (attachedFile && isDocumentFile(attachedFile)) rlmDocs.unshift(attachedFile);
        const uploadedIds = rlmDocs.length ? await uploadCorpusDocuments(rlmDocs) : [];
        const corpusIds = [...new Set([...docIds, ...uploadedIds])];

        const formData = new FormData();
        formData.append('session_id', currentSessionId);
        formData.append('doc_ids', JSON.stringify(corpusIds));
        formData.append('text', question);
        for (const p of imagePayloads) {
            formData.append('files', new Blob(
                [Uint8Array.from(atob(p.data), (c) => c.charCodeAt(0))], { type: p.type }
            ), p.name || 'image');
        }

        const response = await fetchWithCSRF('/api/rlm/analyze', {
            method: 'POST',
            body: formData
        });

        const contentType = response.headers.get('content-type');
        if (!contentType || !contentType.includes('application/json')) {
            originalDisplayMessage('assistant', t('server_error_invalid_response'), null, null, null, null,
                new Date().toISOString(), 0, 'system');
            unlockSendButton();
            return;
        }

        const data = await response.json();

        if (!response.ok) {
            originalDisplayMessage('assistant', data.error || t('unknown_error'), null, null, null, null,
                new Date().toISOString(), 0, 'system');
            unlockSendButton();
            return;
        }

        if (data.user_message_id) {
            const optimisticMessage = document.querySelector(
                `.user-message[data-temp-id="temp-${timestamp}"]`
            );
            if (optimisticMessage) {
                delete optimisticMessage.dataset.tempId;
                optimisticMessage.dataset.messageId = data.user_message_id;
                displayedMessageIds.add(data.user_message_id);
            }
        }

        // The resize notice is rendered after the user message it belongs to.
        if (data.resize_notice) {
            const noticeMsgId = data.resize_notice_id || ('resize-' + timestamp);
            originalDisplayMessage('assistant', data.resize_notice, null, null, null, null,
                new Date().toISOString(), 0, 'system', null, null, null, null, noticeMsgId);
            if (data.resize_notice_id) displayedMessageIds.add(data.resize_notice_id);
        }

        trackPendingRequest(data.task_id, currentSessionId);
        sessionQueueInfo[currentSessionId] = {
            processing: false,
            queued: 1,
            queue_position: data.position ?? 0,
            has_transcribing: false
        };
        updateSessionsListFromData();
        window.updateStatusCounter();
        if (typeof fetchQueueStatus === 'function') fetchQueueStatus();

        clearPreparedMessage();
        if (uploadedIds.length && typeof loadDocuments === 'function') loadDocuments();
    } catch (err) {
        console.error('RLM analysis error:', err);
        if (!window.IS_RELOADING) originalDisplayMessage('assistant', '⚠️ ' + t('error') + ': ' + err.message, null, null, null, null,
            new Date().toISOString(), 0, 'system');
        if (typeof clearSessionQueue === 'function') clearSessionQueue(currentSessionId);
    } finally {
        unlockSendButton();
    }
}

async function sendMessage() {
    // FIX: Always reset isSending flag at the start
    if (isSending) {
        dlog('Send already in progress, ignoring duplicate');
        return;
    }
    // The wake-up checks can lose the race against a fast click on Send; verify
    // before the optimistic bubble is painted or the draft is cleared. On
    // expiry leaveForLogin() keeps the typed text and opens the login page.
    if (!(await checkSessionAlive())) return;
    // Tasks tab owns the main window: a task conversation routes the input
    // to the task flow; the empty state has no input at all (read-only).
    if (typeof window.isTaskViewActive === 'function' && window.isTaskViewActive()) {
        if (window.currentTaskId && typeof window.sendTaskInput === 'function') {
            window.sendTaskInput();
        }
        return;
    }
    const rlmToggle = document.getElementById('rlm-toggle');
    if (rlmToggle && rlmToggle.checked) {
        const docIds = corpusDocIds();
        const messageInput = document.getElementById('message-input');
        // A pending voice query counts as a question: the transcribed text
        // arrives asynchronously after STT. Without this check, a voice request
        // with the RLM toggle ON was treated as "no question" and the toggle
        // got un-checked before the transcription delivered the text.
        const hasText = messageInput && messageInput.value.trim().length > 0;
        const hasVoice = !!(attachedVoiceBlob || isVoiceRecorded
            || (attachedFile && attachedFile.type && attachedFile.type.startsWith('audio/')));
        const hasQuestion = hasText || hasVoice;
        const hasImage = attachedFiles.some(isImageFile)
            || !!(attachedFile && attachedFile.type && attachedFile.type.startsWith('image/'));
        const hasDocs = attachedFiles.some(isDocumentFile);
        const hasCorpus = docIds.length > 0 || hasImage || hasDocs;
        if (!hasCorpus) {
            // Deep analysis needs a corpus. Refuse the send instead of silently
            // un-checking the toggle and turning the request into an ordinary
            // chat: the user then gets a plain answer without knowing that the
            // analysis never ran.
            alert(t('rlm_needs_documents'));
            return;
        }
        if (hasQuestion) {
            if (hasText) {
                sendRlmAnalysis();
                return;
            }
            // Voice-only question: keep the toggle ON and wait for the
            // transcription to deliver the question text. The RLM request is
            // started by handleTranscriptionResult() once the flag is set, so
            // fall through to the normal voice send flow without un-checking.
            window.rlmAwaitingVoice = true;
            // The image may sit in the legacy single slot (voice in multi is
            // impossible: voice never enters the multi queue) OR the image is
            // in the multi queue while the voice holds the legacy slot.
            const firstMultiImage = attachedFiles.find(isImageFile) || null;
            const legacyImage = (attachedFile && attachedFile.type && attachedFile.type.startsWith('image/'))
                ? attachedFile : null;
            window.rlmAwaitingVoiceImage = legacyImage || firstMultiImage;
        }
    }

    isSending = true;
    
    const input = document.getElementById('message-input');
    const text = input.value.trim();
    const sendButton = document.getElementById('send-button');
    
    if (!text && !attachedFile && attachedFiles.length === 0) {
        isSending = false;
        alert(t('enter_message_or_file'));
        return;
    }
    
    // Lock button immediately
    sendButton.disabled = true;
    sendButton.innerHTML = '⏳ ' + t('sending');

    // Immediately show hourglass in session list (task goes to queue, not processing)
    // queue_position is 0 — real position is unknown until the server responds,
    // so UI shows ⏳ without a number (avoids duplicate "1"/"999" across sessions).
    sessionQueueInfo[currentSessionId] = {
        processing: false,
        queued: 1,
        queue_position: 0,
        has_transcribing: false
    };
    // Register an optimistic pending request BEFORE the network roundtrip.
    // Without this, fetchQueueStatus() (e.g. from SSE reconnect or
    // visibilitychange) could clobber the hourglass because pendingRequestIds
    // wouldn't yet know about the request. The temp ID is not persisted to
    // sessionStorage — only the real server-assigned request_id is.
    const tempRequestId = 'temp-' + (typeof crypto !== 'undefined' && crypto.randomUUID
        ? crypto.randomUUID()
        : Date.now() + '-' + Math.random().toString(36).slice(2));
    trackPendingRequest(tempRequestId, currentSessionId, false);
    window._activeSendTempId = tempRequestId;
    window._lastSessionsJson = null;
    if (typeof updateSessionsListFromData === 'function') updateSessionsListFromData();
    
    const messageCount = document.querySelectorAll('.user-message').length;
    if (messageCount === 0) {
        let newTitle = text ? text.slice(0, 40) + (text.length > 40 ? '...' : '') : '';
        if (!newTitle && attachedFile) {
            newTitle = attachedFile.name.slice(0, 40) + (attachedFile.name.length > 40 ? '...' : '');
        }
        if (!newTitle && attachedFiles.length > 0 && attachedFiles[0].name) {
            newTitle = attachedFiles[0].name.slice(0, 40) + (attachedFiles[0].name.length > 40 ? '...' : '');
        }
        if (newTitle) {
            updateSessionTitle(currentSessionId, newTitle);
            fetchWithCSRF('/api/sessions/' + currentSessionId + '/update-title', {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({title: newTitle})
            }).catch(err => console.error('Error updating title:', err));
        }
    }
    
    const now = new Date();
    const timestamp = now.toISOString();
    
    const userContent = [];
    if (text) userContent.push({"type": "text", "text": text});
    
    let fileData = null, fileType = null, fileName = null, filePath = null;
    const tempAttachedFile = attachedFile;
    const tempText = text;
    // Multi-attachment snapshot: everything except the legacy single slot.
    const tempFiles = attachedFiles.slice();
    // FIX: Determine if audio file early to control button unlock behavior
    const isAudioFile = (tempAttachedFile && tempAttachedFile.type && tempAttachedFile.type.startsWith('audio/'))
        || tempFiles.some(isAudioTypeFile);

    // Read the multi-queue attachments so the optimistic message shows them
    // right away. Images travel as base64; a clip (or any other file) is a blob
    // URL over the File itself — a phone video is gigabytes and must not be
    // read into memory just to paint it. Previously everything except images
    // was skipped, and the user saw text only until the page was reloaded.
    const readExtraAttachments = async (files) => {
        const out = [];
        for (const f of files) {
            if (isImageFile(f)) {
                const data = await new Promise((resolve, reject) => {
                    const reader = new FileReader();
                    reader.onload = () => resolve(reader.result.split(',')[1] || '');
                    reader.onerror = reject;
                    reader.readAsDataURL(f);
                });
                out.push({ data, type: f.type, name: f.name });
            } else {
                out.push({ data: URL.createObjectURL(f), type: f.type || '', name: f.name });
            }
        }
        return out;
    };

    const displayUserMessage = (fileData, fileType, fileName, filePath, extraParts) => {
        if (window.IS_RELOADING) return;

        if (fileData || filePath) {
            let type = "file";
            if (fileType && fileType.startsWith('image/')) type = "image";
            else if (fileType && fileType.startsWith('audio/')) type = "audio";
            else if (fileType && fileType.startsWith('video/')) type = "video";
            userContent.push({ "type": type, "file_data": fileData, "file_type": fileType, "file_name": fileName, "file_path": filePath });
        }
        for (const p of (extraParts || [])) {
            let type = "file";
            if (p.type && p.type.startsWith('video/')) type = "video";
            else if (p.type && p.type.startsWith('audio/')) type = "audio";
            else if (p.type && p.type.startsWith('image/')) type = "image";
            userContent.push({ "type": type, "file_data": p.data, "file_type": p.type, "file_name": p.name });
        }

        const msgElement = originalDisplayMessage('user', JSON.stringify(userContent), fileData, fileType, fileName, filePath, timestamp);

        // FIX: Update lastMessageTimestamp immediately to prevent polling from fetching this message again
        lastMessageTimestamp = timestamp;

        const tempId = `temp-${timestamp}`;
        if (msgElement) {
            msgElement.dataset.tempId = tempId;
            dlog('displayUserMessage: Set tempId', tempId, 'on message element');
        } else {
            dwarn('displayUserMessage: msgElement is null/undefined, cannot set tempId');
        }

        input.value = '';
        clearAllAttachments();
    };
    
    const unlockSendButton = () => {
        dlog('unlockSendButton called, isSending was:', isSending);
        if (sendButton) {
            sendButton.disabled = false;
            sendButton.innerHTML = t('send');
        }
        isSending = false;
        dlog('unlockSendButton finished, isSending now:', isSending);
    };
    
    const sendToServer = (clipUploadId) => {
        if (window.IS_RELOADING) return;
        
        dlog('sendToServer starting, isAudioFile:', isAudioFile, 'clipUploadId:', clipUploadId);
        
        (async () => {
            try {
                let response;

                if (clipUploadId) {
                    // The clip itself already reached the server in pieces; the
                    // message only names it.
                    response = await fetchWithCSRF('/api/send_message', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            message: tempText,
                            session_id: currentSessionId,
                            upload_id: clipUploadId,
                            doc_ids: corpusDocIds(),
                        })
                    });
                } else if (tempAttachedFile || tempFiles.length > 0) {
                    const formData = new FormData();
                    formData.append('message', tempText);
                    // All attachments: the legacy single slot first (keeps the
                    // "first image fills file_data columns" contract), then the
                    // multi-queue.
                    if (tempAttachedFile) formData.append('file', tempAttachedFile);
                    for (const f of tempFiles) formData.append('file', f);
                    formData.append('session_id', currentSessionId);
                    formData.append('doc_ids', JSON.stringify(corpusDocIds()));

                    if (isVoiceRecorded && attachedVoiceBlob) {
                        // Image + voice: send both files
                        formData.append('voice', attachedVoiceBlob);
                        formData.append('voice_record', 'true');
                        isVoiceRecorded = false;
                        attachedVoiceBlob = null;
                    } else if (isVoiceRecorded) {
                        formData.append('voice_record', 'true');
                        isVoiceRecorded = false;
                    }

                    response = await fetchWithCSRF('/api/send_message', { method: 'POST', body: formData });
                } else {
                    response = await fetchWithCSRF('/api/send_message', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({
                            message: tempText,
                            session_id: currentSessionId,
                            doc_ids: corpusDocIds(),
                        })
                    });
                }
                
                if (window.IS_RELOADING) return;

                // Check if response is JSON before parsing
                const contentType = response.headers.get('content-type');
                if (!contentType || !contentType.includes('application/json')) {
                    console.error('Server returned non-JSON response:', response.status);
                    const text = await response.text();
                    console.error('Response content:', text.substring(0, 200));

                    // Check if this is a session/auth issue (HTML login page returned)
                    if (text.includes('login') || text.includes('Login') || response.status === 401 || response.status === 403) {
                        leaveForLogin();
                        return;
                    }

                    originalDisplayMessage('assistant', t('server_error_invalid_response'), null, null, null, null,
                        new Date().toISOString(), 0, 'system');
                    unlockSendButton();
                    return;
                }

                const data = await response.json();

                // Handle session expiry
                if (data.session_expired) {
                    dwarn('Session expired — redirecting to login');
                    leaveForLogin();
                    return;
                }

                // A JSON error (upload quota, size cap, too many images) carries
                // {error: "..."}. The success branches below ignore it, so the
                // user saw a sent message with no answer and no status at all.
                if (!response.ok || data.error) {
                    const rawError = (typeof data.error === 'string' && data.error.trim())
                        ? data.error.trim()
                        : t('unknown_error');
                    const errorText = rawError.startsWith('⚠️') ? rawError : '⚠️ ' + rawError;
                    originalDisplayMessage('assistant', errorText, null, null, null, null,
                        new Date().toISOString(), 0, 'system');
                    // The server never saved this message: remove the optimistic
                    // element so it cannot suppress later user-message echoes.
                    const orphan = document.querySelector(`.user-message[data-temp-id="temp-${timestamp}"]`);
                    if (orphan) orphan.remove();
                    setLocalTranscribing(currentSessionId, false);
                    return;
                }

                if (window.IS_RELOADING) return;
                
                dlog('Server response:', data);
                
                if (data.resize_notice) {
                    const noticeMsgId = data.resize_notice_id || ('resize-' + timestamp);
                    originalDisplayMessage('assistant', data.resize_notice, null, null, null, null,
                        new Date().toISOString(), 0, 'system', null, null, null, null, noticeMsgId);
                    if (data.resize_notice_id) displayedMessageIds.add(data.resize_notice_id);
                }
                
                // FIX: Update messageId immediately when received from server
                if (data.user_message_id) {
                    // Find message by tempId first
                    // dataset.tempId serialises to data-temp-id (kebab-case);
                    // a [data-tempId] selector here never matched (case-
                    // sensitive attribute names) and fell through to fallbacks.
                    let targetMsg = document.querySelector(`.user-message[data-temp-id="temp-${timestamp}"]`);
                    
                    if (!targetMsg) {
                        // Fallback: find last user message with matching timestamp
                        const userMessages = document.querySelectorAll('.user-message[data-timestamp="' + timestamp + '"]');
                        if (userMessages.length > 0) {
                            targetMsg = userMessages[userMessages.length - 1];
                        }
                    }
                    
                    if (!targetMsg) {
                        // Last resort: find most recent user message
                        const allUserMessages = document.querySelectorAll('.user-message');
                        if (allUserMessages.length > 0) {
                            targetMsg = allUserMessages[allUserMessages.length - 1];
                            dlog('sendMessage: Using fallback - last user message');
                        }
                    }

                    if (targetMsg) {
                        if (targetMsg.dataset.tempId) {
                            // Remove tempId from tracking
                            delete targetMsg.dataset.tempId;
                        }
                        targetMsg.dataset.messageId = data.user_message_id;
                        displayedMessageIds.add(data.user_message_id);
                        dlog('sendMessage: Updated messageId to', data.user_message_id);
                    } else {
                        dwarn('sendMessage: Could not find user message to update messageId. Total user messages:', document.querySelectorAll('.user-message').length);
                    }
                }
                
                // Audio files are now queued for transcription, no immediate transcribed_text
                if (data.transcribed_text) {
                    dlog('Transcription completed');
                    setLocalTranscribing(currentSessionId, false);
                    
                    if (data.request_id) {
                        if (!sessionQueueInfo[currentSessionId]) {
                            sessionQueueInfo[currentSessionId] = { processing: false, queued: 1 };
                        } else {
                            sessionQueueInfo[currentSessionId].queued += 1;
                        }
                        // Replace optimistic temp ID with the real server-assigned request_id.
                        if (window._activeSendTempId) {
                            clearPendingRequest(window._activeSendTempId);
                            window._activeSendTempId = null;
                        }
                        updateSessionsListFromData();
                        trackPendingRequest(data.request_id, currentSessionId);
                        window.updateStatusCounter();
                        fetchQueueStatus();
                    } else {
                        // Audio file — no further processing, clear ⚡
                        const targetSessionId = data.session_id || currentSessionId;
                        if (targetSessionId === currentSessionId && data.transcribed_text) {
                            var transcribedContent = JSON.stringify({prefix: '🎤 ' + t('transcribed') + ': ', text: data.transcribed_text});
                            const assistantMsgId = originalDisplayMessage('assistant', transcribedContent, null, null, null, null,
                                new Date().toISOString(), data.response_time, 'whisper');
                            if (data.transcribed_message_id) {
                                const assistantMessages = document.querySelectorAll('.assistant-message');
                                const lastAssistant = assistantMessages[assistantMessages.length - 1];
                                if (lastAssistant) {
                                    lastAssistant.dataset.messageId = data.transcribed_message_id;
                                    displayedMessageIds.add(data.transcribed_message_id);
                                }
                            }
                        } else {
                            setNewMessageIndicator(targetSessionId, true);
                        }
                        if (typeof clearSessionQueue === 'function') {
                            clearSessionQueue(targetSessionId);
                        }
                    }
                    return;
                }
                
                if (data.status === 'queued') {
                    // Check if another session is already processing (only ONE ⚡ allowed)
                    var alreadyProcessing = false;
                    for (var sid in sessionQueueInfo) {
                        if (sessionQueueInfo[sid].processing && sid !== currentSessionId) {
                            alreadyProcessing = true;
                            break;
                        }
                    }

                    if (!sessionQueueInfo[currentSessionId]) {
                        sessionQueueInfo[currentSessionId] = {
                            processing: !alreadyProcessing,
                            queued: alreadyProcessing ? 1 : 0,
                            queue_position: alreadyProcessing ? (data.position ?? 0) : 0,
                        };
                    } else {
                        sessionQueueInfo[currentSessionId].processing = !alreadyProcessing;
                        sessionQueueInfo[currentSessionId].queued = alreadyProcessing ? 1 : 0;
                        sessionQueueInfo[currentSessionId].queue_position = alreadyProcessing ? (data.position ?? 0) : 0;
                    }

                    // Replace optimistic temp ID with the real server-assigned request_id.
                    // Real ID is persisted to sessionStorage (survives page refresh);
                    // temp ID was in-memory only.
                    if (window._activeSendTempId) {
                        clearPendingRequest(window._activeSendTempId);
                        window._activeSendTempId = null;
                    }
                    updateSessionsListFromData();
                    trackPendingRequest(data.request_id, currentSessionId);
                    window.updateStatusCounter();
                    if (typeof fetchQueueStatus === 'function') fetchQueueStatus();
                } else if (data.response) {
                    originalDisplayMessage('assistant', data.response, data.file_data, data.file_type, data.file_name, data.file_path,
                        data.assistant_timestamp, data.response_time, data.model_used);
                }
                
            } catch (err) {
                console.error('Send message error:', err);
                if (!window.IS_RELOADING) alert(t('error') + ': ' + err.message);
                const lastMessage = document.querySelector('.user-message:last-child');
                if (lastMessage) lastMessage.style.borderLeft = '3px solid #e74c3c';
                setLocalTranscribing(currentSessionId, false);
                // Drop the optimistic temp ID — server never saw this request.
                if (window._activeSendTempId) {
                    clearPendingRequest(window._activeSendTempId);
                    window._activeSendTempId = null;
                }
                // Remove the unconfirmed optimistic element. The server never
                // saved this message, so the element only carries data-tempId;
                // leaving it in the DOM would also make onMessageNew skip
                // legitimate future user echoes (unconfirmed-optimistic guard,
                // events.js) for as long as the orphan lives.
                const orphan = document.querySelector('.user-message[data-temp-id="temp-' + timestamp + '"]');
                if (orphan) orphan.remove();
                if (typeof clearSessionQueue === 'function') clearSessionQueue(currentSessionId);
            } finally {
                // Always unlock send button after request completes (success or error)
                unlockSendButton();
            }
        })();
    };
    
    if (tempAttachedFile && isClipFile(tempAttachedFile) && tempAttachedFile.size > CHUNKED_UPLOAD_THRESHOLD) {
        // A phone clip is bigger than one request body: send 8 MB pieces first,
        // then the message. The upload id is the only thing the message carries.
        (async () => {
            // Paint the message BEFORE the pieces: half a gigabyte takes minutes
            // on a phone uplink, and an empty chat until the send returned looked
            // like the attachment had been lost (measured 2026-12-14).
            const extraParts = await readExtraAttachments(tempFiles);
            displayUserMessage(
                URL.createObjectURL(tempAttachedFile),
                displayFileType(tempAttachedFile) || 'video/mp4',
                tempAttachedFile.name,
                null,
                extraParts
            );
            try {
                const uploadId = await uploadClipInChunks(tempAttachedFile, (percent) => {
                    if (sendButton) sendButton.innerHTML = '⏳ ' + percent + '%';
                });
                sendToServer(uploadId);
            } catch (err) {
                // Nothing reached the server: drop the optimistic bubble too.
                const orphan = document.querySelector(`.user-message[data-temp-id="temp-${timestamp}"]`);
                if (orphan) orphan.remove();
                if (!window.IS_RELOADING) {
                    alert(t('error') + ': ' + err.message);
                }
                isSending = false;
                unlockSendButton();
            }
        })();
    } else if (tempAttachedFile) {
        const reader = new FileReader();
        let processed = false;
        
        reader.onload = async function(e) {
            if (processed) return;
            processed = true;
            
            try {
                fileData = e.target.result.split(',')[1];
                fileType = displayFileType(tempAttachedFile);
                fileName = tempAttachedFile.name;
                
                dlog('File attached:', fileName, 'Type:', fileType, 'isAudioFile:', isAudioFile);
                
                // FIX: Set transcribing flag for audio files BEFORE displaying message
                if (isAudioFile) {
                    dlog('Audio file detected, setting transcribing flag for session:', currentSessionId);
                    setLocalTranscribing(currentSessionId, true);
                    // Force update for all devices
                    setTimeout(() => updateSessionsListFromData(), 100);
                }
                
                // The legacy slot carries only this file; queued images still
                // belong in the optimistic content, otherwise they stay
                // invisible until F5 (the tempId relabel never re-renders).
                displayUserMessage(fileData, fileType, fileName, null, await readExtraAttachments(tempFiles));
                sendToServer();
                
                // Note: unlockSendButton is now handled in finally block of sendToServer
            } catch (err) {
                console.error('Error in reader.onload:', err);
                if (!window.IS_RELOADING) alert(t('error') + ': ' + err.message);
                setLocalTranscribing(currentSessionId, false);
                isSending = false;
                unlockSendButton();
            }
        };
        
        reader.onerror = () => {
            console.error('FileReader error');
            setLocalTranscribing(currentSessionId, false);
            isSending = false;
            unlockSendButton();
        };
        
        reader.readAsDataURL(tempAttachedFile);
        
    } else {
        try {
            // Multi-image send: read the queued images first, render the
            // optimistic message with them visible, then send.
            const extraParts = await readExtraAttachments(tempFiles);
            displayUserMessage(null, null, null, null, extraParts);
            sendToServer();
            // For text messages, button remains locked until response (unlocked in finally)
        } catch (err) {
            console.error('Error in no-file branch:', err);
            if (!window.IS_RELOADING) alert(t('error') + ': ' + err.message);
            unlockSendButton();
        }
    }
}

window.loadMessages = function(sessionId) {
    dlog('loadMessages called for session', sessionId);

    return originalLoadMessages(sessionId)
        .then(() => {
            dlog('loadMessages completed for session', sessionId);

            if (window.IS_RELOADING) return;

            addCopyButtonsToAllCodeBlocks();
            var c = document.getElementById('chat-messages');
            if (c) {
                c.scrollTop = c.scrollHeight;
                requestAnimationFrame(function() { c.scrollTop = c.scrollHeight; });
                setTimeout(function() { c.scrollTop = c.scrollHeight; }, 150);
            }
        })
        .catch(err => {
            console.error('Error in loadMessages:', err);
            throw err;
        });
};

window.displayMessage = function(role, content, fileData, fileType, fileName, filePath, timestamp, responseTime, modelName, mmTime, genTime, mmModel, genModel, messageId, responseStyle, completionTokens, fileSize, modelType, promptTokens, schedulerKind) {
    if (window.IS_RELOADING) return;

    const result = originalDisplayMessage(role, content, fileData, fileType, fileName, filePath, timestamp, responseTime, modelName, mmTime, genTime, mmModel, genModel, messageId, responseStyle, completionTokens, fileSize, modelType, promptTokens, schedulerKind);
    
    const messages = document.getElementById('chat-messages');
    if (messages) {
        const lastMessage = messages.lastElementChild;
        if (lastMessage) setTimeout(() => addCopyButtonsToMessage(lastMessage), 50);
    }
    
    return result;
};

function addCopyButtonsToAllCodeBlocks() {
    if (window.IS_RELOADING) return;
    document.querySelectorAll('.user-message, .assistant-message, .bot-message').forEach(addCopyButtonsToMessage);
}

document.addEventListener('DOMContentLoaded', function() {
    // Mobile layout: move the chat controls to the "Deep analysis" row
    relocateChatControls(window.innerWidth <= 768);
    window.addEventListener('resize', function() {
        relocateChatControls(window.innerWidth <= 768);
    });

    // Validate currentSessionId before proceeding
    if (!window.initialSessionId) {
        console.error('No initial session ID! Creating new session...');
        createNewSession();
        return;
    }

    // Show loading indicator immediately
    const statusCounter = document.getElementById('status-counter');
    if (statusCounter) {
        statusCounter.innerHTML = '⏳ ' + t('loading');
    }
    showMessagesLoadingIndicator();

    loadSessionsFromServer().then(() => {
        // Use the wrapped loadMessages to ensure proper loading indicator handling
        window.loadMessages(currentSessionId).catch(err => {
            console.error('Error loading messages after language switch:', err);
        }).finally(() => {
            hideMessagesLoadingIndicator();
            // Restore streaming messages from sessionStorage (page reload during stream)
            if (typeof restoreStreamingFromSessionStorage === 'function') {
                restoreStreamingFromSessionStorage();
            }
            // Restore progress bars from Redis (page reload during generation)
            if (typeof restoreTaskProgress === 'function') {
                restoreTaskProgress();
            }
            // Re-check queue status after restoring pendingRequestIds
            if (typeof fetchQueueStatus === 'function') {
                fetchQueueStatus();
            }
            // Restore TTS button state if TTS is playing
            if (typeof restoreTTSButtonState === 'function') {
                restoreTTSButtonState();
            }
        });
    });
    
    if (typeof initDocumentsView === 'function') {
        initDocumentsView();
    }
    
    document.getElementById('new-session-button').addEventListener('click', function(e) {
        e.stopPropagation();
        createNewSession();
        closeMobilePanel();
    });
    
    document.getElementById('send-button').addEventListener('click', sendMessage);
    
    document.getElementById('message-input').addEventListener('keypress', function(e) {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            sendMessage();
        }
    });
    
    document.getElementById('attach-file-button').addEventListener('click', function() {
        document.getElementById('file-input').click();
    });
    
    // Paste image from clipboard into the message input (Ctrl+V / mobile "Paste").
    // Priority: text in clipboard -> normal text paste; image -> attach as file;
    // both text and image -> image wins (e.g. copying a picture from a browser
    // often carries an HTML snippet alongside the bitmap).
    document.getElementById('message-input').addEventListener('paste', function(e) {
        const items = e.clipboardData && e.clipboardData.items;
        if (!items) return;
        let imageItem = null;
        for (const item of items) {
            if (item.kind === 'file' && item.type.startsWith('image/')) {
                imageItem = item;
                break;
            }
        }
        if (!imageItem) return; // no image -> default text paste
        e.preventDefault();
        const blob = imageItem.getAsFile();
        if (!blob) return;
        const ext = (imageItem.type.split('/')[1] || 'png').replace('jpeg', 'jpg');
        const now = new Date();
        const pad = n => String(n).padStart(2, '0');
        const name = 'pasted_' + now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate())
            + '_' + pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds()) + '.' + ext;
        addAttachedFile(new File([blob], name, { type: imageItem.type }));
    });

    document.getElementById('file-input').addEventListener('change', function(e) {
        for (const f of e.target.files) {
            if (attachedFile === null && !isImageFile(f) && attachedFiles.length === 0) {
                // Non-image file keeps the legacy single slot (audio/voice combo
                // semantics, document intake) until something multi arrives.
                attachedFile = f;
            } else {
                addAttachedFile(f);
            }
        }
        renderAttachmentChips();
        e.target.value = '';
    });

    // The legacy remove-file-button / file-preview-name spans were replaced
    // by attachment chips (renderAttachmentChips) — their click handlers must
    // NOT be registered here: getElementById returns null for the removed
    // markup and a TypeError killed every later init binding (save button,
    // voice recording, Escape handler).
    document.getElementById('save-chat-button').addEventListener('click', saveChatAsHTML);

    document.getElementById('cancel-stream-header').addEventListener('click', function () {
        var taskId = this.dataset.taskId;
        if (!taskId) return;
        this.disabled = true;
        this.textContent = '\u23f3';
        this.title = t('cancelling');
        // Stop any TTS playback that may be running in the browser
        if (typeof window.resetTtsState === 'function') {
            window.resetTtsState();
        }
        fetchWithCSRF('/api/cancel_task/' + taskId, { method: 'POST' }).catch(function () {});
    });

    document.addEventListener('keydown', function(e) {
        if (e.key === 'Escape') closeImageModal();
    });
    
    window.updateStatusCounter();
    fetchQueueStatus();
    
    document.getElementById('voice-record-button').addEventListener('click', function () {
        if (typeof window.handleVoiceRecordButtonClick === 'function') {
            window.handleVoiceRecordButtonClick();
            return;
        }
        toggleVoiceRecording();
    });
    
    // If the user un-checks deep analysis manually, drop any pending voice RLM
    // request so a stale voice can never trigger analysis after the fact.
    const rlmToggleInput = document.getElementById('rlm-toggle');
    if (rlmToggleInput) {
        rlmToggleInput.addEventListener('change', function() {
            if (!rlmToggleInput.checked) window.rlmAwaitingVoice = false;
        });
    }
    
    setTimeout(setupCopyButtonsObserver, 500);
    setTimeout(addCopyButtonsToAllCodeBlocks, 1000);
    
    if (typeof playTTS === 'function') {
        window.playTTS = playTTS;
    }
    if (typeof resetTtsState === 'function') {
        window.resetTtsState = resetTtsState;
    }
    if (typeof restoreTTSButtonState === 'function') {
        window.restoreTTSButtonState = restoreTTSButtonState;
    }
});

// Mobile full-screen panel: initialized declaratively via CSS (.panel-open),
// tab toggling lives in chat-documents.js switchView(), session clicks and
// the new-session button call closeMobilePanel() (chat-sessions.js).

// Mobile chat input layout: 🎤/📎/Send join the "Deep analysis" row and the
// message input takes the full width below. The buttons keep their handlers
// (all bound via getElementById) — only the parent node changes. Desktop
// restores the original order inside .message-input.
function relocateChatControls(mobile) {
    const voice = document.getElementById('voice-record-button');
    const attach = document.getElementById('attach-file-button');
    const send = document.getElementById('send-button');
    const retry = document.getElementById('retry-task-button');
    const rlmRow = document.querySelector('.rlm-controls');
    const inputRow = document.querySelector('.message-input');
    if (!voice || !attach || !send || !rlmRow || !inputRow) return;

    if (mobile) {
        if (voice.dataset.location === 'rlm') return;
        voice.dataset.location = 'rlm';
        attach.dataset.location = 'rlm';
        send.dataset.location = 'rlm';
        rlmRow.appendChild(voice);
        rlmRow.appendChild(attach);
        rlmRow.appendChild(send);
        if (retry) rlmRow.appendChild(retry);
    } else {
        if (voice.dataset.location !== 'rlm') return;
        delete voice.dataset.location;
        delete attach.dataset.location;
        delete send.dataset.location;
        // Template order: input, voice, (hidden file-input), attach, send
        inputRow.appendChild(voice);
        inputRow.appendChild(attach);
        inputRow.appendChild(send);
        if (retry) inputRow.appendChild(retry);
    }
}

window.relocateChatControls = relocateChatControls;
