#!/usr/bin/env python3
"""Self-contained automated test suite for workflow-cli tools."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

BASE = Path(__file__).resolve().parent.parent
FLOW_PREP = BASE / "flow_prep.py"
MEDIA_QC = BASE / "media_qc.py"
SKILL_SYNC = BASE / "skill_sync.py"


class TestWorkflowTools(unittest.TestCase):
    def test_flow_prep_grid2x2_and_normalize(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "grid_out"
            src = Path(tmp) / "mock_2x2.png"
            im = Image.new("RGB", (1600, 900), (255, 255, 255))
            draw = ImageDraw.Draw(im)
            draw.rectangle((0, 0, 790, 440), fill=(255, 200, 180))
            draw.rectangle((810, 0, 1600, 440), fill=(180, 220, 255))
            draw.rectangle((0, 460, 790, 900), fill=(190, 240, 200))
            draw.rectangle((810, 460, 1600, 900), fill=(250, 230, 160))
            im.save(src)

            proc = subprocess.run(
                [sys.executable, str(FLOW_PREP), "grid2x2", str(src), "-o", str(out_dir), "--target-size", "1920x1080", "--json"],
                capture_output=True, text=True, check=True,
            )
            data = json.loads(proc.stdout)
            self.assertEqual(len(data["outputs"]), 4)
            for item in data["outputs"]:
                out_p = Path(item["path"])
                self.assertTrue(out_p.is_file())
                with Image.open(out_p) as oim:
                    self.assertEqual(oim.size, (1920, 1080))

            odd = Path(tmp) / "odd_1673x940.png"
            Image.new("RGB", (1673, 940), (120, 160, 200)).save(odd)
            norm_out = Path(tmp) / "norm_out"
            subprocess.run(
                [sys.executable, str(FLOW_PREP), "normalize", str(odd), "-o", str(norm_out), "--size", "1920x1080", "--mode", "pad"],
                capture_output=True, text=True, check=True,
            )
            fixed = norm_out / "odd_1673x940.png"
            self.assertTrue(fixed.is_file())
            with Image.open(fixed) as fim:
                self.assertEqual(fim.size, (1920, 1080))

    def test_flow_prep_views(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "views_out"
            src = Path(tmp) / "mock_views.png"
            im = Image.new("RGB", (1600, 900), (255, 255, 255))
            draw = ImageDraw.Draw(im)
            for sx in (60, 460, 860, 1260):
                draw.rectangle((sx, 120, sx + 220, 820), fill=(120, 80, 70))
            im.save(src)

            proc = subprocess.run(
                [sys.executable, str(FLOW_PREP), "views", str(src), "-o", str(out_dir), "--pad", "20", "--json"],
                capture_output=True, text=True, check=True,
            )
            data = json.loads(proc.stdout)
            self.assertGreaterEqual(data["detected_views"], 2)
            for item in data["outputs"]:
                self.assertTrue(Path(item["path"]).is_file())

    def test_media_qc_presets_and_drift_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            good_img = Path(tmp) / "good_1920x1080.png"
            Image.new("RGB", (1920, 1080), (249, 230, 212)).save(good_img)
            proc = subprocess.run(
                [sys.executable, str(MEDIA_QC), str(good_img), "--preset", "fhd-1080p", "--strict"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc.returncode, 0)

            odd_img = Path(tmp) / "drift_1924x1080.png"
            Image.new("RGB", (1924, 1080), (249, 230, 212)).save(odd_img)
            report_json = Path(tmp) / "qc.json"
            proc_warn = subprocess.run(
                [sys.executable, str(MEDIA_QC), str(odd_img), "--preset", "uhd-4k", "--report", str(report_json)],
                capture_output=True, text=True,
            )
            self.assertEqual(proc_warn.returncode, 0)
            data = json.loads(report_json.read_text(encoding="utf-8"))
            self.assertEqual(data["counts"]["WARN"], 1)
            codes = [i["code"] for i in data["results"][0]["issues"]]
            self.assertIn("RESOLUTION_DRIFT", codes)

            proc_std = subprocess.run(
                [sys.executable, str(MEDIA_QC), str(good_img), "--preset", "standard-16x9", "--strict"],
                capture_output=True, text=True,
            )
            self.assertEqual(proc_std.returncode, 0)

    def test_skill_sync_matrix_doctor_and_dry_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ws_skills = tmp_path / "workspace_skills"
            demo_skill = ws_skills / "demo-skill"
            demo_skill.mkdir(parents=True)
            (demo_skill / "SKILL.md").write_text(
                "---\nname: demo-skill\ndescription: Demo skill for test\n---\n\n# Demo\n",
                encoding="utf-8",
            )
            html_out = tmp_path / "skill_matrix_report.html"
            proc_m = subprocess.run(
                [sys.executable, str(SKILL_SYNC), "--workspace", str(ws_skills), "matrix", "--html", str(html_out)],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("unique=", proc_m.stdout)
            self.assertTrue(html_out.is_file())
            self.assertGreater(html_out.stat().st_size, 2000)

            proc_d = subprocess.run(
                [sys.executable, str(SKILL_SYNC), "--workspace", str(ws_skills), "doctor"],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("[skill_sync:doctor]", proc_d.stdout)

            proc_s = subprocess.run(
                [sys.executable, str(SKILL_SYNC), "--workspace", str(ws_skills), "sync", "--from", str(ws_skills), "--to", "workspace", "--all"],
                capture_output=True, text=True, check=True,
            )
            self.assertIn("[DRY-RUN]", proc_s.stdout)


if __name__ == "__main__":
    unittest.main()
