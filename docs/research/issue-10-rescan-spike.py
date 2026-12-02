"""Offline, synthetic controls for the Issue #10 research report."""

import argparse
import hashlib
import json
from fractions import Fraction
from pathlib import Path
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from pipeline import video_event_gaps


FPS = 5
POLICY = {"version": "offline-rescan/1", "min_seconds": 1, "max_seconds": 8,
          "max_frames": 8, "output_fps": 1, "max_extractions": 1,
          "timeout_seconds": 15, "provider_attempts": 0, "provider_usd": 0}
REVISION = "b561a7bc7c6d330a0fd005ea222237fdd9ecbf52"

# Authored fixture truth, injected candidate and injected extractor failures.
# Markers are colored blocks. The audio column is an authored transcript
# sidecar for controls. The generated MP4s are silent.
CASES = [
    # id, task, marker windows, candidate, audio, injected failure
    ("warning-2s", "visual", [(37, 39)], (34, 42), None, None),
    ("slide-number-5s", "visual", [(53, 58)], (51, 59), None, None),
    ("gesture-1s", "visual", [(14.4, 15.4)], (12, 20), None, None),
    ("half-open-endpoint", "visual", [(42, 44)], (34, 42), None, None),
    ("spoken-only", "audio", [], (34, 42), "10", None),
    ("contradiction", "visual", [(37, 39)], (34, 42), "10", None),
    ("long-ui-step", "visual", [(1507, 1509)], (1504, 1512), None, None),
    ("broad-summary", "broad", [(10, 11), (75, 77)], (34, 42), None, None),
    ("no-visual-answer", "visual", [], (34, 42), None, None),
    ("two-matching-events", "visual", [(37, 39), (69, 71)], (34, 42), None, None),
    ("wrong-nearby-event", "visual", [(47, 49)], (34, 42), None, None),
    ("ocr-readable-proxy", "visual", [(27, 29)], (24, 32), None, None),
    ("missing-candidate", "visual", [(37, 39)], None, None, None),
    ("oversized-candidate", "visual", [(37, 39)], (0, 120), None, None),
    ("extractor-timeout", "visual", [(37, 39)], (34, 42), None, "timeout"),
    ("extractor-error", "visual", [(37, 39)], (34, 42), None, "ffmpeg_error"),
]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False).encode("utf-8")


def run_ffmpeg(*args, timeout=60):
    return subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", *map(str, args)],
        capture_output=True, check=True, timeout=timeout,
    ).stdout.decode("ascii")


def generate(path, duration, windows):
    boxes = [
        "drawbox=x=8:y=8:w=48:h=32:color=red:t=fill:enable='gte(t,35)*lt(t,36)'"
    ]
    for start, end in windows:
        boxes.append(
            f"drawbox=x=8:y=8:w=48:h=32:color=lime:t=fill:enable='gte(t,{start})*lt(t,{end})'"
        )
    run_ffmpeg("-f", "lavfi", "-i", f"color=black:s=64x48:r={FPS}:d={duration}",
               "-vf", ",".join(boxes), "-c:v", "libx264", "-qp", 0, "-threads", 1,
               "-g", FPS * 2, "-fflags", "+bitexact", "-flags:v", "+bitexact", path)


def extract(path, start, end, stride, cap, timeout):
    cmd = [
        "-ss", start, "-t", end - start, "-i", path, "-map", "0:v:0", "-an",
        "-vf", f"select=not(mod(n\\,{stride * FPS})),format=rgb24",
        "-fps_mode", "passthrough", "-enc_time_base", f"1:{FPS}", "-threads", 1,
        "-frames:v", cap, "-f", "framehash", "-hash", "sha256", "-",
    ]
    rows = []
    for line in run_ffmpeg(*cmd, timeout=timeout).splitlines():
        if line.startswith("#tb "):
            time_base = Fraction(line.split()[-1])
        elif line and not line.startswith("#"):
            _, _, pts, _, size, frame_hash = map(str.strip, line.split(","))
            rows.append({"source_sec": float(start + int(pts) * time_base),
                         "rgb_sha256": frame_hash, "bytes": int(size)})
    return rows


def rescan(path, task, candidate, duration, baseline_sha, source_sha, ffmpeg, fault):
    manifest = {
        "source_sha256": source_sha, "analysis_revision": REVISION,
        "task_sha256": digest(encoded(task)), "baseline_sha256": baseline_sha,
        "candidate_sec": candidate, "selected_sec": None,
        "policy": POLICY, "ffmpeg": ffmpeg, "modality": "visual",
        "status": "INSUFFICIENT", "reason": "missing_candidate",
        "degraded": False, "frames": [],
    }
    if task["kind"] != "visual":
        return {**manifest, "status": "SKIPPED", "reason": task["kind"]}, 0
    if candidate is None:
        return manifest, 0
    start, end = candidate
    if not (0 <= start < end <= duration
            and POLICY["min_seconds"] <= end - start <= POLICY["max_seconds"]):
        return {**manifest, "reason": "interval_out_of_bounds"}, 0
    manifest["selected_sec"] = candidate
    try:
        if fault == "timeout":
            raise subprocess.TimeoutExpired("injected extractor", POLICY["timeout_seconds"])
        if fault == "ffmpeg_error":
            raise subprocess.CalledProcessError(1, "injected extractor")
        frames = extract(path, start, end, POLICY["output_fps"], POLICY["max_frames"],
                         POLICY["timeout_seconds"])
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
        return {**manifest, "status": "FAILED", "reason": type(exc).__name__,
                "degraded": True}, 1
    for frame in frames:
        identity = [source_sha, REVISION, "visual", frame["source_sec"], frame["rgb_sha256"]]
        frame["evidence_id"] = digest(encoded(identity))
    assert len(frames) <= POLICY["max_frames"]
    assert all(start <= row["source_sec"] < end for row in frames)
    return {**manifest, "status": "EXTRACTED" if frames else "INSUFFICIENT",
            "reason": "time_candidate" if frames else "empty", "frames": frames}, 1


