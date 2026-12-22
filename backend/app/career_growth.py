"""Career seniority stages, tiered Boss Manual presets, and internal content-driven growth analysis."""
from __future__ import annotations

from collections import Counter
import copy
import json
import re
from typing import Any

from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from .db import Record, User, live_record, mark_deleted, now
from .demand_analysis import labels as lead_labels
from .integrations.common import client as http_client, config as integration_config
from .security import can_record
from .writer_examples import INDUSTRY_PACKS, build_question_guides

CAREER_STAGE_ORDER: tuple[str, ...] = ('starter', 'novice', 'rising', 'veteran', 'master')

CAREER_STAGES: dict[str, dict[str, Any]] = {
    'starter': {
        'id': 'starter',
        'level': 0,
        'label': '破土萌芽',
        'tagline': '零基础起号 · 姓名与行业极速开局',
        'badge_tone': 'teal',
        'summary': '刚起步或跨行入局，只需填写姓名与所属行业并确认，系统自动加载 2 项核心问题即可生成入门版《老板说明书》。',
        'persona_mode': '破土起步版（2 项核心）',
        'visible_indices': [0, 2],
        'required_indices': [0],
        'new_indices': [0, 2],
        'recommended_optional_indices': [2],
        'min_score': 0,
        'min_approved_drafts': 0,
        'min_practice_actions': 0,
        'requires_boss_manual': False,
        'default_answers': {
            6: '不泄露客户真实隐私，不编造从业年限、转行前职级或成交理赔案例，不承诺保证收益或绝对理赔，不拉踩同行品牌。',
            11: '视频号、抖音、小红书、公众号',
        },
        'question_overrides': {
            0: '你是谁？你的身份标签 + 最想帮哪类人解决什么具体问题（无需年限和历史案例）',
            2: '你主推什么服务或内容方向？（选填，新手可先写免费科普/方案梳理）',
        },
        'guide_overrides': {
            0: {
                'tip': '【破土萌芽版】无需年限和历史案例！写出你的真实身份标签，以及最想帮哪类人解决什么具体问题即可。',
                'example': '专注家庭基础保障的“条款翻译官”，想帮第一次了解保险、怕花冤枉钱的普通上班族和新手家庭把复杂条款讲明白。',
            },
            2: {
                'tip': '选填，确认所属行业后系统会自动生成参考草稿；新手可先写免费科普、条款解读或方案梳理方向。',
                'example': '免费条款大白话科普、家庭基础保障避坑清单与入门方案梳理（先帮客户看懂思路，不强推）。',
            },
        },
        'voice_boundary_rules': [
            '- 当前资历阶段：【Lv.0 破土萌芽（零基础起步）】。',
            '- 口吻定位：采用「真诚同行者 / 条款翻译官 / 一起做功课的朋友」平视视角，用大白话讲清基础科普与避坑要点，不端专家架子。',
            '- 严守边界：严禁自称“深耕多年”“资深大咖”或编造从业年限、历史成交数、理赔案例数；优先用“我帮你把条款/方案拆开看”“做功课先看清这几点”建立真实可信感。',
        ],
    },
    'novice': {
        'id': 'novice',
        'level': 1,
        'label': '初出茅庐',
        'tagline': '行业新人 · 真诚拆解起步',
        'badge_tone': 'emerald',
        'summary': '已迈出内容第一步，解锁「目标客户画像 + 个人说话风格」共 4 项核心设定，用真诚平视口吻建立第一批信任。',
        'persona_mode': '新人拆解版（4 项核心）',
        'visible_indices': [0, 2, 1, 7],
        'required_indices': [0, 1, 7],
        'new_indices': [1, 7],
        'recommended_optional_indices': [2],
        'min_score': 40,
        'min_approved_drafts': 1,
        'min_practice_actions': 0,
        'requires_boss_manual': True,
        'default_answers': {
            6: '不泄露客户真实隐私，不编造从业年限、理赔或成交案例，不承诺保证收益或绝对理赔，不拉踩同行品牌。',
            11: '视频号、抖音、小红书、公众号',
        },
        'question_overrides': {
            0: '你是谁？你的身份标签 + 最想帮哪类人解决什么具体问题（无需年限和历史案例）',
            2: '你主推什么服务或内容方向？（选填，新手可先写免费科普/方案梳理）',
            7: '你平时说话什么风格？给两三句像跟朋友聊天一样的原话',
        },
        'guide_overrides': {
            0: {
                'tip': '【初出茅庐版】不用写年限和做了多少单！写清「你的身份标签 + 最想帮哪类人避什么坑」即可，真诚平视最容易赢得新人期的第一批信任。',
                'example': '刚深耕家庭保障的“条款翻译官”，专注帮同样怕踩坑的新手爸妈和普通上班族，把百万医疗、重疾险条款讲成一听就懂的大白话。',
            },
            1: {
                'tip': '挑一类你最熟悉、最有共鸣的人群（比如宝妈、刚工作的年轻人、给父母买保险的子女），写清他们最头疼的一件事。',
                'example': '25–38 岁第一次研究家庭保险的新手爸妈或上班族，最怕看不懂专业术语、被推销员牵着走花冤枉钱。',
            },
            2: {
                'tip': '新手期选填；可以先写你目前能提供的入门服务（如免费条款解读、家庭风险清单梳理、主流产品横向对比）。',
                'example': '免费保单条款翻译、新手家庭保障避坑梳理与主流产品横向对比（按家庭真实预算量身搭配，不强推）。',
            },
            7: {
                'tip': '保持真诚、耐心、不装专家的「同行者」语气，写 2–3 句你平时真实会说出口的话。',
                'example': '真诚、接地气、像懂行的朋友一起做功课。原话：“其实我刚开始研究条款的时候也一脸懵，今天用大白话帮你拆明白。”“没写进合同的承诺，咱们一律别轻信。”',
            },
        },
        'voice_boundary_rules': [
            '- 当前资历阶段：【Lv.1 初出茅庐（行业新人）】。',
            '- 口吻定位：采用「真诚同行者 / 条款翻译官 / 避坑功课整理者」平视视角，把复杂专业问题拆成大白话，不端专家架子。',
            '- 严守边界：严禁自称“深耕多年”“资深大咖”或编造未核实的从业年限、历史成交数、理赔案例数；优先用“我帮你把条款/方案拆开看”“做功课一定要核对这三点”建立专业信任。',
        ],
    },
    'rising': {
        'id': 'rising',
        'level': 2,
        'label': '渐入佳境',
        'tagline': '成长期 · 已有真实答疑沉淀',
        'badge_tone': 'blue',
        'summary': '已积累一批真实客户咨询与内容产出，解锁「客户高频问题 + 合规红线 + 发布平台」共 7 项进阶设定。',
        'persona_mode': '成长进阶版（7 项进阶）',
        'visible_indices': [0, 2, 1, 7, 4, 6, 11],
        'required_indices': [0, 2, 1, 7, 4, 6],
        'new_indices': [4, 6, 11],
        'recommended_optional_indices': [11],
        'min_score': 100,
        'min_approved_drafts': 3,
        'min_practice_actions': 0,
        'requires_boss_manual': True,
        'default_answers': {
            6: '不泄露客户真实隐私，不编造未核实的案例与收益承诺，不拉踩同行品牌；坚持按条款与实际需求给建议。',
            11: '视频号、抖音、小红书、公众号',
        },
        'question_overrides': {
            0: '你是谁？身份定位 + 擅长解决的典型场景或已沉淀的实战方向',
            4: '客户最常问你的 3–5 个高频问题是什么？（支持从选题库热门评论补充）',
            6: '有没有不能讲的话题或不做业务？（合规红线与禁区）',
        },
        'guide_overrides': {
            0: {
                'tip': '【渐入佳境版】重点突出你的清晰定位 + 已经跑通的典型服务场景或内容专长，不必夸大年限，重在体现“做过、懂门道”。',
                'example': '专注普通家庭与带病体核保规划的保险顾问，日常持续拆解主流产品条款，已帮几十组家庭理清过保单缺口与避坑清单。',
            },
            1: {
                'tip': '结合你近期实际聊过的客户或评论区咨询人群，写清他们的年龄、家庭角色与最迫切的痛点。',
                'example': '28–42 岁关注家庭风险的年轻父母与职场主力，最纠结预算有限怎么搭配、体检有小毛病怕被拒保。',
            },
            2: {
                'tip': '写明你当前主打的服务或产品组合及常规预算区间，让内容能自然承接咨询。',
                'example': '家庭基础保障方案定制、保单体检与带病体核保预审；主力家庭年缴预算 5000–18000 元。',
            },
            4: {
                'tip': '可点击「从选题库热门评论一键填入」，结合你近期接到的真实咨询列出 3–5 个高频疑问。',
                'example': '预算 5000 元一家三口怎么买？百万医疗和惠民保有什么区别？体检查出结节还能不能买？给父母买防癌险还是医疗险？',
            },
            6: {
                'tip': '写明你的内容禁区、合规底线以及不做的业务范围，系统会同步用于合规把关。',
                'example': '不泄露客户真实隐私，不编造未核实的案例与收益承诺，不拉踩同行品牌；坚持按条款与实际需求给建议。',
            },
            7: {
                'tip': '保持清晰、务实、重逻辑的顾问口吻，附上 2–3 句你回复客户时常用的原话。',
                'example': '条理清晰、直击重点、不兜圈子。原话：“先盘清你家现有保单和最怕的风险，再决定花多少钱。”“同一笔预算，顺序配对了保障能差出一倍。”',
            },
            11: {
                'tip': '写明你重点经营的内容平台，标注最核心的获客主阵地。',
                'example': '主要发视频号、抖音、小红书和公众号，其中视频号和小红书最重要。',
            },
        },
        'voice_boundary_rules': [
            '- 当前资历阶段：【Lv.2 渐入佳境（成长期实战者）】。',
            '- 口吻定位：采用「务实顾问 + 方法论拆解者」口吻，善用结构化步骤、常见误区对比与真实高频问题切入。',
            '- 严守边界：只引用真实沉淀的内容与可核验资质，不虚构夸大的服务年限或成交量；结尾自然引导读者核对自身情况或咨询梳理。',
        ],
    },
    'veteran': {
        'id': 'veteran',
        'level': 3,
        'label': '久经打拼',
        'tagline': '实战老手 · 案例与立场鲜明',
        'badge_tone': 'amber',
        'summary': '深耕行业多年或实战沉淀扎实，解锁「真实信任背书 + 鲜明行业立场」共 9 项实战设定，打造高信任成交。',
        'persona_mode': '实战老手版（9 项实战）',
        'visible_indices': [0, 2, 1, 7, 4, 6, 11, 3, 5],
        'required_indices': [0, 2, 1, 7, 4, 6, 3],
        'new_indices': [3, 5],
        'recommended_optional_indices': [5],
        'min_score': 300,
        'min_approved_drafts': 10,
        'min_practice_actions': 3,
        'requires_boss_manual': True,
        'default_answers': {
            11: '视频号、抖音、小红书、公众号',
        },
        'question_overrides': {},
        'guide_overrides': {
            0: {
                'tip': '【久经打拼版】用一句话亮出你的从业年限、核心身份与可核验的实战体量，一眼建立专业信任。',
                'example': '深耕家庭保障与理赔协助 8 年的资深保险经纪人，累计为 500+ 户家庭做过保单架构规划与实战理赔跟进。',
            },
            3: {
                'tip': '【本阶核心解锁】填 2–3 条硬核背书（真实协助理赔案例、复购转介绍率、合作保司库或专业资质）。',
                'example': '1. 持证从业 8 年；2. 累计协助客户落地 40+ 起医疗与重疾理赔；3. 老客户转介绍占比超 45%。',
            },
            5: {
                'tip': '【本阶解锁】亮出你在一线最看不惯的行业误导话术，形成有记忆点的专业反差立场。',
                'example': '最看不惯“只推高佣金捆绑险”“回避免责和等待期”“诱导客户隐瞒健康告知”这类埋雷做法。',
            },
        },
        'voice_boundary_rules': [
            '- 当前资历阶段：【Lv.3 久经打拼（资深实战老手）】。',
            '- 口吻定位：自信干练、直击本质、有明确专业判断与一线视角；善用“对比拆账”“一针见血指避坑点”“站在客户立场算总账”建立权威信任。',
            '- 严守边界：所有年限、案例、理赔与资质数据仍须严格来自《老板说明书》与已核验知识库，绝不凭空编造新数字。',
        ],
    },
    'master': {
        'id': 'master',
        'level': 4,
        'label': '独当一面',
        'tagline': '行业标杆 · 个人专家 IP',
        'badge_tone': 'violet',
        'summary': '具备深度方法论、强个人风格印记与高客单影响力，解锁「个人金句 + 称呼边界 + 口播字数节奏」全量 12 问专家 IP 体系。',
        'persona_mode': '旗舰专家版（全量 12 问 IP）',
        'visible_indices': [0, 2, 1, 7, 4, 6, 11, 3, 5, 8, 9, 10],
        'required_indices': [0, 2, 1, 7, 4, 6, 3, 5],
        'new_indices': [8, 9, 10],
        'recommended_optional_indices': [8, 9, 10],
        'min_score': 700,
        'min_approved_drafts': 25,
        'min_practice_actions': 8,
        'requires_boss_manual': True,
        'default_answers': {
            11: '视频号、抖音、小红书、公众号',
        },
        'question_overrides': {
            0: '你是谁？核心头衔、深耕年限、代表性战绩与行业标杆定位',
            3: '观众凭什么信你？核心权威背书（代表案例、理赔/交付记录、荣誉资质或团队规模）',
            5: '你最鲜明的行业洞察与反共识立场是什么？',
            8: '你的个人记忆点（固定金句、口头禅或品牌签名）',
        },
        'guide_overrides': {
            0: {
                'tip': '【独当一面版】凝练你的核心行业标签、多年代表战绩与不可替代的价值定位，打造高辨识度专家 IP。',
                'example': '从业 12 年的家庭资产与风险架构主理人，带领专业经纪团队累计服务 1500+ 中高净值及企业主家庭，专注全周期保障与理赔护航。',
            },
            3: {
                'tip': '列出最能代表专业壁垒的 3 项硬核事实（大额理赔实录、长期续保/转介绍口碑、行业专业认证或独创配置框架）。',
                'example': '1. 12 年一线实战与团队管理经验；2. 累计协助理赔金额破千万（按实填写）；3. 独创「家庭四象限风险隔离配置法」服务千余家庭。',
            },
            5: {
                'tip': '输出你的高维专业判断：指出行业普遍认知误区，给出更本质的底层决策标准。',
                'example': '反对把保险当成单品比价游戏，更反对脱离家庭现金流与法律架构盲目买高保费储蓄险。',
            },
            8: {
                'tip': '【旗舰解锁】固定一句有传播力的个人金句或片尾落款，让老粉一听就能认出你。',
                'example': '固定结尾：“保险买的是出事那天的确定性，把底层逻辑想透，再签字不迟。”',
            },
            9: {
                'tip': '【旗舰解锁】明确你习惯怎么称呼观众，以及绝对禁用的称呼边界。',
                'example': '平时称呼“你”或“各位朋友”；反感且禁用“家人们”“宝子们”等推销感重的称呼。',
            },
            10: {
                'tip': '【旗舰解锁】选填；默认留空不限制口播字数，如需固定节奏可填写 1–10000 的正整数。',
                'example': '650',
            },
        },
        'voice_boundary_rules': [
            '- 当前资历阶段：【Lv.4 独当一面（行业标杆专家 IP）】。',
            '- 口吻定位：沉稳笃定、有顶层框架感与鲜明个人金句印记；擅长从现象穿透底层逻辑，给出清晰决策标准与高信赖度专业背书。',
            '- 严守边界：严守合规底线，所有战绩、数据、案例均以《老板说明书》及知识库已核验记录为准，不夸大、不违规承诺。',
        ],
    },
}


