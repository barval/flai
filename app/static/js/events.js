// app/static/js/events.js
// Server-Sent Events (SSE) - replaces HTTP polling for real-time updates

let eventSource = null;
let reconnectTimer = null;
let pendingRequestIds = {};
// Re-queued plain (text/image) requests whose answer must NOT be rendered:
// they were superseded by a voice-triggered deep analysis (RLM). In-memory
// Set keyed by request_id, populated by the RLM branch of
// handleTranscriptionResult and consulted by onResultCompleted before any
// display happens (a page refresh between transcription and completion wipes
// the Set - the plain answer then renders, which is acceptable).
let rlmSuppressedPlainRequestIds = new Set();  // requestId -> { sessionId, timestamp }

// Liveness tracking: the server sends a "ping" event at least every 20s.
// If nothing arrives for SSE_WATCHDOG_TIMEOUT_MS, the connection is considered
// dead (e.g. silently dropped by a reverse proxy) and is force-reconnected.
const SSE_WATCHDOG_TIMEOUT_MS = 45000;
const SSE_RECONCILE_INTERVAL_MS = 15000;
let lastSseActivity = 0;
let sseWatchdogTimer = null;
let sseReconcileTimer = null;

function _touchSseActivity() {
    lastSseActivity = Date.now();
}

function startSseWatchdog() {
    if (sseWatchdogTimer) return;
    _touchSseActivity();
    sseWatchdogTimer = setInterval(function () {
        if (!eventSource) return;
        if (Date.now() - lastSseActivity > SSE_WATCHDOG_TIMEOUT_MS) {
            dlog('SSE watchdog: no activity for ' + SSE_WATCHDOG_TIMEOUT_MS + 'ms, forcing reconnect');
            disconnectEventStream();
            scheduleReconnect();
        }
    }, 5000);
}

function stopSseWatchdog() {
    if (sseWatchdogTimer) {
        clearInterval(sseWatchdogTimer);
        sseWatchdogTimer = null;
    }
}

// Periodic reconciliation: recovers UI state even when SSE events were lost.
// fetchQueueStatus() refreshes lightning/hourglass icons; verifyPendingRequests()
// re-fetches results of pending tasks from the server (no-op when nothing pending).
function startSseReconcile() {
    if (sseReconcileTimer) return;
    sseReconcileTimer = setInterval(function () {
        if (window.IS_RELOADING) return;
        // A hidden tab receives focus/visibilitychange when the person comes
        // back; polling it in the background only wakes the server and logs.
        if (document.hidden) return;
        if (typeof fetchQueueStatus === 'function') fetchQueueStatus();
        if (typeof verifyPendingRequests === 'function') verifyPendingRequests();
    }, SSE_RECONCILE_INTERVAL_MS);
}

function _showHeaderCancelButton(taskId) {
    // Do not touch the header buttons when a background task is active:
    // setTaskMode owns that slot and shows stop-task-button instead.
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return;
    // The document preview owns the header (its own 💾 and title).
    if (typeof window.isDocumentPreviewActive === 'function' && window.isDocumentPreviewActive()) return;
    var saveBtn = document.getElementById('save-chat-button');
    var cancelBtn = document.getElementById('cancel-stream-header');
    if (saveBtn) saveBtn.style.display = 'none';
    if (cancelBtn) {
        cancelBtn.style.display = 'inline-flex';
        cancelBtn.disabled = false;
        cancelBtn.textContent = '\u25a0';
        cancelBtn.title = t('stop_generating');
        cancelBtn.dataset.taskId = taskId;
    }
}

function _hideHeaderCancelButton() {
    // Do not touch header buttons when a background task is active.
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return;
    // The document preview owns the header (its own 💾 and title).
    if (typeof window.isDocumentPreviewActive === 'function' && window.isDocumentPreviewActive()) return;
    var saveBtn = document.getElementById('save-chat-button');
    var cancelBtn = document.getElementById('cancel-stream-header');
    if (cancelBtn) {
        cancelBtn.style.display = 'none';
        cancelBtn.disabled = false;
        cancelBtn.textContent = '\u25a0';
        cancelBtn.title = t('stop_generating');
        delete cancelBtn.dataset.taskId;
    }
    if (saveBtn) saveBtn.style.display = '';
}

function connectEventStream() {
    if (eventSource) {
        eventSource.close();
    }

    // Restore pending requests from sessionStorage (survives session switches)
    restorePendingRequests();

    eventSource = new EventSource('/api/events/stream');

    eventSource.addEventListener('connected', function () {
        dlog('SSE connected');
        _touchSseActivity();
    });

    eventSource.addEventListener('ping', function () {
        _touchSseActivity();
    });

    eventSource.onmessage = function (e) {
        _touchSseActivity();
        try {
            const event = JSON.parse(e.data);
            handleEvent(event);
        } catch (err) {
            dlog('SSE parse error:', err);
        }
    };

    eventSource.onerror = function () {
        dlog('SSE connection error, reconnecting...');
        eventSource.close();
        scheduleReconnect();
    };
}

function scheduleReconnect() {
    if (reconnectTimer) clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(function () {
        connectEventStream();
        // Full sync after reconnect - may have missed events
        if (typeof loadSessionsFromServer === 'function') {
            loadSessionsFromServer();
        }
        if (typeof fetchQueueStatus === 'function') {
            fetchQueueStatus();
        }
        if (typeof restoreTaskProgress === 'function') {
            restoreTaskProgress();
        }
        if (typeof loadDocuments === 'function') {
            loadDocuments(false);
        }
        // Check if any pending tasks completed while SSE was disconnected
        verifyPendingRequests();
    }, 3000);
}

function disconnectEventStream() {
    if (eventSource) {
        eventSource.close();
        eventSource = null;
    }
    if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
    }
}

// Auto-start watchdog and reconcile timers (module-level, once).
startSseWatchdog();
startSseReconcile();

function handleEvent(event) {
    try {
        if (typeof window !== 'undefined' && typeof window.dispatchEvent === 'function') {
            window.dispatchEvent(new CustomEvent('flai-voice-event', { detail: event }));
        }
    } catch (e) {
        // voice-dialog hooks are optional
    }
    switch (event.type) {
        case 'voice_stage':
            if (typeof window.onVoiceDialogStage === 'function') {
                window.onVoiceDialogStage(event.data);
            }
            break;
        case 'voice_prelude':
            break;
        case 'result_completed':
            onResultCompleted(event.data);
            break;
        case 'stream_token':
            onStreamToken(event.data);
            break;
        case 'stream_cancelled':
            onStreamCancelled(event.data);
            break;
        case 'camera_image':
            onCameraImage(event.data);
            break;
        case 'tool_call':
            onToolCall(event.data);
            break;
        case 'tool_result':
            onToolResult(event.data);
            break;
        case 'task_progress':
            onTaskProgress(event.data);
            break;
        case 'context_usage':
            onContextUsage(event.data);
            break;
        case 'video_step':
            onVideoStep(event.data);
            break;
        case 'image_step':
            onImageStep(event.data);
            break;
        case 'image_preview':
            onImagePreview(event.data);
            break;
        case 'message_new':
            onMessageNew(event.data);
            break;
        case 'document_indexed':
            if (typeof loadDocuments === 'function') {
                loadDocuments(false);
            }
            break;
        case 'task_update':
            if (typeof onTaskUpdate === 'function') {
                onTaskUpdate(event.data);
            }
            break;
        case 'task_stage':
            if (typeof onTaskStage === 'function') {
                onTaskStage(event.data);
            }
            break;
        case 'scheduler_popup':
            if (typeof onSchedulerPopup === 'function') {
                onSchedulerPopup(event.data);
            }
            break;
        default:
            dlog('SSE unknown event type:', event.type);
    }
}

// -- context_usage ---------------------------------------------------

// The server measures the assembled prompt before generation and sends that
// estimate here, then replaces it with the real count when the answer is
// saved. Without this the badge sat on the previous turn's value for the
// whole generation (measured 2026-12-12).
function onContextUsage(data) {
    if (!data || !(Number(data.tokens) > 0)) return;
    if (data.session_id && data.session_id !== currentSessionId) return;
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return;
    if (typeof window.updateContextUsage === 'function') {
        window.updateContextUsage(Number(data.tokens));
    }
}

// -- camera_image ----------------------------------------------------

function onCameraImage(data) {
    if (!data || !data.session_id || data.session_id !== currentSessionId) return;
    if (data.message_id && displayedMessageIds.has(data.message_id)) return;
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return; // message persisted; reloads with the session
    dlog('onCameraImage:', data.message_id);
    window.displayMessage('assistant', data.response, null,
        data.file_type || null, data.file_name || null, data.file_path || null,
        data.assistant_timestamp || new Date().toISOString(),
        data.response_time, data.model_used,
        null, null, null, null, data.message_id,
        data.response_style, null, null, data.model_type);
}

// -- tool_call / tool_result -----------------------------------------

// Translation labels are resolved lazily (at render time), NOT at script load:
// header.js defines t() AFTER this file executes, so calling t() here would
// throw "t is not defined" and abort the rest of this script (SSE init included).
const TOOL_META = {
    get_current_time: ['🕐', 'tool_get_current_time'],
    calculator: ['🔢', 'tool_calculator'],
    time_calc: ['📅', 'tool_time_calc'],
    web_search: ['🌐', 'tool_web_search'],
    rag_search: ['📚', 'tool_rag_search'],
    camera_snapshot: ['📹', 'tool_camera_snapshot'],
    read_page: ['🕸️', 'tool_read_page'],
    view_image: ['👁️', 'tool_view_image'],
    net_dns: ['📡', 'tool_net_dns'],
    net_whois: ['📡', 'tool_net_whois'],
    net_ping: ['📡', 'tool_net_ping'],
    net_trace: ['📡', 'tool_net_trace'],
    net_ports: ['📡', 'tool_net_ports'],
    net_http: ['📡', 'tool_net_http'],
    net_speed: ['📡', 'tool_net_speed'],
    flai_check: ['🩺', 'tool_flai_check'],
    run_python: ['🐍', 'tool_run_python'],
};

