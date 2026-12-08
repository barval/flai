// app/static/js/admin-models.js
// Handles model management tab in admin panel
// Updated for llama.cpp (llama-server OpenAI-compatible API)

let currentModelConfigs = {};
let modelDetails = {};
let modelListCache = {};

// Parse a fetch Response as JSON, producing a readable error message when the
// server returns HTML (e.g. a 500 debug page) instead of JSON.
async function safeJson(resp) {
    const text = await resp.text();
    try {
        return JSON.parse(text);
    } catch (e) {
        throw new Error('HTTP ' + resp.status + ' ' + resp.statusText + (text ? ' — ' + text.slice(0, 120) : ''));
    }
}

function initAdminTabs() {
    const tabs = document.querySelectorAll('.admin-tab');
    tabs.forEach(tab => {
        tab.addEventListener('click', function() {
            const target = this.dataset.tab;
            document.querySelectorAll('.admin-tab').forEach(t => t.classList.remove('active'));
            document.querySelectorAll('.admin-tab-content').forEach(c => c.classList.remove('active'));
            this.classList.add('active');
            document.getElementById(target + '-tab').classList.add('active');
            localStorage.setItem('admin_active_tab', target);
        });
    });
    // Restore the active tab after a full reload (e.g. language switch).
    const saved = localStorage.getItem('admin_active_tab');
    if (saved) {
        const savedBtn = document.querySelector('.admin-tab[data-tab="' + saved + '"]');
        const savedContent = document.getElementById(saved + '-tab');
        if (savedBtn && savedContent) {
            tabs.forEach(t => t.classList.remove('active'));
            document.querySelectorAll('.admin-tab-content').forEach(c => c.classList.remove('active'));
            savedBtn.classList.add('active');
            savedContent.classList.add('active');
        }
    }
}

function loadModelConfigs() {
    dlog('loadModelConfigs called');
    fetch('/admin/api/model_configs', { credentials: 'same-origin' })
        .then(res => {
            dlog('model_configs response status:', res.status);
            return res.json();
        })
        .then(configs => {
            dlog('Loaded model configs:', configs);
            currentModelConfigs = configs;
            renderModelCards();
        })
        .catch(err => console.error('Error loading model configs:', err));
}

function renderModelCards() {
    dlog('renderModelCards called, container:', document.getElementById('models-list'));
    const container = document.getElementById('models-list');
    if (!container) {
        dlog('No models-list container!');
        return;
    }

    const modules = [
        { id: 'universal', name: 'Universal', config: currentModelConfigs.universal || {} },
        { id: 'reasoning', name: 'Reasoning', config: currentModelConfigs.reasoning || {} },
        { id: 'multimodal', name: 'Multimodal', config: currentModelConfigs.multimodal || {} },
        { id: 'embedding', name: 'Embedding', config: currentModelConfigs.embedding || {} },
        { id: 'reranker', name: 'Reranker', config: currentModelConfigs.reranker || {} }
    ];

    let html = '';
    modules.forEach(mod => {
        const selectedModel = mod.config.model_name || '';
        const maxCtx = mod.config.max_context_length || '32768';

        html += `
        <div class="model-card" data-module="${mod.id}">
            <h3><span class="module-name">${t(mod.name)}</span></h3>
            <input type="hidden" class="service-url" data-module="${mod.id}" value="http://flai-llamacpp:8033">
            <div class="model-selector">
                <select class="model-dropdown" data-module="${mod.id}">
                    <option value="">${t('-- Select model --')}</option>
                </select>
            </div>
            <div class="model-details" id="details-${mod.id}"></div>`;

        if (mod.id === 'reranker') {
            // Its own switches: the reranker is a service, not a chat model.
            const settings = window.RAG_RERANK_SETTINGS || {};
            html += `
            <div class="chunks-config">
                <div class="param">
                    <label>${t('Cross-encoder reranking')}</label>
                    <input type="checkbox" class="rerank-enabled"${settings.enabled ? ' checked' : ''}>
                </div>
                <div class="param">
                    <label>${t('Candidates to rerank')}</label>
                    <input type="number" class="rerank-candidates" min="1" max="50" value="${settings.candidates || 10}">
                </div>
                <div class="param">
                    <label>${t('Reranker request timeout (seconds)')}</label>
                    <input type="number" class="rerank-timeout" min="1" max="120" value="${settings.timeout || 10}">
                </div>
            </div>`;
        }

        if (mod.id !== 'embedding' && mod.id !== 'reranker') {
            html += `
            <div class="parameters">
                <div class="param">
                    <label>${t('Context Length')}</label>
                    <input type="number" class="context-length" data-module="${mod.id}" value="${mod.config.context_length || ''}" min="1" step="1">
                    <small class="param-hint ctx-hint-${mod.id}">&lt; </small>
                </div>
                <div class="param">
                    <label>${t('Temperature')}</label>
                    <input type="number" class="temperature" data-module="${mod.id}" value="${mod.config.temperature || ''}" min="0" max="2" step="0.01">
                    <small class="param-hint">0.1 ... 1.0</small>
                </div>
                <div class="param">
                    <label>${t('Top P')}</label>
                    <input type="number" class="top-p" data-module="${mod.id}" value="${mod.config.top_p || ''}" min="0" max="1" step="0.01">
                    <small class="param-hint">0.1 ... 1.0</small>
                </div>
                <div class="param">
                    <label>${t('Timeout (s)')}</label>
                    <input type="number" class="timeout" data-module="${mod.id}" value="${mod.config.timeout || ''}" min="0" max="1200" step="1">
                </div>
                <div class="param">
                    <label>${t('Repeat Penalty')}</label>
                    <input type="number" class="repeat-penalty" data-module="${mod.id}" value="${mod.config.repeat_penalty ?? (mod.id === 'reasoning' ? 1.15 : 1.1)}" min="1.0" max="2.0" step="0.05">
                    <small class="param-hint">1.0 ... 2.0</small>
                </div>
            </div>`;
        }

        html += `
            <button class="save-button" data-module="${mod.id}">${t('Save')}</button>
        </div>
        `;
    });
    container.innerHTML = html;
    dlog('Rendered', modules.length, 'model cards');

    // Setup event listeners
    document.querySelectorAll('.model-dropdown').forEach(select => {
        select.addEventListener('change', onModelSelect);
    });
    document.querySelectorAll('.context-length').forEach(input => {
        input.addEventListener('change', onContextLengthChange);
    });
    document.querySelectorAll('.save-button').forEach(btn => {
        btn.addEventListener('click', onSaveConfig);
    });

    // Load models for each module. The universal card is filled from the
    // multimodal-capable list, which the generic catalogue cannot express: the
    // deciding property is a projector file next to the model, not its name.
    modules.forEach(mod => {
        if (mod.id === 'universal') {
            loadUniversalCard();
        } else {
            refreshModelsForModule(mod.id, true);
        }
    });
}