class SetCareerStageInput(BaseModel):
    stage: str = Field(min_length=1, max_length=32)
    reason: str = Field(default='', max_length=200)


class AnalyzeGrowthInput(BaseModel):
    use_llm: bool = False
    target_stage: str | None = Field(default=None, max_length=32)


class ApplyUpgradeInput(BaseModel):
    target_stage: str = Field(min_length=1, max_length=32)
    writer_id: str | None = Field(default=None, max_length=100)
    expected_version: int | None = Field(default=None, ge=1)
    answers_patch: dict[str, str] = Field(default_factory=dict)
    regenerate_manual: bool = True


def normalize_career_stage(stage: str | None, *, default: str | None = None) -> str | None:
    raw = str(stage or '').strip().lower()
    if raw == 'sprout':
        raw = 'starter'
    if raw in CAREER_STAGES:
        return raw
    return default


def stage_meta(stage: str | None) -> dict[str, Any]:
    key = normalize_career_stage(stage, default='veteran') or 'veteran'
    return CAREER_STAGES[key]


def stage_index(stage: str | None) -> int:
    key = normalize_career_stage(stage, default='starter') or 'starter'
    return CAREER_STAGE_ORDER.index(key)


def public_stage_list() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for sid in CAREER_STAGE_ORDER:
        cfg = CAREER_STAGES[sid]
        out.append({
            'id': cfg['id'],
            'level': cfg['level'],
            'label': cfg['label'],
            'tagline': cfg['tagline'],
            'badge_tone': cfg['badge_tone'],
            'summary': cfg['summary'],
            'persona_mode': cfg['persona_mode'],
            'visible_indices': list(cfg['visible_indices']),
            'required_indices': list(cfg['required_indices']),
            'new_indices': list(cfg.get('new_indices', [])),
            'recommended_optional_indices': list(cfg['recommended_optional_indices']),
            'min_score': cfg['min_score'],
            'min_approved_drafts': cfg['min_approved_drafts'],
            'min_practice_actions': cfg['min_practice_actions'],
            'default_answers': {str(k): v for k, v in cfg.get('default_answers', {}).items()},
            'question_overrides': {str(k): v for k, v in cfg.get('question_overrides', {}).items()},
        })
    return out


def career_record_id(user_id: str) -> str:
    return f'career-profile-{user_id}'


