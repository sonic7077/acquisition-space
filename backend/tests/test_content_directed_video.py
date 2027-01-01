"""Production jobs stop at the first missing creative input, before substitution or rendering."""
import json
import wave
from types import SimpleNamespace

import pytest
from PIL import Image

from backend.app import pixel_media as media, video_director as director
from backend.app.local_workshop.timeline_bundler import prepare_workshop_timeline_inputs
from scripts.flat_runtime import require_flat_plan, sanitize_flat_plan
from scripts.video_story import prepare_storyboard


def narration(work, line="先打湿滤纸，再缓慢注水"):
    with wave.open(str(work / "narration.wav"), "wb") as wf:
        wf.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wf.writeframes(bytes([7, 0, 249, 255]) * 48000)
    (work / "captions.json").write_text(json.dumps([[0, 6, line]]))


def test_no_model_does_not_charge_narration(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "llm_director_ready", lambda _: False)
    monkeypatch.setattr(media, "generate_minimax_narration", lambda *_: pytest.fail("unexpected TTS"))
    with pytest.raises(media.RenderError, match="文字模型"):
        media.generate(tmp_path, {"scheme": "pixel"}, lambda *_: None, app=object())


def test_workshop_no_voice_does_not_generate_silence(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "llm_director_ready", lambda _: True)
    with pytest.raises(RuntimeError, match="配音"):
        prepare_workshop_timeline_inputs(SimpleNamespace(state=SimpleNamespace()), None, "owner", tmp_path,
                                         scheme="flat", title="手冲", source_text="打湿滤纸")
    assert not (tmp_path / "narration.wav").exists()


@pytest.mark.parametrize("reply", [None, "incomplete", '{"beats":[null]}',
    '{"beats":[{"start":0,"end":4,"text":"打湿滤纸","headline":"手冲","layout":"hero"}]}',
    '{"beats":[{"start":0,"end":6,"stage_skin":"desk","action":"flip_card","actor_mood":"nod","text":"太空望远镜","headline":"宇宙","layout":"hero"}]}'])
def test_invalid_director_output_never_becomes_an_ai_storyboard(monkeypatch, reply):
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    monkeypatch.setattr(director, "_call_director_llm", lambda *a, **kw: reply)
    with pytest.raises(ValueError):
        director.direct_storyboard(object(), title="手冲", body="打湿滤纸", captions=[[0, 6, "打湿滤纸"]],
                                   scheme="pixel", variant="arcade")


def test_process_anchor_order_and_exact_timing():
    act = {"stage": "process_map", "from": 0, "to": 6,
           "props": {"mode": "timeline", "title": "种子", "items": [
               {"label": "萌芽", "anchor": "发芽"}, {"label": "开花", "anchor": "开花"}]}}
    kwargs = dict(title="变化", body="发芽和开花", captions=[[0, 2, "发芽"], [3.7, 6, "开花"]],
                  duration=6, strict=True)
    result = require_flat_plan(sanitize_flat_plan({"acts": [act]}, **kwargs), 6)
    assert [x["at"] for x in result["shots"][0]["props"]["items"]] == [0, 3.7]
    act["props"]["items"].reverse()
    with pytest.raises(ValueError, match="锚点"):
        sanitize_flat_plan({"acts": [act]}, **kwargs)


def test_long_script_keeps_tail_and_continuous_scenes(monkeypatch):
    caps = [[i * 4, i * 4 + 4, f"原话{i}。"] for i in range(60)]
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    def respond(*_, user_payload, **kw):
        request = json.loads(user_payload)
        assert request["target_acts"] > 12
        assert "原话59" in request["timeline"][-1]["text"]
        return json.dumps({"brief":{"question":"如何变化","point":"按顺序推进","thread":"原话"}, "acts": [{"stage": "process_map", "from": i * 4, "to": i * 4 + 8,
            "props": {"mode": "cause", "title": "变化", "items": [
                {"label": f"原话{j}", "anchor": f"原话{j}"} for j in (i, i + 1)]}} for i in range(0, 60, 2)]})
    monkeypatch.setattr(director, "_call_director_llm", respond)
    plan = director.direct_flat_storyboard(object(), title="变化", body="", captions=caps, duration=240)
    assert len(plan["shots"]) == 30
    assert plan["shots"][-1]["to"] == 240
    assert all(s["stage"] == "process_map" for s in plan["shots"])


def test_strict_render_does_not_accept_rules(tmp_path):
    narration(tmp_path)
    (tmp_path / "storyboard.json").write_text('{"source":"rule_storyboard","beats":[{}]}')
    with pytest.raises(ValueError, match="AI 分镜"):
        prepare_storyboard(tmp_path, {"strict_ai_director": True})
    with pytest.raises(ValueError, match="AI 分镜"):
        require_flat_plan({"source": "rule_flat_plan", "shots": [{}]}, 6)


def test_refined_job_without_script_stops(tmp_path, monkeypatch):
    narration(tmp_path)
    monkeypatch.setattr(media, "direct_storyboard", lambda *a, **kw: {
        "source": "ai_refined_storyboard", "beats": [
            {"start": 0, "end": 6, "text": "打湿滤纸", "headline": "手冲", "layout": "hero"}]})
    monkeypatch.setattr(media, "author_lanshu_beats_js", lambda *a, **kw: None)
    with pytest.raises(media.RenderError, match="精修"):
        media.direct_video_inputs(object(), tmp_path, {"scheme": "lanshu", "quality": "refined"}, lambda *_: None)
    assert not (tmp_path / "director-checkpoint.json").exists()


