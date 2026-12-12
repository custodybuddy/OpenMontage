"""Qwen3-TTS local text-to-speech provider tool (Apple Silicon, via mlx-audio).

Runs entirely on-device in a separate Python 3.12 environment, because the
project's own Python may be too new for mlx-audio. The default narrator is
the preset voice "Serena".

Configuration (all optional, set in .env or the shell):
  QWEN3_TTS_PYTHON  Path to the python that has mlx-audio installed.
                    Default: ~/Developer/_envs/tts/bin/python
  QWEN3_TTS_MODEL   Hugging Face repo id of the MLX model.
                    Default: mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-bf16
  QWEN3_TTS_VOICE   Default preset voice. Default: Serena
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from tools.base_tool import (
    BaseTool,
    Determinism,
    ExecutionMode,
    ResourceProfile,
    RetryPolicy,
    ToolResult,
    ToolRuntime,
    ToolStability,
    ToolStatus,
    ToolTier,
)

DEFAULT_PYTHON = "~/Developer/_envs/tts/bin/python"
DEFAULT_MODEL = "mlx-community/Qwen3-TTS-12Hz-0.6B-CustomVoice-bf16"
DEFAULT_VOICE = "Serena"
PRESET_VOICES = [
    "Serena", "Vivian", "Uncle_Fu", "Ryan", "Aiden",
    "Ono_Anna", "Sohee", "Eric", "Dylan",
]


def _python_path() -> Path:
    return Path(os.environ.get("QWEN3_TTS_PYTHON") or DEFAULT_PYTHON).expanduser()


class Qwen3TTS(BaseTool):
    name = "qwen3_tts"
    version = "0.1.0"
    tier = ToolTier.VOICE
    capability = "tts"
    provider = "qwen3"
    stability = ToolStability.EXPERIMENTAL
    execution_mode = ExecutionMode.SYNC
    determinism = Determinism.STOCHASTIC
    runtime = ToolRuntime.LOCAL

    dependencies = []
    install_instructions = (
        "Install Qwen3-TTS with mlx-audio in a Python 3.12 environment (Apple Silicon only):\n"
        "  uv venv --python 3.12 ~/Developer/_envs/tts\n"
        "  . ~/Developer/_envs/tts/bin/activate && uv pip install mlx-audio 'misaki[en]'\n"
        "Or point QWEN3_TTS_PYTHON at any python that has mlx-audio installed."
    )
    agent_skills = ["text-to-speech"]

    capabilities = [
        "text_to_speech",
        "offline_generation",
        "style_instruction",
    ]
    supports = {
        "voice_cloning": False,  # Qwen3-TTS Base can clone, but this tool uses preset voices only
        "multilingual": True,
        "offline": True,
        "native_audio": True,
    }
    best_for = [
        "free local narration with a consistent brand voice (Serena)",
        "privacy-sensitive local-only workflows",
        "calm, warm delivery via a style instruction",
    ]
    not_good_for = [
        "matching a specific real person's voice",
        "machines that are not Apple Silicon",
    ]

    input_schema = {
        "type": "object",
        "required": ["text"],
        "properties": {
            "text": {"type": "string"},
            "voice_id": {
                "type": "string",
                "default": DEFAULT_VOICE,
                "description": "Preset voice. One of: " + ", ".join(PRESET_VOICES),
            },
            "instruct": {
                "type": "string",
                "description": "Optional style instruction, e.g. 'Speak in a calm, warm, reassuring tone, slowly and clearly.'",
            },
            "language": {"type": "string", "default": "english"},
            "speed": {"type": "number", "default": 1.0},
            "model_id": {
                "type": "string",
                "description": "Override the MLX model repo id.",
            },
            "output_path": {"type": "string"},
        },
    }

    resource_profile = ResourceProfile(
        cpu_cores=4, ram_mb=4000, vram_mb=0, disk_mb=2500, network_required=False
    )
    retry_policy = RetryPolicy(max_retries=1, retryable_errors=[])
    idempotency_key_fields = ["text", "voice_id", "instruct", "language", "speed", "model_id"]
    side_effects = ["writes audio file to output_path"]
    user_visible_verification = ["Listen to generated audio for pronunciation and pacing"]

    def get_status(self) -> ToolStatus:
        py = _python_path()
        if not py.is_file():
            return ToolStatus.UNAVAILABLE
        # mlx-audio lives in the env's site-packages; check without importing
        # (importing needs a Metal device, which some sandboxes hide).
        site = list(py.parent.parent.glob("lib/python*/site-packages/mlx_audio"))
        return ToolStatus.AVAILABLE if site else ToolStatus.UNAVAILABLE

    def estimate_cost(self, inputs: dict[str, Any]) -> float:
        return 0.0

    def execute(self, inputs: dict[str, Any]) -> ToolResult:
        if self.get_status() != ToolStatus.AVAILABLE:
            return ToolResult(success=False, error="Qwen3-TTS not available. " + self.install_instructions)

        start = time.time()
        try:
            result = self._generate(inputs)
        except Exception as exc:
            return ToolResult(success=False, error=f"Qwen3-TTS generation failed: {exc}")

        result.duration_seconds = round(time.time() - start, 2)
        return result

    def _generate(self, inputs: dict[str, Any]) -> ToolResult:
        text = inputs["text"]
        voice = inputs.get("voice_id") or os.environ.get("QWEN3_TTS_VOICE") or DEFAULT_VOICE
        model = inputs.get("model_id") or os.environ.get("QWEN3_TTS_MODEL") or DEFAULT_MODEL
        language = inputs.get("language", "english")
        output_path = Path(inputs.get("output_path", "tts_output.wav"))
        output_path.parent.mkdir(parents=True, exist_ok=True)

        with tempfile.TemporaryDirectory(prefix="qwen3_tts_") as tmp:
            cmd = [
                str(_python_path()), "-m", "mlx_audio.tts.generate",
                "--model", model,
                "--text", text,
                "--voice", voice,
                "--lang_code", language,
                "--speed", str(inputs.get("speed", 1.0)),
                "--output_path", tmp,
                "--file_prefix", "out",
                "--join_audio",
            ]
            if inputs.get("instruct"):
                cmd += ["--instruct", inputs["instruct"]]

            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
            produced = sorted(Path(tmp).glob("out*.wav"))
            if proc.returncode != 0 or not produced:
                tail = (proc.stderr or proc.stdout or "").strip()[-600:]
                return ToolResult(
                    success=False,
                    error=f"mlx-audio failed (exit {proc.returncode}): {tail}",
                )
            # With --join_audio the joined file is the one produced; if several
            # remain, the last is the joined result.
            shutil.move(str(produced[-1]), str(output_path))

        return ToolResult(
            success=True,
            data={
                "provider": self.provider,
                "model": model,
                "voice": voice,
                "language": language,
                "instruct": inputs.get("instruct"),
                "text_length": len(text),
                "output": str(output_path),
                "format": "wav",
            },
            artifacts=[str(output_path)],
            model=model,
        )
