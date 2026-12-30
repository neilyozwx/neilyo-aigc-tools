#!/usr/bin/env python3
# Copyright 2026 Neilyo (@neilyozwx) <https://github.com/neilyozwx/neilyo-aigc-tools>
# SPDX-License-Identifier: Apache-2.0
# Free for personal & commercial use — attribution to Neilyo (@neilyozwx) required (see NOTICE).
"""skillctl — T3 Code 技能清单 / 更新检查 / 手动升级 / 每周自动检查。

数据来源：
  ~/.agents/skills/*/SKILL.md      技能真身
  ~/.agents/.skill-lock.json       skills CLI 的安装登记（可自动升级）
  ./sources.json                   为未登记的技能补充上游仓库（可检查、可重装）
  ~/.t3/skills                      T3 Code 实际加载的软链目录
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

HOME = Path.home()
AGENTS = HOME / ".agents"
SKILLS_DIR = AGENTS / "skills"
T3_DIR = HOME / ".t3" / "skills"
LOCK_FILE = AGENTS / ".skill-lock.json"
ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "state.json"
SOURCES_FILE = ROOT / "sources.json"
DASH_FILE = ROOT / "dashboard.html"
LOG_DIR = ROOT / "logs"
WEEKLY_LABEL = os.environ.get("SKILLCTL_LAUNCHD_LABEL", "local.skillctl.weekly")
WEEKLY_PLIST = HOME / "Library" / "LaunchAgents" / f"{WEEKLY_LABEL}.plist"
UA = "skillctl/1.0 (+local)"
ATOM_NS = {"a": "http://www.w3.org/2005/Atom"}

STATUS_LABEL = {
    "update": "可升级",
    "current": "已最新",
    "local": "本地",
    "unknown": "待确认",
    "error": "检查失败",
}
STATUS_ORDER = {"update": 0, "unknown": 1, "error": 2, "current": 3, "local": 4}


# ---------------------------------------------------------------- utilities


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def parse_iso(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except Exception:
        return None


def fmt_date(value, with_time=False):
    dt = parse_iso(value)
    if not dt:
        return "—"
    dt = dt.astimezone()
    return dt.strftime("%Y-%m-%d %H:%M") if with_time else dt.strftime("%Y-%m-%d")


def short(sha, n=7):
    return (sha or "")[:n] or "—"


def dwidth(text):
    width = 0
    for ch in text:
        width += 2 if "\u1100" <= ch <= "\u115f" or "\u2e80" <= ch <= "\ua4cf" or "\uac00" <= ch <= "\ud7a3" or "\uf900" <= ch <= "\ufaff" or "\ufe30" <= ch <= "\ufe6f" or "\uff00" <= ch <= "\uff60" or "\uffe0" <= ch <= "\uffe6" else 1
    return width


def pad(text, width):
    return text + " " * max(0, width - dwidth(text))


def truncate(text, limit):
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text or "")
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def fnv1a32(data):
    h = 0x811C9DC5
    for b in data:
        h ^= b
        h = (h * 0x01000193) & 0xFFFFFFFF
    return format(h, "08x")


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# ---------------------------------------------------------------- frontmatter


def parse_frontmatter(text):
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end is None:
        return {}
    fm = lines[1:end]
    data = {}
    i = 0
    while i < len(fm):
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", fm[i])
        if not m:
            i += 1
            continue
        key, val = m.group(1), m.group(2).strip()
        if val in (">", "|", ">-", "|-", ">+", "|+"):
            block = []
            i += 1
            while i < len(fm) and (fm[i].startswith((" ", "\t")) or not fm[i].strip()):
                if fm[i].strip():
                    block.append(fm[i].strip())
                i += 1
            joiner = " " if val.startswith(">") else "\n"
            data[key] = joiner.join(block).strip()
            continue
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        data[key] = val
        i += 1
    if "version" not in data:
        m = re.search(r"^[ \t]{2,}version:\s*[\"']?([^\"'\n]+?)[\"']?\s*$", "\n".join(fm), re.M)
        if m:
            data["version"] = m.group(1).strip()
    return data


# ---------------------------------------------------------------- inventory


def scan_skills():
    skills = {}
    if not SKILLS_DIR.is_dir():
        return skills
    for entry in sorted(SKILLS_DIR.iterdir()):
        if entry.name.startswith("."):
            continue
        md = entry / "SKILL.md"
        if not md.exists():
            md = entry / "skill.md"
        if not md.is_file():
            continue
        try:
            raw = md.read_bytes()
            text = raw.decode("utf-8", "replace")
        except Exception:
            continue
        fm = parse_frontmatter(text)
        t3_link = T3_DIR / entry.name
        skills[entry.name] = {
            "name": fm.get("name") or entry.name,
            "dir": entry,
            "md": md,
            "description": fm.get("description", ""),
            "version": fm.get("version", ""),
            "t3": t3_link.exists() or t3_link.is_symlink(),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "fnv": fnv1a32(raw),
            "size": len(raw),
            "mtime": datetime.fromtimestamp(md.stat().st_mtime, timezone.utc).replace(microsecond=0).isoformat(),
        }
    return skills


def load_sources():
    return load_json(SOURCES_FILE, {})


def upgrade_command(rec):
    if rec["kind"] == "tracked":
        return f"npx -y skills@latest update {rec['name']} -g -y"
    if rec["kind"] == "registered":
        url = f"https://github.com/{rec['source']}/tree/{rec['branch']}/{rec['path']}"
        return f'npx -y skills@latest add "{url}" -g -y'
    return ""


def build_records():
    skills = scan_skills()
    lock = load_json(LOCK_FILE, {}).get("skills", {})
    sources = load_sources()
    state = load_json(STATE_FILE, {})
    repos = state.get("repos", {})
    records = []

    for dir_name, sk in skills.items():
        rec = {
            "name": dir_name,
            "title": sk["name"],
            "description": sk["description"],
            "version": sk["version"],
            "t3": sk["t3"],
            "local_path": str(sk["dir"]),
            "sha256": sk["sha256"],
            "fnv": sk["fnv"],
            "mtime": sk["mtime"],
            "kind": "local",
            "source": "",
            "path": "",
            "skill_file": "",
            "branch": "",
            "installed_commit": "",
            "installed_at": "",
            "latest_commit": "",
            "latest_date": "",
            "latest_title": "",
            "status": "local",
            "error": "",
            "diff_only": False,
        }
        if dir_name in lock:
            item = lock[dir_name]
            skill_path = item.get("skillPath", "")
            file_path = skill_path if skill_path.lower().endswith("skill.md") else (skill_path.rstrip("/") + "/SKILL.md" if skill_path else "")
            dir_path = skill_path
            if file_path:
                dir_path = file_path.rsplit("/", 1)[0] if "/" in file_path else ""
            rec.update(
                kind="tracked",
                source=item.get("source", ""),
                path=dir_path,
                skill_file=file_path,
                installed_commit=item.get("commit", ""),
                installed_at=item.get("updatedAt") or item.get("installedAt") or "",
            )
        elif dir_name in sources:
            item = sources[dir_name]
            path = item.get("path", "").strip("/")
            rec.update(
                kind="registered",
                source=item.get("source", ""),
                path=path,
                skill_file=(path + "/SKILL.md") if path else "SKILL.md",
                branch=item.get("branch", ""),
            )
        if rec["source"]:
            rec["branch"] = rec["branch"] or repos.get(rec["source"], {}).get("branch", "")
            rec["source_url"] = f"https://github.com/{rec['source']}"
            rec["upgrade_cmd"] = upgrade_command(rec)
        records.append(rec)
    return records


# ---------------------------------------------------------------- upstream


def discover_branch(source, cached=None):
    if cached:
        return cached
    try:
        out = subprocess.run(
            ["git", "ls-remote", "--symref", f"https://github.com/{source}.git", "HEAD"],
            capture_output=True, text=True, timeout=25,
        ).stdout
        m = re.search(r"ref:\s+refs/heads/(\S+)\s+HEAD", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return "main"


def fetch_atom(source, branch, path):
    if not source or not path:
        return None
    clean = path.strip("/")
    url = f"https://github.com/{source}/commits/{branch}/{urllib.parse.quote(clean, safe='/')}.atom"
    try:
        data = http_get(url, timeout=20)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return {"missing": True}
        return None
    except Exception:
        return None
    try:
        root = ET.fromstring(data)
    except Exception:
        return None
    entries = root.findall("a:entry", ATOM_NS)
    if not entries:
        return {"missing": True}
    entry = entries[0]
    ident = entry.findtext("a:id", "", ATOM_NS)
    sha = ident.rsplit("/", 1)[-1] if "/" in ident else ident
    return {
        "commit": sha,
        "date": entry.findtext("a:updated", "", ATOM_NS),
        "title": (entry.findtext("a:title", "", ATOM_NS) or "").strip(),
        "url": url,
    }


def fetch_raw_skill(source, branch, file_path):
    if not source or not file_path:
        return None
    url = f"https://raw.githubusercontent.com/{source}/{branch}/{urllib.parse.quote(file_path, safe='/')}"
    try:
        return http_get(url, timeout=20)
    except Exception:
        return None


def check_one(rec, branch, prev):
    rec["branch"] = branch or rec["branch"] or "main"
    result = dict(rec)
    result["status"] = "unknown"
    result["error"] = ""
    result["diff_only"] = False
    result["local_modified"] = False

    atom = fetch_atom(rec["source"], result["branch"], rec["path"])
    if atom and not atom.get("missing"):
        result["latest_commit"] = atom["commit"]
        result["latest_date"] = atom["date"]
        result["latest_title"] = truncate(atom["title"], 90)

    if rec["kind"] == "tracked":
        if not atom or atom.get("missing"):
            result["status"] = "unknown"
            result["error"] = "上游路径未找到"
            return result
        installed = rec.get("installed_commit", "")
        if installed and atom["commit"] == installed:
            result["status"] = "current"
            return result
        installed_dt = parse_iso(rec.get("installed_at"))
        latest_dt = parse_iso(atom.get("date"))
        if installed_dt and latest_dt and latest_dt <= installed_dt:
            result["status"] = "current"
            return result
        result["status"] = "update"
        return result

    # registered: no install commit, so use content + commit date vs local file time
    raw = fetch_raw_skill(rec["source"], result["branch"], rec["skill_file"])
    raw_same = None
    if raw is not None:
        raw_same = hashlib.sha256(raw).hexdigest() == rec["sha256"]

    latest_dt = parse_iso(atom.get("date")) if atom and not atom.get("missing") else None
    local_dt = parse_iso(rec.get("mtime"))
    if latest_dt and local_dt and latest_dt <= local_dt:
        # upstream has not moved since this copy was installed; differences are local edits
        result["status"] = "current"
        result["local_modified"] = raw_same is False
        return result

    if raw_same is False:
        result["status"] = "update"
        result["diff_only"] = True
        return result
    if not atom or atom.get("missing"):
        if raw is not None:
            result["status"] = "current"
            return result
        result["status"] = "unknown"
        result["error"] = "上游文件未找到"
        return result
    baseline = (prev or {}).get("baseline_commit", "")
    if baseline and baseline != atom["commit"]:
        result["status"] = "update"
        result["diff_only"] = True
    else:
        result["status"] = "current"
    return result


def run_check(quiet=False):
    records = build_records()
    state = load_json(STATE_FILE, {"version": 1, "repos": {}, "skills": {}})
    sources = sorted({r["source"] for r in records if r["source"]})
    repos = state.setdefault("repos", {})

    if not quiet:
        print(f"检查 {len(records)} 个技能 · 上游仓库 {len(sources)} 个 …", flush=True)

    for src in sources:
        cached = repos.get(src, {}).get("branch")
        if not cached:
            repos[src] = {"branch": discover_branch(src), "checked_at": now_iso()}
    branches = {s: repos[s]["branch"] for s in sources}
    prev_map = state.get("skills", {})

    def task(rec):
        if not rec["source"]:
            out = dict(rec)
            out.update(status="local", error="")
            return out
        try:
            return check_one(rec, branches.get(rec["source"], rec["branch"]), prev_map.get(rec["name"]))
        except Exception as exc:  # keep one failure from killing the run
            out = dict(rec)
            out.update(status="error", error=str(exc)[:200])
            return out

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(task, records))

    state["checked_at"] = now_iso()
    state["skills"] = {}
    for rec in results:
        baseline = prev_map.get(rec["name"], {}).get("baseline_commit", "")
        if rec["kind"] == "registered" and rec.get("latest_commit") and rec["status"] == "current":
            baseline = rec["latest_commit"]
        state["skills"][rec["name"]] = {
            "kind": rec["kind"],
            "source": rec.get("source", ""),
            "path": rec.get("path", ""),
            "branch": rec.get("branch", ""),
            "installed_commit": rec.get("installed_commit", ""),
            "installed_at": rec.get("installed_at", ""),
            "latest_commit": rec.get("latest_commit", ""),
            "latest_date": rec.get("latest_date", ""),
            "status": rec["status"],
            "error": rec.get("error", ""),
            "local_modified": rec.get("local_modified", False),
            "baseline_commit": baseline,
        }
    save_json(STATE_FILE, state)
    return results


def build_dashboard(quiet=False):
    records = build_records()
    state = load_json(STATE_FILE, {})
    sstate = state.get("skills", {})
    rows = []
    counts = {"total": 0, "t3": 0, "update": 0, "current": 0, "local": 0, "unknown": 0, "error": 0}

    for rec in records:
        st = sstate.get(rec["name"], {})
        status = st.get("status") or ("unknown" if rec["source"] else "local")
        if status not in STATUS_LABEL:
            status = "unknown"
        row = {
            "name": rec["name"],
            "title": rec["title"],
            "desc": truncate(rec["description"], 170),
            "version": rec["version"],
            "t3": rec["t3"],
            "kind": rec["kind"],
            "status": status,
            "statusLabel": STATUS_LABEL[status],
            "source": rec["source"],
            "path": rec["path"],
            "branch": st.get("branch") or rec["branch"] or "",
            "sourceUrl": rec.get("source_url", ""),
            "installedCommit": st.get("installed_commit") or rec.get("installed_commit", ""),
            "installedAt": st.get("installed_at") or rec.get("installed_at", ""),
            "latestCommit": st.get("latest_commit", ""),
            "latestDate": st.get("latest_date", ""),
            "localHashSha": rec["sha256"],
            "localHashFnv": rec["fnv"],
            "localMtime": rec["mtime"],
            "upgradeCmd": rec.get("upgrade_cmd", ""),
            "localPath": rec["local_path"],
            "error": st.get("error", ""),
            "diffOnly": rec["kind"] == "registered",
            "localModified": bool(st.get("local_modified")),
        }
        if rec["source"]:
            row["rawUrl"] = f"https://raw.githubusercontent.com/{rec['source']}/{row['branch'] or 'main'}/{urllib.parse.quote(rec['skill_file'], safe='/')}"
        else:
            row["rawUrl"] = ""
        rows.append(row)
        counts["total"] += 1
        counts["t3"] += 1 if rec["t3"] else 0
        counts[status] = counts.get(status, 0) + 1

    rows.sort(key=lambda r: (STATUS_ORDER.get(r["status"], 9), 0 if r["t3"] else 1, r["name"].lower()))

    weekly = weekly_status()
    data = {
        "generatedAt": now_iso(),
        "checkedAt": state.get("checked_at", ""),
        "counts": counts,
        "weekly": weekly,
        "root": str(ROOT),
        "skills": rows,
    }
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    html = HTML_TEMPLATE.replace("__DATA_JSON__", payload)
    DASH_FILE.write_text(html, encoding="utf-8")
    if not quiet:
        print(f"面板已生成：{DASH_FILE}")
    return data


# ---------------------------------------------------------------- upgrade


def npx_env():
    env = dict(os.environ)
    extra = [str(HOME / ".local" / "bin"), "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]
    env["PATH"] = ":".join([p for p in extra if p] + [env.get("PATH", "")])
    env.setdefault("NODE_TLS_REJECT_UNAUTHORIZED", "1")
    return env


def do_upgrade(names, assume_yes=False, dry_run=False):
    records = {r["name"]: r for r in build_records()}
    state = load_json(STATE_FILE, {})
    sstate = state.get("skills", {})
    targets = []
    for name in names:
        rec = records.get(name)
        if not rec:
            print(f"跳过 {name}：未安装")
            continue
        if rec["kind"] == "local":
            print(f"跳过 {name}：没有登记上游来源，无法自动升级")
            continue
        targets.append(rec)

    if not targets:
        print("没有可升级的技能。")
        return 1

    print("升级计划：")
    for rec in targets:
        status = sstate.get(rec["name"], {}).get("status", "")
        print(f"  · {rec['name']:<28} {status or rec['kind']:<10} {upgrade_command(rec)}")

    if dry_run:
        return 0
    if not assume_yes:
        if not sys.stdin.isatty():
            print("\n非交互环境，请加 --yes 确认后重试。")
            return 1
        if input("\n确认执行？[y/N] ").strip().lower() not in ("y", "yes"):
            print("已取消。")
            return 1

    failed = []
    for rec in targets:
        cmd = upgrade_command(rec)
        print(f"\n→ {rec['name']}")
        print(f"  $ {cmd}")
        try:
            proc = subprocess.run(
                cmd, shell=True, cwd=str(ROOT), env=npx_env(),
                capture_output=True, text=True, timeout=420,
            )
        except subprocess.TimeoutExpired:
            print("  ✗ 超时")
            failed.append(rec["name"])
            continue
        output = (proc.stdout or "") + (proc.stderr or "")
        tail = [ln for ln in output.strip().splitlines() if ln.strip()][-12:]
        for ln in tail:
            print("    " + ln)
        if proc.returncode != 0:
            print(f"  ✗ 失败（exit {proc.returncode}）")
            failed.append(rec["name"])
        else:
            print("  ✓ 完成")

    print("\n重新检查上游状态 …")
    run_check(quiet=False)
    build_dashboard(quiet=False)
    if failed:
        print("失败：" + ", ".join(failed))
    print("提示：在 T3 Code 里执行 “Restart agent session” 或开新会话后，技能才会重新加载。")
    return 1 if failed else 0


# ---------------------------------------------------------------- weekly


def weekly_status():
    installed = WEEKLY_PLIST.exists()
    auto = False
    schedule = "每周一 09:00"
    if installed:
        try:
            text = WEEKLY_PLIST.read_text(encoding="utf-8")
            auto = "--auto-upgrade" in text
            h = re.search(r"<key>Hour</key>\s*<integer>(\d+)</integer>", text)
            m = re.search(r"<key>Minute</key>\s*<integer>(\d+)</integer>", text)
            if h and m:
                schedule = f"每周一 {int(h.group(1)):02d}:{int(m.group(1)):02d}"
        except Exception:
            pass
    return {"installed": installed, "autoUpgrade": auto, "schedule": schedule, "label": WEEKLY_LABEL}


def launchctl(args):
    try:
        return subprocess.run(["launchctl"] + args, capture_output=True, text=True, timeout=20)
    except Exception as exc:
        print(f"launchctl 调用失败：{exc}")
        return None


def install_weekly(hour, minute, auto_upgrade):
    WEEKLY_PLIST.parent.mkdir(parents=True, exist_ok=True)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    args = [sys.executable, str(ROOT / "skillctl.py"), "weekly-run"]
    if auto_upgrade:
        args.append("--auto-upgrade")
    arg_xml = "".join(f"        <string>{a}</string>\n" for a in args)
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>{WEEKLY_LABEL}</string>
    <key>ProgramArguments</key>
    <array>
{arg_xml}    </array>
    <key>StartCalendarInterval</key>
    <dict>
        <key>Weekday</key>
        <integer>1</integer>
        <key>Hour</key>
        <integer>{hour}</integer>
        <key>Minute</key>
        <integer>{minute}</integer>
    </dict>
    <key>RunAtLoad</key>
    <false/>
    <key>StandardOutPath</key>
    <string>{LOG_DIR / 'weekly.log'}</string>
    <key>StandardErrorPath</key>
    <string>{LOG_DIR / 'weekly.err.log'}</string>
    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string>
    </dict>
</dict>
</plist>
"""
    WEEKLY_PLIST.write_text(plist, encoding="utf-8")
    uid = os.getuid()
    launchctl(["bootout", f"gui/{uid}/{WEEKLY_LABEL}"])
    res = launchctl(["bootstrap", f"gui/{uid}", str(WEEKLY_PLIST)])
    launchctl(["enable", f"gui/{uid}/{WEEKLY_LABEL}"])
    ok = res is not None and res.returncode == 0
    print(f"每周检查已{'启用' if ok else '写入（launchctl 返回非 0）'}：{WEEKLY_PLIST}")
    if res is not None and res.returncode != 0 and res.stderr.strip():
        print(res.stderr.strip())
    print(f"时间：每周一 {hour:02d}:{minute:02d} · 自动升级：{'开' if auto_upgrade else '关'}")
    print(f"日志：{LOG_DIR / 'weekly.log'}")