def get_career_record(db, user_id: str) -> Record | None:
    row = db.get(Record, career_record_id(user_id))
    return row if live_record(row, 'user_career_profile') else None


def reset_career_record(db, user_id: str, actor_id: str) -> None:
    """Soft-delete a user's saved career profile when they deregister their Boss Profile."""
    row = get_career_record(db, user_id)
    if row is not None:
        mark_deleted(row, actor_id)


def is_koubo_route_locked(db, user: User) -> bool:
    """Lock oral route manual override when user chose a stage before Lv.2 (Lv.0 starter / Lv.1 novice)."""
    rec = get_career_record(db, user.id)
    if rec is None:
        return False
    payload = rec.payload or {}
    if not payload.get('chosen', True):
        return False
    stage = normalize_career_stage(payload.get('stage'))
    return bool(stage and CAREER_STAGES[stage]['level'] < 2)


def upsert_career_stage(
    db,
    user: User,
    stage: str,
    *,
    reason: str = '',
    metrics_snapshot: dict | None = None,
    extra: dict[str, Any] | None = None,
) -> Record:
    clean = normalize_career_stage(stage)
    if not clean:
        raise HTTPException(422, '不支持的职业级别，请选择：破土萌芽、初出茅庐、渐入佳境、久经打拼或独当一面')
    ts = now()
    row = get_career_record(db, user.id)
    if row is None:
        payload = {
            'stage': clean,
            'initial_stage': clean,
            'chosen': True,
            'chosen_at': ts,
            'updated_at': ts,
            **(extra or {}),
            'stage_history': [{
                'from_stage': None,
                'to_stage': clean,
                'reason': reason or '登录选择初始职业级别',
                'at': ts,
                'metrics_snapshot': metrics_snapshot or {},
            }],
        }
        row = Record(id=career_record_id(user.id), kind='user_career_profile', ip_id=None, owner_id=user.id, payload=payload)
        db.add(row)
        db.flush()
        return row
    prev_stage = normalize_career_stage((row.payload or {}).get('stage'))
    history = list((row.payload or {}).get('stage_history') or [])
    if prev_stage != clean:
        history.append({
            'from_stage': prev_stage,
            'to_stage': clean,
            'reason': reason or '手动调整职业级别',
            'at': ts,
            'metrics_snapshot': metrics_snapshot or {},
        })
    row.payload = {
        **(row.payload or {}),
        'stage': clean,
        'initial_stage': (row.payload or {}).get('initial_stage') or prev_stage or clean,
        'chosen': True,
        'updated_at': ts,
        **(extra or {}),
        'stage_history': history[-20:],
    }
    row.updated_at = ts
    db.flush()
    return row


def find_user_boss_manual(db, user: User) -> dict[str, Any] | None:
    """Locate the user's own substantive Boss Profile or 老板说明书 knowledge doc."""
    writers = _collect_user_records(db, user, 'writers')
    status_rank = {'active': 3, 'compiled': 2, 'stale': 2, 'draft': 1}
    best_writer: Record | None = None
    best_rank = -1
    for w in writers:
        p = w.payload or {}
        if p.get('status') == 'archived':
            continue
        answers = [str(x or '').strip() for x in (p.get('answers') or [])]
        filled = sum(1 for a in answers if a)
        skill_text = str(p.get('skill_text') or '').strip()
        if not skill_text and filled < 2:
            continue
        rank = status_rank.get(str(p.get('status') or 'draft'), 0) * 100 + filled
        if rank > best_rank:
            best_rank = rank
            best_writer = w

    if best_writer is not None:
        p = best_writer.payload or {}
        return {
            'source_kind': 'writers',
            'id': best_writer.id,
            'name': str(p.get('name') or '老板档案').strip() or '老板档案',
            'status': str(p.get('status') or 'draft'),
            'career_stage': normalize_career_stage(p.get('career_stage')),
            'answers': [str(x or '').strip() for x in (p.get('answers') or [])],
            'skill_text': str(p.get('skill_text') or '').strip(),
            'rules': list(p.get('rules') or []),
        }

    # Fallback: directly uploaded/synced owner-manual doc in Knowledge Base
    kb_rows = _collect_user_records(db, user, 'knowledge')
    for doc in kb_rows:
        p = doc.payload or {}
        is_manual_doc = (
            p.get('category_id') == 'owner-manual'
            or str(p.get('category_path') or '').startswith('1-老板说明书')
        )
        text = str(p.get('text') or '').strip()
        if is_manual_doc and len(text) >= 20:
            return {
                'source_kind': 'knowledge',
                'id': doc.id,
                'name': str(p.get('title') or '老板说明书').strip() or '老板说明书',
                'status': str(p.get('status') or 'verified'),
                'career_stage': None,
                'answers': [],
                'skill_text': text,
                'rules': [],
            }
    return None


def evaluate_stage_from_boss_manual(db, user: User, manual_info: dict[str, Any]) -> dict[str, Any]:
    """Evaluate a user's seniority tier from their existing Boss Manual content + real activity."""
    answers: list[str] = list(manual_info.get('answers') or [])
    q1 = answers[0] if len(answers) > 0 else ''
    q4 = answers[3] if len(answers) > 3 else ''
    q6 = answers[5] if len(answers) > 5 else ''
    skill_text = str(manual_info.get('skill_text') or '')
    primary_bio = '\n'.join(part for part in (q1, q4) if part and '待核实' not in part)
    eval_text = primary_bio or ('\n'.join(line for line in skill_text.splitlines() if '待核实' not in line))

    score = 0
    basis: list[str] = []

    # 1. Years of experience signal
    years_found = 0.0
    for m in re.finditer(r'(?:从业|深耕|经验|规划|顾问|经纪|主理|服务|实战|干了|做了|入行|行业)[^\n。！？；，]{0,12}?(\d+(?:\.\d+)?)\s*(?:\+|多|余)?\s*年', eval_text):
        years_found = max(years_found, float(m.group(1)))
    for m in re.finditer(r'(\d+(?:\.\d+)?)\s*(?:\+|多|余)?\s*年(?:从业|深耕|经验|实战|一线|行业|服务|规划|顾问|经纪)', eval_text):
        years_found = max(years_found, float(m.group(1)))
    if years_found == 0.0 and q1 and '待核实' not in q1:
        for m in re.finditer(r'(\d+(?:\.\d+)?)\s*(?:\+|多|余)?\s*年', q1):
            val = float(m.group(1))
            if 1 <= val <= 45:
                years_found = max(years_found, val)
    if years_found >= 10:
        score += 45
        basis.append(f'{int(years_found)} 年深耕经验')
    elif years_found >= 5:
        score += 32
        basis.append(f'{int(years_found)} 年行业经验')
    elif years_found >= 2:
        score += 18
        basis.append(f'{int(years_found)} 年实战经验')
    elif years_found > 0:
        score += 6

    # 2. Client / case volume & leadership signal
    max_clients = 0
    for m in re.finditer(r'(\d{2,5})\s*\+?\s*(?:户|位|个|组|家|起|单|名)', eval_text):
        val = int(m.group(1))
        if val < 20000:
            max_clients = max(max_clients, val)
    has_master_scale = bool(re.search(r'千余|上千|破千万|千万理赔|带领.{0,8}团队|创始人|领军', eval_text))
    if max_clients >= 1000 or has_master_scale:
        score += 38
        basis.append(f'{max_clients}+ 规模/团队级战绩' if max_clients >= 1000 else '千级客群/团队主理规模')
    elif max_clients >= 200:
        score += 26
        basis.append(f'{max_clients}+ 真实服务规模')
    elif max_clients >= 30:
        score += 16
        basis.append(f'{max_clients}+ 实战案例沉淀')
    elif max_clients >= 10:
        score += 8

    # 3. Authority vs beginner cues
    auth_hits = len(re.findall(r'独创|顶层|架构主理|高净值|企业主|首席|资深|独立顾问|转介绍|协助理赔|执业证|保单托管|保单体检', eval_text))
    if auth_hits:
        score += min(18, auth_hits * 6)
    beginner_hits = len(re.findall(r'新手|新人|刚入行|刚转行|小白|零经验|0经验|条款翻译官|初出茅庐|暂无.{0,6}案例', q1 + '\n' + q4))
    if beginner_hits and years_found < 2 and max_clients < 30:
        score -= 25
        basis.append('新人起步定位')

    # 4. Profile completeness & adopted rules
    real_filled = sum(1 for a in answers if a and '请替换为本人资料' not in a)
    if real_filled >= 8:
        score += 12
    elif real_filled >= 5:
        score += 8
    elif real_filled >= 4:
        score += 4
    elif not answers and len(skill_text) >= 200:
        score += 12

    if q4 and '待核实' not in q4:
        score += 8
    if q6 and '请人工核对' not in q6:
        score += 5
    adopted_rules = sum(1 for r in (manual_info.get('rules') or []) if r.get('status') == 'adopted')
    if adopted_rules > 0:
        score += 8
        basis.append(f'{adopted_rules} 条已采纳语感规则')

    # Determine tier from content score
    if score >= 96 and (years_found >= 10 or max_clients >= 1000 or has_master_scale):
        assessed = 'master'
    elif score >= 45:
        assessed = 'veteran'
    elif score >= 18:
        assessed = 'rising'
    elif score >= 8:
        assessed = 'novice'
    else:
        assessed = 'starter'

    # Respect explicit career_stage saved on the Boss Manual if present (and never below real earned content stage)
    explicit_stage = manual_info.get('career_stage')
    if explicit_stage and explicit_stage in CAREER_STAGES:
        assessed = explicit_stage
        basis.insert(0, f'老板档案已设定为「{CAREER_STAGES[explicit_stage]["label"]}」')

    metrics = compute_growth_metrics(db, user)
    earned_stage = metrics['recommended_stage']
    if stage_index(earned_stage) > stage_index(assessed):
        assessed = earned_stage
        basis.append(f'结合系统内 {metrics["drafts_approved"]} 篇过审内容沉淀')

    stage_cfg = CAREER_STAGES[assessed]
    manual_name = manual_info.get('name') or '老板说明书'
    basis_str = '、'.join(basis[:3]) if basis else '已建立老板档案设定'
    reason = f'已根据您的老板设定「{manual_name}」（{basis_str}）自动评估当前资历为「Lv.{stage_cfg["level"]} {stage_cfg["label"]}」'
    return {
        'stage': assessed,
        'level': stage_cfg['level'],
        'label': stage_cfg['label'],
        'score': score,
        'basis': basis,
        'manual_id': manual_info['id'],
        'manual_name': manual_name,
        'reason': reason,
    }


