#!/usr/bin/env python3
# Copyright 2026 Neilyo (@neilyozwx) <https://github.com/neilyozwx/neilyo-aigc-tools>
# SPDX-License-Identifier: Apache-2.0
# Free for personal & commercial use — attribution to Neilyo (@neilyozwx) required (see NOTICE).
"""Cross-platform AI skill matrix auditor, doctor, and safe dry-run-first sync tool.

Scans: ~/.agents/skills, ~/.t3/skills, ~/.codex/skills, ~/.workbuddy/skills, ~/.claude/skills,
plus optional workspace .agents/skills directory.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import os
import re
import shutil
import unicodedata
from pathlib import Path
from typing import Any

HOME = Path.home()
PLATFORMS: dict[str, Path] = {
    "agents": HOME / ".agents" / "skills",
    "t3": HOME / ".t3" / "skills",
    "codex": HOME / ".codex" / "skills",
    "workbuddy": HOME / ".workbuddy" / "skills",
    "claude": HOME / ".claude" / "skills",
}
_env_ws = os.environ.get("SKILL_SYNC_WORKSPACE")
if _env_ws:
    PLATFORMS["workspace"] = Path(_env_ws).expanduser()
elif (Path.cwd() / ".agents" / "skills").is_dir():
    PLATFORMS["workspace"] = Path.cwd() / ".agents" / "skills"


def configure_workspace(workspace_arg: str) -> None:
    if workspace_arg:
        PLATFORMS["workspace"] = Path(workspace_arg).expanduser()


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def parse_frontmatter(skill_md: Path) -> tuple[bool, dict[str, str]]:
    try:
        txt = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False, {}
    if not txt.startswith("---"):
        return False, {}
    parts = txt.split("---", 2)
    if len(parts) < 3:
        return False, {}
    fm: dict[str, str] = {}
    for line in parts[1].splitlines():
        m = re.match(r"^([a-zA-Z0-9_-]+):\s*(.*)$", line)
        if m:
            fm[m.group(1)] = m.group(2).strip().strip('"\'')
    return True, fm


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for ch in iter(lambda: f.read(65536), b""):
                h.update(ch)
        return h.hexdigest()[:12]
    except OSError:
        return ""


def scan_all() -> dict[str, Any]:
    per_platform: dict[str, dict[str, dict[str, Any]]] = {}
    all_skills: set[str] = set()
    broken_symlinks: list[dict[str, str]] = []
    missing_skill_md: list[dict[str, str]] = []
    bad_frontmatter: list[dict[str, str]] = []

    for pname, pdir in PLATFORMS.items():
        entries: dict[str, dict[str, Any]] = {}
        if pdir.is_dir():
            for child in sorted(pdir.iterdir(), key=lambda x: nfc(x.name)):
                if child.name.startswith("."):
                    continue
                name = nfc(child.name)
                is_link = child.is_symlink()
                exists = child.exists()
                if is_link and not exists:
                    broken_symlinks.append({"platform": pname, "skill": name, "path": str(child), "target": os.readlink(child)})
                    entries[name] = {"kind": "broken_symlink", "sha": "", "target": os.readlink(child)}
                    all_skills.add(name)
                    continue
                if not child.is_dir():
                    continue
                skill_md = child / "SKILL.md"
                if not skill_md.is_file():
                    missing_skill_md.append({"platform": pname, "skill": name, "path": str(child)})
                    entries[name] = {"kind": "symlink_no_md" if is_link else "dir_no_md", "sha": ""}
                    all_skills.add(name)
                    continue
                has_fm, fm = parse_frontmatter(skill_md)
                if not has_fm or not fm.get("name") or not fm.get("description"):
                    bad_frontmatter.append({"platform": pname, "skill": name, "path": str(skill_md)})
                entries[name] = {
                    "kind": "symlink" if is_link else "dir",
                    "sha": sha256_file(skill_md),
                    "target": os.readlink(child) if is_link else "",
                }
                all_skills.add(name)
        per_platform[pname] = entries

    drifts: list[dict[str, Any]] = []
    rows: list[dict[str, Any]] = []
    for skill in sorted(all_skills):
        presence = {p: per_platform[p].get(skill) for p in PLATFORMS}
        shas = {p: v["sha"] for p, v in presence.items() if v and v["sha"]}
        unique_shas = set(shas.values())
        has_drift = len(unique_shas) > 1
        if has_drift:
            drifts.append({"skill": skill, "shas": shas})
        rows.append({"skill": skill, "presence": presence, "drift": has_drift})

    return {
        "platforms": {k: str(v) for k, v in PLATFORMS.items()},
        "counts": {k: len(v) for k, v in per_platform.items()},
        "unique_total": len(all_skills),
        "broken_symlinks": broken_symlinks,
        "missing_skill_md": missing_skill_md,
        "bad_frontmatter": bad_frontmatter,
        "content_drifts": drifts,
        "rows": rows,
    }


def render_matrix_html(data: dict[str, Any]) -> str:
    pkeys = list(PLATFORMS.keys())
    headers = "".join(f"<th>{html.escape(k)}<br><small>{data['counts'][k]}</small></th>" for k in pkeys)
    rows_json = json.dumps(data["rows"], ensure_ascii=False)
    pkeys_json = json.dumps(pkeys, ensure_ascii=False)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>本机跨平台 AI Skills 全景矩阵（skill_sync）</title>
<style>
  :root {{ --bg:#f5f7fb; --card:#fff; --ink:#172033; --muted:#5f6b7d; --line:#e4e9f2; --ok:#0f766e; --ok-bg:#dcfce7; --warn:#b45309; --warn-bg:#fef3c7; --bad:#b91c1c; --bad-bg:#fee2e2; --accent:#2563eb; }}
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  body {{ font-family:-apple-system,BlinkMacSystemFont,"PingFang SC",sans-serif; background:var(--bg); color:var(--ink); padding:20px 24px 60px; }}
  .wrap {{ max-width:1280px; margin:0 auto; display:flex; flex-direction:column; gap:16px; }}
  .head {{ background:var(--card); border:1px solid var(--line); border-radius:14px; padding:18px 22px; display:flex; flex-wrap:wrap; justify-content:space-between; gap:12px; align-items:center; }}
  h1 {{ font-size:20px; }} .sub {{ color:var(--muted); font-size:13px; margin-top:4px; }}
  .kpis {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:10px; }}
  .kpi {{ background:var(--card); border:1px solid var(--line); border-radius:12px; padding:14px 16px; }}
  .kpi .v {{ font-size:24px; font-weight:700; }} .kpi .l {{ font-size:12px; color:var(--muted); }}
  .bar {{ display:flex; flex-wrap:wrap; gap:8px; align-items:center; background:var(--card); border:1px solid var(--line); border-radius:12px; padding:12px 16px; position:sticky; top:8px; z-index:10; }}
  input {{ flex:1; min-width:200px; padding:8px 12px; border:1px solid var(--line); border-radius:8px; font-size:13px; }}
  button {{ border:1px solid var(--line); background:#fff; padding:6px 12px; border-radius:8px; font-size:12px; font-weight:600; cursor:pointer; }}
  button.active {{ background:var(--accent); color:#fff; border-color:var(--accent); }}
  .tbl-wrap {{ background:var(--card); border:1px solid var(--line); border-radius:14px; overflow:auto; }}
  table {{ width:100%; border-collapse:collapse; font-size:13px; }}
  th, td {{ padding:9px 10px; border-bottom:1px solid var(--line); text-align:center; }}
  th:first-child, td:first-child {{ text-align:left; font-weight:600; position:sticky; left:0; background:var(--card); }}
  th {{ background:#f8fafc; font-size:12px; color:var(--muted); }}
  .pill {{ display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; }}
  .p-dir {{ background:#dbeafe; color:#1d4ed8; }}
  .p-link {{ background:var(--ok-bg); color:var(--ok); }}
  .p-miss {{ color:#cbd5e1; }}
  .p-bad {{ background:var(--bad-bg); color:var(--bad); }}
  .p-drift {{ background:var(--warn-bg); color:var(--warn); margin-left:6px; }}
</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <div>
      <h1>本机跨平台 AI Skills 全景矩阵</h1>
      <div class="sub">扫描 ~/.agents、~/.t3、~/.codex、~/.workbuddy、~/.claude 与工作区 .agents/skills（纯离线零依赖）</div>
    </div>
  </div>
  <div class="kpis">
    <div class="kpi"><div class="v">{data['unique_total']}</div><div class="l">去重技能总数</div></div>
    <div class="kpi"><div class="v">{len(data['content_drifts'])}</div><div class="l">内容版本漂移</div></div>
    <div class="kpi"><div class="v">{len(data['broken_symlinks'])}</div><div class="l">失效软链</div></div>
    <div class="kpi"><div class="v">{len(data['missing_skill_md'])}</div><div class="l">缺失 SKILL.md</div></div>
    <div class="kpi"><div class="v">{len(data['bad_frontmatter'])}</div><div class="l">Frontmatter 不规范</div></div>
  </div>
  <div class="bar">
    <input id="q" placeholder="搜索技能名（按 / 聚焦）..." />
    <button class="active" data-f="all" onclick="setFilter('all', this)">全部 ({data['unique_total']})</button>
    <button data-f="drift" onclick="setFilter('drift', this)">仅看漂移 ({len(data['content_drifts'])})</button>
    <button data-f="not_t3" onclick="setFilter('not_t3', this)">未挂入 T3</button>
    <button data-f="multi" onclick="setFilter('multi', this)">多端共享 (≥2)</button>
  </div>
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>Skill 名称</th>{headers}</tr></thead>
      <tbody id="tbody"></tbody>
    </table>
  </div>
</div>
<script>
const ROWS = {rows_json};
const PKEYS = {pkeys_json};
let filter = 'all';
function esc(s){{ return String(s).replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c])); }}
function setFilter(f, btn){{
  filter = f;
  document.querySelectorAll('.bar button').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');
  render();
}}
function render(){{
  const q = document.getElementById('q').value.trim().toLowerCase();
  const tbody = document.getElementById('tbody');
  const html = [];
  for (const r of ROWS) {{
    if (q && !r.skill.toLowerCase().includes(q)) continue;
    const count = PKEYS.filter(k => r.presence[k]).length;
    if (filter === 'drift' && !r.drift) continue;
    if (filter === 'not_t3' && r.presence['t3']) continue;
    if (filter === 'multi' && count < 2) continue;
    const badge = r.drift ? '<span class="pill p-drift">SHA漂移</span>' : '';
    const cells = PKEYS.map(k => {{
      const info = r.presence[k];
      if (!info) return '<td><span class="p-miss">—</span></td>';
      if (info.kind === 'broken_symlink') return '<td><span class="pill p-bad">断链</span></td>';
      if (info.kind === 'symlink') return '<td><span class="pill p-link" title="' + esc(info.target) + '">软链 · ' + esc(info.sha.slice(0,6)) + '</span></td>';
      if (info.kind === 'dir') return '<td><span class="pill p-dir">真身 · ' + esc(info.sha.slice(0,6)) + '</span></td>';
      return '<td><span class="pill p-bad">无MD</span></td>';
    }}).join('');
    html.push('<tr><td>' + esc(r.skill) + badge + '</td>' + cells + '</tr>');
  }}
  tbody.innerHTML = html.join('') || '<tr><td colspan="' + (PKEYS.length+1) + '" style="text-align:center;color:#64748b;padding:24px;">无匹配技能</td></tr>';
}}
document.getElementById('q').addEventListener('input', render);
window.addEventListener('keydown', e => {{ if (e.key === '/' && document.activeElement.tagName !== 'INPUT') {{ e.preventDefault(); document.getElementById('q').focus(); }} }});
render();
</script>
</body>
</html>
"""


