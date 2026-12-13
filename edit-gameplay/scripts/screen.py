"""Build a portable, offline review page. Only verified movies are referenced."""
import argparse
import base64
import io
import json
from pathlib import Path
from urllib.parse import quote
from media import load, read_json, probe, seconds, main_guard, write_new
from review import frame
from render import digest


def image_uri(path, at, w, h):
    thumb = frame(path, at, (w,h))
    buf = io.BytesIO()
    thumb.save(buf, format="JPEG", quality=88, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def number_card(number):
    # A generated chapter number reveals no future frame or plot information.
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 90">'
           '<rect width="160" height="90" fill="#17252b"/>'
           f'<text x="80" y="56" fill="#aaf0ce" font-family="monospace" '
           f'font-size="32" text-anchor="middle">{number:02d}</text></svg>')
    return "data:image/svg+xml," + quote(svg, safe="")


def movie(path, label, marks, spoiler_free=False):
    meta = probe(path)
    report = read_json(path.with_suffix(".check.json"))
    if digest(path) != report["sha256"] or not report["full_decode"]:
        raise ValueError(f"检查记录未匹配 {path.name}")
    seconds_total = report["seconds"]
    cuts = []
    for number, c in enumerate(report["cuts"],1):
        a, b, st, et = (seconds(c[k]) for k in ("at", "until", "source_in", "source_out"))
        cues = [[name, round(a+t-st,4)] for name, src, t in marks if src==c["src"] and st<=t<et]
        z = min(st+(et-st)*.59, et-1/meta["fps"])
        shot = max(a, min(cues[0][1] if cues else a+z-st, b-1/meta["fps"]))
        if spoiler_free:
            name, note = f"片段 {number:02d}", ""
            cues = [("定位",at) for _,at in cues]
            thumb = number_card(number)
        else:
            name, note = c["name"], c["why"]
            thumb = image_uri(path, shot, 224, max(2,round(224*meta["height"]/meta["width"])))
        cuts.append(dict(id=c["id"], name=name, note=note, clip=c["src"],
            source=report["sources"][c["src"]], a=a,b=b,start=st,stop=et,marks=cues,img=thumb))
    poster_at = 0 if spoiler_free else min(1.3, cuts[0]["b"]*.4)
    poster = image_uri(path, poster_at, 1152, max(2,round(1152*meta["height"]/meta["width"])))
    return dict(url=quote(path.name), label=label, fps=meta["fps"], resolution=meta["height"],
                runtime=seconds_total, cuts=cuts, poster=poster)


def main():
    ap = argparse.ArgumentParser(description="为同一目录中的已检查成片创建本地回看页")
    ap.add_argument("html",type=Path)
    ap.add_argument("--title",required=True)
    ap.add_argument("--movie",nargs=2,metavar=("LABEL","MP4"),action="append",required=True)
    ap.add_argument("--mark",nargs=3,metavar=("TITLE","SOURCE_ID","TIME"),action="append",default=[])
    ap.add_argument("--spoiler-free",action="store_true",help="用编号替代预览图和片段名，隐藏理由与定位文字")
    a = ap.parse_args()
    if a.html.suffix.lower() != ".html" or a.html.exists():
        raise ValueError("必须指定新的 HTML 文件")
    marks = [(n,k,seconds(t)) for n,k,t in a.mark]
    movies = []
    for label,file in a.movie:
        path = Path(file).resolve()
        if path.parent != a.html.parent.resolve() or path.suffix.lower() != ".mp4":
            raise ValueError("请将成片和回看页放在同一目录")
        movies.append(movie(path,label,marks,a.spoiler_free))
        print(f"{label} · {len(movies[-1]['cuts'])} 段",flush=True)
    doc = json.dumps(dict(title=a.title,movies=movies),ensure_ascii=False,separators=(",",":"))
    doc = doc.replace("<",r"\u003c").replace(">",r"\u003e").replace("&",r"\u0026")
    template = load(Path(__file__).resolve().parents[1]/"assets"/"screen.html")
    write_new(a.html,template.replace("__LOCAL_REVIEW__",doc))


if __name__ == "__main__":
    main_guard(main)
