# AgentNotifier

Local-first native Windows notifications for AI coding agents.

AgentNotifier observes agent turns and process lifecycle events, delivers Windows
notifications, and maintains a small SQLite task/event store. Substantive coding
tasks notify by default; routine diagnostics and explicitly muted tasks do not.
It does not change ChatGPT browser notification behavior.

## Private release candidate v0.7.0-rc.3

The published private prerelease is pinned to tag `v0.7.0-rc.3`.
The development branch may contain later, unreleased changes.

This repository extracts the working local implementation into an isolated,
version-controlled checkout. The production installation is separate. The native configuration planner, versioned runtime and guarded migration have passed fixture and production acceptance on Windows. The portable Windows x64 ZIP is the recommended clean-install distribution for this private release candidate, not a stable release. See the remaining acceptance limits. Existing managed installations can stay on the accepted runtime when payloads are unchanged.

Portable installation: Windows 11 x64 and Python 3.12+ with the Windows
.NET Framework/WinRT runtime components. Building from source additionally
requires the Windows .NET Framework compiler and WinRT metadata. The core
uses Python's standard library. Node.js, ACPX and agent CLIs are optional
for their respective integrations.

From the repository root in PowerShell:

    python scripts/build_toast.py
    python -m unittest discover -s tests -v
    python bin/agent-notify.py doctor
    python bin/agent-notify.py status --active

Tests use temporary databases and synthetic subprocesses; they do not make AI
requests, modify native agent configuration, or use the operational database.
The Windows CI matrix checks compilation, tests and archive verification on
Windows Server 2022/Python 3.12 and Windows Server 2025/Python 3.12 and 3.13.
All three targets passed on the release-hardening development commit.
This is not a claim of visible toast delivery on every target.
See [security and proposed support scope](SECURITY.md).

## Use the checkout

    python bin/agent-notify.py run --agent codex --headless -- exec "Your task"
    python bin/agent-notify.py run --agent claude --mode acpx --headless -- claude exec "Your task"
    python bin/agent-notify.py run --agent claude --mute --headless -- -p "Your task"
    python bin/agent-notify.py native-status
    python bin/agent-notify.py preference mute global
    python bin/agent-notify.py preference unmute global

Use appropriate task-specific permissions and sandbox settings. The wrapper
does not grant permission. Do not use headless mode for interactive input.
Process success is not proof of task correctness. For structured turn events
select the corresponding event filter explicitly.

For structured ACPX one-shot runs:

    python bin/agent-notify.py run --agent codex --mode acpx --headless --structured --forward-output -- --auth-policy skip --deny-all --no-fs --no-terminal codex exec --file prompt.txt

The wrapper selects JSON output; a redundant global `--format json` is
accepted, but other formats are rejected before creating a task. Forwarded
NDJSON is UTF-8 even when the inherited Windows console code page is not.
Without `--forward-output`, raw agent stdout is not forwarded or stored.
A disconnected output consumer does not stop protocol observation; a zero
child exit with failed requested forwarding returns a nonzero wrapper exit.
Inspect the final stderr receipt and `status --id TASK_ID` for the actual
child outcome and sanitized diagnostic (stage, exception type, numeric OS
codes only). If a monitor fails while a child is still running, its
verified identity remains recoverable rather than being marked as a
completed launch failure. Never automatically replay an ambiguous request.

State defaults to the ignored notification-state directory relative to this
checkout. Override it with AGENT_NOTIFIER_STATE_DIR for a separate local data
directory. Never point development or CI at production state.

For detached ACPX submissions and recovery, see [queue monitoring](docs/detached-acpx.md).

See [architecture](docs/architecture.md), [acceptance](docs/acceptance.md),
[development roadmap](docs/roadmap.md), and [security](SECURITY.md).

Native hooks can be planned and configured with the explicit-target tool
described in [native configuration](docs/native-configuration.md). Cloning,
building, or testing never applies them. Do not configure a second observer
for the same production agent.

For isolated, versioned staging, activation and rollback, see [versioned runtime management](docs/versioned-runtime.md). This does not migrate an existing production installation.

For guarded adoption of an existing legacy installation, see [legacy migration](docs/legacy-migration.md). Use the documented quiescent or verified observer-compatible mode as appropriate.

For the optional dedicated Windows sender, see [toast identity](docs/toast-identity.md).

For the prebuilt portable ZIP, clean installation and staged upgrades, see [portable installation](docs/portable-installation.md).

Maintainers: see docs/public-readiness.md in the source checkout.

## License

AgentNotifier is licensed under [MIT](LICENSE). Copyright (c) 2026 Bassem Zouari.
See [NOTICE](NOTICE) for provenance and external integration information.
The repository remains private; the license decision is not a public launch.