def remove_weekly():
    uid = os.getuid()
    launchctl(["bootout", f"gui/{uid}/{WEEKLY_LABEL}"])
    if WEEKLY_PLIST.exists():
        WEEKLY_PLIST.unlink()
        print("每周检查已关闭。")
    else:
        print("每周检查未安装。")


def notify(title, message):
    safe = message.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
    try:
        subprocess.run(
            ["osascript", "-e", f'display notification "{safe}" with title "{title}" sound name "Glass"'],
            capture_output=True, timeout=15,
        )
    except Exception:
        pass


def weekly_run(auto_upgrade=False):
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    print(f"\n=== {now_iso()} weekly run (auto_upgrade={auto_upgrade}) ===")
    results = run_check(quiet=True)
    build_dashboard(quiet=True)
    updates = [r for r in results if r["status"] == "update"]
    if updates:
        names = ", ".join(r["name"] for r in updates[:4])
        more = f" 等 {len(updates)} 个" if len(updates) > 4 else ""
        notify("Skill 有可用更新", f"{names}{more}")
        print(f"可升级 {len(updates)} 个：{names}")
    else:
        print("没有发现可用更新。")
    if auto_upgrade and updates:
        targets = [r["name"] for r in updates if r["kind"] in ("tracked", "registered")]
        if targets:
            code = do_upgrade(targets, assume_yes=True)
            notify("Skill 自动升级", "完成" if code == 0 else "部分失败，请查看日志")
    print("=== done ===\n")


