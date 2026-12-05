#!/usr/bin/env bash
# Kerf Linux installer (plan A29). Run from a source checkout.
#
#   scripts/install.sh [options]
#     --prefix DIR      install a venv in DIR/lib/kerf with wrappers in DIR/bin
#                       (default: per-user install with uv tool, or pipx)
#     --no-service      do not install the kerf-server systemd user unit
#     --no-desktop      do not install the desktop entry
#     --enable-service  also run "systemctl --user enable" (never starts it)
#     --udev            install the serial udev rule (root only; asks first)
#     --dry-run         print every action, change nothing
#     --uninstall       remove exactly what the manifest lists; keep user data
#     -h, --help        show this help
#
# Environment: HOME, XDG_CONFIG_HOME, XDG_DATA_HOME are respected.
# Test hooks: KERF_INSTALL_PIP (command that installs the checkout, given the
# checkout path as its last argument; KERF_VENV is set in prefix mode),
# KERF_VENV_ARGS (extra "python -m venv" args), KERF_SYSTEMCTL, KERF_UDEV_DIR.
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TPL_DIR="$SRC_DIR/packaging/linux"

prefix=""
want_service=1
want_desktop=1
enable_service=0
want_udev=0
dry=0
uninstall=0

usage() { sed -n '2,15p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }
die() { echo "install.sh: error: $*" >&2; exit 1; }
say() { echo "install.sh: $*"; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --prefix) [[ $# -ge 2 ]] || die "--prefix needs a directory"; prefix="$2"; shift 2 ;;
    --no-service) want_service=0; shift ;;
    --no-desktop) want_desktop=0; shift ;;
    --enable-service) enable_service=1; shift ;;
    --udev) want_udev=1; shift ;;
    --dry-run) dry=1; shift ;;
    --uninstall) uninstall=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) usage >&2; die "unknown argument: $1" ;;
  esac
done

