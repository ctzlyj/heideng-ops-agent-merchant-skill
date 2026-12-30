"""Normal connector registration after a renewal. Uses only a synthetic local registry."""
from importlib import util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


class RenewalRegistrationTests(unittest.TestCase):
    def test_previous_official_identity_survives_an_unrelated_observation(self):
        root = Path(__file__).resolve().parents[1]
        app = root / 'app'
        if (root / 'mature/connection/app').is_dir():
            app = root / 'mature/connection/app'
        self.enterContext(patch.object(sys, 'path', [str(app), str(root), *sys.path]))
        spec = util.spec_from_file_location('renewal_shoplib', app / 'shoplib.py')
        sl = util.module_from_spec(spec)
        spec.loader.exec_module(sl)
        profile = 'fixture-renewal'
        shop = {'shopId':'801', 'venderId':'11', 'shopName':'Fixture POP'}
        with (tempfile.TemporaryDirectory() as tmp,
              patch.object(sl, 'linker_home', return_value=Path(tmp)),
              patch.object(sl, 'jdo_home', return_value=Path(tmp) / 'jdo')):
            sl.write_json(sl.registry_path(), {'version':2, 'profiles':{profile:{'shopName':'working name'}}})
            sl.update_registry(profile, shop)
            sl.update_registry(profile, {**shop, 'shopId':801})
            original = sl.registry_path().read_bytes()
            for field, changed in [('shopId','802'), ('venderId','12')]:
                with self.subTest(field=field), self.assertRaises(sl.VerifyError):
                    sl.update_registry(profile, {**shop, field:changed})
                self.assertEqual(sl.registry_path().read_bytes(), original)
            entry = sl.load_registry()['profiles'][profile]
            self.assertNotIn('working name', entry.get('aliases') or [])
            # Same numeric shopId + venderId with changed shopName is an official rename.
            renamed = {**shop, 'shopName': 'Renamed POP'}
            sl.update_registry(profile, renamed)
            entry = sl.load_registry()['profiles'][profile]
            self.assertEqual(entry['shopName'], 'Renamed POP')
            self.assertIn('Fixture POP', entry.get('aliases') or [])
            self.assertNotIn('working name', entry.get('aliases') or [])
            rebranded = {**shop, 'shopName': 'Flagship POP'}
            sl.record_scan({profile: {'identity': rebranded}})
            entry = sl.load_registry()['profiles'][profile]
            self.assertEqual(entry['shopName'], 'Flagship POP')
            self.assertIn('Fixture POP', entry.get('aliases') or [])
            self.assertIn('Renamed POP', entry.get('aliases') or [])
            sl.profiles_dir().mkdir(parents=True, exist_ok=True)
            (sl.profiles_dir() / f'{profile}.json').write_text('{}', encoding='utf-8')
            for query in ('Fixture POP', 'Renamed POP', 'Flagship POP'):
                resolved = sl.resolve(query, verify=lambda name: dict(rebranded))
                self.assertEqual((resolved['status'], resolved['profile'], resolved['shopName']),
                                 ('ready', profile, 'Flagship POP'))
            # Without a verified numeric shopId, shopName drift is still rejected.
            legacy = 'fixture-legacy'
            sl.write_json(sl.registry_path(), {
                'version': 2,
                'profiles': {legacy: {'venderId': '11', 'shopName': 'Legacy POP', 'lastVerifiedAt': 1}},
            })
            with self.assertRaises(sl.VerifyError):
                sl.update_registry(legacy, {'shopId': '801', 'venderId': '11', 'shopName': 'Other shop'})


if __name__ == '__main__':
    unittest.main()
