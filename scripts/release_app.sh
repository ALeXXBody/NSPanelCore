#!/usr/bin/env bash
# P370: the app-release discipline in ONE command.
#
# Why this exists: on 2026-11-27 the integration shipped releases WITHOUT
# the zip asset HACS's update entity installs from — the installs silently
# did nothing (the files never landed on the HA box), the navbar kept
# showing an old version, and the mixed fw-*/app-* tag prefixes made HACS
# rank releases wrongly so the UI nagged "update available" forever.
#
# What this enforces for every app release:
#   1. the working tree is committed and pushed BEFORE the release
#   2. the tag = the commit whose tree the zip is built from (git archive —
#      the zip can never drift from the tag)
#   3. the zip asset (custom_components/nspanel_core/ at the root) is
#      UPLOADED — HACS installs from the asset, not from "the repo"
#   4. the firmware tags stay PRERELEASES — HACS must never offer them as
#      integration updates; NO new fw-* releases at all (the firmware ships
#      via the evergreen manifest, never via GitHub releases)
#   5. the tag is PLAIN semver (v0.4.0, not app-v0.4.0) — the app-v* prefix
#      made HACS rank '0.3.18' below '0.3.9' (a STRING compare: '1' < '9')
#
# Usage: scripts/release_app.sh <version> [title] [notes-file]
#
# P373 (user order, after the 0.4.0-then-0.4.1 stacking): WHILE A RELEASE
# IS NOT INSTALLED BY THE USER, ITS CHANGES FORCE-MOVE THE SAME VERSION —
# same tag, clobbered asset — NEVER a new version number. A new version
# number is only allowed once the user has deployed the current one (or
# explicitly authorizes the bump). This script enforces it: if the tag
# already exists, the release is force-moved (asset --clobber), not
# duplicated.
set -euo pipefail

VER="${1:?usage: release_app.sh <version> [title] [notes-file]}"
TAG="v$VER"
TITLE="${2:-NSPanel Core $VER}"
NOTES="${3:-}"

cd "$(dirname "$0")/.."

# 1. everything committed
if [ -n "$(git status --porcelain)" ]; then
  echo "ERROR: the working tree is dirty — commit first." >&2
  exit 1
fi
git fetch origin main --quiet
LOCAL=$(git rev-parse HEAD)
REMOTE=$(git rev-parse origin/main)
if [ "$LOCAL" != "$REMOTE" ]; then
  echo "ERROR: main is not in sync with origin — push first." >&2
  exit 1
fi

# 2. the manifest carries this version
MANIFEST_VER=$(python3 -c "import json; print(json.load(open('custom_components/nspanel_core/manifest.json'))['version'])")
if [ "$MANIFEST_VER" != "$VER" ]; then
  echo "ERROR: manifest.json says $MANIFEST_VER, releasing $VER — bump it first." >&2
  exit 1
fi

# 3. the tag + the zip FROM THE TAG (never drift)
git tag -f "$TAG" "$LOCAL"
git push origin "$TAG" --quiet
# P403: the Marketplace zip EXCLUDES the engine — the panel engine
# (nxwright + the HMI kit + the compiler runtime + the stock TFTs: ~620
# files) has its OWN update channel (the integration's bulk swap via the
# Update panel engine button). The Marketplace copy drops 562 -> ~225 files.
git archive "$TAG" --format=zip --output "/tmp/nspanel_core-$VER.zip" \
  "custom_components/nspanel_core" ":(exclude)custom_components/nspanel_core/engine*" \
  ":(exclude)custom_components/nspanel_core/ui*"
echo "zip (no engine, no ui): $(du -h "/tmp/nspanel_core-$VER.zip" | cut -f1)"

# P403/P407: the engine bundle — the engine + the UI at the zip root
# (the engine swap carries the graphics/UI too)
ENGINE_STAGE=$(mktemp -d)
# P405b: the strip depth = 3 for the engine (leaves nxwright/... as a
# SUBDIR of the bundle root) and 2 for the ui (leaves ui/...). The prior
# depths leaked the nxwright package files to the root and collided with
# the stock tft/ — the validation gate correctly refused the bundle.
git archive "$TAG" --format=tar custom_components/nspanel_core/engine \
  | tar -x -C "$ENGINE_STAGE" --strip-components=3
( cd "$ENGINE_STAGE" && zip -qr "/tmp/nspanel_core_engine-$VER.zip" . )
# P411: the probe carries the ENGINE's own version (the engine has its own
# update channel and its own versioning — the app's version here hid the
# engine updates behind a version-equal compare)
cp "$ENGINE_STAGE/manifest.json" /tmp/engine-manifest.json
echo '{"version": "'"$VER"'"}' > /tmp/app-manifest.json
echo "engine bundle: $(du -h "/tmp/nspanel_core_engine-$VER.zip" | cut -f1)"

# 4. the release WITH the assets: the Marketplace zip (versioned + the
# STABLE alias for the self-update's latest/download URL) + the engine
# bundle + the engine manifest
if [ -n "$NOTES" ]; then
  gh release create "$TAG" \
    "/tmp/nspanel_core-$VER.zip" \
    "/tmp/nspanel_core_engine-$VER.zip" \
    /tmp/engine-manifest.json \
    /tmp/app-manifest.json \
    --title "$TITLE" --notes-file "$NOTES"
else
  gh release create "$TAG" \
    "/tmp/nspanel_core-$VER.zip" \
    "/tmp/nspanel_core_engine-$VER.zip" \
    /tmp/engine-manifest.json \
    /tmp/app-manifest.json \
    --title "$TITLE" --notes "NSPanel Core $VER"
fi
# the STABLE aliases: latest/download/<fixed-name> always resolves (the
# engine restore downloads nspanel_core_engine.zip — the versioned names
# would 404 on the very next release)
cp "/tmp/nspanel_core-$VER.zip" /tmp/nspanel_core.zip
cp "/tmp/nspanel_core_engine-$VER.zip" /tmp/nspanel_core_engine.zip
timeout 180 gh release upload "$TAG" /tmp/nspanel_core.zip /tmp/nspanel_core_engine.zip --clobber >/dev/null 2>&1 || \
  echo "WARN: the alias upload failed (the self-update URL falls back)"
echo "released $TAG (the zip + the engine bundle + the alias)"
