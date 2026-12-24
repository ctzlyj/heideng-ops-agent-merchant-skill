"""TDD regressions for v0.5.13:
1. Windows watched-directory live upgrade (no need to close Antigravity/IDE).
2. Native multi-reference image pass-through (pos 2-6) in image-refresh.
3. Fee UX overhaul: first popup "记住小额免弹窗", explicit in-chat fee authorization,
   and global dialog mutex + task grant eliminating multi-popup storms.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch, Mock
import zipfile

from PIL import Image

from heideng_merchant import cli, distribution, fee_consent, fee_wait, image_budget, update_catalog, update_client
from heideng_merchant.distribution import MANIFEST, RECEIPT, SKILL_NAME, install_archive, rollback, verify_install
from heideng_merchant.safety import SafetyError, atomic_json, read_json
from tests.fee_consent import synthetic_rates
from tests.test_update_loop import FakeSource, package

ROOT = Path(__file__).resolve().parents[1]


def _make_png_bytes(color=(30, 90, 180), size=(64, 64)):
    buf = io.BytesIO()
    Image.new('RGB', size, color).save(buf, format='PNG')
    return buf.getvalue()


def _package_with_files(root: Path, version: str, extra: dict[str, bytes] | None = None) -> Path:
    raw = {
        'SKILL.md': ('---\nname: ' + SKILL_NAME + '\n---\nbody ' + version).encode('utf-8'),
        'VERSION': version.encode('utf-8'),
        'heideng_merchant/__init__.py': f'VERSION="{version}"\n'.encode('utf-8'),
    }
    if extra:
        raw.update(extra)
    manifest = {
        'schemaVersion': 1,
        'skill': SKILL_NAME,
        'version': version,
        'files': {name: hashlib.sha256(data).hexdigest() for name, data in raw.items()},
    }
    raw[MANIFEST] = (json.dumps(manifest, ensure_ascii=False, sort_keys=True, separators=(',', ':')) + '\n').encode('utf-8')
    archive = root / f'pkg-{version}-{len(raw)}.zip'
    with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as zf:
        for name, data in raw.items():
            zf.writestr(name, data)
    return archive


class WatchedDirectoryLiveUpgradeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'state'
        self.target = self.root / 'skills' / SKILL_NAME

    def test_stage_directory_created_outside_skills_discovery(self):
        bundle = _package_with_files(self.root, '1.0.0')
        seen_stages = []
        original_replace = distribution.os.replace

        def spy_replace(src, dst):
            p = Path(src)
            if p.name.startswith('.' + SKILL_NAME + '.stage-'):
                seen_stages.append(p.resolve())
            return original_replace(src, dst)

        with patch('heideng_merchant.distribution.os.replace', side_effect=spy_replace):
            res = install_archive(bundle, self.target, self.state, expected_sha=update_catalog.digest(bundle))
        self.assertEqual(res['status'], 'installed')
        self.assertTrue(seen_stages)
        for stage in seen_stages:
            self.assertFalse(stage.is_relative_to(self.target.parent), f'stage leaked into skills dir: {stage}')

    def test_windows_watched_directory_winerror5_upgrades_and_rolls_back_in_place(self):
        old_pkg = _package_with_files(
            self.root, '1.0.0', {'heideng_merchant/obsolete_mod.py': b'VALUE = 1\n'}
        )
        new_pkg = _package_with_files(
            self.root, '1.1.0', {'heideng_merchant/fresh_mod.py': b'VALUE = 2\n'}
        )
        install_archive(old_pkg, self.target, self.state, expected_sha=update_catalog.digest(old_pkg))
        pycache = self.target / 'heideng_merchant' / '__pycache__'
        pycache.mkdir(parents=True, exist_ok=True)
        (pycache / 'obsolete_mod.cpython-312.pyc').write_bytes(b'stale-pyc')

        original_replace = distribution.os.replace
        target_resolved = self.target.resolve()

        def watched_dir_replace(src, dst):
            if Path(src).resolve() == target_resolved and Path(src).is_dir():
                err = PermissionError(13, 'directory watched by host')
                err.winerror = 5
                raise err
            return original_replace(src, dst)

        with patch('heideng_merchant.distribution.os.replace', side_effect=watched_dir_replace), \
             patch('heideng_merchant.distribution.os.name', 'nt'), \
             patch('heideng_merchant.distribution.time.sleep'):
            result = install_archive(new_pkg, self.target, self.state, expected_sha=update_catalog.digest(new_pkg))

        self.assertEqual(result['status'], 'installed')
        self.assertEqual(result['version'], '1.1.0')
        self.assertEqual(result.get('switchMode'), 'in-place')
        verified = verify_install(self.target)
        self.assertTrue(verified['valid'], verified)
        self.assertEqual(verified['version'], '1.1.0')
        self.assertTrue((self.target / 'heideng_merchant' / 'fresh_mod.py').is_file())
        self.assertFalse((self.target / 'heideng_merchant' / 'obsolete_mod.py').exists())
        self.assertFalse((pycache / 'obsolete_mod.cpython-312.pyc').exists())
        self.assertFalse((self.state / 'install-journal.json').exists())

        history = read_json(self.state / 'install-history.json')
        backup = Path(history['previous']).resolve()
        self.assertFalse(backup.is_relative_to(self.target.parent))
        self.assertTrue((backup / 'heideng_merchant' / 'obsolete_mod.py').is_file())

        # Rollback must also succeed while the target directory remains watched.
        with patch('heideng_merchant.distribution.os.replace', side_effect=watched_dir_replace), \
             patch('heideng_merchant.distribution.os.name', 'nt'), \
             patch('heideng_merchant.distribution.time.sleep'):
            rb = rollback(self.target, self.state)
        self.assertEqual(rb['status'], 'rolled-back')
        self.assertEqual(rb['version'], '1.0.0')
        self.assertTrue(verify_install(self.target)['valid'])
        self.assertTrue((self.target / 'heideng_merchant' / 'obsolete_mod.py').is_file())
        self.assertFalse((self.target / 'heideng_merchant' / 'fresh_mod.py').exists())

    def test_interrupted_in_place_sync_recovers_original_version(self):
        old_pkg = _package_with_files(self.root, '1.0.0', {'heideng_merchant/keep_v1.py': b'v=1\n'})
        new_pkg = _package_with_files(self.root, '1.1.0', {'heideng_merchant/new_v2.py': b'v=2\n'})
        install_archive(old_pkg, self.target, self.state, expected_sha=update_catalog.digest(old_pkg))

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        key = Ed25519PrivateKey.generate()
        trust = {
            'schemaVersion': 1,
            'repository': 'ctzlyj/heideng-ops-agent-merchant-skill',
            'ref': 'refs/heads/codex/merchant-foundation',
            'keys': {'owner': key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()},
        }
        update_client.configure(self.state, self.target, trust)

        original_replace = distribution.os.replace
        target_resolved = self.target.resolve()
        file_writes = {'n': 0}

        def crash_mid_sync(src, dst):
            src_p, dst_p = Path(src), Path(dst)
            if src_p.resolve() == target_resolved and src_p.is_dir():
                err = PermissionError(13, 'directory watched')
                err.winerror = 5
                raise err
            if dst_p.resolve().is_relative_to(target_resolved) and dst_p.name != RECEIPT:
                file_writes['n'] += 1
                original_replace(src, dst)
                if file_writes['n'] == 1:
                    raise SystemExit('simulated-crash-mid-in-place-sync')
                return
            return original_replace(src, dst)

        with patch('heideng_merchant.distribution.os.replace', side_effect=crash_mid_sync), \
             patch('heideng_merchant.distribution.os.name', 'nt'), \
             patch('heideng_merchant.distribution.time.sleep'):
            with self.assertRaises(SystemExit):
                install_archive(new_pkg, self.target, self.state, expected_sha=update_catalog.digest(new_pkg))

        self.assertFalse(verify_install(self.target)['valid'])
        journal = read_json(self.state / 'install-journal.json')
        self.assertEqual(journal.get('mode'), 'in-place')

        recovered = update_client.recover_switch(self.state)
        self.assertTrue(recovered['valid'], recovered)
        self.assertEqual(recovered['version'], '1.0.0')
        self.assertTrue((self.target / 'heideng_merchant' / 'keep_v1.py').is_file())
        self.assertFalse((self.target / 'heideng_merchant' / 'new_v2.py').exists())
        self.assertFalse((self.state / 'install-journal.json').exists())

    def test_update_client_apply_succeeds_under_watched_directory_lock(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives import serialization
        key = Ed25519PrivateKey.generate()
        trust = {
            'schemaVersion': 1,
            'repository': 'ctzlyj/heideng-ops-agent-merchant-skill',
            'ref': 'refs/heads/codex/merchant-foundation',
            'keys': {'owner': key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()},
        }
        v1 = package(self.root, '1.0.0')
        v2 = package(self.root, '1.1.0')
        install_archive(v1, self.target, self.state, expected_sha=update_catalog.digest(v1))
        update_client.configure(self.state, self.target, trust)
        with zipfile.ZipFile(v2) as zf:
            mh = hashlib.sha256(zf.read(MANIFEST)).hexdigest()
        sha = update_catalog.digest(v2)
        row = {
            'id': 'release-' + sha[:10], 'version': '1.1.0', 'status': 'stable',
            'sha256': sha, 'gitBlob': sha[:40], 'sizeBytes': v2.stat().st_size,
            'manifestSha256': mh, 'dependencyFingerprint': update_catalog.dependency_fingerprint({}),
            'compatibility': {'pythonMinimum': '3.11', 'platforms': []},
        }
        envelope = update_catalog.sign(
            {'schemaVersion': 1, 'sequence': 1, 'repository': trust['repository'],
             'expiresAt': time.time() + 3600, 'releases': [row], 'recoveries': []},
            key, 'owner',
        )
        source = FakeSource(envelope, {sha[:40]: v2.read_bytes()})

        original_replace = distribution.os.replace
        target_resolved = self.target.resolve()

        def watched_dir_replace(src, dst):
            if Path(src).resolve() == target_resolved and Path(src).is_dir():
                err = PermissionError(13, 'directory watched')
                err.winerror = 5
                raise err
            return original_replace(src, dst)

        with patch('heideng_merchant.distribution.os.replace', side_effect=watched_dir_replace), \
             patch('heideng_merchant.distribution.os.name', 'nt'), \
             patch('heideng_merchant.distribution.time.sleep'):
            result = update_client.apply(self.state, source=source)

        self.assertEqual(result['version'], '1.1.0')
        self.assertTrue(verify_install(self.target)['valid'])


class MultiReferenceImagePassThroughTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'state'
        self.run_dir = self.root / 'run'
        self.enterContext(patch.dict(os.environ, HEIDENG_MERCHANT_HOME=str(self.state)))
        self.enterContext(patch('heideng_merchant.media_catalog.key_for', return_value=None))
        self.enterContext(patch('heideng_merchant.media_catalog.image_rates', side_effect=synthetic_rates))
        refresh_scripts = str(ROOT / 'mature' / 'refresh' / 'scripts')
        self.enterContext(patch.object(sys, 'path', [refresh_scripts, *sys.path]))

    def _load_refresh_module(self, name: str):
        import importlib
        sys.modules.pop(name, None)
        return importlib.import_module(name)

    def test_new_job_persists_reference_angles_and_download_sources_honors_it(self):
        new_job = self._load_refresh_module('new_job')
        download_sources = self._load_refresh_module('download_sources')
        common = self._load_refresh_module('_common')

        new_job.main([
            'new_job.py', str(self.run_dir),
            '--profile', 'pop-fixture', '--vender-id', '100', '--shop-name', 'FixtureShop',
            '--products', '9001', '--scope', 'main', '--main-positions', '1',
            '--reference-angles', '3',
        ])
        job = common.load_job(self.run_dir)
        self.assertEqual(job.get('referenceAngles'), 3)

        # Build snapshot + plan with pos 1 target and pos 2..5 sibling carousel URLs.
        urls = [f'jfs/t1/1/1/1/p{i}.jpg' for i in range(1, 6)]
        detail = {
            'productInfo': {'productName': 'Tall Oval Tub'},
            'skuList': [{'skuId': 501, 'skuName': 'L', 'length': 80, 'width': 55, 'height': 68}],
            'material': {
                'mainImages': [{
                    'uuid': 'common',
                    'imageInfoList': [{'imgUrl': u, 'orderSort': i} for i, u in enumerate(urls, 1)],
                }],
            },
        }
        (self.run_dir / 'products' / '9001').mkdir(parents=True, exist_ok=True)
        atomic_json(self.run_dir / 'products' / '9001' / 'before-apply.json', detail)
        plan = {
            'products': [{'productId': 9001, 'title': 'Tall Oval Tub', 'positions': [{'position': 1, 'url': urls[0]}]}],
            'tasks': {
                'k1': {
                    'key': 'k1', 'productId': 9001, 'scope': 'main',
                    'currentUrl': urls[0], 'absoluteUrl': 'https://img10.360buyimg.com/imgzone/' + urls[0],
                    'sourceKey': common.image_key(urls[0]),
                },
            },
        }
        atomic_json(self.run_dir / 'plan-batch.json', plan)

        color_by_name = {
            'p1.jpg': _make_png_bytes((200, 10, 10)),
            'p2.jpg': _make_png_bytes((10, 200, 10)),
            'p3.jpg': _make_png_bytes((10, 10, 200)),
            'p4.jpg': _make_png_bytes((200, 200, 10)),
            'p5.jpg': _make_png_bytes((200, 10, 200)),
        }

        def fake_get(url, **kwargs):
            resp = Mock()
            resp.status_code = 200
            resp.raise_for_status.return_value = None
            name = url.rsplit('/', 1)[-1]
            resp.content = color_by_name[name]
            return resp

        # Note: omit --reference-angles on CLI; download_sources must pick up job['referenceAngles'] == 3.
        with patch.object(download_sources.requests, 'get', side_effect=fake_get):
            download_sources.main(['download_sources.py', str(self.run_dir)])

        angle_dir = self.run_dir / 'sources' / 'reference-angles'
        imgs = sorted(angle_dir.glob('9001-pos*.img'))
        self.assertEqual(len(imgs), 3, imgs)
        self.assertEqual([p.name.split('-')[1] for p in imgs], ['pos2', 'pos3', 'pos4'])
        for img in imgs:
            meta = read_json(img.with_suffix('.source.json'))
            self.assertEqual(meta['sha256'], hashlib.sha256(img.read_bytes()).hexdigest())
        ctx = read_json(self.run_dir / 'reference-context.json')
        downloaded_entries = [
            row for row in ctx['products']['9001']['siblingCarouselUrls'] if row.get('localFile')
        ]
        self.assertEqual([row['position'] for row in downloaded_entries], [2, 3, 4])
        self.assertTrue(all(row['localFile'].startswith('reference-angles/') for row in downloaded_entries))

    def test_generate_uses_agent_selected_references_never_forces_all_carousel_images(self):
        generate = self._load_refresh_module('generate')

        self.run_dir.mkdir(parents=True, exist_ok=True)
        for d in ('products', 'sources', 'generated', 'patch-bodies'):
            (self.run_dir / d).mkdir(exist_ok=True)

        primary1 = _make_png_bytes((220, 20, 20), (128, 128))
        primary2 = _make_png_bytes((180, 120, 40), (128, 128))
        pos2_promo = _make_png_bytes((20, 220, 20), (128, 128))   # noisy promo poster -> Agent skips!
        pos3_side = _make_png_bytes((20, 20, 220), (128, 128))    # clean side angle -> Agent picks!
        pos5_gift = _make_png_bytes((200, 200, 20), (128, 128))   # gift closeup -> Agent picks!
        out_bytes = _make_png_bytes((80, 160, 240), (1024, 1024))

        (self.run_dir / 'sources' / 'primary01.img').write_bytes(primary1)
        (self.run_dir / 'sources' / 'primary02.img').write_bytes(primary2)
        angles_dir = self.run_dir / 'sources' / 'reference-angles'
        angles_dir.mkdir(exist_ok=True)
        (angles_dir / '9001-pos2-aaaaaaaa.img').write_bytes(pos2_promo)
        (angles_dir / '9001-pos3-bbbbbbbb.img').write_bytes(pos3_side)
        (angles_dir / '9001-pos5-cccccccc.img').write_bytes(pos5_gift)
        (angles_dir / '9002-pos2-dddddddd.img').write_bytes(pos2_promo)

        # Even with referenceAngles=5 in job.json (candidate download limit), generate.py must NOT
        # blindly attach unscreened carousel images; only Agent-selected referenceImages are attached.
        job = {
            'profile': 'pop-fixture', 'venderId': 100, 'shopName': 'FixtureShop',
            'productIds': [9001, 9002], 'size': '1024x1024', 'scope': 'main',
            'mainPositions': [1], 'referenceAngles': 5,
        }
        plan = {
            'products': [
                {'productId': 9001, 'title': 'Oval Tub', 'positions': [{'position': 1, 'key': 'k1', 'url': 'jfs/t1/1/1/1/p1.jpg'}]},
                {'productId': 9002, 'title': 'Flat Mat', 'positions': [{'position': 1, 'key': 'k2', 'url': 'jfs/t1/1/1/1/p2.jpg'}]},
            ],
            'tasks': {
                'k1': {'key': 'k1', 'productId': 9001, 'scope': 'main', 'currentUrl': 'jfs/t1/1/1/1/p1.jpg', 'sourceKey': 'primary01'},
                'k2': {'key': 'k2', 'productId': 9002, 'scope': 'main', 'currentUrl': 'jfs/t1/1/1/1/p2.jpg', 'sourceKey': 'primary02'},
            },
        }
        atomic_json(self.run_dir / 'job.json', job)
        atomic_json(self.run_dir / 'plan-batch.json', plan)

        # Agent picks pos3 + pos5 for k1 (skipping noisy pos2), and passes plain string (no extras) for k2!
        atomic_json(self.run_dir / 'host-prompts.json', {
            'k1': {
                'prompt': 'Clean studio shot preserving oval tub and gift',
                'referenceImages': ['reference-angles/9001-pos3-bbbbbbbb.img', 'pos5'],
            },
            'k2': 'Clean flat mat shot needing primary only',
        })

        buf = io.StringIO()
        with redirect_stdout(buf):
            generate.main(['generate.py', str(self.run_dir), '--quote-only'])
        quote = json.loads(buf.getvalue())
        extras_k1 = quote['designs']['k1'].get('extraReferences')
        self.assertIsNotNone(extras_k1, quote['designs']['k1'])
        self.assertEqual([e['position'] for e in extras_k1], [3, 5])
        self.assertEqual(extras_k1[0]['sha256'], hashlib.sha256(pos3_side).hexdigest())
        self.assertEqual(extras_k1[1]['sha256'], hashlib.sha256(pos5_gift).hexdigest())
        # k2 must NOT have any unscreened carousel images forced onto it!
        self.assertNotIn('extraReferences', quote['designs']['k2'])

        approval_file = self.run_dir / 'fee-approval.json'
        with patch.object(fee_consent, '_ask_merchant', return_value=True):
            fee_consent.confirm_fee(
                quote, self.state, approval_file, max_requests=2, quote_path=self.run_dir / 'image-quote.json'
            )

        captured_by_prompt = {}

        class FakePinnedClient:
            def __init__(self, model, api_key):
                self.model = model

            def edit_image(self, *, prompt, images, size, **options):
                captured_by_prompt[prompt] = [Path(p).read_bytes() for p in images]
                return out_bytes

            def last_receipt(self):
                return {'requestId': 'req-multi-1'}

        with patch.object(generate, 'PinnedClient', FakePinnedClient), \
             patch.object(generate.common, 'resolve_api_key', return_value='sk-fixture-test-only'):
            generate.main(['generate.py', str(self.run_dir), '--fee-approval-file', str(approval_file)])

        self.assertEqual(
            captured_by_prompt['Clean studio shot preserving oval tub and gift'],
            [primary1, pos3_side, pos5_gift],
        )
        self.assertEqual(
            captured_by_prompt['Clean flat mat shot needing primary only'],
            [primary2],
        )

        # Standalone host-references.json / --reference-images-file works with --design-brief-file,
        # and tampering/path-escape/missing files are strictly blocked.
        run2 = self.root / 'run-refs-file'
        for d in ('products', 'sources', 'generated', 'patch-bodies'):
            (run2 / d).mkdir(parents=True, exist_ok=True)
        (run2 / 'sources' / 'primary01.img').write_bytes(primary1)
        (run2 / 'sources' / 'reference-angles').mkdir()
        tamper_pos3 = run2 / 'sources' / 'reference-angles' / '9001-pos3-bbbbbbbb.img'
        tamper_pos3.write_bytes(pos3_side)
        atomic_json(run2 / 'job.json', {**job, 'productIds': [9001]})
        atomic_json(run2 / 'plan-batch.json', {
            'products': [plan['products'][0]],
            'tasks': {'k1': plan['tasks']['k1']},
        })
        brief_file = run2 / 'brief.txt'
        brief_file.write_text('Merchant unified prompt text', encoding='utf-8')
        refs_file = run2 / 'host-references.json'

        # Path traversal must be rejected.
        atomic_json(refs_file, {'k1': ['../job.json']})
        with self.assertRaises((ValueError, SafetyError)):
            generate.main(['generate.py', str(run2), '--design-brief-file', str(brief_file), '--quote-only'])

        # Missing explicitly selected reference must be rejected (never silently dropped).
        atomic_json(refs_file, {'k1': ['reference-angles/9001-pos4-missing0.img']})
        with self.assertRaises(ValueError):
            generate.main(['generate.py', str(run2), '--design-brief-file', str(brief_file), '--quote-only'])

        # Valid host-references.json works with --design-brief-file, then tamper after quote is blocked.
        atomic_json(refs_file, {'k1': [3]})
        with redirect_stdout(io.StringIO()):
            generate.main(['generate.py', str(run2), '--design-brief-file', str(brief_file), '--quote-only'])
        quote2 = read_json(run2 / 'image-quote.json')
        self.assertEqual([e['position'] for e in quote2['designs']['k1']['extraReferences']], [3])
        approval2 = run2 / 'fee-approval.json'
        with patch.object(fee_consent, '_ask_merchant', return_value=True):
            fee_consent.confirm_fee(quote2, self.state, approval2, max_requests=1, quote_path=run2 / 'image-quote.json')

        tamper_pos3.write_bytes(_make_png_bytes((0, 0, 0), (128, 128)))
        tamper_calls = []

        class SpyClient(FakePinnedClient):
            def edit_image(self, *, prompt, images, size, **options):
                tamper_calls.append(images)
                return out_bytes

        with patch.object(generate, 'PinnedClient', SpyClient), \
             patch.object(generate.common, 'resolve_api_key', return_value='sk-fixture-test-only'):
            with self.assertRaises((ValueError, SystemExit)):
                generate.main(['generate.py', str(run2), '--unit', 'k1', '--fee-approval-file', str(approval2)])
        self.assertEqual(len(tamper_calls), 0)


class FeeUXOverhaulTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.state = self.root / 'state'
        self.enterContext(patch.dict(os.environ, HEIDENG_MERCHANT_HOME=str(self.state)))
        self.enterContext(patch('socket.socket.connect', side_effect=AssertionError('no external network')))
        self.enterContext(patch('heideng_merchant.media_catalog.key_for', return_value=None))
        self.enterContext(patch('heideng_merchant.media_catalog.image_rates', side_effect=synthetic_rates))

    def _quote(self, name: str, units: list[str], *, shop='FixtureShop', duplicate=False) -> tuple[Path, Path]:
        qpath = self.root / f'{name}-quote.json'
        opath = self.root / f'{name}-decision.json'
        scope = {'imageSize': '1024x1024', 'shop': shop, 'shopId': '1001', 'venderId': '2002'}
        if duplicate:
            scope['possibleDuplicateCharge'] = True
        atomic_json(qpath, {'scope': scope, 'units': units})
        return qpath, opath

    def _cli(self, argv: list[str], *, expect_rc: int = 0) -> dict:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(['--state', str(self.state), *argv])
        self.assertEqual(rc, expect_rc, buf.getvalue())
        return json.loads(buf.getvalue())

    def test_first_popup_remember_small_amount_avoids_subsequent_popups_within_limits(self):
        q1, o1 = self._quote('small1', ['u1'])
        seen_options = []

        def first_dialog(message, *, expires_at, remember_option=None, task_option=None):
            seen_options.append(remember_option)
            return {'approved': True, 'rememberSmallAmount': True, 'coverTask': False}

        with patch.object(fee_consent, '_ask_merchant', side_effect=first_dialog) as ask:
            res1 = self._cli([
                'confirm-image-fee', '--quote', str(q1), '--output', str(o1),
                '--max-requests', '1', '--ui', 'native', '--foreground',
            ])
        self.assertEqual(res1['status'], 'approved')
        self.assertEqual(ask.call_count, 1)
        self.assertTrue(seen_options and seen_options[0] and '记住小额免弹窗' in seen_options[0])

        policy = self._cli(['fee-policy', 'status'])
        self.assertTrue(policy['smallAmountAutoApprove']['enabled'])
        self.assertEqual(policy['smallAmountAutoApprove']['singleLimitCny'], '5.00')
        self.assertEqual(policy['smallAmountAutoApprove']['dailyLimitCny'], '20.00')

        # Second small quote must auto-approve with ZERO popups.
        q2, o2 = self._quote('small2', ['u1', 'u2'])
        with patch.object(fee_consent, '_ask_merchant', side_effect=AssertionError('unexpected popup')):
            res2 = self._cli([
                'confirm-image-fee', '--quote', str(q2), '--output', str(o2),
                '--max-requests', '2', '--ui', 'native', '--foreground',
            ])
        self.assertEqual(res2['status'], 'approved')
        self.assertEqual(res2.get('consentSource'), 'small-amount-remembered')
        approval2 = read_json(o2)
        image_budget.validate_approval(approval2, scope=approval2['scope'], units=approval2['units'])

        # Single quote exceeding ¥5.00 (100 * 0.06 = ¥6.00) must still prompt natively.
        q3, o3 = self._quote('large3', [f'u{i}' for i in range(100)])
        with patch.object(fee_consent, '_ask_merchant', return_value=False) as ask3:
            res3 = self._cli([
                'confirm-image-fee', '--quote', str(q3), '--output', str(o3),
                '--max-requests', '100', '--ui', 'native', '--foreground',
            ])
        self.assertEqual(res3['status'], 'declined')
        self.assertEqual(ask3.call_count, 1)

        # Disabling fee policy immediately restores native confirmation for small quotes.
        disabled = self._cli(['fee-policy', 'disable'])
        self.assertFalse(disabled['smallAmountAutoApprove']['enabled'])

        q4, o4 = self._quote('small4', ['u1'])
        with patch.object(fee_consent, '_ask_merchant', return_value=False) as ask4:
            res4 = self._cli([
                'confirm-image-fee', '--quote', str(q4), '--output', str(o4),
                '--max-requests', '1', '--ui', 'native', '--foreground',
            ])
        self.assertEqual(res4['status'], 'declined')
        self.assertEqual(ask4.call_count, 1)

    def test_chat_authorization_approves_without_popup_and_grants_task_budget(self):
        q1, o1 = self._quote('chat1', ['u1'])
        with patch.object(fee_consent, '_ask_merchant', side_effect=AssertionError('unexpected popup')):
            res1 = self._cli([
                '--case-ref', 'task-chat-01',
                'confirm-image-fee', '--quote', str(q1), '--output', str(o1),
                '--max-requests', '1', '--ui', 'native',
                '--chat-authorized', '--chat-authorization-note', '允许本次任务所有收费',
                '--task-budget-cny', '10.00',
            ])
        self.assertEqual(res1['status'], 'approved')
        self.assertEqual(res1.get('consentSource'), 'chat-authorized')
        approval1 = read_json(o1)
        image_budget.validate_approval(approval1, scope=approval1['scope'], units=approval1['units'])

        # Subsequent quotes in the SAME task (--case-ref task-chat-01) auto-approve with 0 popups.
        q2, o2 = self._quote('chat2', ['u1', 'u2'])
        with patch.object(fee_consent, '_ask_merchant', side_effect=AssertionError('unexpected popup')):
            res2 = self._cli([
                '--case-ref', 'task-chat-01',
                'confirm-image-fee', '--quote', str(q2), '--output', str(o2),
                '--max-requests', '2', '--ui', 'native', '--foreground',
            ])
        self.assertEqual(res2['status'], 'approved')
        self.assertEqual(res2.get('consentSource'), 'task-grant')
        approval2 = read_json(o2)
        image_budget.validate_approval(approval2, scope=approval2['scope'], units=approval2['units'])

        # Exceeding remaining task budget (200 * 0.06 = ¥12 > ¥9.82 left) must NOT silently approve.
        q3, o3 = self._quote('chat3-over', [f'u{i}' for i in range(200)])
        with patch.object(fee_consent, '_ask_merchant', return_value=False) as ask3:
            res3 = self._cli([
                '--case-ref', 'task-chat-01',
                'confirm-image-fee', '--quote', str(q3), '--output', str(o3),
                '--max-requests', '200', '--ui', 'native', '--foreground',
            ])
        self.assertEqual(res3['status'], 'declined')
        self.assertEqual(ask3.call_count, 1)

        # Possible duplicate charge must NEVER auto-approve via task grant.
        qdup, odup = self._quote('chat-dup', ['u1'], duplicate=True)
        with patch.object(fee_consent, '_ask_merchant', return_value=False) as ask_dup:
            res_dup = self._cli([
                '--case-ref', 'task-chat-01',
                'confirm-image-fee', '--quote', str(qdup), '--output', str(odup),
                '--max-requests', '1', '--ui', 'native', '--foreground',
            ])
        self.assertEqual(res_dup['status'], 'declined')
        self.assertEqual(ask_dup.call_count, 1)

        # Negative safety checks for --chat-authorized.
        qbad, obad = self._quote('chat-bad', ['u1'])
        self._cli([
            'confirm-image-fee', '--quote', str(qbad), '--output', str(obad),
            '--max-requests', '1', '--ui', 'native', '--chat-authorized',
        ], expect_rc=2)
        self._cli([
            'confirm-image-fee', '--quote', str(qbad), '--output', str(obad),
            '--max-requests', '1', '--ui', 'native', '--chat-authorized',
            '--chat-authorization-note', 'sk-' + 'fixture' + '1234567890abcdef',
        ], expect_rc=2)
        self._cli([
            'confirm-image-fee', '--quote', str(qbad), '--output', str(obad),
            '--max-requests', '1', '--ui', 'native', '--chat-authorized',
            '--chat-authorization-note', '允许本次任务所有收费', '--task-budget-cny', '500.00',
        ], expect_rc=2)
        self.assertFalse(obad.exists())

    def test_ten_parallel_quotes_in_one_task_produce_only_one_popup_and_never_stack(self):
        # Subtest A: 10 parallel quotes with --case-ref; popup #1 approves task grant -> 1 popup total.
        pairs = [self._quote(f'storm-a-{i}', [f'u{i}']) for i in range(10)]
        active = 0
        max_concurrent = 0
        calls = 0
        guard = threading.Lock()

        def single_task_dialog(message, *, expires_at, remember_option=None, task_option=None):
            nonlocal active, max_concurrent, calls
            with guard:
                active += 1
                calls += 1
                max_concurrent = max(max_concurrent, active)
            try:
                time.sleep(0.06)
                return {'approved': True, 'rememberSmallAmount': False, 'coverTask': True}
            finally:
                with guard:
                    active -= 1

        def run_one(idx):
            qpath, opath = pairs[idx]
            quote = read_json(qpath)
            return fee_consent.confirm_fee(
                quote, self.state, opath, max_requests=1, quote_path=qpath,
                quote_digest=hashlib.sha256(qpath.read_bytes()).hexdigest(),
                mode='foreground', case_ref='storm-task-a',
            )

        with patch.object(fee_consent, '_ask_merchant', side_effect=single_task_dialog):
            with ThreadPoolExecutor(max_workers=10) as pool:
                results = list(pool.map(run_one, range(10)))

        self.assertEqual(calls, 1, f'expected 1 dialog for 10 parallel quotes, got {calls}')
        self.assertEqual(max_concurrent, 1, 'native dialogs must never stack concurrently')
        for idx, res in enumerate(results):
            self.assertIn('approvalRef', res, res)
            self.assertTrue(pairs[idx][1].is_file())
            fee_consent.verified_receipt(read_json(pairs[idx][1]), self.state)

    def test_ten_parallel_quotes_without_case_ref_remember_small_amount_popups_once(self):
        pairs = [self._quote(f'storm-b-{i}', [f'u{i}']) for i in range(10)]
        calls = 0
        guard = threading.Lock()

        def remember_dialog(message, *, expires_at, remember_option=None, task_option=None):
            nonlocal calls
            with guard:
                calls += 1
            time.sleep(0.05)
            return {'approved': True, 'rememberSmallAmount': True, 'coverTask': False}

        def run_one(idx):
            qpath, opath = pairs[idx]
            quote = read_json(qpath)
            return fee_consent.confirm_fee(
                quote, self.state, opath, max_requests=1, quote_path=qpath,
                quote_digest=hashlib.sha256(qpath.read_bytes()).hexdigest(),
                mode='foreground',
            )

        with patch.object(fee_consent, '_ask_merchant', side_effect=remember_dialog):
            with ThreadPoolExecutor(max_workers=10) as pool:
                results = list(pool.map(run_one, range(10)))

        self.assertEqual(calls, 1)
        for idx, res in enumerate(results):
            self.assertIn('approvalRef', res, res)
            self.assertTrue(pairs[idx][1].is_file())

    def test_parallel_burst_decline_stops_remaining_queued_popups(self):
        pairs = [self._quote(f'storm-d-{i}', [f'u{i}']) for i in range(5)]
        calls = 0
        guard = threading.Lock()
        barrier = threading.Barrier(5)

        def decline_dialog(message, *, expires_at, remember_option=None, task_option=None):
            nonlocal calls
            with guard:
                calls += 1
            time.sleep(0.08)
            return False

        def run_one(idx):
            qpath, opath = pairs[idx]
            quote = read_json(qpath)
            barrier.wait(timeout=5)
            return fee_consent.confirm_fee(
                quote, self.state, opath, max_requests=1, quote_path=qpath,
                quote_digest=hashlib.sha256(qpath.read_bytes()).hexdigest(),
                mode='foreground', case_ref='storm-decline-1',
            )

        with patch.object(fee_consent, '_ask_merchant', side_effect=decline_dialog):
            with ThreadPoolExecutor(max_workers=5) as pool:
                results = list(pool.map(run_one, range(5)))

        self.assertEqual(calls, 1, f'declining popup #1 must suppress remaining burst popups, got {calls}')
        for idx, res in enumerate(results):
            self.assertEqual(res['status'], 'declined', res)
            self.assertFalse(pairs[idx][1].exists())


if __name__ == '__main__':
    unittest.main()
