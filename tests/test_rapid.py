"""Local command and model-driven output tests. No network, apps or microphones."""
import json
from pathlib import Path
from threading import Event
from unittest import TestCase
from unittest.mock import Mock, patch

from skydive import automatic, live, rapid
from skydive.live_scope import Window
from skydive.steering import Steering


BROWSER = Window(9,10,"com.google.Chrome","Chrome")
DOC = dict(action="deliver", text="문서 내용", steps=["note","browser","pdf","show_pdf"], summary="문서 작성 완료")
DONE = dict(action="finish",summary="변경을 반영했어요.")


class Commands(TestCase):
    def test_whole_utterances_in_the_correct_context_only(self):
        names = {"editor":("텍스트 편집기",)}
        for text, result in [
            ("새로 고침해 줘!", {"action":"refresh"}),
            ("아래로 스크롤해 주세요", {"action":"scroll","direction":"down"}),
            ("위로", {"action":"scroll","direction":"up"}),
            ("내리다", {"action":"scroll","direction":"down"}),
            ("텍스트 편집기 열어", {"action":"launch","app":"editor"}),
            ("위로해줘",None), ("사파리 켜줘", None), ("새로고침하지 마", None),
            ("아래로 내리고 표에서 가격 찾아", None), ("터미널 열어", None),
            ("이 문구를 적어. 위로", None), ("사이트에서 새로고침", None),
        ]:
            with self.subTest(text=text):
                self.assertEqual(rapid.direct_command(text, browser=True, apps=names), result)
        self.assertIsNone(rapid.direct_command("새로고침",browser=False,native=True,apps=names))
        self.assertIsNone(rapid.direct_command("아래로",browser=False,apps=names))

    def test_singular_finder_target_cannot_add_an_extra_reveal(self):
        self.assertEqual(rapid.finder_target("메모를 파인더에서 선택해"),"note")
        self.assertEqual(rapid.finder_target("PDF를 Finder에서 보여줘"),"pdf")
        self.assertIsNone(rapid.finder_target("둘 다 파인더에서 보여줘"))
        choices=list(rapid.paths(True,6,reveal="pdf"))
        self.assertIn("pdf,show_pdf",choices)
        self.assertFalse(any("show_note" in steps for steps in choices))

    def test_verbatim_constraint_only_for_explicit_user_quotes(self):
        goal="내가 말한 문장을 그대로 첫 줄에 넣어 줘"
        self.assertIsNone(rapid.quoted_prefix("음성에 맞춰 문서를 바꿔 줘","새 문구"))
        self.assertIsNone(rapid.quoted_prefix(goal+" 하지 마","새 문구"))
        self.assertIsNone(rapid.quoted_prefix(goal,"특수문자.*"))
        literal=rapid.quoted_prefix(goal,"새 문구.")
        self.assertEqual(literal,"새 문구")
        props=rapid.schema(True,compact=True,quote=literal)["properties"]
        self.assertEqual(props["text"]["pattern"],"^새 문구.*$")
        self.assertNotIn("pattern",props["summary"])

    def test_compact_grammar_always_has_valid_dependencies_and_scope(self):
        for browser in (False,True):
            for budget in range(2,9):
                schema=rapid.schema(browser,compact=True,remaining=budget)
                choices=schema["properties"]["steps"]["enum"]
                self.assertEqual(len(set(choices)),len(choices))
                self.assertIn("pdf",choices)
                self.assertEqual("note,browser,pdf,show_pdf" in choices,browser and budget>=5)
                for path in choices:
                    steps=rapid.expand(dict(DOC,steps=path),budget,browser,compact=True)
                    self.assertLessEqual(len(steps),budget)
        for value in ("note,click","pdf,show_note","note,note","browser","note,"):
            with self.assertRaises(ValueError):
                rapid.expand(dict(DOC,steps=value),7,True,compact=True)

    def test_only_requested_independent_steps_can_be_encoded(self):
        self.assertEqual(rapid.expand(DOC,5,True),[
            dict(action="note",text=DOC["text"]),dict(action="switch",target="browser"),
            dict(action="pdf",copy_note=True),dict(action="reveal",kind="pdf"),
            dict(action="finish",summary=DOC["summary"])])
        self.assertEqual(rapid.expand(dict(DOC,steps=["pdf"],summary=""),2,None),
                         [dict(action="pdf",text=DOC["text"])])
        for steps in [[], "note", ["browser"],["show_pdf","pdf"], ["note","show_pdf"],
                      ["note","note"], ["note","switch"], ["note","launch"],["note","click"],
                      ["pdf", ["reveal"]],["pdf",1],["note","navigate"],["note",None]]:
            with self.subTest(steps=steps), self.assertRaises(ValueError):
                rapid.expand(dict(DOC,steps=steps),8,True)
        for change in [dict(text=""),dict(text="A\x00"),dict(summary=" "),dict(text="a"*5801)]:
            with self.assertRaises(ValueError):
                rapid.expand(dict(DOC,**change),8,True)
        with self.assertRaises(ValueError):
            rapid.expand(DOC,4,True)
        with self.assertRaises(ValueError):
            rapid.expand(DOC,8,None)
        with self.assertRaises(live.Fault):
            live.parse_action(json.dumps(dict(DOC,hidden="click")),["deliver"])
        with self.assertRaises(live.Fault):
            live.parse_action(json.dumps(DOC),["note","pdf"])


