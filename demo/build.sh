#!/bin/bash
# Builds the online demo: the page from web/, unchanged, with demo/fake-stick.js in front of it,
# which plays the stick and a simulated Dual IV in the browser. Static files, for any web host.
#   demo/build.sh OUT        (OUT is emptied first)
set -euo pipefail
OUT=${1:?Usage: demo/build.sh OUT}
cd "$(dirname "$0")/.."
rm -rf "$OUT"
mkdir -p "$OUT"
cp -R web/. "$OUT/"
cp demo/fake-stick.js "$OUT/"
python3 - "$OUT" "$(git rev-parse --short HEAD 2>/dev/null || echo dev)" <<'PY'
import json, pathlib, sys
out, commit = pathlib.Path(sys.argv[1]), sys.argv[2]
page = out / "index.html"
html = page.read_text()
app = '<script type="module" src="app.js"></script>'
assert app in html, "index.html no longer loads app.js the way the demo expects"
html = html.replace(app, f'<script type="module" src="fake-stick.js"></script>\n{app}')
html = html.replace("<title>Dual Scan</title>", "<title>Dual Scan demo</title>")
html = html.replace("<head>", f"<head>\n<!-- Dual Scan demo, built from dualscan-server {commit} -->", 1)
page.write_text(html)
m = out / "manifest.webmanifest"
manifest = json.loads(m.read_text())
manifest.update(name="Dual Scan demo", start_url="./", scope="./")
m.write_text(json.dumps(manifest, indent=2) + "\n")
PY
echo "Demo built in $OUT"
