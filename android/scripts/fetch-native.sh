#!/bin/sh
# Downloads the native library and models the app bundles, each pinned by URL and SHA-256.
# Files already present with a matching checksum are not downloaded again.
set -eu

SHERPA_ONNX_VERSION="2.0.3"
SHERPA_ONNX_SHA256="4c766e2e74c9d33d595338c21fe3b305c73ba45d47e96a235675c33142a2ec50"

KWS_MODEL_RELEASE="sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
KWS_MODEL_SHA256="f170013b4716e41b62b9bfd809687c207cef798ef9bc6534d524e17af9b6561a"

SILERO_VAD_SHA256="9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6"

RELEASES="https://github.com/k2-fsa/sherpa-onnx/releases/download"

cd "$(dirname "$0")/.."

# Download a URL to a destination unless the destination already has the expected checksum
fetch() {
    url=$1
    sha=$2
    dest=$3
    if [ -f "$dest" ] && echo "$sha  $dest" | sha256sum -c --status; then
        echo "skipping $dest: checksum matches"
        return
    fi
    mkdir -p "$(dirname "$dest")"
    curl -fL -o "$dest.part" "$url"
    if ! echo "$sha  $dest.part" | sha256sum -c; then
        rm -f "$dest.part"
        echo "checksum mismatch for $url" >&2
        exit 1
    fi
    mv "$dest.part" "$dest"
}

fetch "$RELEASES/v$SHERPA_ONNX_VERSION/sherpa-onnx-$SHERPA_ONNX_VERSION.aar" \
    "$SHERPA_ONNX_SHA256" app/libs/sherpa-onnx.aar

kws_archive=".native-cache/$KWS_MODEL_RELEASE.tar.bz2"
fetch "$RELEASES/kws-models/$KWS_MODEL_RELEASE.tar.bz2" "$KWS_MODEL_SHA256" "$kws_archive"

# Extract the int8 model files, tokens, and BPE model, leaving out the fp32 models and test audio
rm -rf app/src/main/assets/kws
mkdir -p app/src/main/assets/kws
tar -xjf "$kws_archive" -C app/src/main/assets/kws --strip-components=1 --wildcards \
    "$KWS_MODEL_RELEASE/*.int8.onnx" "$KWS_MODEL_RELEASE/tokens.txt" "$KWS_MODEL_RELEASE/bpe.model"

fetch "$RELEASES/asr-models/silero_vad.onnx" "$SILERO_VAD_SHA256" app/src/main/assets/vad/silero_vad.onnx

echo "native files ready"
