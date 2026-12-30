"""Isolated SQLite WAL database and action catalog for the Blnk-backed credits system."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import sqlite3
from typing import Any
from uuid import uuid4
import weakref

from sqlalchemy import Boolean, Float, Integer, JSON, String, Text, create_engine, event
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from sqlalchemy.pool import NullPool

CREDITS_PRECISION = 100
CREDITS_CURRENCY = 'CREDITS'
LEDGER_NAME = 'acquisition-credits'


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def new_id(prefix: str = '') -> str:
    raw = uuid4().hex
    return f'{prefix}_{raw}' if prefix else raw


def to_precise(amount: float | int | str) -> int:
    """Convert display credits (e.g. 10 or 1.25) to integer Blnk precise units (precision=100)."""
    return int(round(float(amount) * CREDITS_PRECISION))


def from_precise(precise: int | float | None) -> float:
    if not precise:
        return 0.0
    return round(int(precise) / CREDITS_PRECISION, 2)


# 9 consolidated business billing items (material collection merged into B01 per user confirmation;
# image generation B06 supports both per_image and per_call billing_unit).
ACTION_CATALOG: list[dict[str, Any]] = [
    {
        'action_key': 'biz_material_collect',
        'code': 'B01',
        'label': '素材采集',
        'category': '素材与研究',
        'description': '关键词搜索采集爆款素材、单条/批量补采素材评论（合并抖音/小红书/视频号）',
        'default_credits': 5.0,
        'billing_unit': 'per_call',
        'supports_per_unit': False,
        'supports_personal_channel': False,
        'ai_usage': '可选（开启人设AI过滤时调用文本模型，整次合并记1次）',
        'external_usage': 'TikHub（抖音/小红书/视频号）+ 备源容灾 + 可选飞书同步',
        'hold_ttl_minutes': 30,
    },
    {
        'action_key': 'biz_transcript_extract',
        'code': 'B02',
        'label': '文案转写',
        'category': '素材与研究',
        'description': '视频素材语音逐字稿提取（含自动入队转写与手动提取）',
        'default_credits': 2.0,
        'billing_unit': 'per_call',
        'supports_per_unit': False,
        'supports_personal_channel': False,
        'ai_usage': '优先本机 Whisper（免费）；未装本地时调云端 ASR',
        'external_usage': '平台视频 CDN + TikHub 直链刷新 + 飞书回写',
        'hold_ttl_minutes': 35,
    },
    {
        'action_key': 'biz_ai_copywriting',
        'code': 'B03',
        'label': 'AI 文案生成 / 复写 / 改稿',
        'category': '内容生产',
        'description': '素材调用写手、通用写稿、稿件二创改编、辅助分析及一稿多发每篇衍生子稿',
        'default_credits': 5.0,
        'billing_unit': 'per_call',
        'supports_per_unit': False,
        'supports_personal_channel': False,
        'ai_usage': '文本 LLM（api.apikey.fan，异常重试合并记1次）',
        'external_usage': 'AI 中转站 + 图文贴可选免费网图匹配',
        'hold_ttl_minutes': 20,
    },
    {
        'action_key': 'biz_ai_review_fix',
        'code': 'B04',
        'label': 'AI 审稿一键改稿建议',
        'category': '内容生产',
        'description': '审稿页调用 AI 针对体检问题生成修改建议',
        'default_credits': 5.0,
        'billing_unit': 'per_call',
        'supports_per_unit': False,
        'supports_personal_channel': False,
        'ai_usage': '文本 LLM（1次）',
        'external_usage': 'AI 中转站（api.apikey.fan）',
        'hold_ttl_minutes': 5,
    },
    {
        'action_key': 'biz_ai_lead_review',
        'code': 'B05',
        'label': 'AI 线索批量语义复判',
        'category': '素材与研究',
        'description': '线索池批量 AI 复判意向（多批循环聚合记1次业务操作）',
        'default_credits': 5.0,
        'billing_unit': 'per_call',
        'supports_per_unit': False,
        'supports_personal_channel': False,
        'ai_usage': '文本 LLM（按每10条分批调用，合并记1次）',
        'external_usage': 'AI 中转站（api.apikey.fan）',
        'hold_ttl_minutes': 10,
    },
    {
        'action_key': 'biz_ai_image_generate',
        'code': 'B06',
        'label': 'AI 封面 / 配图生成',
        'category': '媒体制作',
        'description': '独立 AI 备选封面、视频任务单补高清封面、公众号 AI 封面与正文配图',
        'default_credits': 5.0,
        'billing_unit': 'per_image',
        'supports_per_unit': True,
        'supports_personal_channel': False,
        'ai_usage': '生图模型（1–4张，支持按张或按次计费）',
        'external_usage': 'AI 中转站（api.apikey.fan/v1/images/generations）',
        'hold_ttl_minutes': 20,
    },
    {
        'action_key': 'biz_video_generate',
        'code': 'B07',
        'label': 'AI 短视频生成（像素 / 蓝书）',
        'category': '媒体制作',
        'description': '生成完整像素风或蓝书信息图解短视频（含配音、AI导演与渲染）',
        'default_credits': 15.0,
        'billing_unit': 'per_call',
        'supports_per_unit': False,
        'supports_personal_channel': True,
        'ai_usage': 'MiniMax TTS + 文本 LLM 导演 + 可选封面生图/蝉镜转场',
        'external_usage': 'MiniMax + AI 中转站 + 可选蝉镜',
        'hold_ttl_minutes': 120,
    },
    {
        'action_key': 'biz_digital_human_video',
        'code': 'B08',
        'label': '蝉镜数字人口播视频',
        'category': '媒体制作',
        'description': '蝉镜开放平台直连或 Agent MCP 生成数字人口播视频',
        'default_credits': 30.0,
        'billing_unit': 'per_call',
        'supports_per_unit': False,
        'supports_personal_channel': True,
        'ai_usage': 'MiniMax TTS + 蝉镜数字人 + 可选封面生图',
        'external_usage': '蝉镜开放平台/MCP + MiniMax + 可选 AI 中转站',
        'hold_ttl_minutes': 120,
    },
    {
        'action_key': 'biz_voice_clone',
        'code': 'B09',
        'label': 'AI 专属声音克隆',
        'category': '个人配置',
        'description': '个人配置上传参考音频克隆 MiniMax 专属音色',
        'default_credits': 10.0,
        'billing_unit': 'per_call',
        'supports_per_unit': False,
        'supports_personal_channel': True,
        'ai_usage': 'MiniMax 音频上传 + voice_clone',
        'external_usage': 'MiniMax API（api.minimaxi.com）',
        'hold_ttl_minutes': 10,
    },
]

ACTION_CATALOG_BY_KEY = {item['action_key']: item for item in ACTION_CATALOG}

NON_BILLABLE_LABELS = {
    'non_billable_persona_calibrate': '搜词AI校准（收费外）',
    'non_billable_link_import': '链接导入素材（收费外）',
    'non_billable_author_refresh': '博主导入与资料刷新（收费外）',
    'non_billable_topic_keywords': '评论提炼搜词（收费外）',
    'non_billable_rule_extract': '规则AI提炼与指南（收费外）',
    'non_billable_voice_preview': '音色在线试听（收费外）',
    'non_billable_web_images': '联网搜图与配图（收费外）',
    'non_billable_kb_images': '知识库老板人设采图（收费外）',
    'non_billable_feishu_sync': '飞书同步与敏感词刷新（收费外）',
    'non_billable_wechat_layout': '公众号参考链接排版分析（收费外）',
    'non_billable_ops_vcat': '运营中心小V猫操作（收费外）',
    'non_billable_ops_wechat': '微信公众号官方操作（收费外）',
    'non_billable_admin_op': '管理员操作外部调用（收费外）',
}


def default_action_configs() -> dict[str, dict[str, Any]]:
    configs: dict[str, dict[str, Any]] = {}
    for item in ACTION_CATALOG:
        configs[item['action_key']] = {
            'enabled': True,
            'credits': item['default_credits'],
            'billing_unit': item['billing_unit'],
            'personal_override_mode': 'inherit_global',  # inherit_global | percent | fixed
            'personal_percent': 0.0,
            'personal_fixed_credits': 0.0,
        }
    return configs


class CreditsBase(DeclarativeBase):
    pass


class CreditRuleConfig(CreditsBase):
    __tablename__ = 'credit_rules_config'
    id: Mapped[str] = mapped_column(String, primary_key=True, default='default')
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    fail_open: Mapped[bool] = mapped_column(Boolean, default=True)
    blnk_ledger_id: Mapped[str | None] = mapped_column(String, nullable=True)
    new_user_default_precise: Mapped[int] = mapped_column(Integer, default=10000)
    non_official_ratio: Mapped[float] = mapped_column(Float, default=0.0)
    rounding_mode: Mapped[str] = mapped_column(String, default='round_2')  # round_2 | ceil | round
    action_configs_json: Mapped[dict] = mapped_column(JSON, default=default_action_configs)
    updated_at: Mapped[str] = mapped_column(String, default=utc_now_iso)


class UserBlnkAccount(CreditsBase):
    __tablename__ = 'user_blnk_accounts'
    user_id: Mapped[str] = mapped_column(String, primary_key=True)
    blnk_balance_id: Mapped[str] = mapped_column(String, unique=True, index=True)
    blnk_ledger_id: Mapped[str] = mapped_column(String)
    cached_balance_precise: Mapped[int] = mapped_column(Integer, default=0)
    cached_inflight_precise: Mapped[int] = mapped_column(Integer, default=0)
    initialized_at: Mapped[str | None] = mapped_column(String, nullable=True)
    updated_at: Mapped[str] = mapped_column(String, default=utc_now_iso)


class CreditTxMirror(CreditsBase):
    __tablename__ = 'credit_tx_mirror'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    blnk_tx_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    idempotency_key: Mapped[str] = mapped_column(String, unique=True, index=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    user_role: Mapped[str] = mapped_column(String, default='member')
    team_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    entry_type: Mapped[str] = mapped_column(String, index=True)
    status: Mapped[str] = mapped_column(String, default='APPLIED', index=True)
    action_key: Mapped[str] = mapped_column(String, default='', index=True)
    action_label: Mapped[str] = mapped_column(String, default='')
    channel_mode: Mapped[str] = mapped_column(String, default='platform_official')
    op_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    amount_precise: Mapped[int] = mapped_column(Integer, default=0)
    signed_delta_precise: Mapped[int] = mapped_column(Integer, default=0)
    balance_after_precise: Mapped[int] = mapped_column(Integer, default=0)
    lost_credits_precise: Mapped[int] = mapped_column(Integer, default=0)
    operator_id: Mapped[str | None] = mapped_column(String, nullable=True)
    remark: Mapped[str] = mapped_column(Text, default='')
    created_at: Mapped[str] = mapped_column(String, default=utc_now_iso, index=True)
    settled_at: Mapped[str | None] = mapped_column(String, nullable=True)


class ExternalOpRecord(CreditsBase):
    __tablename__ = 'external_op_records'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, index=True)
    user_role: Mapped[str] = mapped_column(String, default='member')
    team_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    action_key: Mapped[str] = mapped_column(String, index=True)
    action_label: Mapped[str] = mapped_column(String, default='')
    ref_kind: Mapped[str] = mapped_column(String, default='')
    ref_id: Mapped[str] = mapped_column(String, default='', index=True)
    has_external_usage: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    billing_status: Mapped[str] = mapped_column(String, default='NON_BILLABLE', index=True)  # BILLED | NON_BILLABLE | FAILED_WAIVED
    op_status: Mapped[str] = mapped_column(String, default='running', index=True)  # running | succeeded | partial | failed | cancelled
    channel_mode: Mapped[str] = mapped_column(String, default='platform_official')
    billed_precise: Mapped[int] = mapped_column(Integer, default=0)
    lost_precise: Mapped[int] = mapped_column(Integer, default=0)
    blnk_tx_id: Mapped[str | None] = mapped_column(String, nullable=True, index=True)
    hold_expires_at: Mapped[str | None] = mapped_column(String, nullable=True)
    sub_call_count: Mapped[int] = mapped_column(Integer, default=0)
    providers_json: Mapped[list] = mapped_column(JSON, default=list)
    usage_summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    ai_cost_cny: Mapped[float | None] = mapped_column(Float, nullable=True)
    external_cost_cny: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_cost_cny: Mapped[float | None] = mapped_column(Float, nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[str] = mapped_column(String, default=utc_now_iso, index=True)
    finished_at: Mapped[str | None] = mapped_column(String, nullable=True)


class ExternalSubCall(CreditsBase):
    __tablename__ = 'external_sub_calls'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    op_id: Mapped[str] = mapped_column(String, index=True)
    provider: Mapped[str] = mapped_column(String, index=True)
    endpoint: Mapped[str] = mapped_column(String, default='')
    model: Mapped[str] = mapped_column(String, default='')
    credential_scope: Mapped[str] = mapped_column(String, default='system')  # system | personal
    request_id: Mapped[str] = mapped_column(String, default='')
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_read_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cache_write_tokens: Mapped[int] = mapped_column(Integer, default=0)
    units: Mapped[float] = mapped_column(Float, default=0.0)
    unit_type: Mapped[str] = mapped_column(String, default='calls')  # tokens | images | chars | seconds | calls
    http_status: Mapped[int] = mapped_column(Integer, default=200)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    driver_cost_raw: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=utc_now_iso, index=True)


class ProviderFundingBatch(CreditsBase):
    __tablename__ = 'provider_funding_batches'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    provider: Mapped[str] = mapped_column(String, index=True)
    purchase_date: Mapped[str] = mapped_column(String, index=True)
    billing_mode: Mapped[str] = mapped_column(String, default='prepaid_quota')  # prepaid_quota | subscription
    paid_cny: Mapped[float] = mapped_column(Float, default=0.0)
    granted_units: Mapped[float] = mapped_column(Float, default=0.0)
    unit_name: Mapped[str] = mapped_column(String, default='USD')
    valid_from: Mapped[str | None] = mapped_column(String, nullable=True)
    valid_until: Mapped[str | None] = mapped_column(String, nullable=True)
    effective_cny_per_unit: Mapped[float] = mapped_column(Float, default=0.0)
    remark: Mapped[str] = mapped_column(Text, default='')
    created_by: Mapped[str | None] = mapped_column(String, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=utc_now_iso)


class ProviderReconcileSnapshot(CreditsBase):
    __tablename__ = 'provider_reconcile_snapshots'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    date: Mapped[str] = mapped_column(String, index=True)
    provider: Mapped[str] = mapped_column(String, index=True)
    remote_balance: Mapped[float | None] = mapped_column(Float, nullable=True)
    remote_unit: Mapped[str] = mapped_column(String, default='')
    remote_daily_cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    raw_summary_json: Mapped[dict] = mapped_column(JSON, default=dict)
    synced_at: Mapped[str] = mapped_column(String, default=utc_now_iso)


class CreditsCompensation(CreditsBase):
    __tablename__ = 'credits_compensations'
    id: Mapped[str] = mapped_column(String, primary_key=True)
    kind: Mapped[str] = mapped_column(String, index=True)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String, default='pending', index=True)  # pending | resolved | failed
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(String, default=utc_now_iso)
    resolved_at: Mapped[str | None] = mapped_column(String, nullable=True)


def _close_quietly(conn) -> None:
    try:
        conn.close()
    except Exception:
        pass


def credits_database(path: Path | str):
    import os
    is_memory = str(path) == ':memory:'
    fast_sqlite = os.environ.get('ACQUISITION_TEST_FAST_SQLITE') == '1'
    engine_kwargs: dict[str, Any] = {'connect_args': {'check_same_thread': False, 'timeout': 30}}
    if not is_memory:
        engine_kwargs['poolclass'] = NullPool
    engine = create_engine(f'sqlite:///{path}', **engine_kwargs)

    @event.listens_for(engine, 'connect')
    def configure(dbapi, _):
        dbapi.execute('PRAGMA busy_timeout=30000')
        dbapi.execute('PRAGMA synchronous=OFF' if fast_sqlite else 'PRAGMA synchronous=NORMAL')
        dbapi.execute('PRAGMA foreign_keys=ON')
        dbapi.execute('PRAGMA temp_store=MEMORY')

    if not is_memory:
        with engine.connect() as conn:
            conn.exec_driver_sql('PRAGMA journal_mode=WAL')
            conn.exec_driver_sql('PRAGMA wal_autocheckpoint=1000')

    CreditsBase.metadata.create_all(engine)

    if not is_memory:
        anchor = sqlite3.connect(str(path), check_same_thread=False, timeout=30)
        anchor.execute('SELECT count(*) FROM sqlite_master').fetchone()
        anchor.commit()
        engine._wal_anchor = anchor  # type: ignore[attr-defined]
        weakref.finalize(engine, _close_quietly, anchor)
        orig_dispose = engine.dispose

        def _dispose_with_anchor(close: bool = True) -> None:
            _close_quietly(anchor)
            orig_dispose(close=close)

        engine.dispose = _dispose_with_anchor  # type: ignore[method-assign]

    Session = sessionmaker(engine, expire_on_commit=False)
    with Session() as db:
        cfg = db.get(CreditRuleConfig, 'default')
        if not cfg:
            db.add(CreditRuleConfig(id='default', action_configs_json=default_action_configs()))
            db.commit()
        else:
            merged = default_action_configs()
            existing = dict(cfg.action_configs_json or {})
            changed = False
            for k, v in merged.items():
                if k not in existing:
                    existing[k] = v
                    changed = True
            if changed:
                cfg.action_configs_json = existing
                cfg.updated_at = utc_now_iso()
                db.commit()
    return engine, Session
