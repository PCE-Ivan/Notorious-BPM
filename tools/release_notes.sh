#!/bin/bash
# Prints the GitHub release notes for a version, as Markdown -- shared by
# release.sh (a release built on the Mac) and .github/workflows/release.yml
# (a release built on GitHub's Macs), so both read the same.
#
# Usage: tools/release_notes.sh <version> <tag> <dmg sha256> [summary text]
set -euo pipefail
VERSION="$1"; TAG="$2"; DMG_SHA="$3"; SUMMARY="${4:-}"

if [ -n "$SUMMARY" ]; then printf '%s\n\n' "$SUMMARY"; fi
PREV_TAG="$(git describe --tags --abbrev=0 "$TAG^" 2>/dev/null || true)"
CHANGES=""
if [ -n "$PREV_TAG" ]; then
  CHANGES="$(git log --no-merges --pretty='- %s' "$PREV_TAG..$TAG^")"
fi
if [ -n "$CHANGES" ]; then
  printf '### Changes since %s\n%s\n\n' "$PREV_TAG" "$CHANGES"
fi
cat <<EOF
### Install
**Already on 1.3.2 or later:** click **⬆ Update** in the top bar (or **Tools ▸ Check for Updates…**), then **Install update** — the app downloads this release, checks its signature, and restarts into it.

**New install, or updating from 1.3.1 or earlier:** download **Notorious-BPM-$VERSION.dmg** below, open it and drag the app to Applications. Requires an Apple Silicon Mac on macOS 14 or newer. The app is signed locally but not notarized, so the first launch may be blocked: run \`xattr -cr "/Applications/Notorious BPM.app"\` in Terminal, or use System Settings ▸ Privacy & Security ▸ Open Anyway.

Convert, volume leveling, radio meters, duplicates-by-sound and song ID use two free tools that the app sets up itself in one click: **Tools ▸ Optional Features…** (offered on first launch). No Homebrew needed.

SHA-256 of the DMG: \`$DMG_SHA\`
EOF
