from fastapi.testclient import TestClient

from backend.app.db import Record
from backend.app.knowledge_categories import migrate as migrate_knowledge
from backend.app.main import create_app


def _login(client: TestClient, username: str, password: str):
    res = client.post('/api/auth/login', json={'username': username, 'password': password})
    assert res.status_code == 200, res.text


def _import_doc(client: TestClient, category_id: str, filename: str, text: str) -> dict:
    prev = client.post(
        '/api/knowledge/preview',
        data={'category_id': category_id},
        files=[('files', (filename, text.encode('utf-8'), 'text/markdown'))],
    )
    assert prev.status_code == 200, prev.text
    conf = client.post('/api/knowledge/confirm', json={'batch_id': prev.json()['id']})
    assert conf.status_code == 200, conf.text
    return conf.json()['items'][0]


def test_knowledge_custom_directories_crud_and_file_transfer(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin, 'admin', 'admin')

        # 1. Default structure remains intact
        init = admin.get('/api/knowledge/categories').json()
        top_names = [n['name'] for n in init['tree']]
        assert top_names == [
            '0-录音处理', '1-老板说明书', '2-产品库', '3-客户需求库',
            '4-素材案例库', '5-方法论库', '6-内容生产',
        ]

        # 2. Protected system directory cannot be deleted or have children added
        assert admin.delete('/api/knowledge/categories/owner').status_code == 422
        assert admin.delete('/api/knowledge/categories/owner-manual').status_code == 422
        assert admin.post('/api/knowledge/categories', json={'parent_id': 'owner-manual', 'name': '子目录'}).status_code == 422

        # 3. Add custom sub-directory under 2-产品库 and a top-level custom directory
        created_pet = admin.post('/api/knowledge/categories', json={'parent_id': 'products', 'name': '宠物主粮'}).json()
        pet_id = created_pet['created']['id']
        assert pet_id.startswith('product-custom-')
        assert created_pet['created']['path'] == '2-产品库/宠物主粮'
        assert created_pet['created']['leaf'] is True

        created_sop = admin.post('/api/knowledge/categories', json={'parent_id': None, 'name': '7-门店SOP'}).json()
        sop_id = created_sop['created']['id']
        assert created_sop['created']['path'] == '7-门店SOP'

        # Duplicate sibling name blocked
        assert admin.post('/api/knowledge/categories', json={'parent_id': 'products', 'name': '宠物主粮'}).status_code == 409

        # 4. Import files into custom directory & verify them
        doc1 = _import_doc(admin, pet_id, '猫粮配料表.md', '科学选猫粮核心看粗蛋白与肉源占比。')
        doc2 = _import_doc(admin, pet_id, '幼犬喂养.md', '幼犬每天建议分 3-4 餐定量喂食。')
        assert doc1['category_path'] == '2-产品库/宠物主粮'
        assert admin.patch(f"/api/knowledge/{doc1['id']}", json={'status': 'verified'}).status_code == 200

        # Server restart migration preserves custom directory assignments
        with app.state.Session.begin() as db:
            migrate_knowledge(db, Record)
        reloaded = admin.get(f"/api/knowledge/{doc1['id']}").json()
        assert reloaded['category_id'] == pet_id
        assert reloaded['category_path'] == '2-产品库/宠物主粮'

        # 5. Adding a child under a non-empty leaf auto-migrates existing files into the new child
        split = admin.post('/api/knowledge/categories', json={'parent_id': pet_id, 'name': '猫粮专区'}).json()
        cat_food_id = split['created']['id']
        assert split['migrated_docs_count'] == 2
        assert admin.get(f"/api/knowledge/{doc1['id']}").json()['category_id'] == cat_food_id
        assert admin.get(f"/api/knowledge/{doc1['id']}").json()['category_path'] == '2-产品库/宠物主粮/猫粮专区'

        # 6. Single and batch transfer via POST /api/knowledge/move preserves verified status
        moved_one = admin.post('/api/knowledge/move', json={'ids': [doc1['id']], 'category_id': sop_id})
        assert moved_one.status_code == 200, moved_one.text
        assert moved_one.json()['moved_count'] == 1
        d1_after = admin.get(f"/api/knowledge/{doc1['id']}").json()
        assert d1_after['category_id'] == sop_id
        assert d1_after['category_path'] == '7-门店SOP'
        assert d1_after['status'] == 'verified'

        moved_batch = admin.post('/api/knowledge/move', json={'ids': [doc1['id'], doc2['id']], 'category_id': 'cases-customers'})
        assert moved_batch.status_code == 200, moved_batch.text
        assert moved_batch.json()['moved_count'] == 2
        assert admin.get(f"/api/knowledge/{doc2['id']}").json()['category_path'] == '4-素材案例库/客户案例'

        # 7. Delete empty default directory (意外险) and non-empty directory with file transfer
        del_empty = admin.delete('/api/knowledge/categories/product-accident')
        assert del_empty.status_code == 200, del_empty.text
        assert all(c['id'] != 'product-accident' for c in del_empty.json()['categories'])

        # Move doc2 back into sop_id, then require move_to_category_id when deleting sop_id
        assert admin.post('/api/knowledge/move', json={'ids': [doc2['id']], 'category_id': sop_id}).status_code == 200
        assert admin.delete(f'/api/knowledge/categories/{sop_id}').status_code == 409
        del_with_move = admin.delete(f'/api/knowledge/categories/{sop_id}', params={'move_to_category_id': 'methods-service'})
        assert del_with_move.status_code == 200, del_with_move.text
        assert del_with_move.json()['moved_docs_count'] == 1
        assert admin.get(f"/api/knowledge/{doc2['id']}").json()['category_path'] == '5-方法论库/服务交付'