function getToolLabel(toolName) {
    const meta = TOOL_META[toolName];
    return meta ? meta[0] + ' ' + t(meta[1]) : ('🔧 ' + toolName + '...');
}

function onToolCall(data) {
    if (!data || !data.session_id || data.session_id !== currentSessionId) return;
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return;
    dlog('onToolCall:', data.tool_name);
    _updateProgressElement(data.task_id, data.session_id, getToolLabel(data.tool_name));
}

function onToolResult(data) {
    if (!data || !data.session_id || data.session_id !== currentSessionId) return;
    dlog('onToolResult:', data.tool_name);
    _removeProgressElement(data.task_id);
}

// -- task_progress ----------------------------------------------------

// Keys resolved lazily via t() — see TOOL_META comment above.
const STAGE_LABEL_KEYS = {
    preparing_gpu: 'stage_preparing_gpu',
    waiting_for_gpu: 'stage_waiting_for_gpu',
    generating_music: 'stage_generating_music',
    routing: 'stage_routing',
    analyzing: 'stage_analyzing',
    analyzing_image: 'stage_analyzing_image',
    viewing_image: 'stage_viewing_image',
    analyzing_prompt: 'stage_analyzing_prompt',
    generating_video: 'stage_generating_video',
    generating_image: 'stage_generating_image',
    editing_image: 'stage_editing_image',
    loading_reasoning_model: 'stage_loading_reasoning',
    loading_model: 'stage_loading_model',
    reasoning_thinking: 'stage_thinking',
    searching_documents: 'stage_searching_documents',
    searching_web: 'stage_searching_web',
    searching_history: 'stage_searching_history',
    capturing_snapshot: 'stage_capturing_snapshot',
    getting_time: 'stage_getting_time',
    calculating: 'stage_calculating',
    calculating_date: 'stage_calculating_date',
    writing_document: 'stage_writing_document',
    watching_video: 'stage_watching_video',
    voice_isolating: 'stage_voice_isolating',
    separating_stems: 'stage_separating_stems',
    creating_svg: 'stage_creating_svg',
    running_code: 'stage_running_code',
    editing_document: 'stage_editing_document',
    restoring_document: 'stage_restoring_document',
    rlm_reading: 'stage_rlm_reading',
    rlm_step: 'stage_rlm_step',
    rlm_searching_web: 'stage_rlm_searching_web',
    rlm_submodel: 'stage_rlm_submodel',
    rlm_finalizing: 'stage_rlm_finalizing',
    crawl_start: 'stage_crawl_start',
    crawl_page: 'stage_crawl_page',
    crawl_indexing: 'stage_crawl_indexing',
    making_plan: 'stage_making_plan',
    indexing_document: 'stage_indexing_document',
    continuity: 'stage_continuity',
    continuity_failed: 'stage_continuity_failed',
};

// Counter stages reuse the base stage translation with a "%s" placeholder.
const STAGE_COUNTER_KEYS = {
    searching_documents: 'stage_docs_found',
    searching_web: 'stage_web_results',
    searching_history: 'stage_history_found',
    rlm_step: 'stage_rlm_step',
    crawl_page: 'stage_crawl_page',
    indexing_document: 'stage_indexing_document',
    continuity: 'stage_continuity',
};

function getStageLabel(stage, count) {
    const key = STAGE_LABEL_KEYS[stage];
    // A tab opened before an upgrade keeps the old map, while the server sends the
    // new stage ids. An unknown id must not reach the user as an internal key.
    if (!key) return t('stage_working');
    if (count !== undefined && count !== null && STAGE_COUNTER_KEYS[stage]) {
        const template = t(STAGE_COUNTER_KEYS[stage]);
        return template.indexOf('%s') !== -1 ? template.replace('%s', count) : template;
    }
    return t(key);
}

function onTaskProgress(data) {
    if (!data || !data.session_id || data.session_id !== currentSessionId) return;
    if (!data.stage) return;
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return;
    dlog('onTaskProgress:', data.stage);

    // An unknown stage id comes from a server newer than this tab (a stage was
    // renamed while the page stayed open). Showing the generic "Working..."
    // replaced a label that was already right, so the label is left alone.
    const known = Object.prototype.hasOwnProperty.call(STAGE_LABEL_KEYS, data.stage);
    const label = known
        ? getStageLabel(data.stage, data.results || data.chunks || data.step || data.count || data.pages)
        : undefined;
    _updateProgressElement(data.task_id, data.session_id, label);
    _showHeaderCancelButton(data.task_id);
}

// Phase timers (option A): each task-progress element ticks elapsed seconds
// until the phase ends ("Searching the web... (7s)").
const _progressTimers = {};

function _stopProgressTimer(taskId) {
    if (_progressTimers[taskId]) {
        clearInterval(_progressTimers[taskId].interval);
        delete _progressTimers[taskId];
    }
}

function _startProgressTimer(taskId, progressEl, baseText) {
    _stopProgressTimer(taskId);
    const startedAt = Date.now();
    const suffix = t('stage_elapsed_s');
    _progressTimers[taskId] = {
        startedAt: startedAt,
        interval: setInterval(() => {
            if (!document.body.contains(progressEl)) {
                _stopProgressTimer(taskId);
                return;
            }
            const secs = Math.floor((Date.now() - startedAt) / 1000);
            if (secs >= 1) progressEl.textContent = baseText + ' (' + secs + suffix + ')';
        }, 1000),
    };
}

function _updateProgressElement(taskId, sessionId, text) {
    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;

    // A single user request chains phases across task ids (fast-worker
    // routing/search → requeued reasoning task). Show one progress element
    // per session: drop stale ones from earlier phases of the same request.
    chatMessages.querySelectorAll('.task-progress[data-session-id="' + sessionId + '"]').forEach((el) => {
        if (el.getAttribute('data-task-id') !== String(taskId)) {
            _stopProgressTimer(el.getAttribute('data-task-id'));
            el.remove();
        }
    });

    let progressEl = chatMessages.querySelector('.task-progress[data-task-id="' + taskId + '"]');
    if (!progressEl) {
        progressEl = document.createElement('div');
        progressEl.className = 'task-progress';
        progressEl.setAttribute('data-task-id', taskId);
        progressEl.setAttribute('data-session-id', sessionId);
        chatMessages.appendChild(progressEl);
    }
    // The progress line is always the last child: if a message arrived after it
    // (a late acknowledge or a queued task's answer), move the line below it.
    if (chatMessages.lastElementChild !== progressEl) {
        chatMessages.appendChild(progressEl);
    }
    // `undefined` means "the stage id is unknown to this tab": keep whatever label
    // is on screen instead of overwriting it with the generic one.
    if (text === undefined) {
        if (!_progressTimers[taskId]) {
            const fallback = t('stage_working');
            progressEl.textContent = fallback;
            _startProgressTimer(taskId, progressEl, fallback);
        }
    } else {
        progressEl.textContent = text;
        _startProgressTimer(taskId, progressEl, text);
    }
    if (isNearBottom(chatMessages)) scrollToBottom(chatMessages);
}

function _removeProgressElement(taskId) {
    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;
    _stopProgressTimer(taskId);
    const el = chatMessages.querySelector('.task-progress[data-task-id="' + taskId + '"]');
    if (el) el.remove();
}

// A requeued request (text -> reasoning) creates the progress element under the
// *new* task id; a result delivered by the polling fallback carries only the
// session, so removing by task id leaves "Thinking..." on screen forever after
// the answer has arrived (measured 2026-12-12).
function _removeSessionProgress(sessionId) {
    if (!sessionId) return;
    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;
    chatMessages.querySelectorAll('.task-progress[data-session-id="' + sessionId + '"]').forEach((el) => {
        _stopProgressTimer(el.getAttribute('data-task-id'));
        el.remove();
    });
}

// -- video_step -------------------------------------------------------

function onVideoStep(data) {
    if (!data || !data.session_id || data.session_id !== currentSessionId) return;
    if (!data.task_id || data.total === undefined) return;
    // In task view, we want the progress bar to appear in the conversation pane
    // (session_id === currentTaskId guarantees this event is for the open task)
    dlog('onVideoStep:', data.step, '/', data.total);

    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;

    const pct = data.percent || Math.round((data.step / data.total) * 100);

    let barContainer = chatMessages.querySelector('.video-progress-bar[data-task-id="' + data.task_id + '"]');
    if (!barContainer) {
        barContainer = document.createElement('div');
        barContainer.className = 'video-progress-bar';
        barContainer.setAttribute('data-task-id', data.task_id);
        barContainer.innerHTML = '<div class="fill"></div><span class="label"></span>';
        chatMessages.appendChild(barContainer);
    }

    barContainer.querySelector('.fill').style.width = pct + '%';
    barContainer.querySelector('.label').textContent = '🎬 ' + data.step + '/' + data.total + ' (' + pct + '%)';

    _showHeaderCancelButton(data.task_id);
    _removeProgressElement(data.task_id);
    if (isNearBottom(chatMessages)) scrollToBottom(chatMessages);
}

// -- image_step ----------------------------------------------------

