"""Read and validate an ordered, non-destructive, frame-based edit."""
from pathlib import Path
import hashlib
import json
import re
from media import key, local, number, probe, seconds, stamp


def allowed(d, keys, context):
    if not isinstance(d, dict):
        raise ValueError(f"{context} 需要 JSON 对象")
    unknown = set(d) - set(keys.split())
    if unknown:
        raise ValueError(f"{context} 不认识的字段 {sorted(unknown)}")


def label(s):
    if not isinstance(s, str) or not s.strip():
        raise ValueError("标题、编号和取舍理由不能为空")
    return s.strip()


def parse(path, overrides=None):
    path = Path(path).resolve()
    document_bytes = path.read_bytes()
    doc = json.loads(document_bytes.decode("utf-8-sig"))
    allowed(doc, "version title sources fps width height gain_db hold fade shots notes", "时间线")
    if (type(doc.get("version")) is not int or doc.get("version") != 1
        or not isinstance(doc.get("sources"),dict) or not doc.get("sources")
        or not isinstance(doc.get("shots"),list) or not doc.get("shots")):
        raise ValueError("需要 version=1、sources 和非空 shots")
    label(doc["title"])
    sources = {}
    overrides = overrides or {}
    for k, item in doc["sources"].items():
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", k):
            raise ValueError(f"无效素材编号 {k}")
        allowed(item, "file id audio safe protect", k)
        raw = str(overrides.get(k, item["file"]))
        if raw.startswith(("\\\\", "//")) or "://" in raw:
            raise ValueError("不支持网络输入")
        src = local(path.parent / raw)
        meta = probe(src)
        if item.get("id") and item["id"] != meta["id"]:
            raise ValueError(f"源文件标识不符 {k}。核对是否重录或误选")
        if meta["hdr"] or meta["rotate"] or ("SAR " in meta["video"] and "SAR 1:1" not in meta["video"]):
            raise ValueError(f"{k} 需先处理 HDR、旋转或非方形像素，不能直接按普通 SDR 输出")
        atrack = item.get("audio", 0 if meta["audio"] else None)
        if len(meta["audio"]) > 1 and "audio" not in item:
            raise ValueError(f"{k} 有多条音轨，必须明确选择游戏声轨")
        if atrack is not None and (type(atrack) is not int or not 0 <= atrack < len(meta["audio"])):
            raise ValueError(f"音轨序号错误 {k}，从 0 开始")
        lo, hi = map(seconds, item.get("safe", [0, meta["duration"]]))
        if not lo < hi <= meta["duration"]:
            raise ValueError(f"安全范围超出源片 {k}")
        sources[k] = dict(path=src, meta=meta, track=atrack, lo=lo, hi=hi)
    if set(overrides) - set(sources):
        raise ValueError("覆盖路径使用了不存在的素材编号")
    ref = next(iter(sources.values()))["meta"]
    w, h = doc.get("width", ref["width"]), doc.get("height", ref["height"])
    rate = doc.get("fps", round(ref["fps"]))
    if any(type(i) is not int or not 16 <= i <= 8192 or i % 2 for i in (w, h)):
        raise ValueError("画幅须为 16 到 8192 间的偶数")
    if type(rate) is not int or not 1 <= rate <= 120:
        raise ValueError("选择 1 到 120 之间的整数输出帧率")
    gain = number(doc.get("gain_db", 0))
    if not -24 <= gain <= 18:
        raise ValueError("请先核实音量调整")
    hold, fade = [round(seconds(doc.get(k, 0)) * rate) for k in ("hold", "fade")]
    if not (0 <= fade <= hold <= rate * 5):
        raise ValueError("片尾应满足 0 ≤ fade ≤ hold ≤ 5 秒")
    shots, used, ids, pos = [], {}, set(), 0
    for i, s in enumerate(doc["shots"]):
        allowed(s, "id src in out name why focus replay ease detail transition lock_at", f"镜头 {i+1}")
        sid = label(s["id"])
        if sid in ids:
            raise ValueError(f"镜头编号重复 {sid}")
        ids.add(sid)
        ident = label(s["src"])
        src = sources[ident]
        a, b = [seconds(s[k]) for k in ("in", "out")]
        start, end = round(a*rate), round(b*rate)
        if min(a, start/rate) < src["lo"] - 1e-7 or max(b, end/rate) > src["hi"] + 1e-7 or end-start < 2:
            raise ValueError(f"{sid} 为空、过短或超出素材安全范围")
        fingerprint = src["meta"]["id"]
        if start < used.get(fingerprint, 0) and not s.get("replay"):
            raise ValueError(f"{sid} 重叠或倒序。仅有剪辑意图时填写 replay 说明")
        if "replay" in s:
            label(s["replay"])
        used[fingerprint] = max(end, used.get(fingerprint, 0))
        zooms, last = [], start
        for z in s.get("focus", []):
            allowed(z, "in out box why", sid)
            x, y, cw, ch = box = z["box"]
            f, t = [round(seconds(z[k])*rate) for k in ("in", "out")]
            if not last <= f < t <= end:
                raise ValueError(f"{sid} 的局部放大重叠或不在镜头内")
            if any(type(n) is not int or n < 0 or n % 2 for n in box) or min(cw, ch) < 16 or (
                x+cw > src["meta"]["width"] or y+ch > src["meta"]["height"] or cw*h != ch*w
            ):
                raise ValueError(f"{sid} 的 box 须在原画面内、全为偶数且与输出等比例")
            zooms.append([f-start, t-start, box, label(z["why"])])
            last = t
        extra = hold if i == len(doc["shots"])-1 else 0
        length = end-start+extra
        samples = round((pos+length)*48000/rate) - round(pos*48000/rate)
        shots.append(dict(id=sid, src=ident, name=label(s["name"]), why=label(s["why"]),
                    first=start, stop=end, at=pos, frames=length, samples=samples,
                    zooms=zooms, hold=extra, fade=fade if extra else 0,
                    replay=s.get("replay", "")))
        pos += length
    plan = dict(title=doc["title"], sources=sources, shots=shots, fps=rate, width=w,
                height=h, frames=pos, gain=gain)
    from bridges import check_joins
    check_joins(plan,doc["shots"])
    check_protected(plan, doc["sources"])
    plan["timeline_sha256"] = hashlib.sha256(document_bytes).hexdigest()
    plan["timeline_path"] = path
    return plan


