// app/static/js/chat-queue.js
// Queue status functions (no longer uses polling — relies on SSE events)

function fetchQueueStatus() {
    if (window.IS_RELOADING) return;
    fetch('/api/queue/status')
        .then(res => {
            if (!res.ok) {
                // Server unavailable — clear all status icons
                Object.keys(sessionQueueInfo).forEach(sid => {
                    sessionQueueInfo[sid] = { processing: false, queued: 0, queue_position: 0, has_transcribing: false };
                });
                updateUIFromQueueStatus();
                return;
            }
            return res.json();
        })
        .then(data => {
            if (window.IS_RELOADING) return;
            if (!data) return;
            if (typeof updateDocumentQueueStatus === 'function') updateDocumentQueueStatus(data);

            // COMPLETELY rebuild sessionQueueInfo from server data only
            // Do NOT use pendingRequests to determine status icons
            const newInfo = {};

            // Start with all known sessions as idle
            Object.keys(sessionsData).forEach(sessionId => {
                newInfo[sessionId] = {
                    processing: false,
                    queued: 0,
                    queue_position: 0,
                    has_transcribing: false
                };
            });

            // Mark the session that is currently being processed by server (lightning bolt)
            let processingSessionId = null;
            if (data.processing) {
                processingSessionId = data.processing.session_id;
                if (!newInfo[processingSessionId]) {
                    newInfo[processingSessionId] = { processing: false, queued: 0, queue_position: 0, has_transcribing: false };
                }
                // Show processing ⚡ for the currently processing session.
                // Server already filters by user_id, so if data.processing is
                // set, the session is genuinely being processed.  We removed the
                // pendingRequestIds guard so that ⚡ also appears after page
                // refresh even when sessionStorage restore didn't run yet.
                newInfo[processingSessionId].processing = true;
                if (data.processing.type === 'transcribe_audio' || data.processing.type === 'audio') {
                    newInfo[processingSessionId].has_transcribing = true;
                }
            }

            // Mark queued sessions (hourglass)
            if (data.queued && data.queued.length > 0) {
                data.queued.forEach(item => {
                    const sessionId = item.session_id;
                    if (sessionId === processingSessionId) return;
                    if (!newInfo[sessionId]) {
                        newInfo[sessionId] = { processing: false, queued: 0, queue_position: 0, has_transcribing: false };
                    }
                    newInfo[sessionId].queued += 1;
                    newInfo[sessionId].queue_position = item.position_info?.position ?? 0;
                });
            }

            // Preserve hourglass for sessions with pending requests that server hasn't
            // reported yet (race between client set hourglass and server add to queue).
            // Without this, fetchQueueStatus() overwrites local ⏳ with empty server data
            // and the hourglass disappears until the next poll or SSE event.
            // queue_position is intentionally left at 0 here (no real position known)
            // so the UI shows ⏳ without a number instead of a duplicate "999" across
            // multiple pending sessions.
            //
            // TTL: stale entries (older than MAX_PENDING_AGE_MS) are dropped on every
            // fetchQueueStatus() call. This prevents "phantom" hourglasses caused by
            // missed SSE result_completed events — the server-side count (4/4) is the
            // source of truth, so we should not keep showing ⏳ for tasks the server
            // has long since forgotten.
            const MAX_PENDING_AGE_MS = 5 * 60 * 1000;
            const now = Date.now();
            if (typeof pendingRequestIds === 'object' && pendingRequestIds) {
                let storedMap = null;
                try {
                    storedMap = JSON.parse(sessionStorage.getItem('pendingRequests') || '{}');
                } catch (e) { /* ignore */ }
                Object.keys(pendingRequestIds).forEach(reqId => {
                    const info = pendingRequestIds[reqId];
                    if (!info || !info.sessionId) return;
                    if (info.timestamp && now - info.timestamp > MAX_PENDING_AGE_MS) {
                        delete pendingRequestIds[reqId];
                        if (storedMap && Object.prototype.hasOwnProperty.call(storedMap, reqId)) {
                            delete storedMap[reqId];
                        }
                        return;
                    }
                    const sid = info.sessionId;
                    if (sid === processingSessionId) return;
                    if (!newInfo[sid]) {
                        newInfo[sid] = { processing: false, queued: 0, queue_position: 0, has_transcribing: false };
                    }
                    if (!newInfo[sid].processing && newInfo[sid].queued === 0) {
                        newInfo[sid].queued = 1;
                    }
                });
                if (storedMap) {
                    try {
                        sessionStorage.setItem('pendingRequests', JSON.stringify(storedMap));
                    } catch (e) { /* ignore */ }
                }
            }

            // SAFETY VALVE: If server reports idle (no processing, no queued), clear stale pendingRequestIds
            // Fixes stuck hourglasses when SSE missed the result_completed event
            if (!processingSessionId && (!data.queued || data.queued.length === 0)) {
                Object.keys(pendingRequestIds).forEach(reqId => {
                    delete pendingRequestIds[reqId];
                });
                try { sessionStorage.removeItem('pendingRequests'); } catch (e) { /* ignore */ }
            }

            // Update global sessionQueueInfo
            sessionQueueInfo = newInfo;

            // Sync localTranscribingSessions with server status
            Object.keys(newInfo).forEach(sessionId => {
                if (newInfo[sessionId].has_transcribing) {
                    localTranscribingSessions[sessionId] = true;
                } else if (localTranscribingSessions[sessionId]) {
                    delete localTranscribingSessions[sessionId];
                }
            });

            // Update sessionsData with queue_info for display
            Object.keys(newInfo).forEach(sessionId => {
                if (sessionsData[sessionId]) {
                    sessionsData[sessionId].queue_info = { ...newInfo[sessionId] };
                }
            });

            updateUIFromQueueStatus(data.counts);
            // Ensure pending requests are restored after queue status update
            restorePendingRequests();
        })
        .catch(err => console.error('Error fetching queue status:', err));
}

