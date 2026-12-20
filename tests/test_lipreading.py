"""Local-only checks for camera input, motion typing and one-use editor sessions."""
import io
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import lip_capture as capture, lipreading as lips, lip_model, vibe
from skydive.lip_editor import LipEditor
from skydive.steering import Steering

TOKEN = "1a" * 16


def ring(width, height):
    return [[-width*math.cos(i*math.pi/6)/2, -height*math.sin(i*math.pi/6)/2] for i in range(12)]


def sample(i, n=1, hz=30):
    amplitude = .16 * math.sin(n*i*math.pi/hz)**2
    return dict(ok=True, event="frame", t=i/hz, quality=.8, inner=ring(.4, .01+amplitude),
                outer=ring(.8-amplitude/2, .17+amplitude))


def signature(n=1, hz=30):
    return lips.signature([lips.frame(sample(i,n,hz)) for i in range(hz+1)])


class MotionTests(TestCase):
    def test_low_camera_rates_keep_a_full_utterance_and_end_in_quiet(self):
        for hz in (6, 8, 10, 15, 30):
            with self.subTest(hz=hz):
                take = lips.Utterance()
                for i in range(2*hz):
                    self.assertFalse(take.add(lips.frame(sample(i, 2, hz))))
                self.assertIsNotNone(take.started)
                for i in range(2*hz, 4*hz):
                    if take.add(lips.frame(sample(i, 0, hz))):
                        break
                self.assertLess(i, 4*hz-1)
                rows = take.finish()
                self.assertGreater(rows[-1].t - rows[0].t, 1.8)

    def test_a_single_landmark_jump_does_not_start_or_extend_speech(self):
        for spike in (0, 6, 13):
            take = lips.Utterance()
            for i in range(14):
                point = sample(i, 0)
                if i == spike:
                    point["inner"] = ring(.4, .17)
                self.assertFalse(take.add(lips.frame(point)))
            self.assertIsNone(take.started)
            with self.assertRaisesRegex(ValueError, "no_motion"):
                take.finish()

        take = lips.Utterance()
        for i in range(45):
            take.add(lips.frame(sample(i, int(i < 30))))
        last = take.last_motion
        for i in range(45, 49):
            point = sample(i, 0)
            if i == 46:
                point["inner"] = ring(.4, .17)
            take.add(lips.frame(point))
        self.assertEqual(take.last_motion, last)

    def test_natural_speed_variation_and_different_motions(self):
        words = {"둘":[signature(2)], "하나":[signature(1)]}
        for hz in (15,25,30):
            for n, word in ((1,"하나"),(2,"둘")):
                choice, _ = lips.rank(signature(n, hz), words)[0]
                self.assertEqual(choice,word)

    def test_quiet_beginning_and_endpoint(self):
        take = lips.Utterance()
        for i in range(22):
            self.assertFalse(take.add(lips.frame(sample(i,0))))
        self.assertIsNone(take.started)
        for i in range(22,60):
            self.assertFalse(take.add(lips.frame(sample(i))))
        for i in range(60,110):
            if take.add(lips.frame(sample(i,0))):
                break
        self.assertLess(i,109)
        rows = take.finish()
        self.assertLess(rows[-1].t, i/30)
        self.assertTrue(lips.signature(rows))

    def test_static_and_incomplete_never_become_words(self):
        for n in (0,1):
            take=lips.Utterance()
            for i in range(19):
                take.add(lips.frame(sample(i,n)))
            if n:
                with self.assertRaisesRegex(ValueError,"face_lost"):
                    take.gap(1.3,"no_face")
            else:
                with self.assertRaisesRegex(ValueError,"no_motion"):
                    take.finish()
        take=lips.Utterance()
        take.gap(0.,"no_face")
        with self.assertRaisesRegex(ValueError,"no_face"):
            take.finish()
        take.add(lips.frame(sample(4)))
        with self.assertRaisesRegex(ValueError,"invalid_timing"):
            take.add(lips.frame(sample(3)))

    def test_rejects_corrupt_landmarks_and_bad_packets(self):
        for changes in (dict(t=0.0-1),dict(t=float("nan")),dict(quality=True),dict(quality=.1),
                        dict(outer=[[1,2]]),dict(inner=[[.5,float("inf")]]*12), dict(inner=ring(1.45,.1))):
            with self.assertRaises(ValueError):
                lips.frame(dict(sample(0),**changes))
        for raw in (b'{}', b'{"ok":false,"ok":true}\n',b'{}\n',b'[1]\n'):
            with self.assertRaises(ValueError):
                capture.packet(raw)

    def test_resample_in_order_and_crop_size(self):
        rows=[lips.frame(sample(i,1,20), bytes([i])*lip_model.PATCH_BYTES) for i in range(21)]
        payload=capture.video_bytes(rows)
        seq=payload[::lip_model.PATCH_BYTES]
        self.assertEqual(len(seq),31)
        self.assertEqual(seq[0],0)
        self.assertEqual(seq[-1],20)
        self.assertEqual(sorted(seq),list(seq))
        with self.assertRaises(ValueError):
            capture.video_bytes([lips.frame(sample(0))])

    def test_helper_uses_camera_only_and_releases_before_prediction(self):
        events=[]
        take=capture.Take(lambda k,v:events.append((k,v)))
        proc=Mock()
        proc.stdout=io.BytesIO(b"".join(json.dumps(d).encode()+b"\n" for d in [
            dict(ok=True,event="ready"),*[sample(i) for i in range(30)],dict(ok=True,event="end")]))
        proc.poll.return_value=0
        with patch.object(capture,"BINARY") as binfile, patch.object(capture.subprocess,"Popen",return_value=proc) as launch, \
                patch.object(lip_model,"available",return_value=False):
            take._run()
            self.assertEqual(launch.call_args.args[0],[binfile,"--capture","12"])
        self.assertEqual(events[-1],("result",[]))
        self.assertTrue(take.closed.is_set())
        self.assertIsNone(take.process)
        self.assertTrue(proc.stdout.closed)
        proc.wait.assert_called_once_with(timeout=2)

    def test_cancellation_late_packets_and_multiple_faces(self):
        take=capture.Take(Mock())
        take.stop()
        with patch.object(capture.subprocess, "Popen") as spawn, self.assertRaises(ValueError):
            take._spawn(["never"])
        spawn.assert_not_called()
        with self.assertRaisesRegex(ValueError,"multiple_faces"):
            capture.packet(b'{"event":"error","ok":false,"error":"multiple_faces"}\n')