function onImageStep(data) {
    if (!data || !data.session_id || data.session_id !== currentSessionId) return;
    if (!data.task_id || data.total === undefined) return;
    // In task view, we want the progress bar to appear in the conversation pane
    // (session_id === currentTaskId guarantees this event is for the open task)
    dlog('onImageStep:', data.step, '/', data.total);

    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;

    const pct = data.percent || Math.round((data.step / data.total) * 100);

    let barContainer = chatMessages.querySelector('.video-progress-bar[data-task-id="' + data.task_id + '"]');
    if (!barContainer) {
        barContainer = document.createElement('div');
        barContainer.className = 'video-progress-bar';
        barContainer.setAttribute('data-task-id', data.task_id);
        barContainer.innerHTML = '<div class="fill"></div><span class="label"></span>';
        chatMessages.appendChild(barContainer);
    } else {
        // Safety net: ignore step reset from OOM retry (e.g. 10/10 -> 1/10)
        const prev = barContainer.querySelector('.label').textContent;
        const m = prev.match(/(\d+)\/(\d+)/);
        if (m && data.total === parseInt(m[2]) && data.step < parseInt(m[1])) return;
    }

    barContainer.querySelector('.fill').style.width = pct + '%';
    barContainer.querySelector('.label').textContent = '🎨 ' + data.step + '/' + data.total + ' (' + pct + '%)';

    _showHeaderCancelButton(data.task_id);
    _removeProgressElement(data.task_id);
    if (isNearBottom(chatMessages)) scrollToBottom(chatMessages);
}

// -- image_preview ----------------------------------------------------

function onImagePreview(data) {
    if (!data || !data.session_id || data.session_id !== currentSessionId) return;
    if (!data.task_id || !data.image_b64) return;
    // In task view, we want the preview to appear in the conversation pane
    // (session_id === currentTaskId guarantees this event is for the open task)
    dlog('onImagePreview:', data.task_id, 'step:', data.step);

    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;

    let previewContainer = chatMessages.querySelector('.image-preview-container[data-task-id="' + data.task_id + '"]');
    if (!previewContainer) {
        previewContainer = document.createElement('div');
        previewContainer.className = 'image-preview-container';
        previewContainer.setAttribute('data-task-id', data.task_id);
        previewContainer.innerHTML = '<img alt="preview"><div class="step-label"></div>';
        chatMessages.appendChild(previewContainer);
    }

    previewContainer.querySelector('img').src = 'data:image/png;base64,' + data.image_b64;
    if (data.total !== undefined) {
        previewContainer.querySelector('.step-label').textContent = t('step') + ' ' + data.step + '/' + data.total;
    }

    _removeProgressElement(data.task_id);
    if (isNearBottom(chatMessages)) scrollToBottom(chatMessages);
}

// -- thinking tag filter (fallback for --reasoning_format none) ---------
// Handles:
// - <think>...</think> blocks (Qwen, DeepSeek, Gemma, QwQ)
// - <|channel|>analysis<|message|>...<|end|> — reasoning, stripped entirely
// - <|channel|>commentary<|message|>...ANSWER...<|end|> — unwrapped (answer kept)
// - Malformed <|channel|>... (no <|message|>) — stripped (broken reasoning leftovers)

function _stripThinkingTags(text) {
    if (!text) return text;
    if (!text.includes('<think') && !text.includes('<|channel|>')) return text;
    let result = text;
    // Remove complete <think>...</think> blocks (including multiline)
    result = result.replace(/<think[\s>][\s\S]*?<\/think>/gi, '');
    // Remove incomplete opening tag at the end (streaming: closing tag hasn't arrived yet)
    result = result.replace(/<think[\s>][\s\S]*$/i, '');
    // Strip <|channel|>analysis<|message|>...<|end|> reasoning blocks
    result = result.replace(/<\|channel\|>analysis<\|message\|>[\s\S]*?<\|end\|>/gi, '');
    result = result.replace(/<\|channel\|>analysis<\|message\|>[\s\S]*$/i, '');
    // Unwrap <|channel|>commentary<|message|>...<|end|> — keep inner content
    result = result.replace(/<\|channel\|>commentary<\|message\|>([\s\S]*?)<\|end\|>/gi, '$1');
    // Strip malformed <|channel|>... without <|message|>
    result = result.replace(/<\|channel\|>[^<]*$/i, '');
    return result;
}

// -- generic reasoning pattern filter -----------------------------------
// Some reasoning models output chain-of-thought as plain text without
// thinking tags.  These patterns detect common reasoning markers and
// strip everything up to the actual answer.

