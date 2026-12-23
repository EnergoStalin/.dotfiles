#!/usr/bin/env sh

set -u

run() {
  local hook="$1"
  shift

  local package="$1"

  if [[ -f "$package/$hook.sh" ]]; then
    local wd="$(pwd)"
    cd "$package"

    echo sh "$hook.sh" $@
    sh "$hook.sh" $@

    cd "$wd"
  fi
}

install() {
  local root="$1"
  local package="$2"
  shift 2

  run prepare "$package" "$root"

  echo stow --verbose $@ --target "$root" "$package"
  stow --verbose $@ --target "$root" "$package"

  run post "$package" "$root"
}

installcopy() {
  local root="$1"
  local package="$2"

  run prepare "$package" "$root"

  # Only root/ is deployed; hooks, helpers, and templates stay outside it.
  echo sudo cp --recursive --preserve=mode,timestamps "$package/root/." "$root/"
  sudo cp --recursive --preserve=mode,timestamps "$package/root/." "$root/"

  run post "$package" "$root"
}

installifexec() {
  local root="$1"
  local package="$2"
  local exe="$3"
  shift 3

  if which "$exe" > /dev/null; then
    install "$root" "$package" "$@"
  fi
}

_installifpkg() {
  local root="$1"
  local package="$2"
  shift 2

  if pacman -Qi "$package" &> /dev/null; then
    install "$root" "$package" "$@"
  fi
}

_installconfig() {
  _installifpkg "$(getconfig)" "$@"
}

installhome() {
  _installifpkg "$HOME" "$@"
}

getconfig() {
  echo "${XDG_CONFIG_HOME:-$HOME/.config}"
}

installconfig() {
  _installconfig "$@"
}

installroot() {
  local package="$1"

  if pacman -Qi "$package" &> /dev/null; then
    installcopy / "$package"
  fi
}

mkdir -p .local/bin

installhome stow &

installconfig droidcam &
installconfig ferium &
installconfig lazygit &
installconfig neovim &
installconfig opentabletdriver &
installconfig easyeffects &
installconfig stow &
installconfig xdg-desktop-portal &
installconfig yazi &
installconfig sc-controller &
installconfig starship &
installconfig polkit-gnome &
installconfig qbittorrent &
installconfig gpu-screen-recorder-git &
installconfig kitty &
installconfig btop &
installconfig mpv &

installconfig waybar &
installconfig uwsm &
installconfig hyprland &
installconfig flameshot &
installconfig imv &
installconfig opencode &

installifexec "$(getconfig)" lfk lfk &
installifexec "$HOME" osu osu &

# Workaround for nvim builded from source
installifexec "$(getconfig)" neovim nvim &
installifexec "$(getconfig)" mangohud mangohud &

# Workaround for wakatime installed by neovim
installifexec "$HOME" wakatime ~/.wakatime/wakatime-cli &

# Workaround for nix installed by script
installifexec "$(getconfig)" nix ~/.nix-profile/bin/nix &

installhome tmux &
installhome feh &
installhome vim &
installhome zsh &
installhome git &
installhome gnupg &
installhome wireplumber &

installroot xray &

wait $(jobs -p)