class LiveDelivery(TestCase):
    def stub(self,target,**options):
        item=patch(target,**options)
        self.addCleanup(item.stop)
        return item.start()

    def setUp(self):
        self.owner=automatic.DesktopSession("muse-glimmer-1.5")
        self.addCleanup(self.owner.close)
        self.engine=Mock(stopped=Event())
        self.control=self.engine.steering=Steering(self.engine.stopped)
        self.browser=self.owner.browser=Mock(active=True)
        self.browser.process_id.return_value=BROWSER.pid
        self.browser.perform.return_value=dict(ok=True,url="https://example.org/",title="same",
                                                elements=[],viewport={"scroll_y":100,"scroll_max":500})
        self.current=self.stub("skydive.automatic.current_window",return_value=BROWSER)
        self.focus=self.stub("skydive.live.native_action",return_value=dict(ok=True))
        self.camera=self.stub("skydive.live.DirectVideo").return_value
        self.camera.stream=None
        self.camera.read.side_effect=self.read
        self.camera.close.side_effect=lambda: setattr(self.camera,"metadata",None)
        self.responses=[DOC,DONE]
        self.model=self.stub("skydive.live.frame_media.ask",side_effect=self.respond)
        self.stub("skydive.muse_media.plan",side_effect=lambda prompt,clip,fps,token,**kw:
                  self.model(self.owner.profile,prompt,clip,token,**kw))
        self.files=self.stub("skydive.live.Workspace").return_value
        self.files.files={}
        self.files.write_note.side_effect=lambda text:self.write("note")
        self.files.make_pdf.side_effect=lambda text:self.write("pdf")
        self.files.original_text.return_value=DOC["text"]
        self.files.verify.side_effect=lambda name:dict(ok=True,verified=True,file=name)
        self.files.reveal.side_effect=lambda name:dict(ok=True,verified=True,selected=True,file=name)
        self.update=lambda event:None
        self.states=[]

    def read(self,app,**kw):
        self.camera.metadata=dict(app=app,fps=6,frames=2)
        return b"fixture"

    def respond(self,agent,prompt,clip,stopped,**kw):
        self.states.append(json.loads(prompt.splitlines()[-1]))
        return json.dumps(self.responses.pop(0)), "muse-glimmer-1.5:30b"

    def write(self,kind):
        self.files.files[kind]=Path("private")/kind
        return dict(ok=True)

    def execute(self,text="페이지 내용을 메모와 PDF로 써 줘"):
        return live.LiveRun(self.owner.prepare(text),self.engine,self.update,automatic=self.owner).run()

    def test_one_decision_actual_focus_and_independent_verification(self):
        result=self.execute()
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["summary"],DOC["summary"])
        self.assertEqual(result["verified"],["finder","note","pdf"])
        self.assertEqual([s["action"] for s in result["steps"]],["note","switch","pdf","reveal","finish"])
        self.files.make_pdf.assert_called_once_with(DOC["text"])
        self.files.reveal.assert_called_once_with("pdf")
        self.focus.assert_called_once_with("focus",BROWSER,agent=self.owner.profile)
        self.assertEqual(result["turns"],1)
        self.assertEqual(result["finder_target"],"pdf")
        self.assertEqual(result["video_clips"],1)
        self.assertEqual(self.model.call_count,1)
        self.assertIn("deliver",self.states[0]["allowed"])
        self.assertNotIn("note",self.states[0]["allowed"])

    def test_standalone_file_can_finish_without_extra_model_call(self):
        self.responses=[dict(DOC,steps=["pdf"])]
        result=self.execute()
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["verified"],["pdf"])
        self.assertEqual(result["turns"],1)

    def test_unrequested_delivery_is_never_offered(self):
        self.responses=[DONE]
        self.assertTrue(self.execute("여기 제목만 알려줘")["ok"])
        self.assertNotIn("deliver",self.states[0]["allowed"])

    def test_changed_source_abandons_tail_and_summary(self):
        old=self.browser.perform.return_value
        self.browser.perform.side_effect=[old,dict(old,title="changed"),old]
        self.assertEqual(self.execute()["summary"],DONE["summary"])
        self.files.make_pdf.assert_not_called()
        self.files.reveal.assert_not_called()
        self.assertEqual(self.states[-1]["error"],"source_changed")

    def abort_after_note(self,words):
        def change(event):
            if event["phase"]=="verified" and event["action"]=="note":
                self.control.speaking()
                if words:
                    self.control.submit(words,voice=True)
                else:
                    self.control.silence()
        self.update=change
        return self.execute()

    def test_voice_interrupt_between_actions_clears_old_plan(self):
        result=self.abort_after_note("메모만 남겨")
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["summary"],DONE["summary"])
        self.assertEqual(self.states[-1]["latest_user_instruction"],"메모만 남겨")
        self.focus.assert_not_called()
        self.files.make_pdf.assert_not_called()

    def test_onset_without_transcript_invalidates_reserved_plan(self):
        result=self.abort_after_note("")
        self.assertEqual(result["instructions"],0)
        self.assertEqual(result["summary"],DONE["summary"])
        self.files.make_pdf.assert_not_called()

    def test_stop_prevents_the_next_action(self):
        result=self.abort_after_note("중지")
        self.assertEqual(result["error"],"cancelled")
        self.focus.assert_not_called()
        self.files.make_pdf.assert_not_called()

    def test_short_direct_command_does_not_start_inference(self):
        self.browser.perform.return_value.update(verified=True,refreshed=True)
        result=self.execute("새로고침해 줘")
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["transport"],"local_command")
        self.assertFalse(result["realtime"])
        self.camera.read.assert_not_called()
        self.model.assert_not_called()
        self.assertEqual(self.browser.perform.call_args.args[0],"refresh")

    def test_corrected_command_moves_immediately_once_then_reobserves(self):
        self.responses=[DONE]
        def on_frame(event):
            if event["phase"]=="thinking" and not event["revision"]:
                self.control.speaking()
                self.control.submit("아래로",voice=True)
        self.update=on_frame
        view=self.browser.perform.return_value
        self.browser.perform.side_effect=[view,dict(view,viewport={"scroll_y":300}),view]
        result=self.execute("페이지 제목")
        self.assertTrue(result["ok"],result)
        self.assertEqual([s["action"] for s in result["steps"]],["scroll","finish"])
        self.assertEqual(result["steps"][0]["origin"],"local")
        self.assertEqual(self.camera.read.call_count,2)
        self.assertEqual(self.model.call_count,1)
        self.assertEqual(self.states[-1]["history"][-1]["direction"],"down")
        self.assertNotIn("scroll",self.states[-1]["allowed"])
        self.assertEqual(self.states[-1]["already_done"],dict(action="scroll",direction="down"))

    def test_single_scroll_is_not_offered_again_after_observing(self):
        self.responses=[dict(action="observe"),DONE]
        def on_frame(event):
            if event["phase"]=="thinking" and not event["revision"]:
                self.control.submit("아래로",voice=True)
        self.update=on_frame
        view=self.browser.perform.return_value
        self.browser.perform.side_effect=[view,dict(view,viewport={"scroll_y":300}),view,view]
        self.assertTrue(self.execute("화면을 한 번만 스크롤하고 읽어줘")["ok"])
        self.assertTrue(all("scroll" not in s["allowed"] for s in self.states))
        self.assertFalse(rapid.once("메모를 한 번만 만들고 화면 스크롤","scroll"))
        self.assertTrue(rapid.once("새로고침을 한 번만 부탁해","refresh"))

    def test_phantom_speech_after_local_command_cannot_start_model(self):
        def noise(event):
            if event["phase"]=="verified":
                self.control.speaking()
                self.control.silence()
        self.update=noise
        self.browser.perform.return_value.update(verified=True,refreshed=True)
        result=self.execute("새로고침")
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["transport"],"local_command")
        self.model.assert_not_called()
        self.camera.read.assert_not_called()

    def test_local_first_scroll_checks_both_positions(self):
        result=self.execute("아래로")
        self.assertEqual(result["error"],"scroll_limit")
        self.assertEqual([c.args[0] for c in self.browser.perform.call_args_list],["inspect","scroll"])
        self.model.assert_not_called()

    def test_other_window_in_same_browser_process_cannot_receive_shortcut(self):
        self.current.side_effect=[BROWSER,Window(BROWSER.pid,12,BROWSER.bundle,BROWSER.name)]
        result=self.execute("아래로")
        self.assertEqual(result["error"],"foreground_changed")
        self.browser.perform.assert_not_called()
        self.model.assert_not_called()

    def test_steer_during_render_before_disk_commit(self):
        def rendering(text):
            self.control.speaking()
            self.control.submit("PDF 생성하지 마",voice=True)
            self.files.before_write()
            self.fail("stale PDF creation")
        self.files.make_pdf.side_effect=rendering
        result=self.execute()
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["summary"],DONE["summary"])
        self.assertEqual(result["verified"],["note"])
        self.assertEqual(self.states[-1]["latest_user_instruction"],"PDF 생성하지 마")
        self.files.reveal.assert_not_called()

    def test_blocked_answer_can_be_replaced_by_concurrent_correction(self):
        self.responses=[dict(action="blocked",summary="old"),DONE]
        def change(event):
            if event["phase"]=="retry":
                self.control.speaking()
                self.control.submit("그러면 제목만 알려줘",voice=True)
        self.update=change
        result=self.execute()
        self.assertTrue(result["ok"],result)
        self.assertEqual(result["summary"],DONE["summary"])
        self.assertEqual(self.states[-1]["latest_user_instruction"],"그러면 제목만 알려줘")


