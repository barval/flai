# app/video_frames.py
"""Where the stills of a clip come from.

The hybrid video path used to take the midpoint of each equal segment, so a cut
that had just started a new scene was missed while a close-up and an empty
landscape could take two of four frames. Measured 2026-12-14 on a 560 s cartoon:
eight scene-aware stills covered eight distinct scenes, while the equidistant set
spent half its frames on a face and a snowfield.

The count is fixed by the caller (``VIDEO_FRAMES_COUNT``); scenes only decide
*where* the frames are taken. A clip with fewer scenes than frames falls back to
the equidistant midpoints, so the path never returns fewer stills than asked.
"""

from __future__ import annotations

import re
import subprocess

# ffmpeg's scene score at which a frame is treated as a hard cut. Measured on the
# reference cartoon: 0.3 gives 91 cuts on a 560 s montage, 0.4 gives 70, and both
# separate the shots the eye separates; 0.5 merges scenes that do differ.
SCENE_THRESHOLD = 0.35
# A cut closer than this to the clip's edge is not a scene boundary.
EDGE_MARGIN_S = 0.15
# A sliver shorter than this is a flash, not a scene: merging it keeps a frame
# budget from being spent on a two-frame transition.
MIN_SCENE_S = 0.2
SCENE_SCAN_TIMEOUT_S = 20

_PTS_TIME = re.compile(r"pts_time:([0-9.]+)")


def scene_cuts(path: str, timeout_s: int = SCENE_SCAN_TIMEOUT_S) -> list[float]:
    """Timestamps of hard cuts, or an empty list when the scan cannot run.

    ffmpeg decodes the whole clip for this, which is cheap relative to the answer:
    measured 0.6 s for a 9-minute clip and 0.5 s for 60 s of 1080p. A missing
    binary, a timeout and a broken container all degrade to equidistant stills.
    """
    try:
        result = subprocess.run(
            [
                "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "info",
                "-i", path, "-an", "-sn",
                "-vf", f"scale=320:-2,select='gt(scene,{SCENE_THRESHOLD})',showinfo",
                "-f", "null", "-",
            ],
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    return [float(value) for value in _PTS_TIME.findall(result.stderr or "")]


def select_frame_times(duration: float, cut_times: list[float] | None, count: int) -> list[float]:
    """``count`` moments to grab, one per scene when the clip has that many.

    The timeline is split into ``count`` equal buckets and each bucket contributes
    the middle of the scene it overlaps most, skipping scenes already used. That
    keeps the spread over the whole clip and makes every still a different shot.
    When there are fewer scenes than frames the equidistant midpoints are returned
    unchanged, which is what the path did before scene detection existed.
    """
    count = max(1, int(count))
    if duration <= 0:
        return []

    edges = [0.0]
    for cut in sorted({round(float(value), 3) for value in (cut_times or [])}):
        if EDGE_MARGIN_S < cut < duration - EDGE_MARGIN_S and cut - edges[-1] >= MIN_SCENE_S:
            edges.append(cut)
    edges.append(duration)
    scenes = [(edges[index], edges[index + 1]) for index in range(len(edges) - 1)]

    if len(scenes) < count:
        return [duration * (index + 0.5) / count for index in range(count)]

    width = duration / count
    used: set[int] = set()
    moments: list[float] = []
    for bucket in range(count):
        low, high = bucket * width, (bucket + 1) * width
        best: tuple[float, int, float] | None = None
        for scene_index, (start, end) in enumerate(scenes):
            if scene_index in used:
                continue
            overlap = min(end, high) - max(start, low)
            if overlap <= 0:
                continue
            if best is None or overlap > best[0]:
                best = (overlap, scene_index, (max(start, low) + min(end, high)) / 2)
        if best is None:
            # Every scene this bucket touches is already used (a long shot falls
            # across two buckets): take the nearest unused scene instead.
            distance, scene_index, start_end = min(
                (abs((start + end) / 2 - (low + high) / 2), index, (start, end))
                for index, (start, end) in enumerate(scenes)
                if index not in used
            )
            best = (distance, scene_index, (start_end[0] + start_end[1]) / 2)
        used.add(best[1])
        moments.append(best[2])
    return sorted(moments)