[[ "$(uname -s)" == Linux ]] || die "this installer supports Linux only"
[[ -n "${HOME:-}" ]] || die "HOME is not set"
[[ -z "$prefix" || "$prefix" == /* ]] || prefix="$PWD/$prefix"

config_home="${XDG_CONFIG_HOME:-$HOME/.config}"
data_home="${XDG_DATA_HOME:-$HOME/.local/share}"
unit_dir="$config_home/systemd/user"
apps_dir="$data_home/applications"
manifest="$data_home/kerf/install-manifest.txt"
udev_dir="${KERF_UDEV_DIR:-/etc/udev/rules.d}"
systemctl_cmd="${KERF_SYSTEMCTL:-systemctl}"

if [[ -n "$prefix" ]]; then
  bin_dir="$prefix/bin"
  venv="$prefix/lib/kerf"
  unit_bin="$bin_dir/kerf"
else
  bin_dir="$HOME/.local/bin"
  venv=""
  unit_bin='%h/.local/bin/kerf'
fi

# ---- helpers: every mutation goes through act so --dry-run is airtight ----

new_entries=()

act() { # act DESCRIPTION CMD...
  local desc="$1"
  shift
  if [[ $dry -eq 1 ]]; then
    say "would: $desc"
    return 0
  fi
  say "$desc"
  "$@"
}

record() { new_entries+=("$1"); }

write_file() { # write_file DEST CONTENT
  mkdir -p "$(dirname "$1")"
  printf '%s\n' "$2" > "$1"
}

write_wrapper() { # write_wrapper DEST TARGET
  mkdir -p "$(dirname "$1")"
  printf '#!/bin/sh\nexec "%s" "$@"\n' "$2" > "$1"
  chmod 755 "$1"
}

make_venv() { # make_venv DIR [ARGS...]
  local dir="$1"
  shift
  mkdir -p "$(dirname "$dir")"
  "${KERF_PYTHON:-python3}" -m venv "$@" "$dir"
}

render() { # render TEMPLATE DEST PLACEHOLDER VALUE
  local tpl="$1" dest="$2" key="$3" val="$4" content
  [[ -f "$tpl" ]] || die "missing template: $tpl"
  content="$(KEY="$key" VAL="$val" awk '{ i = index($0, ENVIRON["KEY"]); while (i) { $0 = substr($0, 1, i - 1) ENVIRON["VAL"] substr($0, i + length(ENVIRON["KEY"])); i = index($0, ENVIRON["KEY"]) } print }' "$tpl")"
  if [[ -f "$dest" && "$(cat "$dest")" == "$content" ]]; then
    say "up to date: $dest"
  else
    act "write $dest" write_file "$dest" "$content"
  fi
}

write_manifest() {
  [[ ${#new_entries[@]} -gt 0 ]] || return 0
  if [[ $dry -eq 1 ]]; then
    say "would: update manifest $manifest"
    return 0
  fi
  mkdir -p "$(dirname "$manifest")"
  { [[ -f "$manifest" ]] && cat "$manifest"; printf '%s\n' "${new_entries[@]}"; } \
    | awk 'NF && !seen[$0]++' > "$manifest.tmp" || true
  mv "$manifest.tmp" "$manifest"
  say "manifest: $manifest"
}

# ---- uninstall ----

do_uninstall() {
  if [[ ! -f "$manifest" ]]; then
    say "nothing to uninstall (no manifest at $manifest)"
    return 0
  fi
  local kind path d
  local -a dirs=()
  while IFS=' ' read -r kind path; do
    [[ -n "$kind" ]] || continue
    case "$kind" in
      file)
        if [[ -e "$path" || -L "$path" ]]; then act "remove $path" rm -f -- "$path"; fi ;;
      venv)
        # Only ever delete a Kerf venv: guards against a damaged or edited manifest.
        if [[ "$path" != /*/lib/kerf || ! -f "$path/pyvenv.cfg" ]]; then
          say "refusing to remove $path: not a Kerf environment (expected DIR/lib/kerf with pyvenv.cfg)"
        elif [[ -d "$path" ]]; then act "remove $path" rm -rf -- "$path"; fi ;;
      dir) dirs+=("$path") ;;
      tool)
        if [[ -n "${KERF_INSTALL_PIP:-}" || "$path" == custom ]]; then
          say "skipping package removal for a custom installer"
        elif [[ "$path" == uv ]]; then
          act "uv tool uninstall kerf" uv tool uninstall kerf || true
        elif [[ "$path" == pipx ]]; then
          act "pipx uninstall kerf" pipx uninstall kerf || true
        fi ;;
      *) say "ignoring unknown manifest entry: $kind" ;;
    esac
  done < "$manifest"
  for d in "${dirs[@]}"; do
    if [[ -d "$d" ]]; then act "remove $d if empty" rmdir --ignore-fail-on-non-empty -- "$d"; fi
  done
  act "remove manifest" rm -f -- "$manifest"
  act "remove $(dirname "$manifest") if empty" rmdir --ignore-fail-on-non-empty -- "$(dirname "$manifest")"
  say "uninstalled; your projects, settings and data were left in place"
}

# ---- install ----

