# workflow-cli

三个从 AIGC 商业动画生产与多智能体日常维护中提炼出来的 CLI 工具。

## 1. `flow_prep.py` — Google Flow / 图生视频素材预处理

```bash
# 自动识别中心白底分割线，将 2x2 场景四宫格切成 4 张 1920x1080 单图
python3 flow_prep.py grid2x2 sheet_2x2.png -o out_grid --target-size 1920x1080 --json

# 自动切分白底三/四视图角色设定图
python3 flow_prep.py views character_4view.png -o out_views --pad 20 --json

# 将非标比例图片归一化为严格整数画布（pad 保留全图不裁切）
python3 flow_prep.py normalize odd_frame.png -o out_norm --size 1920x1080 --mode pad
```

依赖：`Pillow`

## 2. `media_qc.py` — 交付成片与图片硬核质检

```bash
# 检测严格整数分辨率（如 uhd-4k = 3840x2160、fhd-1080p = 1920x1080）
python3 media_qc.py delivery_dir --preset uhd-4k --report qc_report.md

# 深度检测：叠加 ffmpeg 黑帧、静音区间与末尾 5s 响度跌落检测
python3 media_qc.py final.mov --preset uhd-4k --deep --strict
```

依赖：`Pillow`；视频检查需要本机 `ffprobe` / `ffmpeg`。

## 3. `skill_sync.py` — 跨平台 AI Skills 矩阵体检与安全同步

```bash
# 生成离线可搜索的跨平台技能矩阵 HTML
python3 skill_sync.py matrix --html skill_matrix.html

# 体检断链、缺失 SKILL.md、frontmatter 与内容 SHA 漂移
python3 skill_sync.py doctor

# 干跑预览安全软链同步（加 --apply 才真实落盘）
python3 skill_sync.py sync --from ~/.agents/skills --to t3 --all
```

可通过 `--workspace /path/to/.agents/skills` 或环境变量 `SKILL_SYNC_WORKSPACE` 额外纳入指定工作区的技能目录。

## 自检测试

```bash
python3 -m unittest tests/test_workflow_tools.py -v
```
