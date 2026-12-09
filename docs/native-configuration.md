# Native configuration management

The explicit-target configuration tool manages native hook registration for
Codex, Claude Code, Copilot CLI, OpenCode and Antigravity. It does not build,
copy or upgrade the runtime, and never changes Codex config.toml or its
computer-use notification command.

## Plan first

Build the intended runtime first. Use a stable absolute runtime directory
containing bin/agent-notify.py, bin/agent_notify_native.py and bin/agent-toast.exe.
Select the agents explicitly and supply the intended home directory.
In the examples, `$runtime` is that directory, for example
`$runtime = "$env:LOCALAPPDATA\AgentNotifier"` for a portable installation.

```powershell
python scripts/configure_native.py plan --home $HOME --runtime $runtime --agent claude --agent codex
```

Plan is read-only and returns create/update/unchanged classifications, not
configuration contents. Existing equivalent registrations are unchanged.
Foreign dedicated hook files, disabled hooks, different registrations, duplicate
JSON properties, invalid JSON and reparse points are refused. Vendor configuration
formats outside the supported recipes require explicit migration.

## Apply and roll back

Use a fixture home for development. Before real application, verify the
target, the runtime provenance, permissions and the agent's native trust
requirements. Close affected sessions normally before changing configuration;
do not interrupt unrelated work. Do not create a second notification observer.

```powershell
python scripts/configure_native.py apply --home $HOME --runtime $runtime --agent claude --agent codex
python scripts/configure_native.py rollback --home $HOME --transaction TRANSACTION_ID
```

Apply re-plans under a process-wide lock. Before modifying configuration, it
records original bytes (where present) and expected SHA-256 checksums in
.agent-notifier-config-backups under the target home. Backups and temporary
files containing existing configuration receive the original file's DACL
without additional inherited permissions. Windows ReplaceFileW preserves
existing file security attributes, without ignoring ACL merge errors.
New files are created without overwriting a competing newly created target.
The installer checks original bytes before each replacement. Rollback
validates the manifest, backup hashes and all current targets before restoring
any; it refuses divergent files rather than discarding later unrelated edits.
A failed installation attempts rollback. A transaction may be recovered manually
after interruption. Backup records and newly created empty directories remain.

The lock coordinates instances of this tool, not vendor processes or external
editors. Compare-before-replace is not a filesystem compare-and-swap operation;
do not run against concurrently edited profiles. This is not protection against
a malicious same-user process capable of modifying the installer or its files.
Backup manifests and raw original configurations are private local data, not
Git content. Do not share or commit them. Keep the backup directory protected.

This implementation was validated against synthetic profiles, including partial
failure, duplicate registration, exact rollback and ACL-preservation tests.
Production configuration was checked only with the read-only planner.
Codex still requires supported native hook review; do not bypass that review.
A portable versioned runtime installation and actual deployment acceptance
remain subsequent work.

References: [ReplaceFileW](https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-replacefilew),
[Windows file security](https://learn.microsoft.com/en-us/windows/win32/fileio/file-security-and-access-rights).

### OpenCode scoped observation

The rendered adapter forwards explicitly scoped wrapped events to the native
handler, which verifies the registered live worker identity before suppressing
notification delivery. Unscoped legacy persistent wrappers and explicit mute
still suppress forwarding. A synthetic Node/client and Python recorder test
exercises these four modes without touching installed hooks. Existing dedicated
plugin files are not overwritten: use an authorized, reviewed rollback and
reapply/migration when deploying the updated adapter. OpenCode 1.19.6 passed an isolated actual CLI/plugin lifecycle test with a
loopback deterministic model provider. The forwarded start and completion
payloads had identical native session and turn IDs. The recorder substitutes
for the production handler; actual delivery and ACPX cross-source correlation
remain separate gates. To reproduce, set AGENT_NOTIFIER_OPENCODE_FIXTURE_EXE
to a trusted installed OpenCode executable and run the opt-in test
`python -m unittest discover -s tests -p test_opencode_live_fixture.py -v`.
Fresh-profile SDK installation can require package-network access; this is
not an offline or security-sandbox guarantee.
