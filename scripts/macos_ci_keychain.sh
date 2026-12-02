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
    security create-keychain -p "$password" "$keychain"
    security set-keychain-settings -lut 21600 "$keychain"
    security unlock-keychain -p "$password" "$keychain"
    security import "$certificate" -P "$MACOS_CERTIFICATE_PASSWORD" -T /usr/bin/codesign -k "$keychain" >/dev/null
    # Self-hosted Macs may lack Apple's Developer ID G2 intermediate, which
    # GitHub-hosted images preinstall; without it codesign fails with
    # errSecInternalComponent ("unable to build chain to self-signed root").
    intermediate="$RUNNER_TEMP/cs-devid-g2.cer"
    curl -fsSL https://www.apple.com/certificateauthority/DeveloperIDG2CA.cer -o "$intermediate"
    openssl x509 -inform DER -in "$intermediate" -noout -subject -issuer |
      grep -q 'issuer=.*CN *= *Apple Root CA' || { echo "Unexpected Developer ID intermediate" >&2; exit 1; }
    security import "$intermediate" -k "$keychain" >/dev/null 2>&1 || true
    rm -f "$intermediate"
    security set-key-partition-list -S apple-tool:,apple: -s -k "$password" "$keychain" >/dev/null
    # A shared self-hosted runner: remember the user's search list so cleanup
    # puts it back, and keep every keychain that was already on it.
    security list-keychains -d user | tr -d '"' | sed 's/^ *//' > "$RUNNER_TEMP/cs-keychains.orig"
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
