# Sourced by `just flash`: the ESP toolchain, then the build's settings.
# Anything already exported wins. WIFI_SSID / WIFI_PASSWORD can come from ODYSSEUS_SECRETS, a sops
# file with wifi_ssid and wifi_password (thermo-feathers' secrets file works).
# ODYSSEUS_SERVER (ip:port of the session server) is a plain setting: export it yourself.
[ -f ~/export-esp.sh ] && . ~/export-esp.sh
if [ -n "${ODYSSEUS_SECRETS:-}" ]; then
    : "${WIFI_SSID:=$(sops -d --extract '["wifi_ssid"]' "$ODYSSEUS_SECRETS")}"
    : "${WIFI_PASSWORD:=$(sops -d --extract '["wifi_password"]' "$ODYSSEUS_SECRETS")}"
fi
: "${WIFI_SSID:?export WIFI_SSID or ODYSSEUS_SECRETS}" "${WIFI_PASSWORD:?export WIFI_PASSWORD or ODYSSEUS_SECRETS}"
: "${ODYSSEUS_SERVER:?export ODYSSEUS_SERVER, e.g. 192.168.1.10:8080}"
export WIFI_SSID WIFI_PASSWORD ODYSSEUS_SERVER
