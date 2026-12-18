#!/usr/bin/env bash
# Rebuilds the progress page and publishes it to the repository's gh-pages branch (GitHub Pages).
# The page is generated from local data, so it is pushed as its own one-commit branch and never
# lands on master.   tools/site/publish_pages.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
remote=${PAGES_REMOTE:-origin}
url=$(git remote get-url "$remote")
python3 -I tools/site/build.py | tail -1
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
cp work/site/index.html "$tmp/index.html"
touch "$tmp/.nojekyll"
cd "$tmp"
git init -q -b gh-pages
git config user.name "$(git -C "$OLDPWD" config user.name)"
git config user.email "$(git -C "$OLDPWD" config user.email)"
git add index.html .nojekyll
git commit -q -m "Progress page $(date -u +%Y-%m-%d)"
git push -q --force "$url" gh-pages
echo "pushed gh-pages to $url"