def test_markmap_bad_vision_reply_is_not_a_pass(tmp_path, monkeypatch):
    path = tmp_path / "preview.png"
    Image.new("RGB", (80, 50), "green").save(path)
    monkeypatch.setattr(director, "_resolve_vision_candidates", lambda _: [1])
    args = dict(preview_frames=[{"path": str(path)}], layout={}, timing={}, storyboard={}, title="种子")
    monkeypatch.setattr(director, "_call_calibration_vision_llm", lambda *a, **kw: ('{}', True, 'test'))
    with pytest.raises(ValueError, match="视觉模型"):
        director.audit_markmap_preview_frames(object(), **args)
    monkeypatch.setattr(director, "_call_calibration_vision_llm",
                        lambda *a, **kw: ('{"passed":false,"issues":[]}', True, 'test'))
    assert director.audit_markmap_preview_frames(object(), **args)["passed"] is False


@pytest.mark.parametrize("kind", ["silent", "truncated", "captions"])
def test_bad_saved_audio_fails_before_directing_or_charging(tmp_path, monkeypatch, kind):
    narration(tmp_path)
    wav = tmp_path / "narration.wav"
    if kind == "silent":
        wav.write_bytes(wav.read_bytes()[:44] + bytes(192000))
    elif kind == "truncated":
        wav.write_bytes(wav.read_bytes()[:-100])
    else:
        (tmp_path / "captions.json").write_text('[[0,18,"太长"]]')
    monkeypatch.setattr(media, "llm_director_ready", lambda _: True)
    monkeypatch.setattr(media, "generate_minimax_narration", lambda *_: pytest.fail("duplicate TTS"))
    monkeypatch.setattr(media, "direct_storyboard", lambda *a, **kw: pytest.fail("invalid audio"))
    with pytest.raises(media.RenderError, match="静音|不完整|时间轴"):
        media.generate(tmp_path, {"scheme":"pixel", "_resuming":True}, lambda *_: None, app=object())


def test_correct_content_once_and_resume_without_duplicate_tts(tmp_path, monkeypatch):
    calls = []
    tts = []
    def speak(work, *args):
        tts.append(1)
        narration(work)
    def respond(*args, **kw):
        calls.append(kw)
        if len(calls) == 1:
            return '{"acts":[]}'
        assert "lecture_hall" not in kw["system_prompt"]
        layers = [["ink","M10 20H90L50 80Z"],["sky","M30 30H70L50 60Z"]]
        return json.dumps({"acts":[{"stage":"object_scene", "from":0, "to":6,
            "props":{"title":"手冲","items":[
                dict(anchor="打湿",label="打湿滤纸",motion="rise",layers=layers),
                dict(anchor="注水",label="缓慢注水",motion="slide",layers=layers)]}}]})
    monkeypatch.setattr(media, "generate_minimax_narration", speak)
    monkeypatch.setattr(media, "llm_director_ready", lambda _: True)
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    monkeypatch.setattr(director, "_call_director_llm", respond)
    monkeypatch.setattr(media, "_try_render_timeline_via_client", lambda *_: True)
    spec = {"scheme":"flat", "body":"先打湿滤纸，再缓慢注水"}
    def generate():
        media.generate(tmp_path, spec, lambda *_: None, app=object())
    generate()
    assert len(calls) == 2 and calls[0]["user_payload"] == calls[1]["user_payload"]
    assert "分镜为空" in calls[-1]["system_prompt"]
    assert (tmp_path / "director-checkpoint.json").is_file()
    spec["_resuming"] = True
    generate()
    assert len(calls) == 2
    plan = tmp_path / "flat_plan.json"
    plan.write_text(plan.read_text().replace("手冲", "串稿"))
    generate()
    assert len(calls) == 3 and "串稿" not in plan.read_text()
    spec["aspect_ratio"] = "9:16"
    generate()
    assert len(calls) == 4
    wav = tmp_path / "narration.wav"
    wav.write_bytes(wav.read_bytes()[:-2] + bytes(2))
    generate()
    assert len(calls) == 5 and tts == [1]


@pytest.mark.parametrize("response,expected", [(None,1), ("not-json",2), ("invalid-number",2)])
def test_correction_limit_and_ungrounded_chart(monkeypatch, response, expected):
    calls = []
    def reply(*args, **kw):
        calls.append(1)
        if response == "invalid-number":
            return json.dumps({"beats":[{"layout":"number", "start":0, "end":6, "headline":"入场费",
                            "text":"票价50元", "metric":{"value":500,"display":"500元"}}]})
        return response
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    monkeypatch.setattr(director, "_call_director_llm", reply)
    with pytest.raises(ValueError, match="未返回|纠正后"):
        director.direct_storyboard(object(), title="入场费", body="票价50元", captions=[[0,6,"票价50元"]],
                                   scheme="lanshu", variant="editorial")
    assert len(calls) == expected


def test_qa_cannot_be_forged_by_truthy_strings():
    from scripts.markmap_runtime import valid_preview_report
    qa = {"pre_render_qa_done":True, "timeline_warnings":0, "preview_frames":[{"time":1}],
          "vlm_qa_used":True, "vlm_qa_passed":"false"}
    assert not valid_preview_report(qa)
    assert valid_preview_report({**qa, "vlm_qa_passed":True})
    assert not valid_preview_report({**qa, "vlm_qa_passed":True, "preview_frames":[]})