async function onContextLengthChange(event) {
    const input = event.target;
    const module = input.dataset.module;
    const ctxLength = input.value;

    const serviceUrl = typeof LLAMA_SWAP_URL !== 'undefined' ? LLAMA_SWAP_URL : 'http://flai-llamaswap:8080';
    const modelSelect = document.querySelector(`.model-dropdown[data-module="${module}"]`);
    const modelName = modelSelect.value;

    if (!modelName) return;

    const modelInfo = modelDetails[`${serviceUrl}:${modelName}`];
    if (modelInfo) {
        await updateMemoryEstimation(module, modelInfo, ctxLength);
    }
}

function modelAllowedForModule(type, module) {
    // A missing/unknown type means legacy fallback servers: only the typed
    // modules are restrictive then.
    if (module === 'embedding') return type === 'embedding';
    if (module === 'reranker') return type === 'reranker';
    if (module === 'multimodal') return type === 'multimodal';
    // A reranker cannot chat, and a chat model cannot rerank.
    return type !== 'embedding' && type !== 'reranker';
}

async function refreshModelsForModule(module, silent = false) {
    const urlInput = document.querySelector(`.service-url[data-module="${module}"]`);
    let serviceUrl = urlInput.value.trim();
    let backend = 'llamacpp';

    // Use llama-swap URL if configured
    if (typeof LLAMA_SWAP_URL !== 'undefined' && LLAMA_SWAP_URL) {
        serviceUrl = LLAMA_SWAP_URL;
        backend = 'llama-swap';
    } else if (!serviceUrl || serviceUrl === 'http://flai-llamacpp:8033') {
        serviceUrl = 'http://flai-llamaswap:8080';
        backend = 'llama-swap';
    }

    const select = document.querySelector(`.model-dropdown[data-module="${module}"]`);
    const currentConfig = currentModelConfigs[module] || {};
    const currentModelName = currentConfig.model_name || '';

    select.innerHTML = `<option value="">${t('-- Select model --')}</option>`;
    select.disabled = true;
    clearModelError(module);

    try {
        let models = [];

        // For llama-swap mode, first try to get actual GGUF files from models directory
        if (backend === 'llama-swap') {
            dlog('Trying to load GGUF files from models directory');
            try {
                const ggufRes = await fetch('/admin/api/llamacpp/models?list_type=gguf_files');
                dlog('GGUF response status:', ggufRes.status);
                if (ggufRes.ok) {
                    models = await ggufRes.json();
                    dlog('Loaded GGUF files:', models);
                } else {
                    dwarn('GGUF files endpoint failed with status:', ggufRes.status);
                }
            } catch (e) {
                dwarn('Could not load GGUF files:', e);
            }
        }

        // If no GGUF files or not llama-swap, get from llama-server API
        if (models.length === 0) {
            dlog('Loading models from llama-server API, backend:', backend);
            const response = await fetch(`/admin/api/llamacpp/models?url=${encodeURIComponent(serviceUrl)}&backend=${backend}`);
            if (!response.ok) {
                if (!silent) {
                    let errorMsg = `HTTP ${response.status}`;
                    try {
                        const errorData = await response.json();
                        if (errorData.error) errorMsg = errorData.error;
                    } catch (e) {}
                    showModelError(module, t('error') + ': ' + errorMsg);
                }
                return;
            }
            models = await response.json();
        }

        modelListCache[serviceUrl] = models;
        models = models.map(m => typeof m === 'string' ? { id: m, type: '' } : m);
        models.forEach(model => {
            if (!modelAllowedForModule(model.type, module)) return;
            const option = document.createElement('option');
            option.value = model.id;
            option.textContent = model.id;
            select.appendChild(option);
        });
    } catch (err) {
        if (!silent) {
            showModelError(module, t('error') + ': ' + err.message);
        }
    } finally {
        select.disabled = false;

        // Try to match current model
        if (currentModelName && select.options.length > 0) {
            // Simple approach: check if any option contains the current model name
            // Start from index 1 to skip the placeholder option
            let found = false;
            for (let i = 1; i < select.options.length; i++) {
                const optVal = select.options[i].value;
                const currentNorm = currentModelName.replace(/\.gguf$/, '').toLowerCase();
                const optNorm = optVal.replace(/\.gguf$/, '').toLowerCase();

                // Check various matches
                if (optVal === currentModelName || currentModelName === optVal ||
                    optNorm === currentNorm ||
                    optVal.includes(currentModelName) || currentModelName.includes(optVal) ||
                    optNorm.includes(currentNorm) || currentNorm.includes(optNorm)) {
                    select.selectedIndex = i;
                    select.value = optVal;
                    found = true;
                    dlog('Selected model at index', i, 'value:', optVal, 'for:', currentModelName);
                    break;
                }
            }

            // Last resort: check with path normalization
            if (!found) {
                const currentBase = currentModelName.split('/').pop().replace(/\.gguf$/, '');
                for (let i = 0; i < select.options.length; i++) {
                    const optBase = select.options[i].value.split('/').pop().replace(/\.gguf$/, '');
                    if (optBase === currentBase) {
                        select.selectedIndex = i;
                        found = true;
                        break;
                    }
                }
            }

            dlog('Model matching:', currentModelName, '-> found:', found);

            // Trigger model info load
            if (found && select.selectedIndex >= 0) {
                setTimeout(() => {
                    onModelSelect({ target: select });
                }, 100);
            }
        }
    }
}

