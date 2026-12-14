"""Project-local episode handoffs, source overlap checks and scoped editorial feedback."""
import argparse
import json
import os
from pathlib import Path
import re
import tempfile

from media import key, main_guard, read_json, seconds, stamp, write_new
from render import digest
from timeline import cue_sheet, label, parse, shot_keys, verify_report


def episode(value):
    m = re.fullmatch(r"[Pp]?([0-9]{1,6})", value)
    if not m or not int(m[1]):
        raise argparse.ArgumentTypeError("用 P01、P02 等正数集号")
    return int(m[1])


def read_book(folder):
    if folder.exists() and not folder.is_dir():
        raise ValueError("续剪记录应为单独的本地目录")
    entries = []
    for i,path in enumerate(sorted(folder.glob("entry-*.json")),1):
        if path.name != f"entry-{i:06d}.json" or path.is_symlink():
            raise ValueError(f"续剪记录编号不连续或路径异常 {path.name}")
        row = read_json(path)
        if (not isinstance(row,dict) or row.get("previous") != (entries[-1]["checksum"] if entries else None)
                or row.get("checksum") != key({k:v for k,v in row.items() if k!="checksum"})):
            raise ValueError(f"续剪记录有变动，请核对备份 {path.name}")
        entries.append(row)
    return entries


def append(folder, entries, item):
    seq = len(entries)+1
    row = dict(item, previous=entries[-1]["checksum"] if entries else None)
    row["checksum"] = key(row)
    # Publish only a complete record. A competing writer cannot replace an existing entry.
    folder.mkdir(parents=True,exist_ok=True)
    target=folder/f"entry-{seq:06d}.json"
    with tempfile.TemporaryDirectory(dir=folder,prefix=".pending-") as tmp:
        pending=Path(tmp)/"entry.json"
        write_new(pending,row)
        if os.name=="nt":
            pending.rename(target)
        else:
            os.link(pending,target)
    return seq


def current(entries):
    return {row["ep"]:row for row in entries if row["kind"]=="episode"}


def preferences(entries, ep=None, shared=False):
    # A later user correction with the same scope and topic replaces only that rule.
    rules = {}
    for row in entries:
        if row["kind"]!="feedback":
            continue
        scope = row["scope"]
        if shared and scope!="general":
            continue
        if scope=="episode" and row["ep"]!=ep:
            continue
        k = (scope,row["topic"])
        if row["rule"]:
            rules[k] = {field:row[field] for field in ("scope","topic","rule","evidence")}
        else:
            rules.pop(k,None)
    return list(rules.values())


def history(book, ep):
    # Include the published context as well as the edit. Reconfirming unchanged work
    # should not invalidate every following episode.
    return {str(n):key([r["record_sha256"],r["seen"],r["open"],r.get("closes",[])])
            for n,r in book.items() if n<ep}


def stale(book):
    result = {}
    for ep,r in sorted(book.items()):
        changed = [int(n) for n,h in history(book,ep).items() if h!=r["before"].get(n)]
        if changed:
            result[ep] = changed
    return result


def handoffs(book, ep=None):
    """Only use resolutions the viewer has reached. Invalidate them after upstream revisions."""
    outdated = stale(book)
    closed = {}
    for n,r in sorted(book.items()):
        if n in outdated or (ep is not None and n>=ep):
            continue
        for prior in r.get("closes",[]):
            closed[prior] = n
    rows = []
    for n,r in sorted(book.items()):
        if ep is not None and n not in (ep-1,ep) and not (n<ep and r["open"] and n not in closed):
            continue
        row = {k:r[k] for k in ("ep","movie","timeline","seen","open","next","review","explain")}
        if n in closed:
            row["closed_by"] = closed[n]
            row["open"] = ""
        if r.get("closes"):
            row["closes"] = r["closes"]
        rows.append(row)
    return rows


def spans(record):
    for cut in record["cuts"]:
        yield (record["sources"][cut["src"]], cut,
               seconds(cut["source_in"]),seconds(cut["source_out"]))


