#!/bin/bash
# Makes a release in one go: bumps the version, tests, builds, signs,
# commits, tags, pushes, and publishes the GitHub release with the DMG --
# which is what the app's own "Install update" button downloads.
#
# Usage:
#   ./release.sh                     # next patch version: 1.3.2 -> 1.3.3
#   ./release.sh minor               # 1.3.2 -> 1.4.0
#   ./release.sh major               # 1.3.2 -> 2.0.0
#   ./release.sh 1.5.0               # exactly this version
#   ./release.sh patch "What changed, in a sentence or two."
#   SKIP_TESTS=1 ./release.sh        # build without running the test suite
#
#   ./release.sh --cloud [same arguments]
#       Bumps, commits, tags and pushes only -- GitHub's own Macs then
#       build, sign and publish it (.github/workflows/release.yml). Works
#       from any computer, no Mac build setup needed. Needs the signing
#       certificate stored as a GitHub secret once (README, "Releasing").
#
# A local build needs: this Mac's usual build setup (see build_macos.sh),
# the "Notorious BPM Local Signing" certificate (./setup_signing.sh), and
# the GitHub CLI signed in (brew install gh && gh auth login).
#
# Every release has to be signed with that same certificate: the in-app
# updater only installs an update signed exactly like the running app (and
# macOS only keeps its folder permissions for the same signer), so an
# ad-hoc-signed release would make everyone's "Install update" refuse it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
# No .pyc caching from here on: Python decides a cached module is current by
# the source's mtime (whole seconds) and size, and "1.3.1" -> "1.3.2" keeps
# the size -- so a version.py rewritten within the same second as an
# earlier import would be read back as the OLD version by the build.
export PYTHONDONTWRITEBYTECODE=1

CLOUD=0
if [ "${1:-}" = "--cloud" ]; then CLOUD=1; shift; fi
BUMP="${1:-patch}"
NOTES_TEXT="${2:-}"
CERT_NAME="Notorious BPM Local Signing"
APP_PATH="dist-macos/Notorious BPM.app"
BUILT_DMG="dist-macos/Notorious BPM.dmg"
PY="${PY:-/usr/bin/python3}"
[ "$CLOUD" = "1" ] && [ ! -x "$PY" ] && PY="$(command -v python3)"

say() { printf '\n== %s ==\n' "$1"; }
die() { printf '\nRelease stopped: %s\n' "$1" >&2; exit 1; }

# ------------------------------------------------------------ preflight --
say "Checking the setup"
if [ "$CLOUD" = "0" ]; then
  [ "$(uname)" = "Darwin" ] || die "releases are built on the Mac (or use: ./release.sh --cloud)."
  command -v gh >/dev/null || die "the GitHub CLI isn't installed -- run: brew install gh && gh auth login"
  gh auth status >/dev/null 2>&1 || die "the GitHub CLI isn't signed in -- run: gh auth login"
  # (Output captured first, then searched: under `set -o pipefail`, piping a
  # command straight into `grep -q` can fail even on a match -- grep stops
  # reading at the first hit and the writer dies of SIGPIPE.)
  IDENTITIES="$(security find-identity -p codesigning 2>/dev/null || true)"
  grep -q "$CERT_NAME" <<<"$IDENTITIES" \
    || die "the \"$CERT_NAME\" certificate isn't in your keychain -- run ./setup_signing.sh once first."
  $PY -m PyInstaller --version >/dev/null 2>&1 \
    || die "PyInstaller isn't installed for $PY -- run: $PY -m pip install --user -r requirements.txt"
  $PY -c "import flask, mutagen, langdetect, PIL, webview" 2>/dev/null \
    || die "the app's Python packages aren't installed for $PY -- run: $PY -m pip install --user -r requirements.txt"
  command -v create-dmg >/dev/null || die "create-dmg isn't installed -- run: brew install create-dmg"
fi

# The commit and tag need a name and email; a local release's push uses the
# GitHub CLI's sign-in (gh auth setup-git is safe to repeat).
[ -n "$(git config user.name || true)" ] && [ -n "$(git config user.email || true)" ] \
  || die "git doesn't know who you are yet -- run: git config --global user.name \"Your Name\" && git config --global user.email you@example.com"
if [ "$CLOUD" = "0" ]; then
  gh auth setup-git >/dev/null 2>&1 || die "couldn't connect git to your GitHub sign-in -- run: gh auth setup-git"
fi

BRANCH="$(git rev-parse --abbrev-ref HEAD)"
[ "$BRANCH" = "main" ] || die "you're on branch '$BRANCH' -- switch to main first (git checkout main)."
git fetch --quiet origin main --tags
if [ "$(git rev-list --count HEAD..origin/main)" != "0" ]; then
  die "GitHub has commits this copy doesn't -- run: git pull --ff-only"
fi

CURRENT="$($PY -c 'import version; print(version.VERSION)')"
NEW="$($PY - "$CURRENT" "$BUMP" <<'PY'
import re, sys
current, bump = sys.argv[1], sys.argv[2]
parts = [int(p) for p in current.split(".")] + [0, 0]
major, minor, patch = parts[:3]
if bump == "patch":
    print(f"{major}.{minor}.{patch + 1}")
elif bump == "minor":
    print(f"{major}.{minor + 1}.0")
elif bump == "major":
    print(f"{major + 1}.0.0")
elif re.fullmatch(r"\d+\.\d+(\.\d+)?", bump):
    print(bump)
