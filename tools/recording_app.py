"""錄影比對（frontend/recordings/）用的 app：免安裝模式，供應商換成測試用的假供應商。

容器裡沒有顯卡、也沒有 Gemini 金鑰，真的轉錄跑不完；假供應商（tests/support/fake_provider.py）照劇本
回固定的片段，其他（上傳、WebSocket、任務、資料庫、校正）都是真的 app。

--repo 可以指向另一份 checkout（例如 git worktree 取出的 main）：import 的 backend 與 tests/support
都是那一份的，前端服務 --static 指定的建置結果（預設是它的 frontend/dist），所以改前、改後各是自己那一版的 app。

資料只寫進 --data 指定的空資料夾，不碰使用者的資料（免安裝版的 data/、Docker 的 Postgres）。

用法：python tools/recording_app.py --repo <checkout> --port <埠> --data <空的暫存資料夾>
                                    [--static <建置好的前端>] [--transcript <JSON>]

--transcript 的 JSON（都可以省略）：
    {"lines": [[起, 迄, 說話者編號, "文字"], ...],
     "speaker_probs": {"S0": {"S0": 0.6, "S1": 0.4}},
     "seconds": 12}
lines 是每次轉錄回的片段（時間以秒計，說話者編號是整數）；speaker_probs 是說話者機率（#388），
照說話者編號附在片段上，舊版的假供應商沒有這個功能時略過；seconds 是每次轉錄花幾秒，預設是 0（馬上轉完），
要錄「一個在轉、其他在排隊」時用。預設的片段在 20 秒內結束：錄影工具送的測試音檔至少 30 秒，改長預設時
兩邊要一起改。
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

# 預設的轉錄結果：兩位說話者的中文會議，8 句、約 20 秒，校正頁與結果頁都有東西可看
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

# 假供應商每轉錄一次用掉劇本的一步：一次錄影最多轉錄幾次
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
    """只接受不存在或空的資料夾：指錯成使用者的資料夾時不啟動，以免動到真的資料。"""
    if path.exists() and (not path.is_dir() or any(path.iterdir())):
        raise SystemExit(f"--data 要是不存在或空的資料夾，以免動到真的資料：{path}")


def configure_environment(environ: MutableMapping[str, str], data: Path, static: Path) -> None:
    """app 的設定在 import 的時候讀環境變數，要在 import 之前設好。

    免安裝模式只讀資料夾裡的 .env，資料夾是空的，不會讀到開發者自己的設定；DATABASE_URL 會蓋掉
    免安裝模式的 SQLite（可能指著開發者的 Postgres），一定拿掉。
    """
    environ["APP_MODE"] = "standalone"
    environ["AIT_DATA_DIR"] = str(data)
    environ["AIT_STATIC_DIR"] = str(static)
    environ.pop("DATABASE_URL", None)


def load_transcript(path: Path | None) -> Transcript:
    """讀 --transcript 的 JSON；沒給時是預設的兩人會議。"""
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
        """每次轉錄花 transcript.seconds 秒，使用者取消時不等。"""

        def transcribe(self, audio_path, request, progress):
            done_at = time.monotonic() + transcript.seconds
            while time.monotonic() < done_at and not progress.cancel_requested():
                time.sleep(0.05)
            return super().transcribe(audio_path, request, progress)

    fake = Provider([transcript.lines] * SCRIPT_STEPS)
    # 不去靜音：容器沒有 silero_vad，兩邊也才一致
    fake.model_capabilities = dataclasses.replace(fake_provider.CAPABILITIES, remove_silence=False)
    if transcript.speaker_probs and hasattr(fake, "speaker_probs"):
        fake.speaker_probs = transcript.speaker_probs
    registry.register("fake", fake)

    import uvicorn
    from main import app

    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
