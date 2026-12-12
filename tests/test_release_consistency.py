"""Check a release against its frozen reference without publishing any archive."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from heideng_merchant.distribution import MANIFEST, build_bundle, validate_archive
from heideng_merchant.update_catalog import digest

ROOT = Path(__file__).resolve().parents[1]


def check_reference(root, version, actual):
    manifest, payload = validate_archive(actual)
    if manifest['version'] != version:
        raise ValueError('release version mismatch')
    updates = root / 'updates'
    artifacts = list((updates / 'artifacts').glob(f'heideng-ops-agent-merchant-{version}-*.zip'))
    stable = json.loads((updates / 'stable-index.json').read_bytes())['payload']['releases']
    # An indexed binary release must still match the original archive byte for byte.
    records = [item for item in stable if item['version'] == version]
    if records or artifacts:
        if (len(records) != 1 or len(artifacts) != 1
                or digest(actual) != digest(artifacts[0])
                or digest(actual) != records[0].get('sha256')
                or hashlib.sha256(payload[MANIFEST]).hexdigest() != records[0].get('manifestSha256')):
            raise ValueError('missing, ambiguous or changed fixed archive')
        if payload != validate_archive(artifacts[0])[1]:
            raise ValueError('fixed archive payload changed')
        return 'archive'
    # Source-only beta: pin the canonical manifest covering every installed file.
    reference = json.loads((root / 'tests' / 'source_release.json').read_bytes())
    if reference != {'version': version, 'sourceManifestSha256': hashlib.sha256(payload[MANIFEST]).hexdigest()}:
        raise ValueError('missing or changed source release')
    return 'source'


class ReleaseConsistencyTests(unittest.TestCase):
    def test_release_source_rebuild_matches_fixed_artifact(self):
        version = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
        with tempfile.TemporaryDirectory() as d:
            actual = build_bundle(ROOT, Path(d) / 'rebuild.zip', version)
            check_reference(ROOT, version, actual)

    def test_missing_stable_archive_never_falls_back_to_source(self):
        version = (ROOT / 'VERSION').read_text(encoding='utf-8').strip()
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / 'updates').mkdir()
            (root / 'tests').mkdir()
            actual = build_bundle(ROOT, root / 'rebuild.zip', version)
            src = root / 'tests' / 'source_release.json'
            src.write_text(json.dumps({'version': version, 'sourceManifestSha256': '0' * 64}))
            index = root / 'updates' / 'stable-index.json'
            index.write_text(json.dumps({'payload': {'releases': []}}))
            with self.assertRaisesRegex(ValueError, 'changed source release'):
                check_reference(root, version, actual)
            src.write_text(json.dumps({'version': version, 'sourceManifestSha256':
                                       hashlib.sha256(validate_archive(actual)[1][MANIFEST]).hexdigest()}))
            self.assertEqual(check_reference(root, version, actual), 'source')
            index.write_text(json.dumps({'payload': {'releases': [{'version':version}]}}))
            with self.assertRaisesRegex(ValueError, 'fixed archive'):
                check_reference(root, version, actual)
            folder = root / 'updates' / 'artifacts'
            folder.mkdir()
            frozen = folder / f'heideng-ops-agent-merchant-{version}-{digest(actual)[:12]}.zip'
            frozen.write_bytes(actual.read_bytes())
            entry = {'version':version, 'sha256':digest(actual),
                     'manifestSha256':hashlib.sha256(validate_archive(actual)[1][MANIFEST]).hexdigest()}
            for releases in ([], [entry, entry], [dict(entry,sha256='0'*64)],
                             [dict(entry,manifestSha256='0'*64)]):
                index.write_text(json.dumps({'payload':{'releases':releases}}))
                with self.subTest(releases=releases), self.assertRaisesRegex(ValueError, 'fixed archive'):
                    check_reference(root, version, actual)
            index.write_text(json.dumps({'payload':{'releases':[entry]}}))
            self.assertEqual(check_reference(root, version, actual), 'archive')


if __name__ == '__main__':
    unittest.main()
