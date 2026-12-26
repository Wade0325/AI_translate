import random
import sys
from pathlib import Path

sys.modules["torch"] = None
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "backend"))
sys.stdout.reconfigure(encoding="utf-8")

from transformers.models.qwen3_asr.processing_qwen3_asr import Qwen3ASRProcessor  # noqa: E402

from app.transcription.local import asr  # noqa: E402
from app.services import output_format  # noqa: E402
from app.services.transcription.models import TranscriptionTaskResult  # noqa: E402

POOLS = [
    "今日本当天気時程預算先定再談人来食待々〆ヶ",
    "おはようございますそうなのラーメンカタカナｶﾞﾝﾊﾞﾚ",
    "abcXYZ0123456789０１２３'’",
    "。．！？!?…、，,",
    " 　\t ",
    "「」『』（）()[]【】♡♪～~ー―-・：:;＊*#＃@＠%％&＆\"“”",
    "😀🎵𠀋𪚲゙́",
]
WORD_SECONDS = 0.08
"""對齊器的時間一格 80 毫秒"""


def stored_words(text: str) -> list[str]:
    return Qwen3ASRProcessor.split_words_for_alignment(None, asr._insert_align_breaks(text), None)


def first_line(text: str, words: list[str]) -> str:
    segment = {"start": 0.0, "end": WORD_SECONDS * (len(words) + 2), "speaker": "S0",
               "text": text,
               "words": [{"text": word, "start": WORD_SECONDS * (i + 1),
                          "end": WORD_SECONDS * (i + 2)} for i, word in enumerate(words)]}
    lrc = output_format.for_result(TranscriptionTaskResult(success=True, segments=[segment])).lrc
    return lrc.split("\n")[0]


def main() -> int:
    rng = random.Random(109)
    mismatches = []
    checked = 0
    while checked < 2000:
        text = "".join(rng.choice(rng.choice(POOLS)) for _ in range(rng.randint(1, 40))).strip()
        words = stored_words(text)
        if not words:
            continue
        checked += 1
        line = first_line(text, words)
        if not line.startswith("[00:00.08]"):
            mismatches.append((text, words, line))
    for text, words, line in mismatches[:5]:
        print(f"文字 {text!r}\n  對齊器的詞 {words!r}\n  第一行 {line!r}")
    print(f"{len(mismatches)} / {checked} 個片段沒用上逐字時間")
    return 1 if mismatches else 0


if __name__ == "__main__":
    sys.exit(main())
