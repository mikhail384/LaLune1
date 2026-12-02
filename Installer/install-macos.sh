#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0

set -euo pipefail

REPO_LALUNE="Endlad2/LaLune"
CSQTT_219_VERSION="2026.09.17.17.36"
APP_DIR="${HOME}/.la-lune"
APP_DEST="/Applications/LaLune.app"
LOCAL_DMG=""
APP_ONLY=0

step() { printf '[*] %s\n' "$*"; }
warn() { printf '[!] %s\n' "$*" >&2; }
fail() { printf '[-] %s\n' "$*" >&2; exit 1; }

while [ "$#" -gt 0 ]; do
  case "$1" in
    --dmg)
      [ "$#" -ge 2 ] && [ -s "$2" ] || fail "Укажите путь к скачанному LaLune-macOS.dmg."
      LOCAL_DMG="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
      shift 2
      ;;
    --app-only)
      APP_ONLY=1
      shift
      ;;
    --help|-h)
      printf 'Использование: install-macos.sh [--dmg /путь/к/LaLune-macOS.dmg] [--app-only]\n'
      exit 0
      ;;
    *) fail "Неизвестный параметр: $1. Используйте --help." ;;
  esac
done

[ "$(uname -s)" = "Darwin" ] || fail "Этот установщик предназначен только для macOS."
[ "$EUID" -ne 0 ] || fail "Запустите установщик от своего пользователя. Он сам запросит sudo для /Applications."

ARCH="$(uname -m)"
# Под Rosetta uname сообщает архитектуру процесса, а не самого Mac.
if [ "$(sysctl -n hw.optional.arm64 2>/dev/null || true)" = "1" ]; then
  ARCH="arm64"
fi
case "$ARCH" in
  arm64|x86_64) ;;
  *) fail "Неподдерживаемая архитектура macOS: $ARCH" ;;
esac

TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lalune-macos.XXXXXX")"
MOUNT_POINT="$TMP_DIR/mounted-dmg"
MOUNTED=0
STAGING=""
cleanup() {
  if [ "$MOUNTED" = 1 ]; then
    hdiutil detach "$MOUNT_POINT" -quiet >/dev/null 2>&1 || warn "Не удалось отключить $MOUNT_POINT."
  fi
  if [ -n "$STAGING" ]; then
    if sudo test -e "$STAGING/previous.app" || sudo test -L "$STAGING/previous.app"; then
      if [ ! -e "$APP_DEST" ] && [ ! -L "$APP_DEST" ]; then
        sudo mv "$STAGING/previous.app" "$APP_DEST" ||
          warn "Предыдущая копия сохранена в $STAGING/previous.app."
      else
        warn "Предыдущая копия сохранена в $STAGING/previous.app."
      fi
    fi
    if ! sudo test -e "$STAGING/previous.app" && ! sudo test -L "$STAGING/previous.app"; then
      sudo rm -rf "$STAGING" || true
    fi
  fi
  if [ "$MOUNTED" = 0 ] || ! mount | grep -Fq " on $MOUNT_POINT ("; then
    rm -rf "$TMP_DIR"
  fi
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

download() {
  curl -fsSL --retry 3 --retry-delay 2 --connect-timeout 30 --max-time 180 \
    -o "$2.part" "$1" && [ -s "$2.part" ] && mv "$2.part" "$2"
}

if [ -n "$LOCAL_DMG" ]; then
  DMG="$LOCAL_DMG"
else
  step "Скачиваю официальный DMG LaLune..."
  DMG="$TMP_DIR/LaLune-macOS.dmg"
  download "https://github.com/$REPO_LALUNE/releases/latest/download/LaLune-macOS.dmg" "$DMG" ||
    fail "DMG недоступен. Скачайте его со страницы релиза и передайте через --dmg."
fi

step "Подключаю DMG и проверяю приложение..."
mkdir "$MOUNT_POINT"
hdiutil attach "$DMG" -readonly -nobrowse -mountpoint "$MOUNT_POINT" >/dev/null ||
  fail "Не удалось подключить DMG."
MOUNTED=1

APP_SOURCE=""
for candidate in "$MOUNT_POINT"/*.app; do
  info="$candidate/Contents/Info.plist"
  [ -f "$info" ] || continue
  bundle_id="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$info" 2>/dev/null)" || continue
  [ "$bundle_id" = "com.lalune.lalune" ] || continue
  [ -z "$APP_SOURCE" ] || fail "В DMG найдено несколько копий LaLune."
  APP_SOURCE="$candidate"
done
[ -n "$APP_SOURCE" ] || fail "В DMG не найден LaLune.app."
executable="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$APP_SOURCE/Contents/Info.plist")"
[ -x "$APP_SOURCE/Contents/MacOS/$executable" ] &&
  [ -x "$APP_SOURCE/Contents/Resources/lalune-backend" ] ||
  fail "В приложении отсутствует исполняемый файл интерфейса или службы."
codesign --verify --deep --strict "$APP_SOURCE" || fail "Подпись приложения не прошла проверку."

step "Устанавливаю LaLune в /Applications..."
sudo -v
STAGING="$(sudo mktemp -d /Applications/.lalune-install.XXXXXX)"
sudo ditto "$APP_SOURCE" "$STAGING/LaLune.app"
if [ -e "$APP_DEST" ] || [ -L "$APP_DEST" ]; then
  sudo mv "$APP_DEST" "$STAGING/previous.app"
fi
if ! sudo mv "$STAGING/LaLune.app" "$APP_DEST"; then
  fail "Не удалось переместить приложение в /Applications."
fi
sudo rm -rf "$STAGING"
STAGING=""
if hdiutil detach "$MOUNT_POINT" -quiet; then MOUNTED=0; fi

# Cores are also downloaded by the backend on first connection. A missing
# release asset or a network outage should not prevent installation of the app.
install_csqtt_core() {
  local repo="$1" name="$2" marker="$3" tag="${4:-}"
  local releases="https://github.com/Endlad2/$repo/releases" release_url
  if [ -z "$tag" ]; then
    release_url="$(curl -fsSL --connect-timeout 10 --max-time 30 -o /dev/null -w '%{url_effective}' "$releases/latest")" || return
    tag="${release_url#"$releases/tag/"}"
  fi
  [[ "$tag" =~ ^[0-9]+(\.[0-9]+)+$ ]] || return 1
  download "$releases/download/$tag/client-macos-x86_64" "$TMP_DIR/$name" &&
    install -m 755 "$TMP_DIR/$name" "$APP_DIR/$name" &&
    printf '%s\n' "$tag" > "$TMP_DIR/$marker" &&
    install -m 644 "$TMP_DIR/$marker" "$APP_DIR/$marker"
}

install_tots() {
  local unpack="$TMP_DIR/tots-unpack" binary
  download "https://github.com/Endlad2/ToTS/releases/latest/download/tots-client-aarch64-apple-darwin.tar.gz" "$TMP_DIR/tots.tar.gz" &&
    mkdir "$unpack" && tar -xzf "$TMP_DIR/tots.tar.gz" -C "$unpack" || return 1
  binary="$(find "$unpack" -type f -name tots-client -print -quit)"
  [ -n "$binary" ] && install -m 755 "$binary" "$APP_DIR/tots-client"
}

if [ "$APP_ONLY" = 0 ] && mkdir -p "$APP_DIR"; then
  step "Устанавливаю доступные ядра в ~/.la-lune..."
  install_csqtt_core csqtt-core csqtt-core LATEST.Csqtt || warn "Не удалось установить CSQTT."
  install_csqtt_core csqtt-core csqtt-219 LATEST.CSQTT-2.1.9 "$CSQTT_219_VERSION" || warn "Не удалось установить CSQTT 2.1.9."
  install_csqtt_core csqttr-core csqttr-core LATEST.Csqttr || warn "Не удалось установить CSQTTR."
  if [ "$ARCH" = "arm64" ]; then
    install_tots || warn "Не удалось установить ToTS."
    warn "Опубликованные ядра CSQTT и CSQTTR собраны для Intel. Для них на Apple Silicon нужна Rosetta 2."
  else
    warn "Опубликованное ядро ToTS доступно для Apple Silicon."
  fi
elif [ "$APP_ONLY" = 0 ]; then
  warn "Нет доступа к $APP_DIR для предустановки ядер."
fi

printf '[+] LaLune установлен: %s\n' "$APP_DEST"
printf 'Откройте приложение из папки «Программы».\n'
