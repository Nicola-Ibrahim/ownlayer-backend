#!/bin/sh
set -eu

case "${DOPPLER_RUNTIME:-direct}" in
    local)
        : "${DOPPLER_TOKEN:?Local Doppler startup requires a role-scoped service token}"
        exec doppler run --no-fallback -- env -u DOPPLER_TOKEN -u DOPPLER_RUNTIME "$@"
        ;;
    direct)
        unset DOPPLER_TOKEN DOPPLER_RUNTIME
        exec "$@"
        ;;
    *)
        printf 'Unsupported runtime configuration mode.\n' >&2
        exit 2
        ;;
esac
