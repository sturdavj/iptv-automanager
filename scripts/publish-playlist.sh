#!/usr/bin/env bash
set -euo pipefail

playlist=${1:?Expected playlist path}
report=${2:?Expected report path}
state=${3:?Expected validation state path}
ref=refs/heads/playlist-output

outcome=$(python -c 'import json, sys; print(json.load(open(sys.argv[1]))["outcome"])' "$report")
if [[ "$outcome" == unconfigured ]]; then
  echo "No sources configured. Skipping publication."
  exit 0
fi
case "$outcome" in
  updated)
    if [[ ! -s "$playlist" ]] || ! grep -q '^#EXTINF:' "$playlist"; then
      echo "A populated playlist is required for publication." >&2
      exit 1
    fi
    ;;
  failed)
    if [[ ! -s "$state" ]]; then
      echo "No validation state to persist."
      exit 0
    fi
    ;;
  *) exit 1 ;;
esac

previous=$(git ls-remote origin "$ref")
parents=()
if [[ -n "$previous" ]]; then
  git fetch --no-tags origin "$ref"
  parents=(-p "$(git rev-parse FETCH_HEAD)")
fi

index_dir=$(mktemp -d)
trap 'rm -rf "$index_dir"' EXIT
export GIT_INDEX_FILE="$index_dir/index"
entries=()
if [[ "$outcome" == updated ]]; then
  entries+=("playlist.m3u:$playlist" "report.json:$report")
elif [[ ${#parents[@]} -ne 0 ]]; then
  git read-tree FETCH_HEAD
fi
if [[ -s "$state" ]]; then
  entries+=("validation-state.json:$state")
fi
for entry in "${entries[@]}"; do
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