def resolve_login_without_stage(db, user: User, *, enforce: bool = False) -> dict[str, Any]:
    """Handle login when the user did NOT click a career stage card on the login page.

    - If the account already has a Boss Manual (老板设定), ensure its career stage has been
      evaluated from the manual content and allow direct entry.
    - If the account has NO Boss Manual yet and `enforce=True`, block entry and require
      explicit stage selection on the login page.
    """
    manual_info = find_user_boss_manual(db, user)
    rec = get_career_record(db, user.id)
    if manual_info is not None:
        rec_payload = (rec.payload or {}) if rec is not None else {}
        already_assessed = bool(
            rec is not None
            and normalize_career_stage(rec_payload.get('stage'))
            and (rec_payload.get('chosen') or rec_payload.get('evaluated_from_manual'))
        )
        if already_assessed:
            return {'require_selection': False, 'auto_assessed': None}
        assessed = evaluate_stage_from_boss_manual(db, user, manual_info)
        upsert_career_stage(
            db,
            user,
            assessed['stage'],
            reason=assessed['reason'],
            extra={
                'evaluated_from_manual': True,
                'manual_source_id': manual_info['id'],
                'evaluation_basis': assessed['basis'],
            },
        )
        return {'require_selection': False, 'auto_assessed': assessed}

    if enforce:
        return {'require_selection': True, 'auto_assessed': None}
    return {'require_selection': False, 'auto_assessed': None}


def stage_questions(base_questions: list[str], career_stage: str | None) -> list[str]:
    clean = normalize_career_stage(career_stage)
    if not clean:
        return list(base_questions)
    overrides = CAREER_STAGES[clean].get('question_overrides') or {}
    return [overrides.get(i, q) for i, q in enumerate(base_questions)]


def stage_visible_indices(career_stage: str | None, total_questions: int = 12) -> tuple[int, ...]:
    clean = normalize_career_stage(career_stage)
    if not clean:
        return tuple(range(total_questions))
    return tuple(CAREER_STAGES[clean]['visible_indices'])


def stage_required_indices(career_stage: str | None, default_indices: tuple[int, ...]) -> tuple[int, ...]:
    clean = normalize_career_stage(career_stage)
    if not clean:
        return default_indices
    return tuple(CAREER_STAGES[clean]['required_indices'])


def stage_optional_indices(career_stage: str | None, total_questions: int = 12) -> tuple[int, ...]:
    clean = normalize_career_stage(career_stage)
    req = set(stage_required_indices(clean, (0, 1, 2, 4, 6, 7)))
    vis = stage_visible_indices(clean, total_questions) if clean else tuple(range(total_questions))
    return tuple(i for i in vis if i not in req)


def _is_insurance_industry(industry: str) -> bool:
    clean = (industry or '').strip()
    if not clean:
        return True
    return any(kw in clean for kw in ('保险', '保单', '保障', '医疗险', '重疾', '理赔', '核保', '经纪', '理财', '财富', '金融'))


def blank_guides_without_industry(guides: list[dict[str, str]]) -> list[dict[str, str]]:
    """Keep examples and placeholders completely blank before the user confirms their industry."""
    return [{'tip': str(item.get('tip') or ''), 'example': '', 'placeholder': ''} for item in guides]


def apply_stage_guides(
    guides: list[dict[str, str]],
    career_stage: str | None,
    *,
    industry: str = '',
) -> list[dict[str, str]]:
    clean = normalize_career_stage(career_stage)
    if not clean:
        return guides
    ind = (industry or '').strip()
    is_ins = _is_insurance_industry(ind)
    overrides = CAREER_STAGES[clean].get('guide_overrides') or {}
    merged: list[dict[str, str]] = []
    for idx, item in enumerate(guides):
        ov = overrides.get(idx)
        base_ex = str(item.get('example') or '').strip()
        base_tip = str(item.get('tip') or '').strip()
        if ov:
            tip = str(ov.get('tip') or base_tip).strip()
            if is_ins:
                ex = str(ov.get('example') or base_ex).strip()
            elif clean == 'starter' and idx == 0 and ind:
                ex = f'专注{ind}方向的「行业翻译官 / 避坑科普者」，想帮第一次接触{ind}、怕花冤枉钱的朋友，用大白话把核心门道与避坑要点讲明白。'
            elif clean == 'starter' and idx == 2 and ind:
                ex = f'{ind}免费入门科普、常见避坑自查清单与基础需求梳理（先帮客户看懂思路，不强推）。'
            elif clean == 'novice' and idx == 0 and ind:
                ex = f'刚深耕{ind}领域的「真诚拆解者 / 避坑陪伴官」，专注帮怕信息差踩坑的新手客户，把复杂专业问题讲成一听就懂的大白话。'
            elif clean == 'novice' and idx == 2 and ind:
                ex = f'{ind}免费避坑清单、基础需求梳理与主流方案横向对比（按客户实际预算量身建议，不强推）。'
            else:
                ex = base_ex or str(ov.get('example') or '').strip()
            placeholder = ex if idx == 10 else (f'例如：{ex}' if ex else '')
            merged.append({'tip': tip, 'example': ex, 'placeholder': placeholder})
        else:
            merged.append(dict(item))
    return merged


def build_stage_autofill_answers(
    career_stage: str | None,
    *,
    industry: str = '',
    guides: list[dict[str, str]] | None = None,
) -> dict[str, str]:
    """For Lv.0 破土萌芽, auto-populate the 2 core questions once the user confirms their industry."""
    stage_key = normalize_career_stage(career_stage)
    ind = (industry or '').strip()
    if stage_key != 'starter' or not ind:
        return {}
    if guides is None:
        guide_bundle = build_question_guides(ind)
        guides = apply_stage_guides(guide_bundle['guides'], stage_key, industry=ind)
    out: dict[str, str] = {}
    for idx in CAREER_STAGES['starter']['visible_indices']:
        if idx < len(guides):
            ex = str(guides[idx].get('example') or '').strip()
            if ex:
                out[str(idx)] = ex
    return out


def build_stage_starter_answers(career_stage: str | None, *, industry: str = '', user_name: str = '') -> dict[str, Any]:
    """Build editable starter reference answers tailored ONLY to the current stage's visible questions."""
    stage_key = normalize_career_stage(career_stage, default='starter') or 'starter'
    cfg = CAREER_STAGES[stage_key]
    ind = (industry or '').strip()
    guide_bundle = build_question_guides(ind)
    guides = apply_stage_guides(guide_bundle['guides'], stage_key, industry=ind)
    visible = list(cfg['visible_indices'])
    answers = [''] * 12
    for idx in visible:
        if idx in cfg['required_indices'] or idx in cfg.get('recommended_optional_indices', []):
            answers[idx] = guides[idx]['example']
    for idx_int, default_val in (cfg.get('default_answers') or {}).items():
        if int(idx_int) in visible and not answers[int(idx_int)]:
            answers[int(idx_int)] = default_val
    return {
        'stage': stage_key,
        'label': cfg['label'],
        'industry': ind or guide_bundle.get('matched_label') or '通用行业',
        'suggested_name': (user_name or '').strip() or '我的老板档案',
        'answers': answers,
        'visible_indices': visible,
        'notice': f'已按「{cfg["label"]} · {cfg["persona_mode"]}」生成本阶段参考草稿，请替换为你的真实情况后再生成《老板说明书》。',
    }


def _collect_user_records(db, user: User, kind: str) -> list[Record]:
    rows = list(db.scalars(select(Record).where(Record.kind == kind).order_by(Record.created_at.desc())))
    out = []
    for r in rows:
        if not live_record(r, kind):
            continue
        if r.owner_id == user.id or (r.payload or {}).get('created_by') == user.id:
            out.append(r)
    return out


