# Dedicated Windows notification sender

The optional AgentNotifier.Desktop sender uses a dedicated per-user AppUserModelID
instead of the existing Windows PowerShell sender. The Windows registry identity
approach was verified on the development Windows 11 host. This is not a universal
Windows compatibility guarantee. No COM server, shortcut, custom protocol handler,
new credentials, admin rights, service or network endpoint is added.

The helper uses WinRT CreateToastNotifier for an explicit AppUserModelID. The
dedicated payload's body and Notification settings button use only the fixed
Windows-owned protocol URI ms-settings:notifications. Caller text is XML text,
never activation arguments. The action is user-initiated; no settings are changed
automatically. Task-specific actions, cancellation and permission approval are
not implemented. Neither the visual banner nor clicking the action has been
accepted; notification history and payload construction have been verified.

## Explicit opt-in

After installing an accepted version with dedicated identity support, from the
repository in PowerShell, where `$runtime` is your installation root (for
example `"$env:LOCALAPPDATA\AgentNotifier"`):

    python scripts/configure_toast_identity.py --root $runtime plan
    python scripts/configure_toast_identity.py --root $runtime enable
    python "$runtime\bin\agent-notify.py" doctor

Plan is read-only. Enable checks the verified active helper and creates only
the dedicated HKCU registry key if absent. It refuses foreign/conflicting keys,
unexpected values/subkeys and unrecognized config. The registration contains
the display name, settings visibility and owning runtime root. Registry
creation uses the disposition returned by RegCreateKeyEx; an existing key
is not overwritten. The config is written through a flushed temporary file
with a no-overwrite rename. A partial registry registration is reported as a
conflict, not silently adopted. A same-user administrator can still change
these resources independently; this is not a security boundary.

Absent state-local toast-identity.json selects the original legacy sender,
including on older runtimes. Malformed configuration fails closed, with
delivery-failed recorded rather than silently sending from another identity.
A timed-out or uncertain dedicated submission is never replayed on the
legacy sender. Doctor reports the selected identity and configuration validity,
not guaranteed notification delivery.

To return future notifications to the legacy sender:

    python scripts/configure_toast_identity.py --root $runtime disable

Disable removes only a recognized selection config, not the dedicated registry
key, existing notifications, user notification preferences or SQLite history.
Disable before rollback to an older version if deterministic sender selection
is desired. Already-running processes pinned to an older runtime may send
legacy notifications during a version transition. Full identity uninstallation
is separate from disabling and is not implemented.

## Acceptance scope

A unique temporary fixture AppUserModelID delivered a history-confirmed toast
and was removed with its fixture history and Windows settings key. A disposable
managed runtime exercised create-only registration, idempotent enable,
conflict refusal, actual wrapper and synthetic native notifications using the
dedicated fixture identity, and history-preserving disable. Both notifications
were history-confirmed; fixture keys and tags were removed. No production
identity or hook configuration was changed. The fixed action XML was parsed
and adversarial text was verified as text only.

References:
- Microsoft Win32 toast sample: https://learn.microsoft.com/en-us/windows/win32/shell/quickstart-sending-desktop-toast
- Windows notification registry sample: https://github.com/WindowsNotifications/desktop-toasts/blob/master/CPP-WINRT/DesktopToastsCppWinRtApp/DesktopNotificationManagerCompat.cpp
- Windows action schema: https://learn.microsoft.com/en-us/uwp/schemas/tiles/toastschema/element-action
- Windows Settings URI documentation: https://learn.microsoft.com/windows/apps/develop/launch/launch-settings
