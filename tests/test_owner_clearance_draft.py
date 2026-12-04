"""The quarantined proposal is never release policy and cannot grant clearance."""
import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class DisabledDraft(unittest.TestCase):
    def test_no_input_can_enable_public_clearance_entrypoint(self):
        spec = importlib.util.spec_from_file_location('disabled_proposal', ROOT / 'proposals/owner_clearance_candidate.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for labels in ([], ['approved-sensitive'], ['approved-sensitive', 'needs:adam']):
            self.assertFalse(module.owner_approved_instruction(
                {'labels': [{'name': label} for label in labels]}, [], {}, []))

    def test_no_live_workflow_or_adapter_imports_prototype(self):
        paths = list((ROOT / '.github/workflows').glob('*.yml')) + list((ROOT / 'scripts').glob('*.py'))
        for path in paths:
            self.assertNotIn('owner_clearance_candidate', path.read_text())


if __name__ == '__main__':
    unittest.main()