# ---------------------------------------------------------------- CLI


def cmd_list(args):
    rows = build_dashboard(quiet=True)["skills"]
    if args.filter:
        rows = [r for r in rows if r["status"] == args.filter or (args.filter == "t3" and r["t3"])]
    print(f"{'状态':<6} {'T3':<3} {'技能':<28} {'版本':<8} {'来源':<34} {'最新'}")
    print("─" * 110)
    for r in rows:
        status = STATUS_LABEL.get(r["status"], r["status"])
        src = (r["source"] or "—") + (" " + r["path"] if r["source"] and args.verbose else "")
        latest = fmt_date(r["latestDate"]) if r["latestDate"] else "—"
        print(
            pad(status, 6) + " " + ("●" if r["t3"] else " ").ljust(3) + " "
            + pad(truncate(r["name"], 27), 28) + " "
            + pad(r["version"] or "—", 8) + " "
            + pad(truncate(src, 33), 34) + " " + latest
        )
    print("─" * 110)
    c = {k: sum(1 for r in rows if r["status"] == k) for k in STATUS_LABEL}
    print(f"合计 {len(rows)} · 可升级 {c['update']} · 已最新 {c['current']} · 本地 {c['local']} · T3 已启用 {sum(1 for r in rows if r['t3'])}")
    return 0