function showModelError(module, message) {
    const card = document.querySelector(`.model-card[data-module="${module}"]`);
    let errorDiv = card.querySelector('.model-error');
    if (!errorDiv) {
        errorDiv = document.createElement('div');
        errorDiv.className = 'model-error';
        card.appendChild(errorDiv);
    }
    errorDiv.textContent = message;
}

function clearModelError(module) {
    const card = document.querySelector(`.model-card[data-module="${module}"]`);
    const errorDiv = card.querySelector('.model-error');
    if (errorDiv) errorDiv.remove();
}

async function onModelSelect(event) {
    const select = event.target;
    const module = select.dataset.module;
    const modelName = select.value;
    dlog('onModelSelect:', module, modelName);
    const detailsGrid = document.getElementById(`details-${module}`);
    if (!modelName) {
        detailsGrid.innerHTML = '';
        return;
    }

    detailsGrid.innerHTML = `<p>${t('Loading...')}</p>`;
    clearModelError(module);
    select.closest('.model-card')?.querySelectorAll('.memory-hint').forEach(el => el.remove());

    const urlInput = document.querySelector(`.service-url[data-module="${module}"]`);
    let serviceUrl = typeof LLAMA_SWAP_URL !== 'undefined' ? LLAMA_SWAP_URL : 'http://flai-llamaswap:8080';
    if (!serviceUrl) {
        detailsGrid.innerHTML = `<p>${t('No llama-server URL provided')}</p>`;
        return;
    }

    const cacheKey = modelName;
    let info = modelDetails[cacheKey];
    let detailsHtml = '';
    if (!info) {
        try {
            const ctrl = new AbortController();
            const tid = setTimeout(() => ctrl.abort(), 30000);
            const res = await fetch(`/admin/api/llamacpp/model/${encodeURIComponent(modelName)}`, {signal: ctrl.signal});
            clearTimeout(tid);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const text = await res.text();
            info = JSON.parse(text);
            modelDetails[cacheKey] = info;
        } catch (err) {
            const errMsg = err.name === 'AbortError' ? t('timeout_fetching_model_info') : (err.message || String(err));
            detailsGrid.innerHTML = `<p>${t('error')}: ${errMsg}</p>`;
            return;
        }
    }

    const ggufArch = info.gguf_architecture || info.architecture || 'N/A';
    let archLabel = ggufArch;
    if (info.expert_count > 0) {
        archLabel += ' (MoE';
        const activeMatch = (info.model_path || '').match(/A(\d+\.?\d*)B/);
        const totalParams = info.parameter_count;
        const totalFromName = (info.parameters || '').match(/(\d+\.?\d*)\s*B/);
        const totalStr = totalParams
            ? (totalParams >= 1e11 ? `${(totalParams / 1e9).toFixed(0)}B` : `${(totalParams / 1e9).toFixed(1)}B`)
            : (totalFromName ? totalFromName[1] + 'B' : null);
        if (activeMatch && totalStr) {
            archLabel += ` ${activeMatch[0]}/${totalStr}`;
        } else if (activeMatch) {
            archLabel += ` ${activeMatch[0]}`;
        }
        archLabel += ')';
    }
    detailsHtml = `<p><strong>${t('Architecture:')}</strong> ${archLabel}</p>
        <p><strong>${t('Parameters:')}</strong> ${info.parameters || 'N/A'}</p>
        <p><strong>${t('Quantization:')}</strong> ${info.quantization || 'N/A'}</p>`;

    if (info.supports_mtp) {
        detailsHtml += `<p><strong>${t('MTP support:')}</strong> ${t('yes')}</p>`;
    } else {
        detailsHtml += `<p><strong>${t('MTP support:')}</strong> ${t('no')}</p>`;
    }

    if (info.context_length && info.context_length !== 'N/A') {
        detailsHtml += `<p><strong>${t('Max context length:')}</strong> ${info.context_length}</p>`;
    }

    if (module === 'embedding' && info.embedding_length && info.embedding_length !== 'N/A') {
        detailsHtml += `<p><strong>${t('Embedding length:')}</strong> ${info.embedding_length}</p>`;
    }

    if (info.file_size_mb) {
        const sizeMB = Math.round(info.file_size_mb);
        detailsHtml += `<p><strong>${t('File size:')}</strong> ${sizeMB} ${t('MB')}</p>`;
    }

    if (info.model_type) {
        // The universal card is one model serving both roles; the file
        // classifier still calls it multimodal, which reads as "only vision".
        const shownType = module === 'universal' ? 'universal' : info.model_type;
        detailsHtml += `<p><strong>${t('Type:')}</strong> ${shownType}</p>`;
    }

    detailsGrid.innerHTML = detailsHtml;

    const ctxInput = document.querySelector(`.context-length[data-module="${module}"]`);
    const contextLength = ctxInput ? ctxInput.value : '';
    if (module !== 'reranker') {
        // The reranker is CPU-only: it has no VRAM tier and no fit verdict.
        await updateMemoryEstimation(module, info, contextLength);
    }

    if (ctxInput && info.context_length && info.context_length !== 'N/A') {
        ctxInput.max = info.context_length;
        ctxInput.placeholder = `max: ${info.context_length}`;
        const hintSpan = document.querySelector(`.ctx-hint-${module}`);
        if (hintSpan) {
            hintSpan.textContent = '< ' + String(parseInt(info.context_length) + 1);
        }
    }
}

