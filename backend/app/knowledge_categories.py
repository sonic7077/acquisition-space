"""Knowledge filing taxonomy, custom per-scope directory management, and legacy migration."""
import copy
from pathlib import PurePosixPath
from uuid import uuid4
from fastapi import HTTPException
from sqlalchemy import select
from .db import Record, live_record, now
from .security import can_record


def node(key,name,children=None):
    return {'id':key,'name':name,'children':children or []}


TREE = [
    node('recordings','0-录音处理',[node('recordings-pending','待处理'),node('recordings-processed','已处理')]),
    node('owner','1-老板说明书',[node('owner-manual','老板说明书')]),
    node('products', '2-产品库', [
        node('product-accident', '意外险', [
            node('product-accident-small', '小意外险'),
            node('product-accident-large', '大意外险'),
        ]),
        node('product-medical', '医疗险', [
            node('product-medical-standard', '常规医疗险'),
            node('product-medical-simple', '简易健告医疗险'),
            node('product-medical-no-disclosure', '免健告医疗险'),
            node('product-medical-cancer', '防癌医疗险'),
            node('product-medical-tax', '税优医疗/防癌险'),
            node('product-medical-high-end', '高端医疗险'),
            node('product-medical-cancer-recurrence', '癌症复发险'),
        ]),
        node('product-critical-illness', '重疾险', [
            node('product-critical-annual', '一年期重疾险'),
            node('product-critical-long-term', '长期/终身重疾险'),
        ]),
        node('product-term-life', '定期寿险'),
        node('product-whole-life', '终身寿险', [
            node('product-life-increasing', '增额终身寿险'),
            node('product-life-leveraged', '杠杆终身寿险'),
        ]),
        node('product-annuity', '年金险', [
            node('product-annuity-fast', '快返年金险'),
            node('product-annuity-standard', '常规养老年金险'),
            node('product-annuity-personal', '个人养老年金险'),
        ]),
        node('product-nursing', '护理险', [
            node('product-nursing-standard', '常规护理险'),
            node('product-nursing-tax', '税优护理险'),
        ]),
        node('product-property', '财产险'),
    ]),
    node('customer-needs','3-客户需求库',[
        node('needs-faq','常问问题'),node('needs-feedback','成交反馈'),
        node('needs-quotes','客户原话集'),node('needs-lost','未成交记录')]),
    node('cases','4-素材案例库',[
        node('cases-pitfalls','踩坑经验'),node('cases-customers','客户案例'),
        node('cases-stories','我的故事'),node('cases-quotes','行业金句')]),
    node('methods','5-方法论库',[
        node('methods-service','服务交付'),node('methods-content','内容创作'),
        node('methods-sales','营销与销售'),node('methods-judgment','专业判断')]),
    node('production','6-内容生产',[
        node('production-finished','成稿'),
        node('production-topics','选题'),
        node('production-notes','随手记'),
        node('production-images','图片',[
            node('production-images-boss','老板人设与行业实拍'),
            node('production-images-wechat','公众号'),
            node('production-images-xhs','小红书图文'),
            node('production-images-moments','朋友圈'),
            node('production-images-video','短视频封面'),
        ]),
    ]),
    node('customers', '客户档案', [
        node('customers-unassigned', '未分类客户'),
    ]),
]


IMAGE_ROOT_ID = 'production-images'
CUSTOMER_ROOT_ID = 'customers'
MAX_CUSTOMER_TREE_NODES = 2000
IMAGE_MEDIA_CATEGORY_MAP = {
    'boss': 'production-images-boss',
    'wechat': 'production-images-wechat',
    'gzh-writer': 'production-images-wechat',
    'xhs': 'production-images-xhs',
    'tietu': 'production-images-xhs',
    'tietu-writer': 'production-images-xhs',
    'moments': 'production-images-moments',
    'moments-writer': 'production-images-moments',
    'video': 'production-images-video',
    'original-video-writer': 'production-images-video',
    'viral-rewrite-writer': 'production-images-video',
    'cards': 'production-images-xhs',
}
RETIRED_BUILTIN_IDS = frozenset({'production-images-cards'})
PROTECTED_IDS = frozenset({'owner', 'owner-manual'})
MAX_TREE_DEPTH = 4
MAX_TREE_NODES = 120
ROOT_GROUP_PREFIX = {
    'recordings': 'recordings',
    'owner': 'owner',
    'products': 'product',
    'customer-needs': 'needs',
    'cases': 'cases',
    'methods': 'methods',
    'production': 'production',
    'customers': 'customer',
}


