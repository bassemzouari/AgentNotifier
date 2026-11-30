"""Plan a recovery task or explicitly pause/resume its verified registration."""
import argparse
import base64
import hashlib
import csv
import datetime as dt
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import uuid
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


# The task name is fixed. No registration, deletion, arbitrary task
# selection, stop, or Run call. Use COM rather than localized schtasks text.
_TASK_CONTROL = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$service=New-Object -ComObject Schedule.Service
$service.Connect()
$task=$service.GetFolder([string][char]92).GetTask('AgentNotifier-Recovery')
function Snapshot($t) {
    [ordered]@{xml=[string]$t.Xml;enabled=[bool]$t.Enabled;state=[int]$t.State;instances=[int]$t.GetInstances(0).Count}
}
$before=Snapshot $task
$op=$env:AGENT_NOTIFIER_TASK_OPERATION
if($op -ne 'inspect'){
    if($op -notin @('pause','resume')){throw 'Invalid operation'}
    $sha=[Security.Cryptography.SHA256]::Create()
    try {
        $digest=[BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes($before.xml))).Replace('-','').ToLowerInvariant()
    } finally {$sha.Dispose()}
    if($digest -ne $env:AGENT_NOTIFIER_TASK_FINGERPRINT){throw 'Definition changed'}
    if($before.instances -ne 0 -or $before.state -notin @(1,3)){throw 'Task is busy or state unknown'}
    if(($op -eq 'pause' -and -not $before.enabled) -or ($op -eq 'resume' -and $before.enabled)){throw 'Task enabled state changed'}
    $task.Enabled=($op -eq 'resume')
    $task=$service.GetFolder([string][char]92).GetTask('AgentNotifier-Recovery')
}
Snapshot $task | ConvertTo-Json -Compress
"""


def task_control(operation="inspect",fingerprint=""):
    executable=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    command=base64.b64encode(_TASK_CONTROL.encode("utf-16-le")).decode("ascii")
    env=dict(os.environ,AGENT_NOTIFIER_TASK_OPERATION=operation,
             AGENT_NOTIFIER_TASK_FINGERPRINT=fingerprint)
    p=subprocess.run([str(executable),"-NoProfile","-NonInteractive","-EncodedCommand",command],
                     env=env,stdin=subprocess.DEVNULL,capture_output=True,timeout=15,
                     creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode or len(p.stdout)>1024*1024:
        raise store.StoreError("Unable to inspect or change the recovery task; verify actual state")
    result=json.loads(p.stdout.decode("utf-8-sig"),object_pairs_hook=store.unique_object)
    if (not isinstance(result,dict) or set(result)!={"xml","enabled","state","instances"}
            or not isinstance(result["xml"],str) or type(result["enabled"]) is not bool
            or type(result["state"]) is not int or type(result["instances"]) is not int
            or result["instances"]<0):
        raise store.StoreError("Invalid recovery task snapshot")
    return result


def owned_definition(snapshot,root,pythonw,sid):
    """Require exact generated recovery action and current-user principal."""
    task=ET.fromstring(snapshot["xml"])
    ns={"t":NS}
    def value(parent,name,default=None):
        return parent.findtext("t:"+name,default=default,namespaces=ns)
    actions=task.find("t:Actions",ns)
    principals=task.find("t:Principals",ns)
    if (task.tag!="{"+NS+"}Task" or actions is None or principals is None
            or len(actions)!=1 or len(principals)!=1):
        raise store.StoreError("Task ownership not established")
    action=actions[0];principal=principals[0]
    expected_arguments=subprocess.list2cmdline([
        "-B",str(root/"bin/agent-notify.py"),"recovery-cycle","--apply",
        "--limit","2","--parallel","2","--watch-timeout","90"])
    if (action.tag!="{"+NS+"}Exec" or principal.tag!="{"+NS+"}Principal"
            or {child.tag for child in action}!={"{"+NS+"}"+n for n in ("Command","Arguments","WorkingDirectory")}
            or len(action)!=3 or value(action,"Command")!=str(pythonw)
            or value(action,"Arguments")!=expected_arguments
            or value(action,"WorkingDirectory")!=str(root)
            or value(principal,"UserId")!=sid
            or value(principal,"LogonType")!="InteractiveToken"
            or value(principal,"RunLevel","LeastPrivilege")!="LeastPrivilege"
            or actions.attrib.get("Context")!=principal.attrib.get("id")
            or principal.attrib.get("id")!="ObserverUser"
            or task.findtext("t:RegistrationInfo/t:Description",namespaces=ns)!="Recover existing AgentNotifier observers only. Never resubmit prompts."):
        raise store.StoreError("Task ownership not established")
    return hashlib.sha256(snapshot["xml"].encode("utf-8")).hexdigest()


def _definition_without_enabled(xml):
    task=ET.fromstring(xml)
    settings=task.find("{"+NS+"}Settings")
    if settings is None:raise store.StoreError("Missing task settings")
    for child in list(settings):
        if child.tag=="{"+NS+"}Enabled":settings.remove(child)
    return ET.canonicalize(ET.tostring(task,encoding="unicode"),strip_text=True)


def pause_plan(root,pythonw,sid):
    store.verify_root(root)
    snapshot=task_control()
    fingerprint=owned_definition(snapshot,root,pythonw,sid)
    return {"mode":"pause_plan","task_name":TASK_NAME,
            "enabled":snapshot["enabled"],"state":snapshot["state"],
            "running_instances":snapshot["instances"],"fingerprint":fingerprint,
            "can_change":snapshot["instances"]==0 and snapshot["state"] in (1,3),
            "changed":False}


def change_enabled(root,pythonw,sid,operation,fingerprint):
    if operation not in ("pause","resume") or not isinstance(fingerprint,str) or not store.HASH.fullmatch(fingerprint):
        raise store.StoreError("Require reviewed task fingerprint")
    root=store.verify_root(root)
    with store.file_lock(root/"install.lock"):
        before=task_control()
        if owned_definition(before,root,pythonw,sid)!=fingerprint:
            raise store.StoreError("Task definition changed; inspect again")
        if before["instances"] or before["state"] not in (1,3):
            raise store.StoreError("Task is busy or state unknown")
        target=operation=="resume"
        if before["enabled"]==target:
            raise store.StoreError("Task enabled state changed; inspect again")
        after=task_control(operation,fingerprint)
        after_fingerprint=owned_definition(after,root,pythonw,sid)
        if (after["enabled"]!=target
                or _definition_without_enabled(before["xml"])!=_definition_without_enabled(after["xml"])):
            raise store.StoreError("Task change did not verify; inspect actual state")
        # A scheduler launch can race with the pause. Never terminate an
        # instance or claim that disablement is a full quiescence proof.
        return {"mode":operation,"task_name":TASK_NAME,"enabled":after["enabled"],
                "fingerprint":after_fingerprint,"running_instances":after["instances"],
                "state":after["state"],"quiescence_verified":False,
                "registration_retained":True}


# Fixed-name registration archival. The caller validates ownership before
# mutation. Recheck the full XML and security descriptor within the bridge.
_REGISTRATION_CONTROL=r"""
$ErrorActionPreference='Stop'
[Console]::InputEncoding=[Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
$r=[Console]::In.ReadToEnd() | ConvertFrom-Json
$s=New-Object -ComObject Schedule.Service
$s.Connect()
$f=$s.GetFolder([string][char]92)
$n='AgentNotifier-Recovery'
function Snapshot($t) {
    $sddl=[string]$t.GetSecurityDescriptor(15)
    $sd=[Security.AccessControl.RawSecurityDescriptor]::new($sddl)
    if($null -eq $sd.Owner -or $null -eq $sd.Group -or $null -eq $sd.DiscretionaryAcl -or $null -ne $sd.SystemAcl){throw 'Unsupported security descriptor'}
    [ordered]@{xml=[string]$t.Xml;sddl=$sddl;enabled=[bool]$t.Enabled;state=[int]$t.State;instances=[int]$t.GetInstances(0).Count}
}
function RequireAbsent($name) {
    $absent=$false
    try {$null=$f.GetTask($name)}
    catch {if($_.Exception.HResult -eq -2147024894){$absent=$true}else{throw}}
    if(-not $absent){throw 'Task name already exists'}
}
function ReadDefinition([string]$xml) {
    $doc=New-Object Xml.XmlDocument
    $doc.LoadXml($xml)
    $ns=New-Object Xml.XmlNamespaceManager($doc.NameTable)
    $ns.AddNamespace('t','http://schemas.microsoft.com/windows/2004/02/mit/task')
    if($doc.SelectSingleNode('/t:Task/t:Settings/t:Enabled',$ns).InnerText -ne 'false' -or $null -ne $doc.SelectSingleNode('/t:Task/t:RegistrationInfo/t:SecurityDescriptor',$ns)){throw 'Require disabled task with reproducible default descriptor'}
    return ,@($doc,$ns)
}
function WithoutUri([string]$xml) {
    $parts=ReadDefinition $xml
    $doc=$parts[0];$ns=$parts[1]
    $uri=$doc.SelectSingleNode('/t:Task/t:RegistrationInfo/t:URI',$ns)
    if($null -ne $uri){$null=$uri.ParentNode.RemoveChild($uri)}
    return $doc.DocumentElement.OuterXml
}
function Preflight {
    $name=[string]$r.probe_name
    if($name -notmatch '^AgentNotifier-Recovery-Preflight-[a-f0-9]{32}$'){throw 'Invalid probe name'}
    RequireAbsent $name
    $parts=ReadDefinition ([string]$r.xml)
    $doc=$parts[0];$ns=$parts[1]
    $uri=$doc.SelectSingleNode('/t:Task/t:RegistrationInfo/t:URI',$ns)
    if($null -ne $uri){$uri.InnerText=([string][char]92)+$name}
    $probe=$null
    try {
        # CREATE | DISABLE | IGNORE_REGISTRATION_TRIGGERS. Default
        # registration reproduces the original permissions only if verified.
        $probe=$f.RegisterTask($name,$doc.OuterXml,42,[string]$r.sid,$null,3,$null)
        $check=Snapshot $probe
        if($check.enabled -or $check.state -ne 1 -or $check.instances -ne 0 -or $check.sddl -cne $r.sddl -or (WithoutUri $check.xml) -cne (WithoutUri ([string]$r.xml))){throw 'Default registration cannot reproduce archived definition and security'}
    } finally {
        if($null -ne $probe){
            if($probe.Enabled -or $probe.GetInstances(0).Count -ne 0){throw 'Preflight is not disabled and idle; inspect manually'}
            $f.DeleteTask($name,0)
            RequireAbsent $name
        }
    }
}
if($r.operation -eq 'restore'){
    RequireAbsent $n
    Preflight
    $t=$f.RegisterTask($n,[string]$r.xml,42,[string]$r.sid,$null,3,$null)
    Snapshot $t | ConvertTo-Json -Compress
} else {
    $t=$f.GetTask($n)
    $before=Snapshot $t
    if($r.operation -eq 'remove'){
        if($before.xml -cne $r.xml -or $before.sddl -cne $r.sddl -or $before.enabled -or $before.state -ne 1 -or $before.instances -ne 0){throw 'Task changed or is not disabled and idle'}
        Preflight
        $t=$f.GetTask($n)
        $before=Snapshot $t
        if($before.xml -cne $r.xml -or $before.sddl -cne $r.sddl -or $before.enabled -or $before.state -ne 1 -or $before.instances -ne 0){throw 'Task changed during preflight'}
        $f.DeleteTask($n,0)
        RequireAbsent $n
        @{removed=$true} | ConvertTo-Json -Compress
    } elseif($r.operation -eq 'inspect'){
        $before | ConvertTo-Json -Compress
    } else {throw 'Invalid operation'}
}
"""


def registration_control(operation="inspect",**fields):
    probe_name="AgentNotifier-Recovery-Preflight-"+uuid.uuid4().hex if operation in ("remove","restore") else None
    request=json.dumps({"operation":operation,**fields,"probe_name":probe_name},ensure_ascii=True).encode("ascii")
    executable=Path(os.environ["SystemRoot"])/"System32/WindowsPowerShell/v1.0/powershell.exe"
    command=base64.b64encode(_REGISTRATION_CONTROL.encode("utf-16-le")).decode("ascii")
    p=subprocess.run([str(executable),"-NoProfile","-NonInteractive","-EncodedCommand",command],
                     input=request,capture_output=True,timeout=20,
                     creationflags=subprocess.CREATE_NO_WINDOW)
    if p.returncode or len(p.stdout)>65536:
        message="Registration operation did not verify; inspect actual state before retrying"
        if probe_name is not None:message+="; preflight name: "+probe_name
        raise store.StoreError(message)
    result=json.loads(p.stdout.decode("utf-8-sig"),object_pairs_hook=store.unique_object)
    if operation=="remove":
        if result!={"removed":True}:raise store.StoreError("Task removal not verified")
    elif (not isinstance(result,dict) or set(result)!={"xml","sddl","enabled","state","instances"}
            or not isinstance(result["xml"],str) or not isinstance(result["sddl"],str)
            or not result["sddl"] or type(result["enabled"]) is not bool
            or type(result["state"]) is not int or type(result["instances"]) is not int
            or result["instances"]<0):
        raise store.StoreError("Invalid registration snapshot")
    return result


def _registration_receipt(snapshot,root,pythonw,sid):
    owned_definition(snapshot,root,pythonw,sid)
    task=ET.fromstring(snapshot["xml"])
    if task.find("{"+NS+"}RegistrationInfo/{"+NS+"}SecurityDescriptor") is not None:
        raise store.StoreError("Explicit task security descriptor requires manual handling")
    settings=task.find("{"+NS+"}Settings")
    if settings is None or settings.findtext("{"+NS+"}Enabled")!="false":
        raise store.StoreError("Pause the task before registration archival")
    if snapshot["enabled"] or snapshot["state"]!=1 or snapshot["instances"]!=0:
        raise store.StoreError("Require disabled idle registration")
    payload={"version":1,"task_name":TASK_NAME,"root":str(root),"pythonw":str(pythonw),
             "sid":sid,"xml":snapshot["xml"],"sddl":snapshot["sddl"]}
    fingerprint=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=True,
                                          separators=(",",":")).encode("ascii")).hexdigest()
    return {**payload,"fingerprint":fingerprint}


def _receipt_path(root,path):
    if path is None:raise store.StoreError("Require an explicit external receipt path")
    path=store.safe(path)
    if ".." in path.parts or path==root or root in path.parents or not path.parent.is_dir():
        raise store.StoreError("Receipt must be outside the installation in an existing directory")
    return path


def _write_receipt(path,receipt):
    data=(json.dumps(receipt,ensure_ascii=True,indent=2)+chr(10)).encode("ascii")
    if len(data)>65536:raise store.StoreError("Registration receipt too large")
    if path.exists():raise store.StoreError("Receipt already exists; no overwrite")
    temp=None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent,prefix=".notifier-task-",delete=False) as f:
            temp=Path(f.name);f.write(data);f.flush();os.fsync(f.fileno())
        os.rename(temp,path)
    finally:
        if temp is not None and temp.exists():temp.unlink()
    if store.read_json(path)!=receipt:
        raise store.StoreError("Registration receipt verification failed")


def _check_receipt(root,pythonw,sid,receipt,fingerprint):
    if (set(receipt)!={"version","task_name","root","pythonw","sid","xml","sddl","fingerprint"}
            or type(receipt["version"]) is not int or receipt["version"]!=1
            or receipt["task_name"]!=TASK_NAME or receipt["root"]!=str(root)
            or receipt["pythonw"]!=str(pythonw) or receipt["sid"]!=sid
            or not isinstance(receipt["xml"],str) or not isinstance(receipt["sddl"],str)
            or not receipt["sddl"]):
        raise store.StoreError("Invalid or foreign registration receipt")
    snapshot={"xml":receipt["xml"],"sddl":receipt["sddl"],"enabled":False,"state":1,"instances":0}
    expected=_registration_receipt(snapshot,root,pythonw,sid)
    if expected!=receipt or receipt["fingerprint"]!=fingerprint:
        raise store.StoreError("Registration receipt checksum changed")
    return receipt


def removal_plan(root,pythonw,sid):
    root=store.verify_root(root)
    snapshot=registration_control()
    owned_definition(snapshot,root,pythonw,sid)
    ready=not snapshot["enabled"] and snapshot["state"]==1 and snapshot["instances"]==0
    receipt=_registration_receipt(snapshot,root,pythonw,sid) if ready else None
    return {"mode":"remove_plan","task_name":TASK_NAME,"enabled":snapshot["enabled"],
            "running_instances":snapshot["instances"],"state":snapshot["state"],
            "can_remove":ready,"fingerprint":None if receipt is None else receipt["fingerprint"],
            "changed":False,"scheduler_history_retained":False}


def archive_registration(root,pythonw,sid,operation,fingerprint,path):
    if os.name!="nt" or operation not in ("remove","restore") or not isinstance(fingerprint,str) or not store.HASH.fullmatch(fingerprint):
        raise store.StoreError("Require reviewed registration fingerprint and Windows")
    root=store.verify_root(root)
    path=_receipt_path(root,path)
    with store.file_lock(root/"install.lock"):
        if operation=="remove":
            receipt=_registration_receipt(registration_control(),root,pythonw,sid)
            if receipt["fingerprint"]!=fingerprint:
                raise store.StoreError("Registration changed; inspect again")
            _write_receipt(path,receipt)
            registration_control("remove",xml=receipt["xml"],sddl=receipt["sddl"],sid=sid)
            return {"mode":"removed","task_name":TASK_NAME,"receipt":str(path),
                    "fingerprint":fingerprint,"notification_history_changed":False,
                    "scheduler_history_retained":False}
        receipt=_check_receipt(root,pythonw,sid,store.read_json(path),fingerprint)
        after=registration_control("restore",xml=receipt["xml"],sddl=receipt["sddl"],sid=sid)
        if _registration_receipt(after,root,pythonw,sid)!=receipt:
            raise store.StoreError("Restored task differs; inspect actual disabled registration")
        return {"mode":"restored","task_name":TASK_NAME,"enabled":False,
                "fingerprint":fingerprint,"notification_history_changed":False,
                "scheduler_history_retained":False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--xml", action="store_true", help="Print the proposed XML; no registration")
    parser.add_argument("--operation",choices=("plan","pause-plan","pause","resume","remove-plan","remove","restore"),default="plan")
    parser.add_argument("--expect-fingerprint")
    parser.add_argument("--receipt",type=Path)
    a = parser.parse_args()
    try:
        root = a.root.absolute()
        python = Path(sys.executable).resolve()
        pythonw = python.with_name("pythonw.exe")
        if python.name.lower() != "python.exe" or not pythonw.is_file():
            raise ValueError("Use an explicit Windows Python installation with pythonw")
        if a.operation!="plan":
            if a.xml:raise ValueError("--xml is only valid for generation")
            sid=current_user_sid()
            if a.operation=="pause-plan":
                result=pause_plan(root,pythonw,sid)
            elif a.operation=="remove-plan":
                result=removal_plan(root,pythonw,sid)
            elif a.operation in ("remove","restore"):
                result=archive_registration(root,pythonw,sid,a.operation,a.expect_fingerprint,a.receipt)
            else:
                result=change_enabled(root,pythonw,sid,a.operation,a.expect_fingerprint)
            print(json.dumps(result))
            return 0
        store.active_release(root)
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
    except (OSError, ValueError, subprocess.SubprocessError, KeyError, TypeError, ET.ParseError) as exc:
        print(json.dumps({"error": str(exc) if isinstance(exc,store.StoreError) else type(exc).__name__}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
