from __future__ import annotations

import argparse
import os
import sys

from app.transcription.local import weights


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.transcription.local.download_weights", description="下載本機模型的模型權重")
    parser.add_argument(
        "model", nargs="?", choices=[*weights.MODEL_REPOS, "all"],
        help="省略＝預設模型所需；all＝所有本機模型；或指定模型名稱")
    args = parser.parse_args(argv)

    missing = [r for r in weights.download_targets(args.model) if not weights.repo_is_ready(r)]
    print(f"模型權重的位置：{os.environ['HF_HOME']}")
    if not missing:
        print("需要的模型權重都已下載")
        return 0

    print(f"要下載 {len(missing)} 個，約 {weights.size_gb(missing)} GB")
    for i, repo in enumerate(missing, start=1):
        print(f"({i}/{len(missing)}) {repo}")
        try:
            weights.download_snapshot(repo)
        except Exception as e:
            print(f"下載失敗：{type(e).__name__}: {e}", file=sys.stderr)
            print("請確認網路連線與磁碟空間；再執行一次會接著下載", file=sys.stderr)
            return 1
    print("下載完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
