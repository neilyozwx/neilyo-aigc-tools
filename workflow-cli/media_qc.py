#!/usr/bin/env python3
# Copyright 2026 Neilyo (@neilyozwx) <https://github.com/neilyozwx/neilyo-aigc-tools>
# SPDX-License-Identifier: Apache-2.0
# Free for personal & commercial use — attribution to Neilyo (@neilyozwx) required (see NOTICE).
"""Media delivery QC inspector for AIGC video and storyboard assets.

Detects real historical failure modes from 2026 production:
- Non-standard resolution drift (e.g. 3844x2160 +4px vs UHD 3840x2160, 1673x940 vs 1920x1080)
- Missing audio tracks or non-yuv420p pixel formats
- Black frames (ffmpeg blackdetect, with --deep)
- Silence gaps and ending 5s loudness drop (ffmpeg silencedetect + volumedetect, with --deep)
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from PIL import Image

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

PRESETS = {
    "uhd-4k": {"video_size": (3840, 2160), "image_size": (1920, 1080), "ratio": 16 / 9},
    "fhd-1080p": {"video_size": (1920, 1080), "image_size": (1920, 1080), "ratio": 16 / 9},
    "standard-16x9": {"video_size": None, "image_size": None, "ratio": 16 / 9},
}


def find_bin(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for candidate in (Path.home() / ".local" / "bin" / name, Path("/opt/homebrew/bin") / name, Path("/usr/local/bin") / name):
        if candidate.is_file():
            return str(candidate)
    return None


def parse_mean_volume(stderr: str) -> float | None:
    m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", stderr)
    return float(m.group(1)) if m else None


def inspect_image(path: Path, preset: dict[str, Any]) -> dict[str, Any]:
    issues: list[dict[str, str]] = []
    with Image.open(path) as im:
        w, h = im.size
        mode = im.mode
    expected = preset.get("image_size")
    ratio = w / h if h else 0.0
    if expected and (w, h) != expected:
        dw, dh = w - expected[0], h - expected[1]
        issues.append({"severity": "WARN", "code": "RESOLUTION_DRIFT", "message": f"Actual {w}x{h} vs preset {expected[0]}x{expected[1]} (delta {dw:+d}x{dh:+d}px)"})
    elif preset.get("ratio") and abs(ratio - preset["ratio"]) > 0.02:
        issues.append({"severity": "WARN", "code": "ASPECT_RATIO_DRIFT", "message": f"Aspect ratio {ratio:.3f} deviates from 16:9 ({preset['ratio']:.3f})"})
    if w % 2 != 0 or h % 2 != 0:
        issues.append({"severity": "WARN", "code": "ODD_DIMENSIONS", "message": f"Odd pixel dimension {w}x{h} may break H.264 encoders"})
    status = "FAIL" if any(i["severity"] == "FAIL" for i in issues) else ("WARN" if issues else "PASS")
    return {
        "file": str(path),
        "kind": "image",
        "size": f"{w}x{h}",
        "mode": mode,
        "status": status,
        "issues": issues,
    }


def inspect_video(path: Path, preset: dict[str, Any], deep: bool = False, drop_threshold_db: float = 8.0) -> dict[str, Any]:
    ffprobe = find_bin("ffprobe")
    if not ffprobe:
        return {"file": str(path), "kind": "video", "status": "FAIL", "issues": [{"severity": "FAIL", "code": "NO_FFPROBE", "message": "ffprobe not found"}]}

    cmd = [ffprobe, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        return {"file": str(path), "kind": "video", "status": "FAIL", "issues": [{"severity": "FAIL", "code": "FFPROBE_ERROR", "message": proc.stderr.strip()[:240]}]}

    meta = json.loads(proc.stdout)
    streams = meta.get("streams", [])
    fmt = meta.get("format", {})
    vstream = next((s for s in streams if s.get("codec_type") == "video"), None)
    astream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration = float(fmt.get("duration") or 0.0)
    issues: list[dict[str, str]] = []
    details: dict[str, Any] = {"duration_s": round(duration, 3), "size_mb": round(path.stat().st_size / 1024 / 1024, 2)}

    if not vstream:
        issues.append({"severity": "FAIL", "code": "NO_VIDEO_STREAM", "message": "No video stream found"})
        return {"file": str(path), "kind": "video", "status": "FAIL", "details": details, "issues": issues}

    w = int(vstream.get("width") or 0)
    h = int(vstream.get("height") or 0)
    pix_fmt = vstream.get("pix_fmt", "")
    r_fps = vstream.get("r_frame_rate", "0/1")
    details.update({"size": f"{w}x{h}", "codec": vstream.get("codec_name"), "pix_fmt": pix_fmt, "fps": r_fps})

    expected = preset.get("video_size")
    if expected and (w, h) != expected:
        dw, dh = w - expected[0], h - expected[1]
        issues.append({"severity": "WARN", "code": "RESOLUTION_DRIFT", "message": f"Actual {w}x{h} vs preset {expected[0]}x{expected[1]} (delta {dw:+d}x{dh:+d}px)"})
    elif h and abs((w / h) - 16 / 9) > 0.02:
        issues.append({"severity": "WARN", "code": "ASPECT_RATIO_DRIFT", "message": f"Aspect ratio {w/h:.3f} deviates from 16:9"})
    if pix_fmt and pix_fmt != "yuv420p":
        issues.append({"severity": "WARN", "code": "PIX_FMT_COMPAT", "message": f"pix_fmt={pix_fmt} (recommend yuv420p for cross-platform playback)"})

    if not astream:
        issues.append({"severity": "FAIL", "code": "NO_AUDIO_STREAM", "message": "No audio stream present"})
    else:
        details.update({"audio_codec": astream.get("codec_name"), "audio_sample_rate": astream.get("sample_rate"), "audio_channels": astream.get("channels")})

    if deep:
        ffmpeg = find_bin("ffmpeg")
        if not ffmpeg:
            issues.append({"severity": "WARN", "code": "NO_FFMPEG", "message": "ffmpeg not found; skipped deep checks"})
        else:
            # 1) Black frame detection
            bd = subprocess.run(
                [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-vf", "blackdetect=d=0.3:pix_th=0.05", "-an", "-f", "null", "-"],
                capture_output=True, text=True,
            )
            blacks = re.findall(r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)", bd.stderr)
            details["black_segments"] = [{"start": float(s), "end": float(e), "duration": float(d)} for s, e, d in blacks]
            if blacks:
                issues.append({"severity": "FAIL", "code": "BLACK_FRAMES", "message": f"Detected {len(blacks)} black segment(s), first at {blacks[0][0]}s ({blacks[0][2]}s)"})

            if astream:
                # 2) Silence detection
                sd = subprocess.run(
                    [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-af", "silencedetect=noise=-40dB:d=1.5", "-vn", "-f", "null", "-"],
                    capture_output=True, text=True,
                )
                sil_starts = re.findall(r"silence_duration:\s*([\d.]+)", sd.stderr)
                details["silence_gaps_over_1_5s"] = len(sil_starts)
                if sil_starts:
                    issues.append({"severity": "WARN", "code": "SILENCE_GAP", "message": f"Detected {len(sil_starts)} silence gap(s) >= 1.5s below -40dB"})

                # 3) Full vs trailing 5s loudness check (catches muffled/dropped endings like EP03 V3)
                vd_full = subprocess.run(
                    [ffmpeg, "-hide_banner", "-nostats", "-i", str(path), "-af", "volumedetect", "-vn", "-f", "null", "-"],
                    capture_output=True, text=True,
                )
                full_mean = parse_mean_volume(vd_full.stderr)
                details["mean_volume_db"] = full_mean
                if duration > 6.0 and full_mean is not None:
                    vd_tail = subprocess.run(
                        [ffmpeg, "-hide_banner", "-nostats", "-ss", f"{max(0.0, duration - 5.0):.3f}", "-i", str(path), "-af", "volumedetect", "-vn", "-f", "null", "-"],
                        capture_output=True, text=True,
                    )
                    tail_mean = parse_mean_volume(vd_tail.stderr)
                    details["tail_5s_mean_volume_db"] = tail_mean
                    if tail_mean is not None and (full_mean - tail_mean) > drop_threshold_db and tail_mean > -70.0:
                        issues.append({
                            "severity": "WARN",
                            "code": "ENDING_LOUDNESS_DROP",
                            "message": f"Last 5s mean volume ({tail_mean:.1f} dB) drops {full_mean - tail_mean:.1f} dB below full average ({full_mean:.1f} dB)",
                        })

    status = "FAIL" if any(i["severity"] == "FAIL" for i in issues) else ("WARN" if issues else "PASS")
    return {"file": str(path), "kind": "video", "size": details.get("size"), "status": status, "details": details, "issues": issues}


def format_markdown(summary: dict[str, Any]) -> str:
    lines = [
        "# 媒体交付硬核质检报告",
        "",
        f"- 质检预设：`{summary['preset']}` | 深度检测：`{summary['deep']}`",
        f"- 检查总数：`{summary['total']}` | PASS：`{summary['counts']['PASS']}` | WARN：`{summary['counts']['WARN']}` | FAIL：`{summary['counts']['FAIL']}`",
        "",
        "| 文件 | 类型 | 尺寸 | 状态 | 检出项 |",
        "| :--- | :---: | :---: | :---: | :--- |",
    ]
    for item in summary["results"]:
        name = Path(item["file"]).name
        iss = "；".join(f"[{i['severity']}] {i['code']}: {i['message']}" for i in item["issues"]) or "零异常"
        lines.append(f"| `{name}` | {item['kind']} | `{item.get('size', '-')}` | **{item['status']}** | {iss} |")
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser(description="Media delivery QC inspector (resolution drift, black frames, audio/ending loudness)")
    p.add_argument("target", help="Video/image file or directory to inspect")
    p.add_argument("--preset", choices=sorted(PRESETS.keys()), default="standard-16x9", help="Resolution preset")
    p.add_argument("--deep", action="store_true", help="Run ffmpeg blackdetect, silencedetect, and trailing 5s loudness drop checks")
    p.add_argument("--drop-threshold", type=float, default=8.0, help="Ending 5s loudness drop warning threshold in dB (default: 8.0)")
    p.add_argument("--report", default="", help="Optional output report path (.md or .json)")
    p.add_argument("--strict", action="store_true", help="Exit non-zero on WARN as well as FAIL")
    args = p.parse_args()

    target = Path(args.target)
    if not target.exists():
        print(f"Error: target not found: {target}", file=sys.stderr)
        return 2

    files: list[Path] = []
    if target.is_file():
        files = [target]
    else:
        for fp in sorted(target.rglob("*")):
            if fp.is_file() and fp.suffix.lower() in (VIDEO_EXTS | IMAGE_EXTS):
                files.append(fp)

    preset = PRESETS[args.preset]
    results = []
    for fp in files:
        ext = fp.suffix.lower()
        if ext in VIDEO_EXTS:
            results.append(inspect_video(fp, preset, deep=args.deep, drop_threshold_db=args.drop_threshold))
        elif ext in IMAGE_EXTS:
            results.append(inspect_image(fp, preset))

    counts = {"PASS": 0, "WARN": 0, "FAIL": 0}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    summary = {"preset": args.preset, "deep": args.deep, "total": len(results), "counts": counts, "results": results}

    if args.report:
        rp = Path(args.report)
        rp.parent.mkdir(parents=True, exist_ok=True)
        if rp.suffix.lower() == ".json":
            rp.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        else:
            rp.write_text(format_markdown(summary), encoding="utf-8")

    print(f"[media_qc] preset={args.preset} deep={args.deep} total={len(results)} PASS={counts['PASS']} WARN={counts['WARN']} FAIL={counts['FAIL']}")
    for r in results:
        print(f"  [{r['status']}] {Path(r['file']).name} ({r.get('size', '-')})")
        for iss in r["issues"]:
            print(f"      - {iss['severity']} {iss['code']}: {iss['message']}")

    if counts["FAIL"] > 0 or (args.strict and counts["WARN"] > 0):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
