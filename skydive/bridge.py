"""A local command bar, named agent queue and human approval surface."""
import os
from pathlib import Path
from queue import Queue
import re
import subprocess
from threading import Event, Thread

import gi

from .agent import fields
from .commands import APPS, NAMES, parse, plan
from .drivers import AGENTS, _model_id, ask
from .engine import Engine, ROOT
from .goals import LIMIT, PLANNERS, mission
from .hangul import compose
from .composer import Composer, HangulEntry
from . import frame_media, shortcuts, voice
from .automatic import DesktopSession
from .identity import badge
from .inbox import Inbox
from .ipc import Server
from .live_scope import PROFILES as VIDEO_PROFILES, LIVE_PLANNERS, live_goal
from .safety import Gate
from .live_desk import LiveDesk

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402


CSS = b"""
dialog, dialog.background, .review-surface, .review-content, .review-rows, .review-surface viewport,
.review-surface scrolledwindow, .review-surface actionbar, .review-surface buttonbox {
  background-color: #11181e; background-image:none; color:#ecf5f5; border:none;
}
.review-surface checkbutton, .review-surface spinbutton, .review-surface spinbutton entry { color:#ecf5f5; }
.review-surface spinbutton entry { background-color: #1b2a33; }
.review-surface button { padding:4px 10px; }
.profile-picker button { padding:4px 8px; }
.review-surface .selection-list, .review-surface .selection-list viewport {background-color:#182631;}
.review-surface .heading { font-size:17px; }
window, headerbar { background: #11181e; color: #eaf3f5; box-shadow: none; }
headerbar { border-bottom: 1px solid #31414c; }
label { color: #ecf5f5; text-shadow:none; }
.heading { font-size:20px; font-weight:bold; }
.muted { color:#adc0cb; }
.live { color:#92e5c4; font-weight:bold; }
.disclosure { color:#ffda93; font-weight:bold; }
button, entry, menu, menuitem, combobox cellview {
  background:#202e38; color:#edf6fa; border-color:#3d5260; text-shadow:none; box-shadow:none;
}
entry, button { border-radius:7px; padding:6px 12px; }
entry { background:#0c1319; font-size:15px; }
button label, button arrow, menu label { color:inherit; }
button:hover, menuitem:hover { background:#304858; }
button.main { background:#92e5c4; color:#0c2d2b; font-weight:bold; border-color:#92e5c4; }
button.main:hover { background:#b1f8dd; }
button.stop { background:#41252c; border-color:#874f58; color:#ffc2bf; }
button:disabled, button.main:disabled { background:#19242c; color:#8296a2; border-color:#334652; }
button:focus,entry:focus { border-color:#92e5c4; outline-color:#92e5c4; }
textview,textview text { background:#18232c; color:#f4fafc; }
scrolledwindow { border:1px solid #334652; border-radius:7px; }
checkbutton check { border:1px solid #72909e; border-radius:4px; background:#18232c; }
checkbutton check:checked { background:#92e5c4; color:#0c2d2b; }
headerbar button { padding:4px 10px; }
button.subtle { background:transparent; color:#bcd1df; border:1px solid #314555; padding:4px 10px; }
button.subtle:hover { background:#22394a; color:#fff; }
button.recording { background:#7d3146; color:white; }
label.field { font-size:16px; font-weight:700; color:#f1f7fd; }
label.small { font-size:12px; color:#9cb5c5; }
label.operator { font-size:13px; font-weight:bold; color:#90dace; }
.frame { background:#15232e; border:1px solid #405664; border-radius:10px; padding:5px; }
.frame.focused { border:1px solid #8ce2c2; }
.frame textview, .frame textview text { background:#15232e; color:#f4faff; caret-color:#89efc7; }
textview.composer { font-size:16px; }
textview.context { font-size:14px; }
textview text selection { background:#256483; color:#fff; }
expander title label { color:#adc0cb; }
progressbar trough { background:#283943; min-height:6px; border:0; }
progressbar progress { background:#92e5c4; min-height:6px; border:0; }
"""


def label(text, style=""):
    view = Gtk.Label(label=text, xalign=0)
    view.set_line_wrap(True)
    if style:
        view.get_style_context().add_class(style)
    return view


def button(title, handler, style=""):
    view = Gtk.Button(label=title)
    if style:
        view.get_style_context().add_class(style)
    view.connect("clicked", handler)
    return view


def row(*items):
    line = Gtk.Box(spacing=8)
    for view, expand in items:
        line.pack_start(view, expand, expand, 0)
    return line


def editor_box(editor, height):
    scroll = Gtk.ScrolledWindow()
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    scroll.set_min_content_height(height)
    scroll.get_style_context().add_class("frame")
    scroll.add(editor)
    return scroll


def pane(height):
    view = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR)
    view.set_left_margin(12)
    view.set_right_margin(12)
    view.set_top_margin(10)
    view.set_bottom_margin(10)
    scroll = Gtk.ScrolledWindow()
    scroll.set_min_content_height(height)
    scroll.add(view)
    return scroll, view.get_buffer()


PHASES = {"interrupted":"새 지시 반영 중", "preparing": "기기 권한과 영상 모델 확인", "thinking": "다음 단계 계획", "acting": "실행 중", "watching": "창 영상 확인",
          "verified": "검증 완료", "retry": "다시 시도"}
TASKS = {"mujoco":"MuJoCo 전환", "gazebo":"Gazebo Sim 전환", "foxglove":"Foxglove에서 궤적 열기",
         "log_play":"궤적 재생", "log_pause":"궤적 일시정지", "log_loop":"궤적 반복", "log_topics":"토픽 보기",
         "target_left":"왼쪽 표적 배치", "target_right":"오른쪽 표적 배치", "marker_ball":"구형 기준점", "marker_box":"상자 기준점",
         "gravity_up":"중력 높이기", "gravity_down":"중력 낮추기", "height_up":"높이 올리기", "height_down":"높이 낮추기",
         "trail_red":"빨간 궤적", "trail_green":"초록 궤적", "trail_blue":"파란 궤적", "trail_off":"궤적 숨기기",
         "slower":"감속", "faster":"가속", "play":"재생", "pause":"일시정지", "side":"측면 보기", "top":"위에서 보기",
         "navigate":"공개 사이트 열기", "launch":"앱 실행", "refresh":"새로고침", "move_text":"문구 이동", "switch": "창 전환", "click": "클릭", "scroll": "스크롤", "mission": "문서 작업", "live": "라이브 제어", "read": "공개 페이지 읽기", "workbench": "영상 실습 열기",
         "enter": "숫자 입력", "reset": "입력 지우기", "verify": "입력 검증", "observe": "창 영상 분석",
         "note": "텍스트 작성", "pdf": "PDF 생성", "reveal": "Finder에서 선택", "finish": "마무리",
         "invalid": "응답 확인", "blocked": "진행 불가"}
for app_id,title in (("mujoco","MuJoCo"),("gazebo","Gazebo"),("foxglove","Foxglove"),("browser","Chrome")):
    for command,description in {"play":"재생","pause":"일시정지","reset":"초기화","step":"단계 진행",
            "slower":"감속","faster":"가속","side":"측면","top":"위에서 보기","back":"뒤로",
            "up":"위로","down":"아래로","refresh":"새로고침","open":"페이지 열기","loop":"반복",
            "forward":"앞으로","backward":"뒤로 감기","topics":"토픽","joints_on":"관절 표시",
            "joints_off":"관절 숨기기","contacts_on":"접촉점 표시","contacts_off":"접촉점 숨기기",
            "squat":"웅크리기","stand":"서기","one_leg":"한 발 서기","prone":"엎드리기",
            "supine":"눕기"}.items():
        TASKS[f"{app_id}.{command}"]=title+" "+description
OUTPUTS = {"move_text":"문구 이동", "refresh":"새로고침", "note": "텍스트", "pdf": "PDF", "finder": "Finder에서 선택", "motion": "영상 실습"}
VIDEO_NOTICE = ("목표와 작업 결과, 실제 창 화면이 담긴 MP4 영상이 Google Gemini에 전송됩니다. "
                "개인정보와 비밀 정보를 가리고 시작하세요. 모델 사용량이 차감될 수 있습니다.")
TRANSPORT_NAMES = {
    "local_command": "Mac에서 바로 실행 · 화면 전송 없음",
    "video/mp4": "MP4 영상",
    frame_media.TRANSPORT: "시간순 영상 프레임",
    "controls": "버튼·입력란 정보",
    "local_analysis": "기기 내 영상 분석",
}


def _transport(command):
    if command.planner in VIDEO_PROFILES:
        return "video/mp4"
    if command.frames:
        return frame_media.TRANSPORT
    return "controls" if command.action == "live" else "local_analysis"


def _driver(planner, model):
    # Some failed preflights return only a profile name, not a model receipt.
    reported = _model_id(model)
    if reported == planner and planner not in VIDEO_PROFILES:
        reported = ""
    return f"{AGENTS.get(planner, planner)}  ·  {reported or '모델 ID 미제공'}"


def operation(app, action):
    return "  /  ".join(s for s in (APPS.get(app, "작업 공간" if app == "workspace" else app),
                                    NAMES.get(action, TASKS.get(action, action))) if s)


