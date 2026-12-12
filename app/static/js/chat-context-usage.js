// app/static/js/chat-context-usage.js
// Fill of the context window above the composer: "24K (18%)" — the first number
// is what is used, the second its share of the window. The used amount is the
// real prompt size of the last answer's final model call (messages.context_tokens),
// not the billed sum of every call in the request: the router prompt and each
// tool round would count the same history again. An older answer has no
// context_tokens, so prompt_tokens is the fallback. The draft being typed is
// estimated on top, because it is about to become part of that prompt.

(function () {
    'use strict';

    // Russian lands at ~2.0–2.5 chars per token; English at ~3.2. A draft is a
    // few dozen tokens against a window of thousands, so one blended value is
    // enough and never changes the rounded percentage by more than a point.
    const DRAFT_CHARS_PER_TOKEN = 3.0;

    let baseTokens = 0;

    function formatTokens(tokens) {
        if (tokens >= 10000) return Math.round(tokens / 1000) + 'K';
        if (tokens >= 1000) return (tokens / 1000).toFixed(1).replace(/\.0$/, '') + 'K';
        return String(Math.max(0, Math.round(tokens)));
    }

    function render() {
        const el = document.getElementById('context-usage');
        if (!el) return;
        const windowSize = Number(window.CONTEXT_WINDOW) || 0;
        if (windowSize <= 0) {
            el.hidden = true;
            return;
        }
        const input = document.getElementById('message-input');
        const draft = input ? input.value.length / DRAFT_CHARS_PER_TOKEN : 0;
        const used = Math.round(baseTokens + draft);
        const percent = Math.min(100, Math.max(0, Math.round((used / windowSize) * 100)));
        el.textContent = formatTokens(used) + ' (' + percent + '%)';
        el.hidden = false;
        el.classList.toggle('context-usage-low', percent <= 75);
        el.classList.toggle('context-usage-mid', percent > 75 && percent <= 95);
        el.classList.toggle('context-usage-high', percent >= 96);
    }

    // The last answer's real prompt size for the conversation now on screen.
    window.updateContextUsage = function (tokens) {
        baseTokens = Number(tokens) || 0;
        render();
    };

    function init() {
        const input = document.getElementById('message-input');
        if (input) input.addEventListener('input', render);
        render();
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', init);
    } else {
        init();
    }
})();
