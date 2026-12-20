// app/static/js/chat-messages.js
// Message display and loading functions

var _isLoadingMessages = false;

function isNearBottom(container, threshold) {
    if (!container) return true;
    if (threshold === undefined) threshold = 200;
    return container.scrollHeight - container.scrollTop - container.clientHeight < threshold;
}

function scrollToBottom(container) {
    if (!container || _isLoadingMessages) return;
    container.scrollTop = container.scrollHeight;
    requestAnimationFrame(function() {
        container.scrollTop = container.scrollHeight;
    });
    setTimeout(function() {
        container.scrollTop = container.scrollHeight;
    }, 100);
}

/**
 * Show a loading indicator overlay on top of the chat area.
 * This is placed outside the messages container so it's not cleared by innerHTML = ''.
 */
function showMessagesLoadingIndicator() {
    // Remove existing indicator if present
    hideMessagesLoadingIndicator();

    // Find the chat area to overlay on
    const chatArea = document.getElementById('chat-messages');
    if (!chatArea) return;

    const isDark = document.body.classList.contains('dark-theme');
    const bgColor = isDark ? 'rgba(22,24,29,0.85)' : 'rgba(255,255,255,0.85)';

    const wrapper = document.createElement('div');
    wrapper.id = 'messages-loading-indicator';
    wrapper.style.cssText = 'position:absolute;top:0;left:0;right:0;bottom:0;display:flex;flex-direction:column;align-items:center;justify-content:center;background:' + bgColor + ';z-index:100;gap:12px;';
    wrapper.innerHTML = '<div class="loading-spinner"></div><div class="loading-text">' + t('loading') + '</div>';

    // Make the messages container position:relative so the overlay is relative to it
    chatArea.style.position = 'relative';
    chatArea.appendChild(wrapper);
}

/**
 * Hide the loading indicator overlay.
 */
function hideMessagesLoadingIndicator() {
    const existing = document.getElementById('messages-loading-indicator');
    if (existing) existing.remove();
}

// Make functions available globally
window.showMessagesLoadingIndicator = showMessagesLoadingIndicator;
window.hideMessagesLoadingIndicator = hideMessagesLoadingIndicator;

function updateMessageCount() {
    if (window.IS_RELOADING) return;
    const count = document.querySelectorAll('.user-message, .assistant-message, .bot-message').length;
    document.getElementById('context-info').textContent = t('messages') + ': ' + count;
}

