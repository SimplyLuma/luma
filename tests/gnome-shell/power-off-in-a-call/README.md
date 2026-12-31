# Power Off, Restart and Sleep during a call

Shell patches 0498 and 0500 with the real `luma-call-guard` (luma-guards) between made-up services on a
private bus: a ModemManager that lists calls nobody made, a logind and a UPower. Nothing is dialled
and no modem is near. `run.sh OUT GUARD [ENDSESSIONDIALOG.JS
[SYSTEMACTIONS.JS]]` starts a headless Shell on that bus;
`ask.js` opens the end-session dialog as gnome-session does and asks the made-up logind to turn off
when the dialog says so.
`POC_PART=voicemail` runs what is said after a call to a short number that is no emergency.
