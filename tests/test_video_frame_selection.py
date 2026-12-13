# tests/test_video_frame_selection.py
"""Frame moments for the hybrid video path: one per scene, never fewer than asked.

Pure functions only: no ffmpeg, no Flask app, no database.
"""

from unittest.mock import patch

from app.video_frames import scene_cuts, select_frame_times


def test_no_cuts_returns_the_equidistant_midpoints():
    assert select_frame_times(100.0, [], 4) == [12.5, 37.5, 62.5, 87.5]


def test_a_clip_with_fewer_scenes_than_frames_falls_back():
    # Two scenes, four stills: the old behaviour is the only honest answer.
    assert select_frame_times(100.0, [50.0], 4) == [12.5, 37.5, 62.5, 87.5]


def test_each_bucket_takes_its_own_scene():
    cuts = [10.0 * index for index in range(1, 8)]  # 8 scenes of 10 s
    moments = select_frame_times(80.0, cuts, 8)
    assert len(moments) == 8
    assert moments == sorted(moments)
    scenes = [0.0, *cuts, 80.0]
    picked = {index for index in range(8) for value in moments if scenes[index] < value < scenes[index + 1]}
    assert len(picked) == 8


def test_clustered_cuts_still_give_distinct_scenes():
    # One long shot spans every bucket, a few slivers sit at the start: the stills
    # must come from three different scenes, never twice from the long one.
    moments = select_frame_times(120.0, [5.0, 10.0], 3)
    assert len(moments) == 3
    assert len(set(moments)) == 3
    assert all(0 < value < 120.0 for value in moments)


def test_cuts_at_the_edges_and_slivers_are_ignored():
    moments = select_frame_times(100.0, [0.0, 0.05, 100.0, 99.98], 4)
    assert moments == [12.5, 37.5, 62.5, 87.5]
    # 10.1 and 10.15 are closer than MIN_SCENE_S to 10.0 and merge into one cut.
    assert select_frame_times(100.0, [10.0, 10.1, 10.15, 50.0], 2) == [30.0, 75.0]


def test_count_is_always_honoured():
    for count in range(1, 9):
        moments = select_frame_times(560.2, [index * 8.0 for index in range(1, 70)], count)
        assert len(moments) == count, count
        assert moments == sorted(moments), count
        assert all(0 < value < 560.2 for value in moments), count
        assert len(set(moments)) == count, count


def test_a_single_frame_sits_in_the_longest_scene():
    moments = select_frame_times(100.0, [30.0, 40.0], 1)
    assert moments == [70.0]


def test_selection_is_deterministic():
    cuts = [17.5, 42.0, 91.25, 130.0]
    assert select_frame_times(200.0, cuts, 5) == select_frame_times(200.0, cuts, 5)


def test_no_duration_means_no_frames():
    assert select_frame_times(0.0, [10.0], 4) == []


def test_a_missing_ffmpeg_is_not_a_failure():
    with patch("app.video_frames.subprocess.run", side_effect=FileNotFoundError):
        assert scene_cuts("/any/clip.mp4") == []
