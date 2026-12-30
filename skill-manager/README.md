# T3 Code Skill 清单

把本机所有 agent 技能汇总成一份清单，检查 GitHub 上游是否有新提交，并支持手动或每周自动检查。

- 技能真身：`~/.agents/skills/<name>/SKILL.md`
- T3 Code 实际加载：`~/.t3/skills/`（软链）
- 安装登记：`~/.agents/.skill-lock.json`（`skills` CLI 维护）

## 快速开始

```bash
cd /path/to/skill-manager

python3 skillctl.py check       # 检查上游更新，并刷新 dashboard.html
python3 skillctl.py list        # 终端里看清单
python3 skillctl.py dashboard   # 只重新生成面板
open dashboard.html             # 用浏览器打开完整面板
```

面板里可以搜索、按状态筛选、点「刷新检查」即时比对，或复制单条/全部升级命令。

## 每周自动检查

已安装 launchd 任务，每周一 09:00 自动检查；发现更新时先发 macOS 通知，再自动升级已登记上游的技能，并刷新面板。升级失败会再发通知提示查看日志。

```bash
python3 skillctl.py weekly --status          # 查看状态
python3 skillctl.py weekly --install         # 开启（默认周一 09:00，只检查不升级）
python3 skillctl.py weekly --install --auto-upgrade   # 开启并自动升级
python3 skillctl.py weekly --remove          # 关闭
```

日志：`logs/weekly.log`、`logs/weekly.err.log`

## 手动升级

```bash
python3 skillctl.py upgrade --dry-run gflow-cli   # 先看会执行什么
python3 skillctl.py upgrade gflow-cli --yes
python3 skillctl.py upgrade --all --yes           # 升级所有标记为「可升级」的
```

升级后会重新检查并刷新面板。在 T3 Code 里执行 **Restart agent session**（或开新会话）后技能才会重新加载。

## 三种来源

| 类型 | 判定 | 能否自动检查 | 升级方式 |
| --- | --- | --- | --- |
| `tracked` | `~/.agents/.skill-lock.json` 有登记 | 是，按提交比较 | `skills update <name>` |
| `registered` | `sources.json` 里手工补充了上游 | 是，按提交日期 + SKILL.md 比对 | `skills add <repo 子目录 URL>` |
| `local` | 两边都没有 | 否 | 需要自己更新 |

`sources.json` 适用于「技能装在本地，但不是通过 `skills` CLI 安装」的情况。格式：

```json
{
  "skill-name": {
    "source": "owner/repo",
    "path": "仓库里技能目录的路径"
  }
}
```

路径必须指向包含 `SKILL.md` 的目录。登记后即可参与检查和升级。

## 刷新是怎么判断的

- **提交级检查**（`check` / 每周任务）：读取 GitHub 的 commit atom feed，拿到该技能目录最后一次提交的 SHA 和时间，与安装提交比较。不走 API，不受 60 次/小时限制。
- **面板上的「刷新检查」**：从 `raw.githubusercontent.com` 拉取每个技能最新的 `SKILL.md`，和本地做 SHA-256 比对，所以能即时看到内容变化；只比对 `SKILL.md`，完整判断仍以 `check` 为准。
- 对于 `registered` 技能，如果上游最后一次提交早于本地文件时间，会标成「本地有改动」而不是「可升级」，避免覆盖本地自定义。

## 文件

- `skillctl.py`：全部逻辑
- `state.json`：最近一次检查结果（含每个仓库的默认分支）
- `sources.json`：未登记技能的上游补充
- `dashboard.html`：生成的面板（自包含，可离线打开）
- `logs/`：每周任务日志

## 备注

- 使用前先复制 `sources.example.json` 为 `sources.json`（也可按需增删自己的上游登记）。
- 本地没有登记上游的技能（`local`）无法自动判断新版本；如果需要覆盖，先在 `sources.json` 里补一条。
- `registered` 的升级会用上游内容覆盖本地改动，升级前可用 `--dry-run` 或先备份该目录。
- 检查依赖 `git ls-remote` 和 GitHub 公共页面，不需要 token。
- 只检查已安装到 `~/.agents/skills` 的技能；要启用某个技能到 T3 Code，用 `~/.t3/bin/t3-add-skill <name>`。