else:
    sys.exit(f"Don't understand version '{bump}' -- use patch, minor, major or a number like 1.4.0")
PY
)"
TAG="v$NEW"
$PY -c "import sys, version; sys.exit(0 if version.is_newer('$NEW', '$CURRENT') else 1)" \
  || die "$NEW isn't newer than the current $CURRENT."
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && die "tag $TAG already exists."

PENDING="$(git status --porcelain | grep -v '^?? dist-macos/' || true)"
if [ -n "$PENDING" ]; then
  echo "These changes aren't committed yet:"
  echo "$PENDING"
  read -r -p "Include them in release $NEW? [y/N] " answer
  case "$answer" in [yY]*) ;; *) die "commit or stash them first, then run this again." ;; esac
fi

echo "Releasing $CURRENT -> $NEW$([ "$CLOUD" = "1" ] && echo " (built on GitHub)")"

# Until the release commit exists, a failure puts version.py back, so
# running this again doesn't skip a number.
COMMITTED=0
restore_version() {
  # From HEAD, not the index: a failure after `git add` would otherwise
  # restore the already-staged bump and leave it behind as "uncommitted".
  if [ "$COMMITTED" = "0" ]; then git checkout HEAD -- version.py 2>/dev/null || true; fi
}
trap restore_version EXIT

# --------------------------------------------------------------- version --
say "Setting version $NEW"
$PY - "$NEW" <<'PY'
import re, sys
new = sys.argv[1]
with open("version.py") as f:
    text = f.read()
text, n = re.subn(r'^VERSION = "[^"]*"', f'VERSION = "{new}"', text, count=1, flags=re.M)
if n != 1:
    sys.exit("Couldn't find VERSION in version.py")
with open("version.py", "w") as f:
    f.write(text)
PY

# ----------------------------------------------------------------- tests --
if [ "${SKIP_TESTS:-0}" != "1" ]; then
  say "Running tests"
  ./run_tests.sh || die "tests failed (fix them, or run with SKIP_TESTS=1 if a failure is known to be unrelated)."
fi

# -------------------------------------------- optional-feature downloads --
# The in-app setup step's real downloads must still pass its own checks
# (pinned checksum, Developer ID signer, MP3 support). A cloud release runs
# this on GitHub's Mac instead.
if [ "$CLOUD" = "0" ] && [ "${SKIP_COMPONENT_CHECK:-0}" != "1" ]; then
  say "Checking the optional-feature downloads"
  $PY components.py --verify || die "a download the setup step offers no longer passes its checks (see above) -- fix the pin in components.py, or SKIP_COMPONENT_CHECK=1 to release anyway."
fi

# ----------------------------------------------------------------- build --
if [ "$CLOUD" = "0" ]; then
  say "Building"
  SIGN_IDENTITY="$CERT_NAME" ./build_macos.sh

  say "Checking the build"
  BUILT_VERSION="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleShortVersionString' "$APP_PATH/Contents/Info.plist")"
  [ "$BUILT_VERSION" = "$NEW" ] || die "the built app says version $BUILT_VERSION, expected $NEW."
  SIGN_INFO="$(codesign -dvv "$APP_PATH" 2>&1 || true)"
  if ! grep -q "Authority=$CERT_NAME" <<<"$SIGN_INFO"; then
    echo "$SIGN_INFO" | grep -E '^(Authority|Signature|Identifier|TeamIdentifier)' || echo "$SIGN_INFO" | tail -5
    die "the app isn't signed with \"$CERT_NAME\" (codesign's details above) -- updates would refuse it."
  fi
  codesign --verify --deep --strict "$APP_PATH" || die "the app's signature doesn't verify."
  RELEASE_DMG="dist-macos/Notorious-BPM-$NEW.dmg"
  cp "$BUILT_DMG" "$RELEASE_DMG"
  DMG_SHA="$(shasum -a 256 "$RELEASE_DMG" | cut -d' ' -f1)"
fi

# ------------------------------------------------------- commit and push --
say "Committing and tagging $TAG"
git add -A  # build output (dist-macos etc.) is git-ignored, so it never gets in
git commit -q -m "$NEW${NOTES_TEXT:+: $NOTES_TEXT}" -m "Release $NEW."
COMMITTED=1
# The tag's message carries the summary, so a cloud build can put it in
# the release notes too.
git tag -a "$TAG" -m "Notorious B.P.M. $NEW" ${NOTES_TEXT:+-m "$NOTES_TEXT"}
git push -q origin main
git push -q origin "$TAG"

if [ "$CLOUD" = "1" ]; then
  say "Pushed $TAG -- GitHub is building it now"
  echo "Progress: https://github.com/PCE-Ivan/Notorious-BPM/actions"
  echo "Release (when it's built, usually 10-15 minutes): https://github.com/PCE-Ivan/Notorious-BPM/releases/tag/$TAG"
  exit 0
fi

# --------------------------------------------------------- GitHub release --
say "Publishing the GitHub release"
NOTES_FILE="$(mktemp)"
tools/release_notes.sh "$NEW" "$TAG" "$DMG_SHA" "$NOTES_TEXT" > "$NOTES_FILE"
gh release create "$TAG" "$RELEASE_DMG" --title "Notorious B.P.M. $NEW" --notes-file "$NOTES_FILE" --verify-tag
rm -f "$NOTES_FILE"

say "Released $NEW"
echo "Release: $(gh release view "$TAG" --json url -q .url)"
echo "Everyone on 1.3.2 or later gets a ⬆ Update button in the app within the hour."
