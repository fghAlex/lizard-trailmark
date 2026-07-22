#!/usr/bin/env bash
set -euo pipefail

script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
config="$script_dir/config.yaml"

usage() {
  cat <<'EOF'
usage: run.sh [CONFIG.yaml]
       run.sh --config CONFIG.yaml

Without arguments, config.yaml next to this script is used.
EOF
}

case ${1:-} in
  "") ;;
  -h|--help) usage; exit 0 ;;
  --config)
    if [[ $# -ne 2 ]]; then
      echo "error: --config requires exactly one file" >&2
      exit 2
    fi
    config=$2
    ;;
  *)
    if [[ $# -ne 1 ]]; then
      echo "error: expected one configuration file" >&2
      exit 2
    fi
    config=$1
    ;;
esac

exec python3 "$script_dir/run_analysis.py" --config "$config"
