#!/bin/zsh
# Finder entry for the ordinary, headless Codex setup. It opens no model turn.
set -eu
cd "${0:A:h}"
for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 "$(command -v python3 || true)"; do
  if [[ -x "$candidate" ]] && "$candidate" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    python="$candidate"
    break
  fi
done
if [[ -z "${python:-}" ]]; then
  print -u2 'Install Python 3.11 or later, then open this file again.'
  exit 1
fi
release="$PWD/.build/release"
if [[ ! -d "$release" ]]; then
  "$python" -B build.py --output "$release"
fi
if [[ ! -f "$HOME/Library/Application Support/Carbon Projects/site.json" ]]; then
  "$python" -B "$release/install.py" install
fi
"$python" -B "$release/install.py" enable
"$python" -B "$release/verify.py"
print 'In Codex, choose a saved local project and select New Chat.'
