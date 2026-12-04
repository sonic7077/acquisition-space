from fastapi.testclient import TestClient

from backend.app.db import Record, mark_deleted
from backend.app.main import create_app


def login(client, username, password):
    assert client.post('/api/auth/login', json={'username': username, 'password': password}).status_code == 200
    return client


def test_admin_creates_users_without_selecting_team_and_assigns_members_later(tmp_path):
    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    password = 'Local-123456!'

    def add(username, role, **fields):
        return admin.post('/api/users', json={
            'username': username, 'name': username, 'password': password, 'role': role, **fields,
        })

    added = add('team-owner', 'leader')
    assert added.status_code == 200, added.text
    leader = added.json()
    team = next(row for row in admin.get('/api/teams').json() if row['id'] == leader['team_id'])
    assert team['name'] == 'team-owner的团队'
    added = add('direct-member', 'member')
    assert added.status_code == 200, added.text
    member = added.json()
    assert member['team_id'] is None
    other_admin = add('other-admin', 'admin', team_id=team['id'])
    assert other_admin.status_code == 200, other_admin.text
    assert other_admin.json()['team_id'] is None

    lead = login(TestClient(app), 'team-owner', password)
    assert lead.get('/api/users/data-sharing').json()['members'] == []
    member_url = f"/api/users/{member['id']}"
    assert admin.patch(member_url, json={'team_id': 'missing'}).status_code == 422
    assert admin.patch(member_url, json={'team_id': team['id']}).json()['team_id'] == team['id']
    assert [row['id'] for row in lead.get('/api/users/data-sharing').json()['members']] == [member['id']]
    assert admin.patch(f"/api/users/{leader['id']}", json={'name': '新显示名', 'team_id': None}).json()['team_id'] == team['id']
    promoted = admin.patch(member_url, json={'role': 'leader'}).json()
    assert promoted['team_id'] and promoted['team_id'] != team['id']
    assert admin.patch(member_url, json={'role': 'member', 'team_id': None}).json()['team_id'] is None

    with app.state.Session.begin() as db:
        removed_team = db.get(Record, promoted['team_id'])
        mark_deleted(removed_team, removed_team.owner_id)
    assert promoted['team_id'] not in {row['id'] for row in admin.get('/api/teams').json()}
    assert admin.patch(member_url, json={'team_id': promoted['team_id']}).status_code == 422


def test_publishing_grant_replaces_removed_schedule_grant(tmp_path):
    from backend.app.permissions import ROLE_PERMISSIONS_ID

    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    team = admin.post('/api/teams', json={'name': '发布组'}).json()
    assert admin.post('/api/users', json={
        'username': 'publisher', 'name': '发布人', 'password': 'Local-123456!',
        'role': 'member', 'team_id': team['id'], 'ip_ids': [],
    }).is_success
    with app.state.Session.begin() as db:
        db.add(Record(id=ROLE_PERMISSIONS_ID, kind='role_permissions', payload={'member': ['schedules', 'assets']}))
    member = login(TestClient(app), 'publisher', 'Local-123456!')
    assert member.get('/api/auth/me').json()['features'] == ['assets']
    assert member.get('/api/ops/publish-tasks').status_code == 403
    assert member.post('/api/schedules', json={}).status_code == 403
    assert admin.put('/api/users/role-permissions/member', json={'enabled': ['ops-tasks']}).is_success
    assert member.get('/api/ops/publish-tasks').is_success
    assert member.get('/api/drafts/options').is_success
    assert member.get('/api/schedules/options', params={'unlinked_only': True}).is_success


