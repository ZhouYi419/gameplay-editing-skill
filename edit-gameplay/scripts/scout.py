"""Index one local source in resumable chunks. Cues are review leads, never edit decisions."""
import argparse
import array
import collections
import math
from pathlib import Path
import sys
import tempfile
import uuid
import wave

from PIL import Image, ImageChops, ImageDraw, ImageStat
from media import ff, FF_LOCAL, key, local, main_guard, probe, read_json, seconds, stamp, write_new
from render import digest
from review import font
from context import context_index, preserve_file, regions


def level(buf):
    if not buf:
        return None
    a = array.array("h", buf)
    if sys.byteorder != "little":
        a.byteswap()
    return round(10*math.log10(max(sum(x*x for x in a)/len(a)/(32768**2), 1e-10)), 1)


def diff(a, b):
    return round(ImageStat.Stat(ImageChops.difference(a, b)).mean[0], 2) if b is not None else 0.


def sheet(folder, rows, stride, w):
    face = font(14)
    all_rows = rows[::stride]
    if all_rows[-1] != rows[-1]:
        all_rows.append(rows[-1])
    with Image.open(folder/rows[0]["img"]) as sample:
        h = round(sample.height/sample.width*w)
    for i in range(0,len(all_rows),20):
        batch = all_rows[i:i+20]
        im = Image.new("RGB", (4*(w+3), math.ceil(len(batch)/4)*(h+23)), "#121620")
        draw = ImageDraw.Draw(im)
        for j, r in enumerate(batch):
            x,y = j%4*(w+3), j//4*(h+23)
            with Image.open(folder/r["img"]) as pic:
                im.paste(pic.resize((w,h),Image.Resampling.LANCZOS),(x,y))
            draw.text((x+3,y+h+2),stamp(r["at"]),font=face,fill="#ffdf89")
        im.save(folder / f"sheet{i//20:03d}.jpg", quality=89)


