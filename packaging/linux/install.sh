#!/usr/bin/env bash
# Instala o Ponte em qualquer distribuicao Linux.
#
#   curl -fsSL https://raw.githubusercontent.com/matheus1906-hash/ponte-app-apple/main/packaging/linux/install.sh | bash
#
# Opcoes:  --source     instala pelo codigo-fonte com pipx (qualquer arquitetura, inclusive ARM e musl)
#          --uninstall  remove o Ponte (mantem o usbmuxd e o adb)
#          --no-deps    nao instala pacotes do sistema
set -euo pipefail

REPO="matheus1906-hash/ponte-app-apple"
PREFIX="${PONTE_PREFIX:-$HOME/.local/opt/ponte}"
BIN_DIR="$HOME/.local/bin"
APPS_DIR="$HOME/.local/share/applications"
ICON_DIR="$HOME/.local/share/icons/hicolor/256x256/apps"
MODE="binary"
DEPS=1
for arg in "$@"; do
  case "$arg" in
    --source) MODE="source" ;;
    --uninstall) MODE="uninstall" ;;
    --no-deps) DEPS=0 ;;
    *) echo "Opcao desconhecida: $arg"; exit 2 ;;
  esac
done

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m!!\033[0m %s\n' "$*"; }
die()  { printf '\033[1;31mxx\033[0m %s\n' "$*"; exit 1; }

# PONTE_PREFIX vem do usuario e a pasta e apagada com rm -rf: so aceita pasta vazia ou uma instalacao do Ponte.
if [ -e "$PREFIX" ] && ! { [ -x "$PREFIX/Ponte" ] || [ -z "$(ls -A "$PREFIX" 2>/dev/null)" ]; }; then
  die "$PREFIX nao parece ser uma instalacao do Ponte. Nada foi apagado; escolha outro PONTE_PREFIX."
fi
SUDO=""
if [ "$(id -u)" -ne 0 ]; then
  command -v sudo >/dev/null 2>&1 && SUDO="sudo" || warn "sem sudo: pacotes do sistema nao serao instalados"
fi

if [ "$MODE" = "uninstall" ]; then
  say "Removendo o Ponte..."
  rm -rf "$PREFIX" "$BIN_DIR/ponte" "$APPS_DIR/ponte.desktop" "$ICON_DIR/ponte.png"
  command -v pipx >/dev/null 2>&1 && pipx uninstall ponte >/dev/null 2>&1 || true
  say "Pronto. (O usbmuxd e o adb foram mantidos.)"
  exit 0
fi

# --- pacotes do sistema: usbmuxd (iPhone), adb e regras USB (Android) + bibliotecas do Qt ------------
install_each() {  # instala um por um: um nome inexistente numa distro nao derruba os outros
  local cmd="$1"; shift
  for pkg in "$@"; do $SUDO $cmd "$pkg" >/dev/null 2>&1 || true; done
}
install_deps() {
  say "Instalando usbmuxd, adb e bibliotecas graficas (pode pedir sua senha)..."
  if command -v apt-get >/dev/null 2>&1; then
    $SUDO apt-get update -qq || true
    install_each "apt-get install -y -qq" usbmuxd adb android-sdk-platform-tools-common curl tar libegl1 libgl1 libxkbcommon-x11-0 libxcb-cursor0 \
      libxcb-icccm4 libxcb-keysyms1 libxcb-shape0 libxcb-randr0 libxcb-render-util0 libxcb-xinerama0 \
      libxcb-image0 libfontconfig1 libdbus-1-3 libglib2.0-0
  elif command -v dnf >/dev/null 2>&1; then
    install_each "dnf install -y -q" usbmuxd android-tools curl tar mesa-libEGL mesa-libGL libxkbcommon-x11 xcb-util-cursor \
      xcb-util-wm xcb-util-keysyms xcb-util-renderutil xcb-util-image fontconfig dbus-libs glib2
  elif command -v pacman >/dev/null 2>&1; then
    install_each "pacman -S --needed --noconfirm" usbmuxd android-tools android-udev curl tar libglvnd libxkbcommon-x11 xcb-util-cursor \
      xcb-util-wm xcb-util-keysyms xcb-util-renderutil xcb-util-image fontconfig dbus glib2
  elif command -v zypper >/dev/null 2>&1; then
    install_each "zypper --non-interactive install" usbmuxd android-tools curl tar libEGL1 libxkbcommon-x11-0 libxcb-cursor0 \
      libxcb-icccm4 libxcb-keysyms1 libxcb-render-util0 libxcb-image0 fontconfig libdbus-1-3 libglib-2_0-0
  elif command -v xbps-install >/dev/null 2>&1; then
    install_each "xbps-install -y" usbmuxd android-tools android-udev-rules curl tar libglvnd libxkbcommon-x11 xcb-util-cursor xcb-util-wm \
      xcb-util-keysyms xcb-util-renderutil xcb-util-image fontconfig dbus-libs glib
  elif command -v apk >/dev/null 2>&1; then
    install_each "apk add" usbmuxd android-tools curl tar python3 py3-pip pipx
  elif command -v emerge >/dev/null 2>&1; then
    warn "Gentoo: rode 'sudo emerge app-pda/usbmuxd dev-util/android-tools' e instale as dependencias do Qt 6."
  else
    warn "Gerenciador de pacotes nao reconhecido: instale 'usbmuxd' e 'adb' manualmente."
  fi
  command -v usbmuxd >/dev/null 2>&1 || warn "usbmuxd nao encontrado: o cabo nao vai funcionar com iPhone (o Wi-Fi sim)."
  command -v adb >/dev/null 2>&1 || warn "adb nao encontrado: o cabo nao vai funcionar com Android (o Wi-Fi sim)."
  if command -v systemctl >/dev/null 2>&1; then
    $SUDO systemctl enable --now usbmuxd >/dev/null 2>&1 || true  # em varias distros ele sobe sozinho via udev
  fi
}
if [ "$DEPS" = 1 ] && { [ -n "$SUDO" ] || [ "$(id -u)" -eq 0 ]; }; then
  install_deps
fi

# --- instalacao do programa ---------------------------------------------------------
glibc_ok() {  # o binario pronto e gerado no Ubuntu 22.04 (glibc 2.35)
  command -v ldd >/dev/null 2>&1 || return 1
  # sed le tudo; com 'head -1' o ldd podia morrer de SIGPIPE e, com pipefail, a versao virava 0
  local v; v=$(ldd --version 2>&1 | sed -n 1p | grep -oE '[0-9]+\.[0-9]+$' || echo 0)
  [ "$(printf '%s\n2.35\n' "$v" | sort -V | head -1)" = "2.35" ]
}
if [ "$MODE" = "binary" ] && { [ "$(uname -m)" != "x86_64" ] || ! glibc_ok; }; then
  warn "Este sistema nao usa o binario pronto (precisa x86_64 com glibc >= 2.35). Instalando pelo codigo-fonte."
  MODE="source"
fi

mkdir -p "$BIN_DIR" "$APPS_DIR" "$ICON_DIR"
if [ "$MODE" = "source" ]; then
  command -v pipx >/dev/null 2>&1 || python3 -m pip install --user pipx >/dev/null 2>&1 || die "Instale o pipx (ex.: sudo apt install pipx) e rode de novo."
  PIPX="$(command -v pipx || echo "python3 -m pipx")"
  say "Instalando pelo codigo-fonte com pipx..."
  $PIPX install --force "git+https://github.com/$REPO.git"
  EXEC="$HOME/.local/bin/ponte"
  curl -fsSL "https://raw.githubusercontent.com/$REPO/main/packaging/ponte.png" -o "$ICON_DIR/ponte.png" || true
else
  HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || echo "")"
  if [ -n "$HERE" ] && [ -x "$HERE/Ponte/Ponte" ]; then
    SRC="$HERE"
  else
    TMP="$(mktemp -d)"
    say "Baixando a versao mais recente..."
    curl -fL --progress-bar "https://github.com/$REPO/releases/latest/download/ponte-linux-x86_64.tar.gz" -o "$TMP/ponte.tar.gz"
    tar -xzf "$TMP/ponte.tar.gz" -C "$TMP"
    SRC="$TMP/ponte-linux-x86_64"
  fi
  say "Instalando em $PREFIX..."
  rm -rf "$PREFIX"
  mkdir -p "$PREFIX"
  cp -a "$SRC/Ponte/." "$PREFIX/"
  cp "$SRC/ponte.png" "$ICON_DIR/ponte.png" 2>/dev/null || true
  ln -sf "$PREFIX/Ponte" "$BIN_DIR/ponte"
  EXEC="$PREFIX/Ponte"
fi

cat > "$APPS_DIR/ponte.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Ponte
GenericName=Arquivos do celular
Comment=Transfira arquivos entre iPhone, iPad ou Android e o computador
Exec=$EXEC
Icon=ponte
Terminal=false
Categories=Utility;FileTransfer;
Keywords=iPhone;iPad;iOS;Android;fotos;arquivos;
DESKTOP
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$APPS_DIR" >/dev/null 2>&1 || true

say "Pronto! Abra o Ponte pelo menu de aplicativos ou com o comando: ponte"
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) warn "Adicione $BIN_DIR ao PATH para usar o comando 'ponte'." ;; esac