def test_new_objects_are_content_driven_and_accept_no_markup():
    obj = {"label":"木屋", "anchor":"木屋", "motion":"rise",
           "layers":[["teal","M10 45 L90 45 L90 95 L10 95 Z"],["gold","M0 45 L50 0 L100 45 Z"]]}
    items = [obj, {**obj,"anchor":"屋顶","label":"屋顶","motion":"swing"}]
    raw = {"acts":[{"stage":"object_scene","from":0,"to":6,"props":{"title":"怎么搭建","items":items}}]}
    def compile_scene():
        return sanitize_flat_plan(raw, title="建造", body="", captions=[[0,3,"木屋"],[3,6,"屋顶"]], duration=6, strict=True)
    plan = require_flat_plan(compile_scene(), 6)
    assert [item["at"] for item in plan["shots"][0]["props"]["items"]] == [0,3]
    for bad in ("<svg></svg>", "M0 0 L999 0 Z", "M0 0 L1 2 Z url(abc)"):
        obj["layers"][0][1] = bad
        with pytest.raises(ValueError, match="实物图形"):
            compile_scene()


def test_no_implicit_chart_rotation_for_a_style_preference(monkeypatch):
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    lines = ["海边下雨了", "阳光穿过水滴", "看到了彩虹"]
    caps = [[i*6, i*6+6, text] for i,text in enumerate(lines)]
    authored = {"brief":{"question":"为何有彩虹","point":"光与水滴","thread":"阳光"},
                "beats":[{"start":a,"end":b,"text":text,"headline":text,"layout":"hero"} for a,b,text in caps]}
    monkeypatch.setattr(director, "_call_director_llm",lambda *a,**kw:json.dumps(authored))
    result = director.direct_storyboard(object(), title="雨后",body="".join(lines),captions=caps,
                                       scheme="lanshu",variant="editorial",prompt="多用柱状图")
    assert result["brief"]["thread"] == "阳光"
    assert all(b["layout"] == "hero" and "bars" not in b for b in result["beats"])


def test_render_error_does_not_report_previous_jobs_or_raw_log(tmp_path):
    import sys
    (tmp_path / "output.log").write_text("static frames")
    with pytest.raises(media.RenderError, match="口播时长") as warning:
        media.run_command([sys.executable, "-c", "raise ValueError('video duration differs from narration internal-details')"],
                          tmp_path, 10, "渲染失败")
    assert "internal-details" not in str(warning.value)


def test_adaptive_rules_are_script_and_revision_specific():
    previous = {"previous_plan": {"shots": [{"stage": "process_map"}] * 3},
                "feedback": "上次文字太多，像PPT"}
    rules = director._flat_direction_rules("新店开张当天地铁通车，比较前后客流", [], previous)
    assert any("因果" in x for x in rules)
    assert any("上版过半" in x for x in rules)
    assert any("对照" in x for x in rules)
    other = director._flat_direction_rules("", [[0, 2, "小林拿起账单，扣除免赔额"]], None)
    assert len(other) == 2 and any("动作" in x for x in other) and any("计算条件" in x for x in other)
    assert not director._flat_direction_rules("晴空万里", [], None)


def test_director_keeps_first_character_at_precise_boundary(monkeypatch):
    caps = [[0, 3.1278, "新店开张，"], [3.1278, 6, "地铁通车。"]]
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    def respond(*_, user_payload, **kw):
        req = json.loads(user_payload)
        cut = req["timeline"][1]["from"]
        assert cut == 3.128
        return json.dumps({"acts": [
            {"from": a, "to": b, "stage": "process_map", "props": {
                "title": "观察", "mode": "steps", "items": [{"label": w, "anchor": w} for w in words]}}
            for a, b, words in [(0, cut, ["新店", "开张"]), (cut, 6, ["地铁", "通车"])]
        ]})
    monkeypatch.setattr(director, "_call_director_llm", respond)
    plan = director.direct_flat_storyboard(object(), title="观察", body="", captions=caps, duration=6)
    assert plan["shots"][1]["props"]["items"][0]["at"] == 0


def test_director_large_response_is_not_empty():
    import httpx
    from backend.app.worker import model_body, ModelResponseError
    def response(text, finish='stop'):
        return httpx.Response(200, json={'choices':[{'message':{'content':text}, 'finish_reason':finish}]})
    raw = json.dumps({'acts': [{'geometry': 'x'*22000}]})
    with pytest.raises(ModelResponseError):
        model_body(response(raw))
    assert director._director_text(response(raw), 'astra') == raw
    for text, reason, expected in [(None,'stop','空正文'), (raw,'length','截断'), ('x'*200001,'stop','20万')]:
        with pytest.raises(ValueError, match=expected):
            director._director_text(response(text, reason),'astra')