def test_permissions_and_isolation_within_same_ip(tmp_path):
    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    team = admin.post('/api/teams', json={'name': '同组'}).json()['id']
    outside_team = admin.post('/api/teams', json={'name': '其他组'}).json()['id']
    ip = admin.post('/api/ips', json={'name': '同一IP', 'team_id': team}).json()['id']

    def add(name, role, team_id=team):
        password = 'Local-123456!'
        user = admin.post('/api/users', json={
            'username': name, 'name': name, 'password': password, 'role': role, 'team_id': team_id,
            'ip_ids': [ip] if team_id == team else [],
        }).json()
        return user['id'], login(TestClient(app), name, password)

    _, leader = add('leader', 'leader')
    _, second_leader = add('leader2', 'leader')
    member_id, member = add('member', 'member')
    _, peer = add('peer', 'member')
    outside_id, outside = add('outside', 'member', outside_team)

    path = '/api/records/materials'
    own = member.post(path, json={'ip_id': ip, 'title': '队员资料'}).json()['id']
    other = peer.post(path, json={'ip_id': ip, 'title': '同组另一位队员资料'}).json()['id']
    shared = leader.post(path, json={'ip_id': ip, 'title': '团队长资料'}).json()['id']
    second = second_leader.post(path, json={'ip_id': ip, 'title': '另一团队长资料'}).json()['id']
    admin_record = admin.post(path, json={'ip_id': ip, 'title': '管理员资料'}).json()['id']

    def visible(client):
        return {row['id'] for row in client.get(path).json()}

    assert visible(member) == {own}
    assert visible(peer) == {other}
    assert visible(leader) == {own, other, shared}
    assert visible(outside) == set()
    assert visible(admin) == {own, other, shared, second, admin_record}
    assert member.patch(f'{path}/{other}', json={'body': '不可修改'}).status_code == 403

    sharing = '/api/users/data-sharing'
    assert member.get(sharing).status_code == 403
    assert leader.put(sharing, json={'member_ids': [outside_id]}).status_code == 422
    assert leader.put(sharing, json={'member_ids': [member_id]}).status_code == 200
    assert visible(member) == {own, shared}
    assert visible(peer) == {other}
    assert member.patch(f'{path}/{shared}', json={'body': '不可修改'}).status_code == 403

    matrix = '/api/users/role-permissions'
    assert leader.get(matrix).status_code == 403
    settings = admin.get(matrix).json()
    enabled = [feature for feature in settings['roles']['member'] if feature != 'materials']
    assert leader.put(f'{matrix}/member', json={'enabled': enabled}).status_code == 403
    assert admin.put(f'{matrix}/member', json={'enabled': enabled}).status_code == 200
    assert 'materials' not in member.get('/api/auth/me').json()['features']
    assert member.get(path).status_code == 403
    assert member.post('/api/collection/search', json={'keywords': '测试'}).status_code == 403
    assert leader.get(path).status_code == 200
    assert admin.get(path).status_code == 200
    assert member.get('/api/settings').status_code == 403

    assert admin.put(f'{matrix}/member', json={'enabled': settings['roles']['member']}).status_code == 200
    assert visible(member) == {own, shared}
    assert leader.put(sharing, json={'member_ids': []}).status_code == 200
    assert visible(member) == {own}
    assert visible(login(TestClient(create_app(tmp_path)), 'member', 'Local-123456!')) == {own}


