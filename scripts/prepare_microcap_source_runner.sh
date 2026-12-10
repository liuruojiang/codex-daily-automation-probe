#!/usr/bin/env bash
set -euo pipefail

# Measured isolated source peak plus the existing 4 GiB reserve.
required=$((18240000000 + 4 * 1024 * 1024 * 1024))
[[ "${GITHUB_ACTIONS:-}" == true && "${RUNNER_ENVIRONMENT:-}" == github-hosted ]]
[[ "${RUNNER_OS:-}" == Linux && "$(uname -s)" == Linux ]]
workspace_device=$(stat -c %d -- "$GITHUB_WORKSPACE")
scratch_device=$(stat -c %d -- "$RUNNER_TEMP")
if [[ "$workspace_device" != "$scratch_device" ]]; then
  echo "::error::The source workspace and scratch are on different volumes; no joint capacity proof is available."
  exit 1
fi

available() {
  df -B1 --output=avail -- "$RUNNER_TEMP" | tail -1
}

free=$(available)
echo "Microcap source runner capacity before acquisition: $((free)) bytes free, $required required."
for toolchain in /usr/local/lib/android /opt/ghc /usr/share/dotnet; do
  (( free < required )) || break
  [[ -d "$toolchain" && ! -L "$toolchain" ]] || continue
  [[ "$(realpath -e -- "$toolchain")" == "$toolchain" ]] || continue
  [[ "$(stat -c %d -- "$toolchain")" == "$scratch_device" ]] || continue
  # These optional image toolchains are unused by this isolated Python/gh job.
  sudo rm -rf --one-file-system -- "$toolchain"
  free=$(available)
  echo "After reclaiming $toolchain: $((free)) bytes free."
done

if (( free < required )); then
  echo "::error::Microcap source capacity below reserve after reclaiming unused image toolchains."
  exit 1
fi
echo "Microcap source capacity admitted: $((free)) bytes free."