def test_motion_is_scoped_reusable_and_reversible(monkeypatch):
    from backend.app.db import database, Record
    from backend.app.flat_learning import lesson_from_plan, recall
    from scripts.flat_runtime import check_motion_track
    track = [[0,0,0,0],[900,3,2,9],[1400,0,0,0]]
    for bad in [[], [[0,0,0,0],[100,0,0,80]], [[0,0,0,0],[100,"js",0,0]], track[::-1]]:
        with pytest.raises(ValueError):
            check_motion_track(bad)
    engine, Session = database(':memory:')
    app = SimpleNamespace(state=SimpleNamespace(Session=Session))
    monkeypatch.setattr(director,'llm_director_ready',lambda _:True)
    def respond(*_,user_payload,**kwargs):
        req = json.loads(user_payload)
        item = dict(label='木屋',anchor='木屋',motion='rise',layers=[
            ['teal','M10 45 L90 45 L90 95 L10 95 Z'],['gold','M0 45 L50 0 L100 45 Z']])
        move = {'track_id':'m0'} if req['motion_library'] else {'track':track}
        return json.dumps({'acts':[{'from':0,'to':6,'stage':'object_scene','props':{
            'title':'木屋','items':[{**item,**move},{**item,'anchor':'屋顶'}]}}]})
    monkeypatch.setattr(director,'_call_director_llm',respond)
    def plan(draft):
        return director.direct_flat_storyboard(app,title='木屋',body='打开木屋',captions=[[0,3,'木屋'],[3,6,'屋顶']],
                                               duration=6,requester='a',draft_id=draft)
    first = plan('one')
    lesson = lesson_from_plan(first)
    assert '木屋' not in str(lesson)
    with Session() as db:
        row = Record(kind=media.KIND,payload=dict(requested_by='a',draft_id='one',status='ready',
                                                  scheme='flat',flat_lesson=lesson))
        db.add(row)
        db.commit()
        rules = first['direction_rules']
        assert not recall(db,'a','two',rules)
        row.payload = {**row.payload,'status':'attached'}
        db.commit()
        assert not recall(db,'b','two',rules)
        assert not recall(db,'a','one',rules)
        assert not recall(db,'a','two',['对照：保持一致'])
        assert plan('two')['learning_stats'] == {'references':1,'reused':1}
        row.payload = {**row.payload,'learning_disabled':True}
        db.commit()
        assert not recall(db,'a','two',rules)
    engine.dispose()


def test_truncated_plan_corrects_only_once(monkeypatch):
    attempts = []
    def reply(*args, **kwargs):
        attempts.append(kwargs['max_tokens'])
        raise director.TruncatedPlan("截断")
    monkeypatch.setattr(director, "_call_director_llm", reply)
    with pytest.raises(director.TruncatedPlan):
        director._request_validated_plan(None, validate=dict, system_prompt="test", max_tokens=12000)
    assert attempts == [12000, 16000]


def test_vector_normalization_and_bounded_patch(monkeypatch):
    import json
    from backend.app import video_director as vd
    from scripts.flat_runtime import normalize_layer
    assert normalize_layer(["ink","m1 2 h50 v3.5 l-5 0 z"])[1] == "M1 2 L51 2 L51 5.5 L46 5.5 Z"
    for path in ("M0 0 L1000 0", "M0 0 l-1 0", "M0 0Z", "M0 0 L1 2<script>", "M0 0"+"L2 3"*130):
        with pytest.raises(ValueError):
            normalize_layer(["ink",path])
    obj = dict(label="信封", layers=[["ink","M0 0H10V10Z"],["sky","M0 0L999 0"]])
    plan = dict(acts=[dict(stage="object_scene", props=dict(items=[
        obj,dict(layers=[["gold","M0 0L1 2Z"]]*2)]))])
    calls = []
    def mock(_, **kw):
        calls.append(kw)
        if len(calls)==1:
            return json.dumps(plan)
        problem, = json.loads(kw["user_payload"])
        assert problem["id"] == "第1幕第1物件第2层"
        return json.dumps({problem["id"]:["sky","M0 0L99 0Z"]})
    monkeypatch.setattr(vd, "_call_director_llm", mock)
    result = vd._request_validated_plan(None, validate=lambda x:x, system_prompt="", repair_layers=True)
    assert len(calls)==2
    assert result["acts"][0]["props"]["items"][0]["layers"][1][1]=="M0 0 L99 0 Z"


def test_component_identity_and_parts(monkeypatch):
    from copy import deepcopy
    from backend.app.flat_learning import lesson_from_plan
    from scripts.flat_runtime import check_component
    part = dict(layers=[1],pivot=[40,60],track=[[0,0,0,0],[600,1,2,3]])
    hero = dict(label='客户',anchor='客户',motion='rise',save_as='hero',
                layers=[['ink','M20 20H70V80Z'],['gold','M30 30H60V70Z']],
                parts=[part,dict(part,layers=[2],pivot=[60,40])],position=[500,480,280],link_to=2)
    prop = dict(label='单据',anchor='单据',motion='slide',position=[1200,600,180],layers=hero['layers'])
    repeat = dict(label='客户',anchor='客户',motion='rise',use='hero')
    raw = dict(acts=[{'from':a,'to':a+6,'stage':'object_scene','props':dict(title='拿好单据',items=[h,prop])}
                     for a,h in [(0,hero),(6,repeat)]])
    monkeypatch.setattr(director,'llm_director_ready',lambda _:True)
    monkeypatch.setattr(director,'_call_director_llm',lambda *a,**k:json.dumps(raw))
    plan = director.direct_flat_storyboard(None,title='客户',body='客户单据客户单据',
        captions=[[0,3,'客户'],[3,6,'单据'],[6,9,'客户'],[9,12,'单据']],duration=12)
    first,second = [s['props']['items'][0] for s in plan['shots']]
    assert second['layers']==first['layers'] and second['parts']==first['parts']
    assert second['parts'] is not first['parts']
    lesson = lesson_from_plan(plan)
    assert len(lesson['components'])==1 and '客户' not in str(lesson)
    for bad in [dict(part,layers=[1]),dict(part,layers=[3]),dict(part,pivot=[0,101])]:
        with pytest.raises(ValueError):
            check_component(dict(hero,parts=[part,bad]))
    broken = deepcopy(plan)
    broken['shots'][0]['props']['items'][0]['link_to']=1
    with pytest.raises(ValueError,match='连线'):
        require_flat_plan(broken,12)