def summary(result):
    if result.get("action") in ("mission", "live") or result.get("app") == "workspace":
        planner = result.get("planner", "")
        steps = result.get("steps", [])
        mode = result.get("transport")
        media = TRANSPORT_NAMES.get(mode, "화면 전달 방식 미확인")
        if mode in ("video/mp4", frame_media.TRANSPORT, "local_analysis"):
            media += f"  ·  영상 {result.get('video_clips', 0)}개"
        driver = "로컬 명령" if mode=="local_command" else _driver(planner, result.get("model"))
        lines = [driver, f"{len(steps)}단계  ·  {media}"]
        live_report=result.get("native")
        if isinstance(live_report,dict):
            lines.append(f'실제 창 {len(live_report.get("apps",[]))}개')
        else:
            live_report=result
        if live_report.get("updates"):
            lines.append(f'같은 추론에 추가 영상 수신 확인 {live_report["updates"]}회')
        fresh=live_report.get("visual_refresh") or {}
        if fresh.get("sent"):
            lines.append(f'새 영상 요청 {fresh["sent"]}회 · 새 응답 사용 {fresh.get("selected",0)}회')
        if result.get("refreshed"):
            lines.append("새로고침 검증 완료")
        if (position := result.get("placement")) and position.get("confirmed"):
            x = {"right":"오른쪽", "left":"왼쪽", "center":"가운데"}.get(position.get("horizontal"), "")
            y = {"top":"위", "middle":"중간", "bottom":"아래"}.get(position.get("vertical"), "")
            lines.append(f"문구 위치  ·  {x} {y}")
        if result.get("pdf_pages") and "pdf" in result.get("verified", ()):
            lines.append(f"PDF {result['pdf_pages']}쪽 · 본문 검사 완료")
        if not result.get("ok"):
            reason = result.get("error", "unknown")
            lines.append("완료하지 못했습니다  ·  " + {
                "accessibility_required": "Mac의 손쉬운 사용 권한을 확인하세요.",
                "screen_recording_permission_required": "Mac의 화면 기록 권한을 확인하세요.",
                "video_transport_unavailable": "현재 모델 연결에서 MP4 전송을 지원하지 않습니다.",
                "artifact_changed": "생성한 파일이 바뀌어 중단했습니다. 자동 실행 중에는 문서를 직접 편집하지 마세요.",
                "ollama_model_missing": "선택한 로컬 모델을 Ollama에 설치하세요.",
                "ollama_vision_model_required": "선택한 로컬 모델의 영상 입력 지원을 확인하세요.",
                "ollama_unavailable": "이 Mac에서 Ollama를 시작해 주세요.",
                "frame_dependencies_required": "영상 프레임 처리에 필요한 NumPy와 Pillow를 설치하세요.",
                "unsupported_media_format": "모델 연결이 영상 프레임 입력을 처리하지 못했습니다.",
                "subscription_login_required": "선택한 모델의 구독 계정 로그인을 확인하세요.",
                "ffmpeg_required": "FFmpeg를 설치한 뒤 다시 실행하세요.",
                "selected_window_changed": "선택한 창이 전환되었거나 닫혔습니다. 다시 선택해 주세요.",
                "protected_window": "보호된 창에서 영상 및 제어를 중지했습니다.",
                "live_timeout": "제한 시간이 지나 작업을 중지했습니다.",
                "video_setup_required": "README의 영상 모델 설치 절차를 확인하세요.",
                "foreground_changed": "작업 중 전면 창이 바뀌어 멈췄습니다. 원하는 앱을 앞으로 가져온 뒤 다시 지시하세요.",
                "app_not_installed": "요청한 앱이 표준 설치 위치에 없습니다.",
                "app_not_allowed": "앱 이름을 직접 말씀해 주세요. 보호된 앱은 사용할 수 없습니다.",
                "untrusted_application": "설치한 앱의 서명을 확인하지 못했습니다.",
                "url_not_approved": "로그인이나 쿼리가 없는 공개 HTTPS 웹페이지만 열 수 있습니다.",
                "gazebo_not_installed": "Gazebo Sim 8 설치 상태를 확인하세요.",
                "mujoco_model_unavailable": "공식 Humanoid 모델 설치를 확인하세요.",
                "gazebo_stale_stats": "Gazebo Sim이 최신 상태를 보내지 않았습니다.",
                "gazebo_action_unconfirmed": "Gazebo Sim의 시간 또는 단계 변화가 확인되지 않았습니다.",
                "mujoco_action_unconfirmed": "MuJoCo 동작을 확인하지 못했습니다.",
                "invalid_auto_grant": "선택한 모델에서 자동 모드를 다시 켜세요.",
                "gazebo_not_available": "실제 Gazebo Sim 설치를 확인하세요.",
                "simulator_not_owned": "세션이 연 시뮬레이터 창만 제어할 수 있습니다.",
                "recording_not_ready": "MuJoCo 또는 Gazebo Sim의 실제 측정 기록이 필요합니다.",
                "missing_requested_app": "요청한 앱 중 일부의 실행 결과가 없습니다.",
                "invalid_native_plan": "모델의 앱 제어 응답이 올바르지 않습니다.",
                "conflicting_speed": "가속과 감속을 동시에 요청해 둘 다 실행하지 않았습니다.",
                "observation_only": "관찰만 하는 동안에는 현재 창의 내용이나 기록을 바꿀 수 없습니다.",
                "cue_unresolved": "신호에 연결할 동작을 결정하지 못했습니다. 앱 이름과 동작을 함께 알려 주세요.",
                "stream_stopped": "실시간 영상 수신이 중단되었습니다. 창과 화면 공유 상태를 확인하세요.",
                "ambiguous_window": "하나의 창을 확인할 수 없어 조작을 멈췄습니다.",
                "premature_cue": "예약한 동작은 신호가 들린 후에만 실행할 수 있습니다.",
                "native_unverified": "앱에서 동작 결과를 확인할 수 없습니다.",
                "provider_timeout": "모델이 제한 시간 안에 답하지 않아 작업을 중단했습니다.",
                "simulator_closed": "시뮬레이션 창이 닫혔습니다. MuJoCo 설치와 화면 설정을 확인하세요.",
                "simulator_timeout": "시뮬레이션에서 최신 영상을 받지 못했습니다.",
                "foxglove_studio_required": "서명이 확인된 별도 Foxglove Studio가 필요합니다.",
                "foxglove_clock_stalled": "Foxglove 창은 열렸지만 재생 시간 증가가 확인되지 않았습니다.",
                "invalid_sim_plan": "모델이 보낸 시뮬레이션 명령을 확인할 수 없습니다.",
                "conflicting_operations": "요청한 동작의 순서나 방향이 충돌합니다.",
                "unverified_sim_result": "아직 실행이 확인되지 않은 동작이 있습니다.",
                "invalid_delivery": "모델이 제안한 문서 작업의 순서를 확인할 수 없습니다.",
                "scroll_limit": "페이지 끝에 도달했거나 화면이 이동하지 않았습니다.",
                "source_changed": "원래 페이지가 바뀌어 남은 문서 작업을 중단했습니다.",
                "planner_blocked": "모델이 진행하지 못했습니다. 원하는 창을 앞으로 가져오고 지시를 다시 보내세요.",
                "missing_window": "볼 수 있는 창이 없습니다. 작업할 창을 앞으로 가져오거나 앱 이름을 포함해 다시 요청하세요.",
                "video_timeout": "창 영상이 제때 도착하지 않았습니다. 해당 창이 보이는지와 메모리 사용량을 확인하세요.",
                "stale_video": "영상 지연으로 동작을 멈췄습니다. 창이 다시 보이면 새 지시를 보내세요.",
                "window_unavailable": "창이 닫히거나 최소화되었습니다. 다시 연 뒤 대상을 선택하세요.",
                "browser_not_visible": "브라우저가 보이지 않습니다. 창이나 주소를 다시 확인하세요.",
                "model_not_confirmed": "선택한 모델과 추론 수준을 확인할 수 없습니다.",
                "model_unavailable": "계정에서 선택한 모델을 제공하지 않습니다.",
                "profile_missing": "선택한 Atlas 프로필에 먼저 로그인하세요.",
            }.get(reason, reason))
        if result.get("summary"):
            lines.append(result["summary"])
        lines.extend(result.get("artifacts", {}).values())
        for i, step in enumerate(steps, 1):
            mark = "✓" if step.get("ok") else "×"
            origin={"voice_binding":"모델 예약 · ", "direct_speech":"직접 음성 · ", "native_video":"영상 판단 · "}.get(step.get("origin"),"")
            lines.append(f"{i:02}  {mark}  " + origin + operation(step.get("app"), step.get("action"))
                         + ("  ·  " + step["error"] if step.get("error") else ""))
        return "\n".join(lines)
    if not result.get("ok"):
        return "실행 확인 실패 · " + result.get("error", "unknown")
    lines = [operation(result["app"], result["action"])]
    if result.get("readout"):
        lines.append("영상에서 읽은 값   " + "  →  ".join(row["value"] for row in result["readout"]))
    if result.get("description"):
        lines.append("로컬 영상 모델의 추정 · " + result["description"])
    if result.get("refreshed"):
        lines.append("새로고침 확인 완료")
    if (place := result.get("placement")) and place.get("confirmed"):
        horizontal = {"left":"왼쪽","right":"오른쪽","center":"가운데"}.get(place["horizontal"], "")
        vertical = {"top":"위","middle":"중간","bottom":"아래"}.get(place["vertical"],"")
        lines.append(f"배치 확인  ·  {horizontal} {vertical}")
    if result.get("file"):
        lines.append(f"{result['file']}   ·   {result['characters']}자")
    if "display" in result:
        lines.append("계산기 표시값   " + result["display"])
    if result.get("title"):
        lines.append(result["title"])
    if result["action"] == "status":
        lines.append("실행 중" if result["running"] else "실행되지 않음")
    for item in result.get("elements", []):
        verbs = " · ".join(NAMES.get(a, a) for a in item["actions"])
        lines.append(f"{item['index']:02}   {item['label']}    {verbs}")
    return "\n".join(lines)


class ScopeDialog(Gtk.Dialog):
    """Collect a proposed scope. Only the main window can approve it."""

    def __init__(self, parent, planner, goal, title, options, context=""):
        super().__init__(title=title, transient_for=parent, modal=True,
                         destroy_with_parent=True)
        screen = Gdk.Display.get_default().get_primary_monitor()
        height = screen.get_workarea().height if screen else 800
        self.set_default_size(650, min(702, max(390, height - 92)))
        self.set_position(Gtk.WindowPosition.CENTER)
        self.get_style_context().add_class("review-surface")
        self.get_child().get_style_context().add_class("review-surface")
        body = self.get_content_area()
        body.get_style_context().add_class("review-content")
        self.set_keep_above(True)
        self.add_button("취소", Gtk.ResponseType.CANCEL)
        submit = self.add_button("검토 목록에 추가", Gtk.ResponseType.OK)
        submit.get_style_context().add_class("main")
        self.connect("key-press-event", self.cancel_on_escape)
        self.grid = Gtk.Grid(column_spacing=14, row_spacing=7)
        self.grid.get_style_context().add_class("review-rows")
        self.grid.set_border_width(14)
        pane = Gtk.ScrolledWindow()
        pane.set_policy(Gtk.PolicyType.NEVER,Gtk.PolicyType.AUTOMATIC)
        pane.add(self.grid)
        body.pack_start(pane,True,True,0)
        footer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL,spacing=6)
        footer.set_border_width(12)
        body.pack_start(footer,False,False,0)
        self.grid.attach(label(title + "  ·  목표와 허용 범위", "heading"), 0, 0, 2, 1)
        from .profile_picker import ProfilePicker
        self.planner = ProfilePicker(options, planner)
        self.planner.set_hexpand(True)
        self.grid.attach(self.planner, 0, 1, 2, 1)
        self.goal = Composer(text=goal, placeholder_text="예시 페이지의 핵심 내용을 한국어로 정리해 줘")
        self.field("목표", editor_box(self.goal, 54), 2)
        self.frames = Gtk.CheckButton(label="영상 프레임 직접 전달")
        self.mode = label("", "live")
        self.field("화면 전달", row((self.frames, False), (self.mode, True)), 9)
        self.context = context
        if context:
            hint = label(f"입력한 컨텍스트 {len(context):,}자 포함 · 승인 화면에서 전체 내용을 확인하세요.", "live")
            hint.set_max_width_chars(56)
            self.grid.attach(hint, 0, 10, 2, 1)
        self.notice = label("", "disclosure")
        self.notice.set_max_width_chars(54)
        footer.pack_start(self.notice,False,False,0)
        self.info = label("목록에 추가한 뒤 메인 창에서 범위를 승인하면 시작합니다.", "live")
        self.info.set_max_width_chars(54)
        footer.pack_start(self.info,False,False,0)
        self.planner.connect("changed", self.select_transport)
        self.frames.connect("toggled", self.disclosure)
        self.select_transport()

    def select_transport(self, *_):
        planner = self.planner.get_active_id()
        available = planner in frame_media.PROFILES
        self.frames.set_sensitive(available and planner not in frame_media.LOCALS)
        self.frames.set_active(available)
        self.disclosure()

    def disclosure(self, *_):
        planner = self.planner.get_active_id()
        if not self.frames.get_sensitive() and self.frames.get_active() != (planner in frame_media.LOCALS):
            self.frames.set_active(planner in frame_media.LOCALS)
            return
        if planner in VIDEO_PROFILES:
            mode, notice = "video/mp4", VIDEO_NOTICE
        elif self.frames.get_active():
            mode, notice = frame_media.TRANSPORT, frame_media.notice(planner)
        elif self.fallback == "controls":
            mode = self.fallback
            notice = ("모델에 목표·컨텍스트, 선택한 창과 버튼 이름, 입력란 위치 및 상태를 전달합니다. "
                      "창 영상은 전송하지 않습니다. 모델 사용량이 차감될 수 있습니다.")
        else:
            mode = self.fallback
            notice = ("창 영상은 이 기기에서 처리합니다. 목표·컨텍스트, 공개 페이지 내용, 영상 분석 결과, "
                      "생성 문서가 선택한 모델에 전달됩니다. 모델 사용량이 차감될 수 있습니다.")
        self.mode.set_text(TRANSPORT_NAMES[mode])
        prefix = f"승인 후 최대 {LIMIT}회 동작을 결정합니다. " if self.fallback == "local_analysis" else ""
        self.notice.set_text(prefix + notice)

    def field(self, title, widget, line):
        self.grid.attach(label(title, "muted"), 0, line, 1, 1)
        widget.set_hexpand(True)
        self.grid.attach(widget, 1, line, 1, 1)

    def cancel_on_escape(self, _, event):
        if event.keyval == Gdk.KEY_Escape:
            self.response(Gtk.ResponseType.CANCEL)
            return True
        return False


