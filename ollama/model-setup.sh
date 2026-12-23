#!/bin/sh
# Prepares the model once: download it if missing, load it, and fail unless it runs fully on the GPU.
# Ollama falls back to the CPU silently and still reports healthy, so only the loaded model tells.
set -eu
: "${OLLAMA_MODEL:?set OLLAMA_MODEL to the model to prepare}"

# Exact names, not patterns: model names contain dots. Ollama adds ":latest" to a name without a tag.
select_model_row() {
    awk -v model="$OLLAMA_MODEL" '$1 == model || $1 == model ":latest"'
}

is_fully_on_gpu() {
    case "$1" in
        *" 100% GPU "*) return 0 ;;
        *) return 1 ;;
    esac
}

explain_missing_gpu() {
    cat <<EOF
$OLLAMA_MODEL is not running fully on the GPU. "ollama ps" shows:
$loaded_models

Likely causes:
- CUDA does not work on the host. This must print 0; if it does not, reboot:
  python3 -c "import ctypes; print(ctypes.CDLL('libcuda.so.1').cuInit(0))"
- The wrong Docker context. Docker Desktop cannot give containers the GPU; use the native engine.
- Another program is using GPU memory. Check nvidia-smi, and "ollama ps" on the host.
EOF
}

if ! ollama show "$OLLAMA_MODEL" >/dev/null 2>&1; then
    ollama pull "$OLLAMA_MODEL"
fi
# Print the model ID, because a tag can move to a newer build.
# Not piped directly: a pipe would hide a failed "ollama list".
installed_models=$(ollama list)
echo "$installed_models" | select_model_row

ollama run "$OLLAMA_MODEL" "" </dev/null

loaded_models=$(ollama ps)
loaded_model=$(echo "$loaded_models" | select_model_row)
if ! is_fully_on_gpu "$loaded_model"; then
    explain_missing_gpu >&2
    # A loaded model keeps its place for minutes, so a retry would fail again after the cause is fixed.
    ollama stop "$OLLAMA_MODEL" || true
    exit 1
fi
echo "$loaded_model"
