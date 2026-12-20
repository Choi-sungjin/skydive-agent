"""Concurrency checks for live revisions. No models, UI or microphone."""
import json
from threading import Event, Thread
from time import monotonic
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import live
from skydive.live_scope import live_goal
from skydive.steering import Steering


class SteeringTests(TestCase):
    def setUp(self):
        self.stop = Event()
        self.s = Steering(self.stop)

    def begin(self):
        return self.s.begin(monotonic()+2)

    def test_read_only_is_revalidated_after_followup(self):
        data=dict(planner="codex",goal="읽어 주세요",frames=True,read_only=True,sites=["https://www.python.org/about/"])
        for changes in [dict(documents=True),dict(read_only=1),dict(read_only="true")]:
            with self.assertRaises(ValueError):
                live_goal(dict(data,**changes))
        scope=live_goal(data)
        self.assertTrue(live_goal(scope.wire()).read_only)
        run=live.LiveRun(scope,Mock(stopped=self.stop,steering=self.s),lambda _:None)
        run.browser=Mock(active=True)
        run.active="browser"
        self.s.submit("이제 눌러 줘",voice=True)
        for name in ("click","type","refresh","back","note","pdf","reveal","move_text"):
            self.assertNotIn(name, run.allowed())
            with self.assertRaises(live.Fault):
                run.act({"action":name})
        with self.assertRaises(live.Fault):
            run.act(dict(action="open",site=0))
        run.browser.perform.assert_not_called()

    def test_spoken_controls_are_local_only_for_the_whole_request(self):
        for pause, resume in (("잠깐만 기다려 주세요", "하던 일 이어서 해 줘"),
                              ("잠시 멈춰줘", "계속 진행해 주세요"),
                              ("Please hold on", "Keep going please")):
            self.assertEqual(self.s.submit(pause, voice=True), "paused")
            self.assertEqual(self.s.submit(resume, voice=True), "resumed")
        self.assertEqual(self.s.messages, [])
        for user in ("멈추지 마", "브라우저만 잠깐 멈춰줘", "please wait and refresh",
                     "하던 일 계속해. 대신 결과도 남겨줘"):
            self.assertEqual(self.s.submit(user, voice=True), "accepted")
        self.assertEqual(self.s.submit("작업을 취소해 주세요", voice=True), "cancelled")

    def test_audio_loss_during_a_correction_never_restarts_an_old_plan(self):
        self.s.microphone_lost()
        self.assertFalse(self.s.paused)
        token = self.s.begin(monotonic()+1)
        self.s.speaking()
        self.s.microphone_lost()
        self.assertTrue(self.s.paused)
        self.assertFalse(self.s.commit(token))
        self.assertEqual(self.s.pending, 0)
        self.assertEqual(self.s.submit("새 지시"), "accepted")
        self.assertFalse(self.s.paused)

    def test_pause_resume_and_global_stop_are_distinct(self):
        t = self.begin()
        self.assertEqual(self.s.submit("잠깐만!"),"paused")
        self.assertTrue(t.wait(.05))
        self.assertFalse(self.stop.is_set())
        self.assertFalse(self.s.commit(t))
        self.assertEqual(self.s.submit("계속"),"resumed")
        latest = self.begin()
        self.assertFalse(latest.is_set())
        self.assertEqual(self.s.submit("중지.",voice=True),"cancelled")
        self.assertTrue(latest.is_set())
        self.assertTrue(self.stop.is_set())
        with self.assertRaisesRegex(ValueError,"cancelled"):
            self.begin()

    def test_two_onsets_do_not_release_until_both_resolve(self):
        turn = self.begin()
        self.s.speaking()
        self.s.speaking()
        self.assertTrue(turn.obsolete.is_set())
        self.assertEqual(self.s.interruptions,1)
        waiting, emitted = Event(), Event()
        def wait():
            waiting.set()
            self.next = self.begin()
            emitted.set()
        worker=Thread(target=wait,daemon=True)
        worker.start()
        self.assertTrue(waiting.wait(1))
        self.assertEqual(self.s.submit("창을 확인해 줘",voice=True),"accepted")
        self.assertFalse(emitted.wait(.06))
        self.s.silence()
        self.assertTrue(emitted.wait(1))
        worker.join(1)
        self.assertEqual(self.next.messages,("창을 확인해 줘",))
        self.assertFalse(self.s.commit(turn))
        self.assertTrue(self.s.commit(self.next))

    def test_late_inputs_cannot_race_finalization_or_leak_across_jobs(self):
        t = self.begin()
        self.assertTrue(self.s.commit(t))
        self.s.speaking()
        self.assertFalse(self.s.seal(t))
        self.s.submit("최신 지시",voice=True)
        self.assertFalse(self.s.seal(t))
        t = self.begin()
        self.s.preview((1,1,b"abc"))
        self.assertTrue(self.s.commit(t))
        self.assertTrue(self.s.seal(t))
        self.s.preview((1,1,b"def"))
        self.assertIsNone(self.s.latest)
        self.assertEqual(self.s.messages,[])
        self.assertEqual(self.s.submit("늦은 결과",voice=True),"closed")
        self.assertEqual(Steering(self.stop).revision,0)

    def test_pause_timeout_and_bounds(self):
        self.assertEqual(self.s.submit("x"*1001),"invalid")
        for _ in range(4):
            self.assertEqual(self.s.submit("x"*1000),"accepted")
        self.assertEqual(self.s.submit("x"),"full")
        with self.assertRaisesRegex(ValueError,"live_timeout"):
            self.s.begin(monotonic()-1)

    def test_new_instruction_at_commit_discards_late_provider_action(self):
        for profile in ("codex", "gemini-helium-xhigh", "claude-team", "ollama-vl", "muse-glimmer-1.5"):
            with self.subTest(profile=profile):
                self.exercise(profile)

    def exercise(self, profile):
        stop=Event()
        steering=Steering(stop)
        engine=Mock(stopped=stop,steering=steering)
        scope=live_goal(dict(goal="첫 페이지를 읽어 줘",planner=profile,
                    sites=["https://www.python.org/about/"], frames=profile in ("codex", "ollama-vl", "muse-glimmer-1.5"),
                    limit=5))
        decisions=iter([dict(action="open",site=1),dict(action="click",index=1),
                        dict(action="finish",summary="작업 완료")])
        states=[]
        def decide(prompt):
            states.append(json.loads(prompt.splitlines()[-1]))
            return next(decisions)
        def progress(event):
            if event["phase"]=="acting" and event["action"]=="click":
                steering.speaking()
                steering.submit("누르지 마",voice=True)

        with patch("skydive.live.LiveBrowser") as browser, patch("skydive.live.DirectVideo") as camera, \
             patch("skydive.live.Planner") as planner, patch("skydive.live.frame_media.ask") as visual, \
             patch("skydive.live.drivers.query") as control:
            b=browser.return_value
            b.active = True
            b.perform.return_value = dict(ok=True, elements=[dict(index=1,role="button",x=.5,y=.5,actions=["press"])],snapshot="1"*64)
            camera.return_value.metadata = dict(app="browser",frames=2, fps=6)
            visual.side_effect = lambda _,prompt,*a,**kw:(json.dumps(decide(prompt)),"test-model")
            control.side_effect = lambda _,prompt,**kw:decide(prompt)
            session=planner.return_value.session
            session.embedded=True
            session.ask.side_effect = lambda prompt,**kw:json.dumps(decide(prompt))
            result = live.LiveRun(scope,engine,progress).run()
        self.assertTrue(result["ok"])
        self.assertTrue(steering.closed)
        self.assertEqual(result["interruptions"],1)
        self.assertEqual(result["instructions"],1)
        self.assertEqual(result["voice_updates"],1)
        self.assertEqual(states[-1]["latest_user_instruction"],"누르지 마")
        self.assertNotIn("누르지 마",str(result))
        self.assertNotIn("click",[c.args[0] for c in b.perform.call_args_list])
        self.assertEqual(scope.goal,"첫 페이지를 읽어 줘")
        self.assertEqual([s["action"] for s in result["steps"]],["open","finish"])
        b.close.assert_called_once()
        camera.return_value.close.assert_called()
