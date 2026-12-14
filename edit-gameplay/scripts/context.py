"""Locate low-motion shots and small visual updates in an existing scout pass. No OCR."""
import uuid
from PIL import Image, ImageChops, ImageStat

from media import key, read_json, write_new


def regions(values, meta, crop):
    """The optional watch boxes are always in original, uncropped source pixels."""
    if values and (crop or meta["rotate"]):
        raise ValueError("--watch 请使用未裁切、方向已校正的画面。局部复扫可单独用 --crop")
    rects = []
    for value in values:
        try:
            x, y, w, h = map(int, value.split(","))
        except ValueError:
            raise ValueError("--watch 要求原片像素 x,y,w,h") from None
        if min(x, y) < 0 or min(w, h) < 1 or x+w > meta["width"] or y+h > meta["height"]:
            raise ValueError("--watch 区域超出原片范围")
        if [x,y,w,h] not in rects:
            rects.append([x,y,w,h])
    return rects


def scaled(box, size, meta):
    x, y, w, h = box
    sx, sy = size[0] / meta["width"], size[1] / meta["height"]
    coords = (round(x*sx),round(y*sy),round((x+w)*sx),round((y+h)*sy))
    if coords[2]-coords[0] < 4 or coords[3]-coords[1] < 4:
        raise ValueError("关注区域采样后太小。请提高 --width 或用 --crop 单独复查")
    return coords


def changed(delta):
    # Ignore small compression fluctuations. This detects changed pixels, not text.
    n = delta.width * delta.height
    return sum(delta.histogram()[32:]) >= max(8, n * .0007)


def collect(samples, rate, end, boxes):
    """Keep runs across chunk boundaries. Never cap updates by 'excitement'."""
    dt = 1 / rate
    gaps, still, updates = [], [], [[] for _ in range(len(boxes)+1)]
    previous = thumb = None
    last = start = None
    def close(stop):
        if start is not None and stop-start >= 3-1e-6:
            still.append([start, round(stop,6)])
    for at, current in samples:
        small = current.resize((72,40), Image.Resampling.BILINEAR)
        if previous is not None:
            if at-last > 1.5*dt:
                close(last+dt)
                gaps.append([round(last+dt,6), at])
                start = None
            else:
                delta = ImageChops.difference(current,previous)
                motion = ImageStat.Stat(ImageChops.difference(small,thumb)).mean[0]
                if motion <= 4:
                    if start is None:
                        start = last
                    if changed(delta):
                        updates[0].append(at)
                else:
                    close(at)
                    start = None
                for i, rect in enumerate(boxes,1):
                    if changed(delta.crop(rect)):
                        updates[i].append(at)
        previous, thumb, last = current, small, at
    if last is None:
        raise ValueError("没有可复核的抽帧")
    close(min(last+dt,end))
    if end-last > 1.5*dt:
        gaps.append([round(last+dt,6),end])
    return {"low_motion":still, "small_changes":updates[0],
            "watched_changes":updates[1:], "sample_gaps":gaps}


def preserve_file(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"无法保留原索引 {path}")
    backup = path.with_name(f".old-{path.name}-{uuid.uuid4().hex}")
    path.rename(backup)
    print(f"保留原索引 {backup.name}",flush=True)


def context_index(root, cfg, meta, blocks, watch, repair=False):
    """Re-read only sampled JPEGs. A different watch area reuses the same scan."""
    signature = key({"version":1,"settings":cfg,"watch":watch})
    name = f"watch-{signature[:12]}.json" if watch else "context.json"
    path = root / name
    blocks_key = key([block["integrity"] for block in blocks])
    if path.exists():
        try:
            record = read_json(path)
            if (isinstance(record,dict) and record.get("signature") == signature
                    and record.get("blocks_key")==blocks_key and record.pop("integrity",None)==key(record)):
                return path
        except (OSError,ValueError):
            pass
        if not repair:
            raise ValueError(f"回看索引不匹配，核对设置后可加 --repair 重建 {path}")
        preserve_file(path)

    def samples():
        for block in blocks:
            part = root / block["folder"]
            for n, row in enumerate(read_json(part/"index.json")["rows"]):
                frame = part / f"f{n:07d}.jpg"
                if row["img"] != frame.name or frame.is_symlink():
                    raise ValueError(f"无法确认抽帧路径 {frame.name}")
                with Image.open(frame) as image:
                    gray = image.convert("L")
                yield row["at"],gray

    with Image.open(root/blocks[0]["folder"]/"f0000000.jpg") as first:
        coords = [scaled(box, first.size, meta) for box in watch]
    found = collect(samples(), cfg["rate"], cfg["end"], coords)
    record = {"signature":signature,"blocks_key":blocks_key,"source":cfg["source"],"start":cfg["start"],
              "end":cfg["end"], "rate":cfg["rate"],"crop":cfg["crop"],
              "watch":watch, "status":"sampled_only", **found}
    write_new(path, {**record,"integrity":key(record)})
    return path
