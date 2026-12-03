"""Bound merchant console output while the original material receipt keeps its complete evidence."""
from itertools import islice


def compact_coverage(coverage):
    summary = {key: value for key, value in coverage.items()
               if isinstance(value, (int, bool)) or key in (
                   'status', 'scope', 'attributeInventoryScope', 'inventoryReadProgressFile', 'materialReadProgressFile')}
    for key in ('slotCounts', 'preGenerationSlotCounts', 'skuCountsBySlotState', 'shortTitleCounts',
                'attributeCounts', 'healthCoverage'):
        value = coverage.get(key)
        if isinstance(value, dict):
            summary[key] = {name: count for name, count in value.items()
                            if isinstance(count, (int, bool, str)) or count is None}
    for key in ('materialReadGaps', 'skuReferences', 'productReferences', 'productAttributes',
                'imageReviewTargets', 'rejectedTargets'):
        value = coverage.get(key)
        if isinstance(value, (list, dict)):
            summary[key + 'Count'] = len(value)
    gaps = coverage.get('materialReadGaps')
    if gaps:
        summary['materialReadGapExamples'] = [
            {'skuId': sku, 'types': kinds} for sku, kinds in islice(gaps.items(), 3)]
    for name in ('inventoryReadProgress', 'materialReadProgress'):
        value = coverage.get(name)
        if isinstance(value, dict):
            summary[name] = {key: count for key, count in value.items()
                             if isinstance(count, (int, bool)) or key in ('status', 'progressFile')}
    if isinstance(coverage.get('inventory'), dict):
        summary['inventory'] = compact_coverage(coverage['inventory'])
    return summary
