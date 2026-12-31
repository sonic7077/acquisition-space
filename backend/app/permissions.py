"""Feature grants, applied in addition to record and action permissions."""
from fastapi import HTTPException

from .db import Record

FEATURES = {
    'dashboard': ('工作台', '总览'),
    'materials': ('选题库', '内容生产'),
    'authors': ('对标博主', '内容生产'),
    'drafts': ('审稿', '内容生产'),
    'assets': ('待发布任务', '内容生产'),
    'ops-accounts': ('账号与授权', '运营'),
    'ops-challenges': ('授权中心', '运营'),
    'ops-calendar': ('发布日历', '运营'),
    'ops-tasks': ('发布任务', '运营'),
    'ops-posts': ('作品与数据', '运营'),
    'ops-interactions': ('评论与私信', '运营'),
    'ops-monitors': ('监控与告警', '运营'),
    'reports': ('数据复盘', '结果'),
    'knowledge': ('知识库', '内容基础'),
    'writers': ('规则管理', '内容基础'),
    'help': ('使用说明', '内容基础'),
    'crm-customers': ('客户档案与跟进', '客户关系管理'),
    'crm-overview': ('客户看板', '客户关系管理'),
    'crm-analytics': ('经营看板', '客户关系管理'),
    'crm-wechat-sync': ('微信与WorkBuddy同步', '客户关系管理'),
    'crm-resources': ('客户常用资料', '客户关系管理'),
}
ROLE_PERMISSIONS_ID = 'role-permissions'
BUSINESS_ROLES = ('leader', 'member')

