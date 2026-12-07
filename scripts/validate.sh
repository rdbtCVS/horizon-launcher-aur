#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

bash -n PKGBUILD
sh -n horizon-launcher.sh
bash -n scripts/*.sh
desktop-file-validate horizon-launcher.desktop horizon.desktop
python -m unittest discover -s scripts -p 'test_*.py'
metadata=$(mktemp)
trap 'rm -f "$metadata"' EXIT
makepkg --printsrcinfo > "$metadata"
diff -u .SRCINFO "$metadata"
makepkg --cleanbuild --force --noconfirm

source PKGBUILD
archive=$(makepkg --packagelist)
diagnostics=$(mktemp)
trap 'rm -f "$metadata" "$diagnostics"' EXIT
namcap PKGBUILD "$archive" | tee "$diagnostics"
if grep -qE '(^Error:| E:)' "$diagnostics"; then
    printf 'Namcap reported a packaging error.\n' >&2
    exit 1
fi
test_home=$(mktemp -d)
trap 'rm -f "$metadata" "$diagnostics"; rm -rf "$test_home"' EXIT
export HORIZON_LAUNCHER_NO_SELF_UPDATE=1
export HORIZON_LAUNCHER_HOME="$test_home/launcher"
export XDG_DATA_HOME="$test_home/data"
export HORIZON_HOME="$test_home/game"
# The binary reports the tag's version (0.2.109-mirror.4), pkgver drops the dash (0.2.109mirror4).
[[ $(pkg/horizon-launcher-bin/usr/lib/horizon-launcher/horizon-launcher --version) == "horizon-launcher ${_tag#launcher@}" ]]
pkg/horizon-launcher-bin/usr/lib/horizon-launcher/horizon-launcher --help >/dev/null
pkg/horizon-launcher-bin/usr/lib/horizon-launcher/horizon-launcher versions --installed --json
pkg/horizon-launcher-bin/usr/lib/horizon-launcher/horizon-launcher desktop-entry --remove
python - "$HORIZON_LAUNCHER_HOME/settings.json" <<'PY'
import json
import sys
from pathlib import Path
assert json.loads(Path(sys.argv[1]).read_text())["desktop_entry"] is False
PY
# 0.2.0 predates the upstream wrapper override. Require the integration on updates.
if [[ "$pkgver" != 0.2.0 ]]; then
    export HORIZON_LAUNCHER_DESKTOP_EXEC=/usr/bin/horizon-launcher
    for attempt in 1 2; do
        pkg/horizon-launcher-bin/usr/lib/horizon-launcher/horizon-launcher desktop-entry
        python - "$XDG_DATA_HOME/applications/horizon-launcher.desktop" <<'PY'
import sys
from pathlib import Path
lines = Path(sys.argv[1]).read_text().splitlines()
assert 'Exec="/usr/bin/horizon-launcher"' in lines
assert 'TryExec=/usr/bin/horizon-launcher' in lines
PY
        pkg/horizon-launcher-bin/usr/lib/horizon-launcher/horizon-launcher desktop-entry --remove
    done
fi
printf 'Package build, metadata, checksums and offline CLI smoke checks passed.\n'