def scan_chunk(src, folder, start, end, cfg):
    rate = cfg["rate"]
    filters = [f"fps={rate}:start_time=0:round=up"]
    if cfg["crop"]:
        x,y,w,h = cfg["crop"]
        filters += [f"crop={w}:{h}:{x}:{y}"]
    filters += [f"scale={cfg['width']}:-2:flags=area"]
    cmd = ["-n", "-ss", f"{start:.8f}", "-t", f"{end-start:.8f}",
           "-threads", "5", *FF_LOCAL, "-i", src, "-map", "0:V:0", "-an",
           "-vf", ",".join(filters), "-q:v", "3", "-threads:v", "3",
           "-start_number", "0", folder/"f%07d.jpg"]
    au = folder/"game.wav"
    if cfg["audio"] is not None:
        cmd += ["-map", f"0:a:{cfg['audio']}", "-vn", "-af", "aresample=16000:async=1:first_pts=0",
                "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", "-map_metadata", "-1", au]
    ff(cmd)
    files = sorted(folder.glob("f*.jpg"))
    if len(files) < max(1, math.floor((end-start)*rate)-1):
        raise ValueError(f"{stamp(start)} 附近解码不足。检查断录、尾帧和时间戳")
    rows = []
    prior = collections.deque(maxlen=max(2,round(5*rate)))
    audio = wave.open(str(au),"rb") if au.exists() else None
    try:
        for n,p in enumerate(files):
            t = start+n/rate
            if t >= end-1e-6:
                break
            with Image.open(p) as im:
                thumb = im.convert("L").resize((72,40),Image.Resampling.BILINEAR)
            change = diff(thumb, prior[-1] if prior else None)
            # A possible return to an earlier view after a visually different intermediate view.
            back = 0.
            if len(prior) >= 2:
                back = max(0., round(diff(thumb, prior[len(prior)//2])-diff(thumb, prior[0]), 2))
            db = level(audio.readframes(round((n+1)*16000/rate)-round(n*16000/rate))) if audio else None
            rows.append({"at":round(t,6), "img":p.name, "change":change, "return":back, "db":db})
            prior.append(thumb)
    finally:
        if audio:
            audio.close()
    sheet(folder,rows,cfg["stride"],min(304,cfg["width"]))
    return rows


def leads(rows):
    if len(rows) < 2:
        return []
    chosen = []
    # Different questions, including one counterexample to a high-energy montage.
    order = [("变化大的前后",lambda r:r["change"]),
             ("是否看回刚才的位置",lambda r:r["return"]),
             ("声音来自哪里",lambda r:r["db"] if r["db"] is not None else -110),
             ("安静处有无对白、停顿或小动作",lambda r:-r["change"]-0.24*(r["db"] or 0))]
    for why,score in order:
        if why.startswith("声音") and not any(r["db"] is not None for r in rows):
            continue
        for row in sorted(rows[1:],key=score,reverse=True):
            if why.startswith("是否") and row["return"] < 1:
                break
            if all(abs(row["at"]-e["at"])>=3 for e in chosen):
                chosen.append({"at": row["at"], "time":stamp(row["at"]), "check":why})
                break
    return sorted(chosen,key=lambda r:r["at"])


def chunk_hash(folder, index, cfg):
    """Derive names from the job instead of trusting paths in a cached index."""
    rows = index["rows"]
    if not rows or any(row["img"] != f"f{i:07d}.jpg" for i,row in enumerate(rows)):
        raise ValueError("抽帧索引不完整")
    last = len(rows)-1
    count = last//cfg["stride"] + 1 + int(last % cfg["stride"] != 0)
    names = [r["img"] for r in rows] + [f"sheet{i:03d}.jpg" for i in range((count+19)//20)]
    if cfg["audio"] is not None:
        names.append("game.wav")
    hashes = []
    for name in names:
        file = folder/name
        if file.is_symlink() or not file.is_file() or not file.stat().st_size:
            raise ValueError(f"缺失或空文件 {name}")
        hashes.append(digest(file))
    return key([{k:v for k,v in index.items() if k!="integrity"}, hashes])


def verified_chunk(folder, cfg, lo, hi):
    mark = folder/"index.json"
    if mark.is_symlink():
        raise ValueError("不支持索引链接")
    index = read_json(mark)
    if (not isinstance(index, dict) or index.get("job")!=key(cfg) or index.get("start")!=lo
            or index.get("end")!=hi or not index.get("integrity")
            or index["integrity"]!=chunk_hash(folder, index, cfg)):
        raise ValueError("旧版分块缺少校验值，或分块内容已变动")
    return index


def main():
    ap = argparse.ArgumentParser(description="按段抽图、生成拼图、音频和回看线索。在同一目录用完全相同的参数可续跑。")
    ap.add_argument("source")
    ap.add_argument("folder",type=Path)
    ap.add_argument("--repair",action="store_true",help="保留异常分块的副本，按同一设置重扫这些分块")
    ap.add_argument("--start",default="0")
    ap.add_argument("--end")
    ap.add_argument("--audio",type=int,help="游戏声轨从 0 算，-1 关闭")
    ap.add_argument("--rate",type=int,default=1,help="每秒抽帧数")
    ap.add_argument("--chunk",type=int,default=120,help="分块秒数")
    ap.add_argument("--width",type=int,default=448)
    ap.add_argument("--stride",type=int,default=5,help="拼图每隔多少张取一张")
    ap.add_argument("--crop",help="x,y,w,h 仅用于看局部")
    ap.add_argument("--watch",action="append",default=[],metavar="X,Y,W,H",
                    help="按源像素追踪字幕或选项区域的变化，可重复指定，复用已有全景扫描")
    a = ap.parse_args()
    src = local(a.source)
    info = probe(src)
    start = seconds(a.start)
    end = seconds(a.end) if a.end else info["duration"]
    if not 0 <= start < end <= info["duration"]:
        raise ValueError("取样区间超出录像")
    if not 1 <= a.rate <= 60 or not 1 <= a.chunk <= 600 or not 1 <= a.stride <= 1200 or not 128 <= a.width <= 1920:
        raise ValueError("取样参数超出范围")
    track = a.audio
    if track is None and len(info["audio"]) > 1:
        raise ValueError("有多条声轨。先用 media.py 核对，传 --audio 指定游戏声轨")
    if track is None:
        track = 0 if info["audio"] else -1
    if not -1 <= track < len(info["audio"]):
        raise ValueError("音轨序号错误")
    crop = None
    if a.crop:
        x,y,w,h = crop = list(map(int, a.crop.split(",")))
        if (min(x,y)<0 or min(w,h)<8 or h/w>4 or x+w>info["width"] or y+h>info["height"]
                or any(n%2 for n in crop)):
            raise ValueError("裁切必须在原图中，使用偶数像素坐标，避免过窄")
    watch = regions(a.watch, info, crop)
    cfg = dict(version=1,source=info["id"],start=start,end=end,rate=a.rate,chunk=a.chunk,
               audio=None if track<0 else track,width=a.width,stride=a.stride,crop=crop)
    root = a.folder.resolve()
    root.mkdir(exist_ok=True,parents=True)
    marker = root/"job.json"
    if marker.exists():
        if read_json(marker)["settings"] != cfg:
            raise ValueError("文件或抽样参数不同，请使用新的工作目录")
    elif any(root.iterdir()):
        raise ValueError("使用空目录")
    else:
        write_new(marker,{"settings":cfg,"source":info})
    # Fold a tiny trailing fraction into the prior chunk so audio padding alone cannot create an empty chunk.
    count = max(1, math.ceil((end-start-0.09)/a.chunk))
    log = []
    for i in range(count):
        lo = start + i*a.chunk
        hi = end if i==count-1 else lo+a.chunk
        dest = root / f"part{i:05d}"
        result = None
        state = "扫描"
        if dest.is_symlink() or dest.resolve() != dest:
            raise ValueError(f"分块路径异常 {dest}")
        if dest.exists():
            if not dest.is_dir():
                raise ValueError(f"分块路径被占用 {dest}")
            try:
                result = verified_chunk(dest, cfg, lo, hi)
                state = "复用"
            except (ValueError, OSError, TypeError, KeyError, IndexError) as exc:
                if not a.repair:
                    raise ValueError(f"{dest.name} 校验失败。确认工程后加 --repair 重扫异常分块：{exc}") from exc
                state = "修复"
        if result is None:
            with tempfile.TemporaryDirectory(dir=root, prefix=".scan-") as tmp:
                piece = Path(tmp)/"segment"
                piece.mkdir()
                rows = scan_chunk(src,piece,lo,hi,cfg)
                result = dict(job=key(cfg),start=lo,end=hi,rows=rows,leads=leads(rows))
                result["integrity"] = chunk_hash(piece,result,cfg)
                write_new(piece/"index.json",result)
                if state == "修复":
                    backup = root / f".old-{dest.name}-{uuid.uuid4().hex}"
                    if dest.resolve() != dest or dest.parent != root or backup.parent != root:
                        raise ValueError("分块路径发生变化")
                    dest.rename(backup)
                    print(f"保留原分块 {backup.name}",flush=True)
                piece.rename(dest)
        log.append(dict(folder=dest.name, start=lo, end=hi, samples=len(result["rows"]),
                        leads=result["leads"], integrity=result["integrity"]))
        print(f"{i+1}/{count} {state} {stamp(lo)} – {stamp(hi)} ({len(result['rows'])})",flush=True)
    summary = {"source":info["name"],"status":"sampled_only","blocks":log}
    index = root/"scan.json"
    if index.exists():
        try:
            same = read_json(index)==summary
        except (OSError,ValueError):
            same = False
        if not same:
            if not a.repair:
                raise ValueError("扫描摘要与分块不一致。核对工程后可加 --repair 重建")
            preserve_file(index)
    if not index.exists():
        write_new(index,summary)
    context = context_index(root,cfg,info,log,watch,a.repair)
    print(f"低变化区间与局部变化 · {context.name}（仅为复看线索）")


if __name__ == "__main__":
    main_guard(main)