def cmd_check(args):
    started = time.time()
    results = run_check(quiet=args.quiet)
    build_dashboard(quiet=True)
    updates = [r for r in results if r["status"] == "update"]
    errors = [r for r in results if r["status"] in ("unknown", "error")]
    if not args.quiet:
        print(f"完成，用时 {time.time() - started:.1f}s · 可升级 {len(updates)} · 待确认 {len(errors)}")
        for r in updates:
            print(f"  ↑ {r['name']:<28} {r['source']:<34} {short(r.get('latest_commit'))}  {fmt_date(r.get('latest_date'))}")
        if errors:
            print("  待确认：" + ", ".join(r["name"] + (" (" + r["error"] + ")" if r.get("error") else "") for r in errors[:8]))
        print(f"面板：{DASH_FILE}")
    if args.exit_code and updates:
        return 10
    return 0


def cmd_upgrade(args):
    names = args.names or []
    if args.all:
        state = load_json(STATE_FILE, {}).get("skills", {})
        names = [n for n, s in state.items() if s.get("status") == "update"]
        if not names:
            print("当前没有标记为可升级的技能。先运行 `python3 skillctl.py check`。")
            return 0
    if not names:
        print("用法：skillctl.py upgrade <name>... | --all [--yes] [--dry-run]")
        return 1
    return do_upgrade(names, assume_yes=args.yes, dry_run=args.dry_run)


def cmd_weekly(args):
    if args.remove:
        remove_weekly()
        return 0
    if args.status:
        st = weekly_status()
        print(f"每周检查：{'已启用' if st['installed'] else '未启用'} · {st['schedule']} · 自动升级：{'开' if st['autoUpgrade'] else '关'}")
        print(f"plist：{WEEKLY_PLIST}")
        print(f"最近检查：{fmt_date(load_json(STATE_FILE, {}).get('checked_at'), True)}")
        print(f"日志：{LOG_DIR / 'weekly.log'}")
        return 0
    hour, minute = (int(x) for x in args.time.split(":"))
    install_weekly(hour, minute, args.auto_upgrade)
    return 0