function loadMessages(sessionId) {
    if (window.IS_RELOADING) return Promise.resolve();
    // The Tasks tab owns the main window (task conversation or empty task
    // state): a chat reload (initial load, deleted-session switch, periodic
    // reselect) must not paint session messages over it. The view restores
    // the chat itself via leaveTasksView/closeTaskView → loadMessages.
    if (typeof isTaskViewActive === 'function' && isTaskViewActive()) return Promise.resolve();

    if (!sessionId) {
        console.error('loadMessages called with empty sessionId');
        return Promise.reject(new Error('Session ID is empty'));
    }

    dlog('loadMessages: loading messages for session', sessionId);
    _isLoadingMessages = true;

    // Show loading indicator BEFORE fetch starts
    showMessagesLoadingIndicator();

    // Clear displayed IDs for new session load
    displayedMessageIds.clear();

    // Load messages with pagination (default: last 100 messages)
    return fetch('/api/sessions/' + sessionId + '/messages?limit=100&offset=0')
        .then(res => {
            if (!res.ok) {
                // Session is gone — stop trying and reload sessions list
                if (res.status === 404) {
                    dwarn('loadMessages: Session not found (404). Reloading sessions...');
                    if (typeof window.loadSessionsFromServer === 'function') {
                        window.loadSessionsFromServer();
                    }
                    hideMessagesLoadingIndicator();
                    return null; // Signal to skip further processing
                }
                console.error('Failed to load messages:', res.status);
                hideMessagesLoadingIndicator();
                throw new Error('HTTP error ' + res.status);
            }
            return res.json();
        })
        .then(data => {
            if (window.IS_RELOADING) return;
            // null means session was not found — skip rest of processing
            if (data === null) return;

            // Handle both old format (array) and new format (object with messages)
            const messages = Array.isArray(data) ? data : (data.messages || []);
            dlog('loadMessages: received', messages.length, 'messages');

            // Update sessionsData count to match server state
            if (sessionsData[sessionId]) {
                sessionsData[sessionId].message_count = messages.length;
                if (messages.length > 0) {
                    sessionsData[sessionId].updated_at = messages[messages.length - 1].timestamp || new Date().toISOString();
                }
            }

            // The newest answer's prompt_tokens are the real size of the context
            // this conversation sent; the composer shows them as its fill.
            let lastPromptTokens = 0;
            for (let i = messages.length - 1; i >= 0; i -= 1) {
                const tokens = Number(messages[i].context_tokens || messages[i].prompt_tokens);
                if (tokens > 0) {
                    lastPromptTokens = tokens;
                    break;
                }
            }
            if (typeof window.updateContextUsage === 'function') {
                window.updateContextUsage(lastPromptTokens);
            }

            const container = document.getElementById('chat-messages');
            container.innerHTML = '';

            // Extract model name from the last assistant message (no extra API call needed)
            for (let i = messages.length - 1; i >= 0; i--) {
                if (messages[i].role === 'assistant' && messages[i].model_name) {
                    defaultModelName = messages[i].model_name;
                    break;
                }
            }

            let lastUserMessage = null;

            messages.forEach((msg) => {
                try {
                    dlog('loadMessages: Processing message:', msg.id, msg.role, msg.timestamp);
                    
                    // FIX: Skip if message already exists in DOM (prevents duplicates after polling)
                    if (msg.id) {
                        const existingMsg = document.querySelector(`[data-message-id="${msg.id}"]`);
                        if (existingMsg) {
                            dlog('loadMessages: Message ID', msg.id, 'already in DOM, skipping');
                            displayedMessageIds.add(msg.id);
                            return;
                        }
                        // Also check for tempId (message displayed before server response)
                        // dataset.tempId serialises to data-temp-id (kebab-case);
                        // [data-tempId] never matched (case-sensitive attr names).
                        const tempId = `temp-${msg.timestamp}`;
                        const existingWithTempId = document.querySelector(`[data-temp-id="${tempId}"]`);
                        if (existingWithTempId) {
                            dlog('loadMessages: Message with tempId', tempId, 'already in DOM, updating');
                            // Update the tempId message with the real messageId
                            existingWithTempId.dataset.messageId = msg.id;
                            delete existingWithTempId.dataset.tempId;
                            displayedMessageIds.add(msg.id);
                            return;
                        }
                    }

                    // Display user messages from DB (for cross-client sync and page reload)
                    if (msg.role === 'user') {
                        dlog('loadMessages: Displaying user message:', msg.id);
                        dlog('loadMessages: msg.fields=', 'file_name=', msg.file_name, 'file_path=', msg.file_path, 'file_size=', msg.file_size, 'file_data=', msg.file_data ? 'present' : 'null');
                        lastUserMessage = msg;
                        const rendered = displayMessage(
                            msg.role,
                            msg.content,
                            msg.file_data,
                            msg.file_type,
                            msg.file_name,
                            msg.file_path,
                            msg.timestamp,
                            null, null, null, null, null, null,
                            msg.id, null, null, msg.file_size
                        );
                        if (rendered && typeof window.applyBranchMetadata === 'function') {
                            window.applyBranchMetadata(rendered, msg);
                        }
                        return;
                    }

                    // Process assistant messages
                    if (msg.role === 'assistant') {
                        // System messages (resize notices) — only show if not already in DOM
                        if (msg.model_name === 'system') {
                            if (msg.id && displayedMessageIds.has(msg.id)) {
                                // Already displayed — skip
                            } else {
                                const existing = document.querySelector(`[data-message-id="${msg.id}"]`);
                                if (existing) {
                                    displayedMessageIds.add(msg.id);
                                } else {
                                    // Show it once and mark as displayed
                                    displayMessage(
                                        msg.role,
                                        msg.content,
                                        null, null, null, null,
                                        msg.timestamp,
                                        null, 'system',
                                        null, null, null, null,
                                        msg.id, null
                                    );
                                    if (msg.id) displayedMessageIds.add(msg.id);
                                }
                            }
                            // Skip normal processing for system messages
                        } else {
                            dlog('loadMessages: Displaying assistant message:', msg.id);
                            let responseTime = null;
                        if (lastUserMessage) {
                            const userTime = new Date(lastUserMessage.timestamp);
                            const assistantTime = new Date(msg.timestamp);
                            const diffSeconds = (assistantTime - userTime) / 1000;
                            responseTime = Math.round(diffSeconds * 10) / 10;
                        }

                        if (msg.response_time) {
                            if (typeof msg.response_time === 'object') {
                                responseTime = msg.response_time;
                            } else if (!isNaN(parseFloat(msg.response_time))) {
                                responseTime = parseFloat(msg.response_time);
                            }
                        }

                        let mmTime = msg.mm_time;
                        let genTime = msg.gen_time;
                        let mmModel = msg.mm_model;
                        let genModel = msg.gen_model;

                        if (mmTime && genTime) {
                            responseTime = {
                                mm_time: parseFloat(mmTime),
                                gen_time: parseFloat(genTime),
                                mm_model: mmModel || 'unknown',
                                gen_model: genModel || 'unknown'
                            };
                        }

                        const renderedAssistant = displayMessage(
                            msg.role,
                            msg.content,
                            msg.file_data,
                            msg.file_type,
                            msg.file_name,
                            msg.file_path,
                            msg.timestamp,
                            responseTime,
                            msg.model_name || defaultModelName,
                            mmTime,
                            genTime,
                            mmModel,
                            genModel,
                            msg.id,
                            msg.response_style,
                            msg.completion_tokens,
                            msg.file_size,
                            msg.model_type,
                            msg.prompt_tokens,
                            msg.scheduler_kind
                        );
                        if (renderedAssistant && typeof window.applyBranchMetadata === 'function') {
                            window.applyBranchMetadata(renderedAssistant, msg);
                        }
                        lastUserMessage = null;
                        }
                    }
                } catch (e) {
                    console.error('Error displaying message', msg, e);
                }
            });

            // All messages rendered — hide loading indicator
            hideMessagesLoadingIndicator();

            updateMessageCount();
            _isLoadingMessages = false;
            container.scrollTop = container.scrollHeight;
            requestAnimationFrame(function() {
                container.scrollTop = container.scrollHeight;
            });
            setTimeout(function() {
                container.scrollTop = container.scrollHeight;
            }, 200);
            setNewMessageIndicator(sessionId, false);
            updateLastVisit(sessionId);
        })
        .catch(err => {
            console.error('Error in loadMessages:', err);
            throw err;
        });
}

function getResponseStyleEmoji(style) {
    var map = {
        'neutral': '\u{1F916}',
        'academic': '\u{1F393}',
        'professional': '\u{1F4BC}',
        'friendly': '\u{1F60A}',
        'funny': '\u{1F604}'
    };
    return map[style] || '';
}