def test_parts_fit_remaining_speech_without_losing_poses():
    from scripts.flat_runtime import _sync_process
    track = [[0,0,0,0],[100,1,2,0],[3900,3,4,5],[4000,4,5,6]]
    props = dict(items=[dict(anchor="问",parts=[dict(track=track)])])
    out = _sync_process(props, [[2,3,"问"]],0,3)
    assert out["items"][0]["parts"][0]["track"] == [
        [0,0,0,0],[100,1,2,0],[900,3,4,5],[1000,4,5,6]]
    assert track[-1][0]==4000
    with pytest.raises(ValueError,match="仅剩"):
        _sync_process(props, [[2.8,3,"问"]],0,3)


def test_only_complete_flat_act_boundaries_are_recoverable():
    bad = '{"acts":[{"from":0,"props":{"items":[]},{"from":4,"props":{"items":[]}}'
    assert [a['from'] for a in director._recover_flat_boundaries(bad)['acts']] == [0,4]
    assert director._recover_flat_boundaries(bad[:-3]) is None
    assert director._recover_flat_boundaries(bad+'<script>') is None


def test_new_flat_jobs_reject_demo_sets_and_map_only_scripts():
    for stage in ('service_window','money_table','lecture_hall','notice_board','night_desk','process_map'):
        with pytest.raises(ValueError):
            director.validate_flat_creation(dict(duration=8,shots=[{'stage':stage,'from':0,'to':8}]),'核对记录')
    director.validate_flat_creation(dict(duration=8,shots=[
        {'stage':'object_scene','from':0,'to':5},{'stage':'process_map','from':5,'to':8}]),'核对记录')


def test_flat_director_prompt_includes_brief_and_recovers_missing_brief_with_layer_repair(monkeypatch):
    """Regression for Claude omitting brief when final JSON template lacked brief + _repair_layers burning retry."""
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    caps = [
        [0, 5, "脸皮薄不想硬推销，"],
        [5, 10, "先把客户常问的问题写清楚，"],
        [10, 15, "再把保单核对清单发出去，"],
        [15, 20, "愿意聊的人自然会主动找你。"],
    ]
    body = "".join(c[2] for c in caps)
    calls = []

    def respond(*_, system_prompt, user_payload, **kw):
        calls.append((system_prompt, user_payload))
        if len(calls) == 1:
            # Verify final JSON template explicitly includes "brief" so strict schema models like Claude emit it directly
            assert '"brief":{"question":' in system_prompt
            assert '格式 {"brief":' in system_prompt
            # Simulate a model that still omitted brief AND emitted 1 out-of-bounds SVG layer
            return json.dumps({
                "title": "脸皮薄，保险客户去哪找",
                "acts": [
                    {
                        "from": 0, "to": 10, "stage": "object_scene",
                        "props": {
                            "title": "先写清问题",
                            "items": [
                                {"label": "问题清单", "anchor": "脸皮薄", "motion": "rise",
                                 "layers": [["ink", "M10 10 L90 10 L90 90 L10 90 Z"], ["gold", "M10 20 L999 20 Z"]]},
                                {"label": "问答笔记", "anchor": "常问的问题", "motion": "slide",
                                 "layers": [["teal", "M20 20 L80 20 L80 80 L20 80 Z"], ["white", "M30 35 L70 35 Z"]]},
                            ],
                        },
                    },
                    {
                        "from": 10, "to": 20, "stage": "object_scene",
                        "props": {
                            "title": "发出清单吸引咨询",
                            "items": [
                                {"label": "核对清单", "anchor": "核对清单", "motion": "rise",
                                 "layers": [["ink", "M15 15 L85 15 L85 85 L15 85 Z"], ["gold", "M25 30 L75 30 Z"]]},
                                {"label": "主动咨询", "anchor": "主动找你", "motion": "pulse",
                                 "layers": [["sky", "M20 20 L80 20 L80 70 L20 70 Z"], ["coral", "M35 35 L65 55 Z"]]},
                            ],
                        },
                    },
                ],
            }, ensure_ascii=False)
        if "补全 JSON 顶层的 brief" in system_prompt:
            return json.dumps({
                "question": "脸皮薄不愿硬推销怎么获客",
                "point": "用清晰问题清单替代硬推销，让有意向客户主动咨询",
                "thread": "一份问答清单流转成客户主动联系",
            }, ensure_ascii=False)
        if "仅修复以下错误图层" in system_prompt:
            probs = json.loads(user_payload)
            return json.dumps({p["id"]: ["gold", "M10 20 L90 20 Z"] for p in probs}, ensure_ascii=False)
        raise AssertionError(f"Unexpected extra director call: {system_prompt[:80]}")

    monkeypatch.setattr(director, "_call_director_llm", respond)
    plan = director.direct_flat_storyboard(
        object(), title="脸皮薄，保险客户去哪找", body=body, captions=caps, duration=20.0,
    )
    assert len(calls) == 3  # 1 initial plan + 1 tiny brief completion + 1 targeted SVG layer repair (no wasted full redraw!)
    assert plan["brief"]["question"] == "脸皮薄不愿硬推销怎么获客"
    assert plan["shots"][0]["props"]["items"][0]["layers"][1][1] == "M10 20 L90 20 Z"