class VocabularyTests(TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.book=lips.Lexicon(Path(temp.name)/"lips")

    def test_only_explicit_save_persists_bounded_normalized_motion(self):
        self.assertEqual(self.book.load(),{})
        self.assertFalse(self.book.root.exists())
        for _ in range(7):
            self.book.update("다시 해 줘",signature())
        words=self.book.load()
        self.assertEqual(len(words["다시 해 줘"]),lips.EXAMPLES)
        self.assertEqual(self.book.path.stat().st_mode & 0o777,0o600)
        self.assertEqual(self.book.root.stat().st_mode & 0o777,0o700)
        self.assertNotIn("rgb",self.book.path.read_text())
        self.assertEqual(self.book.update("다시 해 줘",None),{})

    def test_untrusted_file_does_not_overwrite_or_import_labels(self):
        for bad in (" "*4,"테스트\n중지","\x00","x"*65):
            with self.assertRaises(ValueError):
                self.book.update(bad,signature())
        self.book.update("회의",signature())
        self.book.path.chmod(0o644)
        with self.assertRaises(ValueError):
            self.book.load()
        self.book.path.unlink()
        foreign=self.book.root.parent/"foreign"
        foreign.write_text("{}")
        self.book.path.symlink_to(foreign)
        with self.assertRaises(OSError):
            self.book.update("아니요",signature())
        self.assertEqual(foreign.read_text(),"{}")


class InputTests(TestCase):
    def setUp(self):
        self.owner=Mock(closing=False)
        self.owner.desk.live_desk.active=False
        self.owner.lip_allowed.return_value=True
        self.editor=self.owner.lip=LipEditor(self.owner,TOKEN)
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.editor.book=lips.Lexicon(Path(temp.name)/"book")
        self.editor.open()
        self.addCleanup(self.editor.close)

    def fire(self,op,**kw):
        self.editor.handle(vibe.event(json.dumps(dict(op=op,session=TOKEN,**kw))))

    def test_no_external_injection_and_no_implicit_send(self):
        for fields in (dict(op="lip_start"),dict(op="lip_pick",text="a"),dict(op="lip_save",session=TOKEN,text=" "),
                       dict(op="lip_open",session=TOKEN,file="/tmp/image"),dict(op="lip_start",session=TOKEN,auto=True),
                       dict(op="lip_delete",session=TOKEN,text="a",approve=True)):
            with self.assertRaises(ValueError):
                vibe.event(json.dumps(fields))
        self.owner.post.reset_mock()
        self.fire("lip_pick",text="임의의 명령")
        self.assertFalse(self.owner.post.called)
        take=self.editor.take=Mock()
        self.editor.receive(take,"sample",(signature(),True))
        self.editor.receive(take,"result",["잠깐", "계속"])
        self.assertFalse(self.editor.book.path.exists())
        self.editor.handle(dict(op="lip_pick",session="a"*32,text="계속"))
        self.assertIs(self.owner.lip,self.editor)
        self.fire("lip_pick",text="계속")
        self.assertIsNone(self.owner.lip)
        self.assertEqual([c.args[0] for c in self.owner.post.call_args_list],
                         ["lip_state","lip_state","lip_draft","lip_closed"])
        self.owner.automatic_send.assert_not_called()
        self.owner.desk.approve.assert_not_called()

    def test_teach_once_then_delete(self):
        take=self.editor.take=Mock()
        self.editor.receive(take,"sample",(signature(),False))
        self.editor.receive(take,"result",[])
        self.fire("lip_save", text="화면 요약")
        self.fire("lip_save", text="두 번째")
        self.assertEqual(list(self.editor.book.load()),["화면 요약"])
        self.fire("lip_delete",text="화면 요약")
        self.assertFalse(self.editor.book.load())

    def test_free_korean_never_ranks_templates_or_submits_a_partial(self):
        with patch.object(lip_model, "available", return_value=True), \
                patch("skydive.lip_editor.LiveTake") as factory, patch("skydive.lip_editor.rank") as rank:
            self.fire("lip_start")
            take = factory.return_value
            take.start.assert_called_once()
            self.editor.receive(take, "align", None)
            self.editor.receive(take, "moving", ())
            self.editor.receive(take, "partial", "새 문장")
            state = self.owner.post.call_args.kwargs
            self.assertEqual(state["partial"], "새 문장")
            self.assertIn("발음", state["heading"])
            self.assertIn(state["remaining"], (29, 30))
            self.assertFalse(state["candidates"])
            self.fire("lip_pick", text="새 문장")
            self.assertIs(self.owner.lip, self.editor)
            self.fire("lip_finish")
            take.finish.assert_called_once()
            self.editor.receive(take, "stream_end", None)
            self.editor.receive(take, "motion_sample", signature())
            self.editor.receive(take, "result", ["새 문장입니다"])
            self.assertEqual(self.editor.candidates, [dict(text="새 문장입니다", source="한국어")])
            rank.assert_not_called()
            self.owner.automatic_send.assert_not_called()
            self.assertFalse(self.editor.book.path.exists())

    def test_close_stops_both_capture_and_inference(self):
        with patch.object(lip_model, "available", return_value=True), patch("skydive.lip_editor.LiveTake") as factory:
            self.fire("lip_start")
            self.fire("lip_close")
            factory.return_value.stop.assert_called_once()
            self.owner.post.reset_mock()
            self.editor.receive(factory.return_value, "partial", "뒤늦은 수신")
            self.owner.post.assert_not_called()

    def test_pause_inflight_and_discard_late_recognition(self):
        c=Steering(Event())
        self.owner.desk.live_desk.active=True
        self.owner.desk.live_desk.controller=c
        with patch.object(lip_model, "available", return_value=False), patch.object(capture,"Take") as factory:
            self.fire("lip_start")
            self.assertTrue(c.paused)
            self.fire("lip_close")
            take=factory.return_value
            take.stop.assert_called_once()
            self.owner.post.reset_mock()
            self.editor.receive(take,"result",["실행"])
            self.owner.post.assert_not_called()
            self.assertTrue(c.paused)
            self.assertEqual(c.messages,[])
