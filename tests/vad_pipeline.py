from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.config import get_settings          # noqa: E402
from app.transcription.silence_removal import worth_removing     # noqa: E402
from app.transcription.silence_removal.preprocess import remove_silence  # noqa: E402
from app.transcription.vad.service import get_vad_service        # noqa: E402
from app.transcription.audio import convert_to_wav  # noqa: E402
from app.utils.audio import AUDIO_MIME_MAP, get_audio_duration  # noqa: E402

INPUT_DIR = REPO_ROOT / "tests" / "audio_input"
OUTPUT_DIR = REPO_ROOT / "tests" / "audio_output"

FFMPEG_NOISE_DB = "-45dB"
FFMPEG_MIN_SILENCE = 0.9
FFMPEG_MERGE_GAP = 0.7
FFMPEG_MAX_SEG = 15.0
FFMPEG_MIN_VOICE = 0.3


def to_minutes(seconds: float) -> str:
    minutes = int(seconds // 60)
    remainder = seconds - minutes * 60
    return f"{minutes}:{remainder:05.2f}"


def _collect_inputs(names: list[str]) -> list[Path]:
    if names:
        files = []
        for name in names:
            path = INPUT_DIR / name
            if not path.exists():
                print(f"[略過] 找不到 {path}")
                continue
            files.append(path)
        return files
    return sorted(
        p for p in INPUT_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in AUDIO_MIME_MAP
    )


def ffmpeg_speech_intervals(path: Path, total_duration: float) -> list[tuple[float, float]]:
    p = subprocess.run(
        ["ffmpeg", "-i", str(path),
         "-af", f"silencedetect=noise={FFMPEG_NOISE_DB}:d={FFMPEG_MIN_SILENCE}",
         "-f", "null", "-"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    log = p.stderr
    starts = [float(x) for x in re.findall(r"silence_start: ([0-9.]+)", log)]
    ends = [float(x) for x in re.findall(r"silence_end: ([0-9.]+)", log)]

    intervals: list[tuple[float, float]] = []
    current = 0.0
    for i in range(len(starts)):
        sil_start = starts[i]
        sil_end = ends[i] if i < len(ends) else total_duration
        if sil_start - current > FFMPEG_MIN_VOICE:
            intervals.append((current, sil_start))
        current = sil_end
    if total_duration - current > FFMPEG_MIN_VOICE:
        intervals.append((current, total_duration))

    merged: list[tuple[float, float]] = []
    for st, en in intervals:
        if merged and st - merged[-1][1] <= FFMPEG_MERGE_GAP and en - merged[-1][0] <= FFMPEG_MAX_SEG:
            merged[-1] = (merged[-1][0], en)
        else:
            merged.append((st, en))

    final: list[tuple[float, float]] = []
    for st, en in merged:
        while (en - st) > FFMPEG_MAX_SEG:
            final.append((st, st + FFMPEG_MAX_SEG))
            st += FFMPEG_MAX_SEG
        if (en - st) > FFMPEG_MIN_VOICE:
            final.append((st, en))
    return final


def run_ffmpeg_extraction(wav_path: Path, work_dir: Path) -> dict:
    data, sr = sf.read(str(wav_path), dtype="float32")
    total_duration = len(data) / sr

    intervals = ffmpeg_speech_intervals(wav_path, total_duration)
    if not intervals:
        return {"success": False, "error": "silencedetect 未找到任何語音區間"}

    pieces = [data[int(st * sr):int(en * sr)] for st, en in intervals]
    speech = np.concatenate([p for p in pieces if len(p)])

    output = work_dir / "speech_only_ffmpeg.wav"
    try:
        sf.write(str(output), speech, sr)
    except (PermissionError, RuntimeError):
        print("  [警告] speech_only_ffmpeg.wav 被其他程式占用（播放器？），保留舊檔，僅更新 JSON")

    (work_dir / "segments_ffmpeg.json").write_text(
        json.dumps(
            [{"start": to_minutes(st), "end": to_minutes(en)} for st, en in intervals],
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    speech_duration = float(sum(en - st for st, en in intervals))
    return {
        "success": True,
        "output": output.name,
        "speech_duration": to_minutes(speech_duration),
        "speech_ratio": round(speech_duration / total_duration, 4) if total_duration else 0.0,
        "segment_count": len(intervals),
        "params": {
            "noise": FFMPEG_NOISE_DB,
            "min_silence": FFMPEG_MIN_SILENCE,
            "merge_gap": FFMPEG_MERGE_GAP,
            "max_seg": FFMPEG_MAX_SEG,
            "min_voice": FFMPEG_MIN_VOICE,
        },
    }


def process_file(input_path: Path, *, include_split: bool, min_silence: float) -> dict:
    settings = get_settings()
    threshold = settings.vad_speech_ratio_skip_threshold
    vad_service = get_vad_service()

    work_dir = OUTPUT_DIR / input_path.stem
    work_dir.mkdir(parents=True, exist_ok=True)

    for stale in ("speech_only.wav", "segments.json"):
        try:
            (work_dir / stale).unlink(missing_ok=True)
        except PermissionError:
            pass

    report: dict = {
        "input": input_path.name,
        "total_duration": to_minutes(get_audio_duration(input_path) or 0.0),
    }
    cleanup: list[Path] = []

    wav_path = convert_to_wav(input_path, work_dir)
    if wav_path is None:
        report["error"] = "ffmpeg 轉 WAV 失敗"
        return report
    if wav_path != input_path:
        cleanup.append(wav_path)

    extraction = remove_silence(wav_path, work_dir)
    cleanup.extend(extraction.cleanup_files)

    if extraction.success and extraction.speech_only_path:
        speech_only = work_dir / "speech_only_vad.wav"
        try:
            extraction.speech_only_path.replace(speech_only)
        except PermissionError:
            print("  [警告] speech_only_vad.wav 被其他程式占用（播放器？），保留舊檔，僅更新 JSON")

        (work_dir / "segments_vad.json").write_text(
            json.dumps(
                [
                    {"start": to_minutes(seg["start"]), "end": to_minutes(seg["end"])}
                    for seg in extraction.segments
                ],
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        report["vad"] = {
            "success": True,
            "output": speech_only.name,
            "speech_duration": to_minutes(extraction.speech_duration),
            "speech_ratio": round(extraction.speech_ratio, 4),
            "segment_count": len(extraction.segments),
            "skip_threshold": threshold,
            "would_use_speech_only": worth_removing(extraction.speech_ratio),
        }
    else:
        report["vad"] = {
            "success": False,
            "error": "無法提取語音片段（可能全段靜音或格式不支援）",
        }

    try:
        report["ffmpeg"] = run_ffmpeg_extraction(wav_path, work_dir)
    except Exception as e:
        report["ffmpeg"] = {"success": False, "error": str(e)}

    if include_split:
        part1, part2, split_point = vad_service.split_audio_on_silence(
            audio_path=str(wav_path),
            output_dir=str(work_dir),
            min_silence_duration=min_silence,
        )
        if part1 and part2 and split_point is not None:
            try:
                Path(part1).replace(work_dir / "part1.wav")
                Path(part2).replace(work_dir / "part2.wav")
            except PermissionError:
                cleanup.extend([Path(part1), Path(part2)])
                print("  [警告] part1/part2 被其他程式占用（播放器？），保留舊檔，僅更新 JSON")
            report["split"] = {
                "success": True,
                "split_point": to_minutes(split_point),
                "part1": "part1.wav",
                "part2": "part2.wav",
            }
        else:
            report["split"] = {"success": False, "error": "找不到合適的靜音分割點"}

    for path in cleanup:
        if path.exists() and path != input_path:
            path.unlink()

    (work_dir / "report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="VAD / ffmpeg 靜音切割獨立測試 pipeline")
    parser.add_argument("files", nargs="*", help="只處理 audio_input 內的指定檔名（預設全部）")
    parser.add_argument("--split", action="store_true", help="同時測試靜音分割（part1/part2）")
    parser.add_argument("--min-silence", type=float, default=1.0,
                        help="分割所需最小靜音秒數（預設 1.0）")
    args = parser.parse_args()

    INPUT_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    inputs = _collect_inputs(args.files)
    if not inputs:
        print(f"tests/audio_input/ 內沒有可處理的音檔（支援: {', '.join(sorted(AUDIO_MIME_MAP))}）")
        return 1

    print(f"共 {len(inputs)} 個檔案，輸出到 {OUTPUT_DIR}\n")
    failed = 0
    for input_path in inputs:
        print(f"=== {input_path.name} ===")
        report = process_file(
            input_path, include_split=args.split, min_silence=args.min_silence
        )

        vad = report.get("vad", {})
        if vad.get("success"):
            decision = "會使用 speech_only" if vad["would_use_speech_only"] \
                else f"語音佔比 >= {vad['skip_threshold']:.0%}，正式流程會直接用原檔"
            print(f"  [VAD]    原始 {report['total_duration']} → "
                  f"純語音 {vad['speech_duration']}"
                  f"（佔比 {vad['speech_ratio']:.1%}，{vad['segment_count']} 段）")
            print(f"           正式流程判定: {decision}")
        else:
            print(f"  [VAD]    失敗: {vad.get('error') or report.get('error')}")

        ff = report.get("ffmpeg", {})
        if ff.get("success"):
            print(f"  [ffmpeg] 純語音 {ff['speech_duration']}"
                  f"（佔比 {ff['speech_ratio']:.1%}，{ff['segment_count']} 段）")
        else:
            print(f"  [ffmpeg] 失敗: {ff.get('error') or report.get('error')}")

        if not vad.get("success") and not ff.get("success"):
            failed += 1

        split = report.get("split")
        if split:
            if split["success"]:
                print(f"  分割點: {split['split_point']} → part1.wav / part2.wav")
            else:
                print(f"  [分割失敗] {split['error']}")
        print(f"  → {OUTPUT_DIR / input_path.stem}\n")

    print("完成。請到 tests/audio_output/ 試聽比較 speech_only_vad.wav 與 speech_only_ffmpeg.wav。")
    return 1 if failed == len(inputs) else 0


if __name__ == "__main__":
    sys.exit(main())
