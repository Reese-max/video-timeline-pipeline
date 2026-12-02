import shutil
import subprocess
from fractions import Fraction
from pathlib import Path
from unittest import mock

import pytest

import cut_frame_map
import visual_rescan
from pipeline import file_sha256


VIDEO = Path(__file__).parent / "fixtures/cutspec/vfr_30.mp4"


def test_rescan_stops_without_a_bounded_candidate(tmp_path):
    for start, end in [(None, None), (0, None), (0, 9), (-1, 1), (float("nan"), 2)]:
        with mock.patch.object(visual_rescan.subprocess, "run") as run:
            result = visual_rescan.rescan(VIDEO, tmp_path / "unused", "revision-1", start, end)
        assert result["status"] == "INSUFFICIENT"
        run.assert_not_called()
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                    reason="FFmpeg and FFprobe are required")
def test_rescan_receipt_binds_real_vfr_pts_and_png(tmp_path):
    before = file_sha256(VIDEO)
    reference = cut_frame_map.decoded_map(VIDEO)
    first = visual_rescan.rescan(VIDEO, tmp_path / "first", "revision-1", 0.17, 2.17)
    assert first == visual_rescan.rescan(VIDEO, tmp_path / "again", "revision-1", 0.17, 2.17)
    assert first["status"] == "EXTRACTED", first
    assert first["source_sha256"] == file_sha256(VIDEO) == before
    assert len(first["frames"]) == 2
    for frame in first["frames"]:
        assert frame["pts"] in reference["boundaryPts"][:-1]
        assert frame["time_base"] == reference["timeBase"]
        assert Fraction("0.17") <= frame["pts"] * Fraction(frame["time_base"]) < Fraction("2.17")
        assert file_sha256(tmp_path / "first" / frame["file"]) == frame["sha256"]


def test_rescan_timeout_does_not_publish_images(tmp_path):
    probe = subprocess.CompletedProcess([], 0, stdout='{"streams":[{"index":0,"time_base":"1/15360"}]}', stderr="")
    timeout = subprocess.TimeoutExpired("ffmpeg", 15)
    with mock.patch.object(visual_rescan.subprocess, "run", side_effect=[probe, timeout]):
        result = visual_rescan.rescan(VIDEO, tmp_path / "unused", "revision-1", 0, 2)
    assert result["status"] == "DEGRADED"
    assert result["reason"] == "timeout"
    assert result["frames"] == []
    assert list(tmp_path.iterdir()) == []


def test_rescan_receipt_write_failure_leaves_no_published_directory(tmp_path):
    def run(command, **_kwargs):
        if command[0] == "ffprobe":
            return subprocess.CompletedProcess(command, 0, stdout='{"streams":[{"index":0,"time_base":"1/100"}]}')
        Path(command[-1].replace("%d", "100")).write_bytes(b"frame")
        return subprocess.CompletedProcess(command, 0, stderr="ffmpeg version fixture")

    with mock.patch.object(visual_rescan, "require_tool", side_effect=lambda tool: tool), \
         mock.patch.object(visual_rescan.subprocess, "run", side_effect=run), \
         mock.patch.object(Path, "write_text", side_effect=OSError("cannot write receipt")):
        result = visual_rescan.rescan(VIDEO, tmp_path / "unused", "revision-1", 0, 2)
    assert result["status"] == "DEGRADED"
    assert list(tmp_path.iterdir()) == []
