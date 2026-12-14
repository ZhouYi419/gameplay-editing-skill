"""Local-only tests for revision checks, episode memory and resumable media work."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1]/"edit-gameplay"/"scripts"
sys.path.insert(0,str(SCRIPTS))
import media
import series
import timeline


def shot(sid,start,stop,src="A"):
    return {"id":str(sid), "src":src,"name":"街道","why":"寻找门牌","in":start,"out":stop}


def sample():
    return dict(version=1,title="P01",sources={"A":dict(file="source.mp4",audio=0)},
                shots=[shot(1,0,2),shot(2,3,5),shot(3,6,8)])


def store(path,data):
    path.write_text(json.dumps(data,ensure_ascii=False),encoding="utf8")


def report_for(plan):
    result=dict(sha256="movie",full_decode=True,sources={"A":"fingerprint"},
                fps=plan["fps"],cuts=timeline.cue_sheet(plan))
    timeline.seal_report(result,plan)
    return result


class Versions(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        self.file=self.root/"edit.json"
        (self.root/"source.mp4").write_bytes(b"sample")
        self.meta=dict(id="fingerprint",width=320,height=180,fps=10,duration=12,
                       audio=["a","b"],video="h264",rotate=False,hdr=False)
        self.orig=sample()
        self.base=self.plan(self.orig)
        self.report=report_for(self.base)

    def plan(self,doc,overrides=None):
        store(self.file,doc)
        with patch.object(timeline,"probe",return_value=self.meta):
            return timeline.parse(self.file,overrides)

    def test_different_effect_track_gain_or_zoom_rejected_even_with_same_cue_sheet(self):
        for name in ("transition","track","gain","zoom"):
            with self.subTest(change=name):
                doc=sample()
                if name=="transition":
                    doc["shots"][1]["transition"]=dict(kind="dip",duration=.4,why="跨日")
                if name=="track":
                    doc["sources"]["A"]["audio"]=1
                if name=="gain":
                    doc["gain_db"]=-3
                if name=="zoom":
                    doc["shots"][1]["focus"]=[dict(box=[0,0,160,90],why="提示",**{"in":3.2,"out":4})]
                plan=self.plan(doc)
                self.assertEqual(timeline.cue_sheet(plan),self.report["cuts"])
                self.assertNotEqual(timeline.binding(plan)["edit_sha256"],self.report["edit_sha256"])
                with self.assertRaisesRegex(ValueError,"时间线"):
                    timeline.verify_report(self.report,"movie",plan)
                points=series.review_points(self.report,report_for(plan))
                self.assertEqual([c["shot"] for c in points],
                                 {"transition":["1","2"],"zoom":["2"]}.get(name,["1","2","3"]))

    def test_relocate_source_and_reject_changed_report(self):
        new=self.root/"moved.mp4"
        new.write_bytes(b"sample")
        relocated=self.plan(sample(),{"A":new})
        timeline.verify_report(self.report,"movie",relocated)
        self.report["cuts"][0]["why"]="changed"
        with self.assertRaisesRegex(ValueError,"记录"):
            timeline.verify_report(self.report,"movie",relocated)

    def test_legacy_only_for_movie_review(self):
        old=dict(sha256="movie",full_decode=True)
        timeline.verify_report(old,"movie")
        with self.assertRaisesRegex(ValueError,"旧版"):
            timeline.verify_report(old,"movie",self.base)
        with self.assertRaises(ValueError):
            timeline.verify_report(old,"wrong")

    def test_deletion_flags_both_neighbors(self):
        doc=sample()
        doc["shots"].pop(1)
        points=series.review_points(self.report,report_for(self.plan(doc)))
        self.assertEqual([p["shot"] for p in points],["1","3","2"])
        self.assertIn("old_at",points[-1])

    def test_cross_episode_identity_and_half_open_boundaries(self):
        old=dict(self.report,before={})
        new=dict(sources={"B":"fingerprint"},cuts=[dict(self.report["cuts"][0],
                 src="B",source_in=2,source_out=3)])
        self.assertFalse(series.issues({1:old},2,new))
        new["cuts"][0]["source_in"]=1
        hit,=series.issues({1:old},2,new)
        self.assertEqual((hit["start"],hit["end"]),("00:00:01.000","00:00:02.000"))
        new["sources"]["B"]="different"
        self.assertFalse(series.issues({1:old},2,new))

    def test_removed_protection_is_visible(self):
        doc=sample()
        doc["sources"]["A"]["protect"]=[{"in":.5,"out":1.5,"why":"读完线索"}]
        old=dict(report_for(self.plan(doc)),before={})
        hit,=series.issues({1:old},1,self.report)
        self.assertEqual(hit["why"],"读完线索")
        self.assertFalse(series.issues({1:old},1,old))


class History(unittest.TestCase):
    def test_upstream_replacement_marks_following_episodes_only(self):
        book={}
        for ep in (1,2,3):
            book[ep]={"before":series.history(book,ep),"record_sha256":str(ep),"seen":"a","open":"b"}
        self.assertFalse(series.stale(book))
        book[1]["seen"]="删掉了说明书"
        self.assertEqual(series.stale(book),{2:[1],3:[1]})
        book[2]["before"]=series.history(book,2)
        self.assertEqual(series.stale(book),{3:[1]})

    def test_resolved_clue_is_not_spoiled_or_revived_until_upstream_change(self):
        book={}
        for ep in (1,2,3):
            book[ep]=dict(ep=ep,before=series.history(book,ep),record_sha256=str(ep),
                          seen="新发现",open="伞是谁的" if ep==1 else "",closes=[1] if ep==2 else [],
                          movie="a.mp4",timeline="a.json",next="街口",review="已看",explain="")
        self.assertEqual(series.handoffs(book,2)[0]["open"],"伞是谁的")
        self.assertEqual([r["ep"] for r in series.handoffs(book,3)],[2,3])
        book[2]["closes"]=[]
        self.assertEqual(series.handoffs(book,3)[0]["ep"],1)
        book[2]["closes"]=[1]
        book[1]["seen"]="上集换版"
        self.assertEqual(series.handoffs(book,3)[0]["ep"],1)

    def test_concurrent_stale_append_cannot_overwrite(self):
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            series.append(root,[],{"kind":"first"})
            with self.assertRaises(FileExistsError):
                series.append(root,[],{"kind":"later"})
            self.assertEqual(series.read_book(root)[0]["kind"],"first")

    def test_feedback_scope_update_withdrawal_and_damage(self):
        with tempfile.TemporaryDirectory() as work:
            root=Path(work)
            def add(scope,ep,rule):
                item=dict(kind="feedback",scope=scope,ep=ep,rule=rule,topic="路途",evidence="明确反馈")
                series.append(root,series.read_book(root),item)
            add("general",None,"all")
            add("game",None,"old")
            add("episode",1,"one")
            add("game",None,"new")
            rules=lambda ep,shared=False: {r["rule"] for r in series.preferences(series.read_book(root),ep,shared)}
            self.assertEqual(rules(1),{"one","new","all"})
            self.assertEqual(rules(2),{"new","all"})
            self.assertEqual(rules(1,True),{"all"})
            add("game",None,None)
            self.assertEqual(rules(1),{"one","all"})
            row=root/"entry-000002.json"
            data=media.read_json(row)
            data["rule"]="changed"
            store(row,data)
            with self.assertRaisesRegex(ValueError,"变动"):
                series.read_book(root)


class Workflow(unittest.TestCase):
    """Exercise the real CLI with a short, generated two-track clip when FFmpeg is available."""
    def setUp(self):
        try:
            media.encoder()
        except ValueError as exc:
            self.skipTest(str(exc))
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root=Path(folder.name)
        media.ff(["-n","-f","lavfi","-i","testsrc2=size=320x180:rate=10:duration=9",
                  "-f","lavfi","-i","sine=f=320:duration=9","-f","lavfi","-i","sine=f=600:duration=9",
                  "-map","0:v","-map","1:a","-map","2:a","-c:v","libx264","-threads","2",
                  "-c:a","aac",self.root/"source.mp4"])

    def cli(self,name,*args,error=False):
        run=subprocess.run([sys.executable,"-B",SCRIPTS/(name+".py"),*args],
                           cwd=self.root,capture_output=True,encoding="utf8",
                           env=dict(os.environ,PYTHONUTF8="1"))
        self.assertEqual(run.returncode,2 if error else 0,run.stderr+run.stdout)
        return run.stderr if error else run.stdout

    def test_scan_repair_and_untouched_siblings(self):
        args=["source.mp4","scan","--audio","0","--chunk","3","--rate","2","--stride","1"]
        self.cli("scout",*args)
        folder=self.root/"scan"
        for path in ("f0000001.jpg","game.wav","sheet000.jpg","index.json"):
            with self.subTest(file=path):
                target=folder/"part00001"/path
                target.write_bytes(b"" if path.endswith(".jpg") else b"broken")
                self.assertIn("part00001",self.cli("scout",*args,error=True))
                result=self.cli("scout",*args,"--repair")
                self.assertEqual(result.count("复用"),2)
                self.assertIn("2/3 修复",result)
                self.assertGreater(target.stat().st_size,10)
        store(folder/"context.json",{"signature":"stale"})
        self.assertIn("索引",self.cli("scout",*args,error=True))
        self.assertEqual(self.cli("scout",*args,"--repair").count("复用"),3)
        self.assertIn("参数",self.cli("scout",*args,"--repair","--rate","4",error=True))

    def test_export_review_handoff_and_revision(self):
        doc=sample()
        store(self.root/"v1.json",doc)
        self.cli("render","v1.json","--out","v1.mp4")
        self.cli("review","v1.mp4","checks","--timeline","v1.json")
        opts=["--seen","遇到船夫","--next","A 8s","--review","自动化测试"]
        self.cli("series","save","book","P01","v1.json","v1.mp4","--samples","checks",*opts)
        changed=copy.deepcopy(doc)
        changed["shots"][1]["transition"]=dict(kind="dip",duration=.4,why="换场")
        store(self.root/"v2.json",changed)
        self.assertIn("不符",self.cli("review","v1.mp4","bad","--timeline","v2.json",error=True))
        self.assertFalse((self.root/"bad").exists())
        self.assertEqual(self.cli("render","v2.json","--out","v2.mp4").count("复用"),1)
        self.assertIn("样本",self.cli("series","save","book","P01","v2.json","v2.mp4",
                                     "--samples","checks",*opts,error=True))
        self.cli("review","v2.mp4","checks2","--timeline","v2.json")
        self.cli("series","save","book","P01","v2.json","v2.mp4","--samples","checks2",*opts)
        self.assertIn("复核",self.cli("series","save","book","P02","v2.json","v2.mp4",
                                   "--samples","checks2",*opts,error=True))
        status=json.loads(self.cli("series","status","book","--episode","P02"))
        self.assertEqual(status["episodes"][0]["movie"],"v2.mp4")
        (self.root/"checks2"/"edges.wav").write_bytes(b"another reel")
        self.assertIn("样本",self.cli("series","save","book","P01","v2.json","v2.mp4",
                                    "--samples","checks2",*opts,error=True))


if __name__=="__main__":
    unittest.main()