var MODEL_EMOJI = {
    chat: '\u{1F4AC}',
    reasoning: '\u{1F9E0}',
    rlm: '\u{1F52C}\u{1F9E0}',
    image_gen: '\u{1F58C}\u{FE0F}',
    image_edit: '\u{1F3A8}',
    video: '\u{1F3A5}',
    multimodal: '\u{1F5BC}\u{FE0F}',
    // One model for both roles: the picture alone hid the reasoning half.
    universal: '\u{1F9E0}\u{1F5BC}\u{FE0F}',
    camera: '\u{1F4F9}',
    system: '\u26A0\u{FE0F}',
    whisper: '\u{1F3A4}',
    svg: '\u270F\uFE0F',
};

function getModelEmoji(modelType) {
    return (modelType && MODEL_EMOJI[modelType]) ? MODEL_EMOJI[modelType] + ' ' : '';
}

/**
 * Wrap a bare HTML document in a fenced block before markdown rendering.
 *
 * A model that answers with a whole page (the text starts with <!DOCTYPE html>
 * or <html>) and no fence used to be rendered as markup: DOMPurify then removed
 * its <script> and <style>, and the page collapsed to whichever plain text nodes
 * it happened to contain — measured on 2026-11-09, a Three.js voxel scene "became"
 * its three control hints. Showing the document as code keeps it visible and
 * copyable, and gives the existing preview button the block it looks for.
 */
