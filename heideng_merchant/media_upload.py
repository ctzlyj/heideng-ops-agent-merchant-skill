"""Identify accepted shop media by its actual platform name and the uploaded bytes."""
from hashlib import sha256
import io
from pathlib import Path
import re


def platform_image_name(name):
    if sum(1 if c.isascii() else 2 for c in name) <= 64:
        return name
    return 'image-' + sha256(name.encode()).hexdigest()[:32] + Path(name).suffix.lower()


class UploadImage(io.BytesIO):
    """The mature upload client needs a name and immutable bytes; PIL can read the same stream."""

    def __init__(self, name, data):
        super().__init__(data)
        self.name = name

    def read_bytes(self):
        return self.getvalue()


def matching_original(url, expected, size):
    import requests
    if not re.fullmatch(r'jfs/[a-zA-Z0-9_./-]+', url) or '..' in url.split('/'):
        return False
    hashed, length = sha256(), 0
    with requests.get('https://img10.360buyimg.com/imgzone/' + url, timeout=30, stream=True,
                      allow_redirects=False) as response:
        if response.status_code != 200:
            return False
        for chunk in response.iter_content(65536):
            length += len(chunk)
            if length > size:
                return False
            hashed.update(chunk)
    return length == size and hashed.hexdigest() == expected


def named_images(cli, intent, name):
    candidates, seen, page = {}, set(), 1
    total = pages = None
    while True:
        result = cli.get('jdo-product-material', '/rest/sp-product/v0/media-zones/{zoneId}/images',
                         {'zoneId': intent['zoneId'], 'categoryId': intent['categoryId'], 'imgName': Path(name).stem,
                          'page': page, 'pageSize': 50})
        if (not isinstance(result, dict) or result.get('success', True) is not True
                or result.get('errorList') or result.get('partial') or result.get('truncated')):
            return None
        rows = result.get('data')
        if not isinstance(rows, list) or len(rows) > 50:
            return None
        if any(not isinstance(row, dict) or not row.get('imgId')
               or type(row['imgId']) not in (str, int) for row in rows):
            return None
        ids = {str(row.get('imgId')) for row in rows}
        if ids & seen or len(ids) != len(rows):
            return None
        seen.update(ids)
        meta = result.get('paginationData')
        if meta is not None and not isinstance(meta, dict):
            return None
        more = None
        for part in (result, meta or {}):
            if part.get('partial') or part.get('truncated') or part.get('complete', True) is not True:
                return None
            if any(str(part[k]) != str(page) for k in ('pageNum','page','currentPage') if k in part):
                return None
            if 'totalItems' in part:
                raw = str(part['totalItems'])
                if not re.fullmatch(r'[0-9]{1,15}', raw) or total is not None and int(raw) != total:
                    return None
                total = int(raw)
            for k in ('hasMore', 'hasNext', 'hasNextPage', 'totalPages'):
                if k not in part:
                    continue
                flag = part[k]
                if k == 'totalPages':
                    if not re.fullmatch(r'[0-9]{1,15}', str(flag)) or int(flag) < page and (page != 1 or rows):
                        return None
                    if pages is not None and pages != int(flag):
                        return None
                    pages = int(flag)
                    flag = pages > page
                if type(flag) is not bool or (more is not None and more != flag):
                    return None
                more = flag
        if pages is not None:
            if (more is not None and more != (page < pages)) or page > max(pages, 1):
                return None
            more = page < pages
        if total is not None:
            if len(seen) > total or more is not None and more != (len(seen) < total):
                return None
            more = len(seen) < total
        if not rows and more:
            return None
        for row in rows:
            url = str(row.get('imgUrl') or '')
            if (row.get('imgName') == name and str(row.get('categoryId')) == str(intent['categoryId'])
                    and row.get('imgId') and 'jfs/' in url):
                key = url[url.index('jfs/'):]
                if key in candidates:
                    return None
                candidates[key] = row
        if more is False or (more is None and len(rows) < 50):
            break
        page += 1
    return candidates


def reconcile_image(cli, old, intent, shop):
    """Absence, ambiguity and mismatches leave the original submission pending."""
    if (old.get('shopIdentity') and old['shopIdentity'] != shop
            or any(str(old.get(k)) != str(intent[k]) for k in ('zoneId', 'categoryId', 'sha256', 'uploadSha256'))
            or old.get('name') != intent['name']):
        return None
    canonical = intent['platformName']
    if old.get('platformName', canonical) != canonical:
        return None
    names = {canonical} if old.get('platformName') else {canonical, intent['name']}
    candidates = {}
    for name in sorted(names):
        found = named_images(cli, intent, name)
        if found is None:
            return None
        if any(key in candidates and candidates[key] != row for key,row in found.items()):
            return None
        candidates.update(found)
    matches = [(url, row) for url, row in candidates.items()
               if row.get('imgSize') in (None, intent['uploadBytes'], str(intent['uploadBytes']))
               and matching_original(url, intent['uploadSha256'], intent['uploadBytes'])]
    if len(matches) != 1:
        return None
    url, row = matches[0]
    return {**old, **intent, 'platformName': row['imgName'], 'imgUrl': url, 'status': 'succeeded', 'imgId': str(row['imgId']),
            'reconciled': True, 'originalStatus': old.get('status')}


def media_space(api):
    zones = api.get('jdo-product-material', '/rest/sp-product/v0/media-zones').get('data') or []
    zone = next((z['zoneId'] for z in zones if z.get('zoneType') == 1), None)
    if zone is None:
        raise ValueError('未找到本店图片空间')
    cats = api.get('jdo-product-material', '/rest/sp-product/v0/media-zones/{zoneId}/categories',
                   {'zoneId':zone, 'page':1, 'pageSize':100}).get('data') or []
    cat = next((c['categoryId'] for c in cats if c.get('categoryName') == '我的本地文件' or c.get('status') == 1), None)
    if cat is None:
        raise ValueError('本店图片空间无可用目录')
    return zone, cat