def _collect_tree_ids(nodes: list[dict]) -> set[str]:
    ids: set[str] = set()
    for n in nodes:
        if isinstance(n, dict) and n.get('id'):
            ids.add(n['id'])
            ids.update(_collect_tree_ids(n.get('children') or []))
    return ids


FRAMEWORK_IDS = frozenset(_collect_tree_ids(TREE))
BUILTIN_RENAMES: dict[str, tuple[str, ...]] = {
    'product-annuity-fast': ('快返养老年金险',),
    'customers': ('7-客户档案',),
}


def normalize_customer_kb_path(raw_path: str | None) -> str:
    """Normalize legacy `7-客户档案` path prefix to `客户档案`."""
    s = str(raw_path or '').strip()
    if s == '7-客户档案':
        return '客户档案'
    if s.startswith('7-客户档案/'):
        return '客户档案/' + s[len('7-客户档案/'):]
    return s


def flatten(nodes=TREE, parent='', parent_id=None, depth=1, in_images=False, in_customers=False):
    result = []
    for n in nodes:
        path = parent + '/' + n['name'] if parent else n['name']
        children = n.get('children') or []
        is_protected = n['id'] in PROTECTED_IDS
        is_builtin = n['id'] in FRAMEWORK_IDS
        is_image_dir = in_images or n['id'] == IMAGE_ROOT_ID
        is_customer_dir = in_customers or n['id'] == CUSTOMER_ROOT_ID
        result.append({
            **n,
            'children': children,
            'path': path,
            'parent_id': parent_id,
            'depth': depth,
            'leaf': not children,
            'protected': is_protected,
            'builtin': is_builtin,
            'deletable': not is_builtin and not is_protected,
            'is_image_dir': is_image_dir,
            'is_customer_dir': is_customer_dir,
        })
        result.extend(
            flatten(
                children,
                path,
                n['id'],
                depth + 1,
                in_images=is_image_dir,
                in_customers=is_customer_dir,
            )
        )
    return result


def is_customer_category(category_id: str | None, category_path: str | None = None) -> bool:
    cid = str(category_id or '').strip()
    cpath = normalize_customer_kb_path(category_path)
    return (
        cid == CUSTOMER_ROOT_ID
        or cid.startswith('customers-')
        or cid.startswith('customer-')
        or cpath == '客户档案'
        or cpath.startswith('客户档案/')
    )


def sanitize_customer_dir_name(raw_name: str) -> str:
    cleaned = str(raw_name or '').replace('/', '_').replace('\\', '_').replace('\x00', '').replace('\r', ' ').replace('\n', ' ').strip()
    while '..' in cleaned:
        cleaned = cleaned.replace('..', '_')
    cleaned = ' '.join(cleaned.split())
    if not cleaned:
        return '微信客户'
    return cleaned[:40]


def ensure_customer_category(db, user, wechat_name: str) -> dict:
    """Create or reuse a per-customer leaf directory directly under 「客户档案」."""
    clean_name = sanitize_customer_dir_name(wechat_name)
    tree = get_user_tree(db, user)
    found = _find_node_with_ancestors(tree, CUSTOMER_ROOT_ID)
    if not found:
        tree, _ = ensure_framework_nodes(tree)
        found = _find_node_with_ancestors(tree, CUSTOMER_ROOT_ID)
    assert found is not None
    _, _, root_node, _ = found
    children = root_node.setdefault('children', [])
    for child in children:
        if str(child.get('name') or '').strip().lower() == clean_name.lower():
            return {
                'category_id': child['id'],
                'category_path': f"{root_node['name']}/{child['name']}",
                'name': child['name'],
                'created': False,
            }
    if len(children) >= MAX_CUSTOMER_TREE_NODES:
        raise HTTPException(422, f'客户档案子目录数量已达上限（{MAX_CUSTOMER_TREE_NODES} 个）')
    existing_ids = {n['id'] for n in flatten(tree)}
    new_id = f'customer-wx-{uuid4().hex[:8]}'
    while new_id in existing_ids:
        new_id = f'customer-wx-{uuid4().hex[:8]}'
    children.append(node(new_id, clean_name, []))
    save_user_tree(db, user, tree)
    return {
        'category_id': new_id,
        'category_path': f"{root_node['name']}/{clean_name}",
        'name': clean_name,
        'created': True,
    }