function wrapBareHtmlDocument(text) {
    if (!text) return text;
    // The document may follow a sentence ("Document: page.html" then the page).
    // Only a leading doctype used to be wrapped, so the page after such a prefix
    // was parsed as markup: its <style> positioned #scene/#ui over the whole
    // interface and its fixed bar swallowed every click (measured 2026-12-12).
    // Find the first marker anywhere, but never one already inside a fence.
    const match = /<!doctype\s+html|<html[\s>]/i.exec(text);
    if (!match) return text;
    const before = text.slice(0, match.index);
    const fenceCount = (before.match(/```/g) || []).length;
    if (fenceCount % 2 === 1) return text;
    const fence = '```';
    return before.replace(/\s+$/, '') + '\n\n' + fence + 'html\n' + text.slice(match.index).trim() + '\n' + fence;
}

function extractCleanMessageText(content) {
    // A user message is stored as a JSON parts array
    // ([{"type":"text","text":"..."},{"type":"image",...}]). `data-raw-text`
    // keeps that envelope for export, but the copy and TTS buttons must read
    // the text, not the JSON: measured 2026-12-07, the copy button on a sent
    // message put `[{"type": "text", "text": "..."}]` on the clipboard.
    if (typeof content !== 'string') return '';
    const trimmed = content.trim();
    if (!trimmed.startsWith('[')) return '';
    try {
        const parts = JSON.parse(trimmed);
        if (!Array.isArray(parts)) return '';
        const texts = parts
            .filter(part => part && part.type === 'text' && typeof part.text === 'string')
            .map(part => part.text);
        return texts.join('\n').trim();
    } catch (e) {
        return '';
    }
}

function displayMessage(role, content, fileData, fileType, fileName, filePath, timestamp, responseTime, modelName, mmTime, genTime, mmModel, genModel, messageId, responseStyle, completionTokens, fileSize, modelType, promptTokens, schedulerKind) {
    if (window.IS_RELOADING) {
        dlog('displayMessage: Skipping - IS_RELOADING');
        return;
    }

    if (fileName) dlog('displayMessage: fileName=', fileName, 'fileSize=', fileSize, 'fstype=', typeof fileSize, 'filePath=', filePath);

    dlog('displayMessage: Called with role=', role, 'messageId=', messageId, 'timestamp=', timestamp);

    // FIX: Prevent duplicate messages by checking message ID
    if (messageId) {
        const existing = document.querySelector(`[data-message-id="${messageId}"]`);
        if (existing) {
            dlog('displayMessage: Message ID', messageId, 'already exists in DOM, skipping');
            return;
        }
        // Also check displayedMessageIds set
        if (displayedMessageIds.has(messageId)) {
            dlog('displayMessage: Message ID', messageId, 'already in displayedMessageIds set, skipping');
            return;
        }
    }

    // Additional fix: Check for duplicate by timestamp and role for messages without ID
    if (!messageId && timestamp) {
        const existing = document.querySelector(`[data-timestamp="${timestamp}"][data-role="${role}"]`);
        if (existing) {
            dlog('displayMessage: Message with timestamp', timestamp, 'and role', role, 'already exists, skipping');
            return;
        }
    }

    const container = document.getElementById('chat-messages');
    const msgDiv = document.createElement('div');
    msgDiv.className = (role === 'user') ? 'user-message' : 'assistant-message bot-message';

    if (!timestamp) timestamp = new Date().toISOString();
    msgDiv.setAttribute('data-timestamp', timestamp);
    msgDiv.setAttribute('data-role', role);
    msgDiv.dataset.sessionId = currentSessionId;
    
    const rawContent = typeof content === 'string' ? content : JSON.stringify(content);
    msgDiv.setAttribute('data-raw-text', rawContent);
    
    // Structured content support: extract cleanText from JSON {"prefix": ..., "text": ...}
    if (typeof rawContent === 'string') {
        try {
            const parsed = JSON.parse(rawContent);
            if (parsed && typeof parsed.prefix === 'string' && typeof parsed.text === 'string') {
                msgDiv.dataset.cleanText = parsed.text;
            }
        } catch (e) {
            // plain string, ignore
        }
        // User messages are stored as a parts array; the copy/TTS buttons must
        // not receive that envelope.
        const partsText = extractCleanMessageText(rawContent);
        if (partsText) msgDiv.dataset.cleanText = partsText;
    }

    if (responseStyle) {
        msgDiv.dataset.responseStyle = responseStyle;
    }
    
    // FIX: Store and check message ID to prevent duplicates
    if (messageId) {
        msgDiv.setAttribute('data-message-id', messageId);
        displayedMessageIds.add(messageId);
        dlog('displayMessage: Added message ID', messageId, 'to displayed set');
    }
    
    // FIX: Store filename for duplicate detection (audio files)
    if (fileName) {
        msgDiv.dataset.fileName = fileName;
    }
    
    if (role === 'assistant') {
        if (modelName) msgDiv.dataset.modelName = modelName;
        if (schedulerKind) msgDiv.dataset.schedulerKind = schedulerKind;
        if (responseTime && typeof responseTime === 'object') {
            if (responseTime.mm_time) msgDiv.dataset.mmTime = responseTime.mm_time;
            if (responseTime.gen_time) msgDiv.dataset.genTime = responseTime.gen_time;
            if (responseTime.mm_model) msgDiv.dataset.mmModel = responseTime.mm_model;
            if (responseTime.gen_model) msgDiv.dataset.genModel = responseTime.gen_model;
        } else if (mmTime && genTime) {
            msgDiv.dataset.mmTime = mmTime;
            msgDiv.dataset.genTime = genTime;
            msgDiv.dataset.mmModel = mmModel || 'unknown';
            msgDiv.dataset.genModel = genModel || 'unknown';
        }
    }
    
    let timeDisplay = formatFullDateTime(timestamp);
    
    // File info for user messages
    if (role === 'user' && fileName && (fileData || filePath)) {
        let fileSizeText = '';
        if (typeof fileSize === 'number' && fileSize > 0) {
            fileSizeText = formatFileSize(fileSize);
            if (!fileSizeText) fileSizeText = (fileSize / 1024 / 1024).toFixed(1) + 'MB';
        } else if (fileData) {
            const base64Length = fileData.length;
            const fileSizeBytes = Math.round((base64Length * 3) / 4);
            fileSizeText = formatFileSize(fileSizeBytes);
            if (!fileSizeText && fileSizeBytes > 0) fileSizeText = (fileSizeBytes / 1024 / 1024).toFixed(1) + 'MB';
        }
        timeDisplay += ' <span class="file-info">[📎 ' + escapeHtml(fileName) + (fileSizeText ? ', ' + fileSizeText : '') + ']</span>';
        
        let downloadUrl = '';
        if (filePath) {
            downloadUrl = downloadFileUrl(filePath, fileName);
        } else if (fileData) {
            downloadUrl = 'data:' + fileType + ';base64,' + fileData;
        }
        
        if (downloadUrl) {
            if (fileType && fileType.startsWith('image/')) {
                timeDisplay += ' <a href="' + downloadUrl + '" download="' + escapeHtml(fileName || 'image.jpg') + '" class="download-link-inline" title="' + t('download_image') + '" onclick="event.stopPropagation()">⬇️</a>';
            }
            if (fileType && fileType.startsWith('audio/')) {
                timeDisplay += ' <a href="' + downloadUrl + '" download="' + escapeHtml(fileName || 'audio.webm') + '" class="download-link-inline" title="' + t('download_audio') + '" onclick="event.stopPropagation()">⬇️</a>';
            }
            if (fileType && fileType.startsWith('video/')) {
                timeDisplay += ' <a href="' + downloadUrl + '" download="' + escapeHtml(fileName || 'video.mp4') + '" class="download-link-inline" title="' + t('download_video') + '" onclick="event.stopPropagation()">⬇️</a>';
            }
        }
    }
    
    // File info for assistant messages
    if (role === 'assistant' && fileName && (fileData || filePath)) {
        let fileSizeBytes = 0;
        if (typeof fileSize === 'number' && fileSize > 0) {
            fileSizeBytes = fileSize;
        } else if (fileData) {
            const base64Length = fileData.length;
            fileSizeBytes = Math.round((base64Length * 3) / 4);
        }
        const fileSizeText = fileSizeBytes ? formatFileSize(fileSizeBytes) : '';
        timeDisplay += ' <span class="file-info">[📎 ' + escapeHtml(fileName) + (fileSizeText ? ', ' + fileSizeText : '') + ']</span>';
        
        let downloadUrl = '';
        if (filePath) {
            downloadUrl = downloadFileUrl(filePath, fileName);
        } else if (fileData) {
            downloadUrl = 'data:' + fileType + ';base64,' + fileData;
        }
        
        if (downloadUrl) {
            if (fileType && fileType.startsWith('image/')) {
                timeDisplay += ' <a href="' + downloadUrl + '" download="' + escapeHtml(fileName || 'generated_image.jpg') + '" class="download-link-inline" title="' + t('download_image') + '" onclick="event.stopPropagation()">⬇️</a>';
            }
            if (fileType && fileType.startsWith('audio/')) {
                timeDisplay += ' <a href="' + downloadUrl + '" download="' + escapeHtml(fileName || 'audio.webm') + '" class="download-link-inline" title="' + t('download_audio') + '" onclick="event.stopPropagation()">⬇️</a>';
            }
            if (fileType && fileType.startsWith('video/')) {
                timeDisplay += ' <a href="' + downloadUrl + '" download="' + escapeHtml(fileName || 'video.mp4') + '" class="download-link-inline" title="' + t('download_video') + '" onclick="event.stopPropagation()">⬇️</a>';
            }
        }
    }

    // Create header element safely using DOM methods
    const headerDiv = document.createElement('span');
    headerDiv.className = 'message-header';
    headerDiv.innerHTML = '📅 ' + timeDisplay;
    // Transcription rows (whisper) carry no buttons — the text is a service
    // artifact, not a user-composed message.
    const isSystemErrorRow = modelName === 'whisper' || modelName === 'system';

    if (role === 'assistant') {
        let headerExtraHTML = '';

        // Error replies (model_name='system') intentionally get a minimal
        // header — no ⏱️/🚀/🤖 decorations.
        const isSystemError = modelName === 'system';

        if (schedulerKind) {
            // A scheduler message was not generated by a model in this chat: naming the
            // chat that delivered it is the honest header, and it matches the sidebar.
            const label = schedulerKind === 'action' ? t('scheduler_chat_action') : t('scheduler_chat_reminder');
            headerExtraHTML += ' <span class="text-muted message-scheduler-label">| ' + escapeHtml(label) + '</span>';
        } else if (modelName) {
            const shortModel = (modelName.split('/').pop() || modelName).replace(/\.gguf$/i, '');
            const emoji = getModelEmoji(modelType);
            headerExtraHTML += ' <span class="text-muted">| ' + emoji + escapeHtml(shortModel) + '</span>';
        }

        let duration = null;
        if (responseTime && !isSystemError) {
            duration = formatResponseDuration(responseTime);
        }

        if (duration && !isSystemError) {
            const langSuffix = t('seconds_suffix');
            headerExtraHTML += ' <span class="text-muted">| ⏱️ ' + duration + langSuffix + ' |</span>';

            // Token usage counters (▲ outgoing requests / ▼ incoming answers)
        // across all LLM calls — shown between ⏱️ time and 🚀 tps.
            // that billed this request — shown between ⏱️ time and 🚀 tps.
            headerExtraHTML += tokenStatsHTML(promptTokens, completionTokens);

            // Tokens per second
            if (completionTokens) {
                var tps = (completionTokens / parseFloat(duration)).toFixed(1);
                headerExtraHTML += ' <span class="text-muted">🚀 ' + tps + t('tps_suffix') + ' |</span>';
            }
        }

        // Add model name and duration to header
        if (headerExtraHTML) {
            const extraSpan = document.createElement('span');
            extraSpan.innerHTML = headerExtraHTML;
            headerDiv.appendChild(extraSpan);
        }

        // Response style emoji (skip for transcription, system errors and delivered
        // schedule items: a prepared sentence has no style to describe)
        if (responseStyle && modelName !== 'whisper' && !isSystemError && !schedulerKind) {
            const styleEmoji = getResponseStyleEmoji(responseStyle);
            if (styleEmoji) {
                const styleLabel = t('response_style_' + responseStyle) || responseStyle;
                const styleSpan = document.createElement('span');
                styleSpan.className = 'response-style-indicator';
                styleSpan.title = styleLabel;
                styleSpan.textContent = styleEmoji;
                headerDiv.appendChild(styleSpan);
            }
        }

        // TTS + copy buttons on assistant messages…
        const ttsButton = document.createElement('button');
        ttsButton.className = 'tts-button';
        ttsButton.title = t('speak');
        ttsButton.textContent = '🗣️';
        headerDiv.appendChild(ttsButton);

        const copyButton = document.createElement('button');
        copyButton.className = 'copy-message-button';
        copyButton.title = t('copy_text');
        copyButton.textContent = '📋';
        headerDiv.appendChild(copyButton);

        if (!isSystemErrorRow && modelName !== 'whisper' && !schedulerKind) {
            const regenerateButton = document.createElement('button');
            regenerateButton.className = 'regenerate-message-button';
            regenerateButton.title = t('regenerate_answer');
            regenerateButton.textContent = '🔄';
            headerDiv.appendChild(regenerateButton);
        }
    }

    // …and on user messages too (user request: TTS and copy in the headers of
    // BOTH sides). Skip transcription/system-error rows: their text is a
    // service artifact, not a user-composed message.
    if (role === 'user' && !isSystemErrorRow) {
        const userTtsButton = document.createElement('button');
        userTtsButton.className = 'tts-button';
        userTtsButton.title = t('speak');
        userTtsButton.textContent = '🗣️';
        headerDiv.appendChild(userTtsButton);

        const userCopyButton = document.createElement('button');
        userCopyButton.className = 'copy-message-button';
        userCopyButton.title = t('copy_text');
        userCopyButton.textContent = '📋';
        headerDiv.appendChild(userCopyButton);

        const editButton = document.createElement('button');
        editButton.className = 'edit-message-button';
        editButton.title = t('edit_message');
        editButton.textContent = '✏️';
        headerDiv.appendChild(editButton);
    }

    let contentHTML = '<div class="message-content">';

    if (typeof content === 'string') {
        // Structured content: {"prefix": "...", "text": "..."}
        if (content.startsWith('{')) {
            try {
                const parsed = JSON.parse(content);
                if (parsed && typeof parsed.prefix === 'string' && typeof parsed.text === 'string') {
                    const escapedPrefix = escapeHtml(parsed.prefix);
                    const escapedText = escapeHtml(parsed.text);
                    let lyricsHTML = '';
                    if (typeof parsed.lyrics === 'string' && parsed.lyrics.trim()) {
                        const lines = parsed.lyrics.split('\n')
                            .map(line => escapeHtml(line))
                            .join('<br>');
                        lyricsHTML = '<div class="song-lyrics">' + lines + '</div>';
                    }
                    let noticeHTML = '';
                    if (typeof parsed.notice === 'string' && parsed.notice.trim()) {
                        noticeHTML = '<div class="song-notice">' + escapeHtml(parsed.notice) + '</div>';
                    }
                    let lrcHTML = '';
                    if (parsed.lrc && parsed.lrc.id) {
                        lrcHTML = '<div class="song-lrc"><a href="/api/documents/' +
                            encodeURIComponent(parsed.lrc.id) + '">🎤 ' +
                            escapeHtml(parsed.lrc.name || 'LRC') + '</a></div>';
                    }
                    contentHTML += '<strong>' + escapedPrefix + '</strong>' + escapedText + lyricsHTML + noticeHTML + lrcHTML;
                    msgDiv.dataset.cleanText = [parsed.text, parsed.lyrics, parsed.notice].filter(Boolean).join('\n');
                } else {
                    throw new Error('not structured');
                }
            } catch (e) {
                const decodedText = (role === 'assistant') ? wrapBareHtmlDocument(decodeHtmlEntities(content)) : escapeHtml(content);
                contentHTML += marked.parse(decodedText);
            }
        } else if (content.startsWith('[')) {
            try {
                const parts = JSON.parse(content);
                let textContent = '';
                const contentAttachments = [];
                parts.forEach(part => {
                    if (part.type === 'text') textContent += part.text + '\n';
                    else if ((part.type === 'image' || part.type === 'audio' || part.type === 'file'
                        || part.type === 'video')
                        && (part.file_data || part.file_path)) {
                        // Render the legacy first attachment via the fileData
                        // parameters (below); the rest become inline chips.
                        contentAttachments.push(part);
                    }
                });
                if (textContent) {
                    const escapedText = escapeHtml(textContent.trim());
                    contentHTML += marked.parse(escapedText);
                }
                // Extra attachments: render inline. The legacy first one is
                // rendered from the fileData/filePath parameters below, so it
                // must be skipped here — but ONLY while those parameters are
                // present. Images queued in attachedFiles[] never occupy the
                // legacy slot, and the optimistic multi-image send passes no
                // parameters, so an unconditional slice(1) dropped image #1
                // (4 attached, 3 shown; the HTML export mirrors the DOM).
                const legacyRendersFirst = Boolean(fileData || filePath);
                if (contentAttachments.length > 0 && role === 'user') {
                    window.__extraAttachments = legacyRendersFirst
                        ? contentAttachments.slice(1)
                        : contentAttachments;
                } else {
                    window.__extraAttachments = null;
                }
            } catch (e) {
                const decodedText = (role === 'assistant') ? wrapBareHtmlDocument(decodeHtmlEntities(content)) : escapeHtml(content);
                contentHTML += marked.parse(decodedText);
            }
        } else {
            const decodedText = (role === 'assistant') ? wrapBareHtmlDocument(decodeHtmlEntities(content)) : escapeHtml(content);
            contentHTML += marked.parse(decodedText);
        }
    }

    contentHTML += '</div>';

    // Add header to message div
    msgDiv.appendChild(headerDiv);

    // Use DOM methods instead of innerHTML for security
    const contentDiv = document.createElement('div');
    contentDiv.className = 'message-content';
    contentDiv.innerHTML = DOMPurify.sanitize(contentHTML.replace('<div class="message-content">', '').replace('</div>', ''), {
        FORBID_TAGS: ['style', 'html', 'head', 'body', 'meta', 'link', 'title', 'base'],
    });
    msgDiv.appendChild(contentDiv);
    // After the append: the viewer looks up the message header to put the
    // drawing's download link beside the attachment ones, and a detached
    // element has no parent to search from (measured 2026-11-30: the link
    // stayed under the picture).
    if (typeof window.enhanceSvgBlocks === 'function') window.enhanceSvgBlocks(contentDiv);

    // File display
    if (fileData || filePath) {
        let fileHTML = '';
        let fileUrl = '';

        if (filePath) {
            fileUrl = '/api/files/' + filePath;
        } else if (fileData) {
            // An optimistic render may carry a blob URL over the File the person
            // picked (a phone clip is far too big to read into base64).
            fileUrl = String(fileData).startsWith('blob:')
                ? fileData
                : 'data:' + fileType + ';base64,' + fileData;
        }

        if (fileUrl) {
            if (fileType && fileType.startsWith('image/')) {
                // Create image container safely
                const imgContainer = document.createElement('div');
                imgContainer.className = 'image-container';
                const img = document.createElement('img');
                img.src = fileUrl;
                img.loading = 'lazy';
                img.className = 'attached-image';
                img.alt = fileName || 'attached image';
                img.title = t('click_to_enlarge');
                img.onclick = function() { openImageModal(this.src, fileName || t('image')); };
                imgContainer.appendChild(img);
                msgDiv.appendChild(imgContainer);
            } else if (fileType && fileType.startsWith('audio/')) {
                const audio = document.createElement('audio');
                audio.controls = true;
                audio.src = fileUrl;
                audio.preload = 'metadata';
                // The primary attachment renders here, not in the extras row;
                // the stylesheet alone left it at its intrinsic 300 px on the
                // first live render.
                audio.style.width = '100%';
                audio.style.minWidth = '100%';
                audio.style.display = 'block';
                msgDiv.appendChild(audio);
            } else if (fileType && fileType.startsWith('video/')) {
                const video = document.createElement('video');
                video.controls = true;
                video.preload = 'metadata';
                video.loading = 'lazy';
                video.src = fileUrl;
                video.style.maxWidth = '100%';
                video.style.borderRadius = '8px';
                msgDiv.appendChild(video);
            } else {
                // Create file link safely
                const fileDiv = document.createElement('div');
                fileDiv.className = 'attached-file';
                const fileIcon = document.createElement('span');
                fileIcon.className = 'file-icon';
                fileIcon.textContent = '📄';
                const fileLink = document.createElement('a');
                fileLink.href = fileUrl;
                fileLink.download = fileName || 'file';
                fileLink.textContent = fileName || 'file';
                fileDiv.appendChild(fileIcon);
                fileDiv.appendChild(fileLink);
                msgDiv.appendChild(fileDiv);
            }
        }
    }

    // Extra attachments (beyond the legacy first one) from the content JSON:
    // thumbnails for images, audio players, emoji file chips.
    const extraAttachments = window.__extraAttachments;
    window.__extraAttachments = null;
    if (extraAttachments && extraAttachments.length > 0) {
        const extraRow = document.createElement('div');
        extraRow.className = 'extra-attachments';
        for (const part of extraAttachments) {
            // A part needs either a server path or inline base64. History
            // reloads strip file_data for parts that have a file_path, and
            // legacy rows may have neither — building a data: URL from null
            // produced a broken image, so such parts are skipped.
            const hasSource = part.file_path || part.file_data;
            if (!hasSource) continue;
            const partUrl = part.file_path
                ? '/api/files/' + part.file_path
                : String(part.file_data || '').startsWith('blob:')
                    ? part.file_data
                    : 'data:' + part.file_type + ';base64,' + part.file_data;
            if (part.type === 'image' || (part.file_type && part.file_type.startsWith('image/'))) {
                const imgWrap = document.createElement('div');
                imgWrap.className = 'image-container';
                const img = document.createElement('img');
                img.src = partUrl;
                img.loading = 'lazy';
                img.className = 'attached-image';
                img.alt = part.file_name || 'attached image';
                img.title = t('click_to_enlarge');
                img.onclick = function () { openImageModal(this.src, part.file_name || t('image')); };
                imgWrap.appendChild(img);
                extraRow.appendChild(imgWrap);
            } else if (part.type === 'audio' || (part.file_type && part.file_type.startsWith('audio/'))) {
                const audio = document.createElement('audio');
                audio.controls = true;
                audio.src = partUrl;
                audio.preload = 'metadata';
                // Inline, not only in the stylesheet: the first render of a live
                // message happens before the layout settles and the player kept
                // its intrinsic 300 px until the page was reloaded.
                audio.style.width = '100%';
                audio.style.minWidth = '100%';
                extraRow.appendChild(audio);
            } else if (part.type === 'video' || (part.file_type && part.file_type.startsWith('video/'))) {
                // An attached clip is a player, like a generated video — the
                // generic branch below drew it as a 📄 "file" chip.
                const video = document.createElement('video');
                video.controls = true;
                video.preload = 'metadata';
                video.src = partUrl;
                video.style.maxWidth = '100%';
                video.style.borderRadius = '8px';
                extraRow.appendChild(video);
            } else {
                const fileDiv = document.createElement('div');
                fileDiv.className = 'attached-file';
                const icon = document.createElement('span');
                icon.className = 'file-icon';
                icon.textContent = '📄';
                const link = document.createElement('a');
                link.href = partUrl;
                link.download = part.file_name || 'file';
                link.textContent = part.file_name || 'file';
                fileDiv.appendChild(icon);
                fileDiv.appendChild(link);
                extraRow.appendChild(fileDiv);
            }
        }
        msgDiv.appendChild(extraRow);
    }

    const existingProgress = container.querySelector('.task-progress');
    if (existingProgress) {
        container.insertBefore(msgDiv, existingProgress);
    } else {
        container.appendChild(msgDiv);
    }
    if (isNearBottom(container)) scrollToBottom(container);
    updateMessageCount();
    if (typeof window.refreshRegenerateButtons === 'function') window.refreshRegenerateButtons();
    
    // TTS button handler
    const ttsButton = msgDiv.querySelector('.tts-button');
    if (ttsButton) {
        ttsButton.removeAttribute('onclick');
        ttsButton.addEventListener('click', (e) => {
            e.preventDefault();
            if (window.IS_RELOADING) return;
            if (typeof window.playTTS === 'function') {
                window.playTTS(ttsButton, msgDiv);
            } else {
                playTTS(ttsButton, msgDiv);
            }
        });
    }
    
    // Copy message button handler
    const copyButton = msgDiv.querySelector('.copy-message-button');
    if (copyButton) {
        copyButton.addEventListener('click', async (e) => {
            e.preventDefault();
            if (window.IS_RELOADING) return;
            const rawText = msgDiv.dataset.cleanText || msgDiv.dataset.rawText;
            if (!rawText) return;
            const success = await copyToClipboard(rawText);
            const originalHTML = copyButton.innerHTML;
            const originalTitle = copyButton.title;
            if (success) {
                copyButton.innerHTML = '✓';
                copyButton.title = t('copied');
                setTimeout(() => {
                    copyButton.innerHTML = originalHTML;
                    copyButton.title = originalTitle;
                }, 2000);
            } else {
                copyButton.innerHTML = '✗';
                copyButton.title = t('copy_failed');
                setTimeout(() => {
                    copyButton.innerHTML = originalHTML;
                    copyButton.title = originalTitle;
                }, 2000);
            }
        });
    }

    const editButton = msgDiv.querySelector('.edit-message-button');
    if (editButton) {
        editButton.addEventListener('click', (e) => {
            e.preventDefault();
            if (typeof window.startEditMessage === 'function') window.startEditMessage(msgDiv);
        });
    }
    const regenerateButton = msgDiv.querySelector('.regenerate-message-button');
    if (regenerateButton) {
        regenerateButton.addEventListener('click', (e) => {
            e.preventDefault();
            if (typeof window.regenerateMessage === 'function') window.regenerateMessage(msgDiv);
        });
    }
    
    setTimeout(() => {
        if (window.IS_RELOADING) return;
        addCopyButtonsToMessage(msgDiv);
        var c = document.getElementById('chat-messages');
        if (c && isNearBottom(c)) scrollToBottom(c);
    }, 50);
    
    return msgDiv;
}

async function copyToClipboard(text) {
    try {
        await navigator.clipboard.writeText(text);
        return true;
    } catch (err) {
        console.error('Clipboard API error:', err);
        try {
            const textarea = document.createElement('textarea');
            textarea.value = text;
            textarea.style.position = 'fixed';
            textarea.style.opacity = '0';
            document.body.appendChild(textarea);
            textarea.select();
            const success = document.execCommand('copy');
            document.body.removeChild(textarea);
            return success;
        } catch (fallbackErr) {
            console.error('Fallback copy error:', fallbackErr);
            return false;
        }
    }
}

async function handleCopyClick(button, codeElement) {
    if (window.IS_RELOADING) return;
    
    const code = codeElement.textContent || codeElement.innerText;
    const originalHTML = button.innerHTML;
    const originalClass = button.className;
    
    button.innerHTML = '⏳';
    button.disabled = true;
    
    const success = await copyToClipboard(code);
    
    if (success) {
        button.innerHTML = '✓';
        button.className = originalClass + ' copied';
        button.title = t('copied');
        setTimeout(() => {
            button.innerHTML = '📋';
            button.className = originalClass.replace(' copied', '');
            button.title = t('copy_code');
            button.disabled = false;
        }, 2000);
    } else {
        button.innerHTML = '✗';
        button.title = t('copy_failed');
        setTimeout(() => {
            button.innerHTML = '📋';
            button.title = t('copy_code');
            button.disabled = false;
        }, 2000);
    }
}

function handleOpenHtmlClick(codeBlock) {
    // Server-side preview: serves the message's HTML block with a relaxed
    // CSP. A blob: URL would inherit the chat's strict CSP and block CDN
    // imports (blank screen for e.g. Three.js pages). Streaming messages get
    // their data-message-id on task completion (events.js), loaded messages
    // get it from the DB (displayMessage).
    const messageEl = codeBlock.closest('.assistant-message, .bot-message');
    const messageId = messageEl?.dataset?.messageId;
    if (!messageId) {
        alert(t('open_html_unavailable'));
        return;
    }
    window.open(`/api/html-preview/${messageId}`, '_blank');
}

async function handleSaveHtmlClick(codeBlock, blockIndex) {
    const messageEl = codeBlock.closest('.assistant-message, .bot-message');
    const messageId = messageEl?.dataset?.messageId;
    if (!messageId) {
        alert(t('open_html_unavailable'));
        return;
    }
    const options = {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message_id: Number(messageId), block_index: blockIndex }),
        credentials: 'same-origin',
    };
    try {
        const response = typeof fetchWithCSRF === 'function'
            ? await fetchWithCSRF('/api/documents/from-message', options)
            : await fetch('/api/documents/from-message', options);
        const data = await response.json().catch(() => ({}));
        if (response.ok) {
            alert((t('save_html_ok') || 'Saved as {name}').replace('{name}', data.filename || ''));
        } else {
            alert(data.error || t('save_html_failed'));
        }
    } catch (error) {
        alert(t('save_html_failed'));
    }
}

