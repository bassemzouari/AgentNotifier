# Contributing

Bug reports and focused pull requests are welcome. AgentNotifier is maintained
by one person on a best-effort basis, so please open an issue to discuss a
larger change before writing it.

## Reporting bugs

Open a GitHub issue with:

- the AgentNotifier version and how it was installed
- your Windows version, Python version and the agent CLI and version involved
- the command you ran, what you expected and what happened
- redacted output of `python bin/agent-notify.py doctor`

Do not post prompts, transcripts, tokens, task databases or personal paths.
Report security problems privately as described in [SECURITY.md](SECURITY.md).

## Development setup

You need Windows 11 (or Windows Server 2022/2025), Python 3.12 or later and Git.
From a clone, in PowerShell:

```powershell
python scripts/build_toast.py
python -m unittest discover -s tests -v
```

The runtime uses only the Python standard library; do not add third-party
dependencies without discussing it first. Tests must use temporary state and
synthetic processes. They must not call AI providers, change real agent
configuration, the registry or Task Scheduler, or show notifications on the
developer's desktop. Set `AGENT_NOTIFIER_STATE_DIR` to a scratch folder when
running the CLI by hand, and never point development at a live installation.

## Pull requests

- Branch from `main` and keep each pull request to one change.
- Add or update tests for behavior changes, and update the relevant document
  in `docs/` and `CHANGELOG.md`.
- Windows CI must pass on all three targets.
- Describe what you verified and what you could not verify.

By contributing, you agree that your contribution is licensed under the
[MIT license](LICENSE).
