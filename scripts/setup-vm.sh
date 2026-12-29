#!/usr/bin/env bash
set -euo pipefail

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

if (( EUID == 0 )); then
    echo "Run this as your VM user. The script uses sudo for system packages and Docker." >&2
    exit 1
fi

if ! command -v curl >/dev/null; then
    sudo apt-get update
    sudo apt-get install -y curl ca-certificates
fi

export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
    curl -fsSL https://astral.sh/uv/install.sh |
        env UV_INSTALL_DIR="$HOME/.local/bin" UV_NO_MODIFY_PATH=1 sh
fi

if [[ ! -x .venv/bin/python ]]; then
    uv venv --python 3.11 .venv
fi
echo "Installing Rehearse dependencies..."
uv pip install --python .venv/bin/python --torch-backend cpu .

if [[ ! -e .env ]]; then
    (umask 077; set -o noclobber; cat .env.example > .env)
    echo "Created .env from .env.example."
fi

database_mode=$(.venv/bin/python - <<'PY'
import sys
from getpass import getpass

from dotenv import set_key
from fastapi import HTTPException
from pydantic import SecretStr

from app.api.supabase_auth import public_auth_config
from app.config import Settings, get_settings


settings = get_settings()
updates = {}


def prompt(variable, label, secret=False):
    try:
        with open("/dev/tty") as terminal:
            if secret:
                value = getpass(f"{label}: ").strip()
            else:
                print(f"{label}: ", end="", file=sys.stderr, flush=True)
                value = terminal.readline().strip()
    except OSError:
        raise SystemExit(f"Set {variable} in .env and rerun the script.") from None
    if not value:
        raise SystemExit(f"Set {variable} in .env and rerun the script.")
    updates[variable] = value
    return value


if not settings.supabase_url.strip():
    settings.supabase_url = prompt("SUPABASE_URL", "Supabase project URL")
if not settings.supabase_publishable_key.strip():
    settings.supabase_publishable_key = prompt(
        "SUPABASE_PUBLISHABLE_KEY", "Supabase publishable key", secret=True
    )

try:
    public_auth_config()
except HTTPException as error:
    raise SystemExit(error.detail) from None

if "elevenlabs" in (settings.stt_provider, settings.tts_provider):
    if not settings.elevenlabs_api_key.get_secret_value().strip():
        settings.elevenlabs_api_key = SecretStr(
            prompt("ELEVENLABS_API_KEY", "ElevenLabs API key", secret=True)
        )
    if settings.tts_provider == "elevenlabs" and not settings.elevenlabs_voice_id.strip():
        settings.elevenlabs_voice_id = prompt("ELEVENLABS_VOICE_ID", "ElevenLabs voice ID")

for variable, value in updates.items():
    set_key(".env", variable, value)
if updates:
    print("Saved settings in .env.", file=sys.stderr)

default_database = Settings.model_fields["database_url"].default
print("compose" if settings.database_url == default_database else "external")
PY
)

install_docker() {
    # Use Docker's signed apt packages when a fresh VM has no Docker installation.
    source /etc/os-release
    case "$ID" in
        ubuntu|debian) ;;
        *)
            echo "Install Docker Engine with the Compose plugin for $ID, then rerun." >&2
            return 1
            ;;
    esac
    sudo install -m 0755 -d /etc/apt/keyrings
    local docker_key
    docker_key=$(mktemp)
    curl -fsSL "https://download.docker.com/linux/$ID/gpg" -o "$docker_key"
    sudo install -m 0644 "$docker_key" /etc/apt/keyrings/rehearse-docker.asc
    rm -f "$docker_key"
    cat <<DOCKER_SOURCE | sudo tee /etc/apt/sources.list.d/rehearse-docker.sources >/dev/null
Types: deb
URIs: https://download.docker.com/linux/$ID
Suites: ${UBUNTU_CODENAME:-$VERSION_CODENAME}
Components: stable
Architectures: $(dpkg --print-architecture)
Signed-By: /etc/apt/keyrings/rehearse-docker.asc
DOCKER_SOURCE
    sudo apt-get update
    sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
    sudo systemctl enable --now docker
}

if [[ $database_mode == compose ]]; then
    if ! command -v docker >/dev/null; then
        install_docker
    fi
    docker_cmd=(docker)
    if ! docker info >/dev/null 2>&1; then
        docker_cmd=(sudo docker)
        if ! "${docker_cmd[@]}" info >/dev/null 2>&1; then
            sudo systemctl start docker
        fi
    fi
    if ! "${docker_cmd[@]}" compose version >/dev/null 2>&1; then
        echo "Install the Docker Compose v2 plugin, then rerun." >&2
        exit 1
    fi
    echo "Starting PostgreSQL..."
    "${docker_cmd[@]}" compose up -d --wait postgres
fi

echo "Starting Rehearse at http://127.0.0.1:8000"
exec .venv/bin/python -m uvicorn app.main:app --env-file .env --host 127.0.0.1 --port 8000
