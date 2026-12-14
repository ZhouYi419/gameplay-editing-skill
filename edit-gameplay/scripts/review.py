"""Make labelled cut-boundary sheets and an audio review reel for human inspection."""
from pathlib import Path
import argparse
import io
import wave
from PIL import Image, ImageDraw, ImageFont
from media import ff, FF_LOCAL, key, read_json, seconds, stamp, main_guard, probe, write_new
from render import digest
from timeline import parse, verify_report


def font(size):
    for n in ("consolab.ttf", "DejaVuSansMono.ttf", "Arial.ttf"):
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            continue
    return ImageFont.load_default()


def frame(p, at, size):
    w, h = size
    b = ff(["-ss", f"{at:.8f}", "-threads", "4", *FF_LOCAL, "-i", p,
            "-an", "-map", "0:V:0", "-frames:v", "1", "-vf", f"scale={w}:{h}:flags=area",
            "-c:v", "mjpeg", "-q:v", "2", "-f", "image2pipe", "-"]).stdout
    if not b:
        raise ValueError("无法读取 " + stamp(at))
    return Image.open(io.BytesIO(b)).convert("RGB")


def frame_selection(indices):
    terms = [f"eq(n,{x})" for x in indices]
    while len(terms) > 16:
        terms = ["(" + "+".join(terms[i:i+16]) + ")" for i in range(0,len(terms),16)]
    return "+".join(terms)


def keep_rows(start, stop, fps):
    """Retain both boundaries and sample the interior at most one second apart."""
    span = stop - start - 1
    rows = 1 + (max(0, span - 3*fps) + 6*fps - 1) // (6*fps)
    steps = rows*6 - 3
    points = [start-1] + [start + round(span*i/steps) for i in range(steps+1)] + [stop]
    for pos in range(0, len(points), 6):
        yield points[pos:pos+6]


