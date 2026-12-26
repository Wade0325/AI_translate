import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SHA256 = re.compile(r"[0-9a-f]{64}")


def _script() -> str:
    return (ROOT / "build_release.ps1").read_text(encoding="utf-8-sig")


def _release_variable(name: str) -> str:
    found = re.findall(rf'^\${name} = "([^"]*)"', _script(), re.M)
    assert len(found) == 1, f"build_release.ps1 的 ${name} 應該剛好一個：{found}"
    return found[0]


def test_uv_is_the_version_ci_uses():
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    found = re.findall(r"pip install uv==(\S+)$", text, re.M)
    assert len(found) == 1, f"ci.yml 安裝 uv 的地方應該剛好一個：{found}"
    assert _release_variable("UvVersion") == found[0]


def test_uv_downloads_the_pinned_release_and_checks_its_hash():
    assert re.fullmatch(r"\d+\.\d+\.\d+", _release_variable("UvVersion"))
    assert _release_variable("UvAsset") == "uv-x86_64-pc-windows-msvc.zip"
    assert _release_variable("UvUrl") == (
        "https://github.com/astral-sh/uv/releases/download/$UvVersion/$UvAsset")
    assert SHA256.fullmatch(_release_variable("UvSha256"))


def test_python_embed_downloads_the_pinned_release_and_checks_its_hash():
    version = _release_variable("PythonEmbedVersion")
    assert re.fullmatch(r"3\.11\.\d+", version)
    assert "python311._pth" in _script()
    assert _release_variable("PythonEmbedAsset") == "python-$PythonEmbedVersion-embed-amd64.zip"
    assert _release_variable("PythonEmbedUrl") == (
        "https://www.python.org/ftp/python/$PythonEmbedVersion/$PythonEmbedAsset")
    assert SHA256.fullmatch(_release_variable("PythonEmbedSha256"))


def test_every_download_is_verified_against_its_own_hash():
    script = _script()
    urls = set(re.findall(r'^\$(\w+)Url = "https://', script, re.M))
    assert urls == {"PythonEmbed", "Uv", "Ffmpeg"}

    calls = re.findall(r"Get-Verified \$(\w+)Url \S+ \$(\w+)Sha256$", script, re.M)
    assert sorted(url for url, _ in calls) == sorted(urls)
    assert all(url == sha for url, sha in calls), calls

    code = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    downloads = [line for line in code if re.search(r"Invoke-WebRequest|Start-BitsTransfer|curl|wget", line)]
    assert downloads == ["    Invoke-WebRequest -Uri $url -OutFile $part -UseBasicParsing"]
    assert not [line for line in code if "/latest" in line]
