"""The music task must not hold the answer while the card is reclaimed.

Measured 2026-12-01 on the reference card: restarting `flai-music` costs 9.2 s
(3.2 s of the docker command plus 6.0 s until the new process answers /health),
and that restart used to run in the task's `finally`, so every song arrived
9.2 s after the audio was ready.

The release now happens where the card is actually needed: the multimodal
preload that follows every task calls `ensure_vram_for()`, whose full-unload
branch restarts the music sidecar. These tests pin both halves of that chain,
because either one silently regressing restores the delay (a synchronous
restart) or leaks 5.5 GB into the next chat request (no restart at all).
"""

from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
QUEUE = ROOT / "app" / "queue.py"
RESOURCE = ROOT / "app" / "resource_manager.py"


def _music_task_source() -> str:
    source = QUEUE.read_text(encoding="utf-8")
    start = source.index("def _process_music_gen_task(")
    end = source.index("\n    def ", start + 10)
    return source[start:end]


def test_the_song_does_not_restart_the_sidecar_before_it_answers():
    body = _music_task_source()

    assert "restart_music_container()" not in body
    assert "finally:" not in body


def test_the_task_still_frees_the_llama_models_before_music_runs():
    """The card has to be empty before the sidecar loads 4.7 GB."""
    body = _music_task_source()

    # `_wait_for_vram` unloads the llama models itself and waits for an empty
    # `/running`; the separate unload call was the window the preload used.
    assert "self._wait_for_vram(" in body


def test_the_vram_gate_reclaims_the_sidecar_on_a_full_unload():
    """Without this the 5.5 GB stay resident and the next chat cannot load."""
    source = RESOURCE.read_text(encoding="utf-8")

    assert "def ensure_vram_for(" in source
    assert 'setting("MUSIC_URL", "")' in source
    assert "def release_music_vram(" in source


def test_the_preload_after_a_task_goes_through_the_gate():
    """`_cleanup_vram_after_task` is what runs the release in the background.

    `_get_model_for_task("music_gen")` returns multimodal, so the cleanup and
    its preload are reached after a song; the preload must keep calling
    `warm_up_chat_model`, which asks the gate for room.
    """
    source = QUEUE.read_text(encoding="utf-8")

    assert "def _cleanup_vram_after_task" in source
    assert "self._preload_chat_model_background()" in source
    assert "warm_up_chat_model(self.app" in source


def test_the_song_has_a_human_display_name():
    """The stored file is a UUID; the player and the download must not show it."""
    source = QUEUE.read_text(encoding="utf-8")
    body = source.split("def _process_music_gen_task(", 1)[1].split("\n    def ", 1)[0]

    assert 'file_name = f"music-{_datetime.now():%Y-%m-%d_%H-%M-%S}.' in body
    assert 'file_name = os.path.basename(result["path"])' not in body


def test_the_song_waits_for_an_empty_card_not_just_free_vram():
    """Measured 2026-12-02: a background chat preload took the card between the
    unload and /v1/init, init OOMed with 34 MiB free, and the answer was
    "Music generation failed"."""
    body = _music_task_source()

    assert "self._wait_for_vram(" in body
    assert 'ensure_vram_for("music"' not in body


def test_a_song_reloads_a_sidecar_that_was_unloaded_behind_our_back():
    """The card manager unloads over HTTP; the local `_loaded` flag must not lie.

    Measured 2026-12-03: a 60-second song started with llm_initialized=False and
    the sidecar answered "Music generation failed: Model not fully initialized",
    because `_loaded` still said loaded after `/v1/unload`.
    """
    source = (ROOT / "modules" / "music.py").read_text(encoding="utf-8")
    body = source.split("def ensure_loaded(", 1)[1].split("\n    def ", 1)[0]

    assert "def _weights_are_online(" in source
    assert "if self._loaded and self._weights_are_online():" in body
    assert 'info.get("models_loaded") or info.get("lm_loaded")' in source


def test_the_background_preload_cannot_evict_a_running_task():
    """A song was generating when the preload released the sidecar's weights.

    The preload now holds the GPU lock for the whole warm-up and skips when it is
    busy, so no task can start inside that window.
    """
    source = QUEUE.read_text(encoding="utf-8")
    body = source.split("def _preload_chat_model_background(", 1)[1].split("\n    def ", 1)[0]

    assert "if not self._gpu_lock.acquire(blocking=False):" in body
    assert "self._gpu_lock.release()" in body
    assert body.index("self._gpu_lock.acquire") < body.index("warm_up_chat_model(self.app")
