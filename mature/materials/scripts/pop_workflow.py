"""Receipt-backed orchestration for POP shop maintenance. Imports are lazy to retain offline commands."""
from pathlib import Path
import hashlib
import json


# The two-shop title copier uses these workbook readers and import functions directly.
from pop_title_dispatch import import_delivery as _import_delivery
from pop_title_workflow import _workbook_titles, repair_failed_title_rows


def complete_short_title_import(args, delivery, seller, client, agent=None):
    from heideng_merchant.mature_runtime import registered_browser_profile
    from pop_title_workflow import complete_short_title_import as complete
    return complete(args,delivery,seller,client,agent,
        product_ids=getattr(args,'_maintenance_product_ids',None), sku_ids=getattr(args,'_maintenance_sku_ids',None),
        resolve_profile=registered_browser_profile,repair_handler=repair_failed_title_rows)


def finish_external_images(args, handoff, seller, client, agent):
    """Reconcile previous automatic jobs and direct only exact unresolved slots to pre-binding review."""
    from pop_score_images_pending import reviewed_image_handoff
    return reviewed_image_handoff(args, handoff, seller, client, agent)