def main():
    parser = argparse.ArgumentParser(description="T3 Code 技能清单 / 更新检查 / 升级")
    sub = parser.add_subparsers(dest="cmd")

    p_list = sub.add_parser("list", help="打印技能清单")
    p_list.add_argument("--filter", choices=["update", "current", "local", "unknown", "error", "t3"])
    p_list.add_argument("-v", "--verbose", action="store_true")

    p_check = sub.add_parser("check", help="检查上游更新（提交级）")
    p_check.add_argument("-q", "--quiet", action="store_true")
    p_check.add_argument("--exit-code", action="store_true", help="有更新时返回 10")

    p_up = sub.add_parser("upgrade", help="手动升级")
    p_up.add_argument("names", nargs="*")
    p_up.add_argument("--all", action="store_true", help="升级所有标记为可升级的技能")
    p_up.add_argument("-y", "--yes", action="store_true")
    p_up.add_argument("--dry-run", action="store_true")

    sub.add_parser("dashboard", help="根据最近一次检查生成 dashboard.html")

    p_week = sub.add_parser("weekly", help="每周自动检查")
    p_week.add_argument("--install", action="store_true")
    p_week.add_argument("--remove", action="store_true")
    p_week.add_argument("--status", action="store_true")
    p_week.add_argument("--time", default="09:00")
    p_week.add_argument("--auto-upgrade", action="store_true")

    p_run = sub.add_parser("weekly-run")
    p_run.add_argument("--auto-upgrade", action="store_true")

    args = parser.parse_args()
    if args.cmd == "list":
        return cmd_list(args)
    if args.cmd == "check":
        return cmd_check(args)
    if args.cmd == "upgrade":
        return cmd_upgrade(args)
    if args.cmd == "dashboard":
        build_dashboard()
        return 0
    if args.cmd == "weekly":
        if not (args.remove or args.status or args.install):
            args.install = True
        return cmd_weekly(args)
    if args.cmd == "weekly-run":
        weekly_run(args.auto_upgrade)
        return 0
    parser.print_help()
    return 1