_DOMAIN_KEYWORDS = (
    '百万医疗险', '百万医疗', '重疾险', '防癌险', '癌症复发险', '意外险', '定期寿险', '增额终身寿',
    '年金险', '养老金', '惠民保', '医保', '社保', '父母保险', '老人保险', '宝宝保险', '少儿保险',
    '儿童保险', '带病投保', '健康告知', '核保', '结节', '糖尿病', '高血压', '理赔', '免赔额',
    '等待期', '保单体检', '家庭保障', '返还型', '续保', '医疗险', '寿险', '教育金', '企业团险',
    '宠物喂养', '猫粮', '狗粮', '洗护美容', '财税咨询', '装修避坑', '获客转化', '私域运营',
)


def _extract_top_topics(drafts: list[Record], materials: list[Record], leads: list[Record], limit: int = 6) -> list[str]:
    counts: Counter[str] = Counter()
    corpus_pieces: list[str] = []
    for d in drafts[:60]:
        p = d.payload or {}
        t = str(p.get('title') or '').strip()
        b = str(p.get('body') or '')[:600]
        if t:
            corpus_pieces.append(t)
            corpus_pieces.append(t)  # boost title weight
        if b:
            corpus_pieces.append(b)
    for m in materials[:60]:
        p = m.payload or {}
        for kw in (p.get('keywords') or []):
            clean_kw = str(kw or '').strip()
            if 2 <= len(clean_kw) <= 16:
                counts[clean_kw] += 3
        single_kw = str(p.get('keyword') or '').strip()
        if 2 <= len(single_kw) <= 16:
            counts[single_kw] += 2
        if p.get('title'):
            corpus_pieces.append(str(p.get('title'))[:120])
    for l in leads[:60]:
        p = l.payload or {}
        if p.get('body'):
            corpus_pieces.append(str(p.get('body'))[:160])

    joined = '\n'.join(corpus_pieces)
    for term in _DOMAIN_KEYWORDS:
        hits = joined.count(term)
        if hits > 0:
            counts[term] += hits * 2

    # Deduplicate substrings (e.g. avoid keeping both '百万医疗' and '百万医疗险' when identical)
    ranked: list[str] = []
    for kw, _score in counts.most_common(25):
        if any(kw != existing and kw in existing for existing in ranked):
            continue
        ranked.append(kw)
        if len(ranked) >= limit:
            break
    return ranked


def extract_hot_customer_questions(db, user: User, *, industry: str = '', limit: int = 6) -> dict[str, Any]:
    """Pull real high-frequency customer questions from visible topic leads, falling back to industry pack."""
    rows = list(db.scalars(select(Record).where(Record.kind == 'leads').order_by(Record.created_at.desc()).limit(400)))
    candidates: list[tuple[int, int, str]] = []
    seen_norm: set[str] = set()
    leads_scanned = 0

    for row in rows:
        if not live_record(row, 'leads') or not can_record(db, user, row):
            continue
        leads_scanned += 1
        p = row.payload or {}
        raw_body = str(p.get('body') or p.get('title') or '').strip()
        if not raw_body:
            continue
        clean = re.sub(r'\s+', ' ', raw_body).strip()
        clean = re.sub(r'^[回复@\s]+[^\s:：]{1,24}[:：\s]+', '', clean).strip()
        if len(clean) < 5 or len(clean) > 90:
            continue
        norm = re.sub(r'[^\w\u4e00-\u9fff]+', '', clean).lower()
        if len(norm) < 4 or norm in seen_norm:
            continue
        lbl = lead_labels(p)
        is_effective = bool(p.get('effective_demand') or lbl.get('effective_demand'))
        is_question = ('?' in clean or '？' in clean or any(w in clean for w in ('怎么', '多少', '能不能', '可以买', '适合', '区别', '划算', '怎么选', '推荐', '求')))
        if not (is_effective or is_question):
            continue
        seen_norm.add(norm)
        priority = (20 if is_effective else 0) + (8 if is_question else 0)
        likes = int(p.get('likes') or 0)
        if not clean.endswith(('？', '?')) and is_question:
            clean = clean.rstrip('。！!.,，') + '？'
        candidates.append((priority, likes, clean))

    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    questions = [item[2] for item in candidates[:limit]]
    real_count = len(questions)

    ind_clean = (industry or '').strip()
    if not ind_clean:
        # Try inferring industry from the user's own boss profiles
        for w in _collect_user_records(db, user, 'writers'):
            wi = str((w.payload or {}).get('industry') or '').strip()
            if wi:
                ind_clean = wi
                break

    fallback_used = False
    if len(questions) < min(4, limit):
        pack = None
        if ind_clean:
            for item in INDUSTRY_PACKS:
                if any(kw in ind_clean for kw in item['keywords']):
                    pack = item
                    break
        if pack is None:
            # Default to insurance pack since this workspace's primary vertical is insurance, else general
            pack = next((item for item in INDUSTRY_PACKS if item['key'] == 'insurance'), None)
        pool = list(pack['top10']) if pack else [
            '预算有限怎么选最划算？',
            '适合什么情况的人？',
            '有哪些容易踩坑的地方？',
            '售后或后续服务怎么保障？',
        ]
        for q in pool:
            q_text = q if q.endswith(('？', '?')) else f'{q}？'
            norm = re.sub(r'[^\w\u4e00-\u9fff]+', '', q_text).lower()
            if norm not in seen_norm:
                seen_norm.add(norm)
                questions.append(q_text)
                fallback_used = True
            if len(questions) >= limit:
                break

    source = 'leads' if real_count >= 3 else ('leads+industry' if real_count > 0 else 'industry_fallback')
    return {
        'questions': questions[:limit],
        'joined_text': '\n'.join(f'{i}. {q}' for i, q in enumerate(questions[:limit], 1)),
        'real_lead_count': real_count,
        'leads_scanned': leads_scanned,
        'fallback_used': fallback_used,
        'source': source,
        'industry': ind_clean,
    }


def compute_growth_metrics(db, user: User) -> dict[str, Any]:
    """Compute real, auditable participation & growth metrics for the user."""
    writers = _collect_user_records(db, user, 'writers')
    active_writers = [w for w in writers if (w.payload or {}).get('status') != 'archived']
    drafts = _collect_user_records(db, user, 'drafts')
    materials = _collect_user_records(db, user, 'materials')
    assets = _collect_user_records(db, user, 'assets')
    schedules = _collect_user_records(db, user, 'schedules')
    knowledge_rows = _collect_user_records(db, user, 'knowledge')
    leads = [
        r for r in db.scalars(select(Record).where(Record.kind == 'leads').order_by(Record.created_at.desc()).limit(300))
        if live_record(r, 'leads') and can_record(db, user, r)
    ]

    has_boss_manual = bool(active_writers) or any(
        (k.payload or {}).get('category_id') == 'owner-manual'
        or str((k.payload or {}).get('category_path') or '').startswith('1-老板说明书')
        for k in knowledge_rows
    )
    non_manual_knowledge = [
        k for k in knowledge_rows
        if (k.payload or {}).get('category_id') != 'owner-manual'
        and not str((k.payload or {}).get('category_path') or '').startswith('1-老板说明书')
    ]
    drafts_approved = [
        d for d in drafts
        if (d.payload or {}).get('status') == 'approved' or (d.payload or {}).get('approved_version')
    ]
    manual_edits = [
        d for d in drafts
        if any(
            isinstance(h, dict) and h.get('body') and h.get('body') != (d.payload or {}).get('body')
            for h in ((d.payload or {}).get('history') or [])
        )
    ]
    adopted_rules_count = sum(
        sum(1 for r in ((w.payload or {}).get('rules') or []) if r.get('status') == 'adopted')
        for w in active_writers
    )
    reviewed_leads_count = sum(
        1 for l in leads
        if l.owner_id == user.id or (l.payload or {}).get('manual_labels') or (l.payload or {}).get('ai_review')
    )
    crm_customers_count = 0
    try:
        from .db import CrmCustomer
        crm_customers_count = len(
            list(db.scalars(select(CrmCustomer.id).where(CrmCustomer.owner_user_id == user.id)))
        )
    except Exception:
        crm_customers_count = 0

    published_or_assets_count = len(assets) + len(schedules)
    practice_actions = len(manual_edits) + published_or_assets_count

    score = (
        (25 if has_boss_manual else 0)
        + min(len(materials) * 3, 45)
        + min(len(drafts) * 8, 160)
        + len(drafts_approved) * 22
        + len(manual_edits) * 20
        + published_or_assets_count * 25
        + min(len(non_manual_knowledge) * 10, 100)
        + adopted_rules_count * 30
        + min((reviewed_leads_count + crm_customers_count) * 4, 80)
    )

    # Determine highest unlocked stage earned by real content practice
    recommended = 'starter'
    for sid in CAREER_STAGE_ORDER[1:]:
        cfg = CAREER_STAGES[sid]
        if (
            score >= cfg['min_score']
            and len(drafts_approved) >= cfg['min_approved_drafts']
            and practice_actions >= cfg['min_practice_actions']
            and (not cfg['requires_boss_manual'] or has_boss_manual)
        ):
            recommended = sid

    top_topics = _extract_top_topics(drafts_approved or drafts, materials, leads, limit=6)

    # Pick latest editable boss profile (if any)
    latest_writer = active_writers[0] if active_writers else None
    latest_industry = str((latest_writer.payload or {}).get('industry') or '').strip() if latest_writer else ''

    return {
        'score': score,
        'recommended_stage': recommended,
        'has_boss_manual': has_boss_manual,
        'materials_count': len(materials),
        'drafts_total': len(drafts),
        'drafts_approved': len(drafts_approved),
        'manual_edits_count': len(manual_edits),
        'published_or_assets_count': published_or_assets_count,
        'practice_actions': practice_actions,
        'knowledge_docs_count': len(non_manual_knowledge),
        'adopted_rules_count': adopted_rules_count,
        'reviewed_leads_count': reviewed_leads_count,
        'crm_customers_count': crm_customers_count,
        'top_topics': top_topics,
        'latest_writer': latest_writer,
        'latest_industry': latest_industry,
        '_drafts': drafts,
        '_approved_drafts': drafts_approved,
        '_manual_edits': manual_edits,
    }


