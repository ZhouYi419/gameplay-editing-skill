"""Check or render an EDL with resumable per-shot video and one final AAC encode."""
import argparse
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
import tempfile
import wave

from bridges import visual, append_sound
from media import ff, FF_LOCAL, key, main_guard, probe, read_json, stamp, write_new
from timeline import parse, cue_sheet, seal_report


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def graph(plan, src, s):
    fps, w, h = plan["fps"], plan["width"], plan["height"]
    head = min(s["first"], math.ceil(fps/2 + s["pre"]*fps/48000))
    frames = s["stop"] - s["first"]
    seek = (s["first"]-head) / fps
    span = (head+frames)/fps + s["post"]/48000 + 0.15
    inputs = ["-ss", "%.9f" % seek, "-t", "%.9f" % span, "-threads", "5",
              *FF_LOCAL, "-i", src["path"]]
    source = (f"[0:V:0]fps=fps={fps}:start_time=0:round=near,"
              f"trim=start_frame={head}:end_frame={head+frames},setpts=PTS-STARTPTS,format=yuv420p")
    fit = (f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=lanczos,"
           f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1")
    v = visual(source,fit,s,plan,src,inputs)
    if s["hold"]:
        v += f",tpad=stop_mode=clone:stop={s['hold']}"
    if s["fade"]:
        v += f",fade=t=out:start_frame={s['frames']-s['fade']}:nb_frames={max(1,s['fade']-1)}"
    v += ",format=yuv420p[outv]"
    samples = s["wav_len"]
    active = samples - round(s["hold"]*48000/fps)
    if src["track"] is None:
        a = "anullsrc=r=48000:cl=stereo,"
    else:
        skip = round(head*48000/fps)-s["pre"]
        a = (f"[0:a:{src['track']}]aresample=48000:async=1:first_pts=0,"
             f"aformat=sample_fmts=s16:channel_layouts=stereo,atrim=start_sample={skip},asetpts=PTS-STARTPTS,")
    fin, fout = s["audio_start_fade"], s["audio_end_fade"]
    a += (f"atrim=end_sample={active},apad=whole_len={samples},atrim=end_sample={samples},"
          f"afade=t=in:ss=0:ns={fin}:curve=qsin,afade=t=out:ss={active-fout}:ns={fout}:curve=qsin[outa]")
    return inputs, v + ";" + a


def codec_opts(codec, plan):
    if codec == "nvenc":
        opts = ["-c:v", "h264_nvenc", "-preset", "p6", "-tune", "hq", "-rc", "vbr",
                "-cq", "17", "-b:v", "0", "-spatial-aq", "1", "-aq-strength", "6", "-rc-lookahead", "20"]
    else:
        opts = ["-c:v", "libx264", "-preset", "fast", "-crf", "17", "-threads:v", "8"]
    if all("bt709" in src["meta"]["video"] for src in plan["sources"].values()):
        opts += ["-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709"]
    return opts + ["-pix_fmt", "yuv420p", "-g", str(plan["fps"]*2), "-fps_mode", "passthrough",
                   "-video_track_timescale", str(plan["fps"]*1000), "-movie_timescale", str(plan["fps"]*1000)]


def decode(path, frames, audio=True):
    maps = ["-map", "0:v:0"] + (["-map", "0:a:0"] if audio else [])
    p = ff(["-xerror", "-stats_period", "60", "-progress", "pipe:1", "-threads", "6", *FF_LOCAL,
            "-i", path, *maps, "-fps_mode", "passthrough", "-f", "null", "-"])
    log = p.stdout.decode("ascii", "replace")
    hits = re.findall(r"^frame=\s*(\d+)", log, re.M)
    if not hits or int(hits[-1]) != frames or "progress=end" not in log:
        raise ValueError(f"{path.name} 帧数不符。预期 {frames}，得到 {hits[-1:]}")


def check_wav(path, samples):
    with wave.open(str(path), "rb") as w:
        if (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) != (2, 2, 48000, samples):
            raise ValueError("中间音频长度或格式异常")


def render_one(plan, s, cache, codec, version):
    src = plan["sources"][s["src"]]
    inputs, filters = graph(plan, src, s)
    opts = codec_opts(codec, plan)
    dependencies = [[k,v["meta"]["id"],v["path"].stat().st_mtime_ns] for k,v in plan["sources"].items() if v["path"] in inputs]
    tag = key([version, dependencies, [str(x) for x in inputs], filters, opts])[:32]
    dest = cache / tag
    if dest.exists():
        try:
            saved = read_json(dest / "ok.json")
            if all(saved[ext] == digest(dest / ("part."+ext)) for ext in ("mp4", "wav")):
                return dest, "复用"
        except (OSError, KeyError, ValueError, TypeError):
            pass
        raise ValueError(f"缓存不完整或已被改动，换一个 --cache 路径重渲 {dest}")
    with tempfile.TemporaryDirectory(prefix="shot-", dir=cache) as tmp:
        tmp = Path(tmp)
        out = tmp / "part.mp4"
        pcm = tmp / "part.wav"
        ff(["-n", *inputs, "-filter_complex_threads", "4", "-filter_complex", filters, "-map", "[outv]",
            "-an", "-map_metadata", "-1", "-map_chapters", "-1", *opts, out,
            "-map", "[outa]", "-vn", "-map_metadata", "-1", "-c:a", "pcm_s16le", pcm])
        decode(out, s["frames"], audio=False)
        check_wav(pcm, s["wav_len"])
        write_new(tmp/"ok.json", {"mp4": digest(out), "wav": digest(pcm)})
        dest.mkdir()
        for f in ("part.mp4", "part.wav", "ok.json"):
            (tmp/f).rename(dest/f)
    return dest, "新剪"


def join(plan, parts, out, cache):
    with tempfile.TemporaryDirectory(dir=cache, prefix="join-") as tmp:
        tmp = Path(tmp)
        listing = tmp / "video.ffconcat"
        raw = tmp / "game.pcm"
        with listing.open("x", encoding="ascii", newline="\n") as f, raw.open("x+b") as mixed:
            f.write("ffconcat version 1.0\n")
            for p, s in zip(parts, plan["shots"]):
                f.write(f"file '../{p.name}/part.mp4'\nduration {s['frames']/plan['fps']:.9f}\n")
                append_sound(mixed, p/"part.wav", s)
        expect = round(plan["frames"]*48000/plan["fps"])
        if raw.stat().st_size != expect*4:
            raise ValueError("拼接前的音频样本总数异常")
        gain = plan["gain"]
        fx = f"volume={gain}dB,alimiter=limit=0.84:attack=5:release=65:level=0:latency=1"
        ff(["-n", *FF_LOCAL, "-f", "concat", "-safe", "0", "-i", listing,
            "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", raw,
            "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "256k",
            "-af", fx, "-map_metadata", "-1", "-map_chapters", "-1",
            "-video_track_timescale", str(plan["fps"]*1000), "-movie_timescale", str(plan["fps"]*1000),
            "-movflags", "+faststart", out])


def validate_movie(plan, output):
    decode(output, plan["frames"])
    m = probe(output)
    expected = (plan["width"], plan["height"], plan["fps"], 1)
    if (m["width"], m["height"], m["fps"], len(m["audio"])) != expected or (
        abs(m["duration"] - plan["frames"]/plan["fps"]) > 0.04):
        raise ValueError("导出视频的时长、尺寸、帧率或音轨数量异常")
    report = ff([*FF_LOCAL, "-i", output, "-vn", "-af", "ebur128=peak=true:framelog=verbose",
                 "-f", "null", "-"], level="info").stderr.decode("utf-8", "replace")
    stats = report.rsplit("Summary:", 1)[-1]
    fields = {}
    for k, pat in {"integrated":r"\bI:\s*(\S+ LUFS)", "peak":r"Peak:\s*(\S+ dBFS)"}.items():
        match = re.search(pat, stats)
        fields[k] = match[1] if match else "unknown"
    return {**fields, "bytes": m["bytes"], "sha256": digest(output), "frames": plan["frames"],
            "fps": plan["fps"], "seconds": plan["frames"]/plan["fps"], "full_decode": True}


def run(plan, out, cache, codec):
    if out.suffix.lower() != ".mp4" or out.exists() or out.is_symlink():
        raise ValueError(f"输出必须是新 MP4，拒绝覆盖 {out}")
    if out.with_suffix(".check.json").exists():
        raise ValueError("已有同名检查记录，使用新版本号")
    out.parent.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    version = [digest(Path(__file__)), digest(Path(__file__).with_name("bridges.py")), ff(["-version"]).stdout.decode("utf-8", "replace").splitlines()[0]]
    parts = []
    for i, s in enumerate(plan["shots"]):
        p, msg = render_one(plan, s, cache, codec, version)
        parts.append(p)
        print(f"{i+1:02d}/{len(plan['shots'])} {msg} {s['id']} {s['name']}", flush=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".render-") as folder:
        temp = Path(folder) / "verified.mp4"
        join(plan, parts, temp, cache)
        report = validate_movie(plan, temp)
        report["codec"] = codec
        report["sources"] = {k: v["meta"]["id"] for k,v in plan["sources"].items()}
        report["cuts"] = cue_sheet(plan)
        if digest(plan["timeline_path"]) != plan["timeline_sha256"]:
            raise ValueError("渲染期间时间线有变化，请用确定的版本重新渲染，已完成的镜头可复用")
        seal_report(report, plan)
        print(json.dumps({k:v for k,v in report.items() if k not in ("cuts", "sources", "shot_keys")}, ensure_ascii=False))
        with temp.open("rb") as src, out.open("xb") as dst:
            shutil.copyfileobj(src, dst, 1024*1024)
        write_new(out.with_suffix(".check.json"), report)


def main():
    p = argparse.ArgumentParser(description="验证时间线。加 --out 后渲染并检查新成片。")
    p.add_argument("plan", type=Path)
    p.add_argument("--out", type=Path)
    p.add_argument("--cache", type=Path)
    p.add_argument("--source", action="append", default=[], help="A=本地路径，仅重定位")
    p.add_argument("--codec", choices=["x264", "nvenc"], default="x264")
    a = p.parse_args()
    plan = parse(a.plan, dict(s.split("=", 1) for s in a.source))
    print(f"{plan['title']} · {plan['width']}×{plan['height']} · {plan['fps']} fps · "
          f"{len(plan['shots'])} 段 · {stamp(plan['frames']/plan['fps'])}", flush=True)
    if a.out:
        out = a.out.absolute()
        cache = (a.cache or a.plan.parent / ".gameplay-cache").resolve()
        run(plan, out, cache, a.codec)
    else:
        print(json.dumps(cue_sheet(plan), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main_guard(main)
