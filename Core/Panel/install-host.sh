#!/usr/bin/env bash
set -euo pipefail
umask 077

dir=$(cd -- "$(dirname -- "$0")" && pwd)
cores="$dir/cores"
[ -d "$cores" ] || cores="$dir/../../Frontend/updater"
# Verify all bundled wrappers BEFORE the first change to an existing installation.
# These pins cover the release bundle, NOT artifacts downloaded by a wrapper.
verify_core_bundle() (
  cd -- "$cores" || exit 1
  for f in rovs-server.sh tots-server.sh mrtt-server.sh; do
    [ -f "$f" ] && [ ! -L "$f" ] || { echo "Повреждён комплект: $f" >&2; exit 1; }
  done
  sha256sum --strict --check - <<'CORE_SHA256'
f9d83dca131c028c467790c470f2ebe8e34d71739f95a151864ae3a95902b934  rovs-server.sh
c9a60f70f4b2159cf532a570775b72609b3c15571d993ca4c450d49290bf96dd  tots-server.sh
e9084fdfd79d417f8a9fca23a09d5b5dcd35b0af00107c9afab0105928104ba5  mrtt-server.sh
CORE_SHA256
)
if [ "${1:-}" = "--verify-core-bundle" ]; then
  verify_core_bundle
  exit
fi
[ "$(id -u)" -eq 0 ] || { echo 'Запусти установщик через sudo.' >&2; exit 1; }
command -v systemctl >/dev/null
web="$dir/build/web"
[ -s "$web/main.dart.js" ] || { echo 'В пакете отсутствует собранный веб-интерфейс.' >&2; exit 1; }
verify_core_bundle
for cmd in python3 sudo visudo openssl curl; do command -v "$cmd" >/dev/null || { echo "Установи $cmd." >&2; exit 1; }; done
app=/opt/lalune-panel
install -d -m 755 "$app" "$app/web" /usr/local/libexec/lalune-panel
install -d -m 755 /var/lib/lalune-panel
install -d -m 700 /var/lib/lalune-panel/system /etc/lalune-panel
id lalune-panel >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin lalune-panel
install -d -m 700 -o lalune-panel -g "$(id -gn lalune-panel)" /var/lib/lalune-panel/data
install -m 755 "$dir/server/lalune-panel-host" /usr/local/libexec/lalune-panel-host
for name in rovs tots mrtt; do
  install -m 644 "$cores/$name-server.sh" "/usr/local/libexec/lalune-panel/$name-server.sh"
done
# Keep the port of deployments migrated before PANEL_PORT was supported.
envfile=/etc/lalune-panel/server.env
if [ -f "$envfile" ] && [ -f "$app/panel.py" ] && ! grep -q '^PANEL_PORT=' "$envfile"; then
  previous_port=$(sed -nE 's/.*create_server\(\(os.environ.get\("PANEL_BIND", "[^"]+"\), ([0-9]+)\).*/\1/p' "$app/panel.py")
  if [[ "$previous_port" =~ ^[0-9]{1,5}$ ]] && (( previous_port > 0 && previous_port <= 65535 )); then
    printf 'PANEL_PORT=%s\n' "$previous_port" >> "$envfile"
  fi
fi
install -m 644 "$dir/server/panel.py" "$dir/server/host_info.py" "$app/"
cp -a "$web/." "$app/web/"
chmod -R a+rX "$app/web"
python3 -m venv "$app/venv"
"$app/venv/bin/pip" install -r "$dir/server/requirements.txt"
chmod -R a+rX "$app/venv"
envfile=/etc/lalune-panel/server.env
if [ ! -e "$envfile" ]; then
  printf 'PANEL_TOKEN=%s\nPANEL_PORT_AUTO=1\n' "$(openssl rand -hex 32)" > "$envfile"
fi
sudoers=$(mktemp)
trap 'rm -f -- "$sudoers"' EXIT
printf '%s\n' 'lalune-panel ALL=(root) NOPASSWD: /usr/local/libexec/lalune-panel-host *' > "$sudoers"
visudo -cf "$sudoers"
install -m 0440 "$sudoers" /etc/sudoers.d/lalune-panel
cat > /etc/systemd/system/lalune-panel.service <<'UNIT'
[Unit]
Description=LaLune Panel
After=network-online.target

[Service]
Type=notify
NotifyAccess=main
TimeoutStartSec=45
User=lalune-panel
WorkingDirectory=/opt/lalune-panel
Environment=PANEL_BIND=127.0.0.1 PANEL_HOST_CONTROL=1 PANEL_DATABASE=/var/lib/lalune-panel/data/panel.sqlite3 PANEL_WEB=/opt/lalune-panel/web
EnvironmentFile=/etc/lalune-panel/server.env
ExecStart=/opt/lalune-panel/venv/bin/python /opt/lalune-panel/panel.py
Restart=on-failure
UMask=0077

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable lalune-panel.service
systemctl restart lalune-panel.service
systemctl is-active --quiet lalune-panel.service
port=$(sed -n 's/^PANEL_PORT=//p' "$envfile")
if [ -z "$port" ] && grep -qx 'PANEL_PORT_AUTO=1' "$envfile"; then
  status=$(systemctl show lalune-panel.service -p StatusText --value)
  if [[ "$status" =~ ^LaLuneHTTP[[:space:]]([1-9][0-9]{0,4})$ ]]; then
    port=${BASH_REMATCH[1]}
  else
    echo 'Служба не подтвердила порт панели. Автоустановка остановлена.' >&2
    exit 1
  fi
  (( port <= 65535 )) || { echo 'Служба вернула недопустимый порт.' >&2; exit 1; }
  printf 'PANEL_PORT=%s\n' "$port" >> "$envfile"
fi
echo "LaLune Panel: http://127.0.0.1:${port:-8080}"
if [ -f /etc/nginx/conf.d/lalune-panel.conf ] && grep -q '^PANEL_PUBLIC_URL=https://' "$envfile"; then
  ssh_port=$(/usr/sbin/sshd -T 2>/dev/null | awk '$1 == "port" { print $2; exit }') || ssh_port=22
  if ! bash "$dir/install-terminal.sh" "${ssh_port:-22}" --existing-nginx; then
    echo 'Панель обновлена. Встроенный терминал не удалось подключить к HTTPS.' >&2
  fi
  bash "$dir/install-login.sh"
fi
echo 'Токен входа хранится в /etc/lalune-panel/server.env'
if [ "${1:-}" != "--defer-cores" ]; then
  bash "$dir/install-cores.sh" "${1:-}"
fi
