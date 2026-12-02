# Sourced by `just flash`: the ESP toolchain, then the build's settings.
# Anything already exported wins. WIFI_SSID / WIFI_PASSWORD can come from NABU_SECRETS, a sops
# file with wifi_ssid and wifi_password (thermo-feathers' secrets file works).
# NABU_SERVER (ip:port of the session server) is a plain setting: export it yourself.
[ -f ~/export-esp.sh ] && . ~/export-esp.sh
if [ -n "${NABU_SECRETS:-}" ]; then
    : "${WIFI_SSID:=$(sops -d --extract '["wifi_ssid"]' "$NABU_SECRETS")}"
    : "${WIFI_PASSWORD:=$(sops -d --extract '["wifi_password"]' "$NABU_SECRETS")}"
fi
: "${WIFI_SSID:?export WIFI_SSID or NABU_SECRETS}" "${WIFI_PASSWORD:?export WIFI_PASSWORD or NABU_SECRETS}"
: "${NABU_SERVER:?export NABU_SERVER, e.g. 192.168.1.10:8080}"
export WIFI_SSID WIFI_PASSWORD NABU_SERVER
