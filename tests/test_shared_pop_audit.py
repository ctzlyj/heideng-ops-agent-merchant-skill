"""Run the vendored authoritative scope regression through the installed merchant CLI."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tests.pop_audit_contract import exercise_entry


class SharedPopAuditTest(unittest.TestCase):
    @unittest.skipUnless(all(importlib.util.find_spec(name) is not None for name in
                             ('httpx','requests','openpyxl','PIL','PyInstaller','playwright')),
                         'mature materials runtime required')
    def test_materials_route_returns_only_the_requested_products(self):
        exercise_entry([sys.executable, str(Path(__file__).resolve()), '--installed', '{state}'])

    @unittest.skipUnless(all(importlib.util.find_spec(name) is not None for name in
                             ('httpx','requests','openpyxl','PIL','PyInstaller','playwright')),
                         'mature materials runtime required')
    def test_maintenance_checks_current_materials_before_optional_health(self):
        entry = [sys.executable, str(Path(__file__).resolve()), '--installed', '{state}']
        for contract in ('pop_material_truth_contract.py', 'pop_score_report_contract.py'):
            subprocess.run([sys.executable, '-B', str(ROOT / 'tests' / contract),
                            '--entry-json', json.dumps(entry)], cwd=ROOT, check=True)

    @unittest.skipUnless(all(importlib.util.find_spec(name) is not None for name in
                             ('httpx','requests','openpyxl','PIL','PyInstaller','playwright')),
                         'mature materials runtime required')
    def test_recover_binding_receipts_and_resume_original_title_workbooks(self):
        entry = [sys.executable, str(Path(__file__).resolve()), '--installed', '{state}']
        for module in ('tests.test_binding_checkpoint', 'tests.test_pop_title_session_contract'):
            with self.subTest(module=module):
                subprocess.run([sys.executable, '-B', '-m', module, '--entry-json', json.dumps(entry)],
                               cwd=ROOT, check=True)


if __name__ == '__main__' and sys.argv[1:2] == ['--installed']:
    state = Path(sys.argv[2])
    skills = state/'skills'
    entry = skills/'heideng-ops-agent-merchant/scripts/merchant.py'
    if not entry.exists():
        install = subprocess.run([sys.executable, str(ROOT/'install.py'), '--state', str(state),
                                  '--skills-dir', str(skills), '--offline', '--no-auto-update'],
                                 capture_output=True)
        if install.returncode:
            sys.stderr.buffer.write(install.stdout + install.stderr)
            sys.exit(install.returncode)
    command = [sys.executable, str(entry), '--state', str(state), 'run', 'materials', '--', *sys.argv[3:]]
    if sys.argv[3:4] == ['reconcile-receipts']:
        # This entry delivers the full reconciliation in a file and prints counts for the host.
        result = subprocess.run(command, stdout=subprocess.PIPE)
        receipt = json.loads(result.stdout)
        if 'resultFile' in receipt:
            receipt = json.loads(Path(receipt['resultFile']).read_bytes())
        print(json.dumps(receipt))
        sys.exit(result.returncode)
    sys.exit(subprocess.call(command))