/**
 * Update the sessions list UI based on current sessionQueueInfo
 * Called after fetchQueueStatus or status changes.
 * Uses JSON-based deduplication to avoid full DOM rebuild when
 * nothing meaningful changed (prevents flickering on slow/mobile connections).
 */
function updateUIFromQueueStatus(counts) {
    // An active session search/group filter owns the sidebar list. Rebuilding it
    // from sessionsForRender() here replaced the filtered rows with every
    // session on the next queue poll, so a session without the query appeared
    // in the results and had nothing to highlight in chat (measured on mobile).
    if (typeof sessionSearchQuery !== 'undefined' && (sessionSearchQuery || sessionGroupFilter)) {
        if (Array.isArray(sessionSearchResults)) {
            const filtered = sessionSearchResults.map(row => ({
                ...row,
                queue_info: sessionQueueInfo[row.id] || null,
                has_unread: (row.has_unread || newMessageIndicators[row.id]) ? true : false,
                ttsPlaying: currentPlayingSessionId === row.id
            }));
            const filteredJson = JSON.stringify(filtered);
            if (window._lastFilteredSessionsJson !== filteredJson) {
                window._lastFilteredSessionsJson = filteredJson;
                if (typeof updateSessionsList === 'function') updateSessionsList(filtered);
            }
        }
        window.updateStatusCounter(counts);
        return;
    }
    const sessions = sessionsForRender();

    // Skip full DOM rebuild if sessions data hasn't changed
    const sessionsJson = JSON.stringify(sessions);
    if (window._lastSessionsJson === sessionsJson) {
        // Only update the status counter — sessions list is unchanged
        window.updateStatusCounter(counts);
        return;
    }
    window._lastSessionsJson = sessionsJson;

    if (typeof updateSessionsList === 'function') {
        updateSessionsList(sessions);
    }

    // Update status counter
    window.updateStatusCounter(counts);
}

function setLocalTranscribing(sessionId, isTranscribing) {
    if (!sessionId) {
        dwarn('setLocalTranscribing called with empty sessionId');
        return;
    }

    dlog('setLocalTranscribing called:', sessionId, isTranscribing);

    if (isTranscribing) {
        localTranscribingSessions[sessionId] = true;
    } else {
        delete localTranscribingSessions[sessionId];
    }

    // Use the standard debounced update instead of immediate full rebuild
    if (typeof updateUIFromQueueStatus === 'function') {
        updateUIFromQueueStatus();
    }

    dlog('Transcribing flag', isTranscribing ? 'SET' : 'CLEARED', 'for session:', sessionId);
}

// Make function globally accessible
window.setLocalTranscribing = setLocalTranscribing;

window.updateStatusCounter = function(counts) {
    if (window.IS_RELOADING) return;
    const counter = document.getElementById('status-counter');
    if (!counter) return;
    // When the Tasks tab is active show the number of queued tasks;
    // otherwise show the chat-request queue (0/0 is normal — tasks
    // do not live in the chat queue, only their media sub-tasks do).
    const isTask = typeof isTaskViewActive === 'function' && isTaskViewActive();
    // A queue status poll already carried the two numbers; render them
    // instead of spending a second request on the same Redis counters.
    if (!isTask && counts) {
        counter.textContent = '📊 ' + (counts.user_queued || 0) + '/' + (counts.total_queued || 0);
        return;
    }
    const url = isTask ? '/api/tasks/queue-count' : '/api/queue/counts';
    fetch(url)
        .then(response => {
            const contentType = response.headers.get('content-type');
            if (!contentType || !contentType.includes('application/json')) {
                console.error('Queue counter returned non-JSON response:', response.status);
                return null;
            }
            return response.json();
        })
        .then(data => {
            if (window.IS_RELOADING || !data) return;
            if (isTask) {
                counter.textContent = '📊 ' + (data.queued_tasks || 0) + '/' + (data.total_queued_tasks || 0);
            } else {
                counter.textContent = '📊 ' + data.user_queued + '/' + data.total_queued;
            }
            dlog('updateStatusCounter:', counter.textContent);
        })
        .catch(err => console.error('Error updating counter:', err));
};

// visibilitychange handled by events.js (SSE reconnect)