def is_image_category(category_id: str | None, tree=None) -> bool:
    if not category_id:
        return False
    cats = {n['id']: n for n in flatten(tree)} if tree is not None else CATEGORIES
    info = cats.get(category_id)
    return bool(info and info.get('is_image_dir'))


def image_leaf_for(db, user, key: str | None) -> dict:
    tree = get_user_tree(db, user)
    cats = {n['id']: n for n in flatten(tree)}
    target_key = (key or '').strip()
    if target_key in RETIRED_BUILTIN_IDS:
        target_key = 'production-images-xhs'
    if target_key == IMAGE_ROOT_ID or not target_key:
        target_key = 'production-images-boss'
    info = cats.get(target_key)
    if not info or not info.get('is_image_dir'):
        raise HTTPException(422, '请指定「6-内容生产 / 图片」下的有效图库目录')
    if not info['leaf']:
        first_leaf = next(
            (n for n in cats.values() if n['leaf'] and n.get('is_image_dir') and n['path'].startswith(info['path'] + '/')),
            None,
        )
        if not first_leaf:
            raise HTTPException(422, '请指定图库下的末级目录')
        info = first_leaf
    return {'category_id': info['id'], 'category_path': info['path']}


CATEGORIES={n['id']:n for n in flatten()}
PRODUCT_PATH_PREFIX = CATEGORIES['products']['path'] + '/'
GENERAL_LEAVES_BY_PATH = {
    c['path']: c['id'] for c in CATEGORIES.values()
    if c['leaf'] and not c['path'].startswith(PRODUCT_PATH_PREFIX)
}

LEGACY_PRODUCTS = {
    'product-savings': '储蓄险',
    'product-medical': '带病可投的医疗险',
    'product-tax-refund': '个人所得税退税',
    'product-pension': '个人养老金',
    'product-tax-health': '税优健康险',
    'product-critical-illness': '重疾险',
}
MEDICAL_REFERENCE_FILINGS = {
    '家庭医疗保障缺口梳理（匿名案例）': 'cases-customers',
    '医疗险既往症续保与组合赔付核查': 'methods-judgment',
    '医疗险增值服务的申请和费用核对': 'methods-service',
    '家庭医疗险咨询的材料交接与跟进': 'methods-service',
    '医疗险直付绿通续保常问问题': 'needs-faq',
}
UNCLASSIFIED = {'category_id': None, 'category_path': None}


def leaf(key, tree=None):
    cats = {n['id']: n for n in flatten(tree)} if tree is not None else CATEGORIES
    category = cats.get(key) if isinstance(key, str) else None
    if not category or not category['leaf']:
        raise HTTPException(422, '请指定有效的末级知识目录，主目录不可作为导入位置')
    return {'category_id': category['id'], 'category_path': category['path']}


def tree_scope_key(user) -> str:
    team_id = getattr(user, 'team_id', None)
    if team_id:
        return f'kb-tree-team-{team_id}'
    return f'kb-tree-user-{user.id}'


def _clone_missing_subtree(canon: dict, existing_ids: set[str]) -> dict:
    cloned_children = []
    for child in canon.get('children') or []:
        if child['id'] not in existing_ids:
            cloned_children.append(_clone_missing_subtree(child, existing_ids))
    return {'id': canon['id'], 'name': canon['name'], 'children': cloned_children}