def test_storyboard_prompts_include_brief_in_final_schema_and_accept_top_level_fields(monkeypatch):
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    caps = [[0, 6, "先把基础保障配齐，"], [6, 12, "再看保费和条款细节，"], [12, 18, "最后核对健康告知。"]]
    seen_prompts = []

    def respond(*_, system_prompt, **kw):
        seen_prompts.append(system_prompt)
        # Model placed question/point/thread directly at top-level; _content_brief accepts cleanly
        return json.dumps({
            "question": "家庭保障先买什么",
            "point": "先基础保障再看条款与健康告知",
            "thread": "三步核对清单",
            "beats": [
                {"start": a, "end": b, "text": t, "headline": t[:6], "layout": "hero",
                 "stage_skin": "desk", "action": "flip_card", "actor_mood": "nod"}
                for a, b, t in caps
            ],
        }, ensure_ascii=False)

    monkeypatch.setattr(director, "_call_director_llm", respond)
    for scheme, variant in (("pixel", "arcade"), ("lanshu", "editorial")):
        res = director.direct_storyboard(
            object(), title="保障顺序", body="".join(c[2] for c in caps),
            captions=caps, scheme=scheme, variant=variant,
        )
        assert res["brief"]["thread"] == "三步核对清单"
    assert all('{"brief":{"question":' in p for p in seen_prompts)


def test_pixel_object_scene_normalizes_fall_track_parts_and_prompt_rules(monkeypatch):
    """Regression for 《爸妈摔一跤，哪张保单能赔》 failing on track bounds/floats/parts+track overlap."""
    from scripts.flat_runtime import check_motion_track

    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    caps = [
        [0.0, 6.0, "爸妈在家摔一跤住院了，到底哪张保单能赔？"],
        [6.0, 13.0, "先看意外险报不报门诊急诊，再核对百万医疗险免赔额。"],
        [13.0, 20.0, "两张保单责任分开算，理赔材料提前留好。"],
    ]
    body = "".join(c[2] for c in caps)
    seen_prompts = []

    def respond(*_, system_prompt, user_payload, **kw):
        seen_prompts.append(system_prompt)
        if "仅修复以下错误图层" in system_prompt:
            probs = json.loads(user_payload)
            return json.dumps({p["id"]: ["gold", "M20 20 L80 20 L80 80 L20 80 Z"] for p in probs}, ensure_ascii=False)
        return json.dumps({
            "brief": {
                "question": "爸妈摔倒后哪张保单能理赔",
                "point": "意外险保门急诊，百万医疗险覆盖大额住院",
                "thread": "摔倒理赔核对两张保单",
            },
            "chapters": [{"title": "摔倒赔哪张", "start": 0.0}],
            "beats": [
                {
                    "start": 0.0, "end": 6.0, "layout": "hero",
                    "stage_skin": "night_street",  # cross-variant slip on arcade -> auto-mapped into arcade pool
                    "action": "wave", "actor_mood": "wave",
                    "headline": "爸妈摔一跤赔哪张", "subline": "先分清两张保单",
                    "keywords": ["摔一跤", "保单"], "cue": "摔一跤",
                    "text": caps[0][2],
                },
                {
                    "start": 6.0, "end": 13.0, "layout": "object_scene",
                    "stage_skin": "desk", "action": "present_object", "actor_mood": "point",
                    "headline": "意外险与医疗险分工", "subline": "门诊看意外住院看医疗",
                    "keywords": ["意外险", "百万医疗险"], "cue": "意外险",
                    "text": caps[1][2],
                    "objects": [
                        {
                            "label": "老人摔倒意外险保单",  # 9 chars
                            "anchor": "意外险",
                            "motion": "Swing ",
                            "layers": [
                                ["ink", "M20 20 L80 20 L80 80 L20 80 Z"],
                                ["gold", "M20 20 L999 20 Z"],  # triggers _repair_layers
                            ],
                            # Float values, missing [0,0,0,0], >15 dx/dy, >35° rotation, >6 frames, <100ms step
                            "track": [
                                [50.0, 22.4, -19.8, 65.0],
                                [90, 25, -20, 72],
                                [300, 18, -10, 45],
                                [600, 10, -5, 25],
                                [900, 5, -2, 12],
                                [1200, 2, 0, 5],
                                [1500, 0, 0, 0],
                            ],
                        },
                        {
                            "label": "百万医疗险免赔额超长标签",  # >10 chars -> cleanly trimmed
                            "anchor": "百万医疗险",
                            "motion": "rise",
                            "layers": [
                                ["teal", "M15 25 L85 25 L85 85 L15 85 Z"],
                                ["white", "M25 40 L75 40 Z"],
                            ],
                            # Both parts (with extra "name" key & float pivot) and redundant track present
                            "parts": [
                                {
                                    "name": "lid",
                                    "layers": [2.0],
                                    "pivot": [50.0, 40.4],
                                    "track": [[0, 0, 0, 0], [800.0, 0, -24.0, -50.0]],
                                }
                            ],
                            "track": [[0, 0, 0, 0], [700, 5, 5, 10]],
                            "link_to": 2,  # invalid self-link -> cleanly dropped
                        },
                    ],
                },
                {
                    "start": 13.0, "end": 20.0, "layout": "summary",
                    "stage_skin": "city", "action": "seal_policy", "actor_mood": "nod",
                    "headline": "留好材料分开理赔", "subline": "两张保单互补",
                    "keywords": ["理赔材料"], "cue": "理赔材料",
                    "takeaways": ["急诊先看意外险", "大额住院看医疗险"],
                    "text": caps[2][2],
                },
            ],
        }, ensure_ascii=False)

    monkeypatch.setattr(director, "_call_director_llm", respond)
    res = director.direct_storyboard(
        object(), title="爸妈摔一跤，哪张保单能赔", body=body, captions=caps,
        scheme="pixel", variant="arcade", audio_duration=20.0,
    )
    # Prompt now explicitly carries full track & mutual-exclusion bounds
    assert "[-15,15]" in seen_prompts[0] and "[-35,35]" in seen_prompts[0] and "互斥" in seen_prompts[0]
    assert res["beats"][0]["stage_skin"] != "night_street"
    obj_beat = next(b for b in res["beats"] if b["layout"] == "object_scene")
    o1, o2 = obj_beat["objects"]
    assert check_motion_track(o1["track"]) == o1["track"]
    assert o1["track"][0] == [0, 0, 0, 0]
    assert len(o1["track"]) <= 6
    assert "parts" in o2 and "track" not in o2
    assert check_motion_track(o2["parts"][0]["track"]) == o2["parts"][0]["track"]
    assert len(o2["label"]) <= 10
    assert "link_to" not in o2

    # Malicious non-numeric track values MUST still be rejected by strict validation
    bad_track = [[0, 0, 0, 0], [500, "js", 0, 0]]
    assert director._normalize_motion_track_safe(bad_track) is bad_track


