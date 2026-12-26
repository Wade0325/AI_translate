"""--transcript 的 JSON（都可以省略）：
    {"lines": [[起, 迄, 說話者編號, "文字"], ...],
     "speaker_probs": {"S0": {"S0": 0.6, "S1": 0.4}},
     "seconds": 12}
lines 是每次轉錄回的片段（時間以秒計，說話者編號是整數）；speaker_probs 是說話者機率，
照說話者編號附在片段上；seconds 是每次轉錄花幾秒，預設是 0。
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
import time
from collections.abc import MutableMapping, Sequence
from pathlib import Path

DEFAULT_LINES: list[tuple[float, float, int, str]] = [
    (0.5, 2.8, 0, "大家早安，我們開始今天的進度會議。"),
    (3.0, 5.2, 1, "好，我先報告前端的部分。"),
    (5.4, 8.0, 1, "校正頁上週已經可以播放了。"),
    (8.3, 10.6, 0, "那說話者的名稱可以改嗎？"),
    (10.8, 13.1, 1, "可以，每個任務自己取名字。"),
    (13.4, 15.5, 0, "很好，下一步是匯出字幕。"),
    (15.8, 17.9, 1, "我這週會把 SRT 做完。"),
    (18.2, 19.8, 0, "謝謝，今天就到這裡。"),
]

SCRIPT_STEPS = 500


@dataclasses.dataclass(frozen=True)
class Transcript:
    lines: list[tuple[float, float, int, str]]
    speaker_probs: dict[str, dict[str, float]]
    seconds: float = 0


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="錄影比對用的 app（免安裝模式＋假供應商）")
    parser.add_argument("--repo", required=True, help="要啟動的 checkout（repo 根目錄）")
    parser.add_argument("--port", required=True, type=int, help="只綁 127.0.0.1 的埠")
    parser.add_argument("--data", required=True, help="空的暫存資料夾，app 的資料只寫在這裡")
    parser.add_argument("--static", help="建置好的前端（vite build 的輸出）；預設是 <repo>/frontend/dist")
    parser.add_argument("--transcript", help="假供應商回的轉錄結果（JSON，見檔案開頭的說明）")
    return parser.parse_args(argv)


def check_data_dir(path: Path) -> None:
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise SystemExit(f"--data 要是不存在或空的資料夾，以免動到真的資料：{path}")


def configure_environment(environ: MutableMapping[str, str], data: Path, static: Path) -> None:
    environ["APP_MODE"] = "standalone"
    environ["AIT_DATA_DIR"] = str(data)
    environ["AIT_STATIC_DIR"] = str(static)
    environ.pop("DATABASE_URL", None)


def load_transcript(path: Path | None) -> Transcript:
    if path is None:
        return Transcript(list(DEFAULT_LINES), {})
    data = json.loads(path.read_text(encoding="utf-8"))
    lines = [(float(start), float(end), int(speaker), str(text))
             for start, end, speaker, text in data.get("lines") or DEFAULT_LINES]
    probs = {str(label): {str(k): float(v) for k, v in row.items()}
             for label, row in (data.get("speaker_probs") or {}).items()}
    return Transcript(lines, probs, float(data.get("seconds") or 0))


def main(argv: Sequence[str] | None = None) -> None:
    args = parse_args(argv)
    repo = Path(args.repo).resolve()
    data = Path(args.data).resolve()
    static = Path(args.static).resolve() if args.static else repo / "frontend" / "dist"
    check_data_dir(data)
    data.mkdir(parents=True, exist_ok=True)
    transcript = load_transcript(Path(args.transcript) if args.transcript else None)

    configure_environment(os.environ, data, static)
    sys.path[:0] = [str(repo / "backend"), str(repo)]
    os.chdir(repo / "backend")

    from app.provider import registry
    from tests.support import fake_provider

    class Provider(fake_provider.FakeProvider):
        def transcribe(self, audio_path, request, progress):
            done_at = time.monotonic() + transcript.seconds
            while time.monotonic() < done_at and not progress.cancel_requested():
                time.sleep(0.05)
            return super().transcribe(audio_path, request, progress)

    fake = Provider([transcript.lines] * SCRIPT_STEPS)
    fake.model_capabilities = dataclasses.replace(fake_provider.CAPABILITIES, remove_silence=False)
    if transcript.speaker_probs and hasattr(fake, "speaker_probs"):
        fake.speaker_probs = transcript.speaker_probs
    registry.register("fake", fake)

    import uvicorn
    from main import app

    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
