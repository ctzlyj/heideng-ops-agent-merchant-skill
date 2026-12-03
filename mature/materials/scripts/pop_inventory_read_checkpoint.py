"""Read and resume a frozen seller catalogue. These records do not grant write scope."""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from threading import RLock
from uuid import uuid4

from pop_safety import atomic_json, fingerprint
from pop_title_io import FileLock, read_json


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _keys(records, field):
    if not isinstance(records, list):
        raise ValueError('库存目录未返回明确的列表')
    ids = [str(row.get(field) or '') for row in records]
    if not all(ids) or len(set(ids)) != len(ids):
        raise ValueError('库存目录的商品或 SKU 编号缺失、重复')
    return ids


class InventoryReadCheckpoint:
    def __init__(self, output_dir, shop, *, operation, selection, resume):
        self.progress_path = Path(output_dir) / 'inventory-read-progress.json'
        self.state_dir = Path(output_dir) / '.state' / 'inventory-reads'
        self.shop = {k: str(shop.get(k) or '').strip() for k in ('shopId', 'venderId', 'shopName')}
        if not all(self.shop.values()) or not operation:
            raise ValueError('在售目录读取需要当前已核实的店铺和业务入口')
        if shop.get('profile'):
            self.shop['profile'] = str(shop['profile'])
        self.operation = operation
        self.selection = selection
        self.scope = fingerprint({'version': 1, 'shop': self.shop, 'operation': operation, 'selection': selection})
        self.resume = resume
        self.guard = RLock()
        self.last_summary = None

    @contextmanager
    def session(self):
        with FileLock(self.state_dir / 'reader.lock'):
            if self.resume:
                original = read_json(self.progress_path)
                if not isinstance(original, dict) or not re.fullmatch('[a-f0-9]{32}', str(original.get('runId', ''))):
                    raise ValueError('本目录没有原在售目录检查点，请新建只读任务')
                self.run_id = original['runId']
            else:
                self.run_id = uuid4().hex
            database = self.state_dir / (self.run_id + '.sqlite3')
            if self.resume and not database.is_file():
                raise ValueError('原在售目录检查点文件缺失')
            self.db_path = database
            self.db = sqlite3.connect(database, check_same_thread=False)
            try:
                if self.resume:
                    if self.db.execute('SELECT scope_hash FROM run').fetchone() != (self.scope,):
                        raise ValueError('不允许复用其他店铺、所选商品/SKU或其他任务的目录')
                else:
                    self._create()
                self._publish('inventory-reading')
                try:
                    yield self
                except BaseException:
                    self._publish('inventory-read-incomplete')
                    raise
                self._publish('inventory-read-complete')
            finally:
                self.db.close()

    def _create(self):
        self.db.executescript("""
            CREATE TABLE run(scope_hash TEXT NOT NULL, selection TEXT NOT NULL, started TEXT NOT NULL, sku_groups INTEGER NOT NULL);
            CREATE TABLE pages(size INTEGER, page INTEGER, total INTEGER NOT NULL, at TEXT NOT NULL, receipt TEXT NOT NULL,
                               PRIMARY KEY(size,page));
            CREATE TABLE product_index(size INTEGER, product TEXT, PRIMARY KEY(size,product));
            CREATE TABLE products(product TEXT PRIMARY KEY, at TEXT NOT NULL, sku_rows TEXT NOT NULL);
            CREATE TABLE sku_owners(sku TEXT PRIMARY KEY, product TEXT NOT NULL);
            CREATE INDEX product_read_times ON products(at);
        """)
        with self.db:
            self.db.execute('INSERT INTO run VALUES(?,?,?,0)', (self.scope, json.dumps(self.selection, ensure_ascii=False), _now()))

    def product_page(self, fetch, page, size):
        if not isinstance(page, int) or not isinstance(size, int) or min(page, size) < 1:
            raise ValueError('在售目录分页参数无效')
        with self.guard:
            saved = self.db.execute('SELECT receipt FROM pages WHERE size=? AND page=?', (size, page)).fetchone()
        if saved is not None:
            return json.loads(saved[0])
        result = fetch(page, size)
        rows = result.get('items')
        ids = _keys(rows, 'productId')
        total = int(result['totalItems'])
        actual_page = int(result.get('pageNum') or result.get('currentPage') or page)
        if actual_page != page or total < 0 or len(ids) > min(size, total) or (not ids and total):
            raise ValueError('在售商品分页范围或总数不符')
        with self.guard:
            with self.db:
                previous = self.db.execute('SELECT total FROM pages LIMIT 1').fetchone()
                if previous is not None and previous[0] != total:
                    raise ValueError('在售商品总数在目录分页期间发生变化，请新建盘点')
                try:
                    self.db.executemany('INSERT INTO product_index VALUES(?,?)', ((size, pid) for pid in ids))
                except sqlite3.IntegrityError as error:
                    raise ValueError('同一在售商品出现在不同的目录页，请重新盘点') from error
                self.db.execute('INSERT INTO pages VALUES(?,?,?,?,?)', (size, page, total, _now(), json.dumps(result)))
            self._publish('inventory-reading')
        return result

    def sku_group(self, fetch, group):
        """fetch must be the official complete, validated, paginated SKU lookup for these product IDs."""
        ids = [str(value) for value in group]
        if len(set(ids)) != len(ids) or not all(ids):
            raise ValueError('SKU 查询不得包含重复或空的商品编号')
        if not ids:
            return []
        marks = ','.join('?' for _ in ids)
        with self.guard:
            saved = self.db.execute(f'SELECT product,sku_rows FROM products WHERE product IN ({marks})', ids).fetchall()
        known = {pid: json.loads(raw) for pid, raw in saved}
        remaining = [pid for pid in ids if pid not in known]
        if remaining:
            fetched = fetch(remaining)
            skus = _keys(fetched, 'skuId')
            parts = {pid: [] for pid in remaining}
            owners = []
            for sid, row in zip(skus, fetched):
                pid = str(row.get('productId') or '')
                if pid not in parts:
                    raise ValueError('SKU 查询返回了所选商品分组之外的记录')
                parts[pid].append(row)
                owners.append((sid, pid))
            with self.guard:
                try:
                    with self.db:
                        self.db.executemany('INSERT INTO sku_owners VALUES(?,?)', owners)
                        now = _now()
                        self.db.executemany('INSERT INTO products VALUES(?,?,?)',
                                            ((pid, now, json.dumps(rows, ensure_ascii=False)) for pid, rows in parts.items()))
                        self.db.execute('UPDATE run SET sku_groups=sku_groups+1')
                except sqlite3.IntegrityError as error:
                    raise ValueError('并行分组返回重复的商品或 SKU，请核对范围') from error
                self._publish('inventory-reading')
            known.update(parts)
        return [row for pid in ids for row in known[pid]]

    def _publish(self, status):
        started, groups = self.db.execute('SELECT started,sku_groups FROM run').fetchone()
        pages, total, first_page, last_page = self.db.execute('SELECT COUNT(*),MAX(total),MIN(at),MAX(at) FROM pages').fetchone()
        products, first_group, last_group = self.db.execute('SELECT COUNT(*),MIN(at),MAX(at) FROM products').fetchone()
        seen = [time for time in (first_page, last_page, first_group, last_group) if time is not None]
        skus = self.db.execute('SELECT COUNT(*) FROM sku_owners').fetchone()[0]
        self.last_summary = {'runId': self.run_id, 'status': status, 'operation': self.operation, 'shopIdentity': self.shop,
                             'startedAt': started, 'firstObservationAt': min(seen, default=None),
                             'lastObservationAt': max(seen, default=None), 'resumed': self.resume, 'productListTotal': total,
                             'completedProductPages': pages, 'completedSkuGroups': groups, 'productsWithSkuRead': products,
                             'observedSkuCount': skus, 'scope': 'original-read-only-inventory',
                             'scopeFingerprint': self.scope, 'checkpointFile': str(self.db_path),
                             'requiresFreshReadBeforeWrite': True, 'platformWrites': 0, 'progressFile': str(self.progress_path)}
        atomic_json(self.progress_path, self.last_summary)