def _milestones_for_next(current_stage: str, metrics: dict[str, Any]) -> tuple[str | None, int, list[dict[str, Any]]]:
    idx = stage_index(current_stage)
    if idx >= len(CAREER_STAGE_ORDER) - 1:
        return None, 100, [{
            'label': '已达到最高资历等级「独当一面」',
            'current': metrics['score'],
            'target': CAREER_STAGES['master']['min_score'],
            'done': True,
        }]
    next_id = CAREER_STAGE_ORDER[idx + 1]
    nxt = CAREER_STAGES[next_id]
    cur_min = CAREER_STAGES[current_stage]['min_score']
    span = max(1, nxt['min_score'] - cur_min)
    score_pct = max(0, min(100, round(((metrics['score'] - cur_min) / span) * 100)))

    checks: list[dict[str, Any]] = [
        {
            'label': f'累计成长值达 {nxt["min_score"]} 分',
            'current': metrics['score'],
            'target': nxt['min_score'],
            'done': metrics['score'] >= nxt['min_score'],
        },
        {
            'label': f'审稿通过内容 ≥ {nxt["min_approved_drafts"]} 篇',
            'current': metrics['drafts_approved'],
            'target': nxt['min_approved_drafts'],
            'done': metrics['drafts_approved'] >= nxt['min_approved_drafts'],
        },
    ]
    if nxt['min_practice_actions'] > 0:
        checks.append({
            'label': f'手改打磨 + 媒体/发布实战 ≥ {nxt["min_practice_actions"]} 次',
            'current': metrics['practice_actions'],
            'target': nxt['min_practice_actions'],
            'done': metrics['practice_actions'] >= nxt['min_practice_actions'],
        })
    if nxt['requires_boss_manual']:
        checks.append({
            'label': '已建立首份《老板说明书》',
            'current': 1 if metrics['has_boss_manual'] else 0,
            'target': 1,
            'done': bool(metrics['has_boss_manual']),
        })
    # Blend score progress and checklist completion smoothly
    done_ratio = sum(1 for c in checks if c['done']) / max(1, len(checks))
    progress_pct = 100 if all(c['done'] for c in checks) else min(99, round(score_pct * 0.65 + done_ratio * 35))
    return next_id, progress_pct, checks


def get_user_career_summary(db, user: User) -> dict[str, Any]:
    """Fast career status summary for /api/auth/me, /api/auth/login, and /api/dashboard."""
    rec = get_career_record(db, user.id)
    metrics = compute_growth_metrics(db, user)
    if rec is not None and normalize_career_stage((rec.payload or {}).get('stage')):
        current_stage = normalize_career_stage((rec.payload or {}).get('stage')) or 'starter'
        chosen = bool((rec.payload or {}).get('chosen', True))
    else:
        # Sensible non-intrusive default for legacy accounts that haven't picked a stage yet
        current_stage = 'veteran' if metrics['has_boss_manual'] else 'starter'
        chosen = False
    cur_cfg = CAREER_STAGES[current_stage]
    rec_stage = metrics['recommended_stage']
    can_upgrade = stage_index(rec_stage) > stage_index(current_stage)
    next_id, progress_pct, milestones = _milestones_for_next(current_stage, metrics)
    return {
        'stage': current_stage,
        'level': cur_cfg['level'],
        'label': cur_cfg['label'],
        'tagline': cur_cfg['tagline'],
        'badge_tone': cur_cfg['badge_tone'],
        'persona_mode': cur_cfg['persona_mode'],
        'chosen': chosen,
        'growth_score': metrics['score'],
        'recommended_stage': rec_stage,
        'recommended_label': CAREER_STAGES[rec_stage]['label'],
        'can_upgrade': can_upgrade,
        'next_stage': next_id,
        'next_label': CAREER_STAGES[next_id]['label'] if next_id else None,
        'progress_percent': progress_pct,
        'milestones': milestones,
        'top_topics': metrics['top_topics'],
        'metrics': {
            'materials_count': metrics['materials_count'],
            'drafts_total': metrics['drafts_total'],
            'drafts_approved': metrics['drafts_approved'],
            'manual_edits_count': metrics['manual_edits_count'],
            'published_or_assets_count': metrics['published_or_assets_count'],
            'knowledge_docs_count': metrics['knowledge_docs_count'],
            'adopted_rules_count': metrics['adopted_rules_count'],
            'reviewed_leads_count': metrics['reviewed_leads_count'],
            'crm_customers_count': metrics['crm_customers_count'],
        },
        'stage_history': list((rec.payload or {}).get('stage_history') or []) if rec else [],
        'last_analyzed_at': (rec.payload or {}).get('last_analyzed_at') if rec else None,
    }


def _extract_style_sentences(drafts: list[Record], limit: int = 2) -> list[str]:
    picks: list[str] = []
    for d in drafts[:10]:
        body = str((d.payload or {}).get('body') or '').strip()
        if not body:
            continue
        for sent in re.split(r'[。！？\n]+', body):
            s = sent.strip().strip('“”"\'')
            if 10 <= len(s) <= 32 and not re.search(r'(?:待核|http|#|【)', s):
                picks.append(f'“{s}。”')
                if len(picks) >= limit:
                    return picks
    return picks


def _build_deterministic_upgrade_proposal(
    db,
    user: User,
    current_stage: str,
    target_stage: str,
    metrics: dict[str, Any],
) -> dict[str, Any]:
    target_cfg = CAREER_STAGES[target_stage]
    cur_visible = set(CAREER_STAGES[current_stage]['visible_indices'])
    target_visible = list(target_cfg['visible_indices'])
    unlocked_indices = [i for i in target_visible if i not in cur_visible]
    writer = metrics.get('latest_writer')
    cur_answers = list(((writer.payload or {}).get('answers') or []) if writer else [])
    cur_answers = [str(cur_answers[i] if i < len(cur_answers) else '').strip() for i in range(12)]
    industry = metrics.get('latest_industry') or '保险与家庭保障'
    guide_bundle = build_question_guides(industry)
    target_guides = apply_stage_guides(guide_bundle['guides'], target_stage, industry=industry)
    topics = metrics.get('top_topics') or []
    topics_str = '、'.join(topics[:4]) if topics else f'{industry}核心场景'
    hot_q = extract_hot_customer_questions(db, user, industry=industry, limit=5)

    approved = metrics['drafts_approved']
    edits = metrics['manual_edits_count']
    pub = metrics['published_or_assets_count']
    kb = metrics['knowledge_docs_count']
    leads = metrics['reviewed_leads_count']

    suggested: dict[int, str] = {}

    # Always refine Q1 positioning cleanly for the target stage
    if target_stage == 'novice':
        suggested[0] = (
            f'专注{topics_str}方向的真诚拆解者，已完成首批内容实践，帮同样怕踩坑的朋友把复杂专业条款讲成大白话。'
        )
    elif target_stage == 'rising':
        suggested[0] = (
            f'专注{topics_str}方向的实战成长期顾问，围绕真实客户高频疑问持续输出拆解与避坑方法论，'
            f'已沉淀 {max(approved, metrics["drafts_total"])} 篇系统内容，帮客户把复杂方案讲清楚再做选择。'
        )
    elif target_stage == 'veteran':
        suggested[0] = (
            f'深耕{topics_str}方向的实战主理人，累计产出 {approved} 篇审定专业内容与 {edits + pub} 次实战打磨/发布沉淀，'
            f'擅长结合真实需求拆解方案利弊与避坑底线。'
        )
    elif target_stage == 'master':
        suggested[0] = (
            f'{industry}领域聚焦{topics_str}的资深主理人，已形成完整内容方法论与个人表达体系'
            f'（沉淀 {approved} 篇精品定稿与 {kb} 份专业资料库），专注高信任深度咨询与长期规划。'
        )
    else:
        suggested[0] = target_guides[0]['example']

    # Build targeted suggestions ONLY for indices visible in target_stage (prioritizing newly unlocked ones)
    target_focus = list(dict.fromkeys([
        *unlocked_indices,
        *(i for i in target_cfg['required_indices'] if not cur_answers[i]),
    ]))
    for idx in target_focus:
        if idx == 0:
            continue
        if idx == 1:
            suggested[1] = target_guides[1]['example']
        elif idx == 2:
            suggested[2] = cur_answers[2] or target_guides[2]['example']
        elif idx == 3:
            evidence_items: list[str] = []
            if approved > 0:
                evidence_items.append(f'已独立沉淀 {approved} 篇通过合规体检与审校的实战内容，聚焦「{topics_str}」')
            if edits > 0:
                evidence_items.append(f'完成 {edits} 篇人工深度手改打磨，逐步形成稳定个人表达风格')
            if kb > 0:
                evidence_items.append(f'在知识库归档 {kb} 份专业条款与业务参考资料，所有结论均有据可查')
            if leads > 0 or metrics['crm_customers_count'] > 0:
                evidence_items.append(f'累计梳理 {leads + metrics["crm_customers_count"]} 条真实客户咨询与需求档案')
            if evidence_items:
                suggested[3] = '；'.join(f'{i}. {e}' for i, e in enumerate(evidence_items[:3], 1)) + '。'
            else:
                suggested[3] = '持续整理并核验行业条款与真实客户问答，坚持每一条结论都有合同或公开资料依据。'
        elif idx == 4:
            suggested[4] = ' '.join(hot_q['questions'][:5]) if hot_q['questions'] else target_guides[4]['example']
        elif idx == 5:
            suggested[5] = target_guides[5]['example']
        elif idx == 6:
            suggested[6] = (target_cfg.get('default_answers') or {}).get(6) or target_guides[6]['example']
        elif idx == 7:
            sample_sents = _extract_style_sentences(metrics['_manual_edits'] or metrics['_approved_drafts'] or metrics['_drafts'], limit=2)
            base_tone = (
                '真诚平视、把专业词讲成大白话' if target_stage in ('starter', 'novice')
                else '清晰务实、按步骤拆解痛点' if target_stage == 'rising'
                else '直击重点、先讲底线再给判断' if target_stage == 'veteran'
                else '沉稳笃定、穿透底层逻辑、金句收尾'
            )
            suggested[7] = f'{base_tone}。常用原话：{"".join(sample_sents)}' if sample_sents else target_guides[7]['example']
        elif idx in (8, 9, 10):
            suggested[idx] = target_guides[idx]['example']
        elif idx == 11:
            suggested[11] = (target_cfg.get('default_answers') or {}).get(11) or target_guides[11]['example']

    return {
        'current_stage': current_stage,
        'target_stage': target_stage,
        'target_label': target_cfg['label'],
        'target_persona_mode': target_cfg['persona_mode'],
        'unlocked_indices': unlocked_indices,
        'suggested_answers': {str(k): v for k, v in suggested.items()},
        'source': 'local_content_analysis',
    }


