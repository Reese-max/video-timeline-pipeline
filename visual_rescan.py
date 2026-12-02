"""Extract a bounded, source-timed MP4 image receipt for manual inspection."""

import argparse
import hashlib
import json
import math
import subprocess
import tempfile
import time
from fractions import Fraction
from pathlib import Path

from pipeline import file_fingerprint, file_sha256, require_tool


POLICY = {"version": "visual-rescan/1", "max_seconds": 8, "max_frames": 8,
          "min_spacing_seconds": 1, "max_width": 1280, "max_height": 720, "process_timeout_seconds": 15}
LOCAL_MP4 = ["-protocol_whitelist", "file", "-format_whitelist", "mov", "-enable_drefs", "0"]


def rescan(source: Path, output: Path, revision: str,
           start: float | None, end: float | None) -> dict:
    receipt = {"status": "INSUFFICIENT", "reason": "missing_candidate", "policy": POLICY,
               "analysis_revision": revision, "modality": "visual", "frames": [], "provider_calls": 0}
    if start is None or end is None:
        return receipt
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
        return dict(receipt, reason="interval_out_of_bounds")
    start, end = Fraction(str(start)), Fraction(str(end))
    if (not 1 <= end - start <= POLICY["max_seconds"]
            or any((value * 1_000_000).denominator != 1 for value in (start, end))):
        return dict(receipt, reason="interval_out_of_bounds")
    receipt["candidate_seconds"] = [float(start), float(end)]
    if not revision.strip() or str(source).startswith(("\\\\", "//")) or source.suffix.lower() != ".mp4":
        return dict(receipt, reason="local_mp4_and_revision_required")

    def run(command):
        return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=True,
                              timeout=max(0.001, deadline - time.monotonic()), encoding="utf-8", errors="replace")

    try:
        if output.exists() or output.is_symlink():
            return dict(receipt, status="DEGRADED", reason="output_exists")
        source = source.resolve(strict=True)
        if not source.is_file() or str(source).startswith(("\\\\", "//")):
            return dict(receipt, reason="local_mp4_and_revision_required")
        fingerprint = file_fingerprint(source)
        receipt["source_sha256"] = file_sha256(source)
        deadline = time.monotonic() + POLICY["process_timeout_seconds"]
        probe = run([require_tool("ffprobe"), "-v", "error", *LOCAL_MP4, "-select_streams", "V:0",
                     "-show_entries", "stream=index,time_base", "-of", "json", str(source)])
        streams = json.loads(probe.stdout).get("streams", [])
        if not streams:
            return dict(receipt, reason="no_video_stream")
        receipt["stream_index"] = streams[0]["index"]
        time_base = streams[0]["time_base"]
        tick = Fraction(time_base)
        low, high = (format(float(value), ".6f") for value in (start, end))
        filters = (f"select='gte(t,{low})*lt(t,{high})*(isnan(prev_selected_t)+gte(t-prev_selected_t,1))',"
                   "scale='min(1280,iw)':'min(720,ih)':force_original_aspect_ratio=decrease")
        with tempfile.TemporaryDirectory(dir=output.parent) as staging:
            staged = Path(staging)
            result = run([require_tool("ffmpeg"), "-nostdin", "-loglevel", "info",
                          "-copyts", "-seek_timestamp", "1", "-ss", low,
                          "-t", format(float(end - start), ".6f"), *LOCAL_MP4, "-i", str(source),
                          "-map", "0:V:0", "-an", "-sn", "-dn", "-vf", filters, "-fps_mode", "passthrough",
                          "-frames:v", str(POLICY["max_frames"]), "-threads", "1", "-enc_time_base", "demux",
                          "-frame_pts", "true", str(staged / "frame-%d.png")])
            # image2 names each PNG with the packet PTS in the input stream's time base.
            frames_by_pts = sorted((int(path.stem.removeprefix("frame-")), path)
                                   for path in staged.glob("frame-*.png"))
            if not frames_by_pts:
                return dict(receipt, reason="empty_window")
            if (len(frames_by_pts) > POLICY["max_frames"] or tick <= 0
                    or not all(start <= pts * tick < end for pts, _ in frames_by_pts)):
                return dict(receipt, status="DEGRADED", reason="unverified_frame_times")
            if file_fingerprint(source) != fingerprint:
                return dict(receipt, status="DEGRADED", reason="source_changed")
            frames = [{"file": path.name, "pts": pts, "time_base": time_base,
                       "source_seconds": float(pts * tick), "sha256": file_sha256(path)}
                      for pts, path in frames_by_pts]
            version_line = result.stderr.splitlines()[0]
            if not version_line.startswith("ffmpeg version "):
                return dict(receipt, status="DEGRADED", reason="unverified_ffmpeg_version")
            ready = dict(receipt, status="EXTRACTED", reason="bounded_candidate", frames=frames, ffmpeg=version_line)
            ready["receipt_sha256"] = hashlib.sha256(json.dumps(ready, sort_keys=True).encode("utf-8")).hexdigest()
            (staged / "rescan.json").write_text(json.dumps(ready, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            if output.exists() or output.is_symlink():
                return dict(receipt, status="DEGRADED", reason="output_exists")
            staged.rename(output)
            return ready
    except subprocess.TimeoutExpired:
        return dict(receipt, status="DEGRADED", reason="timeout")
    except FileExistsError:
        return dict(receipt, status="DEGRADED", reason="output_exists")
    except (ArithmeticError, IndexError, KeyError, OSError, RuntimeError, ValueError, subprocess.CalledProcessError):
        return dict(receipt, status="DEGRADED", reason="local_extraction_failed")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path, help="new directory for PNGs and the receipt")
    parser.add_argument("--revision", required=True, help="source analysis revision to record")
    parser.add_argument("--start", type=float, help="inclusive seconds on the original MP4 PTS timeline")
    parser.add_argument("--end", type=float, help="exclusive seconds on the original MP4 PTS timeline")
    args = parser.parse_args()
    receipt = rescan(args.source, args.output, args.revision, args.start, args.end)
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 1 if receipt["status"] == "DEGRADED" else 0


if __name__ == "__main__":
    raise SystemExit(main())
