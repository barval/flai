// static/js/chat-utils.js
// Utility functions used across chat modules

function formatString(str, params) {
    return str.replace(/{(\w+)}/g, (match, key) => params[key] || match);
}

function pad(n) {
    return n.toString().padStart(2, '0');
}

function formatFileSize(bytes) {
    if (bytes === 0) return '0 ' + t('byte_abbr');
    if (!bytes) return '';
    const k = 1024;
    const units = [
        t('byte_abbr'),
        t('kb_abbr'),
        t('mb_abbr'),
        t('gb_abbr')
    ];
    const i = Math.floor(Math.log(bytes) / Math.log(k));
    return parseFloat((bytes / Math.pow(k, i)).toFixed(1)) + ' ' + units[i];
}

function decodeHtmlEntities(text) {
    if (!text) return '';
    const textarea = document.createElement('textarea');
    textarea.innerHTML = text;
    return textarea.value;
}

// Files are stored under a UUID while the chat shows a readable name. A plain
// click on a link uses its `download` attribute, but the browser's "Save link
// as..." takes the name the server sends in Content-Disposition — without this
// it offered <uuid>.mp3 (measured 2026-12-02). Players and previews keep the
// plain URL so the file still streams inline.
function downloadFileUrl(filePath, fileName) {
    const url = '/api/files/' + filePath;
    if (!fileName) return url;
    return url + '?download=' + encodeURIComponent(fileName);
}

// Build the token-counter header segment shown between the ⏱️ duration and
// the 🚀 tps sections. Format: "🔢 (▲prompt ▼completion) tok" — ▲ first is
// the user's OUTGOING request (everything sent to the model: text, images,
// video frames, documents), ▼ second is the model's INCOMING answer (what
// the user receives). Returns an HTML string or '' when no data is available.
// Shared by chat-messages.js (history render) and events.js (live finalize).
function tokenStatsHTML(promptTokens, completionTokens) {
    const prompt = parseInt(promptTokens, 10);
    const completion = parseInt(completionTokens, 10);
    if (isNaN(prompt) && isNaN(completion)) return '';
    if (!prompt && !completion) return '';
    const fmt = (n) => (isNaN(n) ? null : n.toLocaleString());
    const output = fmt(completion);
    const input = fmt(prompt);
    return ' <span class="text-muted token-stats">🔢 (' +
        (input === null ? '' : '▲' + input) +
        (input !== null && output !== null ? ' ' : '') +
        (output === null ? '' : '▼' + output) +
        ') ' + t('tokens_unit') + ' |</span>';
}

// Build the per-session token-total segment for the session-list card.
// Format: "[▲request ▼answer]" (▲ = prompt/the user's outgoing requests,
// ▼ = completion/the model's incoming answers) with the same
// thousands separators as tokenStatsHTML. Returns '' when both totals are 0
// (sessions with no messages yet hide the block entirely).
function sessionTokenStatsHTML(promptTotal, completionTotal) {
    const prompt = parseInt(promptTotal, 10) || 0;
    const completion = parseInt(completionTotal, 10) || 0;
    if (!prompt && !completion) return '';
    const fmt = (n) => n.toLocaleString();
    return ' [<span class="text-muted token-stats">▲' + fmt(prompt) + ' ▼' + fmt(completion) + '</span>]';
}

// Accumulate the token totals of a freshly completed response into the local
// sessionsData entry so the sidebar re-renders with fresh sums without
// waiting for /api/sessions (mirrors the message_count increment pattern).
// Null/absent token fields (legacy estimate-only messages) are skipped.
function accumulateSessionTokens(sessionId, promptTokens, completionTokens) {
    if (!sessionId || !sessionsData[sessionId]) return;
    const prompt = parseInt(promptTokens, 10);
    const completion = parseInt(completionTokens, 10);
    if (Number.isFinite(completion)) {
        sessionsData[sessionId].total_completion_tokens = (sessionsData[sessionId].total_completion_tokens || 0) + completion;
    }
    if (Number.isFinite(prompt)) {
        sessionsData[sessionId].total_prompt_tokens = (sessionsData[sessionId].total_prompt_tokens || 0) + prompt;
    }
}

