# neilyo-aigc-tools

<p>
  <img src="https://img.shields.io/badge/Author-Neilyo%20(@neilyozwx)-181C24?style=flat-square" alt="Author" />
  <img src="https://img.shields.io/badge/Code-Apache--2.0-3B82F6?style=flat-square" alt="Code Apache-2.0" />
  <img src="https://img.shields.io/badge/Docs-CC%20BY%204.0-2E6F95?style=flat-square" alt="Docs CC BY 4.0" />
  <img src="https://img.shields.io/badge/Commercial-Attribution%20Required-16A34A?style=flat-square" alt="Commercial Attribution Required" />
</p>

面向 **多智能体 Skills 管理** 与 **AIGC 视频交付流水线** 的轻量 Python CLI 工具集。核心逻辑仅依赖 Python 标准库（`flow_prep.py` 与 `media_qc.py` 的图像处理需要 Pillow，视频深度检测调用本机 `ffmpeg` / `ffprobe`）。

> 配套方法论与 7 个官方 Skills 总仓：[`neilyozwx/neilyo-skills`](https://github.com/neilyozwx/neilyo-skills)

## 目录结构

| 模块 | 说明 |
| :--- | :--- |
| [`skill-manager/`](skill-manager/README.md) | `skillctl.py`：汇总本机 Agent Skills，基于 GitHub atom feed / `SKILL.md` SHA-256 检查上游更新，生成离线 `dashboard.html` 面板，支持一键升级与 macOS `launchd` 周检 |
| [`workflow-cli/`](workflow-cli/README.md) | • `flow_prep.py`：`2×2` 场景四宫格切图、白底三/四视图单角色切分、严格整数画布归一化<br>• `media_qc.py`：交付硬核质检（像素漂移、编码格式、黑帧、静音、尾 5s 响度跌落）<br>• `skill_sync.py`：跨平台（`.agents` / `.t3` / `.codex` / `.workbuddy` / `.claude`）技能矩阵体检与干跑安全软链同步 |

## 快速验证

```bash
python3 -m py_compile skill-manager/skillctl.py workflow-cli/flow_prep.py workflow-cli/media_qc.py workflow-cli/skill_sync.py
python3 -m unittest workflow-cli/tests/test_workflow_tools.py -v
```

## 授权与商用署名规范 / License & Commercial Attribution

- **代码与脚本**：[`Apache-2.0`](LICENSE)（Apache License, Version 2.0）
- **文档与说明**：[`CC BY 4.0`](LICENSE-CC-BY-4.0)（Creative Commons Attribution 4.0 International）
- **强制署名文件**：[`NOTICE`](NOTICE)

个人与商业均可免费使用；**用于商业交付、二次分发、公开演示或整合进付费产品/课程时，必须保留 `NOTICE` 并显著注明原作者 `Neilyo (@neilyozwx)` 及仓库链接**：

- **中文**：
  > 本项目/工具链部分模块基于 Neilyo (`@neilyozwx`) 开源的 **Neilyo AIGC Tools**（https://github.com/neilyozwx/neilyo-aigc-tools），遵循 Apache-2.0 / CC BY 4.0 协议。
- **English**:
  > Portions of this toolchain/project are based on **Neilyo AIGC Tools** by Neilyo (`@neilyozwx`) — https://github.com/neilyozwx/neilyo-aigc-tools (Apache-2.0 / CC BY 4.0).
