from backend.tests.test_writer_profiles import env


def test_industry_examples_preserve_inputs_and_do_not_save_or_call_model(env):
    _, c, ip, users = env
    r = users['member'].post('/api/writers/examples', json={'industry': '家装设计', 'ip_id': ip['id'], 'skill': 'original-video-writer', 'answers': ['我的真实身份', '', '', '已有真实证据']})
    assert r.status_code == 200, r.text
    data = r.json()
    assert len(data['answers']) == 12
    assert data['answers'][0] == '我的真实身份' and data['answers'][3] == '已有真实证据'
    assert data['answers'][10].isdigit()
    assert '家装' in ''.join(data['answers'])
    assert '待核实' in ''.join(data['answers'])
    assert data['generated_indices'] == [1, 2, 4, 5, 6, 7, 8, 9, 10, 11]
    assert c.get('/api/writers').json() == []
    assert c.get('/api/jobs').json() == []
    w = c.post('/api/writers', json={'industry': '家装设计', 'ip_id': ip['id'], 'name': '装修写手', 'answers': data['answers']}).json()
    assert w['industry'] == '家装设计'
    updated = c.patch('/api/writers/'+w['id'], json={'version': w['version'], 'industry': '室内设计'})
    assert updated.json()['industry'] == '室内设计'


def test_example_validation_and_ip_access(env):
    _, c, ip, users = env
    assert c.post('/api/writers/examples', json={'industry': '  '}).status_code == 422
    assert users['member'].post('/api/writers/examples', json={'industry': '保险', 'ip_id': 'outside'}).status_code == 403
    assert c.post('/api/writers/examples', json={'industry': '保险', 'answers': ['']*10+['不正确']}).status_code == 422
    x = c.post('/api/writers/examples', json={'industry': '冷门专业服务', 'skill': 'gzh-writer'}).json()
    assert len(x['answers']) == 12 and '冷门专业服务' in ''.join(x['answers'])
    assert '例' in x['notice']


def test_industry_aligned_question_guides(env):
    _, c, _, _ = env
    # 1. Default reference without industry is industry-agnostic (not hardcoded to insurance)
    ref_default = c.get('/api/writers/reference').json()
    assert len(ref_default['question_guides']) == 12
    default_blob = ''.join(g['tip'] + g['example'] for g in ref_default['question_guides'])
    assert '保单' not in default_blob and '理赔' not in default_blob

    # 2. Confirming "宠物" returns 12 pet-specific guides + placeholders with zero insurance remnants
    pet_res = c.post('/api/writers/question-guides', json={'industry': '宠物'})
    assert pet_res.status_code == 200, pet_res.text
    pet = pet_res.json()
    assert pet['industry'] == '宠物'
    assert pet['source'] == 'curated:pet'
    assert len(pet['guides']) == 12
    pet_blob = ''.join(g['tip'] + g['example'] + g['placeholder'] for g in pet['guides'])
    assert '宠物' in pet_blob and '猫' in pet_blob and '狗' in pet_blob
    assert '保单' not in pet_blob and '理赔' not in pet_blob
    assert pet['guides'][10]['example'].isdigit()

    # 3. Switching to "家装设计" aligns all 12 guides to home decor
    decor = c.post('/api/writers/question-guides', json={'industry': '家装设计'}).json()
    assert decor['source'] == 'curated:home_decor'
    assert '装修' in decor['guides'][0]['example'] or '住宅' in decor['guides'][0]['example']
    assert '猫狗' not in ''.join(g['example'] for g in decor['guides'])

    # 4. Niche/custom industry dynamically interpolates the industry name cleanly
    custom = c.post('/api/writers/question-guides', json={'industry': '工业无人机航拍'}).json()
    assert len(custom['guides']) == 12
    custom_blob = ''.join(g['tip'] + g['example'] for g in custom['guides'])
    assert '工业无人机航拍' in custom_blob
    assert '保单' not in custom_blob

    # 5. GET /api/writers/reference?industry=宠物 also returns aligned guides
    ref_pet = c.get('/api/writers/reference', params={'industry': '宠物'}).json()
    assert ref_pet['industry'] == '宠物'
    assert '宠物' in ref_pet['question_guides'][0]['tip']

