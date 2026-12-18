const API_KEYS_ENDPOINT = '/api-keys/tokens';

function apiKeysPanel() {
    return document.getElementById('api-keys-panel');
}

function apiKeysFormatDate(value) {
    if (!value) return '—';
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? value : date.toLocaleString();
}

function apiKeysRequest(url, options = {}) {
    if (typeof fetchWithCSRF === 'function') return fetchWithCSRF(url, options);
    return fetch(url, { ...options, credentials: 'same-origin' });
}

async function gpuBudgetLoad() {
    const section = document.getElementById('gpu-budget-section');
    const text = document.getElementById('gpu-budget-text');
    if (!section || !text) return;
    try {
        const response = await apiKeysRequest('/api-keys/gpu-budget');
        if (!response.ok) return;
        const data = await response.json();
        if (!data.enabled) {
            section.hidden = true;
            return;
        }
        section.hidden = false;
        text.textContent = (section.dataset.remainingTemplate || '{remaining} / {limit}')
            .replace('{remaining}', String(data.remaining_minutes))
            .replace('{limit}', String(data.limit_minutes));
    } catch (error) {
        section.hidden = true;
    }
}

async function webhookLoad() {
    const urlInput = document.getElementById('webhook-url-input');
    const secretInput = document.getElementById('webhook-secret-input');
    const status = document.getElementById('webhook-status');
    if (!urlInput || !secretInput) return;
    try {
        const response = await apiKeysRequest('/api-keys/webhook');
        if (!response.ok) return;
        const data = await response.json();
        urlInput.value = data.url || '';
        secretInput.value = '';
        secretInput.placeholder = data.has_secret
            ? (data.masked_secret || '••••')
            : (document.getElementById('webhook-section')?.dataset.secretPlaceholder || 'Secret (optional)');
        if (status) status.hidden = true;
    } catch (error) {
        // The panel still works; an unreachable endpoint leaves the fields empty.
    }
}

async function webhookSave() {
    const section = document.getElementById('webhook-section');
    const urlInput = document.getElementById('webhook-url-input');
    const secretInput = document.getElementById('webhook-secret-input');
    const status = document.getElementById('webhook-status');
    if (!urlInput || !secretInput) return;
    const payload = { url: urlInput.value.trim(), secret: secretInput.value.trim() };
    try {
        const response = await apiKeysRequest('/api-keys/webhook', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await response.json().catch(() => ({}));
        if (status) {
            status.hidden = false;
            status.textContent = response.ok
                ? (payload.url ? (section?.dataset.savedLabel || 'Saved') : (section?.dataset.clearedLabel || 'Removed'))
                : (data.error || 'Error');
        }
        if (response.ok) {
            secretInput.value = '';
            webhookLoad();
        }
    } catch (error) {
        if (status) {
            status.hidden = false;
            status.textContent = 'Error';
        }
    }
}

async function apiKeysLoad() {
    const body = document.getElementById('api-keys-body');
    const panel = apiKeysPanel();
    if (!body || !panel) return;
    gpuBudgetLoad();
    webhookLoad();

    const response = await apiKeysRequest(API_KEYS_ENDPOINT);
    if (!response.ok) return;
    const data = await response.json();
    body.replaceChildren();

    (data.tokens || []).forEach((token) => {
        const row = document.createElement('tr');
        const nameCell = document.createElement('td');
        const prefixCell = document.createElement('td');
        const prefix = document.createElement('code');
        const datesCell = document.createElement('td');
        const createdLine = document.createElement('span');
        const usedLine = document.createElement('span');
        const actionCell = document.createElement('td');

        nameCell.textContent = token.name;
        prefix.textContent = `${token.token_prefix}…`;
        prefixCell.appendChild(prefix);
        createdLine.className = 'api-keys-date-line';
        createdLine.textContent = apiKeysFormatDate(token.created_at);
        usedLine.className = 'api-keys-date-line';
        usedLine.textContent = token.revoked_at ? '—' : apiKeysFormatDate(token.last_used_at);
        datesCell.append(createdLine, usedLine);

        if (token.revoked_at) {
            row.classList.add('revoked');
            const remove = document.createElement('button');
            remove.className = 'api-keys-revoke api-keys-delete';
            remove.textContent = panel.dataset.deleteLabel || 'Delete';
            remove.addEventListener('click', async () => {
                if (!window.confirm(panel.dataset.deleteConfirm || '')) return;
                const deleteResponse = await apiKeysRequest(`${API_KEYS_ENDPOINT}/${token.id}`, {
                    method: 'DELETE',
                });
                if (deleteResponse.ok) apiKeysLoad();
            });
            actionCell.appendChild(remove);
        } else {
            const revoke = document.createElement('button');
            revoke.className = 'api-keys-revoke';
            revoke.textContent = panel.dataset.revokeLabel;
            revoke.addEventListener('click', async () => {
                if (!window.confirm(panel.dataset.revokeConfirm)) return;
                const revokeResponse = await apiKeysRequest(`${API_KEYS_ENDPOINT}/${token.id}/revoke`, {
                    method: 'POST',
                });
                if (revokeResponse.ok) apiKeysLoad();
            });
            actionCell.appendChild(revoke);
        }

        row.append(nameCell, prefixCell, datesCell, actionCell);
        body.appendChild(row);
    });
}

async function apiKeysCreate() {
    const input = document.getElementById('api-key-name');
    const response = await apiKeysRequest(API_KEYS_ENDPOINT, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: input ? input.value.trim() : '' }),
    });
    if (!response.ok) return;

    const data = await response.json();
    const box = document.getElementById('api-key-once');
    const plaintext = document.getElementById('api-key-plaintext');
    if (box && plaintext) {
        plaintext.textContent = data.token;
        box.hidden = false;
    }
    if (input) input.value = '';
    apiKeysLoad();
}

async function apiKeysCopy() {
    const plaintext = document.getElementById('api-key-plaintext');
    if (!plaintext) return;
    try {
        await navigator.clipboard.writeText(plaintext.textContent);
    } catch {
        const range = document.createRange();
        range.selectNodeContents(plaintext);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    const button = document.getElementById('api-keys-btn');
    const panel = apiKeysPanel();
    if (!button || !panel) return;

    button.addEventListener('click', () => {
        panel.hidden = !panel.hidden;
        if (!panel.hidden) apiKeysLoad();
    });
    document.getElementById('api-keys-close')?.addEventListener('click', () => {
        panel.hidden = true;
    });
    document.getElementById('api-key-create')?.addEventListener('click', apiKeysCreate);
    document.getElementById('api-key-copy')?.addEventListener('click', apiKeysCopy);
    document.getElementById('webhook-save-btn')?.addEventListener('click', webhookSave);
});