// Calculate response duration string from response_time (object or scalar).
// Returns "12.3" or null. Shared by chat-messages.js and events.js.
function formatResponseDuration(responseTime) {
    if (!responseTime) return null;
    if (typeof responseTime === 'object') {
        if (responseTime.mm_time && responseTime.gen_time) {
            return (parseFloat(responseTime.mm_time) + parseFloat(responseTime.gen_time)).toFixed(1);
        }
        if (responseTime.router && responseTime.chat) {
            return (parseFloat(responseTime.router) + parseFloat(responseTime.chat)).toFixed(1);
        }
        if (responseTime.mm_time) {
            return parseFloat(responseTime.mm_time).toFixed(1);
        }
        if (responseTime.gen_time) {
            return parseFloat(responseTime.gen_time).toFixed(1);
        }
        return null;
    }
    if (typeof responseTime === 'number' || !isNaN(parseFloat(responseTime))) {
        return parseFloat(responseTime).toFixed(1);
    }
    return null;
}

function formatFullDateTime(ts) {
    if (!ts) return '';
    try {
        const date = new Date(ts);
        if (isNaN(date.getTime())) {
            return ts.replace('T', ' ').slice(0, 19);
        }
        const options = {
            year: 'numeric', month: '2-digit', day: '2-digit',
            hour: '2-digit', minute: '2-digit', second: '2-digit'
        };
        return date.toLocaleString(CURRENT_LANG === 'ru' ? 'ru-RU' : 'en-US', options).replace(',', '');
    } catch (e) {
        return ts.replace('T', ' ').slice(0, 19);
    }
}

function openImageModal(imgSrc, imgAlt) {
    const modal = document.getElementById('image-modal');
    const modalImg = document.getElementById('modal-image');
    const captionText = document.getElementById('modal-caption');
    modal.style.display = "block";
    modalImg.src = imgSrc;
    // A raster image is already larger than the chat column, so max-width alone
    // enlarges it. A vector keeps its own intrinsic size and would open at
    // exactly the size it had in the message; the class lets CSS scale it.
    modalImg.classList.toggle('is-vector', String(imgSrc || '').startsWith('data:image/svg+xml'));
    captionText.textContent = imgAlt;
}

function closeImageModal() {
    const modal = document.getElementById('image-modal');
    modal.style.display = "none";
}

// Highlight the sentence currently being spoken inside a message without
// mutating the rendered DOM. Uses the CSS Custom Highlight API; silently does
// nothing when the browser does not support it.
function clearCssTextHighlight(name) {
    if (window.CSS && window.CSS.highlights) {
        try { window.CSS.highlights.delete(name); } catch (err) { /* ignore */ }
    }
}

