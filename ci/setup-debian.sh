#!/usr/bin/env bash
set -euo pipefail

case "$1" in
    base)
        apt-get update
        apt-get install --yes --no-install-recommends \
            ca-certificates curl git jq make patch python3 unzip util-linux xz-utils zstd
        ;;
    toolchain)
        printf '%s\n' 'deb https://deb.debian.org/debian trixie-backports main' \
            > /etc/apt/sources.list.d/trixie-backports.list
        apt-get update
        apt-get install --yes --no-install-recommends \
            clang-21/trixie-backports cmake g++ libzstd-dev ninja-build zlib1g-dev
        ;;
    chromium)
        apt-get install --yes --no-install-recommends \
            bison bubblewrap flex gperf libasound2-dev libatk1.0-dev libc6-dev libdbus-1-dev \
            libdrm-dev libgbm-dev libgcc-14-dev libglib2.0-dev libnspr4-dev libnss3-dev \
            libpango1.0-dev libudev-dev libx11-dev libxcb1-dev libxcomposite-dev \
            libxdamage-dev libxext-dev libxfixes-dev libxkbcommon-dev libxrandr-dev \
            ninja-build pkgconf
        ;;
    *)
        printf 'Unknown Debian dependency group %s\n' "$1" >&2
        exit 2
        ;;
esac
