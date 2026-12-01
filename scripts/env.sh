# Sourced by `just flash`: the ESP toolchain, then the build's settings.
# Anything already exported wins. WIFI_SSID / WIFI_PASSWORD can come from MAGI_SECRETS, a sops
# file with wifi_ssid and wifi_password (thermo-feathers' secrets file works).
# MAGI_SERVER (ip:port of the turn server) is a plain setting: export it yourself.
[ -f ~/export-esp.sh ] && . ~/export-esp.sh
if [ -n "${MAGI_SECRETS:-}" ]; then
    : "${WIFI_SSID:=$(sops -d --extract '["wifi_ssid"]' "$MAGI_SECRETS")}"
    : "${WIFI_PASSWORD:=$(sops -d --extract '["wifi_password"]' "$MAGI_SECRETS")}"
fi
: "${WIFI_SSID:?export WIFI_SSID or MAGI_SECRETS}" "${WIFI_PASSWORD:?export WIFI_PASSWORD or MAGI_SECRETS}"
: "${MAGI_SERVER:?export MAGI_SERVER, e.g. 192.168.1.10:8080}"
export WIFI_SSID WIFI_PASSWORD MAGI_SERVER
