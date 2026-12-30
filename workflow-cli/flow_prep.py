#!/usr/bin/env python3
# Copyright 2026 Neilyo (@neilyozwx) <https://github.com/neilyozwx/neilyo-aigc-tools>
# SPDX-License-Identifier: Apache-2.0
# Free for personal & commercial use — attribution to Neilyo (@neilyozwx) required (see NOTICE).
"""Google Flow Ingredient cutter & 16:9 integer resolution normalizer.

Subcommands:
  grid2x2    Auto-detect white/uniform center gutter lines and slice 2x2 scene sheet into 4 clean images.
  views      Segment white-background 3VIEW/4VIEW character sheets into individual single-character crops.
  normalize  Normalize image(s) to strict integer resolutions (e.g. 1920x1080 or 3840x2160).
"""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata
from pathlib import Path
from typing import Iterable

from PIL import Image, ImageOps

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def parse_size(size_str: str) -> tuple[int, int]:
    parts = size_str.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"Invalid size '{size_str}', expected WxH (e.g. 1920x1080)")
    w, h = int(parts[0]), int(parts[1])
    if w <= 0 or h <= 0:
        raise ValueError("Width and height must be positive integers")
    return w, h


def fit_to_size(img: Image.Image, target: tuple[int, int], mode: str = "pad", bg: tuple[int, int, int] = (255, 255, 255)) -> Image.Image:
    tw, th = target
    if img.size == (tw, th):
        return img.copy()
    work = img.convert("RGB") if mode == "pad" and img.mode in ("RGBA", "LA", "P") else img
    if mode == "crop":
        return ImageOps.fit(work, (tw, th), method=Image.Resampling.LANCZOS)
    # mode == "pad": preserve full aspect ratio without cropping any character/scene detail
    scale = min(tw / work.width, th / work.height)
    nw = max(1, round(work.width * scale))
    nh = max(1, round(work.height * scale))
    resized = work.resize((nw, nh), Image.Resampling.LANCZOS)
    if work.mode == "RGBA":
        canvas = Image.new("RGBA", (tw, th), (*bg, 255))
        canvas.paste(resized, ((tw - nw) // 2, (th - nh) // 2), resized)
        return canvas.convert("RGB")
    canvas = Image.new("RGB", (tw, th), bg)
    canvas.paste(resized.convert("RGB"), ((tw - nw) // 2, (th - nh) // 2))
    return canvas


def detect_gutter_span(gray_img: Image.Image, axis: str, white_thresh: int = 242) -> tuple[int, int]:
    """Return (start, end) pixel indices of the center white/light divider band."""
    w, h = gray_img.size
    pixels = gray_img.load()
    if axis == "vertical":
        lo, hi = int(w * 0.46), int(w * 0.54)
        sample_ys = range(0, h, max(1, h // 120))
        scores = [sum(1 for y in sample_ys if pixels[x, y] >= white_thresh) / len(sample_ys) for x in range(lo, hi)]
        mid = w // 2
    else:
        lo, hi = int(h * 0.46), int(h * 0.54)
        sample_xs = range(0, w, max(1, w // 120))
        scores = [sum(1 for x in sample_xs if pixels[x, y] >= white_thresh) / len(sample_xs) for y in range(lo, hi)]
        mid = h // 2

    best_score = max(scores) if scores else 0.0
    if best_score < 0.72:
        return mid, mid

    # Find contiguous band >= max(0.70, best_score - 0.15) closest to center
    cutoff = max(0.70, best_score - 0.15)
    bands: list[tuple[int, int]] = []
    start = None
    for i, sc in enumerate(scores):
        if sc >= cutoff and start is None:
            start = lo + i
        elif sc < cutoff and start is not None:
            bands.append((start, lo + i - 1))
            start = None
    if start is not None:
        bands.append((start, hi - 1))
    if not bands:
        return mid, mid
    best = min(bands, key=lambda b: abs(((b[0] + b[1]) / 2.0) - mid))
    return best[0], best[1] + 1


def cmd_grid2x2(args: argparse.Namespace) -> dict:
    src = Path(args.input)
    out_dir = Path(args.output)
    target = parse_size(args.target_size) if args.target_size else None

    with Image.open(src) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        gray = rgb.convert("L")
        if args.trim_gutter:
            x0, x1 = detect_gutter_span(gray, "vertical", args.white_threshold)
            y0, y1 = detect_gutter_span(gray, "horizontal", args.white_threshold)
        else:
            x0 = x1 = w // 2
            y0 = y1 = h // 2

        boxes = [
            ("01_TL_wide", (0, 0, x0, y0)),
            ("02_TR_mid_wide", (x1, 0, w, y0)),
            ("03_BL_medium", (0, y1, x0, h)),
            ("04_BR_closeup", (x1, y1, w, h)),
        ]

        outputs = []
        if not args.dry_run:
            out_dir.mkdir(parents=True, exist_ok=True)
        for name, box in boxes:
            crop = rgb.crop(box)
            final = fit_to_size(crop, target, mode=args.mode) if target else crop
            dest = out_dir / f"{nfc(src.stem)}_{name}.png"
            if not args.dry_run:
                final.save(dest, format="PNG")
            outputs.append({"name": name, "crop_box": list(box), "crop_size": list(crop.size), "final_size": list(final.size), "path": str(dest)})

    return {
        "command": "grid2x2",
        "source": str(src),
        "source_size": [w, h],
        "gutter_x": [x0, x1],
        "gutter_y": [y0, y1],
        "dry_run": bool(args.dry_run),
        "outputs": outputs,
    }


def _find_segments(active: list[bool], min_width: int, merge_gap: int) -> list[tuple[int, int]]:
    segs: list[tuple[int, int]] = []
    start = None
    for idx, flag in enumerate(active):
        if flag and start is None:
            start = idx
        elif not flag and start is not None:
            segs.append((start, idx))
            start = None
    if start is not None:
        segs.append((start, len(active)))

    # Merge tiny internal gaps (e.g. gap between arms and torso or twin-tails)
    merged: list[tuple[int, int]] = []
    for s, e in segs:
        if merged and s - merged[-1][1] <= merge_gap:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return [(s, e) for s, e in merged if (e - s) >= min_width]


def _detect_view_segments(gray: Image.Image, bg_thresh: int) -> list[tuple[int, int]]:
    """Segment multi-view character sheet via ink-density profile (handles soft floor shadows)."""
    w, h = gray.size
    px = gray.load()
    y_lo, y_hi = int(h * 0.04), int(h * 0.94)
    ys = range(y_lo, y_hi, 3)
    inv_y = 1.0 / max(1, len(ys))
    ink_thresh = min(bg_thresh, 232)

    raw_density = [sum(1 for y in ys if px[x, y] < ink_thresh) * inv_y for x in range(w)]
    # Smooth density with window=11 to ignore single-pixel noise/hat brim tips
    win = max(5, min(21, w // 120))
    half = win // 2
    smooth = []
    for x in range(w):
        lo, hi = max(0, x - half), min(w, x + half + 1)
        smooth.append(sum(raw_density[lo:hi]) / (hi - lo))

    min_seg_w = max(24, int(w * 0.08))
    merge_gap = max(8, int(w * 0.015))
    peak = max(smooth) if smooth else 0.0

    # Strategy 1: strict empty-gap segmentation (best for pure white/synthetic sheets)
    strict_active = [d >= max(0.015, peak * 0.04) for d in smooth]
    segs = _find_segments(strict_active, min_width=min_seg_w, merge_gap=merge_gap)
    if len(segs) >= 2:
        return segs

    # Strategy 2: valley-based segmentation for AI turnaround sheets with faint shadows/wide hat brims
    valley_thresh = max(0.08, peak * 0.24)
    valley_active = [d >= valley_thresh for d in smooth]
    segs = _find_segments(valley_active, min_width=min_seg_w, merge_gap=merge_gap)
    if len(segs) >= 2:
        # Snap split boundaries to the true minimum-density column between neighboring segments
        snapped: list[tuple[int, int]] = []
        cuts = [segs[0][0]]
        for i in range(len(segs) - 1):
            a_end, b_start = segs[i][1], segs[i + 1][0]
            if b_start > a_end:
                cut = min(range(a_end, b_start + 1), key=lambda cx: smooth[cx])
            else:
                cut = (a_end + b_start) // 2
            cuts.append(cut)
        cuts.append(segs[-1][1])
        for i in range(len(cuts) - 1):
            if cuts[i + 1] - cuts[i] >= min_seg_w:
                snapped.append((cuts[i], cuts[i + 1]))
        if len(snapped) >= 2:
            return snapped

    return segs or [(0, w)]


def cmd_views(args: argparse.Namespace) -> dict:
    src = Path(args.input)
    out_dir = Path(args.output)
    bg_thresh = args.bg_threshold
    pad = args.pad

    with Image.open(src) as im:
        rgb = im.convert("RGB")
        w, h = rgb.size
        gray = rgb.convert("L")
        px = gray.load()

        segs = _detect_view_segments(gray, bg_thresh)

        outputs = []
        if not args.dry_run:
            out_dir.mkdir(parents=True, exist_ok=True)

        target = parse_size(args.target_size) if args.target_size else None
        for idx, (sx, ex) in enumerate(segs, start=1):
            # Tighten vertical bounding box within segment
            top = h
            bottom = 0
            for y in range(h):
                row_has_ink = False
                for x in range(sx, ex, 2):
                    if px[x, y] < bg_thresh:
                        row_has_ink = True
                        break
                if row_has_ink:
                    if y < top:
                        top = y
                    bottom = y + 1
            if top >= bottom:
                top, bottom = 0, h

            box = (max(0, sx - pad), max(0, top - pad), min(w, ex + pad), min(h, bottom + pad))
            crop = rgb.crop(box)
            final = fit_to_size(crop, target, mode="pad", bg=(255, 255, 255)) if target else crop
            dest = out_dir / f"{nfc(src.stem)}_view_{idx:02d}.png"
            if not args.dry_run:
                final.save(dest, format="PNG")
            outputs.append({"index": idx, "crop_box": list(box), "final_size": list(final.size), "path": str(dest)})

    return {
        "command": "views",
        "source": str(src),
        "source_size": [w, h],
        "detected_views": len(outputs),
        "dry_run": bool(args.dry_run),
        "outputs": outputs,
    }


def iter_images(path: Path) -> Iterable[Path]:
    if path.is_file():
        yield path
    elif path.is_dir():
        for p in sorted(path.iterdir()):
            if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
                yield p


def cmd_normalize(args: argparse.Namespace) -> dict:
    src = Path(args.input)
    out_dir = Path(args.output)
    target = parse_size(args.size)
    if not args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
    results = []
    for img_path in iter_images(src):
        with Image.open(img_path) as im:
            orig_size = list(im.size)
            fixed = fit_to_size(im, target, mode=args.mode)
            dest = out_dir / f"{nfc(img_path.stem)}.png"
            if not args.dry_run:
                fixed.save(dest, format="PNG")
            results.append({"source": str(img_path), "orig_size": orig_size, "final_size": list(fixed.size), "changed": orig_size != list(target), "path": str(dest)})
    return {
        "command": "normalize",
        "target_size": list(target),
        "mode": args.mode,
        "count": len(results),
        "dry_run": bool(args.dry_run),
        "outputs": results,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Google Flow Ingredient cutter & 16:9 integer pixel normalizer")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("grid2x2", help="Slice a 2x2 scene grid image into 4 standalone 16:9 images")
    g.add_argument("input", help="Source 2x2 grid image path")
    g.add_argument("-o", "--output", required=True, help="Output directory")
    g.add_argument("--trim-gutter", action="store_true", default=True, help="Auto-detect and remove center divider band (default: on)")
    g.add_argument("--no-trim-gutter", dest="trim_gutter", action="store_false", help="Disable center divider trimming")
    g.add_argument("--white-threshold", type=int, default=242, help="Luminance threshold for white gutter detection (default: 242)")
    g.add_argument("--target-size", default="1920x1080", help="Target WxH size (default: 1920x1080, pass '' to skip resize)")
    g.add_argument("--mode", choices=["pad", "crop"], default="crop", help="Resize mode when target-size is set")
    g.add_argument("--dry-run", action="store_true", help="Preview outputs without writing files")
    g.add_argument("--json", action="store_true", help="Output JSON report")
    g.set_defaults(func=cmd_grid2x2)

    v = sub.add_parser("views", help="Segment a white-background 3VIEW/4VIEW character sheet into single views")
    v.add_argument("input", help="Source multi-view character sheet")
    v.add_argument("-o", "--output", required=True, help="Output directory")
    v.add_argument("--bg-threshold", type=int, default=242, help="White background luminance threshold (default: 242)")
    v.add_argument("--pad", type=int, default=24, help="White margin padding around each detected view (default: 24)")
    v.add_argument("--target-size", default="", help="Optional target WxH size (pads cleanly on white canvas)")
    v.add_argument("--dry-run", action="store_true", help="Preview outputs without writing files")
    v.add_argument("--json", action="store_true", help="Output JSON report")
    v.set_defaults(func=cmd_views)

    n = sub.add_parser("normalize", help="Normalize image or directory of images to exact integer WxH")
    n.add_argument("input", help="Source image file or directory")
    n.add_argument("-o", "--output", required=True, help="Output directory")
    n.add_argument("--size", default="1920x1080", help="Target WxH (e.g. 1920x1080 or 3840x2160)")
    n.add_argument("--mode", choices=["pad", "crop"], default="pad", help="Fit mode (default: pad)")
    n.add_argument("--dry-run", action="store_true", help="Preview outputs without writing files")
    n.add_argument("--json", action="store_true", help="Output JSON report")
    n.set_defaults(func=cmd_normalize)

    return p


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if getattr(args, "target_size", None) == "":
        args.target_size = None
    result = args.func(args)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"[flow_prep:{result['command']}] dry_run={result['dry_run']} outputs={len(result['outputs'])}")
        for item in result["outputs"]:
            size_info = item.get("final_size")
            print(f"  - {item['path']}  size={size_info}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