const _pendingEstimate = {};

async function updateMemoryEstimation(module, modelInfo, ctxLength) {
    if (module === 'embedding') return;

    const card = document.querySelector(`.model-card[data-module="${module}"]`);
    const modelName = card.querySelector('.model-dropdown')?.value;
    if (!modelName) return;

    if (_pendingEstimate[module]) return;
    _pendingEstimate[module] = true;

    const requestedCtx = parseInt(ctxLength) || 8192;

    // Show blinking placeholder while the estimate is loading
    const saveBtn = card.querySelector('.save-button');
    card.querySelectorAll('.memory-hint, .tier-indicator').forEach(el => el.remove());
    const placeholder = document.createElement('div');
    placeholder.className = 'memory-hint calculating';
    placeholder.style.cssText = 'margin-top: 8px; padding: 8px; border-radius: 4px; font-size: 0.85em; color: #888;';
    placeholder.textContent = t('calculating_vram');
    card.insertBefore(placeholder, saveBtn);

    // Force browser to repaint placeholder before the async fetch blocks main thread
    await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));

    try {
        const params = new URLSearchParams({
            model: modelName,
            module: module,
            ctx_size: String(requestedCtx),
        });
        const resp = await fetch(`/admin/api/model-estimate?${params}`, { credentials: 'same-origin' });
        if (!resp.ok) {
            dlog('Model estimate API error', resp.status);
            return;
        }
        const data = await resp.json();
        dlog('Model estimate:', data);

        const hintDiv = document.createElement('div');
        hintDiv.className = 'memory-hint';
        hintDiv.style.cssText = 'margin-top: 8px; padding: 8px; border-radius: 4px; font-size: 0.85em;';

        const hasGPU = data.has_gpu;
        const totalVRAM = data.total_vram_mb || 0;
        const status = data.status;
        const tier = data.tier || 'unknown';
        const canSave = data.can_save !== false;
        const nglRecommended = data.ngl_recommended;
        const tierMessage = data.tier_message;

        if (status === 'actual') {
            const pct = data.vram_percent || 0;
            let color = '#29A847';
            if (pct > 90) color = '#E01F1F';
            else if (pct > 70) color = '#fd7e14';
            else if (pct > 50) color = '#FFD700';
            hintDiv.style.color = color;
            hintDiv.style.fontWeight = 'bold';
            hintDiv.textContent = t('vram_optimal_dynamic').replace('%1%', pct);
        } else if (status === 'measured' && data.measured_vram_mb) {
            if (hasGPU && totalVRAM > 0) {
                const pct = Math.round(data.measured_vram_mb / totalVRAM * 100);
                let color = '#29A847';
                if (pct > 90) color = '#E01F1F';
                else if (pct > 70) color = '#fd7e14';
                else if (pct > 50) color = '#FFD700';
                hintDiv.style.color = color;
                hintDiv.style.fontWeight = 'bold';
                var msg = t('vram_measured')
                    .replace('%1%', data.measured_vram_mb)
                    .replace('%2%', totalVRAM)
                    .replace('%3%', pct)
                    .replace('%4%', data.measurement_count || 1)
                    .replace('%5%', data.measured_ctx || data.context_length || '?');
                if (data.details) {
                    msg += t('vram_detail')
                        .replace('%1%', data.details.model_vram_mb)
                        .replace('%2%', data.details.kv_cache_mb)
                        .replace('%3%', data.details.compute_mb);
                }
                hintDiv.textContent = msg;
            } else {
                hintDiv.style.color = '#fd7e14';
                hintDiv.textContent = t('vram_nodata');
            }
        } else if (status === 'estimate' || (status === 'measured' && !data.measured_vram_mb)) {
            if (hasGPU && totalVRAM > 0) {
                const vramPct = data.vram_percent || 0;
                const tier = data.tier || 'unknown';
                let color = '#29A847';  // green = good (all layers on GPU)
                if (tier === 'cpu_offload') {
                    color = '#b8860b';  // dark goldenrod — partial CPU offload
                } else if (tier === 'impossible' || tier === 'unknown') {
                    color = '#E01F1F';  // red
                } else if (vramPct > 100) {
                    color = '#E01F1F';  // red — exceeds VRAM even for good tier
                }
                hintDiv.style.color = color;
                hintDiv.style.fontWeight = 'bold';
                var msg = t('vram_estimated')
                    .replace('%1%', data.vram_mb)
                    .replace('%2%', totalVRAM)
                    .replace('%3%', vramPct);
                if (tier === 'cpu_offload' && data.ngl != null && data.block_count) {
                    msg += ' — ' + t('ngl_offload_hint')
                        .replace('%1%', data.ngl)
                        .replace('%2%', data.block_count);
                }
                if (data.details) {
                    msg += t('vram_detail')
                        .replace('%1%', data.details.model_vram_mb)
                        .replace('%2%', data.details.kv_cache_mb)
                        .replace('%3%', data.details.compute_mb);
                }
                hintDiv.textContent = msg;
            } else if (hasGPU && totalVRAM === 0) {
                hintDiv.style.color = '#1CC8E3';
                hintDiv.style.fontWeight = 'bold';
                const msg = t('ngl_info').replace('%1%', data.ngl || '?').replace('%2%', data.block_count || '?');
                hintDiv.textContent = msg;
            } else {
                const ramPct = data.ram_percent || 0;
                if (ramPct < 50) {
                    hintDiv.style.color = '#fd7e14';
                    hintDiv.style.fontWeight = 'bold';
                    hintDiv.textContent = t('no_gpu_low').replace('%1%', ramPct);
                } else {
                    hintDiv.style.color = '#E01F1F';
                    hintDiv.style.fontWeight = 'bold';
                    hintDiv.textContent = t('no_gpu_full').replace('%1%', ramPct);
                }
            }
        } else {
            hintDiv.style.color = '#fd7e14';
            hintDiv.style.fontWeight = 'bold';
            if (hasGPU) {
                hintDiv.textContent = t('vram_nodata_gpu').replace('%1%', totalVRAM);
            } else {
                hintDiv.textContent = t('vram_nodata');
            }
        }

        // Render 3-tier indicator + lock save button on impossible/unknown
        if (tierMessage) {
            const tierDiv = document.createElement('div');
            tierDiv.className = `tier-indicator tier-${tier}`;
            tierDiv.style.cssText = 'margin-top: 6px; padding: 8px; border-radius: 4px; font-size: 0.85em; font-weight: bold;';
            if (tier === 'good') {
                tierDiv.style.color = '#29A847';
                tierDiv.style.background = 'rgba(41, 168, 71, 0.1)';
            } else if (tier === 'cpu_offload') {
                tierDiv.style.color = '#b8860b';
                tierDiv.style.background = 'rgba(255, 215, 0, 0.15)';
            } else if (tier === 'impossible') {
                tierDiv.style.color = '#E01F1F';
                tierDiv.style.background = 'rgba(224, 31, 31, 0.12)';
            } else {
                tierDiv.style.color = '#fd7e14';
                tierDiv.style.background = 'rgba(253, 126, 20, 0.12)';
            }
            tierDiv.textContent = tierMessage;
            hintDiv.insertAdjacentElement('afterend', tierDiv);
        }

        // Toggle Save button: disable on impossible / unknown (no metadata)
        if (saveBtn) {
            if (canSave) {
                saveBtn.disabled = false;
                saveBtn.removeAttribute('title');
            } else {
                saveBtn.disabled = true;
                saveBtn.setAttribute('title', tierMessage || t('model_cannot_be_saved'));
            }
        }

        // For yellow tier, suggest ngl_recommended if it's lower than current
        if (tier === 'cpu_offload' && nglRecommended != null) {
            const nglInput = card.querySelector('.n-gpu-layers');
            if (nglInput) {
                nglInput.placeholder = '~' + nglRecommended;
            }
        }

        card.querySelectorAll('.memory-hint, .tier-indicator').forEach(el => el.remove());
        card.insertBefore(hintDiv, saveBtn);

    } catch (err) {
        console.error('Error updating memory estimation:', err);
    } finally {
        _pendingEstimate[module] = false;
    }
}

