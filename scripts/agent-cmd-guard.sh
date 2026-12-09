#!/bin/bash
set -eu
guard_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
if /usr/bin/python3 -I -S "$guard_dir/supply-chain/command_guard.py" "$@"; then
  exit 0
fi
printf '%s\n' 'Command blocked by the supply-chain policy.' >&2
exit 2