class MissionDialog(ScopeDialog):
    fallback = "local_analysis"

    def __init__(self, parent, planner, goal, context=""):
        super().__init__(parent, planner, goal, "문서 작업", PLANNERS, context)
        self.sources = []
        for index in range(3):
            url = Gtk.Entry(placeholder_text="https://example.com" if not index else "추가 주소 · 선택")
            url.get_accessible().set_name(f"공개 HTTPS 주소 {index + 1}")
            self.sources.append(url)
            self.field("공개 주소" if not index else "", url, 3 + index)
        self.required = HangulEntry(placeholder_text="쉼표로 구분해 최대 6개 · 선택")
        self.field("필수 문구", self.required, 6)
        self.outputs = {key: Gtk.CheckButton(label=OUTPUTS[key]) for key in ("note", "pdf", "finder")}
        for box in self.outputs.values():
            box.set_active(True)
        self.field("결과물", row(*[(box, False) for box in self.outputs.values()]), 7)
        self.motion = Gtk.CheckButton(label="전용 브라우저에서 A·B 숫자를 영상으로 읽고 입력")
        self.field("영상 실습", self.motion, 8)

    def proposal(self):
        if self.required._marked:
            raise ValueError("preedit")
        sources = [field.get_text().strip() for field in self.sources]
        words = [word.strip() for word in self.required.committed().split(",")]
        outputs = [key for key, box in self.outputs.items() if box.get_active()]
        return mission(dict(goal=self.goal.committed().strip(), context=self.context, planner=self.planner.get_active_id(),
                            sources=list(filter(None, sources)), outputs=outputs, frames=self.frames.get_active(),
                            required=list(filter(None, words)), motion_test=self.motion.get_active()))


class LiveDialog(ScopeDialog):
    """The window picker is available only in this local, explicit review flow."""

    fallback = "controls"
    _url_pattern = re.compile(r"""(?i)(?<![a-z0-9_])https://[^\s<>"'‘’“”`，,]+""")
    _errors = {
        "accessibility_required": "시스템 설정에서 손쉬운 사용 권한을 확인하세요.",
        "screen_recording_permission_required": "시스템 설정에서 화면 기록 권한을 확인하세요.",
        "app_not_allowed": "이 앱은 제어할 수 없습니다.",
        "protected_window": "민감한 정보가 있는 보호된 창입니다.",
        "ambiguous_window": "창을 구분할 수 없습니다. 창 위치를 바꾸고 새로고침하세요.",
        "window_unavailable": "창이 닫혔거나 보이지 않습니다. 목록을 새로고침하세요.",
        "focus_failed": "창이 앞으로 오지 않았습니다. 직접 창을 연 뒤 다시 확인하세요.",
        "window_adapter_unavailable": "창 제어 도구가 없습니다. 설치와 빌드 상태를 확인하세요.",
    }

    def __init__(self, parent, planner, goal, context=""):
        super().__init__(parent, planner, goal, "라이브 제어", LIVE_PLANNERS, context)
        self.goal.set_placeholder_text("선택한 창에서 할 일을 작성하세요.")
        self.browser = Gtk.CheckButton(label="전용 브라우저 사용")
        self.browser.set_active(True)
        self.browser.set_tooltip_text("허용 사이트나 연습 페이지를 선택했을 때만 전용 브라우저를 사용합니다.")
        self.documents = Gtk.CheckButton(label="새 텍스트·PDF 작성 및 Finder에서 표시")
        self.read_only = Gtk.CheckButton(label="읽기 전용")
        self.read_only.set_tooltip_text("창 전환, 허용 주소 열기, 관찰, 스크롤만 가능합니다.")
        self.read_only.connect("toggled",self.read_mode)
        self.field("허용 범위", row((self.browser, False), (self.documents, False), (self.read_only,False)), 3)
        self.sites = Gtk.Entry(placeholder_text="https://example.com  ·  최대 8개, 쉼표로 구분")
        self.sites.set_tooltip_text("목표에서 찾은 공개 HTTPS 주소를 검토하고 필요 없는 주소는 지우세요.")
        self.practice = Gtk.CheckButton(label="연습 페이지")
        self.practice.set_tooltip_text("주소를 지정하지 않고 이 기기의 브라우저 연습 화면만 엽니다.")
        self.field("허용 사이트", row((self.sites, True), (self.practice, False)), 4)
        self.window_checks = []
        self._focus_buttons = {}
        self._preferred = None
        self._busy = self._loaded = self._manual_sites = self._filling = False
        self.load_windows = button("창 목록 불러오기", self.list_windows)
        self.launch_app = button("앱 열기…", self.launch_picker)
        self.count = label("", "muted")
        self.field("기존 창", row((self.load_windows, False), (self.launch_app, False), (self.count, True)), 5)
        self.window_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.window_list.set_border_width(8)
        self.window_list.add(label("민감한 앱은 제외됩니다. 필요한 창만 선택하세요.", "muted"))
        scroll = Gtk.ScrolledWindow()
        scroll.get_style_context().add_class("selection-list")
        scroll.set_min_content_height(100)
        scroll.add(self.window_list)
        self.target_hint = label("", "live")
        self.target_hint.set_max_width_chars(54)
        picker = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        picker.pack_start(scroll, True, True, 0)
        picker.pack_start(self.target_hint, False, False, 0)
        self.field("", picker, 6)
        self.limit = Gtk.SpinButton.new_with_range(3, 32, 1)
        self.limit.set_numeric(True)
        self.limit.set_value(18)
        self.field("단계 제한", row((self.limit, False), (label("3~32단계  ·  한도에 도달하면 멈춥니다.", "muted"), True)), 7)
        self.handsfree = Gtk.CheckButton(label="작업 중 계속 듣기 · 인식된 문장을 선택한 모델에 즉시 전달")
        self.handsfree.set_tooltip_text("로컬 Whisper 사용 · 중지 또는 작업 종료 시 마이크를 끕니다.")
        self.field("마이크", self.handsfree, 8)
        self.closed = False
        self.connect("destroy", self.closed_dialog)
        self.connect("map", self._mapped)
        self.goal.connect("changed", self._goal_changed)
        self.sites.connect("changed", self._sites_changed)
        for control in (self.browser, self.documents, self.practice):
            control.connect("toggled", self.selection_changed)
        self._goal_changed()

    def launch_picker(self, *_):
        from .launch import choose_app
        choose_app(self)

    def _mapped(self, *_):
        if not self._loaded:
            self.list_windows()

    @classmethod
    def _suggest_sites(cls, text):
        """Propose only explicit safe links. No DNS requests or page loading."""
        from urllib.parse import unquote, urlsplit
        from .live_browser import _PRIVATE, _safe_url

        urls = []
        for match in cls._url_pattern.finditer(text):
            url = match[0].rstrip(".,;:!?)]}。")
            url = re.sub(r"(?:에서|으로|을|를|은|는|와|과|에|로)$", "", url)
            if len(url) > 512 or not _safe_url(url) or url in urls:
                continue
            parts = urlsplit(url)
            data = unquote(unquote(parts.path + "?" + parts.query + "#" + parts.fragment))
            if _PRIVATE.search(data) or re.search(r"(?i)[?&#](?:auth|key|session|signature|sig|code)=", data):
                continue
            urls.append(url)
            if len(urls) == 8:
                break
        return urls

    def _goal_changed(self, *_):
        from .commands import ALIASES
        text = self.goal.get_text()
        if not self._manual_sites:
            suggested = ", ".join(self._suggest_sites(text))
            if suggested != self.sites.get_text():
                self._filling = True
                try:
                    self.sites.set_text(suggested)
                finally:
                    self._filling = False

        # Move matching rows up without changing the user's grants.
        goal = self._url_pattern.sub(" ", text).casefold()
        aliases = {app for name, app in ALIASES.items() if name.casefold() in goal}
        opened, matching, others = [], [], []
        for box, item in self.window_checks:
            name = item["name"].casefold()
            if (item["pid"], item["bundle"]) == self._preferred:
                opened.append(box)
                suffix = "   ·   방금 연 앱"
            elif name in goal or ALIASES.get(name) in aliases:
                matching.append(box)
                suffix = "   ·   목표와 일치"
            else:
                others.append(box)
                suffix = ""
            box.set_label(f"{item['name'][:28]}   ·   창 {item['window']}{suffix}")
        for i, box in enumerate(opened + matching + others):
            self.window_list.reorder_child(box.get_parent(), i)
        self.selection_changed()

    def _sites_changed(self, *_):
        if not self._filling:
            self._manual_sites = True
        self.selection_changed()

    def _sites(self):
        if not self.browser.get_active():
            return []
        return [s.strip() for s in self.sites.get_text().split(",") if s.strip()]

    def read_mode(self, *_):
        if self.read_only.get_active():
            self.documents.set_active(False)
        self.documents.set_sensitive(not self.read_only.get_active())

    def closed_dialog(self, *_):
        self.closed = True

    def _set_busy(self, busy):
        self._busy = busy
        self.load_windows.set_sensitive(not busy)
        self.launch_app.set_sensitive(not busy)
        self.window_list.set_sensitive(not busy)
        self.selection_changed()

    def list_windows(self, *_, select=None):
        if self.closed or self._busy:
            return
        self._loaded = True
        self._set_busy(True)
        self.count.set_text("허용 가능한 창 확인 중…")

        def load():
            from .live_scope import local_windows
            try:
                choices = local_windows(strict=True)
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                GLib.idle_add(self.show_windows, [], None, str(exc))
            else:
                GLib.idle_add(self.show_windows, choices, select)

        Thread(target=load, daemon=True).start()

    @staticmethod
    def _key(item):
        return item["pid"], item["bundle"], item["window"]

    def show_windows(self, choices, select=None, error=None, *, preferred=None):
        if self.closed:
            return GLib.SOURCE_REMOVE
        self._loaded = True
        self._preferred = preferred
        previous = {self._key(item) for box, item in self.window_checks if box.get_active()}
        keys = previous.intersection(self._key(item) for item in choices)
        if isinstance(select, dict):
            select = self._key(select)
        if select and len(keys) < 6 and select in [self._key(item) for item in choices]:
            keys.add(select)
        for child in self.window_list.get_children():
            child.destroy()
        self.window_checks.clear()
        self._focus_buttons.clear()
        for item in choices:
            box = Gtk.CheckButton()
            box.set_tooltip_text(item["name"])
            box.set_active(self._key(item) in keys)
            box.connect("toggled", self.selection_changed)
            self.window_checks.append((box, item))
            show = Gtk.Button(label="창 확인 및 선택")
            show.set_tooltip_text("창을 앞으로 가져온 뒤 성공하면 이 창을 체크합니다. 이때 영상은 전송하지 않습니다.")
            show.connect("clicked", self.locate_window, item)
            self._focus_buttons[box] = show
            self.window_list.add(row((box, True), (show, False)))
        if not choices:
            detail = self._errors.get(error, "창 목록을 불러오지 못했습니다. 권한과 설치 상태를 확인하세요.") if error else (
                "선택할 창이 없습니다. ‘앱 열기…’로 작업할 앱을 여세요. 민감한 앱은 제외됩니다.")
            self.window_list.add(label(detail, "disclosure" if error else "muted"))
        self._goal_changed()
        self.window_list.show_all()
        self.load_windows.set_label("목록 새로고침")
        self._set_busy(False)
        if select and select not in keys:
            self.info.set_text("창 목록에서 원하는 창이 맞는지 확인하고 직접 선택하세요. 최대 6개까지 가능합니다.")
        elif previous - keys:
            self.info.set_text("기존 선택 중 닫히거나 바뀐 창은 제외했습니다.")
        return GLib.SOURCE_REMOVE

    def locate_window(self, control, item):
        from .live_scope import native_action, window_info
        if self._busy or self.closed:
            return
        self._set_busy(True)
        def complete(reply):
            if not self.closed:
                self._set_busy(False)
                if reply.get("ok"):
                    for box, current in self.window_checks:
                        if self._key(current) == self._key(item) and box.get_sensitive():
                            box.set_active(True)
                            self.info.set_text(f"{item['name']} · 창 {item['window']}을 선택했습니다.")
                            break
                else:
                    self.info.set_text(self._errors.get(reply.get("error"), "창 확인 실패 · 목록을 새로고침하세요."))
            return GLib.SOURCE_REMOVE

        def locate():
            try:
                reply = native_action("focus", window_info(item), agent="Skydive")
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                reply = {"ok": False, "error": str(exc)}
            GLib.idle_add(complete, reply)

        Thread(target=locate, daemon=True).start()

    def selection_changed(self, *_):
        sites = self._sites()
        enabled = self.browser.get_active()
        self.sites.set_sensitive(enabled)
        self.practice.set_sensitive(enabled and not sites)
        if not self.practice.get_sensitive() and self.practice.get_active():
            self.practice.set_active(False)
        selected = sum(box.get_active() for box, _ in self.window_checks)
        self.count.set_text(f"선택 {selected} / 6개  ·  제목 제외")
        for box, _ in self.window_checks:
            box.set_sensitive(selected < 6 or box.get_active())
            self._focus_buttons[box].set_sensitive(box.get_sensitive())
        targets = []
        if selected:
            targets.append(f"기존 창 {selected}개")
        if sites:
            targets.append(f"사이트 {len(sites)}개" + (" · 목표에서 가져옴" if not self._manual_sites else ""))
        if self.practice.get_active():
            targets.append("연습 페이지")
        if self.documents.get_active():
            targets.append("새 문서")
        style = self.target_hint.get_style_context()
        if targets:
            style.remove_class("disclosure")
        else:
            style.add_class("disclosure")
        self.target_hint.set_text("  /  ".join(targets) if targets else "창·사이트·새 문서·연습 페이지 중 하나를 선택하세요.")
        self.set_response_sensitive(Gtk.ResponseType.OK, bool(targets) and not self._busy)

    def proposal(self):
        sites = self._sites()
        windows = [item for box, item in self.window_checks if box.get_active()]
        practice = self.browser.get_active() and self.practice.get_active() and not sites
        browser = bool(sites) or practice
        if not (browser or windows or self.documents.get_active()):
            raise ValueError("live_target_required")
        return live_goal(dict(goal=self.goal.committed().strip(), context=self.context, planner=self.planner.get_active_id(),
                              browser=browser, sites=sites,
                              frames=self.frames.get_active(),
                              documents=self.documents.get_active(),read_only=self.read_only.get_active(), limit=self.limit.get_value_as_int(),
                              windows=windows, start_on_target=len(windows) + len(sites) == 1 and not practice))


