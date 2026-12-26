"""散布 bin\\ffmpeg.exe 與 bin\\ffprobe.exe 時，要在同一個地方提供和它們完全對應的原始碼（GPLv3 §6(d)，
LGPLv3 引用它）。

不下載 GitHub 產生的 archive 再釘它的 SHA-256：GitHub 只保證同一個 commit 的 archive 檔案內容不變，
壓縮後的位元組可能不同
（https://docs.github.com/repositories/working-with-files/using-files/downloading-source-code-archives）。
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_SCRIPT = ROOT / "build_release.ps1"
CACHE_DIR = ROOT / "build" / "cache"
LICENSES = ROOT / "tools" / "portable" / "licenses" / "ffmpeg"
NOTICES = ROOT / "tools" / "portable" / "THIRD_PARTY_NOTICES.txt"

FFMPEG_REPO = "https://github.com/FFmpeg/FFmpeg.git"
BTBN_REPO = "https://github.com/BtbN/FFmpeg-Builds.git"

COMMIT = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
CONFIGURE = re.compile(rb"--prefix=[\x20-\x7e]+")
LIBRARY_LICENSE = re.compile(rb"(lib\w+) license: ([\x20-\x7e]+)")
EXPECTED_LICENSE = "LGPL version 3 or later"


@dataclass(frozen=True)
class Pins:
    tag: str
    build: str
    asset: str
    url: str
    sha256: str
    ffmpeg_commit: str
    btbn_commit: str

    @property
    def ffmpeg_archive(self) -> str:
        return f"FFmpeg-{self.ffmpeg_commit}.tar.gz"

    @property
    def btbn_archive(self) -> str:
        return f"FFmpeg-Builds-{self.btbn_commit}.tar.gz"

    @property
    def release_assets(self) -> tuple[str, ...]:
        return (self.asset, self.ffmpeg_archive, self.btbn_archive, "SHA256SUMS")


def pins(script: str) -> Pins:
    raw = dict(re.findall(r'^\$(\w+) = "([^"]*)"', script, re.M))

    def value(name: str) -> str:
        if name not in raw:
            raise ValueError(f"build_release.ps1 裡找不到 ${name}")
        return re.sub(r"\$(\w+)", lambda m: value(m.group(1)), raw[name])

    found = Pins(tag=value("FfmpegTag"), build=value("FfmpegBuild"), asset=value("FfmpegAsset"),
                 url=value("FfmpegUrl"), sha256=value("FfmpegSha256"),
                 ffmpeg_commit=value("FfmpegCommit"), btbn_commit=value("BtbnCommit"))
    for name, commit in (("FfmpegCommit", found.ffmpeg_commit), ("BtbnCommit", found.btbn_commit)):
        if not COMMIT.fullmatch(commit):
            raise ValueError(f"${name} 要寫完整的 40 碼 commit：{commit}")
    if not SHA256.fullmatch(found.sha256):
        raise ValueError(f"$FfmpegSha256 不是 SHA-256：{found.sha256}")
    described = re.search(r"-g([0-9a-f]{7,40})$", found.build)
    if not described or not found.ffmpeg_commit.startswith(described.group(1)):
        raise ValueError(f"$FfmpegCommit（{found.ffmpeg_commit}）和 $FfmpegBuild（{found.build}）"
                         "的 commit 對不上")
    return found


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def download_verified(url: str, dest: Path, sha256: str, cache_dir: Path | None = CACHE_DIR) -> Path:
    cached = cache_dir / dest.name if cache_dir else None
    if cached and cached.is_file() and sha256_of(cached) == sha256:
        shutil.copyfile(cached, dest)
        return dest
    part = dest.with_name(dest.name + ".part")
    print(f"下載 {url}", flush=True)
    with urllib.request.urlopen(url, timeout=60) as response, part.open("wb") as f:
        shutil.copyfileobj(response, f, 1 << 20)
    actual = sha256_of(part)
    if actual != sha256:
        part.unlink()
        raise ValueError(f"{dest.name} 的 SHA-256 不符：預期 {sha256}，實際 {actual}（{url}）")
    part.replace(dest)
    return dest


def _git(*args: str, cwd: Path | None = None) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                            encoding="utf-8", errors="replace")
    if result.returncode != 0:
        raise ValueError(f"git {' '.join(args)} 失敗：{result.stderr.strip()}")
    return result.stdout


class SourceCheckout:
    def __init__(self, repo_url: str, commit: str, workdir: Path):
        self.commit = commit
        self.dir = workdir
        _git("init", "-q", str(workdir))
        _git("fetch", "-q", "--depth", "1", repo_url, commit, cwd=workdir)
        fetched = _git("rev-parse", "FETCH_HEAD^{commit}", cwd=workdir).strip()
        if fetched != commit:
            raise ValueError(f"從 {repo_url} 抓到的是 {fetched}，不是釘的 {commit}")

    def read(self, path: str) -> bytes:
        result = subprocess.run(["git", "show", f"{self.commit}:{path}"], cwd=self.dir,
                                capture_output=True)
        if result.returncode != 0:
            raise ValueError(f"{self.commit} 裡沒有 {path}")
        return result.stdout

    def archive(self, dest: Path) -> Path:
        """Windows 的 Git 預設 core.autocrlf=true，git archive 會把文字檔換成 CRLF，附件裡的 shell 腳本就不能執行"""
        prefix = dest.name.removesuffix(".tar.gz")
        _git("-c", "core.autocrlf=false", "-c", "core.eol=lf",
             "archive", "--format=tar.gz", f"--prefix={prefix}/", "-o", str(dest), self.commit,
             cwd=self.dir)
        return dest


def _same_text(a: bytes, b: bytes) -> bool:
    return a.replace(b"\r\n", b"\n") == b.replace(b"\r\n", b"\n")


def license_problems(build_zip: Path, source: SourceCheckout, licenses: Path = LICENSES) -> list[str]:
    problems = []
    lgpl = source.read("COPYING.LGPLv3")
    gpl = source.read("COPYING.GPLv3")
    for committed, upstream, name in ((licenses / "COPYING.LGPLv3.txt", lgpl, "COPYING.LGPLv3"),
                                      (licenses / "COPYING.GPLv3.txt", gpl, "COPYING.GPLv3")):
        if not committed.is_file():
            problems.append(f"缺少 {committed}")
        elif not _same_text(committed.read_bytes(), upstream):
            problems.append(f"{committed} 和 FFmpeg {source.commit} 的 {name} 不同")
    with zipfile.ZipFile(build_zip) as archive:
        names = [n for n in archive.namelist() if n.count("/") == 1 and n.endswith("/LICENSE.txt")]
        if len(names) != 1:
            problems.append(f"{build_zip.name} 裡找不到最上層資料夾的 LICENSE.txt")
        elif not _same_text(archive.read(names[0]), lgpl):
            problems.append(f"{build_zip.name} 的 LICENSE.txt 不是 FFmpeg 的 COPYING.LGPLv3："
                            "這不是 LGPL build？")
    return problems


def build_info(exe: bytes) -> tuple[str | None, dict[str, str]]:
    configure = CONFIGURE.search(exe)
    libraries = {m.group(1).decode(): m.group(2).decode() for m in LIBRARY_LICENSE.finditer(exe)}
    return (configure.group(0).decode() if configure else None), libraries


def notices_configure(notices: str) -> str | None:
    match = re.search(r"^\s*(--prefix=.*?)(?:\n\s*\n)", notices, re.M | re.S)
    return " ".join(match.group(1).split()) if match else None


def binary_problems(build_zip: Path, notices: str) -> list[str]:
    problems = []
    written = notices_configure(notices)
    if written is None:
        problems.append("THIRD_PARTY_NOTICES.txt 裡找不到 configure 參數（--prefix= 開頭的那幾行）")
    with zipfile.ZipFile(build_zip) as archive:
        for exe in ("ffmpeg.exe", "ffprobe.exe"):
            names = [n for n in archive.namelist() if n.endswith(f"/bin/{exe}")]
            if len(names) != 1:
                problems.append(f"{build_zip.name} 裡找不到 bin/{exe}")
                continue
            configure, libraries = build_info(archive.read(names[0]))
            if configure is None:
                problems.append(f"{exe} 裡找不到 configure 參數")
                continue
            flags = configure.split()
            if "--enable-version3" not in flags or {"--enable-gpl", "--enable-nonfree"} & set(flags):
                problems.append(f"{exe} 的 configure 不是 LGPLv3 build：要有 --enable-version3，"
                                "不能有 --enable-gpl 或 --enable-nonfree")
            wrong = {lib: text for lib, text in libraries.items() if text != EXPECTED_LICENSE}
            if not libraries or wrong:
                problems.append(f"{exe} 內嵌的授權不是「{EXPECTED_LICENSE}」：{wrong or '找不到'}")
            if written is not None and " ".join(flags) != written:
                problems.append(f"{exe} 的 configure 參數和 THIRD_PARTY_NOTICES.txt 寫的不同")
    return problems


def tag_problems(repo_url: str, tag: str, commit: str) -> list[str]:
    lines = _git("ls-remote", repo_url, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}").splitlines()
    refs = dict(reversed(line.split("\t", 1)) for line in lines if "\t" in line)
    target = refs.get(f"refs/tags/{tag}^{{}}") or refs.get(f"refs/tags/{tag}")
    if target is None:
        print(f"{repo_url} 已經沒有 tag {tag}（BtbN 只保留月底版兩年），略過 tag 的檢查")
        return []
    return [] if target == commit else [f"BtbN 的 tag {tag} 指向 {target}，不是釘的 {commit}"]


def write_sums(outdir: Path, names: Sequence[str]) -> Path:
    sums = outdir / "SHA256SUMS"
    lines = [f"{sha256_of(outdir / name)}  {name}\n" for name in names]
    with sums.open("w", encoding="ascii", newline="\n") as f:
        f.writelines(lines)
    return sums


def fetch(outdir: Path, script: str, *, ffmpeg_repo: str = FFMPEG_REPO, btbn_repo: str = BTBN_REPO,
          cache_dir: Path | None = CACHE_DIR, notices: str | None = None,
          licenses: Path = LICENSES) -> list[Path]:
    found = pins(script)
    outdir = outdir.resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    build_zip = download_verified(found.url, outdir / found.asset, found.sha256, cache_dir)

    problems = tag_problems(btbn_repo, found.tag, found.btbn_commit)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        print(f"抓取 FFmpeg {found.ffmpeg_commit}", flush=True)
        ffmpeg = SourceCheckout(ffmpeg_repo, found.ffmpeg_commit, Path(tmp) / "ffmpeg")
        problems += license_problems(build_zip, ffmpeg, licenses)
        problems += binary_problems(build_zip, NOTICES.read_text(encoding="utf-8")
                                    if notices is None else notices)
        if problems:
            raise ValueError("\n".join(problems))
        ffmpeg.archive(outdir / found.ffmpeg_archive)
        print(f"抓取 BtbN/FFmpeg-Builds {found.btbn_commit}", flush=True)
        btbn = SourceCheckout(btbn_repo, found.btbn_commit, Path(tmp) / "btbn")
        btbn.archive(outdir / found.btbn_archive)

    files = list(found.release_assets[:-1])
    write_sums(outdir, files)
    return [outdir / name for name in found.release_assets]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="tools/ffmpeg_sources.py",
        description="準備隨包 FFmpeg 的原始碼與 build 原檔（GitHub Release 的附件），並驗證。")
    commands = parser.add_subparsers(dest="command", required=True)
    fetch_parser = commands.add_parser("fetch", help="下載、驗證並產生附件與 SHA256SUMS")
    fetch_parser.add_argument("outdir", type=Path, help="放附件的資料夾，例如 build/release-assets")
    args = parser.parse_args(argv)

    try:
        assets = fetch(args.outdir, BUILD_SCRIPT.read_text(encoding="utf-8-sig"))
    except ValueError as e:
        print(f"失敗：{e}", file=sys.stderr)
        return 1
    print(f"附件（{args.outdir}）：")
    for path in assets:
        print(f"  {path.stat().st_size:>12}  {path.name}")
    print((args.outdir / "SHA256SUMS").read_text(encoding="ascii"), end="")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.stderr.reconfigure(errors="backslashreplace")
    sys.exit(main())
