/**
 * A drawing the model pasted as a ```svg block is shown as a picture.
 *
 * The server stopped storing such a block as a document (v13.8): a drawing made
 * in passing belongs in the answer, and the library gets a file only when the
 * model calls write_document. The markup arrives inside a <pre><code> block, so
 * this module turns it into an <img> with a data URI.
 *
 * An <img> context never executes script, and the page CSP lets an image load
 * only from 'self', data: and blob:, so a drawing cannot fetch anything remote
 * either. Animation is preserved: CSS animation and SMIL both play inside an
 * <img>. DOMPurify runs first as the second line of defence.
 */
(function () {
    'use strict';

    // A drawing larger than this is not worth the render stall; it stays code.
    const MAX_CHARS = 300000;

    function svgTitle(markup) {
        const match = /<title[^>]*>([^<]{1,120})<\/title>/i.exec(markup || '');
        return match ? match[1].trim() : '';
    }

    function svgDataUri(markup) {
        let cleaned = String(markup || '').trim();
        if (!cleaned) return '';
        if (typeof DOMPurify !== 'undefined') {
            cleaned = DOMPurify.sanitize(cleaned, { USE_PROFILES: { svg: true, svgFilters: true } });
        }
        if (!cleaned.trim()) return '';
        // DOMPurify drops the namespace declaration; an SVG without it does not
        // render as an image.
        if (!/xmlns\s*=/.test(cleaned.slice(0, 400))) {
            cleaned = cleaned.replace(/^<svg\b/i, '<svg xmlns="http://www.w3.org/2000/svg"');
        }
        return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(cleaned);
    }

    function actionButton(symbol, labelKey, onClick) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'svg-figure-action';
        button.textContent = symbol;
        const label = (typeof t === 'function' && t(labelKey)) || labelKey;
        button.title = label;
        button.setAttribute('aria-label', label);
        button.addEventListener('click', onClick);
        return button;
    }

    function buildFigure(code) {
        const markup = code.textContent || '';
        if (!markup || markup.length > MAX_CHARS) return null;
        const src = svgDataUri(markup);
        if (!src) return null;

        const pre = code.closest('pre');
        if (!pre || !pre.parentNode) return null;
        const title = svgTitle(markup);
        const fallback = (typeof t === 'function' && t('image')) || 'image';

        const figure = document.createElement('figure');
        figure.className = 'svg-figure';

        const img = document.createElement('img');
        img.className = 'svg-figure-image';
        img.src = src;
        img.alt = title || fallback;
        img.loading = 'lazy';
        img.addEventListener('click', function () {
            if (typeof openImageModal === 'function') openImageModal(img.src, title || fallback);
        });
        figure.appendChild(img);

        const caption = document.createElement('figcaption');
        caption.className = 'svg-figure-caption';
        if (title) {
            const label = document.createElement('span');
            label.className = 'svg-figure-title';
            label.textContent = title;
            caption.appendChild(label);
        }

        const download = document.createElement('a');
        download.className = 'svg-figure-action';
        download.href = src;
        download.download = (title || fallback) + '.svg';
        download.textContent = '⬇';
        const downloadLabel = (typeof t === 'function' && t('download_drawing')) || 'download_drawing';
        download.title = downloadLabel;
        download.setAttribute('aria-label', downloadLabel);
        caption.appendChild(download);

        // A re-render restarts the animation without a page reload.
        caption.appendChild(actionButton('↻', 'replay_animation', function () {
            img.src = 'data:image/svg+xml;charset=utf-8,';
            img.src = src;
        }));

        // The raw markup stays available, hidden until asked for.
        const source = document.createElement('pre');
        source.className = 'svg-figure-source';
        source.hidden = true;
        const sourceCode = document.createElement('code');
        sourceCode.className = 'language-svg';
        sourceCode.textContent = markup;
        source.appendChild(sourceCode);
        caption.appendChild(actionButton('</>', 'show_source', function () {
            source.hidden = !source.hidden;
        }));

        figure.appendChild(caption);
        figure.appendChild(source);
        return { figure: figure, pre: pre };
    }

    /**
     * Replace every fenced svg code block inside `root` with a picture.
     * Safe to call on a subtree that was already enhanced: replaced blocks are
     * gone, so nothing is processed twice.
     */
    window.enhanceSvgBlocks = function (root) {
        if (!root || !root.querySelectorAll) return;
        const blocks = root.querySelectorAll('pre > code.language-svg');
        blocks.forEach(function (code) {
            const built = buildFigure(code);
            if (!built) return;
            built.pre.replaceWith(built.figure);
        });
    };
})();
