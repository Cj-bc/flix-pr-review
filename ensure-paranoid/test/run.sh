#!/usr/bin/env bash
# Run ensure_paranoid.sh against the fixtures: `ok` must pass, `interop` (Java
# interop) must fail. Needs `java` and network access to download flix.jar.
set -uo pipefail
here=$(cd "$(dirname "$0")" && pwd)
status=0

PACKAGE_DIR="$here/fixtures/ok" bash "$here/../ensure_paranoid.sh" || { echo "FAIL: ok fixture was rejected"; status=1; }

if PACKAGE_DIR="$here/fixtures/interop" bash "$here/../ensure_paranoid.sh"; then
  echo "FAIL: fixture with Java interop was accepted"; status=1
fi
exit $status
