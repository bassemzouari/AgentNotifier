"""Validate the unregistered scheduler definition; no task registration."""
import datetime as dt
from pathlib import Path
import subprocess
import sys
import unittest
from contextlib import nullcontext
from unittest.mock import patch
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

class RecoveryTaskControlTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(r"C:/Fixture Space/managed")
        self.pythonw=Path(r"C:/Fixture Python/pythonw.exe")
        self.sid="S-1-5-21-100-200-300-1001"
        xml=plan.task_xml(self.root,self.pythonw,self.sid,dt.datetime(2099,1,1,tzinfo=dt.timezone.utc))
        self.enabled={"xml":xml,"enabled":True,"state":3,"instances":0}
        self.disabled={"xml":xml.replace("<Enabled>true</Enabled><Hidden>","<Enabled>false</Enabled><Hidden>"),
                       "enabled":False,"state":1,"instances":0}
        self.assertNotEqual(self.enabled["xml"],self.disabled["xml"])
        self.fingerprint=plan.owned_definition(self.enabled,self.root,self.pythonw,self.sid)
        for name,value in (("verify_root",self.root),("file_lock",nullcontext())):
            p=patch.object(plan.store,name,return_value=value)
            p.start();self.addCleanup(p.stop)

    def change(self,op,fingerprint=None):
        return plan.change_enabled(self.root,self.pythonw,self.sid,op,
                                   self.fingerprint if fingerprint is None else fingerprint)

    def test_read_only_plan(self):
        with patch.object(plan,"task_control",return_value=self.enabled) as control:
            result=plan.pause_plan(self.root,self.pythonw,self.sid)
            control.assert_called_once_with()
        self.assertTrue(result["can_change"])
        self.assertFalse(result["changed"])
        self.assertEqual(result["fingerprint"],self.fingerprint)

    def test_pause_then_resume_checks_exact_fingerprint(self):
        with patch.object(plan,"task_control",side_effect=[self.enabled,self.disabled]) as control:
            result=self.change("pause")
            control.assert_called_with("pause",self.fingerprint)
        self.assertFalse(result["enabled"])
        self.assertTrue(result["registration_retained"])
        self.assertFalse(result["quiescence_verified"])
        with patch.object(plan,"task_control",side_effect=[self.disabled,self.enabled]) as control:
            result=self.change("resume",result["fingerprint"])
            self.assertEqual(control.call_count,2)
        self.assertTrue(result["enabled"])

    def test_foreign_action_principal_or_extra_action_refused(self):
        for xml in (self.enabled["xml"].replace("recovery-cycle","run"),
                    self.enabled["xml"].replace(self.sid,"S-1-5-18"),
                    self.enabled["xml"].replace("LeastPrivilege","HighestAvailable"),
                    self.enabled["xml"].replace("</Exec>","</Exec><Exec><Command>foreign</Command></Exec>"),
                    self.enabled["xml"].replace("Never resubmit prompts.","Foreign task."),
                    self.enabled["xml"].replace(str(self.root/"bin/agent-notify.py"),"C:/foreign.py")):
            self.assertNotEqual(xml,self.enabled["xml"])
            with self.subTest(),patch.object(plan,"task_control",return_value={**self.enabled,"xml":xml}) as control:
                with self.assertRaises(plan.store.StoreError):self.change("pause")
                control.assert_called_once_with()

    def test_stale_hash_and_wrong_state_refused(self):
        with patch.object(plan,"task_control",return_value=self.enabled) as control:
            with self.assertRaises(plan.store.StoreError):self.change("pause","0"*64)
            control.assert_called_once_with()
        with patch.object(plan,"task_control",return_value=self.disabled) as control:
            with self.assertRaises(plan.store.StoreError):self.change("pause",plan.owned_definition(self.disabled,self.root,self.pythonw,self.sid))
            control.assert_called_once_with()

    def test_running_or_unknown_state_refused(self):
        for instances,state in ((1,3),(0,4),(0,0),(0,2)):
            with self.subTest(instances=instances,state=state),patch.object(plan,"task_control",return_value={**self.enabled,"instances":instances,"state":state}) as control:
                self.assertFalse(plan.pause_plan(self.root,self.pythonw,self.sid)["can_change"])
                with self.assertRaises(plan.store.StoreError):self.change("pause")
                self.assertEqual(control.call_count,2)

    def test_changed_definition_after_mutation_reported(self):
        changed={**self.disabled,"xml":self.disabled["xml"].replace("PT15M","PT30M")}
        with patch.object(plan,"task_control",side_effect=[self.enabled,changed]):
            with self.assertRaises(plan.store.StoreError):self.change("pause")

    def test_racing_instance_reported_not_killed(self):
        with patch.object(plan,"task_control",side_effect=[self.enabled,{**self.disabled,"instances":1,"state":4}]):
            result=self.change("pause")
        self.assertEqual(result["running_instances"],1)
        self.assertFalse(result["quiescence_verified"])

    def test_invalid_confirmation_refused_before_query(self):
        with patch.object(plan,"task_control") as control:
            with self.assertRaises(plan.store.StoreError):self.change("pause","not-a-digest")
            control.assert_not_called()

    def test_bridge_failure_is_not_retried(self):
        with patch.object(plan,"task_control",side_effect=[self.enabled,plan.store.StoreError("fixture failure")]) as control:
            with self.assertRaises(plan.store.StoreError):self.change("pause")
            self.assertEqual(control.call_count,2)