class PreloadTests(TestCase):
    def test_cloud_or_revoked_sessions_do_not_preload(self):
        with patch("skydive.automatic.Thread") as thread:
            for profile in automatic.AVAILABLE:
                session=automatic.DesktopSession(profile)
                if profile!="ollama-vl":
                    self.assertFalse(session.preload())
                session.close()
                self.assertFalse(session.preload())
            thread.assert_not_called()

    def test_only_an_empty_loopback_request_to_the_verified_model(self):
        with patch("skydive.ollama_media.check",return_value="verified"), \
                patch("skydive.ollama_media._post",return_value=dict(done=True,model="verified")) as send:
            session=automatic.DesktopSession("ollama-vl")
            self.assertTrue(session.preload())
            self.assertFalse(session.preload())
            session.loader.join(3)
            self.assertTrue(session.loaded)
            send.assert_called_once_with("/api/generate",dict(model="verified",stream=False,
                                          keep_alive="90s",options=dict(num_ctx=16384)),
                                          session.revoked,90,port=11434)
            session.close()

    def test_unverified_profile_cannot_start_loading(self):
        session=automatic.DesktopSession("ollama-vl")
        with patch("skydive.ollama_media.check",side_effect=ValueError("model_not_confirmed")), \
                patch("skydive.ollama_media._post") as send:
            self.assertTrue(session.preload())
            session.loader.join(3)
            self.assertFalse(session.loaded)
            send.assert_not_called()
            session.close()