def test_knowledge_matching_and_same_source_storage_stay_with_owner(tmp_path):
    from backend.app.integrations.collection import upsert

    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    team = admin.post('/api/teams', json={'name': '知识组'}).json()['id']
    ip = admin.post('/api/ips', json={'name': 'IP', 'team_id': team}).json()['id']

    def add(name, role):
        password = 'Local-123456!'
        account = admin.post('/api/users', json={'username': name, 'name': name, 'password': password,
                                               'role': role, 'team_id': team, 'ip_ids': [ip]}).json()
        return account['id'], login(TestClient(app), name, password)

    leader_id, leader = add('leader', 'leader')
    member_id, member = add('member', 'member')
    blob = ('报销资料.md', '报销范围需要查看合同条款。'.encode())
    docs = []
    for actor in (leader, member):
        preview = actor.post('/api/knowledge/preview', files={'files': blob}, data={'category_id': 'product-medical-standard'}).json()
        assert not preview['items'][0]['duplicate']
        docs.append(actor.post('/api/knowledge/confirm', json={'batch_id': preview['id']}).json()['items'][0]['id'])
    assert docs[0] != docs[1]
    for doc in docs:
        assert leader.patch(f'/api/knowledge/{doc}', json={'status': 'verified'}).status_code == 200
    assert member.get(f'/api/knowledge/{docs[0]}').status_code == 403
    assert {doc['id'] for doc in member.get('/api/knowledge').json()} == {docs[1]}

    def sources():
        context = member.post('/api/writing/context', json={'ip_id': ip, 'topic': '报销范围'}).json()
        return {doc['id'] for doc in context['sources']}

    assert sources() == {docs[1]}
    assert leader.put('/api/users/data-sharing', json={'member_ids': [member_id]}).status_code == 200
    assert member.get(f'/api/knowledge/{docs[0]}').status_code == 200
    assert {doc['id'] for doc in member.get('/api/knowledge').json()} == set(docs)
    assert len(sources()) == 1  # Matching deduplicates identical knowledge by content hash.
    assert member.patch(f'/api/knowledge/{docs[0]}', json={'text': '只读'}).status_code == 403

    with app.state.Session.begin() as db:
        first = upsert(db, 'materials', ip, leader_id, 'same-source', {'platform': '抖音', 'title': '团队长采集'})
        second = upsert(db, 'materials', ip, member_id, 'same-source', {'platform': '抖音', 'title': '队员采集'})
        assert first.id != second.id
    assert {row['title'] for row in member.get('/api/records/materials').json()} == {'团队长采集', '队员采集'}
    assert leader.put('/api/users/data-sharing', json={'member_ids': []}).status_code == 200
    assert sources() == {docs[1]}
    assert {row['title'] for row in member.get('/api/records/materials').json()} == {'队员采集'}


def test_revoked_sharing_stops_already_queued_writing(tmp_path, monkeypatch):
    from backend.app.db import Record
    from backend.app.worker import run_once

    app = create_app(tmp_path)
    admin = login(TestClient(app), 'admin', 'admin')
    team = admin.post('/api/teams', json={'name': '写作组'}).json()['id']
    ip = admin.post('/api/ips', json={'name': '保险IP', 'team_id': team}).json()['id']
    password = 'Local-123456!'
    actors = {}
    for role in ('leader', 'member'):
        response = admin.post('/api/users', json={'username': role, 'name': role, 'password': password,
                                                 'role': role, 'team_id': team, 'ip_ids': [ip]})
        assert response.status_code == 200
        actors[role] = login(TestClient(app), role, password)
    leader, member = actors['leader'], actors['member']
    member_id = member.get('/api/auth/me').json()['id']
    with app.state.Session.begin() as db:
        db.add(Record(id='leader-knowledge', kind='knowledge', owner_id=leader.get('/api/auth/me').json()['id'],
                      payload={'title': '院外用药', 'text': '需核对院外用药责任和限额。', 'hash': 'verified',
                               'status': 'verified', 'path': '用药.md'}))
    model = {'base_url': 'http://127.0.0.1:1/v1', 'model': 'test', 'api_key': 'test', 'enabled': True}
    assert admin.put('/api/settings', json={'model': model}).status_code == 200
    path = '/api/users/data-sharing'
    revision = member.get('/api/auth/me').json()['data_revision']
    assert leader.put(path, json={'member_ids': [member_id]}).status_code == 200
    assert member.get('/api/auth/me').json()['data_revision'] != revision
    writing = {'ip_id': ip, 'topic': '院外用药'}
    assert [source['id'] for source in member.post('/api/writing/context', json=writing).json()['sources']] == ['leader-knowledge']
    queued = member.post('/api/writing/generate', json=writing)
    assert queued.status_code == 200
    assert leader.put(path, json={'member_ids': []}).status_code == 200
    assert member.get('/api/auth/me').json()['data_revision'] == revision

    def unexpected_model_call(*args, **kwargs):
        raise AssertionError('撤回共享后未授权的知识不能发送给模型')

    monkeypatch.setattr('backend.app.worker.httpx.Client', unexpected_model_call)
    assert run_once(app)
    job = member.get('/api/jobs/' + queued.json()['id']).json()
    assert job['status'] == 'failed' and job['attempts'] == 0 and '知识' in job['error']
