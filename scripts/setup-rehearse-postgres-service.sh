#!/usr/bin/env bash
#systemctl --user is-enabled rehearse-postgres.service
#systemctl --user is-active rehearse-postgres.service

#podman --cgroup-manager=cgroupfs exec rehearse-postgres \
#  pg_isready -h 127.0.0.1 -U rehearse_app -d rehearse

#cd ~/rehearse
#nohup .venv/bin/python -m uvicorn app.main:app \
#  --env-file .env --host 127.0.0.1 --port 8000 \
#  >> uvicorn.log 2>&1 </dev/null &

set -euo pipefail

if (( EUID == 0 )); then
    echo "Run this as the VM user that owns the Podman container, without sudo." >&2
    exit 1
fi

if ! podman --cgroup-manager=cgroupfs container exists rehearse-postgres; then
    echo "The rehearse-postgres container is missing or unavailable for this user." >&2
    exit 1
fi

unit_dir="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
unit_file="$unit_dir/rehearse-postgres.service"
mkdir -p "$unit_dir"

if [[ -e "$unit_file" ]]; then
    echo "Using existing service file: $unit_file"
else
    cat > "$unit_file" <<'UNIT'
[Unit]
Description=Rehearse PostgreSQL

[Service]
ExecStart=/usr/bin/podman --cgroup-manager=cgroupfs start --attach rehearse-postgres
ExecStop=/usr/bin/podman --cgroup-manager=cgroupfs stop --time 10 rehearse-postgres
Restart=always
RestartSec=3

[Install]
WantedBy=default.target
UNIT
fi

sudo loginctl enable-linger "$(id -un)"
systemctl --user daemon-reload
systemctl --user enable --now rehearse-postgres.service

for attempt in {1..15}; do
    if podman --cgroup-manager=cgroupfs exec rehearse-postgres \
        pg_isready -q -h 127.0.0.1 -U rehearse_app -d rehearse; then
        systemctl --user is-active rehearse-postgres.service
        systemctl --user is-enabled rehearse-postgres.service
        echo "PostgreSQL is accepting connections."
        exit 0
    fi
    sleep 2
done

echo "PostgreSQL did not become ready. Check the service log:" >&2
echo "journalctl --user -u rehearse-postgres.service -n 50 --no-pager" >&2
exit 1