def test_knowledge_directory_tree_isolated_per_team_and_member_can_move_own_files(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app) as admin:
        _login(admin, 'admin', 'admin')
        t1 = admin.post('/api/teams', json={'name': '宠物组'}).json()
        t2 = admin.post('/api/teams', json={'name': '装修组'}).json()
        admin.post('/api/users', json={'username': 'pet_leader', 'password': 'Password123!', 'name': '宠物组长', 'role': 'leader', 'team_id': t1['id']})
        admin.post('/api/users', json={'username': 'pet_member', 'password': 'Password123!', 'name': '宠物专员', 'role': 'member', 'team_id': t1['id']})
        admin.post('/api/users', json={'username': 'decor_leader', 'password': 'Password123!', 'name': '装修组长', 'role': 'leader', 'team_id': t2['id']})

    # Team 1 leader customizes their directory tree
    with TestClient(app) as c1:
        _login(c1, 'pet_leader', 'Password123!')
        add = c1.post('/api/knowledge/categories', json={'parent_id': 'products', 'name': '宠物洗护'}).json()
        wash_id = add['created']['id']
        assert c1.delete('/api/knowledge/categories/product-medical').status_code == 200

    # Team 2 still sees untouched default tree (strict tenant isolation)
    with TestClient(app) as c2:
        _login(c2, 'decor_leader', 'Password123!')
        cats2 = c2.get('/api/knowledge/categories').json()['categories']
        assert any(c['id'] == 'product-medical' for c in cats2)
        assert all(c['name'] != '宠物洗护' for c in cats2)

    # Team 1 member sees team 1 custom directory, imports own file, and transfers it to another leaf
    with TestClient(app) as cm:
        _login(cm, 'pet_member', 'Password123!')
        cats_m = cm.get('/api/knowledge/categories').json()['categories']
        assert any(c['id'] == wash_id for c in cats_m)
        doc = _import_doc(cm, wash_id, '洗护流程.md', '先梳毛再温水清洗，吹干防皮肤病。')
        mv = cm.post('/api/knowledge/move', json={'ids': [doc['id']], 'category_id': 'methods-service'})
        assert mv.status_code == 200, mv.text
        assert cm.get(f"/api/knowledge/{doc['id']}").json()['category_path'] == '5-方法论库/服务交付'
