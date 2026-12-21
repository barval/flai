// static/js/chat-recording.js
// Voice recording functions
let recordTimerInterval = null;
let recordSeconds = 0;
let isRecordingLocked = false;  // Prevent double start/stop
async function toggleVoiceRecording() {
if (isRecordingLocked) return;
if (isRecording) {
await stopRecording();
} else {
await startRecording();
}
}
async function startRecording() {
if (isRecordingLocked) return;
if (typeof window.isVoiceDialogActive === 'function' && window.isVoiceDialogActive()) return;
// The recording is one audio item of the message (3 files + a voice is the
// cap), so a full attachment set must not start a new one.
if (typeof audioAttachmentCount === 'function' && audioAttachmentCount() >= MAX_CHAT_AUDIO) {
    showAttachmentToast(t('max_audio_reached').replace('{max}', String(MAX_CHAT_AUDIO)));
    return;
}
isRecordingLocked = true;
if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
alert(t('browser_no_audio_support'));
isRecordingLocked = false;
return;
}
if (!window.isSecureContext) {
alert(t('secure_context_required'));
isRecordingLocked = false;
return;
}
try {
const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
mediaRecorder = new MediaRecorder(stream);
audioChunks = [];
mediaRecorder.ondataavailable = event => {
if (event.data.size > 0) audioChunks.push(event.data);
};
mediaRecorder.onstop = () => {
const audioBlob = new Blob(audioChunks, { type: 'audio/webm' });
sendVoiceMessage(audioBlob);
stream.getTracks().forEach(track => track.stop());
};
mediaRecorder.start();
isRecording = true;
// Red background for microphone button
const voiceBtn = document.getElementById('voice-record-button');
voiceBtn.classList.add('recording');
// Change send button to show recording status with timer
const sendButton = document.getElementById('send-button');
sendButton.disabled = true;
sendButton.innerHTML = '<span>' + t('recording') + '</span><span class="record-timer">' + t('timer_zero') + '</span>';
sendButton.classList.add('recording-mode');
// Start timer
recordSeconds = 0;
if (recordTimerInterval) clearInterval(recordTimerInterval);
recordTimerInterval = setInterval(() => {
if (window.IS_RELOADING) {
clearInterval(recordTimerInterval);
return;
}
recordSeconds++;
const timerSpan = sendButton.querySelector('.record-timer');
if (timerSpan) {
const secondsSuffix = t('seconds_suffix');
timerSpan.textContent = recordSeconds + secondsSuffix;
}
}, 1000);
} catch (err) {
console.error('Error accessing microphone:', err);
alert(t('microphone_access_denied'));
} finally {
isRecordingLocked = false;
}
}
async function stopRecording() {
if (isRecordingLocked) return;
isRecordingLocked = true;
if (mediaRecorder && isRecording) {
mediaRecorder.stop();
isRecording = false;
// Stop timer
if (recordTimerInterval) {
clearInterval(recordTimerInterval);
recordTimerInterval = null;
}
// Restore microphone button
const voiceBtn = document.getElementById('voice-record-button');
voiceBtn.classList.remove('recording');
// Restore send button
const sendButton = document.getElementById('send-button');
sendButton.disabled = false;
sendButton.innerHTML = t('send');
sendButton.classList.remove('recording-mode');
}
isRecordingLocked = false;
}
async function sendVoiceMessage(blob) {
const now = new Date();
const year = now.getFullYear();
const month = String(now.getMonth() + 1).padStart(2, '0');
const day = String(now.getDate()).padStart(2, '0');
const hours = String(now.getHours()).padStart(2, '0');
const minutes = String(now.getMinutes()).padStart(2, '0');
const seconds = String(now.getSeconds()).padStart(2, '0');
// Remove 'voice_' prefix as requested
const filename = year + month + day + '_' + hours + minutes + seconds + '.webm';
const file = new File([blob], filename, { type: 'audio/webm' });
if (attachedFile && attachedFile.type && attachedFile.type.startsWith('image/')) {
    // Image already attached — keep it, store voice separately
    attachedVoiceBlob = file;
    isVoiceRecorded = true;
    setLocalTranscribing(currentSessionId, true);
    renderAttachmentChips();
} else {
    // No image — original behavior
    attachedFile = file;
    isVoiceRecorded = true;
    setLocalTranscribing(currentSessionId, true);
    renderAttachmentChips();
}
sendMessage();
}