function validateModelConfig(module, card) {
    const modelName = card.querySelector('.model-dropdown').value;
    if (!modelName) {
        alert(t('Please select a model first.'));
        return false;
    }

    if (module === 'embedding' || module === 'reranker') return true;

    // Multimodal module requires a vision model — block plain chat models.
    if (module === 'multimodal') {
        const serviceUrl = typeof LLAMA_SWAP_URL !== 'undefined' ? LLAMA_SWAP_URL : 'http://flai-llamaswap:8080';
        const info = modelDetails[`${serviceUrl}:${modelName}`] || modelDetails[modelName];
        if (info && info.model_type === 'text') {
            alert(t('multimodal_model_must_be_vision'));
            return false;
        }
    }

    // Block save if the tier indicator marked the model as impossible/unknown
    const saveBtn = card.querySelector('.save-button');
    if (saveBtn && saveBtn.disabled) {
        alert(saveBtn.getAttribute('title') || t('model_cannot_be_saved'));
        return false;
    }

    const contextLength = card.querySelector('.context-length')?.value;
    const temperature = card.querySelector('.temperature')?.value;
    const topP = card.querySelector('.top-p')?.value;
    const timeout = card.querySelector('.timeout')?.value;

    const serviceUrl = typeof LLAMA_SWAP_URL !== 'undefined' ? LLAMA_SWAP_URL : 'http://flai-llamaswap:8080';
    const info = modelDetails[`${serviceUrl}:${modelName}`];
    const maxContext = info && info.context_length && info.context_length !== 'N/A' ? parseInt(info.context_length) : null;

    if (contextLength !== undefined && contextLength !== '') {
        const val = parseInt(contextLength);
        if (isNaN(val) || val < 512) {
            alert(t('Context length must be at least 512.'));
            return false;
        }
        if (maxContext && val > maxContext) {
            alert(t('Context length cannot exceed {max} (max for this model).').replace('{max}', maxContext));
            return false;
        }
    }

    if (temperature !== undefined && temperature !== '') {
        const val = parseFloat(temperature);
        if (isNaN(val) || val < 0.0 || val > 2.0) {
            alert(t('Temperature must be between 0.0 and 2.0.'));
            return false;
        }
    }

    if (topP !== undefined && topP !== '') {
        const val = parseFloat(topP);
        if (isNaN(val) || val < 0.0 || val > 1.0) {
            alert(t('Top P must be between 0.0 and 1.0.'));
            return false;
        }
    }

    if (timeout !== undefined && timeout !== '') {
        const val = parseInt(timeout);
        if (isNaN(val) || val < 0 || val > 1200) {
            alert(t('Timeout must be between 0 and 1200 seconds.'));
            return false;
        }
    }

    const repeatPenalty = card.querySelector('.repeat-penalty')?.value;
    if (repeatPenalty !== undefined && repeatPenalty !== '') {
        const val = parseFloat(repeatPenalty);
        if (isNaN(val) || val < 1.0 || val > 2.0) {
            alert(t('Repeat penalty must be between 1.0 and 2.0.'));
            return false;
        }
    }

    return true;
}