// Strip markdown that never reaches the rendered DOM, so a sentence taken from
// the raw markdown can be matched against the message text: links keep only
// their label, images and URLs disappear, inline/emphasis markers drop out.
function stripMarkdownForHighlight(text) {
    let s = String(text || '');
    if (typeof decodeHtmlEntities === 'function') s = decodeHtmlEntities(s);
    s = s.replace(/\u00a0/g, ' ');
    s = s.replace(/```[\s\S]*?```|~~~[\s\S]*?~~~/g, ' ');
    s = s.replace(/(?:```|~~~)[\s\S]*$/g, ' ');
    s = s.replace(/!\[[^\]]*\]\([^)]*\)/g, ' ');
    s = s.replace(/\[([^\]]*)\]\([^)]*\)/g, '$1');
    s = s.replace(/\[([^\]]+)\]\[[^\]]*\]/g, '$1');
    s = s.replace(/<https?:\/\/[^>]+>/g, ' ');
    s = s.replace(/https?:\/\/\S+/g, ' ');
    s = s.replace(/<\/?[^>]+>/g, ' ');
    s = s.replace(/[`*_~#>|]/g, ' ');
    return s;
}

function extractHighlightTokens(text, fromMarkdown) {
    const source = fromMarkdown ? stripMarkdownForHighlight(text) : String(text || '');
    const tokens = [];
    const re = /[\p{L}\p{N}]+/gu;
    let match;
    while ((match = re.exec(source)) !== null) {
        tokens.push({ token: match[0].toLowerCase(), start: match.index, end: match.index + match[0].length });
    }
    return tokens;
}

function highlightSentenceInElement(name, root, sentence) {
    clearCssTextHighlight(name);
    if (!root || !sentence || !window.CSS || !window.CSS.highlights || typeof Highlight === 'undefined') {
        return false;
    }
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    const nodes = [];
    let raw = '';
    let node;
    while ((node = walker.nextNode())) {
        if (!node.nodeValue) continue;
        nodes.push({ node: node, start: raw.length, end: raw.length + node.nodeValue.length });
        raw += node.nodeValue;
    }
    if (!nodes.length) return false;
    const domTokens = extractHighlightTokens(raw, false);
    const sentenceTokens = extractHighlightTokens(sentence, true);
    if (!domTokens.length || !sentenceTokens.length) return false;

    let bestStart = -1;
    let bestLength = 0;
    for (let i = 0; i < domTokens.length; i++) {
        if (domTokens[i].token !== sentenceTokens[0].token) continue;
        let matched = 0;
        while (matched < sentenceTokens.length && i + matched < domTokens.length &&
               domTokens[i + matched].token === sentenceTokens[matched].token) {
            matched++;
        }
        if (matched > bestLength) {
            bestStart = i;
            bestLength = matched;
            if (bestLength === sentenceTokens.length) break;
        }
    }
    if (bestStart === -1 || bestLength === 0) return false;

    const rawStart = domTokens[bestStart].start;
    const rawEnd = domTokens[bestStart + bestLength - 1].end;
    let startNode = null;
    let startOffset = 0;
    let endNode = null;
    let endOffset = 0;
    for (let i = 0; i < nodes.length; i++) {
        const item = nodes[i];
        if (!startNode && rawStart >= item.start && rawStart < item.end) {
            startNode = item.node;
            startOffset = rawStart - item.start;
        }
        if (rawEnd > item.start && rawEnd <= item.end) {
            endNode = item.node;
            endOffset = rawEnd - item.start;
            break;
        }
    }
    if (!startNode || !endNode) return false;
    try {
        const range = document.createRange();
        range.setStart(startNode, startOffset);
        range.setEnd(endNode, endOffset);
        window.CSS.highlights.set(name, new Highlight(range));
        return true;
    } catch (err) {
        return false;
    }
}

// Models sometimes wrap a citation as a bare path in square brackets
// ("[/api/documents/<id>?chunk=0]") instead of a Markdown link. Turn such text
// into a labelled link to the in-app document preview, skipping code and real
// links so literal examples stay intact.
function makeCitationLinksClickable(root) {
    if (!root || typeof document === 'undefined' || typeof document.createTreeWalker !== 'function') return;
    const labelTemplate = (typeof t === 'function' && typeof window.TRANSLATIONS === 'object' &&
        Object.prototype.hasOwnProperty.call(window.TRANSLATIONS, 'rag_source_link'))
        ? t('rag_source_link') : 'Source {n}';
    const numbers = new Map();
    function sourceNumber(href) {
        if (!numbers.has(href)) numbers.set(href, numbers.size + 1);
        return numbers.get(href);
    }
    if (typeof root.querySelectorAll === 'function') {
        root.querySelectorAll('a[href^="/api/documents/"]').forEach(function (anchor) {
            sourceNumber(anchor.getAttribute('href') || '');
        });
    }
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    const nodes = [];
    let node;
    while ((node = walker.nextNode())) nodes.push(node);
    const pattern = /\[\s*(\/api\/documents\/[^\s\]]+\?chunk=[^\s\]]+)\s*\]/g;
    nodes.forEach(function (textNode) {
        const parent = textNode.parentElement;
        if (parent && typeof parent.closest === 'function' &&
            parent.closest('a, code, pre, script, style, textarea, button')) return;
        const text = textNode.nodeValue || '';
        pattern.lastIndex = 0;
        if (!pattern.test(text)) return;
        pattern.lastIndex = 0;
        const fragment = document.createDocumentFragment();
        let last = 0;
        let match;
        while ((match = pattern.exec(text)) !== null) {
            if (match.index > last) fragment.appendChild(document.createTextNode(text.slice(last, match.index)));
            const link = document.createElement('a');
            link.setAttribute('href', match[1]);
            link.textContent = labelTemplate.replace('{n}', String(sourceNumber(match[1])));
            fragment.appendChild(link);
            last = match.index + match[0].length;
        }
        if (last < text.length) fragment.appendChild(document.createTextNode(text.slice(last)));
        textNode.parentNode.replaceChild(fragment, textNode);
    });
}

// Every link rendered inside a model answer opens in a separate tab, so a
// source or citation never replaces the running chat. Runs after sanitizing;
// no-op targets (#anchor) keep their in-page behaviour.
function makeLinksOpenInNewTab(root) {
    if (!root || typeof root.querySelectorAll !== 'function') return;
    root.querySelectorAll('a[href]').forEach(function (link) {
        const href = link.getAttribute('href') || '';
        if (!href || href.startsWith('#')) return;
        link.setAttribute('target', '_blank');
        const rel = (link.getAttribute('rel') || '').split(/\s+/).filter(Boolean);
        if (!rel.includes('noopener')) rel.push('noopener');
        if (!rel.includes('noreferrer')) rel.push('noreferrer');
        link.setAttribute('rel', rel.join(' '));
    });
}