def issues(book, ep, proposed, against=None):
    """Use original source identity and half-open source times, never episode offsets."""
    by_id = {}
    for identity,cut,a,b in spans(proposed):
        by_id.setdefault(identity,[]).append((cut,a,b))
    alerts = []
    for num,previous in sorted(book.items()):
        if num==ep:
            continue
        for identity,old,start,end in spans(previous):
            for cut,a,b in by_id.get(identity,[]):
                lo,hi = max(start,a),min(end,b)
                if lo<hi:
                    alerts.append(dict(reason="跨集重叠",episode=num,old_shot=old["id"],
                        shot=cut["id"],src=cut["src"],start=stamp(lo),end=stamp(hi),
                        replay=cut.get("replay","")))
    older = [book[ep]] if ep in book else []
    if against is not None and (not older or older[0]["record_sha256"]!=against.get("record_sha256")):
        older.append(against)
    for previous in older:
        for identity,old,_,_ in spans(previous):
            for keep in old.get("protected",[]):
                a,b = seconds(keep["source_in"]),seconds(keep["source_out"])
                if not any(seconds(k["source_in"])<=a and seconds(k["source_out"])>=b
                           for cut,_,_ in by_id.get(identity,[]) if not cut.get("replay")
                           for k in cut.get("protected",[])):
                    alerts.append(dict(reason="旧版保护范围缩小或取消",version=previous["sha256"][:12],
                        src=old["src"],start=stamp(a),end=stamp(b),why=keep["why"]))
    for n,changes in stale(book).items():
        if n<=ep:
            alerts.append(dict(reason="前集版本或已知信息变化，需复核承接",episode=n,changed=changes))
    return alerts


def review_points(old, new):
    """Compare adjacent shot identities too. A deletion can change two unedited cuts."""
    if old is None:
        return []
    def neighbors(cuts):
        ids = [None]+[cut["id"] for cut in cuts]+[None]
        return {sid:(ids[i-1],ids[i+1]) for i,sid in enumerate(ids[1:-1],1)}
    before,after = neighbors(old["cuts"]),neighbors(new["cuts"])
    points = []
    for c in new["cuts"]:
        sid = c["id"]
        if sid not in before:
            why = "新增镜头"
        elif sid not in old.get("shot_keys",{}):
            why = "旧版无镜头指纹，核对原声与画面"
        elif new["shot_keys"][sid] != old["shot_keys"][sid]:
            why = "内容、效果或原声有改动"
        elif after[sid] != before[sid]:
            why = "相邻镜头改变，复查接缝"
        else:
            continue
        points.append(dict(shot=sid,at=c["at"],until=c["until"],reason=why))
    for c in old["cuts"]:
        if c["id"] not in after:
            points.append(dict(shot=c["id"],old_at=c["at"],reason="已删镜头，确认前因或反应仍看得懂"))
    return points


def checked(movie,plan=None):
    if movie.suffix.lower()!=".mp4" or not movie.is_file():
        raise ValueError("请给出本地成片 MP4")
    report = read_json(movie.with_suffix(".check.json"))
    verify_report(report,digest(movie),plan)
    return report


def check_samples(folder,report):
    from review import samples_key
    receipt = read_json(folder/"review.json")
    if (not receipt.get("timeline_checked") or receipt.get("record_sha256")!=report["record_sha256"]
            or receipt.get("movie_sha256")!=report["sha256"]
            or receipt.get("samples_sha256")!=samples_key(folder)):
        raise ValueError("复查样本与本版不符，请用 review.py --timeline 重新抽查")
    return receipt["samples_sha256"]


def emit(data):
    print(json.dumps(data,ensure_ascii=False,indent=2))