const _REASONING_MARKERS_RE = /(?:The user (?:is asking|asks|said|wants|wondered)|Пользователь (?:спрашивает|просит|хочет|говорит|спрашивал)|(?:^|\n)[ \t]*(?:\*\*)?(?:Analyze|Analyse|Check|Formulate|Identify|Review|Consider|Plan|Commentary)(?:\*\*)?[ \t]+[^\n:]{1,80}:|(?:Self-Correction|Refinement)[\s:]|(?:I need to|I should|I must|Let me(?!\s+know\b)|Let's(?!\s+get\s+started\b)|Мне нужно|Мне следует|Мне необходимо)|(?:Final Answer(?: Generation)?(?:\s*\([^)]*\))?|Генерация финального ответа|Финальный ответ)[\s:]*)/gi;

function _stripGenericReasoning(text) {
    if (!text || text.length < 50) return text;
    // A serialized reply — a JSON plan/verdict, a fenced code block — is never
    // chain-of-thought: a marker phrase inside it ("Analyze attached images…")
    // must not truncate the payload.
    if (/^\s*(?:\{|\[|```)/.test(text)) return text;
    const matches = text.match(_REASONING_MARKERS_RE);
    if (matches && matches.length >= 2) {
        // Find the last marker and return text after it
        let lastIdx = -1;
        let m;
        _REASONING_MARKERS_RE.lastIndex = 0;
        while ((m = _REASONING_MARKERS_RE.exec(text)) !== null) {
            lastIdx = m.index + m[0].length;
        }
        if (lastIdx >= 0) {
            const answer = text.slice(lastIdx).trim();
            // High marker density in first 200 chars = pure reasoning, no real answer
            const first200 = text.slice(0, 200);
            _REASONING_MARKERS_RE.lastIndex = 0;
            let density = 0;
            while (_REASONING_MARKERS_RE.exec(first200) !== null) density++;
            if (density >= 3 && answer.length < 100) return text;
            // After last marker — if remaining text is short, it's still reasoning
            if (answer.length < 30) return text;
            if (answer) return answer;
        }
    }
    // Check for markdown plan lines - if ALL non-empty lines start with "** ",
    // the model produced only a plan and no real answer.
    const lines = text.split('\n').map(l => l.trim()).filter(l => l.length > 0);
    if (lines.length > 0 && lines.every(l => /^\s*\*\*\s+\w/.test(l))) {
        return '';
    }
    return text;
}

// -- stream_token -----------------------------------------------------
// Per-token DOM renders and sessionStorage writes are throttled:
// a fast stream of thousands of tokens must not block the main thread
// with a full-buffer strip + full-buffer storage write on every token
// (O(n^2) work — froze the UI and made long answers appear all at once).

const STREAM_RENDER_INTERVAL = 120;  // ms between content re-renders
const STREAM_SAVE_INTERVAL = 500;    // ms between sessionStorage writes
const STREAM_SAVE_MAX_LEN = 16384;   // max chars persisted for recovery

// A tool call is not streamed as content: the model composes the whole call and
// the server delivers it at the end, so a round can be silent for minutes. The
// indicator must keep counting even with no tokens — measured 2026-12-12, a
// 24 KB page showed "0.2 tok/s" for seven minutes and looked frozen.
let _streamClock = null;

function _formatStreamElapsed(ms) {
    const total = Math.max(0, Math.floor(ms / 1000));
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    const tail = String(s).padStart(2, '0');
    if (h > 0) return h + ':' + String(m).padStart(2, '0') + ':' + tail;
    return m + ':' + tail;
}

function _updateStreamIndicators() {
    const nodes = document.querySelectorAll('.assistant-message[data-streaming="true"]');
    if (!nodes.length) {
        if (_streamClock) { clearInterval(_streamClock); _streamClock = null; }
        return;
    }
    const now = Date.now();
    nodes.forEach(function (node) {
        const indicator = node.querySelector('.streaming-indicator');
        if (!indicator) return;
        const start = parseInt(node.dataset.startTime || '', 10) || now;
        const content = node.querySelector('.message-content');
        const chars = content ? content.textContent.length : 0;
        const elapsed = Math.max(0.5, (now - start) / 1000);
        let label = '⚡ ' + t('generating') + ' ' + _formatStreamElapsed(now - start);
        if (chars > 0) {
            label += ' · ' + (Math.round(chars / 3) / elapsed).toFixed(1) + t('tps_suffix');
        }
        indicator.textContent = label;
    });
}

function _ensureStreamClock() {
    if (_streamClock) return;
    _streamClock = setInterval(_updateStreamIndicators, 500);
}

function onStreamToken(data) {
    if (!data || !data.task_id || !data.token) return;
    dlog('onStreamToken:', data.task_id, 'token len:', data.token.length);

    let reqInfo = pendingRequestIds[data.task_id];
    if (!reqInfo) {
        // After page refresh, pendingRequestIds is empty - create entry on first token
        reqInfo = {
            sessionId: data.session_id,
            timestamp: Date.now(),
            accumulatedContent: '',
            streamStartTime: Date.now(),
            lastRender: 0,
            lastSave: 0
        };
        pendingRequestIds[data.task_id] = reqInfo;
    }
    // Entries pre-registered by trackPendingRequest() (send flow) carry only
    // {sessionId, timestamp} - initialize missing throttle fields here, or
    // "now - undefined" is NaN and both throttles below never fire
    // (symptom: streaming indicator ticks but content stays empty until done).
    if (reqInfo.lastRender === undefined) reqInfo.lastRender = 0;
    if (reqInfo.lastSave === undefined) reqInfo.lastSave = 0;

    // Accumulate content
    if (!reqInfo.accumulatedContent) {
        reqInfo.accumulatedContent = '';
        reqInfo.streamStartTime = Date.now();
    }
    reqInfo.accumulatedContent += data.token;

    var now = Date.now();

    // Persist to sessionStorage for recovery after page reload (throttled,
    // capped — keeps a fast long stream from hogging the main thread).
    if (now - reqInfo.lastSave >= STREAM_SAVE_INTERVAL) {
        reqInfo.lastSave = now;
        var persistContent = reqInfo.accumulatedContent.length > STREAM_SAVE_MAX_LEN
            ? reqInfo.accumulatedContent.slice(-STREAM_SAVE_MAX_LEN)
            : reqInfo.accumulatedContent;
        _saveStreamToSessionStorage(data.task_id, data.session_id, persistContent);
    }

    // Only update DOM for active session
    if (data.session_id !== currentSessionId) return;
    // Task conversation is open in the main window — the stream is persisted
    // (sessionStorage above) and rendered by loadMessages after the view
    // closes; appending its tokens into the task view would interleave two
    // conversations in one container.
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return;

    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;

    let streamMsg = chatMessages.querySelector('.assistant-message[data-streaming="true"]');

    if (!streamMsg) {
        // Remove task-progress indicator ("Loading the model...") once
        // the first stream_token arrives — the model is now responding.
        _removeProgressElement(data.task_id);

        // Create new message element with proper structure
        streamMsg = document.createElement('div');
        streamMsg.className = 'assistant-message bot-message';
        streamMsg.setAttribute('data-streaming', 'true');
        streamMsg.setAttribute('data-task-id', data.task_id);
        streamMsg.setAttribute('data-role', 'assistant');
        streamMsg.dataset.sessionId = data.session_id;
        streamMsg.dataset.startTime = String(reqInfo.timestamp || reqInfo.streamStartTime || Date.now());
        // Keep the stage/progress line below the message it belongs to. When a
        // queued task starts before the chat finishes its answer (music/video),
        // its progress element already exists in the container; appending the
        // answer after it put «Generating music…» above the message.
        const existingProgress = chatMessages.querySelector('.task-progress');
        if (existingProgress) {
            chatMessages.insertBefore(streamMsg, existingProgress);
        } else {
            chatMessages.appendChild(streamMsg);
        }
        if (typeof window.refreshRegenerateButtons === 'function') window.refreshRegenerateButtons();

        // Header with timestamp, streaming indicator, cancel button
        const headerDiv = document.createElement('span');
        headerDiv.className = 'message-header';

        const timeSpan = document.createElement('span');
        timeSpan.textContent = '📅 ' + formatFullDateTime(new Date().toISOString());
        headerDiv.appendChild(timeSpan);

        const indicatorSpan = document.createElement('span');
        indicatorSpan.className = 'streaming-indicator blink';
        indicatorSpan.textContent = '⚡ ' + t('generating');
        headerDiv.appendChild(indicatorSpan);

        streamMsg.appendChild(headerDiv);

        // Content div
        const contentDiv = document.createElement('div');
        contentDiv.className = 'message-content';
        streamMsg.appendChild(contentDiv);

        _showHeaderCancelButton(data.task_id);
    }

    // Update content (strip thinking tags and generic reasoning for display).
    // Throttled: the strip runs over the whole accumulated buffer, so doing it
    // on every token is O(n^2) and starves the renderer on long responses.
    if (now - reqInfo.lastRender >= STREAM_RENDER_INTERVAL) {
        reqInfo.lastRender = now;
        const contentDiv = streamMsg.querySelector('.message-content');
        if (contentDiv) {
            contentDiv.textContent = _stripGenericReasoning(_stripThinkingTags(reqInfo.accumulatedContent));
            if (isNearBottom(chatMessages)) scrollToBottom(chatMessages);
        }
    }

    // Live clock and text-speed estimate: the interval keeps counting while the
    // model composes a tool call and no content token arrives at all.
    _ensureStreamClock();
}

function _saveStreamToSessionStorage(taskId, sessionId, content) {
    try {
        sessionStorage.setItem('stream_' + taskId, JSON.stringify({
            sessionId: sessionId,
            content: content,
            timestamp: Date.now()
        }));
    } catch (e) {
        // sessionStorage full or unavailable - ignore
    }
}

function _clearStreamFromSessionStorage(taskId) {
    try {
        sessionStorage.removeItem('stream_' + taskId);
    } catch (e) {
        // ignore
    }
}

function restoreStreamingFromSessionStorage() {
    if (!currentSessionId) return;
    // The Tasks tab owns the main window (task view or empty state) — do not
    // paint streaming chat elements into it.
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return;
    const keysToRemove = [];
    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;

    for (var i = 0; i < sessionStorage.length; i++) {
        var key = sessionStorage.key(i);
        if (!key || !key.startsWith('stream_')) continue;
        try {
            var saved = JSON.parse(sessionStorage.getItem(key));
            if (!saved || !saved.sessionId || !saved.content) {
                keysToRemove.push(key);
                continue;
            }
            if (saved.sessionId !== currentSessionId) {
                keysToRemove.push(key);
                continue;
            }
            // Restore DOM for this session
            var existing = chatMessages.querySelector('[data-task-id="' + key.replace('stream_', '') + '"]');
            if (existing) {
                keysToRemove.push(key);
                continue;
            }
            var taskId = key.replace('stream_', '');
            var msgDiv = document.createElement('div');
            msgDiv.className = 'assistant-message bot-message';
            msgDiv.setAttribute('data-streaming', 'true');
            msgDiv.setAttribute('data-task-id', taskId);
            msgDiv.setAttribute('data-role', 'assistant');
            msgDiv.dataset.sessionId = currentSessionId;
            msgDiv.dataset.startTime = String(saved.timestamp || Date.now());
            chatMessages.appendChild(msgDiv);
            if (typeof window.refreshRegenerateButtons === 'function') window.refreshRegenerateButtons();

            var headerDiv = document.createElement('span');
            headerDiv.className = 'message-header';

            var timeSpan = document.createElement('span');
            timeSpan.textContent = '📅 ' + formatFullDateTime(new Date(saved.timestamp).toISOString());
            headerDiv.appendChild(timeSpan);

            var indicatorSpan = document.createElement('span');
            indicatorSpan.className = 'streaming-indicator blink';
            indicatorSpan.textContent = '⚡ ' + t('generating');
            headerDiv.appendChild(indicatorSpan);

            msgDiv.appendChild(headerDiv);

            var contentDiv = document.createElement('div');
            contentDiv.className = 'message-content';
            contentDiv.textContent = saved.content;
            msgDiv.appendChild(contentDiv);

            _showHeaderCancelButton(taskId);

            // Re-register in pendingRequestIds
            if (!pendingRequestIds[taskId]) {
                pendingRequestIds[taskId] = {
                    sessionId: currentSessionId,
                    timestamp: saved.timestamp,
                    accumulatedContent: saved.content,
                    streamStartTime: Date.now()
                };
            }
            _ensureStreamClock();
        } catch (e) {
            keysToRemove.push(key);
        }
    }
    // Clean stale keys
    for (var j = 0; j < keysToRemove.length; j++) {
        try { sessionStorage.removeItem(keysToRemove[j]); } catch (e) {}
    }
}

// -- result_completed -------------------------------------------------

// When a voice request triggers deep analysis (RLM), the backend re-queues a
// plain text/image task in addition to the RLM trace. Its re-queued
// request_id (captured from the transcription SSE) is suppressed here so the
// plain answer is NOT rendered next to the deep-analysis trace ("instead of
// a plain answer"). In-memory only: a page refresh between transcription and
// completion falls back to the normal render (acceptable edge case).
const rlmSuppressedResultIds = new Set();

function onResultCompleted(data) {
    if (!data || !data.task_id) return;
    dlog('onResultCompleted:', data.task_id, data.status);

    // Suppressed re-queued plain task: clean up indicators and queue state but
    // do NOT render the answer (deep-analysis trace already replaced it).
    if (rlmSuppressedResultIds.has(data.task_id)) {
        rlmSuppressedResultIds.delete(data.task_id);
        _hideHeaderCancelButton();
        _removeProgressElement(data.task_id);
        _clearStreamFromSessionStorage(data.task_id);
        const suppressedSessionId = data.session_id || (data.result && data.result.session_id) || null;
        if (suppressedSessionId) {
            setLocalTranscribing(suppressedSessionId, false);
            clearSessionQueue(suppressedSessionId);
        }
        clearPendingRequest(data.task_id);
        setTimeout(fetchQueueStatus, 500);
        return;
    }

    _hideHeaderCancelButton();

    // Clean up progress indicators
    _removeProgressElement(data.task_id);
    const barEl = document.querySelector('.video-progress-bar[data-task-id="' + data.task_id + '"]');
    if (barEl) barEl.remove();
    const previewEl = document.querySelector('.image-preview-container[data-task-id="' + data.task_id + '"]');
    if (previewEl) previewEl.remove();

    const reqInfo = pendingRequestIds[data.task_id];
    if (!reqInfo) {
        // After page refresh, pendingRequestIds is empty (in-memory, not persisted).
        // The result may still carry a valid response - display it and clean up.
        const existingMsg = document.querySelector('[data-task-id="' + data.task_id + '"]');
        if (existingMsg && existingMsg.hasAttribute('data-streaming')) existingMsg.remove();
        _clearStreamFromSessionStorage(data.task_id);
        const sessionId = data.session_id || (data.result && data.result.session_id) || null;
        if (data.status === 'completed' && data.result) {
            handleCompletedResult(data.result, sessionId);
        } else if (data.status === 'error') {
            handleErrorResult(data, sessionId);
        }
        return;
    }

    const expectedSessionId = reqInfo.sessionId;

    // Re-queue case (RAG/video/image): the task completed but spawned a new queue
    // entry with a different request_id. The old streaming message in the DOM is
    // just an intermediate placeholder — remove it so the new task's streaming
    // message doesn't create a duplicate.
    if (data.result && data.result.status === 'queued' && data.result.request_id) {
        const oldMsg = document.querySelector('.assistant-message[data-task-id="' + data.task_id + '"]');
        if (oldMsg) oldMsg.remove();
        _clearStreamFromSessionStorage(data.task_id);
        clearPendingRequest(data.task_id);
        trackPendingRequest(data.result.request_id, expectedSessionId);
        // Keep processing=true locally — don't call fetchQueueStatus() here
        // because it rebuilds sessionQueueInfo from scratch. If the server
        // hasn't registered the new reasoning task yet, it would overwrite
        // processing=true with false, causing ⚡ to flicker off in the sidebar.
        // The normal 5s poll will sync with the server shortly.
        sessionQueueInfo[expectedSessionId] = { processing: true, queued: 0, queue_position: 0, has_transcribing: false };
        if (typeof updateStatusCounter === 'function') updateStatusCounter();
        return;
    }

    // Handle streamed completion differently
    if (reqInfo.accumulatedContent !== undefined) {
        finalizeStreamedMessage(data, reqInfo, expectedSessionId);
        return;
    }

    clearPendingRequest(data.task_id);

    if (data.status === 'completed' && data.result) {
        handleCompletedResult(data.result, expectedSessionId);
    } else if (data.status === 'error') {
        handleErrorResult(data, expectedSessionId);
    }
}

function onStreamCancelled(data) {
    if (!data || !data.task_id) return;
    dlog('onStreamCancelled:', data.task_id);

    // The result_completed will follow shortly - let finalizeStreamedMessage handle cleanup.
    // Just mark the DOM as cancelled.
    const streamMsg = document.querySelector('.assistant-message[data-streaming="true"]');
    if (streamMsg) {
        // Update header: show cancelled label
        const indicator = streamMsg.querySelector('.streaming-indicator');
        if (indicator) {
            indicator.className = 'cancelled-label';
            indicator.textContent = '⚠️ ' + t('cancelled');
        }
    }
    _hideHeaderCancelButton();
    _clearStreamFromSessionStorage(data.task_id);
}

function finalizeStreamedMessage(data, reqInfo, expectedSessionId) {
    _hideHeaderCancelButton();
    const resultSessionId = data.result?.session_id || data.session_id || expectedSessionId;
    const taskId = data.task_id || reqInfo.taskId;

    // Update sessions count
    if (resultSessionId && sessionsData[resultSessionId]) {
        sessionsData[resultSessionId].message_count = (sessionsData[resultSessionId].message_count || 0) + 1;
        sessionsData[resultSessionId].updated_at = new Date().toISOString();
        delete newMessageIndicators[resultSessionId];
        if (data.result && typeof accumulateSessionTokens === 'function') {
            accumulateSessionTokens(resultSessionId, data.result.prompt_tokens, data.result.completion_tokens);
        }
        if (data.result && Number(data.result.prompt_tokens) > 0 && resultSessionId === expectedSessionId
            && typeof window.updateContextUsage === 'function') {
            window.updateContextUsage(data.result.context_tokens || data.result.prompt_tokens);
        }
    }

    // Find stream message by task-id (more reliable than generic [data-streaming])
    const streamMsg = document.querySelector('.assistant-message[data-task-id="' + taskId + '"]');
    if (streamMsg) {
        streamMsg.removeAttribute('data-streaming');
        streamMsg.removeAttribute('data-task-id');
        if (data.result?.message_id) {
            streamMsg.dataset.messageId = data.result.message_id;
            displayedMessageIds.add(data.result.message_id);
        }
        // Remove streaming-only elements
        var indicator = streamMsg.querySelector('.streaming-indicator');
        if (indicator) indicator.remove();
        var cancelledLabel = streamMsg.querySelector('.cancelled-label');
        if (cancelledLabel) cancelledLabel.remove();

        // Rebuild header with metadata from result
        var result = data.result;
        if (result) {
            var oldHeader = streamMsg.querySelector('.message-header');
            if (oldHeader) {
                var newHeader = document.createElement('span');
                newHeader.className = 'message-header';

                // Timestamp
                var ts = result.assistant_timestamp || new Date().toISOString();
                newHeader.innerHTML = '📅 ' + formatFullDateTime(ts);

                // Model name
                if (result.model_used) {
                    var shortModel = (result.model_used.split('/').pop() || result.model_used).replace(/\.gguf$/i, '');
                    var emoji = getModelEmoji(result.model_type);
                    var modelSpan = document.createElement('span');
                    modelSpan.className = 'text-muted';
                    modelSpan.textContent = ' | ' + emoji + shortModel;
                    newHeader.appendChild(modelSpan);
                }

                // Response time
                if (result.response_time) {
                    var duration = formatResponseDuration(result.response_time);
                    if (duration) {
                        var langSuffix = t('seconds_suffix');
                        var timeSpan = document.createElement('span');
                        timeSpan.className = 'text-muted';
                        timeSpan.textContent = ' | ⏱️ ' + duration + langSuffix + ' |';
                        newHeader.appendChild(timeSpan);

                        // Token usage counters (▲ outgoing requests / ▼
                        // incoming answers) — between the ⏱️ time and 🚀 tps
                        // segments of the header.
                        var tokenHTML = tokenStatsHTML(result.prompt_tokens, result.completion_tokens);
                        if (tokenHTML) {
                            var tokenHolder = document.createElement('span');
                            tokenHolder.innerHTML = tokenHTML;
                            newHeader.appendChild(tokenHolder);
                        }

                        // Tokens per second
                        if (result.completion_tokens) {
                            var tps = (result.completion_tokens / parseFloat(duration)).toFixed(1);
                            var tpsSpan = document.createElement('span');
                            tpsSpan.className = 'text-muted';
                            tpsSpan.textContent = ' 🚀 ' + tps + t('tps_suffix') + ' |';
                            newHeader.appendChild(tpsSpan);
                        }
                    }
                }

                // Response style emoji
                if (result.response_style) {
                    var styleEmoji = getResponseStyleEmoji(result.response_style);
                    if (styleEmoji) {
                        var styleLabel = t('response_style_' + result.response_style) || result.response_style;
                        var styleSpan = document.createElement('span');
                        styleSpan.className = 'response-style-indicator';
                        styleSpan.title = styleLabel;
                        styleSpan.textContent = styleEmoji;
                        newHeader.appendChild(styleSpan);
                    }
                }

                // TTS button
                var ttsBtn = document.createElement('button');
                ttsBtn.className = 'tts-button';
                ttsBtn.title = t('speak');
                ttsBtn.textContent = '🗣️';
                newHeader.appendChild(ttsBtn);

                // Copy button
                var copyBtn = document.createElement('button');
                copyBtn.className = 'copy-message-button';
                copyBtn.title = t('copy_text');
                copyBtn.textContent = '📋';
                newHeader.appendChild(copyBtn);

                oldHeader.replaceWith(newHeader);

                // Attach TTS click handler
                ttsBtn = newHeader.querySelector('.tts-button');
                if (ttsBtn) {
                    ttsBtn.removeAttribute('onclick');
                    ttsBtn.addEventListener('click', function(e) {
                        e.preventDefault();
                        if (window.IS_RELOADING) return;
                        var fn = window.playTTS || playTTS;
                        if (typeof fn === 'function') fn(ttsBtn, streamMsg);
                    });
                }

                // Attach copy button click handler
                copyBtn = newHeader.querySelector('.copy-message-button');
                if (copyBtn) {
                    copyBtn.addEventListener('click', function(e) {
                        e.preventDefault();
                        if (window.IS_RELOADING) return;
                        var rawText = streamMsg.dataset.rawText || streamMsg.dataset.cleanText || result.response;
                        if (!rawText) return;
                        copyToClipboard(rawText).then(function(success) {
                            var originalHTML = copyBtn.innerHTML;
                            var originalTitle = copyBtn.title;
                            if (success) {
                                copyBtn.innerHTML = '✓';
                                copyBtn.title = t('copied');
                                setTimeout(function() {
                                    copyBtn.innerHTML = originalHTML;
                                    copyBtn.title = originalTitle;
                                }, 2000);
                            }
                        });
                    });
                }
            }
        }

        // Set raw text for copy button (strip thinking tags and generic reasoning)
        if (result && result.response) {
            streamMsg.setAttribute('data-raw-text', _stripGenericReasoning(_stripThinkingTags(result.response)));
        }

        // Replace content with full rendered markdown (sanitized to prevent XSS)
        var contentDiv = streamMsg.querySelector('.message-content');
        var chatMessages = document.getElementById('chat-messages');
        var wasAtBottom = isNearBottom(chatMessages);
        if (contentDiv && result && result.response) {
            var cleanResponse = _stripGenericReasoning(_stripThinkingTags(result.response));
            contentDiv.innerHTML = DOMPurify.sanitize(
            typeof wrapBareHtmlDocument === 'function' ? marked.parse(wrapBareHtmlDocument(cleanResponse)) : marked.parse(cleanResponse),
            { FORBID_TAGS: ['style', 'html', 'head', 'body', 'meta', 'link', 'title', 'base'] }
        );
            if (typeof makeCitationLinksClickable === 'function') makeCitationLinksClickable(contentDiv);
            if (typeof makeLinksOpenInNewTab === 'function') makeLinksOpenInNewTab(contentDiv);
        } else if (contentDiv && result && result.error) {
            // Show error in streaming message if no response text
            contentDiv.innerHTML = DOMPurify.sanitize(result.error);
        }
        // The live path renders markdown itself, so a drawing pasted into the
        // answer (a ```svg block) needs the same viewer the reload path gets —
        // without it the block showed as code until F5.
        if (contentDiv && typeof window.enhanceSvgBlocks === 'function') {
            window.enhanceSvgBlocks(contentDiv);
        }

        // Display file attachments (image, video) from result if present
        if (result && (result.file_path || result.file_data)) {
            var fileUrl = '';
            if (result.file_path) {
                fileUrl = '/api/files/' + result.file_path;
            } else if (result.file_data) {
                fileUrl = 'data:' + (result.file_type || 'application/octet-stream') + ';base64,' + result.file_data;
            }
            if (fileUrl && result.file_type) {
                if (result.file_type.startsWith('image/')) {
                    var existingImg = streamMsg.querySelector('.image-container');
                    if (!existingImg) {
                        var imgContainer = document.createElement('div');
                        imgContainer.className = 'image-container';
                        var img = document.createElement('img');
                        img.src = fileUrl;
                        img.loading = 'lazy';
                        img.className = 'attached-image';
                        img.alt = result.file_name || t('image');
                        img.title = t('click_to_enlarge');
                        img.onclick = function() { openImageModal(this.src, result.file_name || t('image')); };
                        imgContainer.appendChild(img);
                        streamMsg.appendChild(imgContainer);
                    }
                } else if (result.file_type.startsWith('video/')) {
                    var existingVideo = streamMsg.querySelector('video');
                    if (!existingVideo) {
                        var video = document.createElement('video');
                        video.controls = true;
                        video.preload = 'metadata';
                        video.src = fileUrl;
                        video.style.maxWidth = '100%';
                        video.style.maxHeight = '400px';
                        streamMsg.appendChild(video);
                    }
                }
            }
        }

        if (typeof updateLastVisit === 'function') updateLastVisit(currentSessionId);
        if (typeof window.ensureMessageActions === 'function') window.ensureMessageActions(streamMsg);
        if (result && result.branch && typeof window.applyBranchMetadata === 'function') {
            window.applyBranchMetadata(streamMsg, Object.assign({ id: result.message_id }, result.branch));
        }
        if (typeof addCopyButtonsToMessage === 'function') addCopyButtonsToMessage(streamMsg);
        scrollToBottom(chatMessages);
    } else if (resultSessionId === currentSessionId && data.result?.response) {
        // Task view open: skip the DOM render (message persisted; reloads with
        // the session) — without this guard the streamed chat answer would be
        // appended into the open task conversation.
        if (typeof isTaskViewActive === 'function' && isTaskViewActive()) {
            return;
        }
        // Fallback: create the message via displayMessage
            window.displayMessage('assistant', data.result.response, null, null, null, null,
                data.result.assistant_timestamp || new Date().toISOString(),
                data.result.response_time, data.result.model_used,
                null, null, null, null, data.result.message_id,
                data.result.response_style, data.result.completion_tokens,
                data.result.file_size, data.result.model_type, data.result.prompt_tokens);
    }

    if (resultSessionId && resultSessionId !== currentSessionId) {
        setNewMessageIndicator(resultSessionId, true);
    }

    // Cleanup - but don't clear pending request if task was requeued
    if (resultSessionId) {
        setLocalTranscribing(resultSessionId, false);
        clearSessionQueue(resultSessionId);
        setTimeout(fetchQueueStatus, 500);
    }
    var wasRequeued = data.result && data.result.status === 'queued' && data.result.request_id;
    if (!wasRequeued) {
        clearPendingRequest(taskId);
    }
    _clearStreamFromSessionStorage(taskId);
}

function trackPendingRequest(requestId, sessionId, persist = true) {
    pendingRequestIds[requestId] = { sessionId: sessionId, timestamp: Date.now() };
    if (!persist) return;
    // Persist to sessionStorage so status indicators survive session switches
    try {
        const stored = JSON.parse(sessionStorage.getItem('pendingRequests') || '{}');
        stored[requestId] = { sessionId: sessionId, timestamp: Date.now() };
        sessionStorage.setItem('pendingRequests', JSON.stringify(stored));
    } catch (e) { /* ignore */ }
}

function restorePendingRequests() {
    try {
        const stored = JSON.parse(sessionStorage.getItem('pendingRequests') || '{}');
        const now = Date.now();
        for (const [reqId, info] of Object.entries(stored)) {
            // Only restore if not too old (5 minutes)
            if (!pendingRequestIds[reqId] && now - info.timestamp < 5 * 60 * 1000) {
                pendingRequestIds[reqId] = info;
            }
        }
    } catch (e) { /* ignore */ }
}

function verifyPendingRequests() {
    // On SSE reconnect, check if any pending tasks already completed on the server.
    // Fixes stuck hourglasses when result_completed event was lost during disconnection.
    const ids = Object.keys(pendingRequestIds);
    if (ids.length === 0) return;

    ids.forEach(function (reqId) {
        fetchWithCSRF('/api/queue/result/' + reqId)
            .then(function (resp) { return resp.json(); })
            .then(function (data) {
                if (data.status === 'completed' && data.result) {
                    const info = pendingRequestIds[reqId];
                    const sessionId = info ? info.sessionId : null;
                    clearPendingRequest(reqId);
                    handleCompletedResult(data.result, sessionId);
                } else if (data.status === 'error') {
                    const info = pendingRequestIds[reqId];
                    const sessionId = info ? info.sessionId : null;
                    clearPendingRequest(reqId);
                    handleErrorResult(data, sessionId);
                }
                // 'pending' means still running - leave it in pendingRequestIds
            })
            .catch(function () { /* ignore network errors */ });
    });
}

function clearPendingRequest(requestId) {
    delete pendingRequestIds[requestId];
    try {
        const stored = JSON.parse(sessionStorage.getItem('pendingRequests') || '{}');
        delete stored[requestId];
        sessionStorage.setItem('pendingRequests', JSON.stringify(stored));
    } catch (e) { /* ignore */ }
}

// -- RLM trace summary -------------------------------------------------
// The RLM result carries rlm_trace_task_id / rlm_steps in extra. The full
// per-step trace lives in the Redis key rlm_trace:<task_id> (not exposed via
// API), so for now we render only a collapsible steps summary attached to
// the last assistant message.
function appendRlmTraceBlock(steps) {
    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;
    const assistantMsgs = chatMessages.querySelectorAll('.assistant-message');
    const lastAssistant = assistantMsgs.length ? assistantMsgs[assistantMsgs.length - 1] : null;
    if (!lastAssistant || lastAssistant.querySelector('.rlm-trace')) return;

    const details = document.createElement('details');
    details.className = 'rlm-trace';
    const summary = document.createElement('summary');
    summary.textContent = t('rlm_trace_summary').replace('%s', steps);
    details.appendChild(summary);
    lastAssistant.appendChild(details);
    if (isNearBottom(chatMessages)) scrollToBottom(chatMessages);
}

function handleCompletedResult(result, expectedSessionId) {
    const resultSessionId = result.session_id || expectedSessionId;
    _removeSessionProgress(resultSessionId);

    // Update sessionsData count to keep sidebar in sync
    if (resultSessionId && sessionsData[resultSessionId]) {
        sessionsData[resultSessionId].message_count = (sessionsData[resultSessionId].message_count || 0) + 1;
        sessionsData[resultSessionId].updated_at = new Date().toISOString();
        delete newMessageIndicators[resultSessionId];
        if (typeof accumulateSessionTokens === 'function') {
            accumulateSessionTokens(resultSessionId, result.prompt_tokens, result.completion_tokens);
        }
        // A non-streamed answer (image, SVG, camera, RLM) never reaches
        // finalizeStreamedMessage, so this is its only chance to fill the badge.
        if (Number(result.prompt_tokens) > 0 && resultSessionId === currentSessionId
            && typeof window.updateContextUsage === 'function') {
            window.updateContextUsage(result.context_tokens || result.prompt_tokens);
        }
    }

    // Transcription result - may spawn chained processing
    if (result.transcribed_text !== undefined && result.transcribed_text !== null) {
        handleTranscriptionResult(result, resultSessionId, expectedSessionId);
        return;
    }

    // Error result
    if (result.error) {
        if (resultSessionId === currentSessionId
            && !(typeof isTaskViewActive === 'function' && isTaskViewActive())) {
            // Error headers intentionally get no ⏱️/🚀/🤖 - pass null for
            // responseTime and modelName='system'.
            window.displayMessage('assistant', result.error, null, null, null, null,
                result.assistant_timestamp || new Date().toISOString(), null, 'system',
                null, null, null, null, result.message_id, null, null, null, 'system');
        }
        if (resultSessionId) setLocalTranscribing(resultSessionId, false);
        clearSessionQueue(resultSessionId);
        setTimeout(fetchQueueStatus, 500);
        return;
    }

    // Multiple messages (camera tasks)
    if (result.messages) {
        handleCameraResult(result, resultSessionId);
        return;
    }

    // Re-queue case: task completed but created a new queue entry (e.g., video from text)
    if (result.status === 'queued' && result.request_id) {
        trackPendingRequest(result.request_id, resultSessionId);
        sessionQueueInfo[resultSessionId] = { processing: true, queued: 0, queue_position: 0, has_transcribing: false };
        if (typeof updateStatusCounter === 'function') updateStatusCounter();
        if (typeof fetchQueueStatus === 'function') fetchQueueStatus();
        return;
    }

    // Single response (text / image gen)
    if (result.response) {
        if (result.message_id && displayedMessageIds.has(result.message_id)) {
            dlog('Skipping duplicate response by ID', result.message_id);
        } else {
            let responseTime = result.response_time;
            let modelUsed = result.model_used;

            if (result.mm_time && result.gen_time) {
                responseTime = { mm_time: result.mm_time, gen_time: result.gen_time, mm_model: result.mm_model, gen_model: result.gen_model };
                modelUsed = result.gen_model;
            }

            if (resultSessionId === currentSessionId
                && !(typeof isTaskViewActive === 'function' && isTaskViewActive())) {
                var shownMessage = window.displayMessage('assistant', result.response, result.file_data,
                    result.file_type, result.file_name, result.file_path,
                    result.assistant_timestamp || new Date().toISOString(), responseTime, modelUsed,
                    null, null, null, null, result.message_id,
                    result.response_style, result.completion_tokens,
                    result.file_size, result.model_type, result.prompt_tokens);
                if (shownMessage && result.branch && typeof window.applyBranchMetadata === 'function') {
                    window.applyBranchMetadata(shownMessage, Object.assign({ id: result.message_id }, result.branch));
                }
                if (result.rlm_trace_task_id && typeof result.rlm_steps === 'number') {
                    appendRlmTraceBlock(result.rlm_steps);
                }
                if (typeof updateLastVisit === 'function') updateLastVisit(currentSessionId);
            } else {
                setNewMessageIndicator(resultSessionId, true);
            }
        }
        if (resultSessionId) setLocalTranscribing(resultSessionId, false);
        clearSessionQueue(resultSessionId);
        setTimeout(fetchQueueStatus, 500);
        return;
    }

    // No recognizable payload - clean up anyway
    if (resultSessionId) {
        setLocalTranscribing(resultSessionId, false);
        clearSessionQueue(resultSessionId);
        setTimeout(fetchQueueStatus, 500);
    }
}

function handleTranscriptionResult(result, resultSessionId, expectedSessionId) {
    if (resultSessionId === currentSessionId
        && !(typeof isTaskViewActive === 'function' && isTaskViewActive())) {
        // A file kept as a soundtrack is never transcribed, so there is no row to
        // show; the placeholder used to surface as a real "transcribed" answer
        // (measured 2026-12-02: a "transcribed" row with an empty transcript).
        if (result.transcribed_text
            && (!result.transcribed_message_id || !displayedMessageIds.has(result.transcribed_message_id))) {
            const transcribedText = result.transcribed_text;
            var transcribedContent = JSON.stringify({prefix: '🎤 ' + t('transcribed') + ': ', text: transcribedText});
            window.displayMessage('assistant', transcribedContent, null, null, null, null,
                result.assistant_timestamp || new Date().toISOString(), result.response_time, 'whisper',
                null, null, null, null, result.transcribed_message_id, null, null, null, 'whisper');
            if (result.transcribed_message_id) displayedMessageIds.add(result.transcribed_message_id);
        }

        // Voice-triggered deep analysis: if a voice request was queued while
        // the RLM toggle was ON, start the analysis with the transcribed text
        // instead of continuing the plain (non-RLM) send flow. Clear the flag
        // first so a second delivery (SSE vs session polling) cannot start
        // deep analysis twice.
        if (window.rlmAwaitingVoice) {
            const rlmToggle = document.getElementById('rlm-toggle');
            const docIds = (typeof window.getSelectedDocIds === 'function') ? window.getSelectedDocIds() : [];
            if (rlmToggle && rlmToggle.checked && (docIds.length > 0 || window.rlmAwaitingVoiceImage)) {
                // The re-queued plain task (whose request_id travels in the
                // transcription SSE) must not render: the deep-analysis trace
                // replaces it. Suppress that task_id so onResultCompleted
                // skips the plain answer.
                if (result.request_id) rlmSuppressedResultIds.add(result.request_id);
                window.rlmAwaitingVoice = false;
                // The RLM request replaces the normal response: do not track
                // the re-queued plain task or send the transcribed text through
                // the plain flow. sendRlmAnalysis() consumes the saved image
                // reference (rlmAwaitingVoiceImage) before we clear it below.
                sendRlmAnalysis(result.transcribed_text || '');
                setLocalTranscribing(resultSessionId, false);
                window.rlmAwaitingVoiceImage = null;
                return;
            }
            // No documents/image remain selected at transcription time: the
            // voice is already queued, so its answer arrives as an ordinary
            // reply. Say why deep analysis did not start instead of only
            // un-checking the toggle.
            window.rlmAwaitingVoice = false;
            window.rlmAwaitingVoiceImage = null;
            if (rlmToggle) rlmToggle.checked = false;
            if (typeof updateRlmToggleCount === 'function') updateRlmToggleCount();
            if (resultSessionId === currentSessionId
                && !(typeof isTaskViewActive === 'function' && isTaskViewActive())) {
                window.displayMessage('assistant', '⚠️ ' + t('rlm_needs_documents'), null, null, null, null,
                    new Date().toISOString(), null, 'system', null, null, null, null, null, null, null, null, 'system');
            }
        }

        if (result.request_id) {
            trackPendingRequest(result.request_id, resultSessionId);
            sessionQueueInfo[resultSessionId] = { processing: true, queued: 0, queue_position: 0, has_transcribing: false };
            window.updateStatusCounter();
            if (typeof fetchQueueStatus === 'function') fetchQueueStatus();
        } else {
            // Audio file - no further processing, clear ⚡
            clearSessionQueue(resultSessionId);
            if (typeof fetchQueueStatus === 'function') fetchQueueStatus();

            // Also clear the safety‑valve cache to force UI redraw
            if (typeof updateSessionsListFromData === 'function') {
                window._lastSessionsJson = null;
                updateSessionsListFromData();
            }
        }
        setLocalTranscribing(resultSessionId, false);
    } else {
        if (result.request_id) {
            trackPendingRequest(result.request_id, resultSessionId);
        } else {
            setNewMessageIndicator(resultSessionId, true);
        }
        setLocalTranscribing(resultSessionId, false);
        window.updateStatusCounter();
    }
}

function handleCameraResult(result, resultSessionId) {
    const cameraSessionId = result.session_id || resultSessionId;
    if (cameraSessionId === currentSessionId
        && !(typeof isTaskViewActive === 'function' && isTaskViewActive())) {
        for (const msg of result.messages) {
            if (msg.message_id && displayedMessageIds.has(msg.message_id)) continue;
            window.displayMessage('assistant', msg.response, msg.file_data, msg.file_type, msg.file_name, msg.file_path,
                msg.assistant_timestamp, msg.response_time, msg.model_used,
                null, null, null, null, msg.message_id, msg.response_style,
                msg.completion_tokens, msg.file_size, msg.model_type, msg.prompt_tokens);
        }
        if (typeof updateLastVisit === 'function') updateLastVisit(currentSessionId);
    } else if (cameraSessionId) {
        setNewMessageIndicator(cameraSessionId, true);
    }
    if (resultSessionId) setLocalTranscribing(resultSessionId, false);
    clearSessionQueue(resultSessionId);
    setTimeout(fetchQueueStatus, 500);
}

function handleErrorResult(data, expectedSessionId) {
    const errorSessionId = data.result?.session_id || expectedSessionId;
    _removeSessionProgress(errorSessionId);
    if (errorSessionId === currentSessionId
        && !(typeof isTaskViewActive === 'function' && isTaskViewActive())) {
        const errorMsg = data.result?.error || data.error || t('unknown_error');
        window.displayMessage('assistant', '⚠️ ' + t('error') + ': ' + errorMsg, null, null, null, null,
            new Date().toISOString(), null, 'system', null, null, null, null, null, null, null, null, 'system');
    }
    if (errorSessionId) {
        setLocalTranscribing(errorSessionId, false);
        clearSessionQueue(errorSessionId);
        setTimeout(fetchQueueStatus, 500);
    }
}

function clearSessionQueue(sessionId) {
    if (!sessionId) return;
    sessionQueueInfo[sessionId] = { processing: false, queued: 0, queue_position: 0, has_transcribing: false };
    if (sessionsData[sessionId]) sessionsData[sessionId].queue_info = null;
    if (typeof updateUIFromQueueStatus === 'function') updateUIFromQueueStatus();
}

// -- message_new ------------------------------------------------------

function onMessageNew(data) {
    if (!data || !data.session_id || !data.message_id) return;
    dlog('onMessageNew: session', data.session_id, 'msg', data.message_id, 'role', data.role);

    // Task conversation is open in the main window: the message is already
    // persisted, so skip only the render (counters/indicators below still run
    // for the other-session branch; for the current session the message
    // reloads with loadMessages when the task view closes).
    if (data.session_id === currentSessionId
        && typeof isTaskViewActive === 'function' && isTaskViewActive()) {
        return;
    }

    // Skip if message is for a different session or already displayed
    if (data.session_id !== currentSessionId) {
        setNewMessageIndicator(data.session_id, true);
        // A chat the sidebar has never seen (the scheduler's, created on first delivery)
        // must appear now: the flag above is remembered per id and the reload picks it up.
        if (typeof sessionsData !== 'undefined' && !sessionsData[data.session_id]
            && typeof reloadSessionsForIncomingMessage === 'function') {
            reloadSessionsForIncomingMessage();
        }
        return;
    }
    if (displayedMessageIds.has(data.message_id)) {
        dlog('onMessageNew: already displayed', data.message_id);
        return;
    }
    if (document.querySelector('[data-message-id="' + data.message_id + '"]')) {
        displayedMessageIds.add(data.message_id);
        return;
    }

    // Reconcile the optimistic user message in place. The optimistic element
    // created by displayUserMessage (chat-init.js) carries only data-temp-id —
    // the real message_id is unknown until the POST response. The SSE echo of
    // the user's own message (message_new, role=user, published by
    // save_message inside the POST handler) arrives with the REAL message_id
    // while the POST is still in flight, so neither the displayedMessageIds
    // guard above nor the [data-message-id] DOM lookup can match the
    // optimistic element — without this guard the echo renders a SECOND user
    // bubble (duplicate that disappears on F5, because history loads the
    // single DB row).
    //
    // The guard is deliberately DOM-based and does NOT consult
    // pendingRequestIds: fetchQueueStatus()'s "safety valve" (chat-queue.js)
    // wipes ALL pendingRequestIds whenever the server reports idle — and that
    // poll races the in-flight POST, so the entry can vanish between the
    // optimistic render and this echo (observed duplicate 2026-09-21).
    // An element with data-temp-id and no data-message-id is by definition an
    // unconfirmed optimistic render; the DOM state is not wiped by anyone.
    //
    // NOTE on casing: dataset.tempId serialises to the attribute
    // "data-temp-id" (camelCase → kebab-case). CSS attribute selectors are
    // case-sensitive for attribute NAMES in HTML documents, so the selector
    // must be [data-temp-id] — an earlier [data-tempId] selector matched
    // nothing and the guard silently never ran (headless repro 2026-09-21).
    if (data.role === 'user') {
        var optimisticEls = document.querySelectorAll('.user-message[data-temp-id]');
        for (var oi = 0; oi < optimisticEls.length; oi++) {
            var oel = optimisticEls[oi];
            // Element already confirmed (real id assigned) — not optimistic.
            if (oel.dataset.messageId) continue;
            // Optimistic element for a DIFFERENT session (switched session
            // while the send was in flight) — leave its echo to its own view.
            if (oel.dataset.sessionId && oel.dataset.sessionId !== data.session_id) continue;
            dlog('onMessageNew: user SSE echo skipped — optimistic element still unconfirmed', data.message_id);
            return;
        }
    }

    // Use inline message data from SSE event (avoids fetching 50 messages)
    if (data.message) {
        var msg = data.message;
        if (!displayedMessageIds.has(msg.id)) {
            // A streaming placeholder for this session will be finalized with
            // this same message (finalizeStreamedMessage) — don't double-render.
            var activeStream = Object.keys(pendingRequestIds).some(function (tid) {
                var r = pendingRequestIds[tid];
                return r.sessionId === data.session_id && r.accumulatedContent !== undefined;
            });
            if (!activeStream) {
                var responseTime = null;
                if (msg.response_time) {
                    if (typeof msg.response_time === 'object') responseTime = msg.response_time;
                    else if (!isNaN(parseFloat(msg.response_time))) responseTime = parseFloat(msg.response_time);
                }
                // displayMessage owns the dedup (DOM + displayedMessageIds) and
                // registers the id itself — do NOT pre-add it here, or the
                // render below would be silently skipped.
                window.displayMessage(
                    msg.role, msg.content, msg.file_data, msg.file_type, msg.file_name, msg.file_path,
                    msg.timestamp, responseTime, msg.model_name,
                    msg.mm_time, msg.gen_time, msg.mm_model, msg.gen_model, msg.id,
                    msg.response_style, msg.completion_tokens, msg.file_size, msg.model_type, msg.prompt_tokens,
                    msg.scheduler_kind
                );
            }
            if (sessionsData[data.session_id]) {
                sessionsData[data.session_id].message_count = (sessionsData[data.session_id].message_count || 0) + 1;
                if (typeof accumulateSessionTokens === 'function') {
                    accumulateSessionTokens(data.session_id, msg.prompt_tokens, msg.completion_tokens);
                }
                // The answer may arrive only as this event (a saved row), never
                // through a completion callback; the badge reads the same value.
                if (Number(msg.prompt_tokens) > 0 && data.session_id === currentSessionId
                    && typeof window.updateContextUsage === 'function') {
                    window.updateContextUsage(msg.context_tokens || msg.prompt_tokens);
                }
            }
            // The message arrived in the current session — mark it visited so the
            // server-side unread count drops immediately (matches the behavior
            // of finalizeStreamedMessage/handleCompletedResult).
            if (typeof updateLastVisit === 'function') updateLastVisit(currentSessionId);
        }
        return;
    }

    // Fallback: fetch the full message data from server (legacy path)
    fetch('/api/sessions/' + data.session_id + '/messages?limit=50')
        .then(function (res) { return res.ok ? res.json() : null; })
        .then(function (json) {
            if (!json || !json.messages) return;
            var messages = json.messages;
            // Find the specific message
            for (var i = 0; i < messages.length; i++) {
                var msg = messages[i];
                if (msg.id == data.message_id) {
                    if (displayedMessageIds.has(msg.id)) return;
                    // displayMessage registers the id itself (do not pre-add).
                    var responseTime = null;
                    if (msg.response_time) {
                        if (typeof msg.response_time === 'object') responseTime = msg.response_time;
                        else if (!isNaN(parseFloat(msg.response_time))) responseTime = parseFloat(msg.response_time);
                    }
                    window.displayMessage(
                        msg.role, msg.content, msg.file_data, msg.file_type, msg.file_name, msg.file_path,
                        msg.timestamp, responseTime, msg.model_name,
                        msg.mm_time, msg.gen_time, msg.mm_model, msg.gen_model, msg.id,
                        msg.response_style, msg.completion_tokens, msg.file_size, msg.model_type, msg.prompt_tokens,
                        msg.scheduler_kind
                    );
                    if (sessionsData[data.session_id]) {
                        sessionsData[data.session_id].message_count = (sessionsData[data.session_id].message_count || 0) + 1;
                        if (typeof accumulateSessionTokens === 'function') {
                            accumulateSessionTokens(data.session_id, msg.prompt_tokens, msg.completion_tokens);
                        }
                    }
                    if (typeof updateLastVisit === 'function') updateLastVisit(currentSessionId);
                    return;
                }
            }
        })
        .catch(function () {});
}

// -- Progress restore after reconnect / page reload ------------------

async function restoreTaskProgress() {
    // The Tasks tab owns the main window (task view or empty state) — chat
    // progress bars must not be restored into it.
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return;
    for (const [taskId, info] of Object.entries(pendingRequestIds)) {
        if (info.sessionId !== currentSessionId) continue;
        if (info._progressRestored) continue;

        try {
            const resp = await fetch('/api/queue/progress/' + taskId);
            const json = await resp.json();
            const progress = json && json.progress;
            if (!progress) continue;

            info._progressRestored = true;

            if (progress.type === 'video_step') {
                onVideoStep({
                    session_id: info.sessionId,
                    task_id: taskId,
                    step: progress.step,
                    total: progress.total,
                    percent: progress.percent,
                });
            } else if (progress.type === 'image_step') {
                onImageStep({
                    session_id: info.sessionId,
                    task_id: taskId,
                    step: progress.step,
                    total: progress.total,
                    percent: progress.percent,
                });
            } else if (progress.type === 'task_progress') {
                onTaskProgress({
                    session_id: info.sessionId,
                    task_id: taskId,
                    stage: progress.stage,
                    count: progress.count,
                });
            }
        } catch (e) {
            dlog('Failed to restore progress for', taskId, e);
        }
    }
}

// -- Initialisation ---------------------------------------------------

document.addEventListener('DOMContentLoaded', function () {
    connectEventStream();
});

// Reconnect SSE and refresh queue state when the tab becomes visible again
document.addEventListener('visibilitychange', function () {
    if (document.hidden) return;
    if (!eventSource || eventSource.readyState !== EventSource.OPEN) {
        dlog('Tab visible, reconnecting SSE...');
        connectEventStream();
        if (typeof loadSessionsFromServer === 'function') loadSessionsFromServer();
        if (typeof restoreTaskProgress === 'function') restoreTaskProgress();
    }
    if (typeof fetchQueueStatus === 'function') fetchQueueStatus();
    if (typeof verifyPendingRequests === 'function') verifyPendingRequests();
});

// Make functions globally accessible
window.connectEventStream = connectEventStream;
window.disconnectEventStream = disconnectEventStream;
window.trackPendingRequest = trackPendingRequest;
window.restoreStreamingFromSessionStorage = restoreStreamingFromSessionStorage;
window.restoreTaskProgress = restoreTaskProgress;

// Fallback polling: refresh queue status every 5s while there are pending requests
setInterval(function () {
    if (document.hidden) return;
    if (Object.keys(pendingRequestIds).length > 0 && typeof fetchQueueStatus === 'function') {
        fetchQueueStatus();
    }
}, 5000);
