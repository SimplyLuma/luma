# luma-approvals

Approvals in sessions whose shell has no Luma approval cards (a desktop Mod's Plasma session, say): a device asking
to join the account, a Beam to this screen, things sent over Nearby, and a pairing this device shows the code for.
It reads and answers the same requests through the same methods and arguments as GNOME Shell's cards
(gnome-shell patches 0404, 0417, 0418), one at a time, oldest first, in an ordinary LumaUI window.

It never runs in the GNOME session. `luma-approvals.service` (graphical-session.target) has
`ExecCondition=/usr/libexec/luma-approvals --check-session`, which skips the unit unless a session provider other
than `gnome.conf` names the running desktop (`/usr/libexec/luma-os/session-shell`), no `org.gnome.Shell` owner is on
the session bus, and the session is not the greeter (`luma_approvals/guard.py`).

## Identity

`/usr/libexec/luma-approvals` is a small C program with Python embedded (`launcher/luma-approvals.c`, isolated
interpreter running `-m luma_approvals`), so the services see this file in `/proc/PID/exe`, as they see
`/usr/bin/gnome-shell`. Its GApplication owns `org.projectluma.Approvals` without replacement.
`/usr/lib/luma-os/session-shells.d/luma-approvals.conf` names it with `Approvers=` and that `BusName=`: Connect
Sync (ListJoinRequests, ApproveJoin, DenyJoin) and luma-nearbyd (Beam GetPendingRequests and Respond,
CancelPairing) admit it for those methods only, checked as they check the Shell (its own root-owned file, owning
its name). It has no `Executables=` and no `Desktops=`: it is never a session's shell and gets nothing else a shell
may call. ApproveJoin still asks for the person's password (polkit `org.projectluma.connect-sync.manage`), through
the session's own polkit agent.

## Tests

`python3 -m unittest discover -s tests` (no display needed): request handling against a fake bus, and the
GNOME guard, with the repository's real `session-shell` and `gnome.conf` when they are there.