def sheet_frames(movie, batch, fps, w, h):
    # Checked renders are constant-fps. Seek to a whole second before the first sample.
    indices = sorted({x for row in batch for x in row["frames"]})
    seek = max(0, indices[0]//fps - 1)
    sel = frame_selection([idx-seek*fps for idx in indices])
    stream = ff(["-ss",seek,"-threads","6",*FF_LOCAL,"-i",movie,"-map","0:v:0","-an","-vf",
        f"select='{sel}',scale={w}:{h}:flags=area", "-fps_mode","passthrough",
        "-frames:v",len(indices),"-f","rawvideo","-pix_fmt","rgb24","-"]).stdout
    size = w*h*3
    if len(stream) != len(indices)*size:
        raise ValueError("未取得全部效果边界帧")
    return {idx:Image.frombytes("RGB",(w,h),stream[j*size:(j+1)*size])
            for j,idx in enumerate(indices)}


def effect_sheets(movie, folder, plan, meta):
    """Review verified edits at native output frame positions."""
    fps = plan["fps"]
    checks = []
    def add(name, start, end, indices):
        if end <= start:
            return
        frames=[max(0,min(plan["frames"]-1,x)) for x in indices]
        checks.append({"label":name,"start":start,"end":end,"frames":frames})
    for i,s in enumerate(plan["shots"]):
        at = s["at"]
        for keep in s.get("protected", []):
            a = round(seconds(keep["at"])*fps)
            b = max(a+1,round(seconds(keep["until"])*fps))
            for row in keep_rows(a,b,fps):
                add(f"{i+1:02d} keep",a,b,row)
        if s["enter"]:
            kind, half, *_ = s["enter"]
            if half:
                add(f"{i+1:02d} {kind}", at-half, at+half,
                    [at-half-1,at-max(1,half//2),at-1,at,at+half//2,at+half])
        for name, items in [("zoom",s["zooms"]),("detail",s["details"])]:
            for start,stop,*_ in items:
                a,b = at+start,at+stop
                ease = s["ease"] if name=="zoom" else max(1,min(round(.10*fps),(b-a)//3))
                add(f"{i+1:02d} {name}",a,b,[a-1,a+ease,(a+b)//2,b-ease-1,b-1,b])
        if s["lock"]:
            a,b=at+s["lock"],at+s["stop"]-s["first"]
            add(f"{i+1:02d} still",a,b,[a-2,a-1,a,(a+b)//2,b-2,b-1])
        if s["hold"]:
            b=at+s["frames"]
            a=b-s["hold"]
            add(f"{i+1:02d} end",a,b,[a-2,a-1,a,b-s["fade"],b-max(1,s["fade"]//2),b-1])
    checks.sort(key=lambda row:row["frames"][0])
    write_new(folder/"effects.json",{"fps":fps,"rows":checks})
    if not checks:
        return
    # Bound memory for long conversations. Each batch holds at most 576 thumbnails.
    w,h=208,max(2,round(208*meta["height"]/meta["width"]))
    face=font(12)
    for i in range(0,len(checks),6):
        if i%96 == 0:
            images=sheet_frames(movie, checks[i:i+96], fps, w, h)
        group=checks[i:i+6]
        image=Image.new("RGB",((w+3)*6,(h+20)*len(group)), "#11151d")
        draw=ImageDraw.Draw(image)
        for j,row in enumerate(group):
            for k,f in enumerate(row["frames"]):
                x,y=k*(w+3),j*(h+20)
                image.paste(images[f],(x,y))
                text=row["label"] if k==0 else stamp(f/fps)
                draw.text((x+3,y+h+1),text,font=face,fill="#ffcd71" if k==0 else "#99e9cf")
        image.save(folder/f"effects-{i//6+1:03d}.jpg",quality=91)
    print(f"已生成 {len(checks)} 行保护区间与效果抽查图",flush=True)


def samples_key(folder):
    """Bind the review receipt to the actual sheets, cut index and listening reel."""
    files = [folder/"edges.json",folder/"edges.wav"]
    if (folder/"effects.json").exists():
        files.append(folder/"effects.json")
    for pattern in ("edges-*.jpg","effects-*.jpg"):
        files.extend(sorted(folder.glob(pattern)))
    if any(p.is_symlink() or not p.is_file() or p.stat().st_size==0 for p in files):
        raise ValueError("复查样本缺失或为空")
    return key([(p.name,digest(p)) for p in files])


def main():
    p = argparse.ArgumentParser(description="从成片抽取剪口两侧的画面和带时间索引的原声，检查错帧、桌面、对白与跳切。")
    p.add_argument("movie", type=Path)
    p.add_argument("folder", type=Path)
    p.add_argument("--wing", type=float, default=2.0)
    p.add_argument("--timeline",type=Path,help="另查保护区间、转场、局部放大、定格和片尾的实际帧")
    p.add_argument("--source", action="append", default=[], help="素材改位置时传 A=本地路径")
    a = p.parse_args()
    m = probe(a.movie)
    report = read_json(a.movie.with_suffix(".check.json"))
    if not 0.3 <= a.wing <= 10:
        raise ValueError("单侧试听时长超范围")
    plan = parse(a.timeline,dict(x.split("=",1) for x in a.source)) if a.timeline else None
    verify_report(report, digest(a.movie), plan)
    a.folder.mkdir(parents=True, exist_ok=False)
    cuts = report["cuts"]
    total, rate = report["seconds"], report["fps"]
    points = [round(seconds(c["at"])*rate)/rate for c in cuts] + [total]
    w, h = 264, round(264*m["height"]/m["width"])
    th, face, pad = h+22, font(13), 3
    index = []
    with wave.open(str(a.folder/"edges.wav"), "wb") as sink:
        sink.setparams((1,2,16000,0,"NONE","not compressed"))
        for i, t in enumerate(points):
            row = i % 6
            if row == 0:
                rows = min(6, len(points)-i)
                im = Image.new("RGB", ((w+pad)*4, rows*th), "#11151d")
                draw = ImageDraw.Draw(im)
            for col, offset in enumerate((-.4, -1/rate, 0., .4)):
                at = t+offset
                if 0 <= at < total-1e-6:
                    img = frame(a.movie, at, (w,h))
                    x,y = col*(w+pad), row*th
                    im.paste(img, (x,y))
                    draw.text((x+4,y+h+2), f"{i:02d}  {stamp(at)}", font=face,
                              fill=("#ffcd71" if col<2 else "#8fedd1"))
            if row == 5 or i == len(points)-1:
                im.save(a.folder/f"edges-{i//6+1:03}.jpg", quality=91)
            start = max(0,t-a.wing)
            stop = min(total,t+a.wing)
            au = ff(["-ss", f"{start:.8f}", *FF_LOCAL, "-i", a.movie, "-t", f"{stop-start:.8f}",
                     "-map", "0:a:0", "-vn", "-ar", "16000", "-ac", "1", "-f", "s16le", "-"]).stdout
            index.append({"edge": i, "at": stamp(t), "next": cuts[i]["id"] if i<len(cuts) else "END",
                          "listen": stamp(sink.getnframes()/16000), "length": len(au)/32000})
            sink.writeframes(au)
            sink.writeframes(bytes(8000))
            print(f"{i+1}/{len(points)}  {stamp(t)}", flush=True)
    write_new(a.folder/"edges.json", index)
    if plan is not None:
        effect_sheets(a.movie,a.folder,plan,m)
    write_new(a.folder/"review.json", {"movie_sha256":report["sha256"],
              "record_sha256":report.get("record_sha256"), "timeline_checked":plan is not None,
              "samples_sha256":samples_key(a.folder),
              "edges":len(points), "status":"samples_generated_only"})


if __name__ == "__main__":
    main_guard(main)
