"""Validate the unregistered scheduler definition; no task registration."""
import datetime as dt
from pathlib import Path
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import plan_recovery_task as plan


class RecoveryTaskPlanTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(r"C:\Fixture Space & More\managed")
        self.pythonw = Path(r"C:\Fixture Python\pythonw.exe")
        self.sid = "S-1-5-21-100-200-300-1001"
        self.start = dt.datetime(2026, 11, 29, 15, 0, tzinfo=dt.timezone.utc)
        self.xml = ET.fromstring(plan.task_xml(self.root, self.pythonw, self.sid, self.start))
        self.ns = {"t": plan.NS}

    def value(self, name):
        return self.xml.findtext(name, namespaces=self.ns)

    def test_interactive_least_privilege_and_scope(self):
        self.assertEqual(self.value("t:Principals/t:Principal/t:UserId"), self.sid)
        self.assertEqual(self.value("t:Principals/t:Principal/t:LogonType"), "InteractiveToken")
        self.assertEqual(self.value("t:Principals/t:Principal/t:RunLevel"), "LeastPrivilege")
        self.assertEqual(self.value("t:Triggers/t:LogonTrigger/t:UserId"), self.sid)

    def test_bounded_periodic_schedule_no_wake_no_overlap(self):
        self.assertEqual(self.value("t:Triggers/t:CalendarTrigger/t:Repetition/t:Interval"), "PT15M")
        self.assertEqual(self.value("t:Triggers/t:CalendarTrigger/t:Repetition/t:Duration"), "P1D")
        self.assertEqual(self.value("t:Triggers/t:CalendarTrigger/t:ScheduleByDay/t:DaysInterval"), "1")
        self.assertEqual(self.value("t:Settings/t:MultipleInstancesPolicy"), "IgnoreNew")
        self.assertEqual(self.value("t:Settings/t:ExecutionTimeLimit"), "PT10M")
        self.assertEqual(self.value("t:Settings/t:WakeToRun"), "false")
        self.assertEqual(self.value("t:Settings/t:Hidden"), "false")

    def test_action_uses_only_stable_bounded_recovery(self):
        self.assertEqual(len(self.xml.findall("t:Actions/t:Exec", self.ns)), 1)
        self.assertEqual(self.value("t:Actions/t:Exec/t:Command"), str(self.pythonw))
        self.assertEqual(self.value("t:Actions/t:Exec/t:WorkingDirectory"), str(self.root))
        self.assertEqual(self.value("t:Actions/t:Exec/t:Arguments"), subprocess.list2cmdline([
            "-B", str(self.root / "bin/agent-notify.py"), "recovery-cycle", "--apply",
            "--limit", "2", "--parallel", "2", "--watch-timeout", "90"]))
