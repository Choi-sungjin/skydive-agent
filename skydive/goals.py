"""Immutable, reviewable bounds for a multi-application job."""
from dataclasses import dataclass, field
import re
from . import frame_media
from .commands import valid_text, valid_prose
from .drivers import AGENTS, DIRECT

PLANNERS = tuple(key for key in AGENTS if key != "local")
LIMIT = 16
APP = "workspace"
ACTION = "mission"


@dataclass(frozen=True)
class Mission:
    goal: str
    planner: str
    sources: tuple
    outputs: tuple
    motion_test: bool
    required: tuple
    context: str = ""
    frames: bool = False
    app: str = field(default=APP, init=False)
    action: str = field(default=ACTION, init=False)
    index = 0

    @property
    def one_page(self):
        return "pdf" in self.outputs and bool(re.search(
            r"(?:한|(?<![0-9])1)\s*(?:장|쪽|페이지)|\b(?:one|1|single)[ -]page\b", self.goal, re.I))

    def wire(self):
        return dict(app=self.app, action=self.action, goal=self.goal, planner=self.planner,
                    sources=list(self.sources), outputs=list(self.outputs), motion_test=self.motion_test,
                    required=list(self.required), context=self.context, frames=self.frames)

    def describe(self, label=""):
        targets = {"note": "텍스트 편집기", "pdf": "미리보기 PDF", "finder": "Finder에서 선택"}
        rows = [f"{AGENTS[self.planner]}   ·   자율 작업   ·   최대 {LIMIT}회 결정", self.goal,
                "새 파일  ·  " + ", ".join(targets[k] for k in self.outputs)]
        if self.frames:
            rows.append(frame_media.notice(self.planner))
        if self.context:
            rows.append("참고할 맥락\n" + self.context)
        if self.one_page:
            rows.append("PDF 1쪽 제한 · 내보내기 전에 분량 확인")
        if self.motion_test:
            rows.append("전용 브라우저에서 시간에 따라 바뀌는 숫자 읽기 및 입력")
        rows.extend("열어 볼 주소  ·  " + url for url in self.sources)
        if self.required:
            rows.append("필수 문구  ·  " + ", ".join(self.required))
        media = "" if self.frames else ("작업 전용 창의 실제 MP4 영상을 Google Gemini에 전송합니다."
                 if self.planner in DIRECT else "작업 전용 창 영상은 기기에서 처리합니다.")
        rows.append(media + " 목표, 공개 페이지 내용, 관찰 결과와 생성 문서가 선택한 모델에 전달됩니다. "
                    "모델 사용량이 차감될 수 있습니다.")
        return "\n".join(rows)


def mission(data):
    from .browser import public_url
    if (type(data) is not dict or data.keys() - {"app", "action", "goal", "planner", "sources", "outputs",
                                                "motion_test", "required","context","frames"}
            or data.get("app", APP) != APP or data.get("action", ACTION) != ACTION
            or (data.get("context","") != "" and not valid_prose(data["context"],2000))
            or not valid_prose(data.get("goal")) or data.get("planner") not in PLANNERS):
        raise ValueError("invalid mission")
    frames = frame_media.validate(data["planner"],data.get("frames",data["planner"] in frame_media.LOCALS))
    urls = data.get("sources", [])
    outputs = data.get("outputs", ["note", "pdf", "finder"])
    words = data.get("required", [])
    motion = data.get("motion_test", False)
    if (type(urls) is not list or len(urls) > 3 or not all(public_url(u) and len(u) <= 500 for u in urls)
            or len(set(urls)) != len(urls) or type(outputs) is not list or not 1 <= len(outputs) <= 3
            or not all(k in ("note", "pdf", "finder") for k in outputs)
            or len(set(outputs)) != len(outputs) or not set(outputs) & {"pdf", "note"}
            or type(words) is not list or len(words) > 6 or not all(valid_text(w) and len(w) <= 80 for w in words)
            or type(motion) is not bool):
        raise ValueError("invalid scope")
    return Mission(data["goal"], data["planner"], tuple(urls), tuple(outputs), motion, tuple(words),data.get("context",""),frames)
