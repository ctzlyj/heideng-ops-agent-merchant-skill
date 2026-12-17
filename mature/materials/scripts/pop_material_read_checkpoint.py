"""Durable observations for a read-only material census. A receipt never authorizes a write."""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import time
from uuid import uuid4

from pop_safety import atomic_json, fingerprint
from pop_title_io import FileLock, read_json


def _now():
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _lane(kinds):
    return ','.join(str(kind) for kind in sorted(set(map(int, kinds))))


class MaterialReadCheckpoint:
    def __init__(self, output_dir, shop, online_rows, *, operation, resume, slots, value_for, inventory_run_id=None):
        self.output_dir = Path(output_dir)
        self.progress_path = self.output_dir / 'material-read-progress.json'
        self.state_dir = self.output_dir / '.state' / 'material-reads'
        self.shop = {key: str(shop.get(key) or '').strip() for key in ('shopId', 'venderId', 'shopName')}
        if not all(self.shop.values()) or not operation:
            raise ValueError('素材读取检查点需要已核验的店铺及业务入口')
        if shop.get('profile'):
            self.shop['profile'] = str(shop['profile'])
        self.operation = operation
        self.resume = resume
        self.inventory_run_id = inventory_run_id
        self.slots = slots
        self.value_for = value_for
        self.owners = {}
        self.sku_status = {}
        for row in online_rows:
            sku, product = str(row.get('skuId') or ''), str(row.get('productId') or '')
            if not sku or not product or sku in self.owners:
                raise ValueError('素材读取检查点的在售商品与 SKU 范围不完整或重复')
            self.owners[sku] = product
            status = row.get('skuStatus', row.get('status'))
            self.sku_status[sku] = str(status) if status is not None else None
        self.last_summary = None

    @contextmanager
    def session(self, jobs):
        requests = {}
        for group, kinds, scope in jobs:
            lane = _lane(kinds)
            for item in group:
                sku = str(item)
                key = (sku, lane, scope)
                if sku not in self.owners or key in requests or not lane:
                    raise ValueError('素材检查点的 SKU 查询维度超出冻结范围或重复')
                requests[key] = self.owners[sku]
        signature = fingerprint({'format': 1, 'shop': self.shop, 'operation': self.operation,
                                 **({'inventoryRunId': self.inventory_run_id} if self.inventory_run_id else {}),
                                 'owners': self.owners, 'skuStatus': self.sku_status, 'requests': sorted(requests), 'slots': self.slots})
        with FileLock(self.state_dir / 'reader.lock'):
            prior = read_json(self.progress_path) if self.resume else None
            if self.resume and self.inventory_run_id:
                inventory = read_json(self.output_dir / 'inventory-read-progress.json') or {}
                if inventory.get('runId') != self.inventory_run_id:
                    raise ValueError('当前库存目录与要续办的素材读取任务不一致')
                # An interrupted catalogue scan may not have started its material queries.
                if prior is not None and not isinstance(prior, dict):
                    raise ValueError('原素材读取进度格式无效')
                if prior is None or prior.get('inventoryRunId') != self.inventory_run_id:
                    self.resume = False
            if self.resume:
                if not isinstance(prior, dict) or not re.fullmatch('[0-9a-f]{32}', str(prior.get('runId', ''))):
                    raise ValueError('当前目录没有可续办的原素材读取任务')
                self.run_id = prior['runId']
            else:
                self.run_id = uuid4().hex
            self.db_path = self.state_dir / (self.run_id + '.sqlite3')
            if self.resume and not self.db_path.is_file():
                raise ValueError('原素材读取分片回执缺失')
            self.db = sqlite3.connect(self.db_path)
            try:
                if self.resume:
                    stored = self.db.execute('SELECT scope_hash FROM run').fetchone()
                    if stored != (signature,):
                        raise ValueError('素材读取检查点的店铺、商品、SKU、查询类型或任务入口已变化')
                else:
                    self._create(signature, requests)
                self._publish()
                self._dirty = False
                self._last_publish = None  # Make the first durable page immediately visible.
                try:
                    yield self
                finally:
                    if self._dirty:
                        self._publish()
            finally:
                self.db.close()

    def _create(self, signature, requests):
        self.db.executescript("""
            CREATE TABLE run(scope_hash TEXT NOT NULL, started_at TEXT NOT NULL, read_batches INTEGER NOT NULL);
            CREATE TABLE observations(sku TEXT, lane TEXT, scope INTEGER, product TEXT NOT NULL,
                                      state TEXT NOT NULL, receipt TEXT, gaps TEXT, seen_at TEXT,
                                      PRIMARY KEY(sku, lane, scope));
            CREATE INDEX by_state ON observations(state, sku);
            CREATE INDEX by_gap ON observations(seen_at, sku) WHERE gaps IS NOT NULL;
            CREATE INDEX by_time ON observations(seen_at);
            CREATE TABLE slot_counts(slot TEXT, state TEXT, count INTEGER NOT NULL, PRIMARY KEY(slot, state));
        """)
        with self.db:
            self.db.execute('INSERT INTO run VALUES(?,?,0)', (signature, _now()))
            self.db.executemany("INSERT INTO observations(sku,lane,scope,product,state) VALUES(?,?,?,?,'unread')",
                                ((*key, product) for key, product in requests.items()))

    def cached_rows(self, group, kinds, scope):
        if not self.resume or not group:
            return {}
        marks = ','.join('?' for _ in group)
        sql = f"SELECT sku, receipt FROM observations WHERE state='observed' AND lane=? AND scope=? AND sku IN ({marks})"
        return {sku: json.loads(raw) for sku, raw in self.db.execute(sql, (_lane(kinds), scope, *map(str, group)))}

    def record(self, group, kinds, scope, valid_rows, missing_ids):
        from pop_audit_scope import slot_state

        group = [str(v) for v in group]
        rows = {str(r['skuId']): r for r in valid_rows}
        missing = set(map(str, missing_ids))
        if (len(rows) != len(valid_rows) or len(group) != len(set(group)) or rows.keys() & missing
                or rows.keys() | missing != set(group)):
            raise ValueError('素材读取响应与当前分片的 SKU 不一致')
        lane, now = _lane(kinds), _now()
        totals = Counter()
        with self.db:
            for sku in group:
                row = rows.get(sku)
                state, raw, gaps = 'unverified', None, None
                if row is not None:
                    if str(row.get('productId', self.owners[sku])) != self.owners[sku]:
                        raise ValueError('素材分片返回了其他商品的 SKU')
                    materials = row.get('materials')
                    if not isinstance(materials, list):
                        raise ValueError('未确认的素材明细不能写成已读取')
                    if any(not isinstance(m, dict) or int(m.get('materialType') or 0) not in kinds for m in materials):
                        raise ValueError('素材读取返回了未请求的素材类型')
                    actionable = {}
                    for slot, (kind, order) in self.slots.items():
                        if kind not in kinds:
                            continue
                        matches = [m for m in materials if (int(m.get('materialType') or 0), int(m.get('order') or 0)) == (kind, order)]
                        status, _ = slot_state(matches, self.value_for)
                        totals[slot, status] += 1
                        if status in ('missing', 'rejected'):
                            actionable[slot] = status
                    state, raw = 'observed', json.dumps(row, ensure_ascii=False, separators=(',', ':'))
                    gaps = json.dumps(actionable, ensure_ascii=False) if actionable else None
                updated = self.db.execute("""UPDATE observations SET state=?, receipt=?, gaps=?, seen_at=?
                    WHERE sku=? AND lane=? AND scope=? AND state!='observed'""",
                                          (state, raw, gaps, now if row is not None else None, sku, lane, scope))
                if updated.rowcount != 1:
                    raise ValueError('待保存的素材读取回执已完成或不属于这次查询')
            self.db.executemany("""INSERT INTO slot_counts VALUES(?,?,?) ON CONFLICT(slot,state)
                                   DO UPDATE SET count=count+excluded.count""",
                                ((slot, state, count) for (slot, state), count in totals.items()))
            self.db.execute('UPDATE run SET read_batches=read_batches+1')
        # Commit every page. The JSON progress view counts the entire inventory,
        # so refresh it by elapsed time and always flush on exit, even on errors.
        self._dirty = True
        if self._last_publish is None or time.monotonic() - self._last_publish >= 2:
            self._publish()
            self._last_publish = time.monotonic()
            self._dirty = False

    def summary(self):
        counts = dict(self.db.execute('SELECT state, COUNT(*) FROM observations GROUP BY state'))
        remaining = self.db.execute("SELECT COUNT(DISTINCT sku) FROM observations WHERE state!='observed'").fetchone()[0]
        requested = self.db.execute('SELECT COUNT(DISTINCT sku) FROM observations').fetchone()[0]
        slot_counts = {}
        for slot, state, count in self.db.execute('SELECT slot,state,count FROM slot_counts ORDER BY slot,state'):
            slot_counts.setdefault(slot, {})[state] = count
        examples = [{'productId': product, 'skuId': sku, 'slots': json.loads(gaps)} for product, sku, gaps in
                    self.db.execute('SELECT product,sku,gaps FROM observations WHERE gaps IS NOT NULL ORDER BY seen_at,sku LIMIT 20')]
        missing_reads = [{'skuId': sku, 'productId': product, 'materialTypes': [int(kind) for kind in lane.split(',')],
                          'scope': scope} for sku, product, lane, scope in self.db.execute(
            "SELECT sku,product,lane,scope FROM observations WHERE state='unverified' ORDER BY sku LIMIT 20")]
        started, batches = self.db.execute('SELECT started_at,read_batches FROM run').fetchone()
        first = self.db.execute('SELECT MIN(seen_at) FROM observations').fetchone()[0]
        last = self.db.execute('SELECT MAX(seen_at) FROM observations').fetchone()[0]
        return {'runId': self.run_id, 'inventoryRunId': self.inventory_run_id, 'operation': self.operation, 'shopIdentity': self.shop,
                'status': 'read-incomplete' if remaining else 'read-complete', 'startedAt': started,
                'firstObservationAt': first, 'lastObservationAt': last, 'readBatches': batches,
                'requestedSkuCount': requested, 'completeSkuCount': requested - remaining,
                'observedSkuScopes': counts.get('observed', 0), 'unreadSkuScopes': counts.get('unread', 0),
                'unverifiedSkuScopes': counts.get('unverified', 0), 'observedSlotCounts': slot_counts,
                'knownGapExamples': examples, 'unverifiedReadExamples': missing_reads, 'requiresFreshReadBeforeWrite': True, 'platformWrites': 0,
                'checkpointFile': str(self.db_path), 'progressFile': str(self.progress_path)}

    def _publish(self):
        self.last_summary = self.summary()
        atomic_json(self.progress_path, self.last_summary)
