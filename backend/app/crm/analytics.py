"""Executive CRM & cross-system business operations analytics engine."""
from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from ..db import PublishedPost, Record, business_today, live_record
from ..knowledge import shared_documents
from ..knowledge_categories import is_customer_category
from ..security import can_ip, can_record
from .service import (
    CUSTOMER_SOURCES,
    DEAL_STATUSES,
    FOLLOW_GRADE_OPTIONS,
    POLICY_CATEGORIES,
    PROPOSAL_NEEDS,
    local_now_seconds,
    normalize_follow_grade,
    visible_crm,
)

SHANGHAI_TZ = ZoneInfo('Asia/Shanghai')
VALID_PERIODS = ('day', 'month', 'quarter', 'year')
DEFAULT_SPAN_BY_PERIOD = {
    'day': 14,
    'month': 12,
    'quarter': 8,
    'year': 5,
}
SPAN_BOUNDS_BY_PERIOD = {
    'day': (7, 60),
    'month': (3, 24),
    'quarter': (4, 16),
    'year': (3, 10),
}


def _add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + delta
    return total // 12, total % 12 + 1


def _parse_biz_date(val: Any) -> date | None:
    """Parse an ISO timestamp, YYYY-MM-DD string, or unix epoch into an Asia/Shanghai business date."""
    if val is None or val == '':
        return None
    if isinstance(val, datetime):
        dt = val if val.tzinfo else val.replace(tzinfo=timezone.utc)
        return dt.astimezone(SHANGHAI_TZ).date()
    if isinstance(val, date):
        return val
    if isinstance(val, (int, float)):
        ts = float(val)
        if ts > 1e12:
            ts /= 1000.0
        if ts <= 0:
            return None
        try:
            return datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(SHANGHAI_TZ).date()
        except (OSError, OverflowError, ValueError):
            return None
    raw = str(val).strip()
    if not raw:
        return None
    if len(raw) == 10 and raw[4] in ('-', '/') and raw[7] in ('-', '/'):
        try:
            return date.fromisoformat(raw.replace('/', '-'))
        except ValueError:
            return None
    try:
        iso_norm = raw.replace('Z', '+00:00')
        if 'T' in iso_norm:
            dt = datetime.fromisoformat(iso_norm)
            if dt.tzinfo is not None:
                return dt.astimezone(SHANGHAI_TZ).date()
            return dt.date()
        if ' ' in iso_norm and len(iso_norm) >= 10:
            return date.fromisoformat(iso_norm[:10].replace('/', '-'))
        return date.fromisoformat(iso_norm[:10].replace('/', '-'))
    except ValueError:
        return None


def _date_to_bucket_key(d: date | None, period: str) -> str | None:
    if d is None:
        return None
    if period == 'day':
        return d.isoformat()
    if period == 'month':
        return f'{d.year:04d}-{d.month:02d}'
    if period == 'quarter':
        q = (d.month - 1) // 3 + 1
        return f'{d.year:04d}-Q{q}'
    return f'{d.year:04d}'