function addCopyButtonsToMessage(messageElement) {
    if (window.IS_RELOADING) return;
    if (!messageElement) return;

    const codeBlocks = messageElement.querySelectorAll('pre code');
    const htmlBlocks = Array.from(messageElement.querySelectorAll('pre code.language-html'));
    codeBlocks.forEach((codeBlock) => {
        const parent = codeBlock.parentNode;
        if (codeBlock.closest('.code-block-wrapper')) return;

        const wrapper = document.createElement('div');
        wrapper.className = 'code-block-wrapper';

        const copyButton = document.createElement('button');
        copyButton.className = 'copy-code-button';
        copyButton.innerHTML = '📋';
        copyButton.title = t('copy_code');

        copyButton.addEventListener('click', (e) => {
            e.preventDefault();
            e.stopPropagation();
            if (window.IS_RELOADING) return;
            handleCopyClick(copyButton, codeBlock);
        });

        parent.parentNode.insertBefore(wrapper, parent);
        wrapper.appendChild(parent);
        wrapper.appendChild(copyButton);

        if (codeBlock.classList.contains('language-html')) {
            const openButton = document.createElement('button');
            openButton.className = 'open-html-button';
            openButton.innerHTML = '&#9654;';
            openButton.title = t('open_html');

            openButton.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                if (window.IS_RELOADING) return;
                handleOpenHtmlClick(codeBlock);
            });

            wrapper.insertBefore(openButton, copyButton);

            const saveButton = document.createElement('button');
            saveButton.className = 'save-html-button';
            saveButton.innerHTML = '&#128190;';
            saveButton.title = t('save_html');
            saveButton.addEventListener('click', (e) => {
                e.preventDefault();
                e.stopPropagation();
                if (window.IS_RELOADING) return;
                handleSaveHtmlClick(codeBlock, htmlBlocks.indexOf(codeBlock));
            });
            wrapper.insertBefore(saveButton, copyButton);
        }
    });
}