def options():
    p=argparse.ArgumentParser(description="按工程记录采用的版本、观众已知信息和明确反馈。文件只保存在本地。")
    commands=p.add_subparsers(dest="action",required=True)
    for name in ("status","check","save","feedback"):
        sub=commands.add_parser(name)
        sub.add_argument("folder",type=Path,help="当前游戏的续剪记录目录")
        if name=="status":
            sub.add_argument("--episode",type=episode)
            sub.add_argument("--shared",type=Path,help="仅引入指定目录中明确通用的偏好")
        elif name=="feedback":
            sub.add_argument("--scope",choices=("episode","game","general"),required=True)
            sub.add_argument("--episode",type=episode)
            sub.add_argument("--topic",required=True)
            sub.add_argument("--evidence",required=True,help="用户明确表达或修改这条偏好的依据")
            choice=sub.add_mutually_exclusive_group(required=True)
            choice.add_argument("--rule")
            choice.add_argument("--retire",action="store_true")
        else:
            sub.add_argument("episode",type=episode)
            sub.add_argument("timeline",type=Path)
            sub.add_argument("--source",action="append",default=[])
            sub.add_argument("--against",type=Path,help="可另外核对的旧版 MP4")
            if name=="save":
                sub.add_argument("movie",type=Path)
                sub.add_argument("--samples",type=Path,required=True,help="本版 review.py 输出目录")
                sub.add_argument("--seen",required=True,help="观众实际看到了什么")
                sub.add_argument("--open",default="",help="后续仍需留意的线索")
                sub.add_argument("--close",action="append",type=episode,default=[],
                                 help="本集已交代的前集线索，可多次传入对应集号")
                sub.add_argument("--next",required=True,help="下一处源时间及接入方式")
                sub.add_argument("--review",required=True,help="本次实际看过、听过的范围与结论")
                sub.add_argument("--explain",default="",help="逐项说明重复、保护变化或上集返剪的核对结论")
    return p.parse_args()


def main():
    a=options()
    entries=read_book(a.folder)
    book=current(entries)
    if a.action=="feedback":
        if (a.scope=="episode")!=(a.episode is not None):
            raise ValueError("仅单集反馈需要 --episode")
        item=dict(kind="feedback",scope=a.scope,ep=a.episode,topic=label(a.topic),
                  evidence=label(a.evidence),rule=None if a.retire else label(a.rule))
        emit({"entry":append(a.folder,entries,item)})
        return
    if a.action=="status":
        active=preferences(entries,a.episode)
        shared=preferences(read_book(a.shared),shared=True) if a.shared else []
        emit(dict(episodes=handoffs(book,a.episode),recheck=stale(book),
                  preferences=active,shared=shared))
        return
    plan=parse(a.timeline,dict(x.split("=",1) for x in a.source))
    sources={k:v["meta"]["id"] for k,v in plan["sources"].items()}
    proposed=dict(sources=sources,cuts=cue_sheet(plan),shot_keys=shot_keys(plan))
    against=checked(a.against) if a.against else None
    alerts=issues(book,a.episode,proposed,against)
    if a.action=="check":
        emit(dict(review_needed=alerts, recheck=stale(book),
                  review_points=review_points(against or book.get(a.episode),proposed)))
        return
    if alerts and not a.explain.strip():
        emit(alerts)
        raise ValueError("请先复核这些位置，确有保留依据时用 --explain 记录理由")
    if any(n>=a.episode or n not in book or not book[n]["open"] for n in a.close):
        raise ValueError("--close 只能指向有未收线索的前集")
    report=checked(a.movie,plan)
    samples_sha256=check_samples(a.samples,report)
    item=dict(kind="episode",ep=a.episode,before=history(book,a.episode),samples_sha256=samples_sha256,
              timeline=a.timeline.name,movie=a.movie.name,sha256=report["sha256"],
              record_sha256=report["record_sha256"],timeline_sha256=report["timeline_sha256"],
              seen=label(a.seen),open=a.open.strip(),closes=sorted(set(a.close)),
              next=label(a.next),review=label(a.review),
              explain=a.explain.strip(),alerts=alerts,**proposed)
    number=append(a.folder,entries,item)
    book[a.episode]=item
    emit(dict(entry=number, recheck=stale(book)))


if __name__=="__main__":
    main_guard(main)