def check_protected(plan, sources):
    """Declared moments must survive as continuous, unobscured intervals in this edit."""
    fps = plan["fps"]
    for ident, spec in sources.items():
        ranges = spec.get("protect", [])
        if not isinstance(ranges, list):
            raise ValueError(f"{ident} 的 protect 应为区间列表")
        src = plan["sources"][ident]
        for item in ranges:
            allowed(item, "in out why", f"{ident} 的保护区间")
            why = label(item["why"])
            a, b = (seconds(item[k]) for k in ("in","out"))
            if not src["lo"] <= a < b <= src["hi"]:
                raise ValueError(f"{ident} 保护区间为空或越界 · {why}")
            reason = "被删、截短或拆开"
            for s in plan["shots"]:
                if s["src"] != ident or s["replay"]:
                    continue
                first, stop = s["first"]/fps, s["stop"]/fps
                if first > a+1e-8 or stop < b-1e-8:
                    continue
                left = (s["enter"][1] if s["enter"] else 0)/fps
                right = (s["leave"][1] if s["leave"] else 0)/fps
                if src["track"] is not None:
                    left = max(left, (s["audio_start_fade"]-s["pre"])/48000)
                    right = max(right, (s["audio_end_fade"]-s["post"])/48000)
                if a < first+left-1e-8 or b > stop-right+1e-8:
                    reason = "与转场或声音淡化重叠，请留出余量"
                    continue
                if s["lock"] and b > first+s["lock"]/fps+1e-8:
                    reason = "被定格遮住"
                    continue
                if any(first+u/fps < b-1e-8 and first+v/fps > a+1e-8
                       for u,v,*_ in s["zooms"]+s["details"]):
                    reason = "与局部放大重叠"
                    continue
                shift = (s["at"]-s["first"])/fps
                s.setdefault("protected", []).append({
                    "source_in":stamp(a), "source_out":stamp(b),
                    "at":stamp(a+shift), "until":stamp(b+shift), "why":why})
                break
            else:
                raise ValueError(f"{ident} {stamp(a)}–{stamp(b)} 保护区间{reason} · {why}")


def binding(plan):
    """Include resolved edits and tracks without tying source relocation to one machine."""
    inputs = {k: [v["meta"]["id"], v["track"], v["lo"], v["hi"]]
              for k,v in plan["sources"].items()}
    effective = [inputs, plan["width"], plan["height"], plan["fps"], plan["gain"], plan["shots"]]
    return {"timeline_sha256":plan["timeline_sha256"], "edit_sha256":key(effective)}


def shot_keys(plan):
    """Identify changed sound, visuals and handles even when shot times have not moved."""
    keys = {}
    for shot in plan["shots"]:
        src = plan["sources"][shot["src"]]
        params = {k:v for k,v in shot.items() if k not in ("at","why","name","protected")}
        keys[shot["id"]] = key([src["meta"]["id"],src["track"],params,plan["gain"],
                                plan["width"],plan["height"],plan["fps"]])
    return keys


def seal_report(report, plan):
    report.update(binding(plan))
    report["shot_keys"] = shot_keys(plan)
    report["record_sha256"] = key(report)


def verify_report(report, movie_hash, plan=None):
    if not report.get("full_decode") or movie_hash != report["sha256"]:
        raise ValueError("检查记录与成片不匹配，或未通过完整解码")
    fields = ("timeline_sha256", "edit_sha256", "record_sha256")
    if any(k in report for k in fields):
        body = {k:v for k,v in report.items() if k != "record_sha256"}
        if report.get("record_sha256") != key(body) or not all(report.get(k) for k in fields):
            raise ValueError("检查记录不完整或已被改动")
    elif plan is not None:
        raise ValueError("旧版报告缺少时间线指纹，可不带 --timeline 单独回看。如需同版校验，请另存新版成片")
    if plan is not None:
        if (any(report[k] != val for k,val in binding(plan).items())
                or shot_keys(plan) != report.get("shot_keys")
                or cue_sheet(plan) != report["cuts"] or plan["fps"] != report["fps"]
                or {k:v["meta"]["id"] for k,v in plan["sources"].items()} != report["sources"]):
            raise ValueError("时间线、声轨或素材与成片不符，请选渲染时的版本")


def cue_sheet(plan):
    fps = plan["fps"]
    rows = []
    for s in plan["shots"]:
        rows.append({"id": s["id"], "name": s["name"], "src": s["src"],
            "source_in": stamp(s["first"]/fps), "source_out": stamp(s["stop"]/fps),
            "at": stamp(s["at"]/fps), "until": stamp((s["at"]+s["frames"])/fps),
            "why": s["why"], "replay": s["replay"]})
        if s.get("protected"):
            rows[-1]["protected"] = s["protected"]
    return rows