function onSaveConfig(event) {
    const btn = event.target;
    const module = btn.dataset.module;
    const card = document.querySelector(`.model-card[data-module="${module}"]`);

    if (module === 'universal') {
        saveUniversalCard(card);
        return;
    }

    if (!validateModelConfig(module, card)) return;

    const modelName = card.querySelector('.model-dropdown').value;
    const serviceUrl = card.querySelector('.service-url').value.trim();
    const contextLength = card.querySelector('.context-length')?.value;
    const temperature = card.querySelector('.temperature')?.value;
    const topP = card.querySelector('.top-p')?.value;
    const timeout = card.querySelector('.timeout')?.value;

    const repeatPenalty = card.querySelector('.repeat-penalty')?.value;

    const data = {
        model_name: modelName,
        service_url: serviceUrl,
        context_length: contextLength ? parseInt(contextLength) : null,
        temperature: temperature ? parseFloat(temperature) : null,
        top_p: topP ? parseFloat(topP) : null,
        timeout: timeout ? parseInt(timeout) : null,
        repeat_penalty: repeatPenalty ? parseFloat(repeatPenalty) : (module === 'reasoning' ? 1.15 : 1.1),
    };

    if (module === 'reranker') {
        // The cross-encoder window is fixed; the sampling knobs are meaningless
        // for a reranker and must not overwrite anything.
        data.context_length = 2048;
        delete data.temperature;
        delete data.top_p;
        delete data.repeat_penalty;
    }

    fetchWithCSRF(`/admin/api/model_configs/${module}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(data)
    })
    .then(res => res.json())
    .then(result => {
        if (result.status === 'ok') {
            btn.textContent = '✓ ' + t('Saved');
            setTimeout(() => { btn.textContent = t('Save'); }, 2000);

            if (!currentModelConfigs[module]) currentModelConfigs[module] = {};
            Object.assign(currentModelConfigs[module], data);

            if (module === 'reasoning' && result.max_top_k) {
                updateChunksLimits(result.max_top_k);
            }

            if (module === 'embedding') {
                window.CURRENT_EMBEDDING_MODEL = result.model_name;
                if (result.reindex_triggered) {
                    alert(t('reindex_started'));
                }
            }

            if (module === 'reranker') {
                // The switches live in the same card: one button saves both the
                // model row and the three reranker settings.
                const settings = {
                    RAG_RERANK_ENABLED: card.querySelector('.rerank-enabled').checked,
                    RAG_RERANK_CANDIDATES: parseInt(card.querySelector('.rerank-candidates').value) || 10,
                    RAG_RERANK_TIMEOUT: parseInt(card.querySelector('.rerank-timeout').value) || 10,
                };
                fetchWithCSRF('/admin/api/settings', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ values: settings })
                })
                .then(res => res.json())
                .then(saveResult => {
                    if (saveResult.status !== 'ok') {
                        alert(t('error') + ': ' + (saveResult.error || t('unknown_error')));
                        return;
                    }
                    window.RAG_RERANK_SETTINGS = {
                        enabled: settings.RAG_RERANK_ENABLED,
                        candidates: settings.RAG_RERANK_CANDIDATES,
                        timeout: settings.RAG_RERANK_TIMEOUT,
                    };
                })
                .catch(err => alert(t('error') + ': ' + err.message));
            }
        } else {
            alert(t('error') + ': ' + (result.error || t('unknown_error')));
        }
    })
    .catch(err => {
        console.error('Error saving config:', err);
        alert(t('error') + ': ' + err.message);
    });
}

function updateChunksLimits(maxTopK) {
    const ragTopKInput = document.getElementById('rag-top-k');
    const ragTopKInputContainer = ragTopKInput ? ragTopKInput.parentElement : null;
    if (ragTopKInput) {
        ragTopKInput.max = maxTopK;
    }
    if (ragTopKInputContainer) {
        const hintSmall = ragTopKInputContainer.querySelector('small');
        if (hintSmall) {
            hintSmall.textContent = '< ' + maxTopK;
        }
    }
}

function initChunksSection() {
    const saveChunksBtn = document.getElementById('save-chunks-btn');
    if (!saveChunksBtn) return;

    saveChunksBtn.addEventListener('click', async function() {
        const chunkSize = parseInt(document.getElementById('chunk-size').value) || 500;
        const chunkOverlap = parseInt(document.getElementById('chunk-overlap').value) || 50;
        const chunkStrategy = document.getElementById('chunk-strategy').value || 'fixed';
        const ragTopK = parseInt(document.getElementById('rag-top-k').value) || 20;
        const thresholdDefault = parseFloat(document.getElementById('rag-threshold-default').value) || 0.3;
        const thresholdReasoning = parseFloat(document.getElementById('rag-threshold-reasoning').value) || 0.3;

        const statusEl = document.getElementById('chunks-status');
        statusEl.textContent = '⏳';

        try {
            const response = await fetchWithCSRF('/admin/api/admin/chunks', {
                method: 'PUT',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    chunk_size: chunkSize,
                    chunk_overlap: chunkOverlap,
                    chunk_strategy: chunkStrategy,
                    rag_top_k: ragTopK,
                    rag_threshold_default: thresholdDefault,
                    rag_threshold_reasoning: thresholdReasoning
                })
            });
            const result = await safeJson(response);
            if (result.ok) {
                if (result.reindex_triggered) {
                    alert(t('chunks_saved'));
                } else {
                    alert(t('chunks_unchanged'));
                }
                if (result.rag_top_k) {
                    document.getElementById('rag-top-k').value = result.rag_top_k;
                }
                statusEl.textContent = '✅';
            } else {
                alert(t('error') + ': ' + (result.error || t('unknown_error')));
                statusEl.textContent = '❌';
            }
        } catch (err) {
            console.error('Save chunks error:', err);
            statusEl.textContent = '❌';
            alert(t('error'));
        }
    });

    const strategySelect = document.getElementById('chunk-strategy');
    if (strategySelect && typeof currentChunkStrategy !== 'undefined') {
        strategySelect.value = currentChunkStrategy;
    }
}

const TYPE_EMOJI = { reasoning: '🧠', multimodal: '🖼️', embedding: '📐', reranker: '🎯' };

function fmtNum(n) {
    return (Number(n) || 0).toLocaleString();
}

function renderInstalledFiles(files) {
    const host = document.getElementById('models-files-list');
    if (!host) return;
    host.innerHTML = '';
    if (!files || !files.length) {
        const empty = document.createElement('div');
        empty.className = 'hub-note';
        empty.textContent = t('hub_no_results');
        host.appendChild(empty);
        return;
    }
    files.forEach((f) => {
        const row = document.createElement('div');
        row.className = 'installed-file';
        const emoji = document.createElement('span');
        emoji.className = 'installed-file-emoji';
        emoji.textContent = TYPE_EMOJI[f.type] || TYPE_EMOJI.reasoning;
        row.appendChild(emoji);
        const name = document.createElement('span');
        name.className = 'installed-file-name';
        name.textContent = f.name;
        row.appendChild(name);
        const details = document.createElement('span');
        details.className = 'installed-file-details';
        const badge = document.createElement('span');
        badge.className = 'installed-file-badge';
        if (f.from_hub) {
            // Short badge: the full sentence does not fit a phone row. It keeps
            // its own column (also when empty) so the sizes line up.
            badge.textContent = t('Model Hub');
            badge.title = t('hub_installed_via_hub');
        }
        details.appendChild(badge);
        const meta = document.createElement('span');
        meta.className = 'installed-file-meta';
        meta.textContent = fmtNum(Math.ceil(Number(f.size_mb) || 0)) + ' ' + t('MB')
            + (f.path ? ' · ' + f.path : '');
        meta.title = meta.textContent;
        details.appendChild(meta);
        row.appendChild(details);
        const del = document.createElement('button');
        del.className = 'hub-del add-user-button';
        del.dataset.filename = f.name;
        del.textContent = '🗑 ' + t('hub_uninstall');
        del.addEventListener('click', () => deleteInstalledFile(f.name, del));
        row.appendChild(del);
        host.appendChild(row);
    });
}

async function loadInstalledFiles() {
    const host = document.getElementById('models-files-list');
    if (!host) return;
    try {
        const resp = await fetch('/admin/api/hub/installed', { credentials: 'same-origin' });
        const data = await safeJson(resp);
        if (data && data.status === 'ok') renderInstalledFiles(data.files || []);
    } catch (err) {
        console.error('Load installed model files error:', err);
    }
}

function refreshModelsAfterHubDownload() {
    modelDetails = {};
    modelListCache = {};
    loadModelConfigs();
    loadInstalledFiles();
}

async function deleteInstalledFile(filename, btn) {
    if (!confirm(t('hub_delete_confirm').replace('{filename}', filename))) return;
    btn.disabled = true;
    try {
        const resp = await fetchWithCSRF('/admin/api/hub/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ filename: filename })
        });
        const data = await safeJson(resp);
        if (data && data.status === 'ok') {
            loadInstalledFiles();
        } else {
            btn.disabled = false;
            alert((data && data.error) || t('error'));
        }
    } catch (err) {
        btn.disabled = false;
        alert(t('error') + ': ' + err.message);
    }
}

const UNIVERSAL_LAST_KEY = 'flai_universal_last_model';

function universalCard() {
    return document.querySelector('.model-card[data-module="universal"]');
}

function updateModeRadios(mode) {
    document.querySelectorAll('input[name="operating-mode"]').forEach(radio => {
        radio.checked = radio.value === mode;
    });
}

async function initOperatingMode() {
    // The mode must be shown even when the model cards cannot load: the radio
    // group is the control, and an empty group reads as "no mode at all".
    try {
        const resp = await fetch('/admin/api/models/universal', { credentials: 'same-origin' });
        const data = await safeJson(resp);
        updateModeRadios(data.model ? 'one' : 'pair');
    } catch (err) {
        updateModeRadios('pair');
    }
}

async function loadUniversalCard() {
    const card = universalCard();
    if (!card) return;
    const select = card.querySelector('.model-dropdown');
    let data = { model: '', options: [], params: {} };
    try {
        const resp = await fetch('/admin/api/models/universal', { credentials: 'same-origin' });
        data = await safeJson(resp);
    } catch (err) {
        console.error('Universal model list error:', err);
    }

    const stored = data.model || localStorage.getItem(UNIVERSAL_LAST_KEY) || '';
    select.innerHTML = `<option value="">${t('-- Select model --')}</option>`;
    (data.options || []).forEach(item => {
        const option = document.createElement('option');
        option.value = item.name;
        option.textContent = item.name + ' — ' + item.size_gb + ' GB' +
            (item.architecture ? ' · ' + item.architecture : '');
        select.appendChild(option);
    });
    if (!(data.options || []).length) {
        const empty = document.createElement('option');
        empty.value = '';
        empty.disabled = true;
        empty.textContent = t('universal_none');
        select.appendChild(empty);
    }
    if (stored) select.value = stored;

    const params = data.params || {};
    const set = (selector, value) => {
        const input = card.querySelector(selector);
        if (input && value !== undefined && value !== null) input.value = value;
    };
    set('.context-length', params.context_length);
    set('.temperature', params.temperature);
    set('.top-p', params.top_p);
    set('.timeout', params.timeout);
    set('.repeat-penalty', params.repeat_penalty);

    updateModeRadios(data.model ? 'one' : 'pair');
    // A value assigned by script fires no change event, so the details panel
    // stayed empty until the user re-picked the same model.
    if (stored) onModelSelect({ target: select });
}

async function applyOperatingMode(mode) {
    const card = universalCard();
    const select = card ? card.querySelector('.model-dropdown') : null;
    const model = mode === 'one'
        ? (select?.value || localStorage.getItem(UNIVERSAL_LAST_KEY) || '')
        : '';
    if (mode === 'one' && !model) {
        alert(t('universal_pick_first'));
        updateModeRadios('pair');
        return;
    }
    try {
        const resp = await fetchWithCSRF('/admin/api/models/universal', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ model: model }),
        });
        const data = await safeJson(resp);
        if (data.status !== 'ok') {
            alert((data && data.error) || t('error'));
            return;
        }
        if (model) localStorage.setItem(UNIVERSAL_LAST_KEY, model);
        updateModeRadios(data.model ? 'one' : 'pair');
        alert(t('universal_saved'));
        loadModelConfigs();
    } catch (err) {
        alert(t('error') + ': ' + err.message);
    }
}

async function saveUniversalCard(card) {
    const select = card.querySelector('.model-dropdown');
    const value = (selector) => {
        const input = card.querySelector(selector);
        return input && input.value !== '' ? input.value : null;
    };
    const payload = {
        model: select.value,
        context_length: value('.context-length') ? parseInt(value('.context-length'), 10) : null,
        temperature: value('.temperature') ? parseFloat(value('.temperature')) : null,
        top_p: value('.top-p') ? parseFloat(value('.top-p')) : null,
        timeout: value('.timeout') ? parseInt(value('.timeout'), 10) : null,
        repeat_penalty: value('.repeat-penalty') ? parseFloat(value('.repeat-penalty')) : 1.15,
    };
    if (payload.model) localStorage.setItem(UNIVERSAL_LAST_KEY, payload.model);
    try {
        const resp = await fetchWithCSRF('/admin/api/models/universal', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload),
        });
        const data = await safeJson(resp);
        if (data.status !== 'ok') {
            alert((data && data.error) || t('error'));
            return;
        }
        updateModeRadios(data.model ? 'one' : 'pair');
        alert(t('universal_saved'));
        // The card and the mode badge must show what the server now holds.
        loadModelConfigs();
    } catch (err) {
        alert(t('error') + ': ' + err.message);
    }
}

document.addEventListener('DOMContentLoaded', function() {
    dlog('DOMContentLoaded, checking models-tab:', document.getElementById('models-tab'));
    initAdminTabs();
    if (document.getElementById('models-tab')) {
        loadModelConfigs();
        initOperatingMode();
        document.querySelectorAll('input[name="operating-mode"]').forEach(radio => {
            radio.addEventListener('change', function() {
                if (this.checked) applyOperatingMode(this.value);
            });
        });
    }

    const refreshBtn = document.getElementById('refresh-gguf-btn');
    if (refreshBtn) {
        refreshBtn.addEventListener('click', async function() {
            this.disabled = true;
            this.classList.add('btn-syncing');
            this.textContent = '🔄 ' + t('Loading...');
            try {
                const resp = await fetchWithCSRF('/admin/api/refresh-gguf-cache', { method: 'POST' });
                const data = await safeJson(resp);
                if (data.status === 'ok') {
                    modelDetails = {};
                    modelListCache = {};
                    loadModelConfigs();
                    loadInstalledFiles();
                } else {
                    alert(t('error') + ': ' + (data.error || t('unknown_error')));
                }
            } catch (err) {
                console.error('Refresh GGUF cache error:', err);
                alert(t('error') + ': ' + err.message);
            } finally {
                this.disabled = false;
                this.classList.remove('btn-syncing');
                this.textContent = '🔄 ' + t('Update model list');
            }
        });
    }

    initChunksSection();
    loadInstalledFiles();
});