def _merge_builtin_level(existing: list[dict], canonical: list[dict], all_existing_ids: set[str]) -> bool:
    changed = False
    by_id = {n['id']: n for n in existing if isinstance(n, dict) and n.get('id')}
    last_seen_idx = -1
    for canon in canonical:
        cid = canon['id']
        if cid in by_id:
            cur_idx = next(i for i, n in enumerate(existing) if isinstance(n, dict) and n.get('id') == cid)
            last_seen_idx = max(last_seen_idx, cur_idx)
            target = by_id[cid]
            if target.get('name') in BUILTIN_RENAMES.get(cid, ()) and target.get('name') != canon['name']:
                target['name'] = canon['name']
                changed = True
            if canon.get('children'):
                children = target.setdefault('children', [])
                if _merge_builtin_level(children, canon['children'], all_existing_ids):
                    changed = True
        elif cid not in all_existing_ids:
            restored = _clone_missing_subtree(canon, all_existing_ids)
            insert_at = min(len(existing), last_seen_idx + 1)
            existing.insert(insert_at, restored)
            by_id[cid] = restored
            all_existing_ids.update(_collect_tree_ids([restored]))
            last_seen_idx = insert_at
            changed = True
    return changed


def _prune_retired_nodes(nodes: list[dict]) -> bool:
    changed = False
    kept: list[dict] = []
    for item in nodes:
        if not isinstance(item, dict):
            continue
        children = item.get('children') or []
        if children and _prune_retired_nodes(children):
            changed = True
        if item.get('id') in RETIRED_BUILTIN_IDS and not item.get('children'):
            changed = True
            continue
        kept.append(item)
    if len(kept) != len(nodes):
        nodes[:] = kept
    return changed


def ensure_framework_nodes(tree: list[dict]) -> tuple[list[dict], bool]:
    """Restore any accidentally deleted built-in framework directories and prune retired ones."""
    working = copy.deepcopy(tree) if isinstance(tree, list) and tree else copy.deepcopy(TREE)
    pruned = _prune_retired_nodes(working)
    all_ids = _collect_tree_ids(working)
    merged = _merge_builtin_level(working, TREE, all_ids)
    return working, (pruned or merged)


def _migrate_legacy_customer_kb_paths(db) -> None:
    """Idempotently rewrite legacy `7-客户档案` prefixes on existing KB docs & CRM customers to `客户档案`."""
    for kind, field in (('knowledge', 'category_path'), ('crm_customer', 'kb_category_path')):
        for rec in db.scalars(select(Record).where(Record.kind == kind)):
            p = rec.payload if isinstance(rec.payload, dict) else None
            if not p:
                continue
            raw_val = str(p.get(field) or '').strip()
            if raw_val == '7-客户档案' or raw_val.startswith('7-客户档案/'):
                rec.payload = {**p, field: normalize_customer_kb_path(raw_val)}


def get_user_tree(db, user) -> list[dict]:
    row = db.get(Record, tree_scope_key(user))
    if row and isinstance(row.payload, dict) and isinstance(row.payload.get('tree'), list) and row.payload['tree']:
        had_legacy_cust = any(
            isinstance(n, dict) and n.get('id') == CUSTOMER_ROOT_ID and n.get('name') == '7-客户档案'
            for n in row.payload['tree']
        )
        repaired, changed = ensure_framework_nodes(row.payload['tree'])
        if changed:
            row.payload = {**row.payload, 'tree': repaired}
            row.updated_at = now()
            if had_legacy_cust:
                _migrate_legacy_customer_kb_paths(db)
            db.flush()
        return repaired
    return copy.deepcopy(TREE)


def save_user_tree(db, user, tree: list[dict]) -> None:
    key = tree_scope_key(user)
    ts = now()
    row = db.get(Record, key)
    payload = {'tree': tree, 'team_id': getattr(user, 'team_id', None)}
    if row is None:
        db.add(Record(id=key, kind='knowledge_tree', ip_id=None, owner_id=user.id, payload=payload))
    else:
        row.payload = payload
        row.updated_at = ts
    db.flush()


