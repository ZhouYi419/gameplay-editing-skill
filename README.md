# 游戏实况选片与剪辑

`$edit-gameplay` 是一个给 Codex 用的游戏视频剪辑 Skill。它按每段内容选择剪法。一整集可以只有对话、调查和艰难的决定，也可以围绕探索、建造、解谜、挑战或多人对局。沿游玩顺序保留关键剧情、自然笑点和游戏原声，按章节和实际内容分集，不设固定时长。

## 安装

1. 下载或克隆仓库，将 [edit-gameplay](edit-gameplay/) 整个文件夹复制到本机的 Codex Skills 目录。默认路径为 `~/.codex/skills/edit-gameplay/`，其中应直接包含 `SKILL.md`。如果已设置 `CODEX_HOME`，使用该目录下的 `skills/`。
2. 准备 Python 3.11 或更高版本，用 `python -m pip install Pillow` 安装图像处理依赖。
3. 准备支持 libx264、AAC、alimiter 和 ebur128 的 FFmpeg。将它加入 PATH，或把环境变量 `GAMEPLAY_FFMPEG` 设为可执行文件的完整路径。仓库不包含 FFmpeg 二进制文件。

## 使用

在 Codex 中附上录像或提供本地路径，然后说明要剪到哪一步。

> 用 $edit-gameplay 看这批录像。先挑出值得看的地方，给我源时间码和回看片段。

> 用 $edit-gameplay 把这批单机录像接着剪成下一 P。让我看懂角色为什么改口、最后选了什么。赶路途中有对话就留，重复战斗可以缩短。

> 用 $edit-gameplay 剪这局。保留有意思的小动作、失误和漂亮的配合，检查转场和原声后导出。

> 用 $edit-gameplay 接着上次的工程剪。第二段开头有点跳，把上一段的声音多留一点。

脚本分段抽帧，列出低变化区间和局部画面变化，方便复查静态对白或选项。它不做文字识别或语音转写，取舍由 Codex 结合原片上下文判断。可在 JSON 时间线中用 `protect` 保住已核实的关键问答、阅读和反应。工程支持分段缓存、跨集续剪和不同版本的同一时刻对照。剧情或解谜的首次回看可用 `--spoiler-free` 隐藏后续片段的缩略图、片段名和剪辑理由。

原片、缓存和成片请保存在独立的本地工程目录。当前流程止于原声成片验收，不包含解说文案或配音。

## 配合 Codex 持续目标

附上本次录像和已有工程，可以把下面这段作为持续目标。

> 用 $edit-gameplay 接着剪下一 P。先看上集采用的版本，按场景决定节奏，保留玩家自己的趣味和关键情绪。粗剪后从头看一遍，哪里看不懂或听着跳就局部修改，再比较前后。交付原声成片、时间线和检查记录，记下下一集从哪里接。

同一游戏沿用同一份工程记录。`series.py` 能找出跨集重复、返剪后消失的保护区间、需要重看的接缝，以及前集换版后受影响的集。单集反馈与长期偏好分开保存。脚本核对文件和位置，Codex 结合实际视听内容判断取舍。

新版会校验扫描缓存并绑定导出版本。旧时间线仍可用，旧成片可以单独回看。旧版扫描缓存缺少校验值，首次复用需要重扫。工程、反馈和个人偏好请放在仓库外。

## 详细说明

[Skill 入口](edit-gameplay/SKILL.md) · [选片判断](edit-gameplay/references/selection.md) · [剧情与选择](edit-gameplay/references/story.md) · [转场与原声](edit-gameplay/references/transitions.md) · [本地工具与时间线](edit-gameplay/references/local.md) · [分集与续剪](edit-gameplay/references/continuity.md) · [自主审片与返工](edit-gameplay/references/revision.md)