_RECORD_FEATURES = {
    'authors': 'authors', 'materials': 'materials', 'needs': 'materials',
    'leads': 'materials', 'rules': 'writers', 'metrics': 'reports',
}
_FEATURE_BY_RESOURCE = {
    'collection': 'materials', 'discovery': 'materials', 'materials': 'materials',
    'authors': 'authors', 'drafts': 'drafts', 'assets': 'assets', 'schedules': 'ops-tasks',
    'knowledge': 'knowledge', 'writers': 'writers', 'default-writers': 'writers',
    'writing': 'writers', 'rules': 'writers', 'demand-topics': 'materials',
    'demands': 'materials', 'comments': 'materials', 'leads': 'materials', 'metrics': 'reports', 'reports': 'reports',
    'dashboard': 'dashboard', 'jobs': 'dashboard',
}
_FEATURE_BY_OPS_RESOURCE = {
    'nodes': 'ops-accounts', 'agent': 'ops-accounts', 'my-agent': 'assets',
    'accounts': 'ops-accounts', 'login-links': 'ops-accounts',
    'auth-challenges': 'ops-challenges', 'schedule-accounts': 'ops-tasks', 'calendar': 'ops-calendar',
    'publish-options': 'ops-tasks', 'schedules': 'ops-tasks', 'publish-tasks': 'ops-tasks',
    'drafts': 'ops-tasks', 'posts': 'ops-posts', 'stats': 'ops-posts',
    'comments': 'ops-interactions', 'interactions': 'ops-interactions', 'messages': 'ops-interactions',
    'monitors': 'ops-monitors', 'punish-feeds': 'ops-monitors',
}
_FEATURE_BY_CRM_RESOURCE = {
    'meta': 'crm-overview',
    'overview': 'crm-overview',
    'analytics': 'crm-analytics',
    'reminders': 'crm-overview',
    'bot': 'crm-overview',
    'customers': 'crm-customers',
    'followups': 'crm-customers',
    'medical-reports': 'crm-customers',
    'policies': 'crm-customers',
    'proposals': 'crm-customers',
    'files': 'crm-customers',
    'review-queue': 'crm-customers',
    'wechat-sync': 'crm-wechat-sync',
    'resources': 'crm-resources',
}
_SHARED_ROUTES = {
    '/api/jobs/{key}': ('materials', 'drafts', 'writers', 'assets'),
    '/api/drafts/options': ('assets', 'ops-calendar', 'ops-tasks'),
    '/api/writers/options': ('materials', 'drafts'),
    '/api/writers/hot-questions': ('writers', 'materials'),
    '/api/default-writers/options': ('writers', 'materials', 'drafts'),
    '/api/schedules/options': ('ops-tasks', 'ops-calendar'),
    '/api/schedules/content-options': ('ops-calendar', 'ops-tasks'),
    '/api/ops/schedule-accounts': ('ops-calendar', 'ops-tasks'),
    '/api/ops/agent/deploy-config': ('assets', 'ops-accounts', 'ops-tasks', 'ops-calendar', 'crm-wechat-sync'),
    '/api/ops/agent/launch-session': ('assets', 'ops-accounts', 'ops-tasks', 'ops-calendar', 'crm-wechat-sync'),
    '/api/ops/agent/launch-session/{launch_id}': ('assets', 'ops-accounts', 'ops-tasks', 'ops-calendar', 'crm-wechat-sync'),
    '/api/ops/publish-options/{platform}': ('ops-tasks', 'ops-calendar'),
    '/api/ops/calendar': ('ops-calendar', 'ops-tasks'),
    '/api/ops/calendar/filters': ('ops-calendar', 'ops-tasks'),
    '/api/ops/calendar/targets/{target_id}/reschedule': ('ops-calendar', 'ops-tasks'),
    '/api/ops/calendar/targets/{target_id}/retry-draft': ('ops-calendar', 'ops-tasks'),
    '/api/ops/calendar/targets/{target_id}/timeline': ('ops-calendar', 'ops-tasks'),
    '/api/ops/calendar/posts/{post_id}/timeline': ('ops-calendar', 'ops-tasks'),
    '/api/ops/publish-account-options': ('ops-tasks', 'ops-calendar'),
    '/api/ops/account-health': ('ops-monitors',),
    '/api/ops/auth-challenges/{challenge_id}/qr': ('ops-accounts', 'ops-challenges'),
    '/api/ops/auth-challenges/{challenge_id}/complete': ('ops-accounts', 'ops-challenges'),
    '/api/ops/auth-challenges/{challenge_id}/cancel': ('ops-accounts', 'ops-challenges'),
    '/api/integrations/feishu/preview': ('materials',),
    '/api/integrations/feishu/sync': ('materials',),
    '/api/leads/evaluation-rules': ('materials', 'writers'),
    '/api/leads/evaluation-rules/preview': ('materials', 'writers'),
    '/api/leads/ai-review': ('materials', 'writers'),
    '/api/materials/{key}/leads': ('materials', 'drafts'),
    '/api/materials/{key}/cover': ('materials', 'drafts', 'assets'),
    '/api/materials/{key}/source-preview': ('materials', 'drafts', 'assets'),
    '/api/leads/{key}/topic-keywords': ('materials', 'drafts'),
    '/api/knowledge/images': ('knowledge', 'assets'),
    '/api/knowledge/images/{image_id}/file': ('knowledge', 'assets'),
    '/api/knowledge/export-zip': ('knowledge', 'crm-customers'),
    '/api/writing/skills-meta': ('materials', 'drafts', 'writers', 'assets'),
    '/api/writing/classify-route': ('materials', 'drafts', 'writers', 'assets'),
    '/api/writing/preferences/status': ('writers', 'drafts', 'materials'),
    '/api/writing/preferences/distill': ('writers', 'drafts'),
    '/api/writing/corpus/index': ('writers', 'drafts', 'knowledge'),
    '/api/writing/corpus/upload': ('writers', 'knowledge'),
    '/api/writing/crystals/distill': ('writers', 'drafts', 'materials'),
    '/api/writing/crystals/{crystal_id}': ('writers',),
    '/api/writing/style-dna/analyze': ('writers',),
    '/api/writing/style-packs/custom': ('writers', 'drafts', 'materials'),
    '/api/writing/style-packs/custom/{pack_id}': ('writers',),
    '/api/crm/meta': ('crm-overview', 'crm-analytics', 'crm-customers', 'crm-wechat-sync', 'crm-resources'),
    '/api/crm/analytics': ('crm-analytics', 'crm-overview'),
    '/api/crm/files/{file_id}': ('crm-customers', 'knowledge', 'crm-resources'),
    '/api/crm/wechat-sync/config': ('crm-wechat-sync', 'crm-customers', 'knowledge'),
    '/api/crm/wechat-sync/local-host/status': ('crm-wechat-sync', 'crm-customers', 'knowledge'),
    '/api/crm/wechat-sync/local-host/pick-dir': ('crm-wechat-sync', 'crm-customers', 'knowledge'),
    '/api/crm/wechat-sync/local-host/pick-directory': ('crm-wechat-sync', 'crm-customers', 'knowledge'),
    '/api/crm/wechat-sync/local-host/open-dir': ('crm-wechat-sync', 'crm-customers', 'knowledge'),
    '/api/crm/wechat-sync/sync-daily': ('crm-wechat-sync', 'crm-customers'),
    '/api/crm/wechat-sync/sync-progress/{job_id}': ('crm-wechat-sync', 'crm-customers'),
    '/api/crm/customers/purge-untagged': ('crm-customers', 'crm-wechat-sync'),
    '/api/crm/customers/sync-local-files': ('crm-customers', 'knowledge', 'crm-wechat-sync'),
    '/api/crm/customers/sync-local-files-upload': ('crm-customers', 'knowledge', 'crm-wechat-sync'),
}


