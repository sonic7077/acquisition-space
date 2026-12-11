"""Knowledge filing taxonomy and legacy archive migration."""
from pathlib import PurePosixPath
from fastapi import HTTPException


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
            node('product-annuity-fast', '快返养老年金险'),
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
        node('production-finished','成稿'),node('production-topics','选题'),node('production-notes','随手记')]),
]


def flatten(nodes=TREE,parent=''):
    result=[]
    for n in nodes:
        path=parent+'/'+n['name'] if parent else n['name']
        result.append({**n,'path':path,'leaf':not n['children']})
        result.extend(flatten(n['children'],path))
    return result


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


def leaf(key):
    category=CATEGORIES.get(key) if isinstance(key,str) else None
    if not category or not category['leaf']:
        raise HTTPException(422,'请指定有效的末级知识目录，主目录不可作为导入位置')
    return {'category_id':category['id'],'category_path':category['path']}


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
                            'product-medical-cancer', 'product-medical-tax'),
        'product-critical-illness': ('product-critical-annual', 'product-critical-long-term'),
        'product-tax-health': ('product-medical-tax', 'product-nursing-tax'),
    }.get(key, ())
    if key == 'product-pension':
        return 'product-annuity-personal'
    # A broad legacy label alone doesn't identify the subtype.
    aliases = {
        'product-critical-long-term': ('长期重疾险', '终身重疾险', '长期/终身重疾险'),
        'product-medical-tax': ('税优医疗', '税优防癌险', '税优医疗/防癌险'),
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
    for row in db.scalars(select(Record).where(Record.kind == 'knowledge')):
        payload = row.payload
        key = payload.get('category_id')
        title = payload.get('title') or ''
        path = payload.get('path') or ''
        previous = payload.get('category_path')
        original = payload.get('previous_product_category')
        restored = GENERAL_LEAVES_BY_PATH.get(original) if isinstance(original, str) else None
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
