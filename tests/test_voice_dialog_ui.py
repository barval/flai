"""Source-level UI contracts for the stage-1 voice dialog."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEADER_JS = (ROOT / "app/static/js/header.js").read_text(encoding="utf-8")
CHAT_HTML = (ROOT / "app/templates/chat.html").read_text(encoding="utf-8")
CHAT_CSS = (ROOT / "app/static/css/chat.css").read_text(encoding="utf-8")
DARK_CSS = (ROOT / "app/static/css/dark-theme.css").read_text(encoding="utf-8")
VOICE_JS = (ROOT / "app/static/js/chat-voice-dialog.js").read_text(encoding="utf-8")
CHAT_UTILS_JS = (ROOT / "app/static/js/chat-utils.js").read_text(encoding="utf-8")
RECORDING_JS = (ROOT / "app/static/js/chat-recording.js").read_text(encoding="utf-8")
INIT_JS = (ROOT / "app/static/js/chat-init.js").read_text(encoding="utf-8")
TTS_JS = (ROOT / "app/static/js/chat-tts.js").read_text(encoding="utf-8")
EVENTS_JS = (ROOT / "app/static/js/events.js").read_text(encoding="utf-8")
SESSIONS_JS = (ROOT / "app/static/js/chat-sessions.js").read_text(encoding="utf-8")
TASKS_JS = (ROOT / "app/static/js/chat-tasks.js").read_text(encoding="utf-8")
DOCUMENTS_JS = (ROOT / "app/static/js/chat-documents.js").read_text(encoding="utf-8")


class TestVoiceDialogMarkup:
    def test_desktop_voice_buttons_are_icon_only_with_tooltips(self):
        input_start = CHAT_HTML.index('<div class="message-input">')
        input_end = CHAT_HTML.index('<div class="voice-choice-sheet"', input_start)
        row = CHAT_HTML[input_start:input_end]
        assert 'id="voice-record-button"' in row
        assert 'id="voice-dialog-button"' in row
        assert 'title="{{ _(\'Record voice message\') }}"' in row
        assert 'title="{{ _(\'Voice dialog\') }}"' in row
        assert 'aria-label="{{ _(\'Voice dialog\') }}"' in row
        assert 'data-tooltip="{{ _(\'Voice dialog\') }}"' in row
        # Icon-only: the button's own text is just the emoji, not a label.
        match = re.search(r'<button[^>]*id="voice-dialog-button"[^>]*>(.*?)</button>', row, re.S)
        assert match and match.group(1).strip() == "🗣️"

    def test_mobile_choice_sheet_has_two_actions_and_cancel(self):
        assert 'id="voice-choice-sheet"' in CHAT_HTML
        assert 'id="voice-choice-message"' in CHAT_HTML
        assert 'id="voice-choice-dialog"' in CHAT_HTML
        assert 'data-voice-choice-close' in CHAT_HTML
        assert 'role="dialog" aria-modal="true"' in CHAT_HTML
        assert "panel-open" not in CHAT_HTML

    def test_voice_panel_replaces_composer_controls(self):
        for element_id in (
            "voice-dialog-panel",
            "voice-dialog-status",
            "voice-dialog-stage",
            "voice-dialog-talk-button",
            "voice-dialog-close",
        ):
            assert f'id="{element_id}"' in CHAT_HTML
        assert "body.voice-dialog-active .message-input" in CHAT_CSS
        assert "body.voice-dialog-active .tts-button" in CHAT_CSS
        assert "voice-dialog-active" in VOICE_JS

    def test_voice_script_loaded_after_recording_and_before_events(self):
        assert "js/chat-voice-dialog.js" in CHAT_HTML
        assert CHAT_HTML.index("js/chat-recording.js") < CHAT_HTML.index("js/chat-voice-dialog.js")
        assert CHAT_HTML.index("js/chat-voice-dialog.js") < CHAT_HTML.index("js/events.js")

    def test_voice_panel_is_one_row_with_a_single_stop_button(self):
        panel_start = CHAT_HTML.index('id="voice-dialog-panel"')
        panel = CHAT_HTML[panel_start: CHAT_HTML.index("</div>\n    </div>", panel_start)]
        head = panel[: panel.index('id="voice-dialog-stage"')]
        assert 'id="voice-dialog-talk-button"' in head
        assert 'class="voice-dialog-talk recording"' in head
        assert "Stop recording" in head or "Остановить запись" in head
        for removed in (
            "voice-dialog-vad-toggle",
            "voice-dialog-minimize",
            "voice-dialog-info",
            "voice-dialog-actions",
            "voice-dialog-details",
        ):
            assert f'id="{removed}"' not in CHAT_HTML
        talk_block = CHAT_CSS[CHAT_CSS.index(".voice-dialog-talk {"): CHAT_CSS.index(".voice-dialog-talk {") + 320]
        assert "min-width: 8rem" in talk_block
        assert "min-height: 2rem" in talk_block
        assert ".voice-dialog-vad" not in CHAT_CSS
        assert ".voice-dialog-panel.collapsed" not in CHAT_CSS
        assert "voice-dialog-title-text" in CHAT_CSS
        assert "isVadEnabled" not in VOICE_JS
        assert "onVoiceDialogVadClick" not in VOICE_JS
        assert "voice_dialog_stop_recording" in VOICE_JS
        assert "voice_dialog_interrupt" in VOICE_JS

    def test_interrupt_button_uses_warning_colour(self):
        assert ".voice-dialog-talk.interrupting" in CHAT_CSS
        block = CHAT_CSS[CHAT_CSS.index(".voice-dialog-talk.interrupting {"):]
        block = block[: block.index("}") + 1]
        assert "var(--flai-warning)" in block
        assert "talk.classList.add('interrupting')" in VOICE_JS

    def test_recording_button_pulse_does_not_scale_beyond_container(self):
        block = CHAT_CSS[CHAT_CSS.index(".voice-dialog-talk.recording"):]
        block = block[: block.index("}") + 1]
        assert "voice-dialog-pulse" in block
        assert "animation: pulse" not in block
        assert "transform" not in block

    def test_desktop_button_hidden_on_mobile(self):
        assert "@media (max-width: 768px)" in CHAT_CSS
        assert "#voice-dialog-button {\n        display: none !important;" in CHAT_CSS
        assert "data-tooltip" in CHAT_CSS
        assert "body.voice-dialog-active .rlm-controls" in CHAT_CSS

    def test_dark_theme_covers_voice_surfaces(self):
        assert ".dark-theme .voice-dialog-panel" in DARK_CSS
        assert ".dark-theme .voice-choice-panel" in DARK_CSS


class TestVoiceDialogBehaviorContracts:
    def test_mobile_mic_opens_sheet_and_desktop_keeps_recording(self):
        handler = VOICE_JS[VOICE_JS.index("function handleVoiceRecordButtonClick()"):]
        block = handler[: handler.index("// -- dialog open/close")]
        assert "isMobileVoiceLayout()" in block
        assert "openVoiceChoiceSheet()" in block
        assert "toggleVoiceRecording()" in block

    def test_js_exposes_public_hooks_and_endpoints(self):
        for hook in (
            "window.isVoiceDialogActive = isVoiceDialogActive",
            "window.handleVoiceRecordButtonClick = handleVoiceRecordButtonClick",
            "window.openVoiceDialog = openVoiceDialog",
            "window.closeVoiceDialog = closeVoiceDialog",
        ):
            assert hook in VOICE_JS
        assert "/api/voice/dialog/turn" in VOICE_JS
        assert "/api/voice/dialog/cancel" in VOICE_JS
        assert "/api/tts/synthesize" in VOICE_JS
        assert "request_id" in VOICE_JS

    def test_voice_dialog_highlights_current_spoken_sentence(self):
        assert "::highlight(voice-reading)" in CHAT_CSS
        assert "highlightVoiceSentence" in VOICE_JS
        assert "clearCssTextHighlight('voice-reading')" in VOICE_JS
        assert "highlightSentenceInElement('voice-reading'" in VOICE_JS
        assert "applyVoiceHighlight(sentence, gen)" in VOICE_JS
        assert "voiceDialogMessageId" in VOICE_JS
        assert "function highlightSentenceInElement(" in CHAT_UTILS_JS
        assert "stripMarkdownForHighlight" in CHAT_UTILS_JS
        assert "extractHighlightTokens" in CHAT_UTILS_JS
        assert "new Highlight(range)" in CHAT_UTILS_JS

    def test_regular_chat_tts_highlights_current_spoken_sentence(self):
        assert "::highlight(tts-reading)" in CHAT_CSS
        assert "ttsSentenceQueue" in TTS_JS
        assert "ttsCurrentSentences" in TTS_JS
        assert "highlightSentenceInElement('tts-reading'" in TTS_JS
        assert "clearCssTextHighlight('tts-reading')" in TTS_JS
        assert "ttsSentenceQueue.push(ttsCurrentSentences[i + ttsDrainOffset]" in TTS_JS

    def test_voice_turn_refreshes_session_sidebar_title(self):
        assert "data.session_title" in VOICE_JS
        assert "updateSessionTitle(data.session_id, data.session_title)" in VOICE_JS
        assert "loadSessionsFromServer().catch" in VOICE_JS
        assert "newVoiceSession" in VOICE_JS

    def test_voice_gender_toggle_is_sent_with_turn_and_applied_immediately(self):
        assert "form.append('voice_gender', gender)" in VOICE_JS
        # The toggle updates its class/icon before awaiting the POST so the very
        # next turn and the next TTS sentence see the new gender immediately.
        block = HEADER_JS[HEADER_JS.index("function switchVoiceGender(gender)"):HEADER_JS.index("function switchTheme(theme)")]
        assert "btn.className = 'voice-gender-button ' + gender;" in block
        assert block.index("btn.className = 'voice-gender-button ' + gender;") < block.index("fetchWithCSRF('/set-voice-gender/' + gender")

    def test_single_microphone_and_audio_owner_guards(self):
        assert "window.isVoiceDialogActive" in RECORDING_JS
        assert "window.handleVoiceRecordButtonClick" in INIT_JS
        assert "window.isVoiceDialogActive" in TTS_JS
        assert "if (typeof isRecording !== 'undefined' && isRecording)" in VOICE_JS

    def test_opening_dialog_starts_listen_on_pause_immediately(self):
        open_block = VOICE_JS[VOICE_JS.index("function openVoiceDialog()"):VOICE_JS.index("function stopAllVoiceStreams()")]
        assert "startVadListening();" in open_block
        assert "voice_dialog_preparing" in open_block
        assert "startPttRecording" not in VOICE_JS
        assert "beginPttRecording" not in VOICE_JS
        assert "recorder.pause();" not in VOICE_JS
        assert "recorder.resume();" not in VOICE_JS

    def test_mobile_voice_message_hint_is_short(self):
        assert "Record and send to chat" in CHAT_HTML
        assert "Record and send to chat as before" not in CHAT_HTML

    def test_vad_recorder_is_armed_before_speech_onset(self):
        vad_start = VOICE_JS[VOICE_JS.index("async function startVadListening()"):VOICE_JS.index("function startVadPhrase()")]
        assert "armVadRecorder();" in vad_start
        assert "rotateVadArmedRecorder" in vad_start
        assert "VAD_ARM_ROTATE_MS" in VOICE_JS
        phrase = VOICE_JS[VOICE_JS.index("function startVadPhrase()"):VOICE_JS.index("function stopVadPhrase(")]
        assert "new MediaRecorder" not in phrase
        assert "voiceDialogVadRecording = true" in phrase
        resume = VOICE_JS[VOICE_JS.index("function resumeVadAfterTurn()"):VOICE_JS.index("function haltVadOnError()")]
        assert "armVadRecorder();" in resume

    def test_dialog_uses_ptt_vad_and_cleanup(self):
        assert "getUserMedia(voiceAudioConstraints())" in VOICE_JS
        assert "echoCancellation: true" in VOICE_JS
        assert "MediaRecorder" in VOICE_JS
        assert "createAnalyser()" in VOICE_JS
        assert "pagehide" in VOICE_JS
        assert "stopVadListening(true)" in VOICE_JS
        assert "stopVoiceTts()" in VOICE_JS
        assert "URL.revokeObjectURL" in VOICE_JS

    def test_voice_dialog_follows_prelude_requeue_and_handoff(self):
        assert "handleVoicePrelude" in VOICE_JS
        assert "voiceDialogHandoffPending" in VOICE_JS
        assert "result.status === 'queued' && result.request_id" in VOICE_JS
        assert "result.request_id" in VOICE_JS
        assert "voiceDialogHandoffPending && voiceDialogTurnComplete" in VOICE_JS
        assert "closeVoiceDialog(true)" in VOICE_JS
        assert "voice_prelude" in EVENTS_JS

    def test_sse_events_reach_voice_dialog_and_stages_localized(self):
        assert "flai-voice-event" in EVENTS_JS
        assert "case 'voice_stage'" in EVENTS_JS
        assert "addEventListener('flai-voice-event', onVoiceSseEvent)" in VOICE_JS
        for key in (
            "voice_dialog_idle",
            "voice_dialog_listening",
            "voice_dialog_transcribing",
            "voice_dialog_queued",
            "voice_dialog_thinking",
            "voice_dialog_speaking",
            "voice_dialog_stop_recording",
            "voice_dialog_interrupt",
        ):
            assert f"'{key}'" in CHAT_HTML

    def test_session_task_preview_transitions_close_or_hide_dialog(self):
        assert "window.closeVoiceDialog(true)" in SESSIONS_JS
        assert "window.closeVoiceDialog(true)" in TASKS_JS
        assert "window.closeVoiceDialog(true)" in DOCUMENTS_JS

    def test_js_files_are_english_only(self):
        assert not re.search(r"[А-Яа-яЁё]", VOICE_JS)

    def test_new_msgids_exist_in_both_catalogs(self):
        for lang in ("en", "ru"):
            po = (ROOT / f"translations/{lang}/LC_MESSAGES/messages.po").read_text(encoding="utf-8")
            for msgid in (
                "Voice dialog",
                "What should I do with the voice?",
                "Voice message",
                "Talk",
                "Stop recording",
                "Stop / Interrupt",
                "Listen on pause",
                "Voice dialog error",
            ):
                assert f'msgid "{msgid}"' in po
        ru = (ROOT / "translations/ru/LC_MESSAGES/messages.po").read_text(encoding="utf-8")
        assert 'msgstr "Голосовой диалог"' in ru