def serialize_tree(tree: list[dict]) -> dict:
    flat = flatten(tree)
    return {
        'tree': tree,
        'categories': [{k: v for k, v in n.items() if k != 'children'} for n in flat],
    }


def leaf_for(db, user, key: str) -> dict:
    return leaf(key, tree=get_user_tree(db, user))


def _validate_dir_name(raw_name: str) -> str:
    name = str(raw_name or '').strip()
    if not name or len(name) > 40:
        raise HTTPException(422, '目录名称长度须为 1 至 40 个字符')
    if any(ch in name for ch in ('/', '\\', '\x00', '\r', '\n')) or '..' in name:
        raise HTTPException(422, '目录名称不能包含斜杠或非法字符')
    return name


def _find_node_with_ancestors(nodes: list[dict], target_id: str, ancestors=None):
    ancestors = ancestors or []
    for idx, n in enumerate(nodes):
        if n['id'] == target_id:
            return nodes, idx, n, ancestors
        found = _find_node_with_ancestors(n.get('children') or [], target_id, [*ancestors, n])
        if found:
            return found
    return None


def _subtree_ids(n: dict) -> set[str]:
    ids = {n['id']}
    for child in n.get('children') or []:
        ids.update(_subtree_ids(child))
    return ids


def _scope_knowledge_docs(db, user, category_ids: set[str]) -> list[Record]:
    docs = []
    for row in db.scalars(select(Record).where(Record.kind == 'knowledge', Record.ip_id.is_(None))):
        if not live_record(row, 'knowledge'):
            continue
        if (row.payload or {}).get('category_id') not in category_ids:
            continue
        if can_record(db, user, row):
            docs.append(row)
    return docs


def create_category(db, user, *, parent_id: str | None, name: str) -> dict:
    clean_name = _validate_dir_name(name)
    tree = get_user_tree(db, user)
    flat = flatten(tree)
    non_customer_count = sum(1 for n in flat if not n.get('is_customer_dir'))
    customer_count = sum(1 for n in flat if n.get('is_customer_dir'))

    parent_node = None
    parent_was_leaf = False
    prefix = 'custom'
    adding_under_customers = False
    if parent_id:
        found = _find_node_with_ancestors(tree, parent_id)
        if not found:
            raise HTTPException(404, '上级目录不存在')
        _, _, parent_node, ancestors = found
        if parent_node['id'] in PROTECTED_IDS:
            raise HTTPException(422, '系统自动同步目录「1-老板说明书 / 老板说明书」不支持新增子目录')
        if len(ancestors) + 1 >= MAX_TREE_DEPTH:
            raise HTTPException(422, f'目录层级最多支持 {MAX_TREE_DEPTH} 级')
        root_node = ancestors[0] if ancestors else parent_node
        adding_under_customers = root_node['id'] == CUSTOMER_ROOT_ID
        prefix = ROOT_GROUP_PREFIX.get(root_node['id'], 'custom')
        siblings = parent_node.setdefault('children', [])
        parent_was_leaf = len(siblings) == 0
    else:
        siblings = tree

    if adding_under_customers:
        if customer_count >= MAX_CUSTOMER_TREE_NODES:
            raise HTTPException(422, f'客户档案目录总数已达上限（{MAX_CUSTOMER_TREE_NODES} 个）')
    elif non_customer_count >= MAX_TREE_NODES:
        raise HTTPException(422, f'知识库目录总数已达上限（{MAX_TREE_NODES} 个）')

    if any(str(s.get('name') or '').strip().lower() == clean_name.lower() for s in siblings):
        raise HTTPException(409, f'同级目录中已存在「{clean_name}」')

    existing_ids = {n['id'] for n in flat}
    new_id = f'{prefix}-custom-{uuid4().hex[:8]}'
    while new_id in existing_ids:
        new_id = f'{prefix}-custom-{uuid4().hex[:8]}'

    migrated_docs: list[Record] = []
    if parent_was_leaf and parent_node is not None:
        migrated_docs = _scope_knowledge_docs(db, user, {parent_node['id']})
        if any(not can_record(db, user, doc, write=True) for doc in migrated_docs):
            raise HTTPException(403, '该目录下存在其他成员的资料，仅管理员或团队长可拆分新建子目录')

    new_node = node(new_id, clean_name, [])
    siblings.append(new_node)
    new_flat = {n['id']: n for n in flatten(tree)}
    created_info = new_flat[new_id]

    ts = now()
    for doc in migrated_docs:
        doc.payload = {
            **doc.payload,
            'category_id': created_info['id'],
            'category_path': created_info['path'],
        }
        doc.updated_at = ts

    save_user_tree(db, user, tree)
    return {
        'created': {k: v for k, v in created_info.items() if k != 'children'},
        'migrated_docs_count': len(migrated_docs),
        **serialize_tree(tree),
    }


