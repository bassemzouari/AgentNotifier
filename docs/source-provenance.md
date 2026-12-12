# Source provenance and licensing decision record

Status: private; maintainer authorized MIT licensing on 2026-11-29 and confirmed redistribution rights. This records the owner's confirmation, not independent legal clearance.
Reviewed 2026-11-29 against integrated release-hardening source 10a7f5f.

## Source ledger

| Component | Repository evidence | Rights review |
| --- | --- | --- |
| Python wrapper and native observer | Imported in b23cff84, subsequently developed in this repository | Pre-Git origin needs maintainer confirmation |
| OpenCode plugin template | Imported in b23cff84; uses Node built-in child_process and OpenCode hooks | Pre-Git origin needs maintainer confirmation |
| C# WinRT helper and build script | Imported in b23cff84; helper revised in 40f9c13 | Pre-Git origin needs maintainer confirmation |
| Runtime manager, migration, native configurator, queue monitoring, recovery, identity installer and distribution tooling | Added or extended in subsequent tracked commits | Review AI-assisted development and any externally sourced portions |
| Tests, documentation, CI configuration | Tracked project additions and revisions | Check incorporated examples and notices before release |
| agent-toast.exe | Generated locally from the tracked helper using OS compiler/references | Verify final artifact provenance; do not redistribute OS DLLs/metadata |

The initial README describes extraction of an existing working local
implementation. The original implementation predates the Git history. One
GitHub noreply author identity appears in the inspected history; this does
not establish legal ownership or third-party-code absence. The recorded Git
history identifies when files entered the repository, not where every line
originated.

## External references reviewed

- Microsoft notification registration sample, WindowsNotifications/desktop-toasts,
  DesktopNotificationManagerCompat.cpp: the referenced upstream source bears
  an MIT license header. It uses C++/WinRT desktop registration APIs. The
  local C# helper and Python registry tooling use Windows APIs directly;
  the sample is a documented technical reference, not a vendored source file.
  Review any actually adapted portions before release and preserve required
  upstream notices if present.
  https://github.com/WindowsNotifications/desktop-toasts/blob/master/CPP-WINRT/DesktopToastsCppWinRtApp/DesktopNotificationManagerCompat.cpp
- Microsoft Learn Win32 notification, registry/file security, XML action and
  Settings URI references in the documentation: API and behavior references.
  Review source-specific terms for copied examples; a documentation link alone
  does not establish that a sample was copied or grant rights to other code.
- GitHub Actions checkout/setup-python: pinned CI actions; not included as
  dependencies in the portable archive. Node, ACPX and agent CLIs are invoked
  as user-installed programs and not redistributed.
- The ZIP includes project sources and the compiled project helper; it does
  not include provider binaries, OS components or user configuration.

No vendored third-party source directory or explicit third-party copyright
header was identified by the targeted inspection. A whole-code similarity
or independent rights clearance has not been completed. Do not declare
"no third-party code" on the basis of this audit.

## License decision

Selected: MIT for project material the maintainer has authority to
license. It is a short permissive license that permits use, modification,
redistribution and commercial use while requiring retention of the license
and copyright notice. It fits a small, reusable developer utility.

Apache-2.0 is also permissive and offers an express contributor patent grant
and patent-termination provision, with additional notice and redistribution
requirements. Prefer it if an explicit patent framework is important.

Authoritative texts:
- https://opensource.org/license/mit
- https://www.apache.org/licenses/LICENSE-2.0.html

The maintainer explicitly authorized MIT licensing and confirmed redistribution
rights. The licensed v0.7.0-rc.1 candidate includes the standard MIT text,
Copyright (c) 2026 Bassem Zouari, SPDX license metadata and NOTICE. The
attribution matches the recorded baseline author. Previous published assets
are preserved. Public visibility was separately reviewed for v0.8.0.

## Approval checklist

1. Confirm ownership or permission to redistribute the imported baseline and
   later contributions; identify any third-party code and required notices.
2. Explicitly choose the license and copyright-holder attribution.
3. Add the unmodified chosen license text, project metadata and any required
   notices, and include them in the next version's portable archive.
4. Validate the new archive inventory and verifier against the new version;
   preserve the existing published release and its exact bytes.
5. Review public metadata, issues, PRs, history and distribution assets before
   separately authorizing any change in repository visibility.

Owner confirmation and license choice are recorded. The owner authorized
public publication on 2026-12-09; v0.8.0 is the first public release. See
[public readiness](public-readiness.md) for the final review.


## v0.8.2 candidate additions

The ownership implementation uses documented Windows Job Object, process
creation and standard-handle APIs through Python ctypes. The restricted
cooperative bridge imports the user-installed ACPX public runtime API using
its qualified version. The source-only Codex evidence experiment uses the
installed CLI's public app-server metadata RPCs. These are API consumers;
provider implementations, npm dependencies, histories and authentication
materials are not included in the distribution. No new bundled third-party
runtime or license is introduced by this candidate. The experiments contain
synthetic fixtures; actual acceptance receipts and databases stay private.
