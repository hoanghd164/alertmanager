#!/usr/bin/env bash
# Build the Ubuntu 22.04 package:  ./build-deb.sh [--arch amd64|arm64] [--version X.Y.Z] [--no-wheels]
# Result: dist/tgalert_<version>_<arch>.deb   (see docs/15-goi-deb.md)
set -euo pipefail
cd "$(dirname "$0")"
exec python3 packaging/build_deb.py "$@"
