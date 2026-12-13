# 游戏实况选片与剪辑

`$edit-gameplay` 是一个给 Codex 用的游戏视频剪辑 Skill。它从长录像里找出值得看的操作、失误、意外和小动作，剪掉重复的等待，保留游戏原声和重要剧情。每集按实际游玩进度自然收尾，不设固定时长。

## 安装

1. 下载或克隆仓库，将 [edit-gameplay](edit-gameplay/) 整个文件夹复制到本机的 Codex Skills 目录。默认路径为 `~/.codex/skills/edit-gameplay/`，其中应直接包含 `SKILL.md`。如果已设置 `CODEX_HOME`，使用该目录下的 `skills/`。
2. 准备 Python 3.11 或更高版本，用 `python -m pip install Pillow` 安装图像处理依赖。
3. 准备支持 libx264、AAC、alimiter 和 ebur128 的 FFmpeg。将它加入 PATH，或把环境变量 `GAMEPLAY_FFMPEG` 设为可执行文件的完整路径。仓库不包含 FFmpeg 二进制文件。

## 使用

在 Codex 中附上录像或提供本地路径，然后说明要剪到哪一步。

> 用 $edit-gameplay 看这批录像。先挑出值得看的地方，给我源时间码和回看片段。

> 用 $edit-gameplay 剪一版原声实况。保留有趣的小动作和重要对白，把重复跑图剪短，检查转场后导出。

> 用 $edit-gameplay 接着上次的工程剪。第二段开头有点跳，把上一段的声音多留一点。

脚本分段抽帧并给出回看线索，Codex 结合上下文和原声判断取舍。短促的表情、提示和动作需要回到原片核对。工程使用可编辑的 JSON 时间线，支持分段缓存、续剪和不同版本的同一时刻对照。

原片、缓存和成片请保存在独立的本地工程目录。当前流程止于原声成片验收，不包含解说文案或配音。

## 详细说明

[Skill 入口](edit-gameplay/SKILL.md) · [选片判断](edit-gameplay/references/selection.md) · [转场与原声](edit-gameplay/references/transitions.md) · [本地工具与时间线](edit-gameplay/references/local.md) · [分集与续剪](edit-gameplay/references/continuity.md)