class FloatingText(Gtk.Window):
    """An explicitly opened, movable second view of the current text buffer."""

    def __init__(self, owner):
        super().__init__(title="Skydive · 텍스트", transient_for=owner.window, destroy_with_parent=True)
        self.owner = owner
        self.dock = 0
        self.set_default_size(460, 226)
        self.set_keep_above(True)
        self.set_skip_taskbar_hint(True)
        header = Gtk.HeaderBar(title="텍스트", show_close_button=True)
        header.pack_start(button("위치 이동", self.relocate, "subtle"))
        header.pack_end(button("새로고침", self.update_view, "subtle"))
        self.set_titlebar(header)
        self.connect("delete-event", lambda *_: self.hide_on_delete())
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        body.set_border_width(12)
        self.add(body)
        self.source = Gtk.ComboBoxText()
        for key, name in (("answer","답변 · 진행 상황"),("prompt","프롬프트"),("context","컨텍스트")):
            self.source.append(key, name)
        self.source.connect("changed",self.update_view)
        self.source.set_tooltip_text("표시할 문구를 고르세요. 내용은 편집창과 함께 바뀝니다.")
        self.text = Gtk.TextView(editable=False, cursor_visible=False, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                                 left_margin=12, right_margin=12, top_margin=12, bottom_margin=12)
        self.text.get_style_context().add_class("composer")
        frame = Gtk.ScrolledWindow()
        frame.add(self.text)
        body.pack_start(self.source,False,False,0)
        body.pack_start(frame,True,True,0)
        self.source.set_active_id("answer")

    def update_view(self, *_):
        key = self.source.get_active_id()
        selected = {"prompt":self.owner.entry.get_buffer(), "context":self.owner.context.get_buffer(),
                    "answer":self.owner.output}[key]
        self.text.set_buffer(selected)
        self.text.scroll_to_iter(selected.get_start_iter(),0,True,0,0)

    def relocate(self, *_):
        self.dock = place_window(self,self.dock)


