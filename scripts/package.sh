#!/usr/bin/env bash
set -euo pipefail

if [[ $1 == sign ]]; then
    apk=$2
    apksigner=$3
    signing=$4
    lock=$5
    key="$signing/testkey.pk8"
    certificate="$signing/testkey.x509.pem"
    printf '%s  %s\n' "$(jq -er .signing.key_sha256 "$lock")" "$key" \
        "$(jq -er .signing.certificate_sha256 "$lock")" "$certificate" \
        | sha256sum --check --status
    temporary=$(mktemp -d -- "${apk%/*}/.sign.XXXXXXXX")
    trap 'rm -rf -- "$temporary"' EXIT
    signed="$temporary/${apk##*/}"
    "$apksigner" sign --key "$key" --cert "$certificate" \
        --v1-signing-enabled false --v2-signing-enabled true --v3-signing-enabled true \
        --v4-signing-enabled true --alignment-preserved true --out "$signed" "$apk"
    chmod 0644 "$signed" "$signed.idsig"
    mv -- "$signed.idsig" "$apk.idsig"
    mv -- "$signed" "$apk"
    exit
fi

if [[ $1 == archive ]]; then
    build=$2
    lock=$3
    output=$4
    epoch=$(jq -er .chromium.timestamp "$lock")
    temporary=$(mktemp -- "${output}.XXXXXXXX")
    trap 'rm -f -- "$temporary"' EXIT
    tar --zstd --mtime="@$epoch" --owner=0 --group=0 --numeric-owner --mode=0644 \
        --format=gnu -cf "$temporary" -C "$build" \
        apks/NOTICE apks/SystemWebView64.apk apks/SystemWebView64.spdx.json
    chmod 0644 "$temporary"
    mv -- "$temporary" "$output"
    exit
fi

build=$1
python=$2
target=//android_webview:system_webview_64_apk

"$python" tools/licenses/licenses.py license_file \
    --format notice --target-os android --gn-out-dir "$build" --gn-target "$target" "$build/apks/NOTICE"
"$python" tools/licenses/licenses.py license_file \
    --format spdx --target-os android --gn-out-dir "$build" --gn-target "$target" "$build/apks/SystemWebView64.spdx.json"