HTML_TEMPLATE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>T3 Code · Skill 清单</title>
<style>
  :root{
    --bg:#0a0b0e; --panel:#0f1116; --panel2:#12151b; --line:#22262f; --line2:#1a1d24;
    --text:#e8eaf0; --muted:#8a91a3; --dim:#5f6678;
    --accent:#6f8cff; --green:#3ddc97; --amber:#f2b544; --red:#ff6b6b; --violet:#a78bfa;
    --mono:"SF Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  }
  *{box-sizing:border-box}
  html,body{margin:0;padding:0}
  body{
    color:var(--text); font:14px/1.5 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
    background:
      radial-gradient(900px 520px at 8% -12%, rgba(111,140,255,.16), transparent 62%),
      radial-gradient(720px 420px at 96% -4%, rgba(61,220,151,.07), transparent 58%),
      var(--bg);
    -webkit-font-smoothing:antialiased;
  }
  .wrap{max-width:1240px;margin:0 auto;padding:38px 28px 64px}
  header.top{margin-bottom:26px}
  .brandline{font-size:10.5px;letter-spacing:.16em;color:var(--dim);font-weight:650;display:flex;align-items:center;gap:8px}
  .brandline .mark{color:var(--accent);font-size:11px}
  .titlerow{display:flex;align-items:flex-end;justify-content:space-between;gap:24px;margin-top:8px}
  h1{font-size:30px;line-height:1.15;margin:0;font-weight:660;letter-spacing:-.02em}
  .sub{margin:8px 0 0;color:var(--muted);font-size:12.5px}
  .actions{display:flex;gap:9px;flex-shrink:0}
  .btn{
    appearance:none;border:1px solid var(--line);background:var(--panel2);color:var(--text);
    padding:9px 14px;border-radius:10px;font-size:12.5px;font-weight:560;cursor:pointer;
    display:inline-flex;align-items:center;gap:7px;transition:.15s ease;
  }
  .btn:hover{border-color:#343a47;background:#171b23}
  .btn.primary{background:linear-gradient(180deg,#7f99ff,#5f7df2);border-color:#7f99ff;color:#0a0c12;font-weight:650;box-shadow:0 6px 20px rgba(96,125,242,.22)}
  .btn.primary:hover{filter:brightness(1.06)}
  .btn:disabled{opacity:.55;cursor:default}
  .btn .icon{display:inline-block;font-size:14px;line-height:1}
  .btn.busy .icon{animation:spin .9s linear infinite}
  @keyframes spin{to{transform:rotate(360deg)}}
  .stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
  .stat{position:relative;background:linear-gradient(180deg,#12151b,#0e1015);border:1px solid var(--line);border-radius:14px;padding:15px 17px 14px;overflow:hidden}
  .stat::after{content:"";position:absolute;left:12%;right:12%;top:0;height:1px;background:linear-gradient(90deg,transparent,rgba(255,255,255,.14),transparent)}
  .stat .k{font-size:11px;color:var(--muted);letter-spacing:.02em}
  .stat .v{font-size:27px;font-weight:650;letter-spacing:-.02em;margin-top:3px;font-variant-numeric:tabular-nums}
  .stat .hint{font-size:10.5px;color:var(--dim);margin-top:2px}
  .stat .v.green{color:var(--green)} .stat .v.amber{color:var(--amber)} .stat .v.violet{color:var(--violet)}
  .panel{margin-top:18px;border:1px solid var(--line);border-radius:16px;background:var(--panel);overflow:hidden;box-shadow:0 20px 50px rgba(0,0,0,.22)}
  .controls{display:flex;align-items:center;gap:12px;padding:14px 16px;border-bottom:1px solid var(--line2);flex-wrap:wrap}
  .search{flex:1;min-width:210px;max-width:420px;display:flex;align-items:center;gap:8px;background:#090b0f;border:1px solid var(--line);border-radius:9px;height:36px;padding:0 11px}
  .search span{color:var(--dim);font-size:15px}
  .search input{flex:1;background:transparent;border:0;outline:none;color:var(--text);font-size:12.5px}
  .search input::placeholder{color:#565d6e}
  .chips{display:flex;gap:7px;flex-wrap:wrap;margin-left:auto}
  .chip{border:1px solid var(--line);background:transparent;color:var(--muted);border-radius:999px;padding:6px 11px;font-size:11.5px;cursor:pointer;transition:.15s;display:inline-flex;gap:6px;align-items:center}
  .chip:hover{color:var(--text);border-color:#343a47}
  .chip.on{background:rgba(111,140,255,.12);border-color:rgba(111,140,255,.45);color:#c3d0ff}
  .chip b{font-weight:600;color:inherit;font-variant-numeric:tabular-nums}
  .meta{display:flex;gap:18px;align-items:center;padding:9px 18px;color:var(--dim);font-size:11px;border-bottom:1px solid var(--line2)}
  .meta .amber{color:var(--amber)}
  .progress{height:2px;background:transparent}
  .progress .bar{height:2px;width:0;background:linear-gradient(90deg,#5f7df2,#3ddc97);transition:width .18s ease}
  .tablewrap{overflow-x:auto}
  table{width:100%;border-collapse:collapse;min-width:900px}
  th{font-size:10.5px;text-transform:uppercase;letter-spacing:.07em;color:var(--dim);text-align:left;font-weight:600;padding:10px 14px;background:#0d0f14;border-bottom:1px solid var(--line2);white-space:nowrap}
  td{padding:13px 14px;border-bottom:1px solid var(--line2);vertical-align:top}
  tbody tr:hover{background:#12151c}
  tbody tr:last-child td{border-bottom:0}
  tr.row-update td{background:rgba(242,181,68,.028)}
  tr.row-update td:first-child{box-shadow:inset 2px 0 0 rgba(242,181,68,.55)}
  tr.row-update:hover td{background:rgba(242,181,68,.055)}
  .skillcell{max-width:430px}
  .namerow{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .name{font-weight:620;font-size:13.5px;letter-spacing:-.01em}
  .ver{font-family:var(--mono);font-size:10px;color:#9aa3b8;background:#191d26;border:1px solid #262b36;border-radius:5px;padding:1px 5px}
  .t3badge{font-size:9.5px;font-weight:700;letter-spacing:.06em;color:#06251a;background:var(--green);border-radius:4px;padding:1px 5px}
  .t3off{width:5px;height:5px;border-radius:50%;background:#3a4050;display:inline-block}
  .desc{color:var(--muted);font-size:11.8px;line-height:1.55;margin-top:5px;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}
  .src a{color:#aabfff;text-decoration:none;font-size:12px;border-bottom:1px dashed rgba(170,191,255,.28)}
  .src a:hover{color:#cdd9ff;border-bottom-color:rgba(205,217,255,.6)}
  .path{font-family:var(--mono);font-size:10px;color:var(--dim);margin-top:4px;max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .commit{font-family:var(--mono);font-size:11.5px;color:#c6ccda;white-space:nowrap}
  .cdate{font-size:10px;color:var(--dim);margin-top:3px;font-family:-apple-system,sans-serif;white-space:nowrap}
  .pill{display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border-radius:999px;font-size:11px;font-weight:560;border:1px solid transparent;white-space:nowrap}
  .pill i{width:5px;height:5px;border-radius:50%;background:currentColor;display:inline-block}
  .st-update{color:#ffd08a;background:rgba(242,181,68,.1);border-color:rgba(242,181,68,.32)}
  .st-current{color:#8ceac0;background:rgba(61,220,151,.08);border-color:rgba(61,220,151,.22)}
  .st-local{color:#a7aebe;background:rgba(138,145,163,.08);border-color:#2b303b}
  .st-unknown{color:#a9b1c4;background:rgba(138,145,163,.07);border-color:#2b303b}
  .st-error{color:#ffa3a3;background:rgba(255,107,107,.08);border-color:rgba(255,107,107,.28)}
  .note{font-size:10px;color:var(--dim);margin-top:5px;max-width:170px;line-height:1.4}
  .mini{background:transparent;border:1px solid var(--line);color:#c3c9d8;border-radius:7px;padding:5px 9px;font-size:10.8px;cursor:pointer;transition:.15s;white-space:nowrap}
  .mini:hover{border-color:rgba(111,140,255,.55);color:#dbe4ff;background:rgba(111,140,255,.08)}
  .muted{color:var(--dim)}
  .mono{font-family:var(--mono)}
  .empty{padding:38px;text-align:center;color:var(--dim);font-size:12px}
  footer{display:grid;grid-template-columns:1.1fr 1fr;gap:12px;margin-top:18px}
  .card{border:1px solid var(--line);border-radius:14px;background:var(--panel);padding:15px 17px}
  .card-k{font-size:10.5px;letter-spacing:.08em;text-transform:uppercase;color:var(--dim);font-weight:650}
  .week{font-size:13px;margin-top:6px;display:flex;align-items:center;gap:7px}
  .dot{width:6px;height:6px;border-radius:50%;display:inline-block}
  .dot.green{background:var(--green);box-shadow:0 0 0 3px rgba(61,220,151,.12)}
  .dot.gray{background:#4a5162}
  .weeknote{font-size:11px;color:var(--muted);margin-top:5px}
  pre{margin:8px 0 0;font-family:var(--mono);font-size:10.6px;line-height:1.75;color:#aeb6c8;white-space:pre-wrap;word-break:break-all}
  .footnote{margin-top:16px;font-size:10.5px;color:var(--dim);line-height:1.7}
  .toast{position:fixed;left:50%;bottom:26px;transform:translate(-50%,14px);background:#171b23;border:1px solid #333a49;color:var(--text);padding:9px 14px;border-radius:10px;font-size:12px;opacity:0;pointer-events:none;transition:.2s ease;box-shadow:0 14px 40px rgba(0,0,0,.45);z-index:20}
  .toast.show{opacity:1;transform:translate(-50%,0)}
  @media (max-width:900px){
    .wrap{padding:26px 16px 48px}
    .stats{grid-template-columns:repeat(2,1fr)}
    .titlerow{flex-direction:column;align-items:flex-start}
    .actions{width:100%}
    .btn{flex:1;justify-content:center}
    footer{grid-template-columns:1fr}
    .skillcell{max-width:280px}
  }
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div class="brandline"><span class="mark">◆</span> SKILLS · T3 CODE</div>
    <div class="titlerow">
      <div>
        <h1>技能清单</h1>
        <p class="sub" id="subtitle">读取中…</p>
      </div>
      <div class="actions">
        <button id="refresh" class="btn primary"><span class="icon">↻</span><span id="refreshLabel">刷新检查</span></button>
        <button id="copyAll" class="btn">复制全部升级命令</button>
      </div>
    </div>
  </header>

  <section class="stats">
    <div class="stat"><div class="k">技能总数</div><div class="v" id="s-total">—</div><div class="hint">已安装到 ~/.agents/skills</div></div>
    <div class="stat"><div class="k">T3 已启用</div><div class="v green" id="s-t3">—</div><div class="hint">已链接进 ~/.t3/skills</div></div>
    <div class="stat"><div class="k">可升级</div><div class="v amber" id="s-update">—</div><div class="hint" id="s-update-hint">上游有新提交</div></div>
    <div class="stat"><div class="k">已最新</div><div class="v" id="s-current">—</div><div class="hint">与上游一致</div></div>
  </section>

  <section class="panel">
    <div class="controls">
      <label class="search"><span>⌕</span><input id="q" placeholder="搜索名称、描述、来源…" autocomplete="off" spellcheck="false"></label>
      <div class="chips" id="chips"></div>
    </div>
    <div class="meta"><span id="checked">尚未做提交级检查</span><span id="quick"></span></div>
    <div class="progress"><div class="bar" id="bar"></div></div>
    <div class="tablewrap">
      <table>
        <thead><tr><th>技能</th><th>上游来源</th><th>已装</th><th>上游最新</th><th>状态</th><th>操作</th></tr></thead>
        <tbody id="rows"></tbody>
      </table>
      <div class="empty" id="empty" style="display:none">没有匹配的技能</div>
    </div>
  </section>

  <footer>
    <div class="card">
      <div class="card-k">每周自动检查</div>
      <div class="week" id="week">—</div>
      <div class="weeknote" id="weeknote"></div>
      <pre id="weekcmds"></pre>
    </div>
    <div class="card">
      <div class="card-k">手动命令</div>
      <pre id="cmds"></pre>
    </div>
  </footer>
  <div class="footnote" id="footnote"></div>
</div>
<div class="toast" id="toast"></div>

<script>
const DATA = __DATA_JSON__;
const ORDER = {update:0, unknown:1, error:2, current:3, local:4};
const HASH_MODE = (window.crypto && crypto.subtle) ? 'sha' : 'fnv';
let filter = 'all', query = '', lastQuick = '';

const $ = id => document.getElementById(id);
const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const shortSha = s => s ? s.slice(0, 7) : '—';
const fmtDay = iso => {
  if (!iso) return '—';
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  const p = n => String(n).padStart(2, '0');
  return d.getFullYear() + '-' + p(d.getMonth()+1) + '-' + p(d.getDate());
};
const fmtTime = iso => {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d)) return iso;
  const p = n => String(n).padStart(2, '0');
  return p(d.getMonth()+1) + '-' + p(d.getDate()) + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
};

function counts() {
  const c = {all: DATA.skills.length, t3: 0, update: 0, current: 0, local: 0, unknown: 0, error: 0};
  for (const r of DATA.skills) {
    if (r.t3) c.t3++;
    c[r.status] = (c[r.status] || 0) + 1;
  }
  return c;
}

function statusPill(r) {
  const map = {
    update: ['st-update', '可升级'], current: ['st-current', '已最新'],
    local: ['st-local', '本地'], unknown: ['st-unknown', '待确认'], error: ['st-error', '检查失败']
  };
  const m = map[r.status] || map.unknown;
  return '<span class="pill ' + m[0] + '"><i></i>' + m[1] + '</span>';
}

function noteFor(r) {
  if (r.live === 'local') return '本地有改动';
  if (r.status === 'update') {
    if (r.live === 'same') return 'SKILL.md 一致，资源文件可能变更';
    return r.diffOnly ? 'SKILL.md 与上游不同' : '上游有新提交';
  }
  if (r.status === 'current') {
    if (r.localModified) return '本地有改动';
    return r.live === 'diff' ? '内容与上游不同' : '与上游一致';
  }
  if (r.status === 'local') return '无上游登记，无法自动检查';
  if (r.status === 'error') return r.error || '网络错误';
  return r.error || '尚未检查';
}

function rowHtml(r) {
  const src = r.source
    ? '<a href="' + esc(r.sourceUrl) + '" target="_blank" rel="noreferrer">' + esc(r.source) + '</a>'
      + '<div class="path" title="' + esc(r.path) + '">' + esc((r.branch || '') + ' · ' + (r.path || '')) + '</div>'
    : '<span class="muted">本地 / 手动安装</span>';
  const installed = r.installedCommit
    ? '<div class="commit">' + esc(shortSha(r.installedCommit)) + '</div><div class="cdate">' + esc(fmtDay(r.installedAt)) + '</div>'
    : '<div class="commit muted" title="未登记安装提交，按 SKILL.md 内容与上游比对">本地副本</div><div class="cdate">' + esc(fmtDay(r.localMtime)) + '</div>';
  const latest = r.latestCommit
    ? '<div class="commit">' + esc(shortSha(r.latestCommit)) + '</div><div class="cdate">' + esc(fmtDay(r.latestDate)) + '</div>'
    : '<div class="commit muted">—</div><div class="cdate">—</div>';
  const action = r.status === 'update' && r.upgradeCmd
    ? '<button class="mini" data-cmd="' + esc(r.upgradeCmd) + '">复制升级</button>'
    : '<span class="muted">—</span>';
  const badge = r.t3 ? '<span class="t3badge">T3</span>' : '<span class="t3off" title="未链接到 T3 Code"></span>';
  return '<tr class="row-' + r.status + '">'
    + '<td class="skillcell"><div class="namerow"><span class="name">' + esc(r.name) + '</span>'
      + (r.version ? '<span class="ver">v' + esc(r.version) + '</span>' : '') + badge + '</div>'
      + '<div class="desc" title="' + esc(r.desc) + '">' + esc(r.desc || '（无描述）') + '</div></td>'
    + '<td class="src">' + src + '</td>'
    + '<td>' + installed + '</td>'
    + '<td>' + latest + '</td>'
    + '<td>' + statusPill(r) + '<div class="note" title="' + esc(noteFor(r)) + '">' + esc(noteFor(r)) + '</div></td>'
    + '<td>' + action + '</td>'
  + '</tr>';
}

function render() {
  const q = query.trim().toLowerCase();
  const rows = DATA.skills.filter(r => {
    if (filter === 't3' && !r.t3) return false;
    if (filter !== 'all' && filter !== 't3' && r.status !== filter) return false;
    if (!q) return true;
    return (r.name + ' ' + r.title + ' ' + r.desc + ' ' + r.source).toLowerCase().includes(q);
  }).sort((a, b) => (ORDER[a.status] ?? 9) - (ORDER[b.status] ?? 9) || (b.t3 - a.t3) || a.name.localeCompare(b.name));

  $('rows').innerHTML = rows.map(rowHtml).join('');
  $('empty').style.display = rows.length ? 'none' : 'block';

  const c = counts();
  $('s-total').textContent = c.all;
  $('s-t3').textContent = c.t3;
  $('s-update').textContent = c.update;
  $('s-current').textContent = c.current;
  $('s-update-hint').textContent = c.update ? '选择行复制升级命令' : '上游没有新提交';
  $('subtitle').textContent = '共 ' + c.all + ' 个技能 · ' + c.t3 + ' 个已在 T3 Code 启用 · ' + c.update + ' 个可升级';

  const chips = [
    ['all', '全部'], ['update', '可升级'], ['current', '已最新'],
    ['local', '本地'], ['t3', 'T3 已启用']
  ];
  $('chips').innerHTML = chips.map(([id, label]) => {
    const n = id === 't3' ? c.t3 : c[id] || 0;
    return '<button class="chip ' + (filter === id ? 'on' : '') + '" data-filter="' + id + '">' + label + ' <b>' + n + '</b></button>';
  }).join('');

  $('checked').textContent = DATA.checkedAt ? '提交级检查：' + fmtTime(DATA.checkedAt) : '尚未做提交级检查 · 运行 skillctl check';
  $('quick').textContent = lastQuick;
  $('quick').className = lastQuick ? 'amber' : '';
}

function toast(msg) {
  const el = $('toast');
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(window.__toastT);
  window.__toastT = setTimeout(() => el.classList.remove('show'), 2200);
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (e) {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch (err) {}
    document.body.removeChild(ta);
    return ok;
  }
}

async function hashBytes(buf) {
  if (HASH_MODE === 'sha') {
    const d = await crypto.subtle.digest('SHA-256', buf);
    return Array.from(new Uint8Array(d)).map(b => b.toString(16).padStart(2, '0')).join('');
  }
  const u = new Uint8Array(buf);
  let h = 0x811c9dc5;
  for (let i = 0; i < u.length; i++) { h ^= u[i]; h = Math.imul(h, 0x01000193) >>> 0; }
  return h.toString(16).padStart(8, '0');
}

async function quickRefresh() {
  const targets = DATA.skills.filter(r => r.rawUrl);
  if (!targets.length) { toast('没有可在线比对的技能'); return; }
  const btn = $('refresh'), label = $('refreshLabel'), bar = $('bar');
  btn.disabled = true; btn.classList.add('busy');
  let done = 0, upd = 0, localdiff = 0, same = 0, fail = 0;
  const queue = targets.slice();

  async function worker() {
    while (queue.length) {
      const r = queue.shift();
      try {
        const res = await fetch(r.rawUrl + '?t=' + Date.now(), {cache: 'no-store'});
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const buf = await res.arrayBuffer();
        const h = await hashBytes(buf);
        const expected = HASH_MODE === 'sha' ? r.localHashSha : r.localHashFnv;
        if (h === expected) {
          same++;
          r.live = 'same';
          if (r.status !== 'update') r.status = 'current';
        } else {
          const upstreamNewer = r.latestDate && r.localMtime && new Date(r.latestDate) > new Date(r.localMtime);
          if (upstreamNewer || !r.latestDate) {
            upd++;
            r.live = 'diff';
            r.status = 'update';
          } else {
            localdiff++;
            r.live = 'local';
          }
        }
      } catch (e) {
        fail++;
        r.live = 'error';
      }
      done++;
      bar.style.width = (done / targets.length * 100) + '%';
      label.textContent = '刷新中 ' + done + '/' + targets.length;
    }
  }
  await Promise.all(Array.from({length: 6}, worker));
  btn.disabled = false; btn.classList.remove('busy');
  label.textContent = '刷新检查';
  bar.style.width = '0';
  lastQuick = '快速比对 ' + fmtTime(new Date().toISOString()) + '：' + upd + ' 个上游更新 · ' + localdiff + ' 个本地改动 · ' + same + ' 个一致' + (fail ? ' · ' + fail + ' 个失败' : '');
  render();
  toast('比对完成：' + upd + ' 个上游更新，' + same + ' 个一致');
}

function copyAll() {
  const cmds = DATA.skills.filter(r => r.status === 'update' && r.upgradeCmd).map(r => r.upgradeCmd);
  if (!cmds.length) { toast('当前没有可升级的技能'); return; }
  copyText(cmds.join('\n')).then(ok => toast(ok ? '已复制 ' + cmds.length + ' 条升级命令' : '复制失败'));
}

document.addEventListener('click', e => {
  const chip = e.target.closest('[data-filter]');
  if (chip) { filter = chip.dataset.filter; render(); return; }
  const cmd = e.target.closest('[data-cmd]');
  if (cmd) {
    copyText(cmd.dataset.cmd).then(ok => toast(ok ? '命令已复制，粘贴到终端执行' : '复制失败'));
  }
});

$('refresh').addEventListener('click', quickRefresh);
$('copyAll').addEventListener('click', copyAll);
$('q').addEventListener('input', e => { query = e.target.value; render(); });
document.addEventListener('keydown', e => {
  if (e.key === '/' && document.activeElement !== $('q')) { e.preventDefault(); $('q').focus(); }
});

(function footer() {
  const w = DATA.weekly || {};
  $('week').innerHTML = (w.installed ? '<span class="dot green"></span>已开启 · ' + esc(w.schedule) : '<span class="dot gray"></span>未开启')
    + (w.installed ? ' · 自动升级：' + (w.autoUpgrade ? '开' : '关') : '');
  $('weeknote').textContent = w.installed
    ? '每周自动检查并刷新本页面；有更新时发送系统通知。'
    : '运行下面的命令即可开启每周一自动检查。';
  $('weekcmds').textContent = w.installed
    ? 'python3 ' + DATA.root + '/skillctl.py weekly --status'
    : 'python3 ' + DATA.root + '/skillctl.py weekly --install';
  $('cmds').textContent = [
    'python3 ' + DATA.root + '/skillctl.py check',
    'python3 ' + DATA.root + '/skillctl.py upgrade --all --yes',
    'python3 ' + DATA.root + '/skillctl.py upgrade <name> --yes'
  ].join('\n');
  $('footnote').textContent = '“刷新检查”会用 raw.githubusercontent.com 比对每个技能的 SKILL.md，'
    + '完整提交级检查请运行 skillctl check。升级完成后，在 T3 Code 执行 Restart agent session 才会加载新版本。';
})();

render();
</script>
</body>
</html>
"""

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\n已中断")
        sys.exit(130)
