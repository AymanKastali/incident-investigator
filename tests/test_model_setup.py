import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "ollama" / "model-setup.sh"
MODEL = "qwen3.5:9b"
MODEL_ID = "56671c2ab938"
PS_HEADER = "NAME          ID              SIZE      PROCESSOR    CONTEXT    RUNNER      UNTIL"

FAKE_OLLAMA = """#!/bin/sh
echo "$*" >> "$FAKE_LOG"
case "$1" in
    show) exit "$FAKE_SHOW_EXIT" ;;
    pull) exit "$FAKE_PULL_EXIT" ;;
    list)
        printf 'NAME ID SIZE MODIFIED\\n%s %s 6.6 GB 2 days ago\\n' "$OLLAMA_MODEL" "$FAKE_ID"
        exit "$FAKE_LIST_EXIT"
        ;;
    ps) printf '%s\\n' "$FAKE_PS" ;;
esac
"""


def ps_row(processor, name=MODEL):
    return f"{name}  {MODEL_ID}  5.7 GB  {processor}  8192  llamacpp  4 minutes from now"


FULLY_ON_GPU = ps_row("100% GPU")


@pytest.fixture
def run_setup(tmp_path):
    fake_ollama = tmp_path / "ollama"
    fake_ollama.write_text(FAKE_OLLAMA)
    fake_ollama.chmod(0o755)
    call_log = tmp_path / "calls.log"

    def run(*, model_present=True, pull_succeeds=True, list_succeeds=True, loaded=FULLY_ON_GPU):
        result = subprocess.run(
            [SCRIPT],
            env={
                "PATH": f"{tmp_path}:{os.environ['PATH']}",
                "OLLAMA_MODEL": MODEL,
                "FAKE_LOG": str(call_log),
                "FAKE_SHOW_EXIT": "0" if model_present else "1",
                "FAKE_PULL_EXIT": "0" if pull_succeeds else "1",
                "FAKE_LIST_EXIT": "0" if list_succeeds else "1",
                "FAKE_ID": MODEL_ID,
                "FAKE_PS": f"{PS_HEADER}\n{loaded}",
            },
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return result, call_log.read_text().splitlines()

    return run


def test_downloads_a_missing_model(run_setup):
    result, calls = run_setup(model_present=False)

    assert result.returncode == 0
    assert f"pull {MODEL}" in calls


def test_keeps_a_model_that_is_already_present(run_setup):
    result, calls = run_setup(model_present=True)

    assert result.returncode == 0
    assert f"pull {MODEL}" not in calls
    assert MODEL_ID in result.stdout


def test_stops_when_the_download_fails(run_setup):
    result, calls = run_setup(model_present=False, pull_succeeds=False)

    assert result.returncode != 0
    assert not [call for call in calls if call.startswith("run")]


def test_stops_when_the_model_id_cannot_be_read(run_setup):
    result, _ = run_setup(list_succeeds=False)

    assert result.returncode != 0


def test_unloads_a_model_that_missed_the_gpu_so_the_next_try_starts_fresh(run_setup):
    _, calls = run_setup(loaded=ps_row("100% CPU"))

    assert calls[-1] == f"stop {MODEL}"


@pytest.mark.parametrize(
    "loaded",
    [
        pytest.param(ps_row("100% CPU"), id="cpu"),
        pytest.param(ps_row("40%/60% CPU/GPU"), id="split"),
        pytest.param("", id="not-loaded"),
        pytest.param(ps_row("100% GPU", name="other:1b"), id="another-model-on-gpu"),
    ],
)
def test_fails_unless_the_model_is_fully_on_the_gpu(run_setup, loaded):
    result, _ = run_setup(loaded=loaded)

    assert result.returncode != 0
    assert "CUDA" in result.stderr
    assert "Docker context" in result.stderr
    assert "GPU memory" in result.stderr