def test_repair_layers_does_not_burn_full_plan_retry_budget(monkeypatch):
    """When _repair_layers fixes an SVG path on attempt 0 and another check fails, attempt 1 MUST still run."""
    calls = []
    bad_obj = {"label": "保单", "layers": [["ink", "M10 10 L90 10 Z"], ["gold", "M0 0 L999 0 Z"]]}
    good_obj = {"label": "清单", "layers": [["teal", "M10 10 L90 10 Z"], ["white", "M20 20 L80 20 Z"]]}

    def mock_llm(_, *, system_prompt, user_payload='', **kw):
        calls.append(system_prompt[:30])
        if "仅修复以下错误图层" in system_prompt:
            probs = json.loads(user_payload)
            return json.dumps({p["id"]: ["gold", "M10 20 L80 20 Z"] for p in probs}, ensure_ascii=False)
        if len(calls) == 1:
            return json.dumps({"acts": [{"stage": "object_scene", "props": {"items": [bad_obj, good_obj]}}], "flag": "bad"})
        return json.dumps({"acts": [{"stage": "object_scene", "props": {"items": [good_obj, good_obj]}}], "flag": "ok"})

    def validate(parsed, attempt=0):
        if parsed.get("flag") != "ok":
            raise ValueError("需要补全其他字段")
        return parsed

    monkeypatch.setattr(director, "_call_director_llm", mock_llm)
    out = director._request_validated_plan(None, validate=validate, system_prompt="sys", repair_layers=True)
    assert out["flag"] == "ok"
    assert len(calls) == 3  # attempt 0 plan + targeted layer repair + real attempt 1 retry


def test_flat_normalizes_colliding_positions_and_fits_long_top_level_track(monkeypatch):
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    caps = [[0.0, 4.0, "先看医疗险额度，"], [4.0, 6.0, "再看免赔额比例。"]]
    raw = {
        "brief": {"question": "怎么看免赔额", "point": "看额度和比例", "thread": "医疗险保单"},
        "acts": [{
            "from": 0.0, "to": 6.0, "stage": "object_scene",
            "props": {
                "title": "看清免赔额",
                "items": [
                    {
                        "label": "医疗保单", "anchor": "医疗险", "motion": "rise",
                        "position": [500.0, 520.0, 280.0],
                        "layers": [["ink", "M15 15 L85 15 L85 85 L15 85 Z"], ["gold", "M25 35 L75 35 Z"]],
                        "track": [[0, 0, 0, 0], [3800, 10, -8, 20]],
                    },
                    {
                        "label": "免赔比例", "anchor": "免赔额", "motion": "pulse",
                        "kind": "meter", "total": 5.0, "filled": 3.0,
                        "position": [515.0, 520.0, 280.0],  # overlaps item 1 horizontally -> auto-spread
                    },
                ],
            },
        }],
    }
    monkeypatch.setattr(director, "_call_director_llm", lambda *a, **k: json.dumps(raw, ensure_ascii=False))
    plan = director.direct_flat_storyboard(
        object(), title="医疗险免赔额", body="先看医疗险额度，再看免赔额比例。", captions=caps, duration=6.0,
    )
    items = plan["shots"][0]["props"]["items"]
    assert abs(items[1]["position"][0] - items[0]["position"][0]) >= (items[0]["position"][2] + items[1]["position"][2]) / 2 + 24
    assert items[0]["track"][-1][0] <= 6000


