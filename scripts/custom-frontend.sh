#!/bin/bash
# Called by frontend-update.py with a verified runtime directory.
set -euo pipefail
cd "$(dirname "$0")/.."
runtime="${T3_RUNTIME_DIR:?Set the T3 runtime directory}"
version="$("$runtime/t3" --version | sed 's/^t3 v//')"
client="$runtime/client"
original="$runtime/client.bundled"
[ -f "$client/index.html" ] || { echo "No frontend found in $runtime" >&2; exit 1; }

case "${1:-}" in
install)
  base="$(git describe --tags --abbrev=0 --match 'v*')"
  if [ "$base" != "v$version" ]; then
    echo "This branch is based on $base but T3 Code is running v$version." >&2
    exit 1
  fi
  export PATH="$PWD/node_modules/.bin:$PATH"
  # The public T3 Connect settings; without them its sign-in is missing.
  set -a
  eval "$(grep -E '^T3CODE_(CLERK_PUBLISHABLE_KEY|CLERK_JWT_TEMPLATE|CLERK_CLI_OAUTH_CLIENT_ID|RELAY_URL)=' .env.example)"
  set +a
  if ! output="$(cd apps/web && T3CODE_WEB_SOURCEMAP=0 APP_VERSION="$version" vp build 2>&1)"; then
    echo "$output" >&2
    echo "The build failed. Nothing was changed." >&2
    exit 1
  fi
  /usr/bin/python3 -I scripts/swap-frontend.py "$runtime" apps/web/dist
  echo "Custom frontend installed for $version. Reload T3 Code."
  ;;
restore)
  [ -d "$original" ] || { echo "The original frontend is already in place."; exit 0; }
  /usr/bin/python3 -I scripts/swap-frontend.py "$runtime" "$original"
  echo "Original frontend restored for $version. Reload T3 Code."
  ;;
*)
  exit 2
  ;;
esac
