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
# Needs: this Mac's usual build setup (see build_macos.sh), the
# "Notorious BPM Local Signing" certificate (./setup_signing.sh), and the
# GitHub CLI signed in to an account that can push here
# (brew install gh && gh auth login).
#
# Every release has to be signed with that same certificate: the in-app
# updater only installs an update signed exactly like the running app (and
# macOS only keeps its folder permissions for the same signer), so an
# ad-hoc-signed release would make everyone's "Install update" refuse it.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

BUMP="${1:-patch}"
NOTES_TEXT="${2:-}"
CERT_NAME="Notorious BPM Local Signing"
APP_PATH="dist-macos/Notorious BPM.app"
BUILT_DMG="dist-macos/Notorious BPM.dmg"
PY="${PY:-/usr/bin/python3}"

say() { printf '\n== %s ==\n' "$1"; }
die() { printf '\nRelease stopped: %s\n' "$1" >&2; exit 1; }

# ------------------------------------------------------------ preflight --
say "Checking the setup"
[ "$(uname)" = "Darwin" ] || die "releases are built on the Mac."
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

# The commit and tag need a name and email, and the push needs git to use
# the GitHub CLI's sign-in (gh auth setup-git is safe to repeat).
[ -n "$(git config user.name || true)" ] && [ -n "$(git config user.email || true)" ] \
  || die "git doesn't know who you are yet -- run: git config --global user.name \"Your Name\" && git config --global user.email you@example.com"
gh auth setup-git >/dev/null 2>&1 || die "couldn't connect git to your GitHub sign-in -- run: gh auth setup-git"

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

echo "Releasing $CURRENT -> $NEW"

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

# ----------------------------------------------------------------- build --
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

# ------------------------------------------------------- commit and push --
say "Committing and tagging $TAG"
git add -A  # build output (dist-macos etc.) is git-ignored, so it never gets in
git commit -q -m "$NEW${NOTES_TEXT:+: $NOTES_TEXT}" -m "Release $NEW."
COMMITTED=1
git tag -a "$TAG" -m "Notorious B.P.M. $NEW"
git push -q origin main
git push -q origin "$TAG"

# --------------------------------------------------------- GitHub release --
say "Publishing the GitHub release"
PREV_TAG="$(git describe --tags --abbrev=0 "$TAG^" 2>/dev/null || true)"
NOTES_FILE="$(mktemp)"
{
  if [ -n "$NOTES_TEXT" ]; then printf '%s\n\n' "$NOTES_TEXT"; fi
  if [ -n "$PREV_TAG" ]; then
    echo "### Changes since $PREV_TAG"
    git log --no-merges --pretty='- %s' "$PREV_TAG..$TAG^"
    echo
  fi
  cat <<EOF
### Install
**Already on 1.3.2 or later:** open **Tools ▸ Check for Updates…** (or About) and click **Install update** — the app downloads this release, checks its signature, and restarts into it.

**New install, or updating from 1.3.1 or earlier:** download **Notorious-BPM-$NEW.dmg** below, open it and drag the app to Applications. Requires an Apple Silicon Mac on macOS 14 or newer. The app is signed locally but not notarized, so the first launch may be blocked: run \`xattr -cr "/Applications/Notorious BPM.app"\` in Terminal, or use System Settings ▸ Privacy & Security ▸ Open Anyway.

Optional: \`brew install ffmpeg chromaprint\` — ffmpeg powers **Convert**, volume leveling and radio meters; chromaprint powers duplicates-by-sound and song ID.

SHA-256 of the DMG: \`$DMG_SHA\`
EOF
} > "$NOTES_FILE"
gh release create "$TAG" "$RELEASE_DMG" --title "Notorious B.P.M. $NEW" --notes-file "$NOTES_FILE" --verify-tag
rm -f "$NOTES_FILE"

say "Released $NEW"
echo "Release: $(gh release view "$TAG" --json url -q .url)"
echo "Everyone on 1.3.2 or later will see it under About within six hours (or right away via Check for Updates…)."