def rename_category(db, user, cat_id: str, new_name: str) -> dict:
    clean_name = _validate_dir_name(new_name)
    if cat_id in PROTECTED_IDS:
        raise HTTPException(422, '系统自动同步目录不支持重命名')
    tree = get_user_tree(db, user)
    found = _find_node_with_ancestors(tree, cat_id)
    if not found:
        raise HTTPException(404, '目录不存在')
    siblings, _, target, _ = found
    if any(s['id'] != cat_id and str(s.get('name') or '').strip().lower() == clean_name.lower() for s in siblings):
        raise HTTPException(409, f'同级目录中已存在「{clean_name}」')
    target['name'] = clean_name
    sub_ids = _subtree_ids(target)
    new_flat = {n['id']: n for n in flatten(tree)}
    ts = now()
    for doc in _scope_knowledge_docs(db, user, sub_ids):
        if can_record(db, user, doc, write=True):
            cid = doc.payload.get('category_id')
            if cid in new_flat:
                doc.payload = {**doc.payload, 'category_path': new_flat[cid]['path']}
                doc.updated_at = ts
    for img in db.scalars(select(Record).where(Record.kind == 'kb_images')):
        if live_record(img, 'kb_images') and (img.payload or {}).get('category_id') in sub_ids and can_record(db, user, img, write=True):
            cid = img.payload.get('category_id')
            if cid in new_flat:
                img.payload = {**img.payload, 'category_path': new_flat[cid]['path']}
                img.updated_at = ts
    save_user_tree(db, user, tree)
    return {
        'renamed': {k: v for k, v in new_flat[cat_id].items() if k != 'children'},
        **serialize_tree(tree),
    }


