# AgentNotifier

Native Windows notifications for AI coding agents, kept entirely on your machine.

AgentNotifier tells you when a coding agent finishes, fails or stops, so you
can leave long-running agent work unattended. It wraps agent command lines or
receives the agents' own lifecycle hooks, records a small local SQLite
task/event store, and shows a Windows notification. Substantive tasks notify
by default; routine diagnostics and explicitly muted tasks do not.

It has no network code, telemetry or cloud service, and it does not store
prompt or response text in its task/event registry. Optional agent processes
manage their own provider traffic and local history. Restricted cooperative
execution passes a caller-supplied prompt through private pipes and a temporary
ACPX workspace; that workspace may contain provider-managed history.

## Status

v0.8.1 remains the supported pre-1.0 public release for Windows 11 x64.
This branch prepares v0.8.2-rc.1, a release candidate consolidating
opt-in ownership, cancellation, reconciliation and native observation history.
The candidate is not the latest supported release; the new commands below
require the candidate, not the v0.8.1 download.
The wrapper, native hooks and recovery task run daily on the maintainer's
Windows 11 workstation, and each release archive is installed and tested in a
disposable location. Hosted CI builds and tests on Windows Server 2022 and 2025. Read [Limitations](#limitations) before relying on it.

### Execution observation status

The default `status` observation schema (2) introduced in v0.8.1 distinguishes
a live monitor, a proven departed monitor, and unverifiable process identity.
For existing scripts that require the older boolean and state vocabulary,
request `status --status-schema 1`. Its legacy projection is lossy; do not use
it to decide whether another process may take ownership. See
[process identity and attachment recovery](docs/architecture.md#process-identity-and-attachment-recovery).

### Optional local resource measurements

Headless `run` invocations may include `--resource-metrics` before the argument
separator. The final JSON receipt on stderr then includes `resource_metrics`:
best-effort peak working-set bytes and peak process commit bytes for the exact
launched root process. The scope is **root-process-only**: it does not include
child processes, remote providers, GPU memory, or a full workload budget.
Unavailable or interrupted measurements are reported as unknown; they do not
change the child exit code or cause a retry. The option does not change process
ownership, lifetime, notifications, or containment. Metrics are local receipt
metadata, not persisted in the task database or sent to a service. Normal
invocations and detached queue execution are unchanged.

### Opt-in local execution ownership (development)

For independent headless native commands, `run-owned` explicitly owns the
new local process tree. Redirect both stdout and stderr. An unrelated process,
attached task or persistent ACPX session is not a cancellation target.

    python $n run-owned --agent fixture --cwd $project -- -c "import time; time.sleep(30)" > fixture.out 2> fixture.err
    python $n cancel-owned TASK_ID
    python $n cancel-owned TASK_ID --force

The force command requests termination by the original owner. It does not
prove completion; inspect the final receipt and status. This mode may kill
lingering local descendants when the root or monitor exits. It is not
graceful provider cancellation, an isolation sandbox or a remote-service
shutdown guarantee. See [ownership limits](docs/architecture.md#opt-in-owned-local-execution-trees).

### Restricted cooperative ACPX cancellation (development)

The new receipt-only mode uses a disposable workspace and the qualified
installed Copilot ACPX runtime. It accepts a prompt file and an explicit
response timeout; the project path is only a registry label.

    python $n run-cooperative --agent copilot --cwd $project --file $promptFile --timeout 120
    python $n cancel-turn TASK_ID --request-id REQUEST_ID
    python $n cancel-turn TASK_ID --request-id REQUEST_ID --graceful
    python $n cancel-turn TASK_ID --request-id REQUEST_ID --force
    python $n interruption-plan

The first cancel command previews. Graceful and force requests are explicit;
force is available only after a graceful claim, never automatic. Inspect
the final receipt and status to distinguish provider outcome from local
termination and cleanup. This interface is not intended for persistent
sessions, tool-using coding workloads, or forwarding the agent answer.
See [architecture](docs/architecture.md#restricted-cooperative-acpx-turns-development).

### Explicit interruption reconciliation (development)

Preview lost monitor records and native lifecycle inconsistencies before
reconciling an exact reviewed snapshot.

    python $n interruption-plan
    python $n native-interruption-plan
    python $n reconcile monitor TASK_ID
    python $n reconcile monitor TASK_ID --apply --expect REVIEW_HASH
    python $n reconcile native SESSION_ID
    python $n reconcile native SESSION_ID --apply --expect REVIEW_HASH

Reconciliation closes an abandoned monitoring record, not an external
provider session. Native repair requires already-persisted exact current-turn
terminal evidence. Live or uncertain identities, stale snapshots and
ambiguous native records are refused. No replay or new toast is sent.
See [architecture](docs/architecture.md#explicit-interruption-reconciliation-development).

### Native observation history (development)

    python $n native-observation-plan --limit 100

Inspect current and superseded native observations and prior provider
reconciliation receipts without changing the database. Active flags describe
observations, not confirmed process or session liveness. Correlated late
terminal observations for older stable turns do not send new notifications
or alter newer turns. This command does not waive maintenance guards.

## Requirements

- Windows 11 x64 (Windows Server 2022 and 2025 pass automated tests only)
- Python 3.12 or later (3.12 and 3.13 are tested)
- The .NET Framework and WinRT components that ship with Windows

Basic notifications need no administrator rights, pip packages or Node.js.
Node.js, [ACPX](docs/detached-acpx.md) and each agent's own CLI are needed
only for the integrations that use them.

## Install

1. Download `AgentNotifier-0.8.1-win-x64.zip` and
   `AgentNotifier-0.8.1-SHA256SUMS.txt` from the
   [v0.8.1 release](https://github.com/bassemzouari/AgentNotifier/releases/tag/v0.8.1).
2. Check the archive digest before extracting it:

   ```powershell
   $expected = (Get-Content .\AgentNotifier-0.8.1-SHA256SUMS.txt).Split(' ')[0]
   (Get-FileHash -Algorithm SHA256 .\AgentNotifier-0.8.1-win-x64.zip).Hash -eq $expected
   ```

   This must print `True`. A matching digest detects a damaged download.
   It does not prove who published the file; releases are not code-signed.
3. Extract the archive into a new, empty folder. From that folder, install
   into a new runtime directory:

   ```powershell
   $runtime = "$env:LOCALAPPDATA\AgentNotifier"
   python scripts/portable_install.py --root $runtime plan
   python scripts/portable_install.py --root $runtime install
   python "$runtime\bin\agent-notify.py" doctor
   ```

   `plan` verifies the payload and changes nothing. `install` refuses to
   overwrite an existing directory. Neither changes hooks, the registry, PATH,
   scheduled tasks or services.

Upgrades, rollback and decommissioning are covered in
[portable installation](docs/portable-installation.md). The release candidate
uses distribution format 3. Existing managed format-1 installations require
an explicit [bootstrap migration](docs/versioned-runtime.md#extended-payload-inventory-and-bootstrap-migration)
during a quiescent maintenance window; a normal stage operation refuses an
incompatible bootstrap. New users can install the candidate into a separate
disposable root without changing existing hooks or the supported runtime.

## Use

Wrap a one-shot agent command to get a notification when it ends:

```powershell
$n = "$env:LOCALAPPDATA\AgentNotifier\bin\agent-notify.py"
python $n run --agent claude --headless -- -p "Summarize the open TODOs"
python $n run --agent codex --headless -- exec "Run the test suite and fix failures"
python $n status --active
```

Add `--mute` to silence one run, or use `preference mute global` and
`preference unmute global` for all of them. The wrapper grants no permissions:
keep using each agent's own permission and sandbox settings. `--headless`
closes standard input, so use it only for non-interactive commands.

To be notified about agent sessions you start yourself, install the native
hooks from the extracted folder. `plan` shows the exact change; `apply`
records a transaction you can roll back:

```powershell
python scripts/configure_native.py plan --home "$HOME" --runtime $runtime --agent claude
python scripts/configure_native.py apply --home "$HOME" --runtime $runtime --agent claude
```

Configure only one observer per agent. See
[native configuration](docs/native-configuration.md) for Codex, Copilot CLI,
OpenCode and Antigravity, and [detached ACPX](docs/detached-acpx.md) for
queued, long-running ACPX requests with exact-request recovery.

## Integrations

| Agent | Wrapper | Native hooks | Verified on Windows 11 |
| --- | --- | --- | --- |
| Claude Code | Direct and ACPX | Yes | Completion; detached ACPX queue and recovery |
| Codex CLI | Direct and ACPX | Yes | Completion and failure; hooks need Codex's own trust approval |
| GitHub Copilot CLI | Direct | Yes | Completion |
| OpenCode | Direct | Yes (plugin template) | Completion |
| Antigravity | Direct | Yes | Terminal stop |

"Verified" means a real authenticated run produced the notification in
Windows notification history. Agent CLIs change often; other versions may
need fixes.

## Limitations

- Windows only. There are no macOS, Linux or ARM64 builds.
- Notifications use the Windows PowerShell sender identity by default. An
  optional [dedicated sender](docs/toast-identity.md) is available.
- Delivery is at most once, not exactly once. A crash can lose a notification
  or leave its outcome ambiguous; AgentNotifier never replays prompts to
  recover.
- Duplicate suppression between the wrapper and a long-lived persistent ACPX
  session is not supported.
- Banner appearance, clicking the notification's settings action, and
  recovery after logon or reboot have not been formally accepted.
- Releases are verified by SHA-256 only and are not code-signed.

See the [acceptance record](docs/acceptance.md) and the
[1.0 acceptance gates](docs/stable-acceptance-gates.md) for details.

## Documentation

- [Architecture](docs/architecture.md)
- [Portable installation, upgrade and rollback](docs/portable-installation.md)
- [Native hook configuration](docs/native-configuration.md)
- [Detached ACPX monitoring](docs/detached-acpx.md)
- [Dedicated notification sender](docs/toast-identity.md)
- [Versioned runtime management](docs/versioned-runtime.md) and
  [legacy migration](docs/legacy-migration.md)
- [Release signatures](docs/release-signatures.md) and
  [source provenance](docs/source-provenance.md)
- [Changelog](CHANGELOG.md)

## Development

From a clone, in PowerShell:

```powershell
python scripts/build_toast.py
python -m unittest discover -s tests -v
python bin/agent-notify.py doctor
```

Building the helper needs the .NET Framework C# compiler and WinRT metadata
that ship with Windows. Tests use temporary databases and synthetic processes;
they make no AI requests and do not modify agent configuration. Run state
defaults to the ignored `notification-state` folder; set
`AGENT_NOTIFIER_STATE_DIR` to use another one. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## Security

Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE). Copyright (c) 2026 Bassem Zouari. See [NOTICE](NOTICE).
Product names identify integrations and do not imply endorsement or
affiliation.
