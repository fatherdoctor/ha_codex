#!/usr/bin/with-contenv bashio
set -euo pipefail

mkdir -p /data/codex-home /data/codex_tasks
export CODEX_HOME=/data/codex-home
export HOME=/data
export PYTHONDONTWRITEBYTECODE=1

read_option() {
    python3 - "$1" <<'PY'
import json, pathlib, sys
p = pathlib.Path("/data/options.json")
try:
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
except (OSError, UnicodeDecodeError, ValueError):
    data = {}
value = data.get(sys.argv[1]) if isinstance(data, dict) else None
print(value or "" if isinstance(value, (str, int, float)) and not isinstance(value, bool) else "")
PY
}

token_file=/data/worker_api_token
legacy_token="$(read_option api_token)"

if [ ! -s "${token_file}" ]; then
    (
        umask 077
        rm -f "${token_file}"
        if [ -n "${legacy_token}" ]; then
            printf '%s' "${legacy_token}" > "${token_file}"
        else
            python3 -c 'import pathlib, secrets; pathlib.Path("/data/worker_api_token").write_text(secrets.token_urlsafe(32), encoding="utf-8")'
        fi
    )
    if [ -n "${legacy_token}" ]; then
        bashio::log.info "Migrated worker API token from app options into private app storage."
    else
        bashio::log.info "Generated a random worker API token in private app storage."
    fi
    chmod 600 "${token_file}"
fi

if [ -n "${legacy_token}" ]; then
    if bashio::addon.option 'api_token'; then
        bashio::log.info "Removed legacy worker API token from app options."
    else
        bashio::log.warning "Could not remove legacy worker API token from app options."
    fi
fi

# Versions before 0.4 shipped model_pin as gpt-6.1-sol. Clear exactly that value once, on the first start
# after the update; the marker keeps a value the owner sets later. Write the marker first so a failed
# call is not retried on every start.
pin_marker=/data/model_pin_default_cleared
if [ ! -e "${pin_marker}" ]; then
    : > "${pin_marker}"
    old_pin="$(read_option model_pin)"
    if [ "${old_pin}" = "gpt-6.1-sol" ]; then
        if bashio::addon.option 'model_pin'; then
            export MODEL_PIN_CLEARED=1
            bashio::log.info "Cleared the old default model pin gpt-6.1-sol; runs use the account's default model unless you set the model_pin option."
        else
            bashio::log.warning "Could not clear the old default model pin gpt-6.1-sol."
        fi
    fi
fi

# Install or update the bundled Codex integration in /homeassistant (integration_sync.py); never blocks the start.
python3 /integration_sync.py || bashio::log.warning "The integration install step failed; the worker starts anyway."
# Announce the app through Supervisor discovery once Home Assistant has loaded the integration. It runs in the
# background because, after a fresh install, that happens only when the owner restarts Home Assistant.
python3 /integration_sync.py --announce &

# Link the owner's skills in /addon_config/skills into Codex's home (app_paths.py); never blocks the start.
python3 /app_paths.py || bashio::log.warning "The skills folder step failed; the worker starts anyway."

echo "Codex CLI Worker starting"
python3 /server.py