def _build_window(period: str, span: int, offset: int, today_d: date) -> tuple[list[dict[str, str]], date, date, date, date, str, str]:
    """Return (buckets, cur_start, cur_end, prev_start, prev_end, range_label, prev_label)."""
    buckets: list[dict[str, str]] = []
    if period == 'day':
        end_d = today_d + timedelta(days=offset * span)
        start_d = end_d - timedelta(days=span - 1)
        prev_end = start_d - timedelta(days=1)
        prev_start = prev_end - timedelta(days=span - 1)
        for i in range(span):
            cur = start_d + timedelta(days=i)
            label = f'{cur.month}/{cur.day}'
            buckets.append({
                'key': cur.isoformat(),
                'label': label,
                'full_label': f'{cur.year}年{cur.month}月{cur.day}日',
                'start': cur.isoformat(),
                'end': cur.isoformat(),
            })
        range_label = f'{start_d.isoformat()} 至 {end_d.isoformat()}（{span}天）'
        prev_label = f'{prev_start.isoformat()} 至 {prev_end.isoformat()}'
        return buckets, start_d, end_d, prev_start, prev_end, range_label, prev_label

    if period == 'month':
        end_y, end_m = _add_months(today_d.year, today_d.month, offset * span)
        start_y, start_m = _add_months(end_y, end_m, -(span - 1))
        prev_end_y, prev_end_m = _add_months(start_y, start_m, -1)
        prev_start_y, prev_start_m = _add_months(prev_end_y, prev_end_m, -(span - 1))
        multi_year = start_y != end_y
        for i in range(span):
            y, m = _add_months(start_y, start_m, i)
            last_day = monthrange(y, m)[1]
            label = f'{str(y)[2:]}/{m}月' if (multi_year and (i == 0 or m == 1)) else f'{m}月'
            buckets.append({
                'key': f'{y:04d}-{m:02d}',
                'label': label,
                'full_label': f'{y}年{m}月',
                'start': f'{y:04d}-{m:02d}-01',
                'end': f'{y:04d}-{m:02d}-{last_day:02d}',
            })
        cur_start = date(start_y, start_m, 1)
        cur_end = date(end_y, end_m, monthrange(end_y, end_m)[1])
        prev_start = date(prev_start_y, prev_start_m, 1)
        prev_end = date(prev_end_y, prev_end_m, monthrange(prev_end_y, prev_end_m)[1])
        range_label = f'{start_y}年{start_m}月 – {end_y}年{end_m}月'
        prev_label = f'{prev_start_y}年{prev_start_m}月 – {prev_end_y}年{prev_end_m}月'
        return buckets, cur_start, cur_end, prev_start, prev_end, range_label, prev_label

    if period == 'quarter':
        cur_q_index = today_d.year * 4 + (today_d.month - 1) // 3
        end_qi = cur_q_index + offset * span
        start_qi = end_qi - (span - 1)
        prev_end_qi = start_qi - 1
        prev_start_qi = prev_end_qi - (span - 1)

        def _qi_bounds(qi: int) -> tuple[int, int, date, date]:
            y = qi // 4
            q = (qi % 4) + 1
            m_start = (q - 1) * 3 + 1
            m_end = m_start + 2
            return y, q, date(y, m_start, 1), date(y, m_end, monthrange(y, m_end)[1])

        for qi in range(start_qi, end_qi + 1):
            y, q, s_d, e_d = _qi_bounds(qi)
            buckets.append({
                'key': f'{y:04d}-Q{q}',
                'label': f'{str(y)[2:]} Q{q}',
                'full_label': f'{y}年第{q}季度',
                'start': s_d.isoformat(),
                'end': e_d.isoformat(),
            })
        sy, sq, cur_start, _ = _qi_bounds(start_qi)
        ey, eq, _, cur_end = _qi_bounds(end_qi)
        psy, psq, prev_start, _ = _qi_bounds(prev_start_qi)
        pey, peq, _, prev_end = _qi_bounds(prev_end_qi)
        range_label = f'{sy} Q{sq} – {ey} Q{eq}'
        prev_label = f'{psy} Q{psq} – {pey} Q{peq}'
        return buckets, cur_start, cur_end, prev_start, prev_end, range_label, prev_label

    # year
    end_y = today_d.year + offset * span
    start_y = end_y - (span - 1)
    prev_end_y = start_y - 1
    prev_start_y = prev_end_y - (span - 1)
    for y in range(start_y, end_y + 1):
        buckets.append({
            'key': f'{y:04d}',
            'label': f'{y}年',
            'full_label': f'{y}年度',
            'start': f'{y:04d}-01-01',
            'end': f'{y:04d}-12-31',
        })
    cur_start = date(start_y, 1, 1)
    cur_end = date(end_y, 12, 31)
    prev_start = date(prev_start_y, 1, 1)
    prev_end = date(prev_end_y, 12, 31)
    range_label = f'{start_y}年 – {end_y}年'
    prev_label = f'{prev_start_y}年 – {prev_end_y}年'
    return buckets, cur_start, cur_end, prev_start, prev_end, range_label, prev_label


def _delta_pct(cur: float, prev: float) -> float | None:
    if prev <= 0 and cur <= 0:
        return 0.0
    if prev <= 0:
        return 100.0
    return round(((cur - prev) / prev) * 100.0, 1)


