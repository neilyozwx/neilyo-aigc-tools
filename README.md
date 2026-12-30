# neilyo-aigc-tools

面向 **多智能体 Skills 管理** 与 **AIGC 视频交付流水线** 的轻量 Python CLI 工具集。核心逻辑仅依赖 Python 标准库（`flow_prep.py` 与 `media_qc.py` 的图像处理需要 Pillow，视频深度检测调用本机 `ffmpeg` / `ffprobe`）。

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

## License

[MIT](LICENSE)
