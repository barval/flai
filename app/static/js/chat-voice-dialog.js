// static/js/chat-voice-dialog.js
// Stage-1 turn-based voice dialog: desktop/mobile entry points, PTT/VAD,
// upload to /api/voice/dialog/turn, SSE stages, sentence TTS and barge-in.

(function () {
    const IS_MOBILE_QUERY = '(max-width: 768px)';
    const VAD_THRESHOLD = 0.035;
    const VAD_SPEECH_FRAMES = 3;
    const VAD_SILENCE_MS = 1200;
    // Keep the armed VAD recorder running from before speech starts so the
    // onset is never lost. Rotating it bounds the pre-roll silence included in
    // each phrase without leaving an audio gap (the next recorder starts before
    // the previous one is stopped).
    const VAD_ARM_ROTATE_MS = 1500;

    let voiceDialogActive = false;
    let voiceDialogState = 'idle';
    let voiceDialogTaskId = null;
    let voiceDialogStreamText = '';
    let voiceDialogSentences = [];
    let voiceDialogTurnComplete = false;
    let voiceDialogUploadAbort = null;
    let voiceDialogPendingEvents = [];
    let voiceDialogHandoffPending = false;

    let voiceDialogStream = null;
    let voiceDialogPreparedRecorder = null;
    let voiceDialogPreparedPaused = false;
    let voiceDialogMicPromise = null;
    let voiceDialogMicError = null;
    let voiceDialogRecorder = null;
    let voiceDialogChunks = [];
    let voiceDialogRecording = false;
    let voiceDialogDiscard = false;
    let voiceDialogRecordTimer = null;
    let voiceDialogRecordSeconds = 0;

    let voiceDialogVadActive = false;
    let voiceDialogVadAudioCtx = null;
    let voiceDialogVadAnalyser = null;
    let voiceDialogVadTimer = null;
    let voiceDialogVadPaused = false;
    let voiceDialogVadRecording = false;
    let voiceDialogVadRecorder = null;
    let voiceDialogVadChunks = [];
    let voiceDialogVadArmTimer = null;
    let voiceDialogVadSpeechFrames = 0;
    let voiceDialogVadSilenceSince = 0;
    let voiceDialogVadPhraseStarted = 0;

    let voiceDialogTtsQueue = [];
    let voiceDialogTtsPlaying = false;
    let voiceDialogTtsGeneration = 0;
    let voiceDialogTtsAbort = null;
    let voiceDialogTtsPrefetch = null;
    let voiceDialogAudio = null;
    let voiceDialogAudioUrl = null;

    function voiceEl(id) {
        return document.getElementById(id);
    }

    function isMobileVoiceLayout() {
        return typeof window.matchMedia === 'function' && window.matchMedia(IS_MOBILE_QUERY).matches;
    }

    function voiceDialogMaxSeconds() {
        const configured = Number(window.FLAI_VOICE_DIALOG_MAX_SECONDS);
        return Number.isFinite(configured) && configured > 0 ? configured : 30;
    }

    function voiceAudioConstraints() {
        return {
            audio: {
                echoCancellation: true,
                noiseSuppression: true,
                autoGainControl: true
            }
        };
    }

    function isVoiceDialogActive() {
        return voiceDialogActive;
    }

    function setVoiceDialogState(state, stageText) {
        voiceDialogState = state;
        const status = voiceEl('voice-dialog-status');
        const stage = voiceEl('voice-dialog-stage');
        const talk = voiceEl('voice-dialog-talk-button');
        if (status) {
            status.dataset.state = state;
            status.textContent = t('voice_dialog_' + state) || state;
        }
        if (stage) {
            stage.textContent = stageText || '';
        }
        if (talk) {
            if (state === 'listening') {
                talk.textContent = t('voice_dialog_stop_recording');
                talk.classList.add('recording');
            } else if (state === 'transcribing' || state === 'queued' || state === 'thinking' || state === 'speaking') {
                talk.textContent = t('voice_dialog_interrupt');
                talk.classList.remove('recording');
            } else {
                talk.textContent = t('voice_dialog_talk');
                talk.classList.remove('recording');
            }
        }
    }

    function updateVoiceTimerText() {
        if (!voiceDialogRecording) return;
        const stage = voiceEl('voice-dialog-stage');
        if (stage) {
            stage.textContent = t('voice_dialog_listening') + ' ' + voiceDialogRecordSeconds + t('seconds_suffix');
        }
    }

    function resetVoiceDialogTurn() {
        voiceDialogStreamText = '';
        voiceDialogSentences = [];
        voiceDialogTurnComplete = false;
        voiceDialogTaskId = null;
        voiceDialogPendingEvents = [];
        voiceDialogHandoffPending = false;
    }

    function setVoiceDialogCollapsed(collapsed, persist) {
        const panel = voiceEl('voice-dialog-panel');
        if (!panel) return;
        panel.classList.toggle('collapsed', collapsed);
        const btn = voiceEl('voice-dialog-minimize');
        if (btn) {
            const label = collapsed ? t('voice_dialog_expand') : t('voice_dialog_collapse');
            btn.textContent = collapsed ? '▸' : '▾';
            btn.title = label;
            btn.setAttribute('aria-label', label);
            btn.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
        }
        if (persist) {
            try {
                window.localStorage.setItem('voice_dialog_collapsed', collapsed ? '1' : '0');
            } catch (err) {
                // storage can be unavailable in private mode
            }
        }
    }

    function restoreVoiceDialogCollapsed() {
        let collapsed = false;
        try {
            collapsed = window.localStorage.getItem('voice_dialog_collapsed') === '1';
        } catch (err) {
            collapsed = false;
        }
        setVoiceDialogCollapsed(collapsed, false);
    }

    function setVoiceDialogDetailsOpen(open) {
        const details = voiceEl('voice-dialog-details');
        const btn = voiceEl('voice-dialog-info');
        if (details) details.hidden = !open;
        if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    }

    // -- mobile choice sheet -------------------------------------------------

    function openVoiceChoiceSheet() {
        const sheet = voiceEl('voice-choice-sheet');
        if (!sheet) return;
        sheet.hidden = false;
        const first = voiceEl('voice-choice-message');
        if (first) first.focus();
    }

    function closeVoiceChoiceSheet() {
        const sheet = voiceEl('voice-choice-sheet');
        if (sheet) sheet.hidden = true;
    }

    function handleVoiceRecordButtonClick() {
        if (voiceDialogActive) return;
        if (isMobileVoiceLayout()) {
            openVoiceChoiceSheet();
            return;
        }
        toggleVoiceRecording();
    }

    // -- dialog open/close ---------------------------------------------------

    function openVoiceDialog() {
        if (voiceDialogActive) return;
        if (!window.FLAI_VOICE_DIALOG_ENABLED) return;
        if (typeof isRecording !== 'undefined' && isRecording) {
            alert(t('voice_dialog_mic_busy'));
            return;
        }
        voiceDialogActive = true;
        closeVoiceChoiceSheet();
        if (typeof window.resetTtsState === 'function') {
            window.resetTtsState();
        }
        document.body.classList.add('voice-dialog-active');
        const panel = voiceEl('voice-dialog-panel');
        if (panel) panel.hidden = false;
        restoreVoiceDialogCollapsed();
        setVoiceDialogDetailsOpen(false);
        resetVoiceDialogTurn();
        setVoiceDialogState('idle', t('voice_dialog_preparing'));
        const talk = voiceEl('voice-dialog-talk-button');
        if (talk) talk.focus();
        // Pre-acquire the microphone and pre-roll the recorder while the panel
        // is opening. Starting getUserMedia + MediaRecorder only on the Talk
        // press lost the first 0.3-0.7 s of the phrase (history showed the
        // first words of four spoken turns missing).
        ensureVoiceDialogStream().then(function (stream) {
            if (!voiceDialogActive) return;
            if (!stream) {
                setVoiceDialogState('error', voiceDialogMicError || t('voice_dialog_error'));
                return;
            }
            if (voiceDialogState === 'idle' && !voiceDialogPreparedRecorder) {
                ensurePreparedRecorder();
            }
            if (voiceDialogState === 'idle') setVoiceDialogState('idle');
        });
    }

    function releasePreparedRecorder() {
        const recorder = voiceDialogPreparedRecorder;
        voiceDialogPreparedRecorder = null;
        voiceDialogPreparedPaused = false;
        if (!recorder) return;
        recorder.ondataavailable = null;
        recorder.onstop = null;
        try {
            if (recorder.state !== 'inactive') recorder.stop();
        } catch (err) {
            // ignore cleanup errors
        }
    }

    function stopAllVoiceStreams() {
        voiceDialogDiscard = true;
        if (voiceDialogRecordTimer) {
            clearInterval(voiceDialogRecordTimer);
            voiceDialogRecordTimer = null;
        }
        voiceDialogRecording = false;
        voiceDialogChunks = [];
        releasePreparedRecorder();
        const activeRecorder = voiceDialogRecorder;
        voiceDialogRecorder = null;
        if (activeRecorder) {
            activeRecorder.ondataavailable = null;
            activeRecorder.onstop = null;
            try {
                if (activeRecorder.state !== 'inactive') activeRecorder.stop();
            } catch (err) {
                // ignore cleanup errors
            }
        }
        stopVadListening(true);
        if (voiceDialogStream) {
            voiceDialogStream.getTracks().forEach(track => track.stop());
            voiceDialogStream = null;
        }
        voiceDialogPreparedPaused = false;
        voiceDialogMicError = null;
    }

    function closeVoiceDialog(skipCancel) {
        if (!voiceDialogActive) return;
        stopVoiceTts();
        if (!skipCancel) {
            cancelVoiceUpload();
            cancelVoiceTask();
        }
        voiceDialogActive = false;
        stopAllVoiceStreams();
        resetVoiceDialogTurn();
        const panel = voiceEl('voice-dialog-panel');
        if (panel) panel.hidden = true;
        const vadToggle = voiceEl('voice-dialog-vad-toggle');
        if (vadToggle) vadToggle.checked = false;
        document.body.classList.remove('voice-dialog-active');
        setVoiceDialogState('idle');
        closeVoiceChoiceSheet();
    }

    function cancelVoiceUpload() {
        if (voiceDialogUploadAbort) {
            try { voiceDialogUploadAbort.abort(); } catch (err) { /* ignore */ }
            voiceDialogUploadAbort = null;
        }
    }

    function cancelVoiceTask() {
        const taskId = voiceDialogTaskId;
        voiceDialogTaskId = null;
        if (!taskId) return;
        fetchWithCSRF('/api/voice/dialog/cancel', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ task_id: taskId }),
            keepalive: true
        }).catch(function () { /* best-effort cancel */ });
    }

    // -- microphone prewarm + push-to-talk recording -------------------------

    function ensureVoiceDialogStream() {
        if (voiceDialogStream && voiceDialogStream.getAudioTracks().some(function (track) { return track.readyState === 'live'; })) {
            return Promise.resolve(voiceDialogStream);
        }
        if (voiceDialogMicPromise) return voiceDialogMicPromise;
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            voiceDialogMicError = t('browser_no_audio_support');
            return Promise.resolve(null);
        }
        if (!window.isSecureContext) {
            voiceDialogMicError = t('secure_context_required');
            return Promise.resolve(null);
        }
        voiceDialogMicPromise = navigator.mediaDevices.getUserMedia(voiceAudioConstraints()).then(function (stream) {
            voiceDialogMicPromise = null;
            if (!voiceDialogActive) {
                stream.getTracks().forEach(function (track) { track.stop(); });
                return null;
            }
            voiceDialogStream = stream;
            voiceDialogMicError = null;
            ensurePreparedRecorder();
            return stream;
        }).catch(function (err) {
            voiceDialogMicPromise = null;
            console.error('Voice dialog microphone error:', err);
            voiceDialogMicError = t('microphone_access_denied');
            return null;
        });
        return voiceDialogMicPromise;
    }

    function preparePttRecorder(recorder) {
        recorder.ondataavailable = function (event) {
            if (voiceDialogRecording && event.data && event.data.size > 0) voiceDialogChunks.push(event.data);
        };
        recorder.onstop = function () {
            const chunks = voiceDialogChunks.slice();
            voiceDialogChunks = [];
            const discard = voiceDialogDiscard;
            voiceDialogDiscard = false;
            if (voiceDialogRecorder === recorder) voiceDialogRecorder = null;
            voiceDialogRecording = false;
            if (voiceDialogRecordTimer) {
                clearInterval(voiceDialogRecordTimer);
                voiceDialogRecordTimer = null;
            }
            if (!voiceDialogActive) return;
            ensurePreparedRecorder();
            if (!discard && chunks.length) {
                const type = recorder.mimeType || 'audio/webm';
                uploadVoiceDialogBlob(new Blob(chunks, { type: type }));
            }
        };
    }

    function ensurePreparedRecorder() {
        if (!voiceDialogStream || voiceDialogPreparedRecorder || voiceDialogRecording) return;
        try {
            const recorder = new MediaRecorder(voiceDialogStream);
            preparePttRecorder(recorder);
            voiceDialogPreparedRecorder = recorder;
            voiceDialogPreparedPaused = false;
            if (typeof recorder.pause === 'function') {
                recorder.start();
                recorder.pause();
                voiceDialogPreparedPaused = true;
            }
        } catch (err) {
            console.error('Voice dialog recorder prepare error:', err);
            voiceDialogPreparedRecorder = null;
            voiceDialogPreparedPaused = false;
        }
    }

    function beginPttRecording() {
        if (!voiceDialogActive || voiceDialogRecording) return false;
        if (!voiceDialogPreparedRecorder) ensurePreparedRecorder();
        const recorder = voiceDialogPreparedRecorder;
        if (!recorder) return false;
        voiceDialogPreparedRecorder = null;
        voiceDialogRecorder = recorder;
        voiceDialogChunks = [];
        voiceDialogDiscard = false;
        try {
            if (voiceDialogPreparedPaused && recorder.state === 'paused') {
                voiceDialogRecording = true;
                recorder.resume();
            } else if (recorder.state === 'inactive') {
                voiceDialogRecording = true;
                recorder.start();
            } else if (recorder.state === 'recording') {
                voiceDialogRecording = true;
            } else {
                voiceDialogPreparedPaused = false;
                return false;
            }
        } catch (err) {
            console.error('Voice dialog recorder start error:', err);
            voiceDialogRecording = false;
            voiceDialogRecorder = null;
            voiceDialogPreparedPaused = false;
            return false;
        }
        voiceDialogPreparedPaused = false;
        voiceDialogRecordSeconds = 0;
        setVoiceDialogState('listening');
        updateVoiceTimerText();
        const maxSeconds = voiceDialogMaxSeconds();
        voiceDialogRecordTimer = setInterval(function () {
            if (!voiceDialogRecording || !voiceDialogActive) return;
            voiceDialogRecordSeconds += 1;
            if (voiceDialogRecordSeconds >= maxSeconds) {
                stopPttRecording();
                return;
            }
            updateVoiceTimerText();
        }, 1000);
        return true;
    }

    function startPttRecording() {
        if (!voiceDialogActive || voiceDialogRecording) return;
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            setVoiceDialogState('error', t('browser_no_audio_support'));
            return;
        }
        if (!window.isSecureContext) {
            setVoiceDialogState('error', t('secure_context_required'));
            return;
        }
        // Fast path: the stream and a paused MediaRecorder are already prepared
        // while the dialog panel is open, so resume() starts synchronously in
        // the click handler and cannot drop the first word.
        if (voiceDialogStream && voiceDialogPreparedRecorder && beginPttRecording()) return;
        setVoiceDialogState('listening', t('voice_dialog_preparing'));
        ensureVoiceDialogStream().then(function (stream) {
            if (!voiceDialogActive) return;
            if (!stream) {
                setVoiceDialogState('error', voiceDialogMicError || t('voice_dialog_error'));
                return;
            }
            if (beginPttRecording()) return;
            setVoiceDialogState('error', t('voice_dialog_error'));
        });
    }

    function stopPttRecording() {
        if (voiceDialogRecordTimer) {
            clearInterval(voiceDialogRecordTimer);
            voiceDialogRecordTimer = null;
        }
        if (voiceDialogRecorder && voiceDialogRecorder.state !== 'inactive') {
            voiceDialogRecorder.stop();
        }
    }

    // -- optional client-side VAD -------------------------------------------

    function vadRms(analyser, floatBuffer, byteBuffer) {
        if (analyser.getFloatTimeDomainData && floatBuffer) {
            analyser.getFloatTimeDomainData(floatBuffer);
            let sum = 0;
            for (let i = 0; i < floatBuffer.length; i++) sum += floatBuffer[i] * floatBuffer[i];
            return Math.sqrt(sum / floatBuffer.length);
        }
        if (byteBuffer) {
            analyser.getByteTimeDomainData(byteBuffer);
            let sum = 0;
            for (let i = 0; i < byteBuffer.length; i++) {
                const value = (byteBuffer[i] - 128) / 128;
                sum += value * value;
            }
            return Math.sqrt(sum / byteBuffer.length);
        }
        return 0;
    }

    function createVadRecorder() {
        const recorder = new MediaRecorder(voiceDialogStream);
        recorder.ondataavailable = function (event) {
            if (voiceDialogVadRecorder === recorder && event.data && event.data.size > 0) {
                voiceDialogVadChunks.push(event.data);
            }
        };
        recorder.onstop = function () {
            if (voiceDialogVadRecorder !== recorder) return;
            const chunks = voiceDialogVadChunks.slice();
            voiceDialogVadChunks = [];
            voiceDialogVadRecorder = null;
            voiceDialogVadRecording = false;
            if (voiceDialogActive && voiceDialogVadActive && chunks.length) {
                const type = recorder.mimeType || 'audio/webm';
                uploadVoiceDialogBlob(new Blob(chunks, { type: type }));
            }
        };
        return recorder;
    }

    function armVadRecorder() {
        if (!voiceDialogActive || !voiceDialogVadActive || !voiceDialogStream || voiceDialogVadRecording) return;
        if (voiceDialogVadRecorder && voiceDialogVadRecorder.state === 'recording') return;
        try {
            const recorder = createVadRecorder();
            voiceDialogVadChunks = [];
            voiceDialogVadRecorder = recorder;
            recorder.start();
        } catch (err) {
            console.error('Voice dialog VAD arming error:', err);
            voiceDialogVadRecorder = null;
        }
    }

    function rotateVadArmedRecorder() {
        if (!voiceDialogActive || !voiceDialogVadActive || voiceDialogVadPaused || voiceDialogVadRecording) return;
        if (!voiceDialogStream) return;
        const oldRecorder = voiceDialogVadRecorder;
        if (!oldRecorder || oldRecorder.state !== 'recording') {
            armVadRecorder();
            return;
        }
        try {
            const nextRecorder = createVadRecorder();
            voiceDialogVadChunks = [];
            voiceDialogVadRecorder = nextRecorder;
            nextRecorder.start();
            oldRecorder.ondataavailable = null;
            oldRecorder.onstop = null;
            try {
                if (oldRecorder.state !== 'inactive') oldRecorder.stop();
            } catch (err) {
                // ignore rotation cleanup error
            }
        } catch (err) {
            console.error('Voice dialog VAD rotation error:', err);
        }
    }

    async function startVadListening() {
        if (!voiceDialogActive || voiceDialogVadActive) return;
        if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
            voiceEl('voice-dialog-vad-toggle').checked = false;
            setVoiceDialogState('error', t('browser_no_audio_support'));
            return;
        }
        if (!window.isSecureContext) {
            voiceEl('voice-dialog-vad-toggle').checked = false;
            setVoiceDialogState('error', t('secure_context_required'));
            return;
        }
        try {
            const stream = await ensureVoiceDialogStream();
            if (!voiceDialogActive) return;
            if (!stream) {
                voiceEl('voice-dialog-vad-toggle').checked = false;
                setVoiceDialogState('error', voiceDialogMicError || t('voice_dialog_error'));
                return;
            }
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            if (!AudioCtx) {
                voiceEl('voice-dialog-vad-toggle').checked = false;
                setVoiceDialogState('error', t('browser_no_audio_support'));
                return;
            }
            voiceDialogVadAudioCtx = new AudioCtx();
            const source = voiceDialogVadAudioCtx.createMediaStreamSource(stream);
            const analyser = voiceDialogVadAudioCtx.createAnalyser();
            analyser.fftSize = 1024;
            analyser.smoothingTimeConstant = 0.4;
            source.connect(analyser);
            voiceDialogVadAnalyser = analyser;
            voiceDialogVadActive = true;
            voiceDialogVadPaused = false;
            voiceDialogVadRecording = false;
            voiceDialogVadSpeechFrames = 0;
            voiceDialogVadSilenceSince = 0;
            const floatBuffer = analyser.getFloatTimeDomainData ? new Float32Array(analyser.fftSize) : null;
            const byteBuffer = !floatBuffer ? new Uint8Array(analyser.fftSize) : null;
            setVoiceDialogState('listening');
            armVadRecorder();
            if (voiceDialogVadArmTimer) clearInterval(voiceDialogVadArmTimer);
            voiceDialogVadArmTimer = setInterval(rotateVadArmedRecorder, VAD_ARM_ROTATE_MS);
            voiceDialogVadTimer = setInterval(function () {
                if (!voiceDialogVadActive || !voiceDialogActive || voiceDialogVadPaused) return;
                if (voiceDialogState !== 'listening' && !voiceDialogVadRecording) return;
                const rms = vadRms(analyser, floatBuffer, byteBuffer);
                const now = Date.now();
                if (rms >= VAD_THRESHOLD) {
                    voiceDialogVadSpeechFrames += 1;
                    voiceDialogVadSilenceSince = 0;
                    if (!voiceDialogVadRecording && voiceDialogVadSpeechFrames >= VAD_SPEECH_FRAMES) {
                        startVadPhrase();
                    }
                } else {
                    voiceDialogVadSpeechFrames = 0;
                    if (voiceDialogVadRecording) {
                        if (!voiceDialogVadSilenceSince) voiceDialogVadSilenceSince = now;
                        if (now - voiceDialogVadSilenceSince >= VAD_SILENCE_MS) stopVadPhrase();
                    }
                }
                if (voiceDialogVadRecording && now - voiceDialogVadPhraseStarted >= voiceDialogMaxSeconds() * 1000) {
                    stopVadPhrase();
                }
            }, 50);
        } catch (err) {
            console.error('Voice dialog VAD microphone error:', err);
            const toggle = voiceEl('voice-dialog-vad-toggle');
            if (toggle) toggle.checked = false;
            setVoiceDialogState('error', t('microphone_access_denied'));
            stopVadListening(true);
        }
    }

    function startVadPhrase() {
        if (!voiceDialogStream || voiceDialogVadRecording) return;
        if (!voiceDialogVadRecorder || voiceDialogVadRecorder.state !== 'recording') {
            armVadRecorder();
        }
        voiceDialogVadSilenceSince = 0;
        voiceDialogVadSpeechFrames = 0;
        voiceDialogVadPhraseStarted = Date.now();
        voiceDialogVadRecording = true;
    }

    function stopVadPhrase(discard) {
        const recorder = voiceDialogVadRecorder;
        if (discard) {
            voiceDialogVadChunks = [];
            if (recorder) {
                recorder.ondataavailable = null;
                recorder.onstop = null;
                try {
                    if (recorder.state !== 'inactive') recorder.stop();
                } catch (err) {
                    // ignore cleanup error
                }
            }
            voiceDialogVadRecorder = null;
            voiceDialogVadRecording = false;
            return;
        }
        if (!recorder) {
            voiceDialogVadRecording = false;
            return;
        }
        voiceDialogVadRecording = false;
        voiceDialogVadPaused = true;
        try {
            if (recorder.state !== 'inactive') recorder.stop();
        } catch (err) {
            voiceDialogVadRecorder = null;
            voiceDialogVadChunks = [];
        }
    }

    function stopVadListening(resetState) {
        if (voiceDialogVadTimer) {
            clearInterval(voiceDialogVadTimer);
            voiceDialogVadTimer = null;
        }
        if (voiceDialogVadArmTimer) {
            clearInterval(voiceDialogVadArmTimer);
            voiceDialogVadArmTimer = null;
        }
        stopVadPhrase(true);
        if (voiceDialogVadAudioCtx) {
            try { voiceDialogVadAudioCtx.close(); } catch (err) { /* ignore */ }
            voiceDialogVadAudioCtx = null;
        }
        voiceDialogVadAnalyser = null;
        const wasActive = voiceDialogVadActive;
        voiceDialogVadActive = false;
        voiceDialogVadPaused = false;
        if (resetState && wasActive && voiceDialogActive && voiceDialogState === 'listening') {
            setVoiceDialogState('idle');
        }
    }

    function pauseVadForTurn() {
        voiceDialogVadPaused = true;
    }

    function resumeVadAfterTurn() {
        if (!voiceDialogActive || !voiceDialogVadActive) return;
        const toggle = voiceEl('voice-dialog-vad-toggle');
        if (!toggle || !toggle.checked) return;
        voiceDialogVadPaused = false;
        voiceDialogVadSpeechFrames = 0;
        voiceDialogVadSilenceSince = 0;
        setVoiceDialogState('listening');
        armVadRecorder();
    }

    function haltVadOnError() {
        const toggle = voiceEl('voice-dialog-vad-toggle');
        if (toggle) toggle.checked = false;
        stopVadListening(false);
    }

    // -- upload and server turn ---------------------------------------------

    function voiceDialogFilename() {
        const now = new Date();
        const pad = n => String(n).padStart(2, '0');
        return 'voice_dialog_' + now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) +
            '_' + pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds()) + '.webm';
    }

    async function uploadVoiceDialogBlob(blob) {
        if (!voiceDialogActive || !blob || !blob.size) return;
        pauseVadForTurn();
        resetVoiceDialogTurn();
        stopVoiceTts();
        setVoiceDialogState('transcribing');
        cancelVoiceUpload();
        const controller = new AbortController();
        voiceDialogUploadAbort = controller;
        const form = new FormData();
        form.append('audio', blob, voiceDialogFilename());
        if (typeof getVoiceGender === 'function') {
            const gender = getVoiceGender();
            if (gender) form.append('voice_gender', gender);
        }
        if (typeof currentSessionId !== 'undefined' && currentSessionId) {
            form.append('session_id', currentSessionId);
        }
        const hadNoSession = typeof currentSessionId === 'undefined' || !currentSessionId;
        try {
            const response = await fetchWithCSRF('/api/voice/dialog/turn', {
                method: 'POST',
                body: form,
                signal: controller.signal
            });
            const data = await response.json().catch(function () { return {}; });
            if (voiceDialogUploadAbort === controller) voiceDialogUploadAbort = null;
            if (!response.ok) {
                if (voiceDialogActive) {
                    haltVadOnError();
                    setVoiceDialogState('error', data.error || t('voice_dialog_error'));
                }
                return;
            }
            if (!voiceDialogActive) {
                cancelVoiceTaskByData(data);
                return;
            }
            voiceDialogTaskId = data.request_id || null;
            if (data.session_id && typeof currentSessionId !== 'undefined' && !currentSessionId) {
                currentSessionId = data.session_id;
                if (hadNoSession && typeof loadMessages === 'function') {
                    loadMessages(currentSessionId).catch(function () { /* ignore */ });
                }
            }
            setVoiceDialogState('queued');
            const pending = voiceDialogPendingEvents;
            voiceDialogPendingEvents = [];
            pending.forEach(function (earlyEvent) {
                const earlyData = (earlyEvent && earlyEvent.data) || {};
                if (!voiceDialogTaskId || earlyData.task_id === voiceDialogTaskId) {
                    onVoiceSseEvent({ detail: earlyEvent });
                }
            });
        } catch (err) {
            if (voiceDialogUploadAbort === controller) voiceDialogUploadAbort = null;
            if (err && err.name === 'AbortError') return;
            console.error('Voice dialog upload error:', err);
            if (voiceDialogActive) {
                haltVadOnError();
                setVoiceDialogState('error', t('voice_dialog_error'));
            }
        }
    }

    function cancelVoiceTaskByData(data) {
        if (!data || !data.request_id) return;
        fetchWithCSRF('/api/voice/dialog/cancel', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ task_id: data.request_id }),
            keepalive: true
        }).catch(function () { /* ignore */ });
    }

    // -- streaming text and sentence TTS ------------------------------------

    function endsLikeSentence(text) {
        const trimmed = String(text || '').trim();
        if (!trimmed) return false;
        return /[.!?…]["'»)]?$/.test(trimmed);
    }

    function enqueueStreamSentences(forceFinal) {
        if (typeof splitIntoSentences !== 'function') return;
        const text = typeof stripCodeBlocksForTTS === 'function'
            ? stripCodeBlocksForTTS(voiceDialogStreamText)
            : voiceDialogStreamText;
        const sentences = splitIntoSentences(text);
        const complete = [];
        for (let i = 0; i < sentences.length; i++) {
            const isLast = i === sentences.length - 1;
            if (!isLast || forceFinal || endsLikeSentence(sentences[i])) {
                complete.push(sentences[i]);
            }
        }
        for (let i = voiceDialogSentences.length; i < complete.length; i++) {
            const sentence = complete[i];
            voiceDialogSentences.push(sentence);
            enqueueVoiceSentence(sentence);
        }
    }

    function handleVoiceToken(token) {
        if (!voiceDialogActive || !token) return;
        if (voiceDialogState === 'queued' || voiceDialogState === 'thinking') {
            setVoiceDialogState('speaking');
        }
        voiceDialogStreamText += token;
        enqueueStreamSentences(false);
    }

    function handleVoicePrelude(data) {
        if (!voiceDialogActive || !data) return;
        const text = String(data.text || '').trim();
        if (data.handoff) voiceDialogHandoffPending = true;
        if (!text) return;
        setVoiceDialogState('speaking');
        const sentences = typeof splitIntoSentences === 'function'
            ? splitIntoSentences(text)
            : [text];
        sentences.forEach(function (sentence) { enqueueVoiceSentence(sentence); });
    }

    function handleVoiceResult(data) {
        if (!voiceDialogActive) return;
        const result = (data && data.result) || {};
        const status = data && data.status;
        if (result.status === 'queued' && result.request_id) {
            if (voiceDialogHandoffPending) {
                voiceDialogTaskId = null;
                voiceDialogTurnComplete = true;
                if (!voiceDialogTtsPlaying && !voiceDialogTtsQueue.length) handleVoiceTtsIdle();
                return;
            }
            voiceDialogTaskId = result.request_id;
            voiceDialogStreamText = '';
            voiceDialogSentences = [];
            voiceDialogTurnComplete = false;
            if (!voiceDialogTtsPlaying && !voiceDialogTtsQueue.length) {
                setVoiceDialogState('queued');
            }
            return;
        }
        if (status === 'error' || result.error) {
            const errorText = result.error || (data && data.error) || t('voice_dialog_error');
            stopVoiceTts();
            haltVadOnError();
            setVoiceDialogState('error', errorText);
            voiceDialogTaskId = null;
            return;
        }
        if (result.status === 'cancelled') {
            stopVoiceTts();
            resetVoiceDialogTurn();
            setVoiceDialogState('idle');
            resumeVadAfterTurn();
            return;
        }
        if (result.response && !voiceDialogStreamText) {
            voiceDialogStreamText = result.response;
        }
        voiceDialogTurnComplete = true;
        enqueueStreamSentences(true);
        voiceDialogTaskId = null;
        if (!voiceDialogTtsPlaying && !voiceDialogTtsQueue.length) {
            finishVoiceTurn();
        }
    }

    function handleVoiceTtsIdle() {
        if (!voiceDialogActive) return;
        if (voiceDialogHandoffPending && voiceDialogTurnComplete) {
            closeVoiceDialog(true);
            return;
        }
        if (voiceDialogTurnComplete) {
            finishVoiceTurn();
            return;
        }
        if (voiceDialogState === 'speaking') {
            setVoiceDialogState('queued');
        }
    }

    function finishVoiceTurn() {
        if (!voiceDialogActive) return;
        if (!voiceDialogTurnComplete) return;
        if (voiceDialogTtsPlaying || voiceDialogTtsQueue.length) return;
        voiceDialogTurnComplete = false;
        resetVoiceDialogTurn();
        setVoiceDialogState('idle');
        resumeVadAfterTurn();
    }

    async function synthesizeVoiceSentence(sentence) {
        const body = { text: sentence };
        if (typeof getVoiceGender === 'function') {
            body.gender = getVoiceGender();
        }
        const response = await fetchWithCSRF('/api/tts/synthesize', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
            signal: voiceDialogTtsAbort ? voiceDialogTtsAbort.signal : undefined
        });
        if (!response.ok) throw new Error('tts ' + response.status);
        return response.blob();
    }

    function enqueueVoiceSentence(sentence) {
        const text = String(sentence || '').trim();
        if (!text) return;
        voiceDialogTtsQueue.push(text);
        if (!voiceDialogTtsAbort) {
            voiceDialogTtsAbort = new AbortController();
        }
        if (!voiceDialogTtsPlaying) playNextVoiceSentence();
    }

    function startVoicePrefetch(gen) {
        if (voiceDialogTtsPrefetch || !voiceDialogTtsQueue.length) return;
        const sentence = voiceDialogTtsQueue[0];
        const promise = synthesizeVoiceSentence(sentence).catch(function () { return null; });
        voiceDialogTtsPrefetch = { sentence: sentence, gen: gen, promise: promise };
    }

    async function playNextVoiceSentence() {
        if (!voiceDialogActive || voiceDialogTtsPlaying) return;
        if (!voiceDialogTtsQueue.length) {
            handleVoiceTtsIdle();
            return;
        }
        const gen = voiceDialogTtsGeneration;
        const sentence = voiceDialogTtsQueue[0];
        let blobPromise;
        if (voiceDialogTtsPrefetch && voiceDialogTtsPrefetch.gen === gen && voiceDialogTtsPrefetch.sentence === sentence) {
            blobPromise = voiceDialogTtsPrefetch.promise;
            voiceDialogTtsPrefetch = null;
        } else {
            blobPromise = synthesizeVoiceSentence(sentence).catch(function () { return null; });
        }
        voiceDialogTtsPlaying = true;
        setVoiceDialogState('speaking');
        const blob = await blobPromise;
        if (gen !== voiceDialogTtsGeneration || !voiceDialogActive) {
            voiceDialogTtsPlaying = false;
            return;
        }
        voiceDialogTtsQueue.shift();
        if (!blob) {
            voiceDialogTtsPlaying = false;
            playNextVoiceSentence();
            return;
        }
        const url = URL.createObjectURL(blob);
        const audio = new Audio(url);
        voiceDialogAudio = audio;
        voiceDialogAudioUrl = url;
        startVoicePrefetch(gen);
        const cleanup = function () {
            if (voiceDialogAudio === audio) voiceDialogAudio = null;
            if (voiceDialogAudioUrl === url) voiceDialogAudioUrl = null;
            URL.revokeObjectURL(url);
        };
        audio.onended = function () {
            cleanup();
            voiceDialogTtsPlaying = false;
            playNextVoiceSentence();
        };
        audio.onerror = function () {
            cleanup();
            voiceDialogTtsPlaying = false;
            playNextVoiceSentence();
        };
        audio.play().catch(function () {
            cleanup();
            voiceDialogTtsPlaying = false;
            playNextVoiceSentence();
        });
    }

    function stopVoiceTts() {
        voiceDialogTtsGeneration += 1;
        if (voiceDialogTtsAbort) {
            try { voiceDialogTtsAbort.abort(); } catch (err) { /* ignore */ }
            voiceDialogTtsAbort = null;
        }
        if (voiceDialogAudio) {
            try {
                voiceDialogAudio.pause();
                voiceDialogAudio.currentTime = 0;
            } catch (err) { /* ignore */ }
            voiceDialogAudio = null;
        }
        if (voiceDialogAudioUrl) {
            URL.revokeObjectURL(voiceDialogAudioUrl);
            voiceDialogAudioUrl = null;
        }
        voiceDialogTtsQueue = [];
        voiceDialogTtsPlaying = false;
        voiceDialogTtsPrefetch = null;
    }

    // -- SSE hooks ----------------------------------------------------------

    function onVoiceSseEvent(ev) {
        if (!voiceDialogActive || !ev || !ev.detail) return;
        const event = ev.detail;
        const data = event.data || {};
        if (event.type === 'voice_prelude') {
            if (voiceDialogTaskId && data.task_id && data.task_id !== voiceDialogTaskId) return;
            handleVoicePrelude(data);
            return;
        }
        if (event.type === 'task_progress' && voiceDialogTaskId && data.task_id === voiceDialogTaskId && data.stage) {
            if (voiceDialogState === 'queued') setVoiceDialogState('thinking');
            return;
        }
        const turnEvent = event.type === 'voice_stage' || event.type === 'stream_token' ||
            event.type === 'result_completed' || event.type === 'stream_cancelled';
        if (turnEvent && !voiceDialogTaskId) {
            if (voiceDialogState === 'transcribing') {
                voiceDialogPendingEvents.push(event);
                if (voiceDialogPendingEvents.length > 400) voiceDialogPendingEvents.shift();
            }
            return;
        }
        if (event.type === 'voice_stage') {
            if (voiceDialogTaskId && data.task_id && data.task_id !== voiceDialogTaskId) return;
            if (data.stage === 'thinking') setVoiceDialogState('thinking');
            else if (data.stage === 'speaking') setVoiceDialogState('speaking');
            return;
        }
        if (!voiceDialogTaskId || !data.task_id || data.task_id !== voiceDialogTaskId) return;
        if (event.type === 'stream_token') {
            handleVoiceToken(data.token);
        } else if (event.type === 'result_completed') {
            handleVoiceResult(data);
        } else if (event.type === 'stream_cancelled') {
            stopVoiceTts();
            resetVoiceDialogTurn();
            setVoiceDialogState('idle');
            resumeVadAfterTurn();
        }
    }

    // -- talk button / controls --------------------------------------------

    function onVoiceDialogTalkClick() {
        if (!voiceDialogActive) return;
        if (voiceDialogState === 'idle') {
            if (voiceDialogVadActive) {
                const toggle = voiceEl('voice-dialog-vad-toggle');
                if (toggle) toggle.checked = false;
                stopVadListening(true);
                setVoiceDialogState('idle');
                return;
            }
            startPttRecording();
            return;
        }
        if (voiceDialogState === 'listening') {
            if (voiceDialogVadActive) {
                const toggle = voiceEl('voice-dialog-vad-toggle');
                if (toggle) toggle.checked = false;
                stopVadListening(true);
                setVoiceDialogState('idle');
            } else {
                stopPttRecording();
            }
            return;
        }
        if (voiceDialogState === 'transcribing' || voiceDialogState === 'queued' ||
            voiceDialogState === 'thinking' || voiceDialogState === 'speaking') {
            stopVoiceTts();
            cancelVoiceUpload();
            cancelVoiceTask();
            resetVoiceDialogTurn();
            setVoiceDialogState('idle');
            resumeVadAfterTurn();
        }
    }

    function onVoiceDialogVadChange(event) {
        if (!voiceDialogActive) return;
        if (event.target.checked) {
            if (voiceDialogState !== 'idle') {
                event.target.checked = false;
                return;
            }
            startVadListening();
        } else {
            stopVadListening(true);
            setVoiceDialogState('idle');
        }
    }

    function onVoiceChoiceMessage() {
        closeVoiceChoiceSheet();
        toggleVoiceRecording();
    }

    function onVoiceChoiceDialog() {
        closeVoiceChoiceSheet();
        openVoiceDialog();
    }

    function wireVoiceDialog() {
        if (!window.FLAI_VOICE_DIALOG_ENABLED) {
            const button = voiceEl('voice-dialog-button');
            if (button) button.style.display = 'none';
        }
        const dialogButton = voiceEl('voice-dialog-button');
        if (dialogButton) dialogButton.addEventListener('click', openVoiceDialog);
        const talkButton = voiceEl('voice-dialog-talk-button');
        if (talkButton) talkButton.addEventListener('click', onVoiceDialogTalkClick);
        const closeButton = voiceEl('voice-dialog-close');
        if (closeButton) closeButton.addEventListener('click', function () { closeVoiceDialog(false); });
        const minimizeButton = voiceEl('voice-dialog-minimize');
        if (minimizeButton) {
            minimizeButton.addEventListener('click', function () {
                const panel = voiceEl('voice-dialog-panel');
                setVoiceDialogCollapsed(!(panel && panel.classList.contains('collapsed')), true);
            });
        }
        const infoButton = voiceEl('voice-dialog-info');
        if (infoButton) {
            infoButton.addEventListener('click', function () {
                const details = voiceEl('voice-dialog-details');
                setVoiceDialogDetailsOpen(details ? details.hidden : true);
            });
        }
        const vadToggle = voiceEl('voice-dialog-vad-toggle');
        if (vadToggle) vadToggle.addEventListener('change', onVoiceDialogVadChange);
        const choiceMessage = voiceEl('voice-choice-message');
        if (choiceMessage) choiceMessage.addEventListener('click', onVoiceChoiceMessage);
        const choiceDialog = voiceEl('voice-choice-dialog');
        if (choiceDialog) choiceDialog.addEventListener('click', onVoiceChoiceDialog);
        document.querySelectorAll('[data-voice-choice-close]').forEach(function (el) {
            el.addEventListener('click', closeVoiceChoiceSheet);
        });
        window.addEventListener('flai-voice-event', onVoiceSseEvent);
        document.addEventListener('keydown', function (e) {
            if (e.key !== 'Escape') return;
            if (voiceDialogActive) {
                closeVoiceDialog(false);
            } else {
                const sheet = voiceEl('voice-choice-sheet');
                if (sheet && !sheet.hidden) closeVoiceChoiceSheet();
            }
        });
        window.addEventListener('pagehide', function () {
            if (voiceDialogActive) closeVoiceDialog(false);
        });
    }

    window.isVoiceDialogActive = isVoiceDialogActive;
    window.handleVoiceRecordButtonClick = handleVoiceRecordButtonClick;
    window.openVoiceDialog = openVoiceDialog;
    window.closeVoiceDialog = closeVoiceDialog;
    window.onVoiceDialogStage = function (data) {
        if (!voiceDialogActive || !data) return;
        if (data.task_id && voiceDialogTaskId && data.task_id !== voiceDialogTaskId) return;
        if (data.stage === 'thinking') setVoiceDialogState('thinking');
        else if (data.stage === 'speaking') setVoiceDialogState('speaking');
    };

    document.addEventListener('DOMContentLoaded', wireVoiceDialog);
})();
