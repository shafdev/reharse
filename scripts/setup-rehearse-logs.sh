#!/usr/bin/env bash
# Install once as the owner of the existing Rehearse systemd user service.
set -euo pipefail
umask 077

if (( EUID == 0 )); then
    echo "Run this as the VM user that owns rehearse.service, without sudo." >&2
    exit 1
fi
if [[ ! -x /usr/sbin/logrotate ]]; then
    echo "Install logrotate first: sudo apt-get install logrotate" >&2
    exit 1
fi
if ! systemctl --user cat rehearse.service >/dev/null; then
    echo "Could not find this account's rehearse.service. Check systemctl --user status." >&2
    exit 1
fi

units="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
dropin="$units/rehearse.service.d"
logs="$HOME/.local/state/rehearse"
mkdir -p "$dropin" "$logs"
chmod 700 "$logs"
touch "$logs/rehearse.log"
chmod 600 "$logs/rehearse.log"

# Keep the existing ExecStart, service dependencies and deployment permissions.
cat > "$dropin/40-rehearse-logs.conf" <<'UNIT'
[Service]
Environment=PYTHONUNBUFFERED=1
StandardOutput=append:%h/.local/state/rehearse/rehearse.log
StandardError=inherit
UNIT

# Keep the file descriptor open across rotation so active interviews can continue.
cat > "$logs/logrotate.conf" <<ROTATE
"$logs/rehearse.log" {
    daily
    maxsize 10M
    rotate 5
    compress
    missingok
    notifempty
    copytruncate
}
ROTATE

cat > "$units/rehearse-logrotate.service" <<'UNIT'
[Unit]
Description=Rotate the Rehearse application log

[Service]
Type=oneshot
UMask=0077
ExecStart=/usr/sbin/logrotate --state %h/.local/state/rehearse/logrotate.state %h/.local/state/rehearse/logrotate.conf
UNIT

cat > "$units/rehearse-logrotate.timer" <<'UNIT'
[Unit]
Description=Check the Rehearse log size every 15 minutes

[Timer]
OnStartupSec=1min
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
UNIT

systemctl --user daemon-reload
systemctl --user enable --now rehearse-logrotate.timer
systemctl --user start rehearse-logrotate.service
echo "Log rotation is active. When no interview is running, switch the app over with:"
echo "systemctl --user restart rehearse.service"
echo "tail -n 50 -F $logs/rehearse.log"