def test_long_12_minute_video_auto_windows_for_pixel_and_flat(monkeypatch):
    """Videos of arbitrary length (e.g. 12 min = 720s) auto-window cleanly without 56-beat wall or truncation."""
    monkeypatch.setattr(director, "llm_director_ready", lambda _: True)
    # 144 captions x 5s = 720s (12 minutes)
    caps = [[float(i * 5), float((i + 1) * 5), f"第{i + 1}段讲解保单核心要点。"] for i in range(144)]
    body = "".join(c[2] for c in caps)

    # 1) Pixel 12-min windowed direction
    pixel_windows = []

    def respond_pixel(*_, user_payload, **kw):
        req = json.loads(user_payload)
        pixel_windows.append(round(float(req["total_duration"]), 1))
        w_caps = req["captions"]
        beats = []
        for idx, c in enumerate(w_caps):
            if idx == 1:
                beats.append({
                    "start": c["start"], "end": c["end"], "layout": "object_scene",
                    "stage_skin": "desk", "action": "present_object", "actor_mood": "point",
                    "headline": f"核心拆解{idx}", "subline": "按原句绘制",
                    "keywords": ["保单"], "cue": "保单", "text": c["text"],
                    "objects": [
                        {"label": "保单要点", "anchor": "讲解", "motion": "rise",
                         "layers": [["ink", "M20 20 L80 20 L80 80 L20 80 Z"], ["gold", "M30 40 L70 40 Z"]]},
                        {"label": "核心条款", "anchor": "要点", "motion": "pulse",
                         "layers": [["teal", "M25 25 L75 25 L75 75 L25 75 Z"], ["white", "M35 45 L65 45 Z"]]},
                    ],
                })
            else:
                beats.append({
                    "start": c["start"], "end": c["end"], "layout": "hero" if idx == 0 else "chalk",
                    "stage_skin": "hongguo_night" if idx % 2 == 0 else "interior",
                    "action": "flip_card", "actor_mood": "nod",
                    "headline": f"第{idx + 1}段要点", "subline": "条理清晰",
                    "flow": ["保单", "核心", "要点"],
                    "keywords": ["保单"], "cue": "保单", "text": c["text"],
                })
        return json.dumps({
            "brief": {"question": "12分钟深度拆解", "point": "逐段核对保单条款", "thread": "一份保单清单"},
            "chapters": [{"title": "条款拆解", "start": 0.0}],
            "beats": beats,
        }, ensure_ascii=False)

    monkeypatch.setattr(director, "_call_director_llm", respond_pixel)
    pixel_plan = director.direct_storyboard(
        object(), title="12分钟保单深度拆解", body=body, captions=caps,
        scheme="pixel", variant="arcade", audio_duration=720.0,
    )
    assert len(pixel_windows) == 4  # 720s split cleanly into 4 x 180s windows
    assert pixel_plan["beats"][0]["start"] == 0.0
    assert abs(pixel_plan["beats"][-1]["end"] - 720.0) <= 0.1
    assert len(pixel_plan["beats"]) == 144  # far above old 56-beat cap!
    assert sum(1 for b in pixel_plan["beats"] if b["layout"] == "object_scene") == 4

    # 2) Flat 12-min windowed direction
    flat_windows = []

    def respond_flat(*_, user_payload, **kw):
        req = json.loads(user_payload)
        flat_windows.append(round(float(req["total_duration"]), 1))
        tl = req["timeline"]
        acts = []
        for idx in range(0, len(tl), 2):
            chunk = tl[idx:idx + 2]
            acts.append({
                "from": chunk[0]["from"], "to": chunk[-1]["to"], "stage": "object_scene",
                "props": {
                    "title": "条款核对",
                    "items": [
                        {"label": "保单条款", "anchor": "讲解", "motion": "rise",
                         "layers": [["ink", "M20 20 L80 20 L80 80 L20 80 Z"], ["gold", "M30 40 L70 40 Z"]]},
                        {"label": "核心要点", "anchor": "要点", "motion": "pulse",
                         "layers": [["teal", "M25 25 L75 25 L75 75 L25 75 Z"], ["white", "M35 45 L65 45 Z"]]},
                    ],
                },
            })
        return json.dumps({
            "brief": {"question": "12分钟平涂拆解", "point": "逐段核对条款", "thread": "保单清单"},
            "theme": "warm_study",
            "chapters": [{"from": 0.0, "title": "条款核对"}],
            "acts": acts,
        }, ensure_ascii=False)

    monkeypatch.setattr(director, "_call_director_llm", respond_flat)
    flat_plan = director.direct_flat_storyboard(
        object(), title="12分钟平涂深度拆解", body=body, captions=caps, duration=720.0,
    )
    assert len(flat_windows) == 4
    assert flat_plan["shots"][0]["from"] == 0.0
    assert abs(flat_plan["shots"][-1]["to"] - 720.0) <= 0.1
    assert flat_plan["duration"] == 720.0

    # 3) Feedback timestamp parser supports >15-minute timestamps without 900s cap
    assert 1095.0 in director.parse_feedback_timestamps("18:15 处把字体放大", duration=1200.0)