install_package() {
  local -a cmd=()
  if [[ -n "${KERF_INSTALL_PIP:-}" ]]; then
    read -ra cmd <<< "$KERF_INSTALL_PIP"
  fi
  if [[ -n "$prefix" ]]; then
    command -v "${KERF_PYTHON:-python3}" > /dev/null 2>&1 || die "python3 not found (needed for --prefix installs)"
    local -a vargs=()
    if [[ -n "${KERF_VENV_ARGS:-}" ]]; then read -ra vargs <<< "$KERF_VENV_ARGS"; fi
    if [[ ! -x "$venv/bin/python" ]]; then
      act "create venv $venv" make_venv "$venv" "${vargs[@]}"
    fi
    if [[ ${#cmd[@]} -gt 0 ]]; then
      act "install kerf into $venv (custom installer)" env KERF_VENV="$venv" "${cmd[@]}" "$SRC_DIR"
    else
      act "install kerf into $venv" "$venv/bin/python" -m pip install "$SRC_DIR"
    fi
    record "dir $prefix/lib"
    record "venv $venv"
    local w
    for w in kerf kerf-gui; do
      act "write wrapper $bin_dir/$w" write_wrapper "$bin_dir/$w" "$venv/bin/$w"
      record "file $bin_dir/$w"
    done
    record "dir $bin_dir"
  elif [[ ${#cmd[@]} -gt 0 ]]; then
    act "install kerf (custom installer)" "${cmd[@]}" "$SRC_DIR"
    record "tool custom"
    record "file $bin_dir/kerf"
    record "file $bin_dir/kerf-gui"
  elif command -v uv > /dev/null 2>&1; then
    act "uv tool install kerf" uv tool install --force "$SRC_DIR"
    record "tool uv"
  elif command -v pipx > /dev/null 2>&1; then
    act "pipx install kerf" pipx install --force "$SRC_DIR"
    record "tool pipx"
  else
    die "neither uv nor pipx found; install uv (https://docs.astral.sh/uv/) or pipx, or use --prefix DIR"
  fi
}

install_desktop() {
  local dest="$apps_dir/kerf.desktop"
  render "$TPL_DIR/kerf.desktop" "$dest" "@KERF_GUI@" "$bin_dir/kerf-gui"
  record "file $dest"
}

install_service() {
  local dest="$unit_dir/kerf-server.service"
  render "$TPL_DIR/kerf-server.service" "$dest" "@KERF_BIN@" "$unit_bin"
  record "file $dest"
  # ReadWritePaths needs these to exist; they hold user data and are never removed.
  act "create $config_home/kerf and $data_home/kerf" mkdir -p "$config_home/kerf" "$data_home/kerf"
  if [[ $enable_service -eq 1 ]]; then
    if command -v "$systemctl_cmd" > /dev/null 2>&1; then
      act "systemctl --user daemon-reload" "$systemctl_cmd" --user daemon-reload
      act "systemctl --user enable kerf-server.service (not started)" "$systemctl_cmd" --user enable kerf-server.service
    else
      say "systemctl not found; skipped enabling the service"
    fi
  else
    say "service installed but not enabled; enable it with: systemctl --user enable kerf-server.service"
  fi
}

install_udev() {
  local dest="$udev_dir/60-kerf-laser.rules" ans=""
  if [[ $dry -eq 0 ]]; then
    read -r -p "Install $dest (CH340 and CP210x serial access for group dialout)? [y/N] " ans || ans=""
    if [[ "$ans" != [yY]* ]]; then
      say "udev rule skipped"
      return 0
    fi
  fi
  act "write $dest" install -D -m 0644 "$TPL_DIR/60-kerf-laser.rules" "$dest"
  record "file $dest"
  if command -v udevadm > /dev/null 2>&1; then
    act "udevadm control --reload" udevadm control --reload || true
  fi
}

main() {
  if [[ $uninstall -eq 1 ]]; then
    do_uninstall
    return 0
  fi
  # Refuse before anything is written.
  if [[ $want_udev -eq 1 && $dry -eq 0 && "$(id -u)" -ne 0 ]]; then
    die "--udev needs root; re-run with sudo (nothing was written)"
  fi
  [[ -d "$TPL_DIR" ]] || die "packaging/linux not found next to this script; run it from a source checkout"
  install_package
  if [[ $want_desktop -eq 1 ]]; then install_desktop; fi
  if [[ $want_service -eq 1 ]]; then install_service; fi
  if [[ $want_udev -eq 1 ]]; then install_udev; fi
  write_manifest
  if [[ $want_udev -eq 0 ]]; then
    say "serial access: add yourself to the dialout group, then log out and in:"
    say "  sudo usermod -aG dialout \"\$USER\"   (or re-run as root with --udev)"
  fi
  if [[ $dry -eq 1 ]]; then say "dry run: nothing was changed"; else say "done"; fi
  case ":$PATH:" in
    *":$bin_dir:"*) ;;
    *) say "note: $bin_dir is not on your PATH" ;;
  esac
}

main