function setupCopyButtonsObserver() {
    const chatMessages = document.getElementById('chat-messages');
    if (!chatMessages) return;
    
    const observer = new MutationObserver((mutations) => {
        mutations.forEach((mutation) => {
            mutation.addedNodes.forEach((node) => {
                if (window.IS_RELOADING) return;
                if (node.nodeType === Node.ELEMENT_NODE) {
                    if (node.classList && (node.classList.contains('user-message') || node.classList.contains('assistant-message') || node.classList.contains('bot-message'))) {
                        addCopyButtonsToMessage(node);
                    }
                    const messages = node.querySelectorAll?.('.user-message, .assistant-message, .bot-message');
                    if (messages) messages.forEach(addCopyButtonsToMessage);
                }
            });
        });
    });
    
    observer.observe(chatMessages, { childList: true, subtree: true });
}

// RAG citations link to /api/documents/<id>?chunk=<n>. Open the in-app
// document preview instead of downloading the file.
document.addEventListener('click', function(event) {
    if (!event.target || typeof event.target.closest !== 'function') return;
    const link = event.target.closest('a[href^="/api/documents/"]');
    if (!link) return;
    let url;
    try {
        url = new URL(link.getAttribute('href'), window.location.origin);
    } catch (e) {
        return;
    }
    const match = url.pathname.match(/^\/api\/documents\/([^/]+)$/);
    if (!match || !url.searchParams.has('chunk')) return;
    if (typeof openDocumentPreview !== 'function') return;
    event.preventDefault();
    openDocumentPreview(decodeURIComponent(match[1]), '');
});