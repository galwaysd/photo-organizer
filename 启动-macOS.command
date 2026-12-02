#!/bin/bash
cd "$(dirname "$0")" || exit 1
exec bash ./start_unix.sh "$@"
