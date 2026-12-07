"""Freeze the requested rows and factors in a JD score export before looking up live slots."""
from collections import Counter, defaultdict
from pathlib import Path
import csv
import hashlib
import re

from pop_safety import atomic_json, fingerprint

# A score factor can involve several independent fields. A factor is never evidence of an empty slot.
ROUTES = {
    'white': ('31 白底图', '核实缺口及原图，质检后绑定'),
    'transparent': ('36 透明图', '核实缺口与该 SKU 的白底依赖'),
    'scene1': ('32 场景图第1位', '按实际规格审核图样'),
    'scene2': ('32 场景图第2位', '按实际规格审核图样'),
    'selling-image': ('33 卖点图', '用已确认的卖点原文核图'),
    'selling-points': ('卖点文案', '保留原文，按 SKU 补足三条并回读'),
    'short-title': ('短标题', '读实值，按原批次提交及核验'),
    'portrait': ('商品主图的 3:4 竖图组', '按颜色组核 rectangleImages 的数量、位置及质量'),
    'square': ('商品主图的方图组', '按颜色组核 mainImages 的数量、位置及质量'),
    'search': ('搜推素材 51 / 52 / 53', '每个槽位分别核类目规则、输入尺寸、审核与 T+1'),
    'size': ('尺码助手', '核实尺码表及尺码依据'),
    'attrs': ('必填／重要属性', '核实当前类目模板及商品事实'),
    'audit-attrs': ('属性审核', '按原驳回理由及对应属性处理'),
    'video': ('主图视频', '核实同款授权视频及目标 SKU'),
    'qualification': ('品牌／类目资质', '核实驳回原因和资质'),
}
FACTORS = {
    '白底图': 'white', '缺白底图': 'white', '透明图': 'transparent', '缺透明图': 'transparent',
    '卖点数小于三': 'selling-points', '卖点不足三条': 'selling-points', '卖点图': 'selling-image',
    '场景图1': 'scene1', '场景图2': 'scene2',
    '长图质量': 'portrait', '长图数量不足': 'portrait', '主图长图质量': 'portrait',
    '方图数量不足': 'square', '方图质量': 'square', '正方图质量': 'square',
    '搜索推荐图质量': 'search', '搜推图质量': 'search', '尺码助手': 'size',
    '必填属性没写全': 'attrs', '重要属性没写全': 'attrs', '属性审核违规': 'audit-attrs',
    '主图视频': 'video', '短标题': 'short-title', '品牌审核违规': 'qualification', '类目审核违规': 'qualification',
}
COUNTS = {'缺白底图_SKU数': 'white', '缺透明图_SKU数': 'transparent', '缺卖点图_SKU数': 'selling-image',
          '缺场景图1_SKU数': 'scene1', '缺场景图2_SKU数': 'scene2'}
MATERIAL = {'white': ('white',), 'transparent': ('transparent',), 'scene1': ('scene1',),
            'scene2': ('scene2',), 'selling-image': ('selling',), 'short-title': ('shortTitle',)}
NATIVE_ACTIONS = set(MATERIAL) | {'attrs'}
IDS = re.compile(r'[1-9][0-9]*\Z')
AVAILABLE = {'white','transparent','scene1','scene2','selling-image','selling-points','short-title'}
PLATFORM = {'qualification','audit-attrs'}


def disposition(action):
    if action in AVAILABLE:
        return '可按已授权范围核实并办理'
    if action in PLATFORM:
        return '需平台审核或资质'
    return '先核对应图组、类目或商品事实'


def _rows(path):
    if path.suffix.lower() == '.csv':
        for encoding in ('utf-8-sig', 'gb18030'):
            try:
                with path.open(encoding=encoding, newline='') as stream:
                    return list(csv.reader(stream))
            except UnicodeDecodeError:
                if encoding == 'gb18030':
                    raise
    if path.suffix.lower() == '.xlsx':
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=True)
        try:
            sheets = []
            for sheet in workbook:
                values = iter(sheet.values)
                header = next(values, ())
                if {'SKU', 'SPU'} <= set(header) or ('SPU' in header and set(header) & COUNTS.keys()):
                    sheets.append([header, *values])
            if len(sheets) != 1:
                raise ValueError('请使用只含一张诊断明细或优先级汇总的工作簿')
            return sheets[0]
        finally:
            workbook.close()
    raise ValueError('诊断表支持 CSV 或 XLSX')


