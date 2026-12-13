"""Offline regression tests for quiet footage, edit continuity and optional protection."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "edit-gameplay" / "scripts"))
import review
import screen
import timeline
from context import collect, regions, scaled


class Sampling(unittest.TestCase):
    @staticmethod
    def picture(line=0, move=False):
        im = Image.new("L", (320,180), color=28)
        pen = ImageDraw.Draw(im)
        if move:
            pen.rectangle((0,0,319,115), fill=200)
        if line:
            pen.text((26,132), "Wait" if line==1 else "Go now", fill=250)
        return im

    def test_quiet_turns_and_no_label_on_static(self):
        frames = [(t, self.picture(n)) for t,n in enumerate([0,0,1,1,2,2,2,0])]
        result = collect(frames,1,8,[])
        self.assertEqual(result["low_motion"],[[0,8]])
        self.assertEqual(result["small_changes"],[2,4,7])
        self.assertFalse(result["sample_gaps"])

    def test_panning_during_a_subtitle(self):
        frames = [(0,self.picture(1)),(1,self.picture(1,True)),(2,self.picture(2))]
        result = collect(frames,1,3,[(12,120,300,160)])
        self.assertEqual(result["small_changes"],[])
        self.assertEqual(result["watched_changes"],[[2]])
        self.assertEqual(result["low_motion"],[])

    def test_gap_is_not_a_long_silence(self):
        result = collect([(t,self.picture()) for t in [0,1,7,8,9]],1,10,[])
        self.assertEqual(result["low_motion"],[[7,10]])
        self.assertEqual(result["sample_gaps"],[[2,7]])

    def test_original_coordinates(self):
        info = dict(width=1280,height=720,rotate=False)
        box = regions(["48,520,1160,120"],info,None)[0]
        self.assertEqual(scaled(box,(320,180),info),(12,130,302,160))
        with self.assertRaises(ValueError):
            regions(["1200,680,230,120"],info,None)
        with self.assertRaises(ValueError):
            regions(["0,0,64,64"],info,[0,0,320,240])


class Review(unittest.TestCase):
    def test_short_and_long_kept_scenes(self):
        for fps in (10,24,60):
            for length in (1, 3*fps, 3*fps+2, 16*fps, 600*fps):
                rows = list(review.keep_rows(20, 20+length, fps))
                self.assertTrue(all(len(row)==6 for row in rows))
                points = [f for row in rows for f in row]
                self.assertEqual(points[:2],[19,20])
                self.assertEqual(points[-2:],[19+length,20+length])
                self.assertTrue(all(0 <= b-a <= fps for a,b in zip(points,points[1:])))

    def test_first_view_hides_answers_and_shows_only_frame_zero(self):
        path = Path("P01.mp4")
        meta = dict(width=1280,height=720,fps=30)
        cut = dict(id="1",name="谜底",why="谜底",src="A",at=0,until=4,source_in=2,source_out=6)
        report = dict(sha256="test",full_decode=True,seconds=4,cuts=[cut],sources={"A":"id"})
        with patch.object(screen,"probe",return_value=meta), \
                patch.object(screen,"read_json",return_value=report), \
                patch.object(screen,"digest",return_value="test"), \
                patch.object(screen,"image_uri",return_value="image") as thumb:
            first = screen.movie(path,"初看",[("谜底","A",4)],spoiler_free=True)
            thumb.assert_called_once_with(path,0,1152,648)
            self.assertNotIn("谜底",json.dumps(first,ensure_ascii=False))
            self.assertTrue(first["cuts"][0]["img"].startswith("data:image/svg+xml"))
            self.assertEqual(first["cuts"][0]["marks"],[("定位",2)])
            self.assertEqual(screen.movie(path,"复看",[])["cuts"][0]["name"],"谜底")


class Protection(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"edit.json"
        (self.path.parent/"source.mp4").write_bytes(b"stub")
        self.meta = dict(id="fake",width=1280,height=720,fps=30,duration=90,
                         audio=["stereo"],video="h264",rotate=False,hdr=False)
        self.keep = {"in":32,"out":36,"why":"确认选择及其回应"}
        self.source = {"file":"source.mp4","protect":[self.keep]}
        self.before = {"id":"1","src":"A","name":"线索","in":4,"out":10,"why":"读到提示"}
        self.choice = {"id":"2","src":"A","name":"门口","in":30,"out":38,"why":"做出选择"}
        self.shots = [self.before,self.choice]

    def check(self):
        doc = dict(version=1,title="测试",sources={"A":self.source},shots=self.shots)
        self.path.write_text(json.dumps(doc),encoding="utf8")
        with patch.object(timeline,"probe",return_value=self.meta):
            return timeline.cue_sheet(timeline.parse(self.path))

    def test_original_timeline_supported(self):
        self.source.pop("protect")
        self.assertNotIn("protected",self.check()[1])

    def test_output_times_include_earlier_cuts(self):
        keep = self.check()[1]["protected"][0]
        self.assertEqual((keep["at"],keep["until"]),("00:00:08.000","00:00:12.000"))

    def test_split_deletion_and_replay(self):
        self.shots.pop()
        with self.assertRaisesRegex(ValueError, "确认选择"):
            self.check()
        self.shots.append(dict(self.choice,replay="重试"))
        with self.assertRaisesRegex(ValueError,"保护区间"):
            self.check()
        self.shots[1] = dict(self.choice,out=34)
        self.shots.append(dict(self.choice,id="3",**{"in":34}))
        with self.assertRaisesRegex(ValueError,"保护区间"):
            self.check()

    def test_crossfade_and_audio_leak(self):
        self.choice["in"] = 31.8
        self.choice["transition"] = dict(kind="dip",duration=.6,why="时间跳跃")
        with self.assertRaisesRegex(ValueError,"转场"):
            self.check()
        self.choice["transition"] = dict(kind="match",tail=.5,why="上段声音延后")
        with self.assertRaisesRegex(ValueError,"声音"):
            self.check()
        self.choice["transition"] = dict(kind="match",lead=.5,why="只提前新环境音")
        self.check()

    def test_no_freezing_or_magnifying_during_reply(self):
        self.choice["lock_at"] = 35.5
        with self.assertRaisesRegex(ValueError,"定格"):
            self.check()
        self.choice.pop("lock_at")
        self.choice["focus"]=[{"in":33,"out":34,"box":[0,0,640,360],"why":"角落提示"}]
        with self.assertRaisesRegex(ValueError,"放大"):
            self.check()

    def test_silent_card_and_audio_handles(self):
        self.keep["in"] = 30
        with self.assertRaisesRegex(ValueError,"声音"):
            self.check()
        self.meta["audio"] = []
        self.check()


if __name__ == "__main__":
    unittest.main()