def delete_category(db, user, cat_id: str, *, move_to_category_id: str | None = None) -> dict:
    tree = get_user_tree(db, user)
    found = _find_node_with_ancestors(tree, cat_id)
    if not found:
        raise HTTPException(404, '目录不存在')
    siblings, idx, target, _ = found
    sub_ids = _subtree_ids(target)
    if sub_ids & PROTECTED_IDS:
        raise HTTPException(422, '「1-老板说明书 / 老板说明书」为系统自动同步目录，不支持删除')
    if sub_ids & FRAMEWORK_IDS:
        raise HTTPException(422, '知识库默认主题框架目录不支持删除，仅支持在此基础上增删改自定义目录')

    new_tree = copy.deepcopy(tree)
    found_new = _find_node_with_ancestors(new_tree, cat_id)
    assert found_new is not None
    new_siblings, new_idx, _, _ = found_new
    new_siblings.pop(new_idx)
    remaining_flat = flatten(new_tree)
    remaining_leaves = {n['id']: n for n in remaining_flat if n['leaf']}
    if not remaining_leaves:
        raise HTTPException(422, '至少保留一个可用的末级知识目录')

    docs = _scope_knowledge_docs(db, user, sub_ids)
    moved_count = 0
    if docs:
        if any(not can_record(db, user, doc, write=True) for doc in docs):
            raise HTTPException(403, '该目录包含其他成员的资料，仅管理员或团队长可迁移并删除')
        target_id = str(move_to_category_id or '').strip()
        if not target_id:
            raise HTTPException(
                409,
                f'该目录及子目录下共有 {len(docs)} 份资料，请先选择转移目标目录后再删除',
            )
        if target_id in sub_ids or target_id not in remaining_leaves:
            raise HTTPException(422, '转移目标必须是保留目录树中的有效末级目录')
        dest = remaining_leaves[target_id]
        ts = now()
        for doc in docs:
            doc.payload = {
                **doc.payload,
                'category_id': dest['id'],
                'category_path': dest['path'],
            }
            doc.updated_at = ts
        moved_count = len(docs)

    imgs = [
        row for row in db.scalars(select(Record).where(Record.kind == 'kb_images'))
        if live_record(row, 'kb_images') and (row.payload or {}).get('category_id') in sub_ids and can_record(db, user, row)
    ]
    if imgs:
        if any(not can_record(db, user, img, write=True) for img in imgs):
            raise HTTPException(403, '该图库目录包含其他成员的图片，仅管理员或团队长可迁移并删除')
        img_target_id = str(move_to_category_id or '').strip()
        if not img_target_id or img_target_id in sub_ids or img_target_id not in remaining_leaves or not remaining_leaves[img_target_id].get('is_image_dir'):
            img_dest = remaining_leaves.get('production-images-boss') or next(
                (n for n in remaining_leaves.values() if n.get('is_image_dir')), None,
            )
        else:
            img_dest = remaining_leaves[img_target_id]
        if img_dest:
            ts = now()
            for img in imgs:
                img.payload = {
                    **img.payload,
                    'category_id': img_dest['id'],
                    'category_path': img_dest['path'],
                }
                img.updated_at = ts
            moved_count += len(imgs)

    save_user_tree(db, user, new_tree)
    return {
        'deleted_id': cat_id,
        'moved_docs_count': moved_count,
        **serialize_tree(new_tree),
    }


def move_documents(db, user, doc_ids: list[str], target_category_id: str) -> dict:
    unique_ids = list(dict.fromkeys(str(k or '').strip() for k in doc_ids if str(k or '').strip()))
    if not unique_ids or len(unique_ids) > 200:
        raise HTTPException(422, '请选择 1 至 200 份要转移的知识资料')
    dest = leaf_for(db, user, target_category_id)
    rows: list[Record] = []
    for key in unique_ids:
        row = db.get(Record, key)
        if not live_record(row, 'knowledge'):
            raise HTTPException(404, '知识资料不存在或已删除')
        if not can_record(db, user, row, write=True):
            raise HTTPException(403, f'没有权限转移资料「{(row.payload or {}).get("title") or key}」')
        rows.append(row)
    ts = now()
    for row in rows:
        row.payload = {
            **row.payload,
            'category_id': dest['category_id'],
            'category_path': dest['category_path'],
        }
        row.updated_at = ts
    db.flush()
    return {
        'moved_count': len(rows),
        'category_id': dest['category_id'],
        'category_path': dest['category_path'],
        'ids': [r.id for r in rows],
    }


def path_matches(path):
    parts = list(PurePosixPath(str(path).replace('\\', '/')).parts)
    if parts:
        parts[-1] = PurePosixPath(parts[-1]).stem
    paths = [(c['id'], c['path']) for c in CATEGORIES.values() if c['leaf']]
    for key, name in paths.copy():
        if name.startswith(PRODUCT_PATH_PREFIX):
            product_path = name.removeprefix(PRODUCT_PATH_PREFIX)
            paths.extend(((key, product_path), (key, f'产品库/{product_path}')))
    paths.extend((key, f'2-产品库/{name}') for key, name in LEGACY_PRODUCTS.items())
    matches = set()
    for key, name in paths:
        wanted = name.split('/')
        # A single-segment category must be a folder, rather than a bare filename.
        last = len(parts) - (len(wanted) == 1)
        if any(parts[i:i + len(wanted)] == wanted for i in range(last)):
            matches.add(key)
    return matches