def parse_report(path, priority=None, actions=()):
    path = Path(path)
    source_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    rows = _rows(path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != source_hash:
        raise ValueError('读取期间诊断表发生变化，请重新规划')
    if not rows:
        raise ValueError('诊断表为空')
    header = [str(v or '').strip() for v in rows[0]]
    columns = [k for k in header if k]
    if len(set(columns)) != len(columns) or 'SPU' not in columns:
        raise ValueError('诊断表列名重复或缺少 SPU')
    detail = 'SKU' in columns and '算分但未配置因子项' in columns
    if not detail and not set(columns).intersection(COUNTS):
        raise ValueError('诊断表需要逐 SKU 问题列或按 SPU 汇总的缺口列')
    level = (priority or ('P0' if '优先级' in columns else 'ALL')).upper()
    if level != 'ALL' and '优先级' not in columns:
        raise ValueError('该表没有优先级列，无法证明所选范围')
    wanted = sorted(set(actions))
    if set(wanted) - ROUTES.keys():
        raise ValueError('诊断动作不在支持范围内')
    selected, counts, whole, unknown = [], Counter(), Counter(), Counter()
    seen, owners = set(), {}
    products, all_products = set(), set()
    for n, raw in enumerate(rows[1:], 2):
        if not any(v is not None and str(v).strip() for v in raw):
            continue
        if len(raw) != len(header):
            raise ValueError(f'诊断表第 {n} 行列数异常')
        row = {k: str(v if v is not None else '').strip() for k, v in zip(header, raw)}
        pid, sid = row['SPU'], row.get('SKU') if detail else None
        if not IDS.fullmatch(pid) or (detail and not IDS.fullmatch(sid or '')):
            raise ValueError(f'诊断表第 {n} 行商品或 SKU 编号无效')
        if (pid, sid) in seen or (sid and sid in owners and owners[sid] != pid):
            raise ValueError(f'诊断表第 {n} 行重复或商品归属冲突')
        seen.add((pid, sid))
        owners[sid] = pid
        all_products.add(pid)
        in_scope = level == 'ALL' or row.get('优先级', '').upper() == level
        if detail:
            names = set(filter(None, (x.strip() for x in re.split(r'[,，、;；\n]', row['算分但未配置因子项']))))
            issues = dict.fromkeys({FACTORS[name] for name in names if name in FACTORS}, 1)
            if in_scope:
                unknown.update(names - FACTORS.keys())
        else:
            issues = {}
            sizes = [row[k] for k in ('清单内SKU数','SPU下SKU数') if k in columns]
            if any(not v.isdecimal() for v in sizes) or len(sizes)==2 and int(sizes[0])>int(sizes[1]):
                raise ValueError(f'诊断表第 {n} 行 SKU 范围数量无效')
            for column, action in COUNTS.items():
                if column in columns:
                    value = row.get(column, '')
                    if not re.fullmatch('[0-9]+', value):
                        raise ValueError(f'诊断表第 {n} 行缺口数量不明确：{column}')
                    if sizes and int(value) > min(map(int, sizes)):
                        raise ValueError(f'诊断表第 {n} 行槽位数超过 SKU 范围')
                    if int(value):
                        issues[action] = int(value)
        whole.update(issues)
        if not in_scope:
            continue
        products.add(pid)
        counts.update(issues)
        tasks = {k: v for k,v in issues.items() if not wanted or k in wanted}
        if tasks or (detail and not wanted):
            selected.append({'productId': pid, 'skuId': sid, 'issues': tasks, 'factors': sorted(names) if detail else [],
                             'listedSkus': row.get('清单内SKU数'), 'productSkus': row.get('SPU下SKU数'),
                             'score': row.get('信息分')})
    if not products:
        raise ValueError(f'诊断表无 {level} 范围的商品')
    result = {'sourceHash': source_hash, 'priority': level,
              'mode': 'sku' if detail else 'spu-counts', 'selectedActions': wanted,
              'allSpus': len(all_products), 'selectedSpus': len(products),
              'allCounts': dict(whole), 'selectedCounts': dict(counts),
              'outsideCounts': dict(whole - counts), 'unknownFactors': dict(unknown), 'rows': selected,
              'routes': {k: {'field': ROUTES[k][0], 'disposition': disposition(k), 'nextAction': ROUTES[k][1]}
                         for k in sorted(counts) if not wanted or k in wanted}}
    result['selectionHash'] = fingerprint(result)
    return result


def project(report, observed, needed, coverage):
    """Intersect the report with actual SKU ownership, missing slots and the selected factor."""
    by_pid = defaultdict(list)
    for row in observed:
        by_pid[row['productId']].append(row)
    allowed = defaultdict(set)
    gaps = []
    for requested in report['rows']:
        pid, sid = requested['productId'], requested['skuId']
        siblings = by_pid[pid]
        members = [row for row in siblings if not sid or row['skuId'] == sid]
        for action, count in requested['issues'].items():
            for slot in MATERIAL.get(action, ()):
                if sid and len(members) != 1:
                    gaps.append({'productId': pid, 'skuId': sid, 'slot': slot, 'reason': 'SKU归属或在售状态待核'})
                    continue
                actual = [r['skuId'] for r in members if slot in needed[r['skuId']]]
                if not sid:
                    full = str(len(siblings))
                    if (requested['listedSkus'] != full or requested['productSkus'] != full or len(actual) > count
                            or any(r['slots'][slot]['state'] == 'unknown' for r in siblings)):
                        gaps.append({'productId': pid, 'slot': slot, 'reason': '汇总数量不足以确认具体SKU，请补逐SKU明细'})
                        continue
                for target in actual:
                    allowed[target].add(slot)
    for sid in needed:
        needed[sid] = [s for s in needed[sid] if s in allowed[sid]]
    coverage.update(reportSelection={k:v for k,v in report.items() if k != 'rows'}, reportTargetGaps=gaps)
    # Other read lanes do not block an independently verified authorized cell.
    types = {'white':31,'transparent':36,'scene1':32,'scene2':32,'selling':33}
    requested_kinds = defaultdict(set)
    for r in report['rows']:
        for member in by_pid[r['productId']]:
            if r['skuId'] is None or r['skuId'] == member['skuId']:
                requested_kinds[member['skuId']].update(types[s] for a in r['issues'] for s in MATERIAL.get(a,()) if s in types)
    coverage['materialReadGaps'] = {
        sid:[int(k) for k in missing if int(k) in requested_kinds[sid]]
        for sid,missing in coverage.get('materialReadGaps', {}).items() if requested_kinds[sid] & set(map(int, missing))}
    # Product-wide changes require both an included factor and the normal --complete-attrs authorization.
    attr_targets = {r['productId'] for r in report['rows'] if 'attrs' in r['issues']
                    and any(not r['skuId'] or live['skuId'] == r['skuId'] for live in by_pid[r['productId']])}
    coverage['productAttributes'] = {k:v for k,v in coverage.get('productAttributes',{}).items() if k in attr_targets}
    coverage['attributeCounts'] = dict(Counter(v['status'] for v in coverage['productAttributes'].values()))
    coverage['rejectedTargets'] = []
    coverage['reportFollowUp'] = [{
        'action': name, 'field': route['field'], 'nextAction': route['nextAction'],
        'reportedCount': report['selectedCounts'][name]
    } for name,route in report['routes'].items() if name not in MATERIAL]
    if report['unknownFactors']:
        coverage['reportFollowUp'].append({'action':'unmapped-factors','counts':report['unknownFactors']})


def register_options(parser):
    parser.add_argument('--diagnosis-report', type=Path)
    parser.add_argument('--priority', help='按表内优先级；带优先级的表默认 P0，明确全量传 ALL')
    parser.add_argument('--report-action', action='append', choices=sorted(ROUTES), default=[])


def selection(args):
    path = getattr(args, 'diagnosis_report', None)
    actions, priority = getattr(args, 'report_action', ()) or (), getattr(args, 'priority', None)
    if path:
        if getattr(args, 'target_spu_id', None) or getattr(args, 'include_off_shelf_spu', ()) or getattr(args,'exclude_spu_id', ()):
            raise ValueError('请直接在诊断表选择本次商品范围')
        return parse_report(path, priority, actions)
    if priority or actions:
        raise ValueError('指定优先级或问题类型需要 --diagnosis-report')
    return None


def compare_selection(report, coverage):
    if report and (coverage or {}).get('reportSelection', {}).get('selectionHash') != report['selectionHash']:
        raise ValueError('本目录已冻结不同诊断范围，请沿原范围继续或另建任务目录')


def summary(report):
    return {k: v for k, v in report.items() if k != 'rows'}


def register(sub):
    p = sub.add_parser('plan-score-report', help='按优先级拆解诊断表中的实际处理位置与缺口')
    p.add_argument('--output-dir', type=Path, required=True)
    register_options(p)
    p = sub.add_parser('check-score-images', help='核已选商品图片组和各搜推槽位的独立证据')
    register_options(p)
    p.add_argument('--profile', required=True)
    p.add_argument('--expected-shop-name', required=True)
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--search-readback', type=Path, help='可选的本店官方搜推素材逐 SKU 原单回读 JSON')
    p = sub.add_parser('compare-score-reports', help='按 SKU／因子核对两期诊断表')
    p.add_argument('--before', type=Path, required=True)
    p.add_argument('--after', type=Path, required=True)
    p.add_argument('--before-date', required=True)
    p.add_argument('--after-date', required=True)
    p.add_argument('--output-dir', type=Path, required=True)
    p = sub.add_parser('maintain-report-points', help='逐 SKU 合并、提交并回读不足三条的 POP 卖点')
    register_options(p)
    p.add_argument('--profile', required=True)
    p.add_argument('--expected-shop-name', required=True)
    p.add_argument('--output-dir', type=Path, required=True)
    p.add_argument('--candidates', type=Path, help='宿主按真实 SKU 准备的 JSON {skuId: [候选词组]}')
    p.add_argument('--confirm', choices=['FILL_MISSING_POINTS'])
    p.add_argument('--recheck', action='store_true', help='只读重新核实包括原已通过的 SKU')
    p.add_argument('--allow-text-model', action='store_true', help='已获授权时按现有店铺文本通道生成缺少的候选')


def run(args, agent):
    if args.command == 'compare-score-reports':
        from pop_score_evidence import compare_exports
        return compare_exports(args)
    report = selection(args)
    if report is None:
        raise ValueError('需要提供 --diagnosis-report')
    if args.command == 'check-score-images':
        from pop_score_evidence import check_images
        return check_images(args, report, agent)
    if args.command == 'maintain-report-points':
        from pop_report_points import maintain
        return maintain(args, report, agent)
    path = args.output_dir / 'diagnosis-report.json'
    atomic_json(path, report)
    return {'status': 'planned', **summary(report), 'reportFile': str(path), 'platformWrites': 0}
