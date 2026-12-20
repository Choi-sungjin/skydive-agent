"""Private AppKit dialog controller. Results can only be inserted as editable drafts."""
import re
from time import monotonic

from . import lip_capture, lip_model
from .commands import valid_prose
from .lipreading import Lexicon, rank, label, MAX_LABELS
from .lip_stream import LiveTake
from .lip_training import DEFAULT_WORDS, Study


def valid_event(data):
    op = data.get("op")
    token = data.get("session")
    if not isinstance(token, str) or not re.fullmatch("[a-f0-9]{32}", token):
        return False
    if op == "lip_train":
        return set(data) == {"op", "session"} or (
            set(data) == {"op", "session", "text"} and valid_prose(data["text"], 400)
            and data["text"].isprintable() and 1 <= data["text"].count(",") <= 5)
    if op in ("lip_open", "lip_start", "lip_personal", "lip_finish", "lip_close"):
        return set(data) == {"op", "session"}
    if op in ("lip_pick", "lip_save", "lip_delete") and set(data) == {"op", "session", "text"}:
        text = data["text"]
        return valid_prose(text, 900 if op == "lip_pick" else 64) and text.isprintable()
    return False


class LipEditor:
    def __init__(self, owner, session):
        self.owner = owner
        self.session = session
        self.book = Lexicon()
        self.lesson = None
        self.take = self.sample = None
        self.words = {}
        self.candidates = []
        self.phase = "idle"
        self.heading = None
        self.deadline = self.waiting_until = 0.
        self.partial = ""
        self.streaming = self.lost = False
        self.outline = ()
        self.model = lip_model.available()

    def open(self):
        try:
            self.words = self.book.load()
        except (OSError, ValueError, RecursionError):
            self.message("error", "개인 단어장을 읽지 못했습니다. 파일 권한을 확인하세요.")
            return
        self.message("idle", "‘실시간 읽기’를 누른 뒤 정면에서 소리 없이 말하세요. 최대 30초 동안 읽습니다."
                     if self.model else "개인 단어 모드 · 자유 발화에는 한국어 입모양 모델이 필요합니다.")

    def message(self, phase, detail, outline=(), heading=None):
        if self.owner.lip is not self:
            return
        self.heading = heading
        self.phase = phase
        remaining = None
        if self.streaming and phase in ("align", "stream"):
            remaining = max(0, min(30, int(self.deadline - monotonic() + .99)))
        self.detail = detail
        training = stage = None
        if self.lesson:
            training, test = self.lesson.steps[self.lesson.index]
            stage = ("새 발음 확인" if test else "등록") + f"  {self.lesson.index + 1}/{len(self.lesson.steps)}"
        self.owner.post("lip_state", session=self.session, phase=phase, detail=detail, model=self.model, partial=self.partial,
                        heading=heading, remaining=remaining, saved=list(self.words), candidates=self.candidates, outline=list(outline),
                        canSave=self.sample is not None and not self.lesson, training=training, stage=stage)

    def close(self):
        if self.owner.lip is not self:
            return
        self.owner.lip = None
        self.lesson = None
        take, self.take = self.take, None
        if take:
            take.stop()
        self.sample = None
        self.partial = ""
        self.outline = ()
        self.candidates.clear()
        self.words = {}
        self.owner.post("lip_closed", session=self.session)

    def prepare_lesson(self, custom):
        if self.take or self.lesson:
            return
        try:
            phrases = [label(w) for w in custom.split(",")] if custom else DEFAULT_WORDS
            if len(set(phrases).union(self.words)) > MAX_LABELS:
                self.message(self.phase, lip_capture.ERRORS["vocabulary_full"])
                return
            lesson = Study(phrases, book=self.book)
            lesson.resume()
        except (ValueError, OSError, RecursionError):
            self.message(self.phase, "단어장을 확인하고 서로 다른 문구 2~6개를 쉼표로 구분하세요.")
            return
        self.lesson = lesson
        self.partial = ""
        self.sample = None
        self.candidates = []
        count = len(lesson.steps) - len(phrases)
        self.message("lesson", f"등록 {count}회 · 새 발음 확인 {len(phrases)}회. "
                     "연습 시작을 누르면 카메라가 켜집니다. 초록색 문구가 보일 때 한 번씩 말하세요.")

    def advance(self, guesses):
        lesson = self.lesson
        try:
            lesson.record(self.sample, guesses)
            self.words = self.book.load()
        except (ValueError, OSError, RecursionError):
            self.lesson = self.sample = None
            self.message("error", "개인 단어장을 저장하지 못했습니다. 권한과 남은 공간을 확인하세요.")
            return
        self.sample = None
        if lesson.index == len(lesson.steps):
            self.lesson = None
            metrics = lesson.report()
            self.candidates = [dict(text=w, source="내 단어") for w in lesson.last_candidates]
            self.message("done", f"새 발음 {metrics['checked']}회 중 첫 후보 일치 {metrics['first']}회 · "
                         f"두 후보 안에 포함 {metrics['suggested']}회. 마지막 결과를 골라 초안에 넣으세요.")
            return
        self.message("waiting", "카메라 꺼짐 · 다음 문구를 준비하세요.")
        from gi.repository import GLib

        def again():
            if (self.owner.lip is self and self.lesson is lesson and not self.owner.closing
                    and self.phase == "waiting" and self.take is None):
                self.handle(dict(op="lip_start", session=self.session))
            return False
        GLib.timeout_add(850, again)

    def handle(self, data):
        if self.owner.lip is not self or self.session != data["session"]:
            return
        op = data["op"]
        if op == "lip_close":
            self.close()
        elif op == "lip_train":
            self.prepare_lesson(data.get("text"))
        elif op == "lip_finish" and self.take and self.phase in ("align", "face", "moving", "stream"):
            self.take.finish()
        elif op in ("lip_start", "lip_personal") and self.take is None:
            if op == "lip_personal" and self.lesson:
                return
            if not self.owner.lip_allowed():
                self.close()
                return
            self.model = lip_model.available()
            self.streaming = self.model and not self.lesson and op == "lip_start"
            if not self.streaming:
                try:
                    self.words = self.book.load()
                except (OSError, ValueError, RecursionError):
                    self.message("error", "개인 단어장을 읽지 못했습니다. 파일 권한을 확인하세요.")
                    return
            self.partial = ""
            self.lost = False
            self.outline = ()
            self.sample = None
            self.candidates = []
            desk = self.owner.desk
            if desk.live_desk.active:
                desk.live_desk.controller.pause_for_draft()
            self.message("starting", "이 Mac에서 한국어 모델을 준비하고 있습니다." if self.streaming else
                         "카메라 준비 중 · 권한 창이 나타나면 카메라 접근을 확인하세요.")


            def callback(kind, value):
                self.owner.idle(self.receive, take, kind, value)

            self.take = take = LiveTake(callback) if self.streaming else lip_capture.Take(callback, personal_only=True)
            take.start()
        elif self.lesson:
            return
        elif op == "lip_pick" and any(c["text"] == data["text"] for c in self.candidates):
            self.owner.post("lip_draft", session=self.session, text=data["text"])
            self.close()
            self.owner.note = "입모양 초안 · 내용을 확인하고 Enter로 보내세요."
        elif op in ("lip_delete", "lip_save"):
            if op == "lip_save" and self.sample is None:
                return
            if op == "lip_delete" and (self.take or data["text"] not in self.words):
                return
            try:
                word = label(data["text"])
                self.words = self.book.update(word, self.sample if op == "lip_save" else None)
            except (OSError, ValueError, RecursionError) as exc:
                self.message(self.phase, lip_capture.ERRORS.get(str(exc), "개인 단어장 저장에 실패했습니다."))
                return
            if op == "lip_save":
                self.sample = None
                self.candidates = [dict(text=word, source="내 단어")] + [
                    c for c in self.candidates if c["text"] != word][:3]
                self.message(self.phase, f"이 Mac에 저장했습니다. 이 문구의 등록 예시 {len(self.words[word])}개")
            else:
                self.candidates = [c for c in self.candidates if not (c["text"] == word and c["source"] == "내 단어")]
                self.message(self.phase, "이 문구의 등록 예시를 모두 삭제했습니다.")

    def receive(self, take, kind, value):
        if self.owner.lip is not self or take is not self.take or self.owner.closing:
            return False
        if kind == "align":
            self.deadline = monotonic() + 30
            self.waiting_until = 0.
            self.message("align", "카메라 켜짐 · 입을 다문 채 정면을 보세요.")
        elif kind == "hint":
            self.outline = ()
            if value == "waiting":
                self.waiting_until = monotonic() + 1.6
            if self.streaming and value in ("face_changed", "multiple_faces"):
                self.message("align", "얼굴을 가운데에 맞춰 주세요. 이 구간은 읽지 않습니다.", heading="추적 대기")
            else:
                self.message("align", lip_capture.ERRORS[value], heading="발음 대기" if value == "waiting" else None)
        elif kind == "lost":
            self.lost = True
        elif kind == "partial":
            self.partial = value
            self.message(self.phase, self.detail, self.outline, self.heading)
        elif kind == "stream_end":
            self.outline = ()
            self.message("thinking", "카메라 꺼짐 · 마지막 문장을 확인하고 있습니다.")
        elif kind == "motion_sample":
            self.sample = value
        elif kind in ("face", "moving") and self.streaming:
            self.outline = value
            if kind == "moving":
                self.message("stream", "마치면 ‘읽기 마침’을 누르세요. 잠시 쉬었다 이어서 말해도 됩니다.",
                             value, "발음 읽는 중")
            elif monotonic() < self.waiting_until:
                self.message("stream", lip_capture.ERRORS["waiting"], value, "발음 대기")
            else:
                self.message("stream", "지금 소리 없이 말하세요. 문장 사이에는 잠시 입을 다물어 주세요.",
                             value, "입술 추적 중")
        elif kind in ("face", "moving"):
            self.message(kind, "이제 소리 없이 말하세요. 말을 마치면 입을 다물어 주세요." if kind == "face" else
                         "입술 움직임 감지 · 마치면 잠시 입을 다물거나 마침을 누르세요.", value)
        elif kind == "sample":
            self.sample, rgb = value
            if self.lesson:
                return False
            personal = rank(self.sample, self.words)
            self.candidates = [dict(text=text, source="내 단어") for text, score in personal[:2]]
            if rgb:
                self.message("thinking", "카메라 꺼짐 · 이 Mac에서 한국어 발음을 예측하는 중입니다.")
        elif kind == "result":
            self.take = None
            if self.lesson:
                self.advance(None)
                return False
            for text in value:
                if len(self.candidates) == 4:
                    break
                if not any(c["text"] == text for c in self.candidates):
                    self.candidates.append(dict(text=text, source="한국어"))
            self.partial = ""
            if self.lost:
                note = "얼굴 추적이 끊겨 그 전까지만 읽었습니다. 마지막 부분을 확인하세요."
            elif self.candidates:
                note = "입모양만으로는 틀릴 수 있습니다. 후보를 골라 초안에서 수정하세요."
            else:
                note = "정확히 읽기 어렵습니다. 정면을 보고 천천히 한 문장씩 말해 보세요."
            self.message("result", note)
        elif kind == "error":
            self.partial = ""
            self.take = None
            title = {"too_short": "발음 구간이 짧았습니다", "no_motion": "입술 움직임이 작았습니다",
                     "no_face": "얼굴을 찾지 못했습니다", "face_changed": "얼굴 추적이 끊겼습니다",
                     "face_lost": "입술 추적이 끊겼습니다", "model_timeout": "한국어 예측 시간 초과",
                     "multiple_faces": "가운데 얼굴을 찾지 못했습니다"}
            self.message("error", lip_capture.ERRORS.get(value, "입술을 확인할 수 없습니다. 다시 시도하세요."),
                         heading=title.get(value))
        return False
