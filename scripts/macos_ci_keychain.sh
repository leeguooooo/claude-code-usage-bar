#!/usr/bin/env bash
# Import only this job's encrypted signing material into a disposable keychain.
set -euo pipefail
umask 077

case "${1:-}" in
  prepare)
    for name in MACOS_CERTIFICATE_BASE64 MACOS_CERTIFICATE_PASSWORD ASC_KEY_P8_BASE64 ASC_KEY_ID; do
      [ -n "${!name:-}" ] || { echo "Missing signing secret: $name" >&2; exit 1; }
    done
    keychain="$RUNNER_TEMP/cs-signing.keychain-db"
    certificate="$RUNNER_TEMP/cs-signing.p12"
    api_key="$RUNNER_TEMP/cs-notary.p8"
    password="$(openssl rand -hex 24)"
    printf '::add-mask::%s\n' "$password"
    printf '%s' "$MACOS_CERTIFICATE_BASE64" | base64 --decode > "$certificate"
    printf '%s' "$ASC_KEY_P8_BASE64" | base64 --decode > "$api_key"
    security list-keychains -d user | tr -d '"' | sed 's/^ *//' > "$RUNNER_TEMP/cs-keychains.orig"
    security create-keychain -p "$password" "$keychain"
    security set-keychain-settings -lut 21600 "$keychain"
    security unlock-keychain -p "$password" "$keychain"
    security import "$certificate" -P "$MACOS_CERTIFICATE_PASSWORD" -T /usr/bin/codesign -k "$keychain" >/dev/null
    # Populate only the disposable keychain. Verify each Apple intermediate
    # and fail here if the import failed instead of deferring to codesign.
    for ca in DeveloperIDG2CA DeveloperIDCA; do
      case "$ca" in
        DeveloperIDG2CA) digest=f16cd3c54c7f83cea4bf1a3e6a0819c8aaa8e4a1528fd144715f350643d2df3a ;;
        DeveloperIDCA) digest=7afc9d01a62f03a2de9637936d4afe68090d2de18d03f29c88cfb0b1ba63587f ;;
      esac
      intermediate="$RUNNER_TEMP/$ca.cer"
      curl -fsSL "https://www.apple.com/certificateauthority/$ca.cer" -o "$intermediate"
      printf '%s  %s\n' "$digest" "$intermediate" | shasum -a 256 -c -
      if ! security find-certificate -a -Z "$keychain" | grep -iq "$digest"; then
        security add-certificates -k "$keychain" "$intermediate"
      fi
      security find-certificate -a -Z "$keychain" | grep -i "$digest" >/dev/null
      rm -f "$intermediate"
    done
    security set-key-partition-list -S apple-tool:,apple: -s -k "$password" "$keychain" >/dev/null
    # A shared self-hosted runner: remember the user's search list so cleanup
    # puts it back, and keep every keychain that was already on it.
    # shellcheck disable=SC2046
    security list-keychains -d user -s "$keychain" $(cat "$RUNNER_TEMP/cs-keychains.orig")
    rm -f "$certificate"
    printf 'SIGNING_KEYCHAIN=%s\nASC_KEY_PATH=%s\n' "$keychain" "$api_key" >> "$GITHUB_ENV"
    ;;
  cleanup)
    security delete-keychain "$RUNNER_TEMP/cs-signing.keychain-db" >/dev/null 2>&1 || true
    if [ -s "$RUNNER_TEMP/cs-keychains.orig" ]; then
      # shellcheck disable=SC2046
      security list-keychains -d user -s $(cat "$RUNNER_TEMP/cs-keychains.orig")
      rm -f "$RUNNER_TEMP/cs-keychains.orig"
    fi
    rm -f "$RUNNER_TEMP/cs-signing.p12" "$RUNNER_TEMP/cs-notary.p8"
    ;;
  *) echo "Usage: $0 prepare|cleanup" >&2; exit 2 ;;
esac
