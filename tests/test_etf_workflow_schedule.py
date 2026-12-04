from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "etf-allocation-digest.yml"


class EtfWorkflowScheduleTests(unittest.TestCase):
    def test_etf_workflow_is_dispatch_only(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")

        self.assertIn("  workflow_dispatch:", text)
        self.assertNotIn("  schedule:", text)
        self.assertNotIn("- cron:", text)


if __name__ == "__main__":
    unittest.main()
