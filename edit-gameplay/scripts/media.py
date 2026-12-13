"""Local file and time helpers. No network access, launchers or shell commands."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from functools import lru_cache

TYPES = {".mkv", ".mp4", ".mov", ".m4v", ".webm", ".ts", ".avi", ".flv", ".m2ts"}
FF_LOCAL = ["-protocol_whitelist", "file"]


@lru_cache(maxsize=1)
def encoder():
    explicit = os.environ.get("GAMEPLAY_FFMPEG")
    if explicit:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise ValueError("GAMEPLAY_FFMPEG 没有指向本地文件")
        return str(path.resolve())
    path = shutil.which("ffmpeg")
    if path:
        return path
    path = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "tools" / "edit-gameplay" / (
        "ffmpeg.exe" if os.name == "nt" else "ffmpeg")
    if path.is_file():
        return str(path)
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        raise ValueError("找不到 FFmpeg。设置 GAMEPLAY_FFMPEG 为可执行文件的完整路径。") from None


def ff(args, *, cwd=None, check=True, level="error"):
    cmd = [encoder(), "-nostdin", "-hide_banner", "-loglevel", level, "-nostats"] + list(map(str, args))
    proc = subprocess.run(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if check and proc.returncode:
        error = proc.stderr.decode("utf-8", "replace")
        raise ValueError(f"FFmpeg 失败 ({proc.returncode})\n{error[-1600:]}")
    return proc


def local(path):
    if not isinstance(path, (str, Path)) or str(path).startswith(("\\\\", "//")) or "://" in str(path):
        raise ValueError("只接受本地录像文件")
    p = Path(path).expanduser().resolve()
    if p.suffix.lower() not in TYPES or not p.is_file() or p.stat().st_size == 0:
        raise ValueError(f"无法读取录像 {p}")
    return p


def number(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        raise ValueError(f"数值非法 {x!r}")
    return x


def seconds(value):
    if isinstance(value, str):
        parts = value.strip().split(":")
        if not (1 <= len(parts) <= 3) or not all(x.isdigit() for x in parts[:-1]) or not re.fullmatch(r"(?:\d+(?:\.\d+)?|\.\d+)", parts[-1]):
            raise ValueError(f"时间码非法 {value!r}")
        if any(float(x) >= 60 for x in parts[1:]):
            raise ValueError(f"时间码超范围 {value!r}")
        value = sum(float(x) * 60**i for i, x in enumerate(reversed(parts)))
    if number(value) < 0:
        raise ValueError("时间不能为负")
    return float(value)


def stamp(n):
    s, ms = divmod(round(n * 1000), 1000)
    return f"{s//3600:02d}:{s//60%60:02d}:{s%60:02d}.{ms:03d}"


def key(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def fingerprint(p):
    """Fast identity for resuming work, not an integrity proof."""
    size = p.stat().st_size
    h = hashlib.sha256(str(size).encode("ascii"))
    with p.open("rb") as f:
        for loc in [0, size // 2, max(0, size - 262144)]:
            f.seek(loc)
            h.update(f.read(262144))
    return h.hexdigest()


def probe(path):
    p = local(path)
    proc = ff([*FF_LOCAL, "-i", p], check=False, level="info")
    msg = proc.stderr.decode("utf-8", "replace")
    duration = re.search(r"Duration:\s*(\d+:\d+:\d+\.\d+)", msg)
    lines = msg.splitlines()
    video = [x for x in lines if "Stream #0:" in x and "Video:" in x and "attached pic" not in x]
    audio = [x.split("Audio: ", 1)[-1] for x in lines if "Stream #0:" in x and "Audio:" in x]
    if not duration or not video:
        raise ValueError(f"缺少时长或视频轨，先检查容器 {p.name}\n{msg[-550:]}")
    dims = re.search(r"\b(\d{2,5})x(\d{2,5})\b", video[0])
    rate = re.search(r"([\d.]+) (?:fps|tbr)\b", video[0])
    if dims is None or rate is None:
        raise ValueError(f"无法确认尺寸或帧率 {video[0]}")
    w, h = map(int, dims.groups())
    v = video[0].split("Video: ", 1)[-1]
    return {"name": p.name, "bytes": p.stat().st_size, "id": fingerprint(p),
            "duration": seconds(duration[1]), "width": w, "height": h, "fps": float(rate[1]),
            "video": v, "audio": audio, "hdr": any(x in v for x in ("smpte2084", "arib-std-b67", "bt2020")),
            "rotate": bool(re.search(r"rotation of (?!-?0\.00)\S+ degrees", msg))}


def load(path):
    return Path(path).read_text(encoding="utf-8-sig")


def read_json(path):
    return json.loads(load(path))


def write_new(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as f:
        f.write(obj if isinstance(obj, str) else json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False))
        f.write("\n")


def main_guard(main):
    try:
        main()
    except (ValueError, OSError, KeyError, TypeError, IndexError, OverflowError, ImportError) as exc:
        print("无法继续 · " + str(exc), file=sys.stderr)
        raise SystemExit(2)


if __name__ == "__main__":
    def main():
        if len(sys.argv) != 2:
            raise ValueError("用法 python media.py 录像文件")
        print(json.dumps(probe(sys.argv[1]), indent=2, ensure_ascii=False))
    main_guard(main)