def measure(case, root, ffmpeg, target_hash):
    name, kind, windows, candidate, audio, fault = case
    task = {"id": name, "kind": kind}
    duration = 1800 if name == "long-ui-step" else 120
    path = root / f"{name}.mp4"
    generate(path, duration, windows)
    source_sha = digest(path.read_bytes())

    # Hypothetical well-spaced, generic scene observations without the target.
    # These are inputs to the real current gap predicate, never model output.
    baseline_path = root / f"{name}.mock-baseline.json"
    baseline = [{"timestamp": sec, "timestamp_reliable": True, "label": "generic"}
                for sec in range(0, duration, 25)]
    baseline_path.write_bytes(encoded(baseline))
    baseline_sha = digest(baseline_path.read_bytes())
    dense = extract(path, 0, duration, 1, duration, 30)
    assert len(dense) == duration
    dense_hashes = {row["source_sec"]: row["rgb_sha256"] for row in dense}
    legacy = [row for row in dense if row["source_sec"] % 30 == 0]

    start = time.perf_counter()
    args = (path, task, candidate, duration, baseline_sha, source_sha, ffmpeg, fault)
    manifest, attempts = rescan(*args)
    elapsed_ms = round((time.perf_counter() - start) * 1000, 3)
    repeated, repeat_attempts = rescan(*args)
    assert encoded(manifest) == encoded(repeated) and attempts == repeat_attempts, name
    assert digest(baseline_path.read_bytes()) == baseline_sha, name
    frames = manifest["frames"]
    assert all(dense_hashes[row["source_sec"]] == row["rgb_sha256"] for row in frames), name
    if frames:
        assert len(frames) == candidate[1] - candidate[0], name

    def score(rows):
        stamps = [row["source_sec"] for row in rows if row["rgb_sha256"] == target_hash]
        hit = [any(a <= sec < b for sec in stamps) for a, b in windows]
        false_support = [sec for sec in stamps if not any(a <= sec < b for a, b in windows)]
        return {"marker_timestamps": stamps, "windows_hit": sum(hit),
                "false_support": false_support, "frame_count": len(rows)}

    dense_score = score(dense)
    local_score = score(frames)
    assert dense_score["windows_hit"] == len(windows) and not dense_score["false_support"], name
    assert not local_score["false_support"], name
    expected_hits = int(name in {"warning-2s", "slide-number-5s", "gesture-1s", "contradiction",
                                 "long-ui-step", "two-matching-events", "ocr-readable-proxy"})
    assert local_score["windows_hit"] == expected_hits, name
    gaps = video_event_gaps(baseline, duration)
    assert not gaps, name
    omitted = [row for row in baseline if row["timestamp"] != 25]
    assert video_event_gaps(omitted, duration) == [(0, 50)], name
    return {
        "task": task, "duration_sec": duration, "authored_visual_windows_sec": windows,
        "authored_transcript": audio,
        "visual_label_for_contradiction_marker": "12" if name == "contradiction" else None,
        "mock_baseline": baseline,
        "current_gap_predicate": {"original": gaps, "drop_25s_event": [(0, 50)]},
        "legacy_30s_control": score(legacy), "dense_1fps_control": dense_score,
        "local_marker_score": local_score, "local_attempts": attempts, "local_ms": elapsed_ms,
        "local_answer_status": ("DEGRADED" if manifest["degraded"] else
                                "MARKER_PRESENT" if local_score["windows_hit"] else
                                "BASELINE_ONLY" if manifest["status"] == "SKIPPED" else "INSUFFICIENT"),
        "decoded_frame_matches": len(frames), "baseline_sha256_after": baseline_sha,
        "repeat_manifest_sha256": digest(encoded(repeated)), "manifest": manifest,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("work_dir", type=Path, help="new directory for generated inputs")
    args = parser.parse_args()
    args.work_dir.mkdir()
    ffmpeg = subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0]
    marker = args.work_dir / "marker-calibration.mp4"
    generate(marker, 4, [(0, 4)])
    target_hash = extract(marker, 0, 1, 1, 1, 10)[0]["rgb_sha256"]
    rows = [measure(case, args.work_dir, ffmpeg, target_hash) for case in CASES]
    visual = [row for row in rows if row["task"]["kind"] == "visual"]
    assert len(visual) == 14
    assert sum(row["local_marker_score"]["windows_hit"] for row in visual) == 7
    assert all(row["local_attempts"] == 0 for row in rows if row["manifest"]["status"] in
               {"SKIPPED", "INSUFFICIENT"})
    print(json.dumps({
        "protocol": POLICY["version"], "python": sys.version.split()[0], "ffmpeg": ffmpeg,
        "pipeline_sha256": digest((ROOT / "pipeline.py").read_bytes()),
        "calibration_rgb_sha256": target_hash, "case_count": len(rows),
        "real_provider_calls": 0, "external_cost_usd": 0,
        "current_pipeline_semantic_metrics": None, "cases": rows,
    }, indent=2))


if __name__ == "__main__":
    main()