def cmd_matrix(args: argparse.Namespace) -> int:
    data = scan_all()
    if args.html:
        out = Path(args.html)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render_matrix_html(data), encoding="utf-8")
        print(f"Wrote HTML matrix: {out}")
    if args.json:
        print(json.dumps({k: v for k, v in data.items() if k != "rows"}, ensure_ascii=False, indent=2))
    else:
        print(f"[skill_sync:matrix] unique={data['unique_total']} counts={data['counts']} drifts={len(data['content_drifts'])} broken={len(data['broken_symlinks'])}")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    data = scan_all()
    print(f"[skill_sync:doctor] unique={data['unique_total']}")
    print(f"  broken_symlinks : {len(data['broken_symlinks'])}")
    for b in data["broken_symlinks"]:
        print(f"    - [{b['platform']}] {b['skill']} -> {b['target']}")
    print(f"  missing_skill_md: {len(data['missing_skill_md'])}")
    for m in data["missing_skill_md"]:
        print(f"    - [{m['platform']}] {m['skill']}")
    print(f"  bad_frontmatter : {len(data['bad_frontmatter'])}")
    for f in data["bad_frontmatter"][:15]:
        print(f"    - [{f['platform']}] {f['skill']}")
    print(f"  content_drifts  : {len(data['content_drifts'])}")
    for d in data["content_drifts"][:15]:
        print(f"    - {d['skill']}: {d['shas']}")
    if args.strict and (data["broken_symlinks"] or data["missing_skill_md"]):
        return 1
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    src_root = Path(args.source).expanduser()
    dst_root = PLATFORMS[args.to]
    if not src_root.is_dir():
        print(f"Error: source dir not found: {src_root}")
        return 2
    wanted = [nfc(s.strip()) for s in args.skills.split(",") if s.strip()] if args.skills else []
    candidates = []
    for child in sorted(src_root.iterdir(), key=lambda x: nfc(x.name)):
        if not child.is_dir() or child.name.startswith(".") or not (child / "SKILL.md").is_file():
            continue
        name = nfc(child.name)
        if args.all or name in wanted:
            candidates.append((name, child))

    mode = "apply" if args.apply else "dry-run"
    print(f"[skill_sync:sync] mode={mode} from={src_root} to={dst_root} count={len(candidates)}")
    for name, src in candidates:
        dst = dst_root / name
        state = "exists" if (dst.exists() or dst.is_symlink()) else "missing"
        if mode == "dry-run":
            print(f"  [DRY-RUN] ({state}) symlink {src} -> {dst}")
        else:
            dst_root.mkdir(parents=True, exist_ok=True)
            if dst.is_symlink() or not dst.exists():
                dst.symlink_to(src) if not dst.is_symlink() else (dst.unlink(), dst.symlink_to(src))
                print(f"  [LINKED] {dst} -> {src}")
            else:
                print(f"  [SKIP] real directory exists at {dst}; remove/backup manually to avoid clobbering")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description="Cross-platform AI skill matrix auditor & safe sync tool")
    p.add_argument("--workspace", default="", help="Optional workspace .agents/skills path (or set SKILL_SYNC_WORKSPACE)")
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("matrix", help="Print cross-platform matrix summary and optionally generate HTML report")
    m.add_argument("--html", default="", help="Output self-contained HTML matrix path")
    m.add_argument("--json", action="store_true", help="Output JSON summary")
    m.set_defaults(func=cmd_matrix)

    d = sub.add_parser("doctor", help="Audit broken symlinks, missing SKILL.md, frontmatter, and SHA drift")
    d.add_argument("--strict", action="store_true", help="Return non-zero if broken symlinks or missing SKILL.md found")
    d.set_defaults(func=cmd_doctor)

    s = sub.add_parser("sync", help="Safely symlink skills between directories (default: dry-run)")
    s.add_argument("--from", dest="source", required=True, help="Source skills root dir")
    s.add_argument("--to", choices=sorted(set(PLATFORMS.keys()) | {"workspace"}), required=True, help="Target platform key")
    s.add_argument("--skills", default="", help="Comma-separated skill names")
    s.add_argument("--all", action="store_true", help="Sync all skills from source")
    s.add_argument("--dry-run", action="store_true", default=True, help="Preview only (default)")
    s.add_argument("--apply", action="store_true", help="Actually create symlinks")
    s.set_defaults(func=cmd_sync)

    args = p.parse_args()
    configure_workspace(args.workspace)
    if args.cmd == "sync" and args.to == "workspace" and "workspace" not in PLATFORMS:
        print("Error: --workspace (or SKILL_SYNC_WORKSPACE) is required when --to workspace", flush=True)
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
