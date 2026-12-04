#!/usr/bin/env bash
# Ensure that a Flix package works as a `paranoid` dependency.
#
# Flix resolves a dependency only from a GitHub *release* (`<name>.toml` and
# `<name>.fpkg`), so a commit that is not released yet cannot be named in
# flix.toml. Instead of the release, we put the package built from this commit
# into the dependency cache (`lib/github/<owner>/<repo>/<version>/`); Flix
# then reports it as "Cached" and does not download it. The security context
# is checked on that very package.
#
# Flow:
#   1. read name/version/flix from the package's flix.toml
#   2. build the package (`flix build-pkg`) from a copy of this commit
#   3. `flix init` an empty project, add the package as its only dependency
#      with security = "paranoid", and seed the dependency cache
#   4. `flix build` the project; any error fails the script
#
# Environment: PACKAGE_DIR (default .), FLIX_VERSION (default: manifest's `flix`),
#              MOUNT (default underTest), WORK_DIR (default: a new temp dir)
set -euo pipefail

PACKAGE_DIR=${PACKAGE_DIR:-.}
MOUNT=${MOUNT:-underTest}
WORK_DIR=${WORK_DIR:-$(mktemp -d)}
MANIFEST="$PACKAGE_DIR/flix.toml"

[ -f "$MANIFEST" ] || { echo "::error::$MANIFEST not found"; exit 1; }

# 1. Read the manifest. Prints: repository, version, flix (one per line).
mapfile -t fields < <(python3 -I - "$MANIFEST" <<'PY'
import sys, tomllib
with open(sys.argv[1], "rb") as f:
    pkg = tomllib.load(f).get("package", {})
for key in ("repository", "version", "flix"):
    print(pkg.get(key, ""))
PY
)
REPOSITORY=${fields[0]}
VERSION=${fields[1]}
FLIX_VERSION=${FLIX_VERSION:-${fields[2]}}

case "$REPOSITORY" in
  github:*/*) ;;
  *) echo "::error::[package].repository in $MANIFEST must look like \"github:<owner>/<repo>\" (got '$REPOSITORY')"; exit 1 ;;
esac
[ -n "$VERSION" ] && [ -n "$FLIX_VERSION" ] || { echo "::error::[package] version/flix missing in $MANIFEST"; exit 1; }
SLUG=${REPOSITORY#github:}   # owner/repo
REPO_NAME=${SLUG#*/}

echo "package: $REPOSITORY $VERSION (flix $FLIX_VERSION), mounted as '$MOUNT'"

# Flix itself
FLIX_JAR="$WORK_DIR/flix.jar"
curl -fsSL -o "$FLIX_JAR" "https://github.com/flix/flix/releases/download/v${FLIX_VERSION}/flix.jar"
flix() { java -jar "$FLIX_JAR" "$@"; }

# 2. Build the package from a copy, so the checkout stays clean.
SRC="$WORK_DIR/package"
mkdir -p "$SRC"
cp -R "$PACKAGE_DIR"/. "$SRC"/
rm -rf "$SRC/lib" "$SRC/artifact" "$SRC/build"
(cd "$SRC" && flix build-pkg)

# 3. An empty project whose only dependency is that package.
PROJECT="$WORK_DIR/empty-project"
mkdir -p "$PROJECT"
(cd "$PROJECT" && flix init)
cat >> "$PROJECT/flix.toml" <<TOML

[dependencies]
"github:$SLUG" = { version = "$VERSION", mount = "$MOUNT", security = "paranoid" }
TOML

CACHE="$PROJECT/lib/github/$SLUG/$VERSION"
mkdir -p "$CACHE"
cp "$SRC/artifact/package.fpkg" "$CACHE/$REPO_NAME-$VERSION.fpkg"
cp "$SRC/artifact/flix.toml"    "$CACHE/$REPO_NAME-$VERSION.toml"

# 4. Build. Flix exits non-zero on resolution/security/compile errors.
cd "$PROJECT"
echo "--- flix.toml of the empty project"
cat flix.toml
echo "--- flix build"
flix build
echo "OK: '$REPOSITORY' $VERSION builds in the paranoid security context."