def _try_llm_upgrade_refinement(
    app,
    user: User,
    current_stage: str,
    target_stage: str,
    metrics: dict[str, Any],
    base_proposal: dict[str, Any],
) -> dict[str, Any]:
    """Optionally refine upgrade suggestions via enabled LLM using only real user drafts/edits."""
    if app is None:
        return base_proposal
    try:
        model_cfg = integration_config(app, 'model')
    except Exception:
        return base_proposal
    if not (
        isinstance(model_cfg, dict)
        and model_cfg.get('enabled')
        and model_cfg.get('api_key_encrypted')
        and model_cfg.get('base_url')
        and model_cfg.get('model')
    ):
        return base_proposal
    try:
        api_key = app.state.secrets.decrypt(model_cfg['api_key_encrypted'])
    except Exception:
        return base_proposal
    if not api_key:
        return base_proposal

    draft_samples = []
    for d in (metrics['_manual_edits'] or metrics['_approved_drafts'] or metrics['_drafts'])[:6]:
        p = d.payload or {}
        draft_samples.append({
            'title': str(p.get('title') or '')[:80],
            'excerpt': str(p.get('body') or '')[:260],
        })
    if not draft_samples:
        return base_proposal

    from .credits import post_chat_completions
    from .worker import model_body

    cur_cfg = CAREER_STAGES[current_stage]
    tgt_cfg = CAREER_STAGES[target_stage]
    sys_prompt = (
        '你是老板人设进化分析助手。请仅根据用户真实参与过的内容样本与统计指标，帮助用户将老板档案从'
        f'「{cur_cfg["label"]}」平滑升级为「{tgt_cfg["label"]}」。\n'
        '严格要求：\n'
        '1. 绝对不得编造用户未提供的从业年限、成交金额、理赔案例数或虚假头衔。\n'
        '2. 仅输出 JSON 对象，包含键 "0"（升级后的一句话定位）、"3"（基于真实沉淀的信任背书）、'
        '"4"（5 个高频客户问题）、"7"（贴合用户内容特征的说话风格与 2 句代表原话）以及 "insight"（一句 40 字以内的成长评语）。\n'
        '3. 语言自然克制、像真人表达，不要 AI 套话。'
    )
    user_payload = {
        'current_stage': cur_cfg['label'],
        'target_stage': tgt_cfg['label'],
        'top_topics': metrics['top_topics'],
        'stats': {
            'drafts_approved': metrics['drafts_approved'],
            'manual_edits': metrics['manual_edits_count'],
            'published_or_assets': metrics['published_or_assets_count'],
            'knowledge_docs': metrics['knowledge_docs_count'],
            'leads_reviewed': metrics['reviewed_leads_count'],
        },
        'recent_draft_samples': draft_samples,
        'fallback_draft': base_proposal['suggested_answers'],
    }
    try:
        with http_client(app, timeout=25) as c:
            resp = post_chat_completions(
                app,
                base_url=model_cfg['base_url'],
                api_key=api_key,
                model=model_cfg['model'],
                payload={
                    'model': model_cfg['model'],
                    'temperature': 0.25,
                    'max_tokens': 1200,
                    'messages': [
                        {'role': 'system', 'content': sys_prompt},
                        {'role': 'user', 'content': json.dumps(user_payload, ensure_ascii=False)},
                    ],
                },
                client=c,
                action_key='non_billable_career_growth_analyze',
            )
            if not resp.is_success:
                return base_proposal
            raw = (model_body(resp) or '').strip()
            match = re.search(r'\{[\s\S]*\}', raw)
            if not match:
                return base_proposal
            parsed = json.loads(match.group(0))
            merged = dict(base_proposal['suggested_answers'])
            for k in ('0', '3', '4', '7'):
                val = str(parsed.get(k) or '').strip()
                if 8 <= len(val) <= 600:
                    merged[k] = val
            out = {
                **base_proposal,
                'suggested_answers': merged,
                'source': 'ai_content_analysis',
            }
            if isinstance(parsed.get('insight'), str) and parsed['insight'].strip():
                out['ai_insight'] = parsed['insight'].strip()[:120]
            return out
    except Exception:
        return base_proposal


