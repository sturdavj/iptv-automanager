#!/usr/bin/env bash
set -euo pipefail

playlist=${1:?Expected playlist path}
report=${2:?Expected report path}
ref=refs/heads/playlist-output

outcome=$(python -c 'import json, sys; print(json.load(open(sys.argv[1]))["outcome"])' "$report")
if [[ "$outcome" == unconfigured ]]; then
  echo "No sources configured. Skipping publication."
  exit 0
fi
if [[ "$outcome" != updated || ! -s "$playlist" ]] || ! grep -q '^#EXTINF:' "$playlist"; then
  echo "A successful, populated playlist is required for publication." >&2
  exit 1
fi

previous=$(git ls-remote origin "$ref")
parents=()
if [[ -n "$previous" ]]; then
  git fetch --no-tags origin "$ref"
  parents=(-p "$(git rev-parse FETCH_HEAD)")
fi

index_dir=$(mktemp -d)
trap 'rm -rf "$index_dir"' EXIT
export GIT_INDEX_FILE="$index_dir/index"
for entry in "playlist.m3u:$playlist" "report.json:$report"; do
  blob=$(git hash-object -w -- "${entry#*:}")
  git update-index --add --cacheinfo "100644,$blob,${entry%%:*}"
done
tree=$(git write-tree)
if [[ ${#parents[@]} -ne 0 && "$tree" == "$(git rev-parse 'FETCH_HEAD^{tree}')" ]]; then
  echo "Published files already match."
  exit 0
fi
commit=$(git -c user.name=iptv-automanager -c user.email=iptv-automanager@users.noreply.github.com \
  commit-tree "$tree" "${parents[@]}" -m "Refresh public IPTV playlist")
git push origin "$commit:$ref"