def _visible_records(db, user, kind: str) -> list[Record]:
    rows = db.scalars(select(Record).where(Record.kind == kind))
    return [r for r in rows if live_record(r, kind) and can_record(db, user, r)]


def _normalize_source(raw: Any) -> str:
    src = str(raw or '').strip()
    if not src or src == '微信私域':
        return '未标注来源'
    return src


def _normalize_platform(raw: Any) -> str:
    val = str(raw or '').strip()
    low = val.lower()
    mapping = {
        'douyin': '抖音',
        '抖音': '抖音',
        'xiaohongshu': '小红书',
        'xhs': '小红书',
        '小红书': '小红书',
        'wechat': '公众号',
        'gzh': '公众号',
        '公众号': '公众号',
        'channels': '视频号',
        'shipinhao': '视频号',
        '视频号': '视频号',
        'moments': '朋友圈',
        '朋友圈': '朋友圈',
    }
    return mapping.get(low, val or '其他平台')


def _safe_float(val: Any) -> float:
    try:
        num = float(val or 0)
        return num if num > 0 else 0.0
    except (TypeError, ValueError):
        return 0.0


def _sorted_breakdown(
    counts: dict[str, float],
    *,
    preferred_order: tuple[str, ...] = (),
    round_digits: int = 0,
    keep_zero_order: bool = False,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for name in preferred_order:
        val = counts.get(name, 0.0)
        if val > 0 or keep_zero_order:
            items.append({
                'name': name,
                'value': round(val, round_digits) if round_digits else int(round(val)),
            })
            seen.add(name)
    rest = [(k, v) for k, v in counts.items() if k not in seen and v > 0]
    rest.sort(key=lambda kv: (-kv[1], kv[0]))
    for name, val in rest:
        items.append({
            'name': name,
            'value': round(val, round_digits) if round_digits else int(round(val)),
        })
    total = sum(float(i['value']) for i in items)
    for it in items:
        it['share'] = round((float(it['value']) / total) * 100.0, 1) if total > 0 else 0.0
    return items


def build_crm_analytics(
    db,
    user,
    *,
    period: str = 'month',
    span: int | None = None,
    offset: int = 0,
) -> dict[str, Any]:
    """Aggregate real-time CRM + acquisition business metrics across day/month/quarter/year buckets."""
    db.info.setdefault('_perm_memo', {'ip': {}, 'owner': {}})
    period_clean = period if period in VALID_PERIODS else 'month'
    lo, hi = SPAN_BOUNDS_BY_PERIOD[period_clean]
    if span is None:
        span_clean = DEFAULT_SPAN_BY_PERIOD[period_clean]
    else:
        span_clean = max(lo, min(hi, int(span)))
    offset_clean = max(-24, min(0, int(offset)))

    today_d = date.fromisoformat(business_today())
    buckets, cur_start, cur_end, prev_start, prev_end, range_label, prev_label = _build_window(
        period_clean, span_clean, offset_clean, today_d,
    )
    bucket_index = {b['key']: idx for idx, b in enumerate(buckets)}
    n_buckets = len(buckets)

    def _zeros_int() -> list[int]:
        return [0] * n_buckets

    def _zeros_float() -> list[float]:
        return [0.0] * n_buckets

    def _in_cur(d: date | None) -> bool:
        return d is not None and cur_start <= d <= cur_end

    def _in_prev(d: date | None) -> bool:
        return d is not None and prev_start <= d <= prev_end

    # Load visible CRM records
    customers = visible_crm(db, user, 'crm_customer')
    followups = visible_crm(db, user, 'crm_followup')
    policies = visible_crm(db, user, 'crm_policy')
    proposals = visible_crm(db, user, 'crm_proposal')
    medical_reports = visible_crm(db, user, 'crm_medical_report')
    crm_files = visible_crm(db, user, 'crm_file')
    sync_runs = visible_crm(db, user, 'crm_wechat_sync_run')

    # Load visible Acquisition records (cross-system business bridge)
    drafts = _visible_records(db, user, 'drafts')
    materials = _visible_records(db, user, 'materials')
    leads = _visible_records(db, user, 'leads')
    raw_posts = list(db.scalars(select(PublishedPost)))
    published_posts = [
        p for p in raw_posts
        if (user.role == 'admin') or (p.ip_id and can_ip(db, user, p.ip_id))
    ]
    customer_kb_docs = [
        d for d in shared_documents(db, user)
        if is_customer_category((d.payload or {}).get('category_id'), (d.payload or {}).get('category_path'))
    ]

    # Time-series arrays
    s_cust_new = _zeros_int()
    s_cust_active_sets: list[set[str]] = [set() for _ in range(n_buckets)]
    s_fu_total = _zeros_int()
    s_fu_wechat = _zeros_int()
    s_fu_manual = _zeros_int()
    s_pol_count = _zeros_int()
    s_premium = _zeros_float()
    s_prop_count = _zeros_int()
    s_med_count = _zeros_int()
    s_files_count = _zeros_int()
    s_sync_runs = _zeros_int()
    s_materials = _zeros_int()
    s_leads_eff = _zeros_int()
    s_drafts = _zeros_int()
    s_posts = _zeros_int()

    # Period vs prev totals for KPI deltas
    cur_cust_new = prev_cust_new = 0
    cur_fu = prev_fu = 0
    cur_pol = prev_pol = 0
    cur_prem = prev_prem = 0.0
    cur_deliv = prev_deliv = 0
    cur_acq = prev_acq = 0

    # Breakdowns (period & all)
    src_cur: dict[str, float] = {}
    src_all: dict[str, float] = {}
    lvl_cur: dict[str, float] = {}
    lvl_all: dict[str, float] = {}
    deal_cur: dict[str, float] = {}
    deal_all: dict[str, float] = {}
    prop_need_cur: dict[str, float] = {}
    prop_need_all: dict[str, float] = {}
    ctype_cur: dict[str, float] = {}
    ctype_all: dict[str, float] = {}
    pol_cat_prem_cur: dict[str, float] = {}
    pol_cat_prem_all: dict[str, float] = {}
    pol_cat_cnt_cur: dict[str, float] = {}
    pol_cat_cnt_all: dict[str, float] = {}
    pol_status_cur: dict[str, float] = {}
    pol_status_all: dict[str, float] = {}
    fu_chan_cur: dict[str, float] = {}
    fu_chan_all: dict[str, float] = {}
    platform_cur: dict[str, float] = {}
    platform_all: dict[str, float] = {}

    # Per-customer rollup for top customer leaderboard
    cust_rollup: dict[str, dict[str, Any]] = {}
    high_intent_total = 0
    deal_closed_total = 0
    active_customers_cur_set: set[str] = set()

    for c in customers:
        p = c.payload or {}
        d_created = _parse_biz_date(c.created_at)
        d_last = _parse_biz_date(p.get('last_contact_at'))
        src = _normalize_source(p.get('source'))
        grade = normalize_follow_grade(p.get('follow_level'))
        grade_label = f'{grade}级'
        deal = str(p.get('deal_status') or '潜在沟通').strip() or '潜在沟通'
        pneed = str(p.get('proposal_need') or '没聊到方案').strip() or '没聊到方案'
        ctype = str(p.get('customer_type') or '新客户').strip() or '新客户'

        if grade in ('S', 'A'):
            high_intent_total += 1
        if deal == '已成交':
            deal_closed_total += 1

        src_all[src] = src_all.get(src, 0) + 1
        lvl_all[grade_label] = lvl_all.get(grade_label, 0) + 1
        deal_all[deal] = deal_all.get(deal, 0) + 1
        prop_need_all[pneed] = prop_need_all.get(pneed, 0) + 1
        ctype_all[ctype] = ctype_all.get(ctype, 0) + 1

        if _in_cur(d_created):
            cur_cust_new += 1
            src_cur[src] = src_cur.get(src, 0) + 1
            lvl_cur[grade_label] = lvl_cur.get(grade_label, 0) + 1
            deal_cur[deal] = deal_cur.get(deal, 0) + 1
            prop_need_cur[pneed] = prop_need_cur.get(pneed, 0) + 1
            ctype_cur[ctype] = ctype_cur.get(ctype, 0) + 1
            bk = _date_to_bucket_key(d_created, period_clean)
            if bk in bucket_index:
                s_cust_new[bucket_index[bk]] += 1
        elif _in_prev(d_created):
            prev_cust_new += 1

        if _in_cur(d_last):
            active_customers_cur_set.add(c.id)
            bk_last = _date_to_bucket_key(d_last, period_clean)
            if bk_last in bucket_index:
                s_cust_active_sets[bucket_index[bk_last]].add(c.id)

        cust_rollup[c.id] = {
            'id': c.id,
            'name': str(p.get('name') or p.get('wechat_name') or '未命名客户'),
            'source': src,
            'follow_grade': grade,
            'deal_status': deal,
            'proposal_need': pneed,
            'last_contact_at': str(p.get('last_contact_at') or (c.created_at or '')[:10]),
            'annual_premium': 0.0,
            'policy_count': 0,
            'followup_count': 0,
            'deliverable_count': 0,
        }

    # Followups
    for fu in followups:
        p = fu.payload or {}
        d_fu = _parse_biz_date(p.get('contact_date')) or _parse_biz_date(fu.created_at)
        rtype = str(p.get('record_type') or 'manual').strip()
        is_wx = rtype in ('wechat_daily', 'wechat', 'wechat_chat')
        chan_label = '微信按天自动导入' if is_wx else '人工跟进纪要'
        cid = str(p.get('customer_id') or '')

        fu_chan_all[chan_label] = fu_chan_all.get(chan_label, 0) + 1
        if cid in cust_rollup:
            cust_rollup[cid]['followup_count'] += 1

        if _in_cur(d_fu):
            cur_fu += 1
            fu_chan_cur[chan_label] = fu_chan_cur.get(chan_label, 0) + 1
            if cid:
                active_customers_cur_set.add(cid)
            bk = _date_to_bucket_key(d_fu, period_clean)
            if bk in bucket_index:
                idx = bucket_index[bk]
                s_fu_total[idx] += 1
                if is_wx:
                    s_fu_wechat[idx] += 1
                else:
                    s_fu_manual[idx] += 1
                if cid:
                    s_cust_active_sets[idx].add(cid)
        elif _in_prev(d_fu):
            prev_fu += 1

    # Policies & renewals
    total_active_premium = 0.0
    total_active_policies = 0
    renewals_30d_count = 0
    renewals_30d_premium = 0.0
    soon_cutoff = today_d + timedelta(days=30)

    # Next 6 months renewal forecast buckets
    renewal_months: list[dict[str, Any]] = []
    renewal_map: dict[str, dict[str, Any]] = {}
    for m_off in range(6):
        ry, rm = _add_months(today_d.year, today_d.month, m_off)
        rkey = f'{ry:04d}-{rm:02d}'
        entry = {
            'key': rkey,
            'label': f'{str(ry)[2:]}/{rm}月' if (m_off == 0 or rm == 1) else f'{rm}月',
            'full_label': f'{ry}年{rm}月',
            'count': 0,
            'premium': 0.0,
        }
        renewal_months.append(entry)
        renewal_map[rkey] = entry

    for pol in policies:
        p = pol.payload or {}
        d_pol = _parse_biz_date(p.get('effective_date')) or _parse_biz_date(pol.created_at)
        d_ren = _parse_biz_date(p.get('renewal_date'))
        cat = str(p.get('category') or '其他').strip() or '其他'
        status = str(p.get('status') or '生效中').strip() or '生效中'
        prem = _safe_float(p.get('annual_premium'))
        cid = str(p.get('customer_id') or '')

        is_effective = status not in ('已退保', '已失效', '已终止')
        if is_effective:
            total_active_policies += 1
            total_active_premium += prem
            if cid in cust_rollup:
                cust_rollup[cid]['annual_premium'] = round(cust_rollup[cid]['annual_premium'] + prem, 2)
                cust_rollup[cid]['policy_count'] += 1

        pol_cat_cnt_all[cat] = pol_cat_cnt_all.get(cat, 0) + 1
        if is_effective:
            pol_cat_prem_all[cat] = pol_cat_prem_all.get(cat, 0.0) + prem
        pol_status_all[status] = pol_status_all.get(status, 0) + 1

        if _in_cur(d_pol):
            cur_pol += 1
            if is_effective:
                cur_prem += prem
                pol_cat_prem_cur[cat] = pol_cat_prem_cur.get(cat, 0.0) + prem
            pol_cat_cnt_cur[cat] = pol_cat_cnt_cur.get(cat, 0) + 1
            pol_status_cur[status] = pol_status_cur.get(status, 0) + 1
            bk = _date_to_bucket_key(d_pol, period_clean)
            if bk in bucket_index:
                idx = bucket_index[bk]
                s_pol_count[idx] += 1
                if is_effective:
                    s_premium[idx] = round(s_premium[idx] + prem, 2)
        elif _in_prev(d_pol):
            prev_pol += 1
            if is_effective:
                prev_prem += prem

        if is_effective and d_ren is not None:
            if today_d <= d_ren <= soon_cutoff:
                renewals_30d_count += 1
                renewals_30d_premium += prem
            rkey = f'{d_ren.year:04d}-{d_ren.month:02d}'
            if rkey in renewal_map:
                renewal_map[rkey]['count'] += 1
                renewal_map[rkey]['premium'] = round(renewal_map[rkey]['premium'] + prem, 2)

    # Deliverables: proposals + medical reports + archived customer files
    for prop in proposals:
        p = prop.payload or {}
        d_prop = _parse_biz_date(prop.created_at)
        cid = str(p.get('customer_id') or '')
        if cid in cust_rollup:
            cust_rollup[cid]['deliverable_count'] += 1
        if _in_cur(d_prop):
            cur_deliv += 1
            bk = _date_to_bucket_key(d_prop, period_clean)
            if bk in bucket_index:
                s_prop_count[bucket_index[bk]] += 1
        elif _in_prev(d_prop):
            prev_deliv += 1

    for med in medical_reports:
        p = med.payload or {}
        d_med = _parse_biz_date(p.get('report_date')) or _parse_biz_date(med.created_at)
        cid = str(p.get('customer_id') or '')
        if cid in cust_rollup:
            cust_rollup[cid]['deliverable_count'] += 1
        if _in_cur(d_med):
            cur_deliv += 1
            bk = _date_to_bucket_key(d_med, period_clean)
            if bk in bucket_index:
                s_med_count[bucket_index[bk]] += 1
        elif _in_prev(d_med):
            prev_deliv += 1

    for frow in crm_files:
        d_f = _parse_biz_date(frow.created_at)
        if _in_cur(d_f):
            bk = _date_to_bucket_key(d_f, period_clean)
            if bk in bucket_index:
                s_files_count[bucket_index[bk]] += 1

    for srun in sync_runs:
        p = srun.payload or {}
        d_sr = _parse_biz_date(p.get('synced_at')) or _parse_biz_date(srun.created_at)
        if _in_cur(d_sr):
            bk = _date_to_bucket_key(d_sr, period_clean)
            if bk in bucket_index:
                s_sync_runs[bucket_index[bk]] += 1

    # Cross-system Acquisition metrics (materials, effective leads, drafts, published posts)
    for m in materials:
        p = m.payload or {}
        d_m = _parse_biz_date(p.get('collected_at')) or _parse_biz_date(m.created_at)
        plat = _normalize_platform(p.get('platform'))
        platform_all[plat] = platform_all.get(plat, 0) + 1
        if _in_cur(d_m):
            platform_cur[plat] = platform_cur.get(plat, 0) + 1
            bk = _date_to_bucket_key(d_m, period_clean)
            if bk in bucket_index:
                s_materials[bucket_index[bk]] += 1

    effective_leads_total = 0
    for ld in leads:
        p = ld.payload or {}
        if not p.get('effective_demand'):
            continue
        effective_leads_total += 1
        d_ld = _parse_biz_date(p.get('collected_at')) or _parse_biz_date(ld.created_at)
        if _in_cur(d_ld):
            bk = _date_to_bucket_key(d_ld, period_clean)
            if bk in bucket_index:
                s_leads_eff[bucket_index[bk]] += 1

    for dr in drafts:
        d_dr = _parse_biz_date(dr.created_at)
        if _in_cur(d_dr):
            cur_acq += 1
            bk = _date_to_bucket_key(d_dr, period_clean)
            if bk in bucket_index:
                s_drafts[bucket_index[bk]] += 1
        elif _in_prev(d_dr):
            prev_acq += 1

    for pp in published_posts:
        d_pp = _parse_biz_date(pp.post_time_utc) or _parse_biz_date(pp.created_at)
        plat = _normalize_platform(pp.platform)
        platform_all[plat] = platform_all.get(plat, 0) + 1
        if _in_cur(d_pp):
            cur_acq += 1
            platform_cur[plat] = platform_cur.get(plat, 0) + 1
            bk = _date_to_bucket_key(d_pp, period_clean)
            if bk in bucket_index:
                s_posts[bucket_index[bk]] += 1
        elif _in_prev(d_pp):
            prev_acq += 1

    s_cust_active = [len(st) for st in s_cust_active_sets]
    s_deliv_total = [s_prop_count[i] + s_med_count[i] for i in range(n_buckets)]
    s_acq_total = [s_drafts[i] + s_posts[i] for i in range(n_buckets)]

    total_customers = len(customers)
    total_deliverables = len(proposals) + len(medical_reports)
    total_acq_outputs = len(drafts) + len(published_posts)

    kpis = [
        {
            'id': 'customers',
            'title': '本期新增客户',
            'value': cur_cust_new,
            'unit': '位',
            'total': total_customers,
            'total_label': '在管客户总数',
            'prev_value': prev_cust_new,
            'delta_pct': _delta_pct(cur_cust_new, prev_cust_new),
            'accent': 'jade',
            'sparkline': s_cust_new,
        },
        {
            'id': 'followups',
            'title': '本期有效跟进',
            'value': cur_fu,
            'unit': '次',
            'total': len(followups),
            'total_label': '累计跟进记录',
            'prev_value': prev_fu,
            'delta_pct': _delta_pct(cur_fu, prev_fu),
            'accent': 'sapphire',
            'sparkline': s_fu_total,
        },
        {
            'id': 'premium',
            'title': '本期保单保费',
            'value': round(cur_prem, 2),
            'unit': '元',
            'is_currency': True,
            'total': round(total_active_premium, 2),
            'total_label': '生效年缴总保费',
            'prev_value': round(prev_prem, 2),
            'delta_pct': _delta_pct(cur_prem, prev_prem),
            'accent': 'gold',
            'sparkline': s_premium,
        },
        {
            'id': 'policies',
            'title': '本期保单件数',
            'value': cur_pol,
            'unit': '单',
            'total': total_active_policies,
            'total_label': '生效在管保单',
            'prev_value': prev_pol,
            'delta_pct': _delta_pct(cur_pol, prev_pol),
            'accent': 'coral',
            'sparkline': s_pol_count,
        },
        {
            'id': 'deliverables',
            'title': '方案与体检交付',
            'value': cur_deliv,
            'unit': '份',
            'total': total_deliverables,
            'total_label': '累计专业交付',
            'prev_value': prev_deliv,
            'delta_pct': _delta_pct(cur_deliv, prev_deliv),
            'accent': 'violet',
            'sparkline': s_deliv_total,
        },
        {
            'id': 'acquisition',
            'title': '公域内容产出',
            'value': cur_acq,
            'unit': '篇',
            'total': total_acq_outputs,
            'total_label': '累计内容产出',
            'prev_value': prev_acq,
            'delta_pct': _delta_pct(cur_acq, prev_acq),
            'accent': 'cyan',
            'sparkline': s_acq_total,
        },
    ]

    top_customers = sorted(
        cust_rollup.values(),
        key=lambda x: (-x['annual_premium'], -x['followup_count'], -x['deliverable_count'], x['name']),
    )[:8]

    health_metrics = {
        'high_intent_count': high_intent_total,
        'high_intent_rate': round((high_intent_total / total_customers) * 100.0, 1) if total_customers else 0.0,
        'deal_closed_count': deal_closed_total,
        'deal_conversion_rate': round((deal_closed_total / total_customers) * 100.0, 1) if total_customers else 0.0,
        'avg_premium_per_customer': round(total_active_premium / total_customers, 2) if total_customers else 0.0,
        'avg_followups_per_customer': round(len(followups) / total_customers, 1) if total_customers else 0.0,
        'active_customer_count': len(active_customers_cur_set),
        'active_customer_rate': round((len(active_customers_cur_set) / total_customers) * 100.0, 1) if total_customers else 0.0,
        'renewals_30d_count': renewals_30d_count,
        'renewals_30d_premium': round(renewals_30d_premium, 2),
        'kb_archive_docs': len(customer_kb_docs),
        'crm_files_total': len(crm_files),
        'effective_leads_total': effective_leads_total,
    }

    grade_order = tuple(f'{g}级' for g in FOLLOW_GRADE_OPTIONS)
    return {
        'period': period_clean,
        'span': span_clean,
        'offset': offset_clean,
        'range': {
            'start': cur_start.isoformat(),
            'end': cur_end.isoformat(),
            'label': range_label,
            'prev_label': prev_label,
            'can_next': offset_clean < 0,
        },
        'buckets': buckets,
        'kpis': kpis,
        'series': {
            'customers_new': s_cust_new,
            'customers_active': s_cust_active,
            'followups_total': s_fu_total,
            'followups_wechat': s_fu_wechat,
            'followups_manual': s_fu_manual,
            'policies_count': s_pol_count,
            'premium_amount': s_premium,
            'proposals_count': s_prop_count,
            'medical_reports_count': s_med_count,
            'deliverables_total': s_deliv_total,
            'files_count': s_files_count,
            'sync_runs_count': s_sync_runs,
            'materials_count': s_materials,
            'leads_effective_count': s_leads_eff,
            'drafts_count': s_drafts,
            'published_posts_count': s_posts,
        },
        'breakdowns': {
            'source': {
                'period': _sorted_breakdown(src_cur, preferred_order=CUSTOMER_SOURCES),
                'all': _sorted_breakdown(src_all, preferred_order=CUSTOMER_SOURCES),
            },
            'follow_level': {
                'period': _sorted_breakdown(lvl_cur, preferred_order=grade_order, keep_zero_order=False),
                'all': _sorted_breakdown(lvl_all, preferred_order=grade_order, keep_zero_order=False),
            },
            'deal_status': {
                'period': _sorted_breakdown(deal_cur, preferred_order=DEAL_STATUSES),
                'all': _sorted_breakdown(deal_all, preferred_order=DEAL_STATUSES),
            },
            'proposal_need': {
                'period': _sorted_breakdown(prop_need_cur, preferred_order=PROPOSAL_NEEDS),
                'all': _sorted_breakdown(prop_need_all, preferred_order=PROPOSAL_NEEDS),
            },
            'customer_type': {
                'period': _sorted_breakdown(ctype_cur, preferred_order=('新客户', '老客户')),
                'all': _sorted_breakdown(ctype_all, preferred_order=('新客户', '老客户')),
            },
            'policy_category_premium': {
                'period': _sorted_breakdown(pol_cat_prem_cur, preferred_order=POLICY_CATEGORIES, round_digits=2),
                'all': _sorted_breakdown(pol_cat_prem_all, preferred_order=POLICY_CATEGORIES, round_digits=2),
            },
            'policy_category_count': {
                'period': _sorted_breakdown(pol_cat_cnt_cur, preferred_order=POLICY_CATEGORIES),
                'all': _sorted_breakdown(pol_cat_cnt_all, preferred_order=POLICY_CATEGORIES),
            },
            'policy_status': {
                'period': _sorted_breakdown(pol_status_cur, preferred_order=('生效中', '待续保', '已退保', '已失效')),
                'all': _sorted_breakdown(pol_status_all, preferred_order=('生效中', '待续保', '已退保', '已失效')),
            },
            'followup_channel': {
                'period': _sorted_breakdown(fu_chan_cur, preferred_order=('微信按天自动导入', '人工跟进纪要')),
                'all': _sorted_breakdown(fu_chan_all, preferred_order=('微信按天自动导入', '人工跟进纪要')),
            },
            'content_platform': {
                'period': _sorted_breakdown(platform_cur, preferred_order=('抖音', '小红书', '视频号', '公众号', '朋友圈')),
                'all': _sorted_breakdown(platform_all, preferred_order=('抖音', '小红书', '视频号', '公众号', '朋友圈')),
            },
        },
        'renewals_schedule': renewal_months,
        'top_customers': top_customers,
        'health_metrics': health_metrics,
        'generated_at': local_now_seconds(),
    }
