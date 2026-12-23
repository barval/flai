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
    let voiceDialogMicPromise = null;
    let voiceDialogMicError = null;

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
    let voiceDialogMessageId = null;
    let voiceDialogHighlightTimer = null;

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
        const processing = state === 'transcribing' || state === 'queued' ||
            state === 'thinking' || state === 'speaking';
        if (talk) {
            if (processing) {
                talk.textContent = t('voice_dialog_interrupt');
                talk.classList.remove('recording');
                talk.classList.add('interrupting');
            } else {
                talk.textContent = t('voice_dialog_stop_recording');
                talk.classList.remove('interrupting');
                talk.classList.toggle('recording', state === 'listening');
            }
            talk.hidden = false;
        }
    }

    function resetVoiceDialogTurn() {
        voiceDialogStreamText = '';
        voiceDialogSentences = [];
        voiceDialogTurnComplete = false;
        voiceDialogTaskId = null;
        voiceDialogPendingEvents = [];
        voiceDialogHandoffPending = false;
        voiceDialogMessageId = null;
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
        resetVoiceDialogTurn();
        setVoiceDialogState('listening', t('voice_dialog_preparing'));
        const talk = voiceEl('voice-dialog-talk-button');
        if (talk) talk.focus();
        // The dialog is always in listen-on-pause mode: opening it starts VAD
        // immediately, so no Talk button or extra toggle is needed.
        startVadListening();
    }

    function stopAllVoiceStreams() {
        stopVadListening(true);
        if (voiceDialogStream) {
            voiceDialogStream.getTracks().forEach(track => track.stop());
            voiceDialogStream = null;
        }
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

    // -- microphone stream ---------------------------------------------------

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
            return stream;
        }).catch(function (err) {
            voiceDialogMicPromise = null;
            console.error('Voice dialog microphone error:', err);
            voiceDialogMicError = t('microphone_access_denied');
            return null;
        });
        return voiceDialogMicPromise;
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
            setVoiceDialogState('error', t('browser_no_audio_support'));
            return;
        }
        if (!window.isSecureContext) {
            setVoiceDialogState('error', t('secure_context_required'));
            return;
        }
        try {
            const stream = await ensureVoiceDialogStream();
            if (!voiceDialogActive) return;
            if (!stream) {
                setVoiceDialogState('error', voiceDialogMicError || t('voice_dialog_error'));
                return;
            }
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            if (!AudioCtx) {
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
        voiceDialogVadPaused = false;
        voiceDialogVadSpeechFrames = 0;
        voiceDialogVadSilenceSince = 0;
        setVoiceDialogState('listening');
        armVadRecorder();
    }

    function haltVadOnError() {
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
            const newVoiceSession = !!(data.session_id && typeof currentSessionId !== 'undefined' && !currentSessionId);
            if (newVoiceSession) {
                currentSessionId = data.session_id;
                if (hadNoSession && typeof loadMessages === 'function') {
                    loadMessages(currentSessionId).catch(function () { /* ignore */ });
                }
            }
            if (data.session_id && data.session_title && typeof updateSessionTitle === 'function') {
                updateSessionTitle(data.session_id, data.session_title);
            }
            const missingSessionRow = !!(data.session_id && typeof sessionsData !== 'undefined' && !sessionsData[data.session_id]);
            if ((newVoiceSession || data.title_updated || missingSessionRow) && typeof loadSessionsFromServer === 'function') {
                loadSessionsFromServer().catch(function () { /* ignore */ });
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
            voiceDialogMessageId = null;
            stopVoiceTts();
            haltVadOnError();
            setVoiceDialogState('error', errorText);
            voiceDialogTaskId = null;
            return;
        }
        if (result.status === 'cancelled') {
            voiceDialogMessageId = null;
            stopVoiceTts();
            resetVoiceDialogTurn();
            setVoiceDialogState('idle');
            resumeVadAfterTurn();
            return;
        }
        if (result.response && !voiceDialogStreamText) {
            voiceDialogStreamText = result.response;
        }
        if (result.message_id) voiceDialogMessageId = result.message_id;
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
        applyVoiceHighlight(sentence, gen);
        startVoicePrefetch(gen);
        const cleanup = function () {
            clearVoiceHighlight();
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

    function clearVoiceHighlight() {
        if (voiceDialogHighlightTimer) {
            clearTimeout(voiceDialogHighlightTimer);
            voiceDialogHighlightTimer = null;
        }
        if (typeof clearCssTextHighlight === 'function') {
            clearCssTextHighlight('voice-reading');
        }
    }

    function voiceMessageContentRoot() {
        let message = null;
        if (voiceDialogMessageId) {
            message = document.querySelector('.assistant-message[data-message-id="' + voiceDialogMessageId + '"]');
        }
        if (!message) {
            message = document.querySelector('#chat-messages .assistant-message[data-streaming="true"]');
        }
        return message ? message.querySelector('.message-content') : null;
    }

    function highlightVoiceSentence(sentence) {
        clearVoiceHighlight();
        const root = voiceMessageContentRoot();
        if (!root || typeof highlightSentenceInElement !== 'function') return false;
        return highlightSentenceInElement('voice-reading', root, sentence);
    }

    function applyVoiceHighlight(sentence, gen) {
        if (!voiceDialogActive) return;
        const found = highlightVoiceSentence(sentence);
        if (!found) {
            voiceDialogHighlightTimer = setTimeout(function () {
                if (!voiceDialogActive || gen !== voiceDialogTtsGeneration) return;
                highlightVoiceSentence(sentence);
            }, 180);
        }
    }

    function stopVoiceTts() {
        clearVoiceHighlight();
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
        if (voiceDialogState === 'transcribing' || voiceDialogState === 'queued' ||
            voiceDialogState === 'thinking' || voiceDialogState === 'speaking') {
            stopVoiceTts();
            cancelVoiceUpload();
            cancelVoiceTask();
            resetVoiceDialogTurn();
            setVoiceDialogState('idle');
            resumeVadAfterTurn();
            return;
        }
        closeVoiceDialog(false);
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
