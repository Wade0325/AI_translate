from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .cli import REPO_ROOT, UsageError, _git, _refuse_writing_references, default_lab_dir

FIRST_STAGE = "建立供應商轉接器"

_COUNTER = re.compile(r"(?<![A-Za-z])\d+(?:\.\d+)?")

_GPU_NOTICE = """\
這次用本機模型在顯卡上轉錄，一次只用一張顯卡（CUDA_VISIBLE_DEVICES={devices}）。
開始前請先停掉其他使用顯卡的工作：local_worker、Docker 裡的 GPU 任務、正在轉錄的應用程式；
和它們搶顯存會讓這次的耗時與峰值顯存不準，也可能顯存不足而失敗。"""


def cmd_transcribe(args) -> int:
    audio = Path(args.audio)
    if not audio.is_file():
        raise UsageError(f"找不到音檔：{audio}")
    out = Path(args.out)
    _refuse_writing_references(out, [default_lab_dir() / "data" / "eval"], option="--out")
    transcript = out / f"{audio.stem}.lrc"
    manifest_path = out / f"{audio.stem}.manifest.json"
    existing = [p.name for p in (transcript, manifest_path) if p.exists()]
    if existing:
        raise UsageError(f"{out} 已經有 {'、'.join(existing)}：不覆寫上一次的結果，"
                         f"換一個 --out 或先移走它們。")

    _import_backend()
    from app.provider.base import LOCAL_QUEUE
    from app.transcription.local.device_menu import CPU_ID

    provider, model, capabilities = _resolve_model(args.provider, args.model)
    if capabilities.queue == LOCAL_QUEUE and args.device != CPU_ID:
        devices = os.environ.setdefault("CUDA_VISIBLE_DEVICES", args.device or "0")
        if "," in devices:
            raise UsageError(f"CUDA_VISIBLE_DEVICES={devices} 指定了不只一張顯卡；"
                             f"評測一次只用一張，例如設成 0。")
        print(_GPU_NOTICE.format(devices=devices))
        if not args.yes:
            try:
                input("確認後按 Enter 開始（Ctrl+C 取消）：")
            except (EOFError, KeyboardInterrupt):
                print("\n已取消，沒有轉錄。")
                return 1

    from app.core.config import get_settings
    from app.core.speaker_count import from_column
    from app.services import environment_manifest
    from app.utils.audio import get_audio_duration

    code = {"commit": _git("rev-parse", "HEAD", cwd=REPO_ROOT),
            "dirty": _dirty()}
    duration = get_audio_duration(audio)
    out.mkdir(parents=True, exist_ok=True)
    get_settings().temp_uploads_path.mkdir(parents=True, exist_ok=True)
    speaker_count = from_column(args.speakers)
    run = _run(audio, provider, model, args.language, speaker_count, transcript, duration, args.device)
    manifest = {
        "command": "transcribe",
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "request": {"provider": provider, "model": model, "language": args.language,
                    "speaker_count": speaker_count, "device": args.device},
        "audio": {"file": audio.name, "sha256": _sha256(audio), "duration_seconds": duration},
        "code": code,
        "environment": environment_manifest.describe(provider, model, args.device),
        "run": run,
        "outputs": {"transcript": transcript.name if run["success"] else None},
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    if not run["success"]:
        print(f"\n轉錄失敗：{run['error']}\nmanifest：{manifest_path}", file=sys.stderr)
        return 1
    vram = ("（沒有用到顯卡）" if run["peak_vram_gb"] is None
            else f"{run['peak_vram_gb']} GB（張量用到 {run['peak_vram_allocated_gb']} GB）")
    print(f"\n轉錄結果：{transcript}（{run['segments']} 個片段）\nmanifest：{manifest_path}\n"
          f"耗時 {run['seconds']} 秒，RTF {run['rtf']}，峰值顯存 {vram}\n"
          f"計分：python -m tools.eval eval --reference <名稱> --transcript {transcript}")
    return 0


def _import_backend() -> None:
    backend = str(REPO_ROOT / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)


def _resolve_model(provider: str, model: str | None):
    from app.provider import registry

    listed = {p.provider: p for p in registry.providers()}
    entry = listed.get(provider.lower())
    if entry is None:
        raise UsageError(f"沒有供應商 {provider}；可以用的有：{'、'.join(listed)}")
    if entry.requires_api_key:
        raise UsageError(f"供應商 {entry.provider} 要 API 金鑰，會把音檔送出這台電腦；"
                         f"這個指令只跑不需要 API 金鑰的供應商，例如 local。")
    models = [m.model for m in entry.models]
    model = model or models[0]
    try:
        capabilities = registry.model_capabilities(entry.provider, model)
    except registry.UnsupportedModelError:
        models += sorted(registry.provider_info(entry.provider).hidden_models)
        raise UsageError(f"模型 {model} 不屬於供應商 {entry.provider}；"
                         f"可以用的有：{'、'.join(models)}") from None
    return entry.provider, model, capabilities


def _run(audio: Path, provider: str, model: str, language: str, speaker_count: str | int,
         transcript: Path, duration: float | None, device: str | None = None) -> dict[str, Any]:
    from app.celery.models import TranscriptionTaskParams
    from app.provider.base import ProgressAndCancel
    from app.services import output_format
    from app.transcription.pipeline import transcribe_audio
    from app.provider.base import LOCAL_QUEUE
    from app.provider.registry import model_capabilities
    from app.runtime import keep_awake
    from app.transcription.local import model_process
    from app.transcription.local.device_menu import CPU_ID

    task_id = f"eval-{uuid.uuid4().hex[:12]}"
    params = TranscriptionTaskParams(
        file_path=str(audio), provider=provider, model=model, api_keys="",
        source_lang=language, speaker_count=speaker_count, original_filename=audio.name,
        client_id="tools.eval", file_uid=task_id, device=device)
    start = time.perf_counter()
    reports: list[tuple[float, str]] = [(0.0, FIRST_STAGE)]
    progress = ProgressAndCancel(
        report=lambda text: reports.append((time.perf_counter() - start, text)),
        cancel_requested=lambda: False)

    error = None
    segments = 0
    local = model_capabilities(provider, model).queue == LOCAL_QUEUE
    release = keep_awake.hold() if local else None
    with model_process.recording() as processes:
        try:
            result = transcribe_audio(params, task_id, audio, progress)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
        else:
            if result.success and result.segments:
                segments = len(result.segments)
                transcript.write_text(output_format.for_result(result).lrc, encoding="utf-8",
                                      newline="")
            else:
                error = result.text or "沒有轉錄出任何片段"
        finally:
            if release is not None:
                release()
    seconds = time.perf_counter() - start
    on_the_gpu = device != CPU_ID
    run: dict[str, Any] = {
        "success": error is None,
        "error": error,
        "segments": segments,
        "seconds": round(seconds, 3),
        "rtf": round(seconds / duration, 4) if duration else None,
        "peak_vram_gb": _peak_vram_gb() if on_the_gpu else None,
        "peak_vram_allocated_gb": _peak_vram_gb("max_memory_allocated") if on_the_gpu else None,
        "stages": _stages(reports, end=seconds),
    }
    if processes:
        run["processes"] = processes
    return run


def _stages(reports: list[tuple[float, str]], end: float) -> list[dict[str, Any]]:
    stages: list[dict[str, Any]] = []
    for (at, text), (until, _) in zip(reports, [*reports[1:], (end, "")], strict=True):
        name = _COUNTER.sub("#", text)
        if stages and stages[-1]["stage"] == name:
            stages[-1]["seconds"] += until - at
        else:
            stages.append({"stage": name, "seconds": until - at})
    for stage in stages:
        stage["seconds"] = round(stage["seconds"], 3)
    return stages


def _peak_vram_gb(stat: str = "max_memory_reserved") -> float | None:
    torch = sys.modules.get("torch")
    if torch is None:
        return None
    try:
        if torch.cuda.is_available() is not True:
            return None
        return round(getattr(torch.cuda, stat)() / 1024 ** 3, 2)
    except Exception:
        return None


def _dirty() -> bool | None:
    status = _git("status", "--porcelain", cwd=REPO_ROOT)
    return None if status is None else bool(status)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()
