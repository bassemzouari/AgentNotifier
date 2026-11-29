"""Generate a reviewable Windows Task Scheduler definition; never register it."""
import argparse
import csv
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import xml.etree.ElementTree as ET

import runtime_store as store

NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
TASK_NAME = "AgentNotifier-Recovery"
ET.register_namespace("", NS)


def current_user_sid():
    system_root = Path(os.environ["SystemRoot"])
    proc = subprocess.run([str(system_root / "System32/whoami.exe"), "/user", "/fo", "csv", "/nh"],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10,
                          check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    rows = list(csv.reader(proc.stdout.splitlines()))
    if len(rows) != 1 or len(rows[0]) != 2:
        raise ValueError("Unable to identify interactive user")
    sid = rows[0][1]
    if not re.fullmatch(r"S-1-5-21-(?:\d+-){3}\d+|S-1-12-1-(?:\d+-){3}\d+", sid):
        raise ValueError("Require a personal Windows user, not a service identity")
    return sid


def task_xml(root, pythonw, sid, start):
    def add(parent, name, value=None, **attrs):
        elem = ET.SubElement(parent, "{" + NS + "}" + name, attrs)
        if value is not None:
            elem.text = str(value)
        return elem

    task = ET.Element("{" + NS + "}Task", {"version": "1.2"})
    info = add(task, "RegistrationInfo")
    add(info, "Description", "Recover existing AgentNotifier observers only. Never resubmit prompts.")
    triggers = add(task, "Triggers")
    periodic = add(triggers, "CalendarTrigger")
    repetition = add(periodic, "Repetition")
    add(repetition, "Interval", "PT15M")
    add(repetition, "Duration", "P1D")
    add(repetition, "StopAtDurationEnd", "false")
    add(periodic, "StartBoundary", start.isoformat(timespec="seconds"))
    add(periodic, "Enabled", "true")
    add(add(periodic, "ScheduleByDay"), "DaysInterval", "1")
    logon = add(triggers, "LogonTrigger")
    add(logon, "Enabled", "true")
    add(logon, "UserId", sid)
    principal = add(add(task, "Principals"), "Principal", id="ObserverUser")
    add(principal, "UserId", sid)
    add(principal, "LogonType", "InteractiveToken")
    add(principal, "RunLevel", "LeastPrivilege")
    settings = add(task, "Settings")
    for key, value in (
        ("MultipleInstancesPolicy", "IgnoreNew"),
        ("DisallowStartIfOnBatteries", "false"),
        ("StopIfGoingOnBatteries", "false"),
        ("StartWhenAvailable", "true"),
        ("RunOnlyIfNetworkAvailable", "false"),
        ("Enabled", "true"),
        ("Hidden", "false"),
        ("WakeToRun", "false"),
        ("ExecutionTimeLimit", "PT10M"),
    ):
        add(settings, key, value)
    action = add(add(task, "Actions", Context="ObserverUser"), "Exec")
    add(action, "Command", str(pythonw))
    add(action, "Arguments", subprocess.list2cmdline([
        "-B", str(root / "bin/agent-notify.py"), "recovery-cycle", "--apply",
        "--limit", "2", "--parallel", "2", "--watch-timeout", "90"]))
    add(action, "WorkingDirectory", str(root))
    return ET.tostring(task, encoding="unicode")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--xml", action="store_true", help="Print the proposed XML; no registration")
    a = parser.parse_args()
    try:
        root = a.root.absolute()
        store.active_release(root)
        python = Path(sys.executable).resolve()
        pythonw = python.with_name("pythonw.exe")
        if python.name.lower() != "python.exe" or not pythonw.is_file():
            raise ValueError("Use an explicit Windows Python installation with pythonw")
        launcher = root / "bin/agent-notify.py"
        probe = subprocess.run([str(python), "-B", str(launcher), "recovery-cycle", "--help"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15,
                               creationflags=subprocess.CREATE_NO_WINDOW)
        if probe.returncode or "recovery-cycle" not in probe.stdout:
            raise ValueError("Active runtime lacks recovery-cycle")
        start = dt.datetime.now().astimezone().replace(second=0, microsecond=0) + dt.timedelta(minutes=1)
        xml = task_xml(root, pythonw, current_user_sid(), start)
        if a.xml:
            print(xml)
        else:
            print(json.dumps({"mode": "plan-only", "registered": False, "task_name": TASK_NAME,
                              "definition_xml": xml}, ensure_ascii=True))
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, KeyError) as exc:
        print(json.dumps({"error": type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