def place_window(window, index):
    display = Gdk.Display.get_default()
    monitor = display.get_monitor_at_window(window.get_window()) or display.get_primary_monitor()
    if not monitor:
        return index
    area = monitor.get_workarea()
    width, height = window.get_size()
    x, y = max(0, area.width-width), max(0, area.height-height)
    positions = [(x//2,0),(x,0),(x,y),(0,y),(0,0),(x//2,y//2)]
    left, top = positions[index]
    window.move(area.x+left,area.y+top)
    return (index+1) % len(positions)


def initial_profile():
    # A local preference contains only the chosen key, never prompts, keys or account data.
    profile = os.getenv("SKYDIVE_DEFAULT_MODEL")
    if not profile:
        try:
            path = Path.home()/".config/skydive-agent/input-profile"
            if not path.is_symlink() and path.is_file() and path.stat().st_size <= 80:
                profile = path.read_text(encoding="utf-8").strip()
        except (OSError,UnicodeError):
            pass
    return profile if profile in AGENTS else "local"


class Bridge(Gtk.Application):
    def __init__(self, audio=None, *, native_input=False):
        super().__init__(application_id="io.github.choisungjin.skydive.agent")
        self.window = self.server = self.timer = self.running = self.current = None
        self.native_input = native_input
        self.shutting_down = False
        self.bar = None
        self.engine = Engine()
        self.gate = Gate()
        self.inbox = Inbox(self.gate, self.engine.apps)
        self.choices = {}
        self.jobs = Queue()
        self.worker = None
        self.preparing = False
        self.local_names = {}
        self.listen_jobs = set()
        self.video_stop = None
        self.recorder = None
        self.voice_target = None
        self.voice_range = None
        self.readback = None
        self.audio = audio or {}
        self.last_editor = None
        self.floating = None
        self.compact = False
        self.dock = 0
        self.last_readable = ""
        self.folder = None
        self.retry_scope = None
        self.dialog = None
        self.shortcut = None
        self.hotkeys = shortcuts.load()
        self.stop_key = self.summon_key = False

    def do_startup(self):
        Gtk.Application.do_startup(self)
        key = Gio.SimpleAction.new("halt", None)
        key.connect("activate", lambda *_: self.stop() if self.server else None)
        self.add_action(key)
        self.set_accels_for_action("app.halt", ["Escape"])
        for keyname, shortcut, callback in (
            ("refresh", "<Primary>r", self.reload),
            ("compose", "<Primary>l", lambda *_: self.entry.grab_focus()),
            ("compact", "<Primary>k", self.toggle_compact),
        ):
            action = Gio.SimpleAction.new(keyname, None)
            action.connect("activate", callback)
            self.add_action(action)
            self.set_accels_for_action("app." + keyname, [shortcut])

    def receive(self, request):
        # Local launcher only. Never inject text, read drafts or grant approval.
        if request == {"op":"show"}:
            if self.shutting_down or (self.bar and self.bar.closing):
                return {"ok":False, "error":"closing"}
            GLib.idle_add(self.present_prompt)
            return {"ok": True}
        return self.inbox.receive(request)

    def present_prompt(self):
        if self.shutting_down:
            return False
        if self.bar is None and self.native_input and self.server and not self.dialog and not self.running:
            from .vibe import Vibe
            self.bar = Vibe(self)
            if not self.bar.start():
                self.bar = None
        if self.bar and not self.bar.closing:
            if not self.bar.started:
                self.bar.show_on_ready = True
                return False
            if self.dialog and hasattr(self.dialog, "bar_original"):
                # Abandon unapproved target picks. Recover only the local draft,
                # never a microphone or automatic permission.
                if self.dialog.goal._marked:
                    return self.present_desk()
                self.dialog.response(Gtk.ResponseType.CANCEL)
                return False
            if not self.dialog:
                self.bar.sync()
                self.bar.post("show")
                return False
        return self.present_desk()

    def present_desk(self):
        if self.server is None:
            return False
        window = self.dialog or self.window
        window.show()
        window.deiconify()
        window.present()
        if window.get_window():
            window.get_window().raise_()
            window.get_window().focus(Gdk.CURRENT_TIME)
        field = self.dialog.goal if self.dialog else self.entry
        if field.get_sensitive():
            field.grab_focus()
            field.scroll_mark_onscreen(field.get_buffer().get_insert())
        return False

    def do_activate(self):
        if self.window:
            self.present_prompt()
            return
        self.window = Gtk.ApplicationWindow(application=self, title="Skydive Agent")
        self.window.set_default_size(794, 740)
        if self.native_input:
            self.window.connect("delete-event", self.close_desk)
        self.window.set_position(Gtk.WindowPosition.CENTER)
        self.window.set_keep_above(True)
        bar = Gtk.HeaderBar(title="Skydive Agent", show_close_button=True)
        self.compact_button = button("작게", self.toggle_compact, "subtle")
        self.compact_button.set_tooltip_text("입력창만 보기 · ⌘K")
        bar.pack_start(self.compact_button)
        self.place_button = button("위치 이동", self.relocate, "subtle")
        self.place_button.set_tooltip_text("화면 위, 오른쪽, 아래, 왼쪽으로 이동합니다. 제목줄도 드래그할 수 있어요.")
        bar.pack_start(self.place_button)
        self.refresh_button = button("새로고침", self.reload, "subtle")
        self.refresh_button.set_tooltip_text("초안을 유지하고 장치와 대기열 상태를 다시 확인합니다. ⌘R")
        bar.pack_end(self.refresh_button)
        self.window.set_titlebar(bar)
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.window.get_screen(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.set_border_width(16)
        self.window.add(body)

        def top(view):
            body.pack_start(view, False, False, 0)

        self.entry = Composer(placeholder_text="어떤 일을 할까요?   예) 이 페이지에서 필요한 내용을 찾아 정리해 줘")
        self.context = Composer(max_length=2000, placeholder_text="참고 자료, 작업 조건, 원하는 답변 형식 등을 적어 주세요.")
        self.context.get_style_context().add_class("context")
        self.prompt_frame = editor_box(self.entry, 77)
        self.context_frame = editor_box(self.context, 53)
        self.counter = label("0 / 1,000", "small")
        self.context_counter = label("0 / 2,000", "small")
        self.entry.get_accessible().set_name("프롬프트")
        self.context.get_accessible().set_name("컨텍스트")
        self.entry.connect("activate",self.prepare_input)
        self.context.connect("activate",lambda *_: self.entry.grab_focus())
        for field in (self.entry,self.context):
            field.connect("focus-in-event",self.focus_editor)
            field.connect("changed",self.count_text)
        self.up = button("↑",lambda *_: self.move_lines(-1),"subtle")
        self.down = button("↓",lambda *_: self.move_lines(1),"subtle")
        self.up.set_tooltip_text("선택한 줄 위로 · ⌥↑")
        self.down.set_tooltip_text("선택한 줄 아래로 · ⌥↓")
        self.mic = button("음성 입력", self.listen, "main")
        self.mic.set_tooltip_text("선택한 입력란에 최대 20초 받아쓰기 · 한 번 더 누르면 마칩니다.")
        top(row((label("명령 입력 · 프롬프트","field"),False),(self.counter,True),
                (label("줄바꿈  ⇧ Enter     줄 이동", "small"),False),
                (self.up,False),(self.down,False),(self.mic,False)))
        top(self.prompt_frame)
        self.swap = button("두 입력란 바꾸기", self.swap_fields, "subtle")
        top(row((label("컨텍스트", "field"),False),(self.context_counter,True),(self.swap,False)))
        top(self.context_frame)
        self.last_editor = self.entry
        self.headline = label("입력 대기", "operator")
        self.halt = button("중지  Esc", self.toggle, "stop")
        self.new_live = button("라이브 제어", self.create_mission, "main")
        self.new_live.set_tooltip_text("모델을 고르고 창과 브라우저의 제어 범위를 승인합니다.")
        self.new_mission = button("문서 작업", self.create_mission)
        self.speaker = label("", "operator")
        from .profile_picker import ProfilePicker
        self.model = ProfilePicker(AGENTS, initial_profile() if self.native_input else "local")
        self.model.connect("changed", self.model_changed)
        self.prepare = button("명령 확인", self.prepare_input)
        for action in (self.prepare, self.new_live, self.new_mission, self.halt):
            action.set_valign(Gtk.Align.END)
        top(row((self.model,True),(self.prepare,False),(self.new_live,False),
                (self.new_mission,False),(self.halt,False)))
        top(row((self.headline,True),(self.speaker,False)))
        self.privacy = label("", "muted")
        top(self.privacy)
        self.model_changed()
        self.details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        body.pack_start(self.details,True,True,0)

        def add(view, expand=False):
            self.details.pack_start(view, expand, expand, 0)

        self.video_app = Gtk.ComboBoxText()
        for app in self.engine.apps:
            if app in APPS and app not in ("browser","workspace"):
                self.video_app.append(app,APPS[app])
        self.video_app.set_active(0)
        self.watch = button("영상 시작", self.toggle_video)
        self.video_label = label("창 영상 꺼짐  ·  기기 내 분석", "muted")
        self.video_panel = Gtk.Expander(label="로컬 영상 분석")
        self.video_panel.add(row((self.video_app,False),(self.watch,False),(self.video_label,True)))
        if "calculator" in self.engine.apps:
            add(self.video_panel)
        self.count = label("대기 0건")
        self.select = Gtk.ComboBoxText()
        self.selection_handler = self.select.connect("changed", self.changed)
        self.reject = button("거절", self.decline)
        add(row((self.count, False), (self.select, True), (self.reject, False)))
        self.scope, self.preview = pane(80)
        add(self.scope)
        self.live_desk = LiveDesk(self)
        add(self.live_desk.panel)
        self.audience = label("한 건씩 검토하고 실행하세요.", "muted")
        self.apply = button("확인하고 실행", self.approve, "main")
        add(row((self.audience, True), (self.apply, False)))
        self.feedback = label("실행 결과", "live")
        self.feedback.set_max_width_chars(55)
        self.reveal = button("결과 폴더 열기", self.open_folder)
        self.reveal.set_no_show_all(True)
        self.close_files = button("결과 창 닫기",self.close_results,"subtle")
        self.close_files.set_tooltip_text("이번 작업으로 만든 문서와 폴더 창만 닫습니다. 파일과 편집 중인 창은 남깁니다.")
        self.close_files.set_no_show_all(True)
        self.retry_live = button("대상 다시 선택",self.retarget,"main")
        self.retry_live.set_no_show_all(True)
        self.read_button = button("읽어 주기", self.read_result, "subtle")
        self.read_button.set_sensitive(False)
        self.float_button = button("텍스트 띄우기",self.float_text,"subtle")
        self.to_context = button("컨텍스트에 추가",self.add_context,"subtle")
        self.to_context.set_sensitive(False)
        add(row((self.feedback,True),(self.reveal,False),(self.close_files,False),(self.retry_live,False),(self.float_button,False),(self.to_context,False),(self.read_button,False)))
        self.meter = Gtk.ProgressBar()
        self.meter.set_no_show_all(True)
        add(self.meter)
        frame, self.output = pane(84)
        add(frame, True)
        self.output.set_text("‘라이브 제어’에서 에이전트를 선택해 앱을 조작하세요.\n"
                             "‘문서 작업’으로 공개 자료에서 메모나 PDF를 만들 수 있습니다.")
        if self.native_input:
            self.window.get_child().show_all()
            self.window.get_titlebar().show_all()
        else:
            self.window.show_all()
        try:
            self.server = Server(self.receive).start()
        except OSError:
            self.headline.set_text("다른 창 또는 런타임 권한을 확인하세요.")
            self.halt.set_sensitive(False)
            self.window.show_all()
            self.refresh()
            return
        self.start_shortcut()
        self.worker = Thread(target=self.run_jobs, name="Skydive owner", daemon=True)
        self.worker.start()
        if self.native_input and os.environ.get("SKYDIVE_START_STOPPED") == "1":
            self.engine.stopped.set()
            self.halt.set_label("다시 시작")
            self.headline.set_text("중지됨")
        else:
            self.gate.ready()
        if self.native_input:
            from .vibe import Vibe
            self.bar = Vibe(self)
            if not self.bar.start():
                self.bar = None
                self.window.show_all()
        self.timer = GLib.timeout_add(200, self.refresh)
        self.refresh()
        self.entry.grab_focus()
        self.focus_editor(self.entry)
        if self.window.get_visible():
            GLib.idle_add(self.present_prompt)

    def close_desk(self, *_):
        if not self.bar or self.bar.closing:
            return False
        self.window.hide()
        self.silence()
        if self.recorder:
            self.recorder.terminate()
        self.bar.mute()
        self.bar.post("hide")
        return True

    def from_bar(self, original):
        if self.running or self.preparing or self.dialog or self.gate.snapshot() is None:
            return
        if self.bar:
            self.bar.mute()
            self.bar.post("hide")
        d = self.dialog = LiveDialog(self.window,self.model.get_active_id(),original,"")
        d.bar_original = original
        d.retry = True
        d.set_title("Skydive · 화면 작업")
        d.get_widget_for_response(Gtk.ResponseType.OK).set_label("이 범위로 실행")
        d.info.set_text("선택한 창이나 사이트에서 바로 시작합니다. 마이크는 켠 경우에만 듣습니다.")
        d.connect("response",self.submit_mission)
        d.show_all()
        d.present()
        if d.get_window():
            d.get_window().raise_()
            d.get_window().focus(Gdk.CURRENT_TIME)
        d.goal.grab_focus()

    def count_text(self, *_):
        self.counter.set_text(f"{len(self.entry.get_text()):,} / 1,000")
        self.context_counter.set_text(f"{len(self.context.get_text()):,} / 2,000")

    def focus_editor(self, editor, *_):
        self.last_editor = editor
        for frame, field in ((self.prompt_frame,self.entry), (self.context_frame,self.context)):
            style = frame.get_style_context()
            (style.add_class if editor is field else style.remove_class)("focused")
        if not self.recorder and not (self.running and self.running.action == "live"):
            self.mic.set_label("컨텍스트 음성" if editor is self.context else "음성 입력")
        return False

    def move_lines(self, direction):
        field = self.last_editor
        if field and field.get_sensitive():
            moved = field.move_lines(direction)
            field.grab_focus()
            self.headline.set_text("줄을 옮겼습니다." if moved else "옮길 줄을 선택하세요.")

    def swap_fields(self, *_):
        if self.context._marked or self.entry._marked:
            return
        goal, extra = self.entry.committed(), self.context.committed()
        if len(extra) > self.entry.get_max_length():
            self.headline.set_text("컨텍스트가 1,000자를 넘어서 바꿀 수 없습니다.")
            return
        self.entry.set_text(extra)
        self.context.set_text(goal)
        self.entry.grab_focus()

    def relocate(self, *_):
        self.dock = place_window(self.window, self.dock)

    def float_text(self, *_):
        if not self.floating:
            self.floating = FloatingText(self)
        self.floating.show_all()
        self.floating.present()

    def expand(self):
        if self.compact:
            self.toggle_compact()

    def toggle_compact(self, *_):
        if self.running or self.inbox.pending() or self.dialog:
            return
        self.compact = not self.compact
        self.compact_button.set_label("펼치기" if self.compact else "작게")
        self.details.set_visible(not self.compact)
        width, height = self.window.get_size()
        if self.compact:
            self.full_height = height
        self.window.resize(width, 1 if self.compact else max(600,self.full_height))

    def reload(self, *_):
        if self.running or self.preparing:
            self.refresh()
            return
        self.refresh()
        self.refresh_button.set_sensitive(False)
        def checked(info):
            if not self.window.get_realized() and self.server is None:
                return False
            self.audio = info
            self.refresh_button.set_sensitive(True)
            if self.floating and self.floating.get_visible():
                self.floating.update_view()
            if not self.running and not self.preparing and self.gate.snapshot() is not None:
                self.model_changed()
                self.headline.set_text(f"새로고침 완료  ·  대기 {len(self.inbox.pending())}건")
            return False

        def check():
            GLib.idle_add(checked, voice.status())
        Thread(target=check,daemon=True).start()

    def add_context(self, *_):
        if not self.last_readable or self.context._marked:
            return
        old = self.context.committed()
        joined = (old.rstrip()+"\n" if old.strip() else "")+self.last_readable
        if len(joined) > self.context.get_max_length():
            self.headline.set_text("2,000자를 넘어서 추가할 수 없습니다.")
            return
        self.context.set_text(joined)
        self.context.grab_focus()

    def silence(self):
        if self.readback:
            self.readback.cancel()
            self.readback = None
            self.read_button.set_label("읽어 주기")

    def read_result(self, *_):
        if self.readback:
            self.silence()
            return
        if not self.last_readable or self.recorder or self.running or self.gate.snapshot() is None:
            return
        speaker = self.readback = voice.Speaker()
        text = self.last_readable
        self.read_button.set_label("읽기 중지")
        def complete(error):
            if self.readback is speaker:
                self.silence()
                if error:
                    self.feedback.set_text("음성 출력을 확인하세요.")
            return False

        def play():
            try:
                speaker.speak(text)
                GLib.idle_add(complete,False)
            except (ValueError,OSError):
                GLib.idle_add(complete,True)
        Thread(target=play,daemon=True).start()

    def shortcut_state(self):
        return {"hotkeys":self.hotkeys,
                "hotkeyHint":shortcuts.hint(self.hotkeys, self.summon_key, self.stop_key)}

    def set_hotkeys(self, preset):
        if not shortcuts.save(preset):
            return False
        self.close_shortcut()
        self.hotkeys = preset
        self.start_shortcut()
        return True

    def update_shortcut(self):
        self.window.get_titlebar().set_subtitle(self.shortcut_state()["hotkeyHint"])
        self.halt.set_tooltip_text("다른 앱에서도 " + shortcuts.PRESETS[self.hotkeys] + "F12로 작업 중지"
                                   if self.stop_key else "이 창에서 Esc로 중지")

    def start_shortcut(self):
        # Register specific hotkeys without listening to other keyboard events.
        self.stop_key = self.summon_key = False
        self.update_shortcut()
        binary = ROOT / ".build/stop-hotkey"
        if self.hotkeys == "off" or not binary.is_file():
            return
        try:
            proc = subprocess.Popen([binary], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, text=True,
                                    env=dict(os.environ, SKYDIVE_HOTKEYS=self.hotkeys,
                                             SKYDIVE_NATIVE_INPUT="1" if self.native_input else "0"))
        except OSError:
            return
        self.shortcut = proc

        def read():
            for line in proc.stdout:
                GLib.idle_add(self.shortcut_event, proc, line.strip())
            GLib.idle_add(self.shortcut_event, proc, "disconnected")

        Thread(target=read, name="Skydive stop shortcut", daemon=True).start()

    def shortcut_event(self, proc, event):
        if self.shortcut is not proc:
            return False
        if event == "stop":
            self.stop()
        elif event == "summon":
            return self.present_prompt()
        elif event in ("ready", "unavailable"):
            self.stop_key = event == "ready"
        elif event in ("summon_ready", "summon_unavailable"):
            self.summon_key = event == "summon_ready"
        elif event == "disconnected":
            self.stop_key = self.summon_key = False
        self.update_shortcut()
        return False

    def close_shortcut(self):
        proc, self.shortcut = self.shortcut, None
        if proc:
            proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.terminate()
                proc.wait(timeout=2)
            proc.stdout.close()

    def retarget(self, *_):
        scope = self.retry_scope
        if not scope or self.running or self.dialog or self.preparing or self.gate.snapshot() is None:
            return
        # Do not overwrite a newer draft or silently renew old window or microphone grants.
        self.expand()
        d = self.dialog = LiveDialog(self.window,scope.planner,scope.goal,scope.context)
        d.frames.set_active(scope.frames)
        d.browser.set_active(bool(scope.sites) or scope.browser)
        if scope.sites:
            d.sites.set_text(", ".join(scope.sites))
        d.documents.set_active(scope.documents)
        d.read_only.set_active(scope.read_only)
        d.limit.set_value(scope.limit)
        d.retry = True
        d.connect("response",self.submit_mission)
        d.show_all()
        d.goal.grab_focus()

    def create_mission(self, origin=None):
        if self.running or self.preparing or self.gate.snapshot() is None or self.dialog:
            return
        dialog_type = LiveDialog if origin is self.new_live else MissionDialog
        if self.entry._marked or self.context._marked:
            return
        self.expand()
        self.dialog = dialog_type(self.window, self.model.get_active_id(), self.entry.committed(),
                                  self.context.committed().strip())
        self.dialog.connect("response", self.submit_mission)
        self.dialog.show_all()
        self.dialog.goal.grab_focus()

    def submit_mission(self, dialog, response):
        if response == Gtk.ResponseType.OK and self.gate.snapshot() is not None:
            if not dialog.goal.committed().strip():
                dialog.info.set_text("작업 목표를 입력하세요.")
                return
            if isinstance(dialog, MissionDialog) and not any(dialog.outputs[k].get_active() for k in ("note", "pdf")):
                dialog.info.set_text("텍스트 또는 PDF를 선택하세요.")
                return
            try:
                cmd = dialog.proposal()
                reply = self.inbox.handle(dict(op="submit", agent="local", command=cmd.wire()))
            except ValueError as exc:
                if str(exc) == "live_target_required":
                    dialog.info.set_text("작업할 창을 선택하거나 공개 HTTPS 주소를 입력하세요. 아직 모델을 호출하지 않았습니다.")
                    field = dialog.sites if dialog.browser.get_active() else dialog.load_windows
                    field.grab_focus()
                    return
                dialog.info.set_text("목표와 선택한 창, 허용 사이트를 확인하세요. 공개 HTTPS 주소를 입력하세요. 로그인이나 결제 주소는 사용할 수 없습니다."
                                     if isinstance(dialog, LiveDialog) else
                                     "목표는 1,000자까지, 필수 문구는 각 80자까지입니다. 서로 다른 공개 HTTPS 주소를 확인하세요.")
                return
            if not reply.get("ok"):
                dialog.info.set_text("등록하지 못했습니다  ·  " + reply["error"])
                return
            number = reply["request"]["number"]
            self.local_names[number] = "사용자"
            if isinstance(dialog,LiveDialog) and dialog.handsfree.get_active():
                self.listen_jobs.add(number)
            if not getattr(dialog,"retry",False):
                self.entry.set_text("")
            self.refresh()
            self.select.set_active_id(str(number))
        bar_request = hasattr(dialog, "bar_original") and self.bar is not None
        if bar_request and response != Gtk.ResponseType.OK and not dialog.goal._marked:
            text = dialog.goal.committed()
            if text != dialog.bar_original:
                self.bar.post("recover", text=text, original=dialog.bar_original)
        dialog.destroy()
        self.dialog = None
        if bar_request:
            if response != Gtk.ResponseType.DELETE_EVENT:
                self.bar.post("show")
            if (response == Gtk.ResponseType.OK and self.gate.snapshot() is not None
                    and self.current and self.current.number == number and self.current.command == cmd
                    and self.current.number in self.local_names):
                self.approve()
                if self.running and self.running.number == number:
                    self.bar.post("accepted",text=dialog.bar_original)


    def close_results(self, *_):
        if not self.folder or self.running or not self.close_files.get_sensitive():
            return
        folder = self.folder
        self.close_files.set_sensitive(False)
        def complete(result):
            if self.folder == folder and not self.running:
                if result["ok"]:
                    self.feedback.set_text(f"결과 창 {result['closed']}개 닫음 · 파일 보존")
                    self.close_files.hide()
                else:
                    self.feedback.set_text("편집 중이거나 확인하지 못한 창은 그대로 두었습니다.")
            self.close_files.set_sensitive(True)
            return False

        def close():
            from .cleanup import close_results
            GLib.idle_add(complete, close_results([folder.name]))
        Thread(target=close,daemon=True).start()

    def open_folder(self, *_):
        if not self.folder:
            return
        root = Path.home() / ".local/share/skydive-agent/missions"
        path = root / self.folder
        try:
            if path.parent != root or not path.is_dir() or path.resolve() != path:
                raise OSError()
            subprocess.run(["/usr/bin/open", str(path)], check=True, timeout=5, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError):
            self.feedback.set_text("결과 폴더를 열 수 없습니다. 파일 위치를 확인하세요.")

    def model_changed(self, *_):
        key = self.model.get_active_id()
        source = "Apple 한국어" if self.audio.get("native") else ("Whisper" if self.audio.get("fallback") else "Mac 한국어")
        self.speaker.set_text("음성  " + source + "    ·    답변  " + AGENTS[key])
        self.prepare.set_label("명령 확인" if key == "local" else "모델에 요청")
        if key == "local":
            notice = "기기 내 명령어  ·  라이브와 문서는 별도 검토 후 실행합니다."
        elif key in VIDEO_PROFILES:
            notice = "라이브에서 승인한 창의 MP4 영상이 선택한 모델로 전달됩니다. 일반 요청은 텍스트만 보냅니다."
        elif key in frame_media.LOCALS:
            notice = "라이브와 문서 작업에서 승인한 창의 영상을 이 Mac에서 실행하는 모델로 전달합니다."
        elif key in frame_media.PROFILES:
            notice = "라이브와 문서 작업에서 영상 프레임 직접 전달을 선택할 수 있습니다. 일반 요청은 텍스트만 보냅니다."
        else:
            notice = "라이브는 버튼·입력란 정보를 사용합니다. 모델 요청에 프롬프트와 컨텍스트가 포함됩니다."
        self.privacy.set_text(notice)
        if self.bar:
            self.bar.sync()  # Immediately revoke the old model/account grant.

    def toggle_video(self, *_):
        if self.video_stop:
            self.video_stop.set()
            self.video_stop = None
            self.watch.set_label("영상 시작")
            self.video_label.set_text("창 영상 꺼짐  ·  기기 내 분석")
            self.video_app.set_sensitive(True)
        elif self.gate.snapshot() is not None and not (self.running and self.running.app == "workspace"):
            self.video_stop = Event()
            self.video_app.set_sensitive(False)
            self.watch.set_label("영상 중지")
            self.video_label.set_text("영상 입력 중  ·  로컬 모델 준비")
            Thread(target=self.stream, args=(self.video_app.get_active_id(), self.video_stop), daemon=True).start()

    def stream(self, app, stop):
        from .video import observe
        end = observe(app, "", stop, lambda reply: GLib.idle_add(self.observation, stop, reply))
        GLib.idle_add(self.observation, stop, end)

    def observation(self, stop, result):
        if self.video_stop is stop:
            if result.get("ok"):
                self.video_label.set_text(f"영상 입력 중  ·  {result['fps']} fps  ·  {result['through_frame']} 프레임")
                self.feedback.set_text("SmolVLM2  ·  기기 내 영상 분석")
                self.output.set_text(summary(result))
            else:
                self.toggle_video()
                self.video_label.set_text("영상 중지  ·  " + result["error"])
        return False

    def listen(self, *_):
        if self.bar and self.bar.lip:
            return
        if self.running:
            self.live_desk.toggle()
            return
        if self.recorder:
            self.recorder.finish()
            self.mic.set_label("인식 중…")
            self.mic.set_sensitive(False)
            self.headline.set_text("음성을 텍스트로 바꾸는 중…")
            return
        if self.preparing or self.running or self.gate.snapshot() is None or self.last_editor._marked:
            return
        self.silence()
        self.voice_target = self.last_editor
        # GTK clears selected text when a view is temporarily disabled for recording.
        pos = self.voice_target.get_position()
        self.voice_range = self.voice_target.get_selection_bounds() or (pos, pos)
        self.recorder = voice.Recorder()
        self.mic.set_label("입력 마침")
        self.mic.get_style_context().add_class("recording")
        self.begin(("컨텍스트" if self.voice_target is self.context else "프롬프트") + " · 듣는 중", "mic")

    def prepare_input(self, *_):
        if self.running:
            self.live_desk.send()
            return
        if (self.preparing or self.running or self.gate.snapshot() is None or self.context._marked
                or not self.entry.committed().strip()):
            return
        self.silence()
        self.expand()
        key = self.model.get_active_id()
        self.begin(AGENTS[key] + " · 응답 준비 중", key)

    def begin(self, title, key):
        text, context = self.entry.committed(), self.context.committed().strip()
        self.preparing = True
        self.headline.set_text(title)
        self.refresh()
        Thread(target=self.interpret, args=(key, text, self.gate.snapshot(),context), daemon=True).start()

    def interpret(self, key, raw, epoch, context=""):
        try:
            if key == "mic":
                response = self.recorder.listen()
            elif key == "local":
                from .commands import ALIASES
                match = re.fullmatch(r"(.+?) (\d+)번 (누르기|입력 (.+))", raw)
                if match:
                    app = ALIASES[match[1].lower()]
                    data = dict(app=app, action="type" if match[4] else "press",
                                index=int(match[2]), snapshot=self.engine.views[app]["snapshot"])
                    if match[4]:
                        data["text"] = match[4]
                    response = plan(data)
                else:
                    response = parse(raw)
            else:
                response = ask(key, raw, context)
            GLib.idle_add(self.prepared, key, epoch, response, None)
        except Exception as exc:
            reason = str(exc) if key == "mic" and isinstance(exc, ValueError) else "명령 형식이나 모델 연결을 확인하세요."
            GLib.idle_add(self.prepared, key, epoch, None, reason)

    def prepared(self, key, epoch, response, reason):
        self.preparing = False
        if key == "mic":
            self.recorder = None
            self.mic.get_style_context().remove_class("recording")
            self.focus_editor(self.voice_target or self.entry)
        if self.gate.allows(epoch):
            self.headline.set_text("입력 대기")
            if reason:
                self.expand()
                self.feedback.set_text("확인 필요")
                self.output.set_text({
                    "speech_permission_required": "시스템 설정에서 음성 인식 권한을 확인하세요.",
                    "microphone_permission_required": "시스템 설정에서 마이크 권한을 확인하세요.",
                    "on_device_unavailable": "이 Mac의 한국어 기기 내 음성 인식을 사용할 수 없습니다.",
                    "voice_unavailable": "음성 도구가 없습니다. 빌드를 확인하세요.",
                    "voice_timeout": "음성 입력 시간이 지났습니다.",
                    "microphone_unavailable": "입력 장치를 확인하세요.",
                    "recognition_failed": "음성을 인식하지 못했습니다. 다시 시도하세요.",
                    "no_speech": "인식한 음성이 없습니다. 다시 말해 주세요."
                }.get(reason, reason))
            elif key == "mic":
                field = self.voice_target or self.entry
                field.set_sensitive(True)
                if self.voice_range:
                    field.select_region(*self.voice_range)
                if field.insert_voice(compose(response)):
                    self.headline.set_text("받아쓰기 완료 · 전송 전 확인하세요.")
                else:
                    self.expand()
                    self.feedback.set_text("입력 한도를 초과했습니다. 원문은 유지했습니다.")
                    self.output.set_text(response)
                field.grab_focus()
            elif isinstance(response, str):
                self.feedback.set_text(AGENTS[key] + " · 답변")
                self.output.set_text(response)
                self.last_readable = response
            else:
                reply = self.inbox.handle(dict(op="submit", command=fields(response), agent=key))
                if reply.get("ok"):
                    number = reply["request"]["number"]
                    self.local_names[number] = AGENTS[key]
                    self.entry.set_text("")
                    self.refresh()
                    self.select.set_active_id(str(number))
                else:
                    self.feedback.set_text(reply["error"])
        if key == "mic":
            self.voice_target = self.voice_range = None
        self.refresh()
        return False

    def agent(self, item):
        return self.local_names.get(item.number, item.agent)

    def refresh(self):
        items = {str(t.number): t for t in self.inbox.pending()}
        count = f"대기 {len(items)}건"
        if count != self.count.get_text():
            self.count.set_text(count)
        if items.keys() != self.choices.keys():
            active = self.select.get_active_id()
            self.select.handler_block(self.selection_handler)
            self.select.remove_all()
            for key, item in items.items():
                self.select.append(key, f"#{key}    {self.agent(item)}   ·   {operation(item.app, item.action)}")
            if active in items:
                self.select.set_active_id(active)
            elif items and not self.choices and not self.running:
                self.select.set_active(0)
            self.choices = items
            self.local_names = {n: name for n, name in self.local_names.items()
                                if str(n) in items or (self.running and n == self.running.number)}
            self.listen_jobs.intersection_update(self.local_names)
            self.select.handler_unblock(self.selection_handler)
        available = not (self.running or self.preparing or (self.bar and (self.bar.chat or self.bar.recorder or self.bar.lip))) and self.gate.snapshot() is not None
        self.select.set_sensitive(bool(items) and available)
        if items and self.compact:
            self.compact = False
            self.details.show()
            self.compact_button.set_label("작게")
            self.window.resize(self.window.get_size()[0], max(600,self.full_height))
        self.compact_button.set_sensitive(not (items or self.running or self.dialog))
        for widget in (self.prepare, self.entry, self.model, self.context, self.swap, self.up, self.down):
            enabled = available or (self.live_desk.active and widget in (self.entry,self.prepare))
            if widget.get_sensitive() != enabled:
                widget.set_sensitive(enabled)
        self.new_mission.set_sensitive(available and "workspace" in self.engine.apps)
        self.new_live.set_sensitive(available and "workspace" in self.engine.apps)
        watching_allowed = self.gate.snapshot() is not None and not (
            self.running and self.running.app == "workspace")
        self.watch.set_sensitive(watching_allowed)
        self.video_app.set_sensitive(watching_allowed and not self.video_stop)
        if not self.recorder:
            self.mic.set_sensitive((available or self.live_desk.active) and (ROOT / ".build/dictate").is_file())
        self.to_context.set_sensitive(bool(available and self.last_readable))
        self.read_button.set_sensitive(bool(available and self.last_readable and self.audio.get("speaker", True)))
        self.changed()
        if self.bar:
            self.bar.sync()
        return GLib.SOURCE_CONTINUE

    def changed(self, *_):
        item = self.running or self.choices.get(self.select.get_active_id())
        cmd = item.command if item else None
        element = self.engine.selected(cmd) if cmd and cmd.index and not self.running else None
        fresh = bool(cmd and (not cmd.index or element))
        if item is not self.current or not getattr(self, "rendered", False):
            self.rendered = True
            self.current = item
            scope = cmd and cmd.app == "workspace"
            mode = _transport(cmd) if scope else None
            self.scope.set_min_content_height(164 if scope else 80)
            approval = {"video/mp4": "영상 전송 승인하고 실행",
                        frame_media.TRANSPORT: "프레임 전달 승인하고 실행"}
            self.apply.set_label(approval.get(mode, "범위 승인하고 실행" if scope else "확인하고 실행"))
            style = self.audience.get_style_context()
            if mode in approval:
                style.add_class("disclosure")
            else:
                style.remove_class("disclosure")
            if not cmd:
                message = "목록에서 다음 요청을 선택하세요." if self.choices else "에이전트의 요청이 여기에 표시됩니다."
                audience = "한 건씩 검토하고 실행하세요."
            else:
                message = cmd.describe(element["label"] if element else "")
                if not fresh:
                    message += "\n화면을 다시 읽고 새 번호로 요청하세요."
                audience = ("Atlas 팀에 결과 공유" if item.atlas else
                            "이 창에서 요청" if item.number in self.local_names else "외부 에이전트에 결과 전달")
                if scope:
                    audience += f"  ·  {AGENTS[cmd.planner]}  ·  최대 {getattr(cmd, 'limit', LIMIT)}단계\n"
                    if mode == "video/mp4":
                        audience += "실제 창 화면을 MP4 영상으로 모델에 전송합니다. 사용량이 차감될 수 있습니다."
                    elif mode == frame_media.TRANSPORT:
                        audience += frame_media.notice(cmd.planner)
                    else:
                        audience += TRANSPORT_NAMES[mode] + "  ·  승인 후 자동으로 실행하며 모델 사용량이 차감될 수 있습니다."
                else:
                    audience += "  ·  화면 정보가 포함될 수 있습니다."
            if item and item.number in self.listen_jobs:
                audience += "\n● 마이크 자동 시작 · 인식한 추가 지시가 이 모델에 즉시 전달됩니다."
            self.preview.set_text(message)
            self.preview.place_cursor(self.preview.get_start_iter())
            self.audience.set_text(audience)
        self.apply.set_sensitive(fresh and not self.running and not self.preparing)
        self.reject.set_sensitive(bool(item) and not self.running)

    def decline(self, *_):
        if self.current and not self.running:
            self.inbox.reject(self.current)
            self.refresh()
            self.feedback.set_text("요청을 거절했습니다.")

    def approve(self, *_, automatic_session=None, exact=None, listener=None):
        # A warm microphone can only accompany this exact local voice ticket.
        # Manual approval and IPC submissions never supply a listener object.
        if listener is not None and (automatic_session is None or not exact or exact.action != "live"
                                     or exact.number not in self.listen_jobs):
            return
        if automatic_session is not None:
            if (not self.bar or self.bar.session is not automatic_session or not isinstance(automatic_session,DesktopSession)
                    or automatic_session.revoked.is_set() or not exact or exact.number not in self.local_names
                    or exact.agent!="local" or not exact.command or exact.command.planner!=automatic_session.profile):
                return
            item=exact
        else:
            item=self.current
        if not item or self.running or self.preparing or (self.bar and (self.bar.chat or self.bar.recorder or self.bar.lip)):
            return
        command = item.command
        if not command or not self.inbox.claim(item):
            self.refresh()
            return
        if self.bar and automatic_session is None and self.bar.session:
            self.bar.disable_auto()
        self.silence()
        self.running = item
        if self.bar:
            self.bar.answer = self.bar.note = ""
            self.bar.post("show")
        self.reveal.hide()
        self.close_files.hide()
        self.retry_live.hide()
        self.retry_scope = None
        if command.app == "workspace":
            self.model.set_active_id(command.planner)
            if self.video_stop:
                self.toggle_video()
            transport = TRANSPORT_NAMES[_transport(command)]
            self.video_label.set_text(transport + "  ·  승인됨")
            self.privacy.set_text(f"승인한 화면 전달 방식  ·  {transport}")
            self.headline.set_text(f"{AGENTS[command.planner]}  ·  {TASKS.get(command.action, '자율 작업')} 중")
            self.feedback.set_text(f"#{item.number}  {self.agent(item)} 요청  ·  실행 모델 {AGENTS[command.planner]}")
            self.meter.set_fraction(0)
            self.meter.show()
            self.output.set_text("승인한 범위를 확인하고 있습니다.")
            self.audience.set_text(f"요청  {self.agent(item)}  ·  실행  {AGENTS[command.planner]}\n중지하려면 Esc를 누르세요.")
        else:
            self.headline.set_text(f"{badge(self.agent(item))}  ·  {NAMES.get(item.action, item.action)} 진행 중")
        if command.action == "live":
            attached = self.live_desk.start(item, listen=item.number in self.listen_jobs, listener=listener)
            if listener is not None and not attached:
                self.finish(item, dict(ok=False, app="workspace", action="live",
                                       planner=command.planner, error="microphone_unavailable"))
                return
            self.audience.set_text("현재 창  ·  자동 제어  ·  추가 지시를 같은 모델에 전달합니다." if automatic_session else
                                   "추가 지시는 현재 모델과 승인 범위에만 적용됩니다. 듣기를 켜면 발화가 자동 전달됩니다.")
        self.refresh()
        if command.action == "live":
            self.entry.grab_focus()
        # Human-readable labels contain localized separators. Keep the
        # validated sender ID on the execution path and in the pointer adapter.
        job=(item,command,item.agent)
        self.jobs.put((*job,automatic_session) if automatic_session is not None else job)

    def progress(self, item, progress):
        self.inbox.update(item, progress)
        GLib.idle_add(self.show_progress, item, dict(progress))

    def show_progress(self, item, progress):
        if self.running is not item or not self.gate.allows(item.epoch):
            return False
        planner = progress.get("planner") or item.command.planner
        step, limit = progress.get("step", 0), progress.get("limit") or getattr(item.command, "limit", LIMIT)
        phase = PHASES.get(progress.get("phase"), "진행 중")
        if progress.get("phase")=="acting":
            phase = TASKS.get(progress.get("action"),phase)
        self.headline.set_text(f"{AGENTS.get(planner, planner)}  ·  {phase}")
        if self.bar:
            self.bar.sync()
        driver = _driver(planner, progress.get("model"))
        self.feedback.set_text(f"#{item.number}  {self.agent(item)} 요청  ·  {driver}")
        self.meter.set_fraction(min(1, max(0, step / limit)))
        active = progress.get("app")
        if item.command.action == "live":
            names = {f"w{n}": window.name for n,window in enumerate(item.command.windows,1)}
            names.update(note="TextEdit", pdf="미리보기", browser="전용 브라우저",
                         mujoco="MuJoCo", gazebo="Gazebo Sim", foxglove="Foxglove Studio")
            active = names.get(active, active)
        mode = progress.get("transport") or _transport(item.command)
        transport = TRANSPORT_NAMES.get(mode, "화면 전달 방식 미확인")
        self.privacy.set_text(f"실행  ·  {driver}  /  {transport}")
        self.video_label.set_text(f"{AGENTS.get(planner, planner)}  ·  {transport}")
        activity = operation(active, progress.get("action"))
        lines = [f"{step} / {limit}단계  ·  {activity or phase}", transport]
        if mode != "controls" and ("frames" in progress or "clips" in progress):
            lines.append(f"영상 {progress.get('clips', 0)}개  ·  {progress.get('frames', 0)}프레임")
        if progress.get("verified"):
            lines.append("검증 완료  ·  " + ", ".join(OUTPUTS.get(k, k) for k in progress["verified"]))
        self.output.set_text("\n".join(lines))
        return False

    def run_jobs(self):
        try:
            while (job := self.jobs.get()) is not None:
                if isinstance(job,DesktopSession):
                    try:
                        job.close()
                    except Exception:
                        # A window that disappeared must not kill the sole
                        # worker and leave all future submissions waiting.
                        GLib.idle_add(self.feedback.set_text, "이전 작업의 창 정리를 확인하세요.")
                    continue
                item, command, agent, *grant = job
                try:
                    if not self.gate.allows(item.epoch):
                        result = {"ok": False, "error": "cancelled"}
                    elif command.app == "workspace":
                        result = self.engine.perform(command, agent,
                                                     progress=lambda p, t=item: self.progress(t, p),
                                                     **({"automatic":grant[0]} if grant else {}))
                    else:
                        result = self.engine.perform(command, agent)
                except Exception:
                    result = {"ok": False, "error": "adapter_failed"}
                GLib.idle_add(self.finish, item, result)
        finally:
            self.engine.close()

    def finish(self, item, result):
        if self.live_desk.controller and self.live_desk.controller.cancelled:
            self.stop()
        self.live_desk.close()
        self.running = None
        cmd = item.command
        self.inbox.complete(item, result)
        self.meter.hide()
        if item.app == "workspace":
            self.video_label.set_text("창 영상 꺼짐  ·  기기 내 분석")
            self.model_changed()
        if self.gate.allows(item.epoch):
            self.headline.set_text("입력 대기")
            actor = self.agent(item)
            if cmd and cmd.app == "workspace":
                planner = result.get("planner") or cmd.planner
                actor = f"{actor} 요청  ·  {_driver(planner, result.get('model'))}"
                if not result.get("ok") and cmd.action == "live" and item.number in self.local_names:
                    self.retry_scope = cmd
                    self.retry_live.show()
                paths = [Path(p) for p in result.get("artifacts", {}).values()]
                if paths and all(len(p.parts) == 2 and not p.is_absolute()
                                 and p.parent == paths[0].parent and ".." not in p.parts for p in paths):
                    self.folder = paths[0].parent
                    self.reveal.show()
                    self.close_files.show()
            self.feedback.set_text(f"#{item.number}  {actor}  ·  " + ("완료" if result["ok"] else "실패"))
            text = summary(result)
            self.output.set_text(text)
            self.last_readable = (result.get("summary") or text) if result.get("ok") else ""
            if self.bar:
                self.bar.note = "작업 완료" if result.get("ok") else "작업 중단 · 상세 창에서 확인"
                self.bar.answer = (result.get("summary") or text)[:3500] if item.number in self.local_names else ""
        self.refresh()
        return False

    def stop(self):
        if self.bar:
            self.bar.cancel()
        self.engine.stopped.set()
        self.live_desk.close()
        if self.video_stop:
            self.toggle_video()
        self.silence()
        self.gate.invalidate()
        if (proc := self.recorder):
            proc.terminate()
        self.inbox.invalidate()
        self.engine.stopped.set()
        self.meter.hide()
        self.rendered = False
        if self.running and self.running.app == "workspace":
            self.video_label.set_text("창 영상 중지 요청 중")
        self.halt.set_label("다시 시작")
        self.headline.set_text("중지됨")
        self.feedback.set_text("대기 요청을 취소했습니다. 이미 실행된 동작은 유지됩니다.")
        self.refresh()

    def toggle(self, *_):
        if self.gate.snapshot() is not None:
            self.stop()
        elif not self.running and not self.preparing:
            self.gate.ready()
            self.engine.stopped.clear()
            self.halt.set_label("중지  Esc")
            self.headline.set_text("입력 대기")
            self.feedback.set_text("새 요청을 받습니다.")
            self.refresh()

    def do_shutdown(self):
        self.shutting_down = True
        if self.bar:
            self.bar.close()
        self.engine.stopped.set()
        if hasattr(self,"live_desk"):
            self.live_desk.close()
        if self.floating:
            self.floating.destroy()
            self.floating = None
        self.close_shortcut()
        if self.video_stop:
            self.toggle_video()
        self.silence()
        self.gate.invalidate()
        if (proc := self.recorder):
            proc.terminate()
        self.inbox.invalidate()
        self.engine.stopped.set()
        if self.timer:
            GLib.source_remove(self.timer)
        if self.server:
            self.server.close()
        if self.worker:
            self.jobs.put(None)
            self.worker.join(timeout=4)
        Gtk.Application.do_shutdown(self)


if __name__ == "__main__":
    from .startup import launch
    raise SystemExit(launch(lambda: Bridge(audio=voice.status(), native_input=True).run([])))