def legacy_product_destination(key, title):
    candidates = {
        'product-savings': ('product-life-increasing', 'product-life-leveraged',
                            'product-annuity-fast', 'product-annuity-standard', 'product-annuity-personal'),
        'product-medical': ('product-medical-standard', 'product-medical-simple', 'product-medical-no-disclosure',
                            'product-medical-cancer', 'product-medical-tax', 'product-medical-high-end',
                            'product-medical-cancer-recurrence'),
        'product-critical-illness': ('product-critical-annual', 'product-critical-long-term'),
        'product-tax-health': ('product-medical-tax', 'product-nursing-tax'),
    }.get(key, ())
    if key == 'product-pension':
        return 'product-annuity-personal'
    # A broad legacy label alone doesn't identify the subtype.
    aliases = {
        'product-critical-long-term': ('长期重疾险', '终身重疾险', '长期/终身重疾险'),
        'product-medical-tax': ('税优医疗', '税优防癌险', '税优医疗/防癌险'),
        'product-annuity-fast': ('快返年金险', '快返年金', '快返养老年金险', '快返养老年金'),
    }
    matched = [candidate for candidate in candidates
               if any(label in title for label in aliases.get(candidate, (CATEGORIES[candidate]['name'],)))]
    return matched[0] if len(matched) == 1 else None


def infer(path):
    matches = path_matches(path)
    if len(matches) != 1:
        return UNCLASSIFIED.copy()
    key = matches.pop()
    if key in LEGACY_PRODUCTS:
        key = legacy_product_destination(key, PurePosixPath(str(path).replace('\\', '/')).stem)
    return leaf(key) if key else UNCLASSIFIED.copy()


def migrate(db, Record):
    from sqlalchemy import select, update
    # Keep document and batch IDs so existing draft and import references remain valid.
    db.execute(update(Record).where(
        Record.kind.in_(('knowledge', 'import_batch')), Record.ip_id.is_not(None),
    ).values(ip_id=None))
    custom_ids: set[str] = set()
    ts = now()
    for tree_row in db.scalars(select(Record).where(Record.kind == 'knowledge_tree')):
        if isinstance(tree_row.payload, dict) and isinstance(tree_row.payload.get('tree'), list):
            repaired, changed = ensure_framework_nodes(tree_row.payload['tree'])
            if changed:
                tree_row.payload = {**tree_row.payload, 'tree': repaired}
                tree_row.updated_at = ts
            for n in flatten(repaired):
                if n['leaf']:
                    custom_ids.add(n['id'])
    for row in db.scalars(select(Record).where(Record.kind == 'knowledge')):
        payload = row.payload
        key = payload.get('category_id')
        title = payload.get('title') or ''
        path = payload.get('path') or ''
        previous = payload.get('category_path')
        original = payload.get('previous_product_category')
        restored = GENERAL_LEAVES_BY_PATH.get(original) if isinstance(original, str) else None
        # Preserve files filed under user-defined custom categories across restarts.
        if key and key in custom_ids and key not in LEGACY_PRODUCTS and previous:
            if key in BUILTIN_RENAMES and any(old in previous for old in BUILTIN_RENAMES[key]):
                row.payload = {**payload, 'category_path': CATEGORIES[key]['path']}
            elif isinstance(previous, str) and (previous == '7-客户档案' or previous.startswith('7-客户档案/')):
                row.payload = {**payload, 'category_path': normalize_customer_kb_path(previous)}
            continue
        # The product-only release unfiled general documents and moved five known
        # reference files to standard medical insurance. Restore only those moves.
        if restored and (not key or (
            key == 'product-medical-standard'
            and MEDICAL_REFERENCE_FILINGS.get(title) == restored
            and path == f'{title}.md'
        )):
            destination = leaf(restored)
        elif key in LEGACY_PRODUCTS:
            target = legacy_product_destination(key, title)
            destination = leaf(target) if target else UNCLASSIFIED
        elif key in CATEGORIES and CATEGORIES[key]['leaf']:
            destination = leaf(key)
        elif key or 'category_id' not in payload:
            destination = infer(path)
        else:
            continue
        if any(payload.get(field) != value for field, value in destination.items()) or 'category_id' not in payload:
            row.payload = {**payload, **destination}
            if not original and previous:
                row.payload = {**row.payload, 'previous_product_category': previous}
    _migrate_legacy_customer_kb_paths(db)
