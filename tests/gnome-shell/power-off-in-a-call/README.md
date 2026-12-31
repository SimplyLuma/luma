# Power Off and Restart during a call

Shell patch 0498 with the real `luma-call-guard` (luma-guards) between made-up services on a
private bus: a ModemManager that lists calls nobody made, a logind and a UPower. Nothing is dialled
and no modem is near. `run.sh OUT GUARD [ENDSESSIONDIALOG.JS]` starts a headless Shell on that bus;
`ask.js` opens the end-session dialog as gnome-session does and asks the made-up logind to turn off
when the dialog says so.
