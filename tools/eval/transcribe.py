"""``python -m tools.eval transcribe``：跑正式的轉錄路徑，輸出轉錄結果（LRC）與 manifest。

和 eval、selftest 不同，這條指令會讀音檔、用顯卡或 CPU（``--device``，和轉錄頁的裝置選單同一個選項，#406）：直接呼叫轉錄任務用的
``app.transcription.pipeline.transcribe_audio``（去靜音、分段轉錄、所選的供應商轉接器），
不經 API、任務佇列與資料庫，所以不必啟動 Docker 或前端。設定和應用程式讀同一份。

不做簡轉繁與台灣用詞替換（#242）：寫出的是引擎寫的轉錄結果，錯字率只量辨識。應用程式完成任務時
也照引擎寫的存（#395 拿掉了 OpenCC 的繁體輸出）。

只跑不需要 API 金鑰的供應商（本機），音檔不離開這台電腦。manifest 只記數字與環境
（commit、套件版本、用的裝置、模型權重的 revision、設定、耗時），不記任何轉錄文字，可以貼進 PR；
轉錄結果的 LRC 交給 ``python -m tools.eval eval`` 計分。

用 CPU 時 MOSS 與強制對齊各在獨立的行程裡跑（#408），``run.processes`` 照結束的順序記每個行程：``name``（MOSS 或
強制對齊）、``succeeded``、``seconds``、``threads``（子行程裡 torch 實際開的執行緒數），以及記憶體峰值：

- ``peak_private_working_set_gb``：私人工作集（工作管理員「記憶體（私人工作集）」那一欄，只有這個行程用的實體
  記憶體），每 0.2 秒取樣一次的最大值；#404 的記憶體門檻照它算。較舊的 Windows 讀不到時是 null。
- ``peak_working_set_gb``：工作集，作業系統記的確切峰值，含映射進來的模型檔，比私人工作集多。
- ``peak_commit_gb``：認可大小，作業系統記的確切峰值，行程要過的記憶體（實體記憶體加分頁檔）。

GB 是 2^30 位元組。用顯卡時沒有 ``processes``，照舊記峰值顯存。
"""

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
"""開始時記下的階段：轉錄任務在第一則進度訊息之前建立供應商轉接器，本機轉接器在這裡確認權重。"""

_COUNTER = re.compile(r"(?<![A-Za-z])\d+(?:\.\d+)?")
"""進度訊息裡的計數（「MOSS 轉錄中 3/38 分鐘...」），換成 # 後同一個階段的訊息才併得起來；
接在英文字母後面的是模型名稱（「Qwen3-ForcedAligner」），不換。"""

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
    # 選 CPU 時不必停掉其他用顯卡的工作，也不必藏起其他顯卡（#406）
    if capabilities.queue == LOCAL_QUEUE and args.device != CPU_ID:
        # 只留一張顯卡：沒選時是第一張；--device 選了一張（GPU-<UUID>）時是那一張，CUDA 認得這個寫法（#407）。留下的那張在
        # 這個行程裡是 torch 的 0 號，峰值顯存（_peak_vram_gb）讀目前的裝置就是它。使用者自己設了照用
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
    # 應用程式的暫存上傳區由 API 模組在 import 時建立，這個指令不經 API。少了它，WAV 以外的
    # 音檔轉不成 WAV，去靜音會悄悄退回送原音檔，結果就和應用程式不同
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
    """``app`` 在 backend/ 底下；從 repo 根目錄執行時它不在 import 路徑上。"""
    backend = str(REPO_ROOT / "backend")
    if backend not in sys.path:
        sys.path.insert(0, backend)


def _resolve_model(provider: str, model: str | None):
    """驗證供應商與模型，回傳供應商清單上的名稱、模型（沒指定時是預設模型）與模型能力。

    畫面上不列出的模型（例如本機的 moss-qwen3-asr，#20）照樣可以評測。
    """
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
    """轉錄一次，成功時寫出 LRC；回傳 manifest 的 run 區塊。``speaker_count`` 是說話者人數（``"auto"`` 或
    1 到 8），``duration`` 是音檔長度（秒），算 RTF 用；``device`` 是 --device（None 是照偵測的結果）。"""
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
    # 用本機的模型轉錄時不讓電腦自動睡眠，規則和應用程式的任務相同（#411）：在 CPU 上轉完評測集要好幾小時
    local = model_capabilities(provider, model).queue == LOCAL_QUEUE
    release = keep_awake.hold() if local else None
    # 用 CPU 時 MOSS 與強制對齊各在獨立的行程裡跑（#408）：每個行程結束時記一筆
    with model_process.recording() as processes:
        try:
            result = transcribe_audio(params, task_id, audio, progress)
        except Exception as e:
            error = f"{type(e).__name__}: {e}"
        else:
            if result.success and result.segments:
                segments = len(result.segments)
                # newline=""：和應用程式下載的 LRC 一樣只用 LF，Windows 上也不換成 CRLF
                transcript.write_text(output_format.for_result(result).lrc, encoding="utf-8",
                                      newline="")
            else:
                error = result.text or "沒有轉錄出任何片段"
        finally:
            if release is not None:
                release()
    seconds = time.perf_counter() - start
    # 選 CPU 時沒有用到顯卡：PyTorch 照樣看得到顯卡，問了只會拿到 0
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
        # 沒有起跑模型的行程時（用顯卡、雲端的模型）不加，manifest 和以前一樣
        run["processes"] = processes
    return run


def _stages(reports: list[tuple[float, str]], end: float) -> list[dict[str, Any]]:
    """依進度訊息把整段耗時切成各階段：每則訊息到下一則（最後一則到 ``end``）算它的階段。

    ``reports`` 是（從開始算起的秒數，進度訊息），第一筆是開始時的 :data:`FIRST_STAGE`。階段的
    名稱就是進度訊息，訊息裡的計數換成 #，連續的同一個階段併成一筆。
    """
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
    """這次轉錄 PyTorch 向顯卡要過的最大顯存（``max_memory_reserved``，不含 CUDA 本身佔用的部分）；
    沒有用到顯卡時是 None。

    ``stat`` 給 ``max_memory_allocated`` 時是張量實際用到的最大顯存：比保留的少很多時，差的是配置器
    留著沒用的顯存（#326）。
    """
    torch = sys.modules.get("torch")
    if torch is None:
        return None
    try:
        # is True：測試環境裡 torch 是 mock，回傳的不是 bool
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