def analyze_user_growth(db, user: User, *, app=None, use_llm: bool = False, target_stage: str | None = None) -> dict[str, Any]:
    summary = get_user_career_summary(db, user)
    metrics = compute_growth_metrics(db, user)
    current_stage = summary['stage']
    cur_idx = stage_index(current_stage)
    rec_stage = summary['recommended_stage']

    chosen_target = normalize_career_stage(target_stage)
    if not chosen_target:
        if stage_index(rec_stage) > cur_idx:
            chosen_target = rec_stage
        elif cur_idx < len(CAREER_STAGE_ORDER) - 1:
            chosen_target = CAREER_STAGE_ORDER[cur_idx + 1]
        else:
            chosen_target = current_stage

    proposal = _build_deterministic_upgrade_proposal(db, user, current_stage, chosen_target, metrics)
    if use_llm:
        proposal = _try_llm_upgrade_refinement(app, user, current_stage, chosen_target, metrics, proposal)

    writer = metrics.get('latest_writer')
    cur_answers = list(((writer.payload or {}).get('answers') or []) if writer else [])
    cur_answers = [str(cur_answers[i] if i < len(cur_answers) else '').strip() for i in range(12)]
    q_labels = {
        '0': '身份定位与想帮谁',
        '1': '目标客户画像',
        '2': '主推服务或内容方向',
        '3': '真实信任背书',
        '4': '客户高频问题',
        '5': '鲜明行业立场',
        '6': '合规红线与禁区',
        '7': '个人说话风格',
        '8': '个人金句与固定签名',
        '9': '观众称呼边界',
        '10': '口播字数上限（选填）',
        '11': '重点发布平台',
    }
    unlocked_set = set(proposal.get('unlocked_indices') or [])
    ordered_keys = [str(i) for i in CAREER_STAGES[chosen_target]['visible_indices'] if str(i) in proposal['suggested_answers']]
    diff_items = []
    for k in ordered_keys:
        after_text = proposal['suggested_answers'].get(k, '')
        if not after_text:
            continue
        idx_int = int(k)
        is_new = idx_int in unlocked_set
        diff_items.append({
            'index': idx_int,
            'label': q_labels.get(k, f'第 {idx_int + 1} 项'),
            'is_new': is_new,
            'before': cur_answers[idx_int] or ('（本阶段新解锁 · 系统引导填写）' if is_new else '（暂未填写）'),
            'after': after_text,
        })

    strengths: list[str] = []
    if metrics['drafts_approved'] > 0:
        strengths.append(f'已产出并过审 {metrics["drafts_approved"]} 篇内容，正在形成稳定专业输出节奏。')
    if metrics['manual_edits_count'] > 0:
        strengths.append(f'完成 {metrics["manual_edits_count"]} 篇人工手改打磨，已具备提炼个人语感的基础。')
    if metrics['top_topics']:
        strengths.append(f'高频深耕方向集中在「{"、".join(metrics["top_topics"][:4])}」，定位边界越来越清晰。')
    if metrics['published_or_assets_count'] > 0:
        strengths.append(f'已完成 {metrics["published_or_assets_count"]} 次媒体生成/发布实战，跑通了内容获客闭环。')
    if not strengths:
        if current_stage == 'starter':
            strengths.append('当前处于「Lv.0 破土萌芽」起步阶段，完成首份《老板说明书》并跑通第 1 篇过审稿件即可解锁「Lv.1 初出茅庐」。')
        else:
            strengths.append('当前处于起步积累阶段，持续在系统中沉淀过审内容与手改记录，即可由系统引领逐步进阶解锁更多维度。')

    next_actions: list[str] = []
    if not metrics['has_boss_manual']:
        next_actions.append('先填写姓名与所属行业并点击确认，生成首份《老板说明书》（+25 成长值）。')
    next_id_for_actions = summary.get('next_stage')
    if next_id_for_actions:
        nxt_req = CAREER_STAGES[next_id_for_actions]
        if metrics['drafts_approved'] < nxt_req['min_approved_drafts']:
            next_actions.append(
                f'去「选题库」挑小号高赞爆款调用写手并在「审稿」通过（当前 {metrics["drafts_approved"]}/{nxt_req["min_approved_drafts"]} 篇）。'
            )
        if nxt_req['min_practice_actions'] > 0 and metrics['practice_actions'] < nxt_req['min_practice_actions']:
            next_actions.append(
                f'在「审稿」手改打磨或在「待发布任务」完成媒体/发布实战（当前 {metrics["practice_actions"]}/{nxt_req["min_practice_actions"]} 次）。'
            )
    if not next_actions:
        next_actions.append('已达成下一阶段成长指标，可直接点击下方按钮完成进阶并由系统引导完善新解锁维度。')

    analyzed_at = now()
    report = {
        **summary,
        'analyzed_at': analyzed_at,
        'writer_id': writer.id if writer else None,
        'writer_version': (writer.payload or {}).get('version') if writer else None,
        'writer_name': (writer.payload or {}).get('name') if writer else None,
        'strengths': strengths,
        'next_actions': next_actions,
        'upgrade_proposal': {
            **proposal,
            'diff_items': diff_items,
        },
    }

    # Cache last analysis timestamp/summary on career record if it exists
    rec = get_career_record(db, user.id)
    if rec is not None:
        rec.payload = {
            **(rec.payload or {}),
            'last_analyzed_at': analyzed_at,
            'last_growth_score': summary['growth_score'],
            'last_recommended_stage': summary['recommended_stage'],
        }
        rec.updated_at = analyzed_at
        db.flush()

    return report


def register(app, get_db, current, audit):
    @app.get('/api/career/stages')
    def list_career_stages():
        return {'stages': public_stage_list()}

    @app.get('/api/career/profile')
    def get_career_profile(user=Depends(current), db=Depends(get_db)):
        return {
            **get_user_career_summary(db, user),
            'stages': public_stage_list(),
        }

    @app.put('/api/career/stage')
    def set_career_stage(data: SetCareerStageInput, user=Depends(current), db=Depends(get_db)):
        clean = normalize_career_stage(data.stage)
        if not clean:
            raise HTTPException(422, '不支持的职业级别，请选择：破土萌芽、初出茅庐、渐入佳境、久经打拼或独当一面')
        rec = get_career_record(db, user.id)
        if user.role != 'admin' and rec is not None and (rec.payload or {}).get('chosen'):
            cur_stage = normalize_career_stage((rec.payload or {}).get('stage'))
            if cur_stage and cur_stage != clean:
                raise HTTPException(403, '职业阶段将随系统内容沉淀自动进阶解锁，不支持手动切换阶段')
        metrics = compute_growth_metrics(db, user)
        snapshot = {
            'score': metrics['score'],
            'drafts_approved': metrics['drafts_approved'],
            'manual_edits_count': metrics['manual_edits_count'],
        }
        upsert_career_stage(db, user, clean, reason=data.reason or '主动切换职业级别', metrics_snapshot=snapshot)
        audit(db, user, f'切换职业级别为{stage_meta(clean)["label"]}', user.id)
        return {
            **get_user_career_summary(db, user),
            'stages': public_stage_list(),
        }

    @app.post('/api/career/analyze')
    def analyze_career(data: AnalyzeGrowthInput, user=Depends(current), db=Depends(get_db)):
        return analyze_user_growth(
            db,
            user,
            app=app,
            use_llm=bool(data.use_llm),
            target_stage=data.target_stage,
        )

    @app.get('/api/career/starter-template')
    def starter_template(stage: str = 'novice', industry: str = '', user=Depends(current)):
        return build_stage_starter_answers(stage, industry=industry, user_name=user.name or user.username)

    @app.post('/api/career/apply-upgrade')
    def apply_career_upgrade(data: ApplyUpgradeInput, user=Depends(current), db=Depends(get_db)):
        from .writer_profiles import (
            change,
            compiled_fields,
            editable,
            get_writer,
            revision,
            sync_owner_manual_knowledge,
            validate_answers,
            writer_view,
        )

        target = normalize_career_stage(data.target_stage)
        if not target:
            raise HTTPException(422, '目标职业级别无效')

        metrics = compute_growth_metrics(db, user)
        if user.role != 'admin':
            rec = get_career_record(db, user.id)
            cur_stage = normalize_career_stage((rec.payload or {}).get('stage')) if rec else None
            max_allowed_idx = max(
                stage_index(metrics['recommended_stage']),
                stage_index(cur_stage) if cur_stage else 0,
            )
            if stage_index(target) > max_allowed_idx:
                raise HTTPException(403, '当前内容沉淀尚未达到该阶段解锁条件，请继续使用系统积累成长值后由系统引领进阶')

        snapshot = {
            'score': metrics['score'],
            'drafts_approved': metrics['drafts_approved'],
            'manual_edits_count': metrics['manual_edits_count'],
            'published_or_assets_count': metrics['published_or_assets_count'],
        }
        upsert_career_stage(
            db,
            user,
            target,
            reason=f'基于内容沉淀分析升级至「{CAREER_STAGES[target]["label"]}」',
            metrics_snapshot=snapshot,
        )

        updated_writer = None
        writer_row = None
        if data.writer_id:
            writer_row = get_writer(db, user, data.writer_id, write=True)
            editable(user, writer_row)
            if data.expected_version is not None:
                revision(writer_row, data.expected_version)
        elif metrics.get('latest_writer') is not None:
            cand = metrics['latest_writer']
            if can_record(db, user, cand, write=True) and (cand.payload or {}).get('status') != 'archived':
                try:
                    editable(user, cand)
                    writer_row = cand
                except HTTPException:
                    writer_row = None

        if writer_row is not None and (data.answers_patch or (writer_row.payload or {}).get('career_stage') != target):
            cur_payload = writer_row.payload or {}
            cur_answers = list(cur_payload.get('answers') or [])
            merged_answers = [str(cur_answers[i] if i < len(cur_answers) else '').strip() for i in range(12)]
            allowed_indices = set(stage_visible_indices(target))
            for k, val in (data.answers_patch or {}).items():
                try:
                    idx = int(k)
                except ValueError:
                    continue
                if 0 <= idx < 12 and isinstance(val, str) and val.strip():
                    if user.role == 'admin' or idx in allowed_indices:
                        merged_answers[idx] = val.strip()[:5000]
            # Fill stage defaults only for blank entries
            for d_idx, d_val in (CAREER_STAGES[target].get('default_answers') or {}).items():
                if not merged_answers[int(d_idx)]:
                    merged_answers[int(d_idx)] = d_val

            validated, limit = validate_answers(merged_answers, complete=False, career_stage=target)
            patch_fields: dict[str, Any] = {
                'answers': validated,
                'word_limit': limit,
                'career_stage': target,
            }
            req_indices = stage_required_indices(target, (0, 1, 2, 4, 6, 7))
            can_compile = bool(data.regenerate_manual and all(validated[i] for i in req_indices))
            if can_compile:
                active = user.role in ('admin', 'leader')
                patch_fields['status'] = 'active' if active else 'compiled'
                if active:
                    patch_fields['approved_by'] = user.id
                patch_fields.update(
                    compiled_fields(
                        db,
                        db.get(User, writer_row.owner_id) or user,
                        writer_row.id,
                        {**cur_payload, **patch_fields},
                    )
                )
            else:
                patch_fields['status'] = 'stale' if cur_payload.get('skill_text') else 'draft'
            change(writer_row, patch_fields)
            sync_owner_manual_knowledge(db, writer_row)
            updated_writer = writer_view(db, user, writer_row)

        audit(db, user, f'升级老板人设至{CAREER_STAGES[target]["label"]}', writer_row.id if writer_row else user.id)
        return {
            'profile': get_user_career_summary(db, user),
            'writer': updated_writer,
        }