def role_permissions(db):
    row = db.get(Record, ROLE_PERMISSIONS_ID)
    saved = row.payload if row else {}
    return {role: [feature for feature in saved.get(role, FEATURES) if feature in FEATURES]
            for role in BUSINESS_ROLES}


def user_features(db, user):
    if user.role == 'admin':
        return list(FEATURES) + ['users', 'settings', 'ops-corrections']
    return role_permissions(db).get(user.role, [])


def has_feature(db, user, feature):
    return user.role == 'admin' or feature in user_features(db, user)


def writing_feature(context):
    if context.get('publish_derivative'):
        return 'assets'
    if context.get('parent_draft_id'):
        return 'drafts'
    if context.get('material_id'):
        return 'materials'
    return 'writers'


def check_feature_request(db, user, request):
    if user.role == 'admin':
        return
    route = request.scope.get('route')
    path = getattr(route, 'path', '')
    if not path.startswith('/api/'):
        return
    if path == '/api/ops/my-agent/local-ticket':
        return
    resource, *parts = path.removeprefix('/api/').split('/')
    if path == '/api/drafts/{key}/images/{asset_id}' and request.method == 'GET':
        required = ('drafts', 'assets')
    elif path == '/api/schedules' and request.method == 'POST':
        required = ('ops-tasks', 'ops-calendar')
    elif path in _SHARED_ROUTES:
        required = _SHARED_ROUTES[path]
    elif resource == 'records':
        kind = request.path_params.get('kind')
        if kind == 'leads':
            required = ('materials', 'drafts') if request.method == 'GET' else ('materials',)
        else:
            required = (_RECORD_FEATURES.get(kind),)
    elif resource == 'ops' and parts:
        feature = _FEATURE_BY_OPS_RESOURCE.get(parts[0])
        if parts[0] == 'accounts' and parts[-2:] in (['stats', 'refresh'], ['posts', 'sync']):
            feature = 'ops-posts'
        if parts[0] in ('nodes', 'agent'):
            required = ('ops-accounts', 'crm-wechat-sync')
        elif parts[0] == 'my-agent':
            required = ('assets', 'ops-accounts', 'crm-wechat-sync')
        else:
            required = (feature,)
    elif resource == 'crm' and parts:
        required = (_FEATURE_BY_CRM_RESOURCE.get(parts[0]),)
    elif path == '/api/ips/{key}' and request.method == 'PATCH':
        required = ('writers',)
    else:
        required = (_FEATURE_BY_RESOURCE.get(resource),)
    if any(required) and not set(required).intersection(user_features(db, user)):
        label = FEATURES[required[0]][0] if len(required) == 1 else '此功能'
        raise HTTPException(403, f'当前角色未获授权：{label}')
