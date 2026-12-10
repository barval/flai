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
    // Measured in Chrome: 437 000 characters with 3 699 regions sanitize in
    // 41 ms and decode in 22 ms, while 2 670 000 with 9 797 regions take 183 ms
    // — so this ceiling leaves room for a detailed trace and stops far short of
    // a frozen tab (2026-12-10).
    const MAX_CHARS = 700000;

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

    function label(key, fallback) {
        return (typeof t === 'function' && t(key)) || fallback;
    }

    function actionButton(symbol, labelKey, onClick) {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'svg-figure-action';
        button.textContent = symbol;
        const text = label(labelKey, labelKey);
        button.title = text;
        button.setAttribute('aria-label', text);
        button.addEventListener('click', onClick);
        return button;
    }

    function downloadLink(src, name, className) {
        const link = document.createElement('a');
        link.className = className;
        link.href = src;
        link.download = name;
        link.textContent = '⬇️';
        const text = label('download_drawing', 'download_drawing');
        link.title = text;
        link.setAttribute('aria-label', text);
        link.addEventListener('click', function (event) {
            event.stopPropagation();
        });
        return link;
    }

    function buildFigure(code) {
        const markup = code.textContent || '';
        if (!markup || markup.length > MAX_CHARS) return null;
        const src = svgDataUri(markup);
        if (!src) return null;

        const pre = code.closest('pre');
        if (!pre || !pre.parentNode) return null;
        const title = svgTitle(markup);
        const fallback = label('image', 'image');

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
            const text = document.createElement('span');
            text.className = 'svg-figure-title';
            text.textContent = title;
            caption.appendChild(text);
        }
        // A re-render restarts the animation without a page reload.
        caption.appendChild(actionButton('↻', 'replay_animation', function () {
            img.src = 'data:image/svg+xml;charset=utf-8,';
            img.src = src;
        }));
        figure.appendChild(caption);

        return {
            figure: figure,
            pre: pre,
            src: src,
            name: (title || fallback) + '.svg',
            caption: caption,
        };
    }

    // A drawing above MAX_CHARS stays markup, and the person is told why: the
    // block alone reads as a bug rather than as a refusal by the viewer.
    function oversizeNotice(code) {
        const markup = code.textContent || '';
        const pre = code.closest('pre');
        if (!pre || !pre.parentNode) return;
        const note = document.createElement('div');
        note.className = 'svg-notice';
        const text = document.createElement('span');
        text.className = 'svg-notice-text';
        const template = label('svg_too_large',
            'This drawing is too large to display (%s characters). The markup is below.');
        text.textContent = template.replace('%s', String(markup.length));
        note.appendChild(text);
        const name = (svgTitle(markup) || label('image', 'image')) + '.svg';
        const uri = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(markup.trim());
        note.appendChild(downloadLink(uri, name, 'svg-notice-action'));
        pre.parentNode.insertBefore(note, pre);
    }

    function renderInto(root) {
        if (!root || !root.querySelectorAll) return [];
        const drawings = [];
        root.querySelectorAll('pre > code.language-svg').forEach(function (code) {
            if ((code.textContent || '').length > MAX_CHARS) {
                oversizeNotice(code);
                return;
            }
            const built = buildFigure(code);
            if (!built) return;
            built.pre.replaceWith(built.figure);
            drawings.push(built);
        });
        return drawings;
    }

    function placeDownload(header, link) {
        // Immediately before the speak button, after the metadata spans:
        // `⬇️ 🗣️ 📋` (measured 2026-12-01). A header without actions appends.
        const actions = header.querySelector('.tts-button');
        if (actions) {
            header.insertBefore(link, actions);
        } else {
            header.appendChild(link);
        }
    }

    /**
     * Replace every fenced svg code block inside `root` with a picture.
     * Safe to call on a subtree that was already enhanced: replaced blocks are
     * gone, so nothing is processed twice.
     */
    window.enhanceSvgBlocks = function (root) {
        const drawings = renderInto(root);
        if (!drawings.length) return;

        // Downloads sit in the message header next to the attachment ones, so a
        // drawing behaves like any other file the answer carries. The task view
        // has no such header: there the link stays under the drawing.
        const message = root.closest && root.closest('.assistant-message, .bot-message');
        const header = message && message.querySelector('.message-header');
        if (header) {
            header.querySelectorAll('a[data-svg-download]').forEach(function (old) {
                old.remove();
            });
        }
        drawings.forEach(function (drawing) {
            if (header) {
                const link = downloadLink(drawing.src, drawing.name, 'download-link-inline');
                link.dataset.svgDownload = '1';
                placeDownload(header, link);
            } else {
                drawing.caption.appendChild(downloadLink(drawing.src, drawing.name, 'svg-figure-action'));
            }
        });
    };
})();
