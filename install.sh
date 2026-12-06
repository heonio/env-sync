#!/usr/bin/env bash
# Install or uninstall the `env-sync` CLI symlink into ~/.local/bin.
#
#   ./install.sh              symlink bin/env-sync into ~/.local/bin/env-sync
#   ./install.sh --dry-run    show what would happen without modifying files
#   ./install.sh --uninstall  remove the symlink created by this script
#   -h | --help               show this help message
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY=0
UNINSTALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dry-run)   DRY=1; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    -h|--help)   sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *)           echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

run() {
  if [[ $DRY -eq 1 ]]; then
    printf '  would: %s\n' "$*"
  else
    "$@"
  fi
}

note() { printf '%s\n' "$*"; }

link() {
  local target="$1" linkname="$2"
  if [[ -e "$linkname" && ! -L "$linkname" ]]; then
    note "  skip $linkname (exists and is not a symlink)"
    return
  fi
  run mkdir -p "$(dirname "$linkname")"
  run ln -sfn "$target" "$linkname"
  [[ $DRY -eq 1 ]] || note "  linked $linkname -> $target"
}

unlink_ours() {
  local linkname="$1"
  if [[ -L "$linkname" && "$(readlink "$linkname")" == "$REPO"* ]]; then
    run rm -f "$linkname"
    [[ $DRY -eq 1 ]] || note "  removed $linkname"
  fi
}

note "cli:"
if [[ $UNINSTALL -eq 1 ]]; then
  unlink_ours "$HOME/.local/bin/env-sync"
else
  link "$REPO/bin/env-sync" "$HOME/.local/bin/env-sync"
  case ":$PATH:" in
    *":$HOME/.local/bin:"*) ;;
    *) note "  note: ~/.local/bin is not on PATH - add it to ~/.zshrc" ;;
  esac
fi
