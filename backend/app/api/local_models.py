from __future__ import annotations

import shutil
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Optional

from fastapi import APIRouter, HTTPException, Query

from app.core.config import get_settings
from app.transcription.local import device_menu, weights
from app.transcription.local.provider import vram_notice
from app.utils import power_status
from app.utils.logger import setup_logger

logger = setup_logger(__name__)

router = APIRouter()

_FREE_SPACE_MARGIN_GB = 2.0

# 照 https://huggingface.co/api/models/<repo>/revision/<revision> 的 cardData.license 核對
_MODEL_CARD_LICENSES = {
    weights.MOSS_MODEL_ID: ("704aa4a9c304e8520be88901e0d1960158ef5b15", "apache-2.0"),
    weights.ALIGNER_MODEL_ID: ("c07281df297b9905d24a508279258cccf987a064", "apache-2.0"),
    weights.ASR_MODEL_ID: ("bcd2b5b7f32b480ab5790554cfa8347f246a14f3", "apache-2.0"),
    weights.DIARIZATION_MODEL_ID: ("f22241c2062b3b25272bf117397e03d73381037a", "mit"),
    weights.CAMPPLUS_MODEL_ID: ("e4b6ede7ce16997aff4ae69fbca1f0175e2afede", "apache-2.0"),
}


def _model_card_url(repo_id: str) -> str:
    revision, _ = _MODEL_CARD_LICENSES[repo_id]
    return f"https://huggingface.co/{repo_id}/blob/{revision}/README.md"


@dataclass(frozen=True)
class _DownloadPlan:
    files: tuple[tuple[Path, int], ...]
    blob_dirs: frozenset[Path]
    started_at: float

    @property
    def total_bytes(self) -> int:
        return sum(size for _, size in self.files)

    def downloaded_bytes(self) -> int:
        """huggingface_hub 先把檔案寫進 ``blobs/*.incomplete``，寫完才放進快照。
        暫存檔的命名是 huggingface_hub 的內部做法。
        """
        done = sum(size for path, size in self.files if path.exists())
        partial = 0
        for blobs in self.blob_dirs:
            for temp in blobs.glob("*.incomplete"):
                try:
                    stat = temp.stat()
                except OSError:
                    continue
                if stat.st_mtime >= self.started_at:
                    partial += stat.st_size
        return min(done + partial, self.total_bytes)


def _plan_download(repos: list[str]) -> _DownloadPlan:
    from huggingface_hub import snapshot_download
    # 往前留兩秒：檔案系統記的修改時間可能取自比 time.time() 粗的時鐘（每個時鐘週期才更新），緊接著建立的暫存檔，
    # 時間可能比這裡早幾毫秒
    started_at = time.time() - 2
    files, blob_dirs = [], set()
    for repo in repos:
        for info in snapshot_download(repo, revision=weights.REPO_REVISIONS.get(repo), dry_run=True):
            path = Path(info.local_path)
            files.append((path, info.file_size))
            blob_dirs.add(path.parents[len(PurePosixPath(info.filename).parts) + 1] / "blobs")
    return _DownloadPlan(tuple(files), frozenset(blob_dirs), started_at)


_lock = threading.Lock()
_state = {
    "state": "idle",
    "target": None,
    "repo_index": 0,
    "repo_count": len(weights.REQUIRED_REPOS),
    "current_repo": None,
    "downloaded_bytes": None,
    "total_bytes": None,
    "error": None,
}
_plan: _DownloadPlan | None = None


def _download_worker(repos: list[str]):
    global _plan
    try:
        plan = _plan_download(repos)
        with _lock:
            _plan = plan
            _state.update(total_bytes=plan.total_bytes, downloaded_bytes=0)
        total = len(repos)
        for idx, repo in enumerate(repos, start=1):
            with _lock:
                _state.update(repo_index=idx, repo_count=total, current_repo=repo)
            logger.info(f"下載本機模型權重 ({idx}/{total}): {repo}")
            weights.download_snapshot(repo)
        with _lock:
            _state.update(state="completed", current_repo=None, downloaded_bytes=plan.total_bytes)
        logger.info("本機模型權重下載完成")
    except Exception as e:
        logger.error(f"本機模型權重下載失敗: {type(e).__name__}: {e}")
        with _lock:
            _state.update(state="failed", error="請確認網路連線與磁碟空間，一直失敗的話請回報問題")


def _download_status() -> dict:
    with _lock:
        plan = _plan if _state["state"] == "downloading" else None
    if plan is not None:
        downloaded = plan.downloaded_bytes()
        with _lock:
            if _state["state"] == "downloading" and _plan is plan:
                _state["downloaded_bytes"] = max(_state["downloaded_bytes"] or 0, downloaded)
    with _lock:
        return dict(_state)


def _target_repos(model: Optional[str]) -> tuple[str, ...]:
    try:
        return weights.download_targets(model)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"不支援的本機模型: {model}") from None


def _devices(model: Optional[str], menu: device_menu.DeviceMenu) -> dict:
    """畫面照 ``id`` 記住使用者選的裝置，選的用不了時改回 ``default_device``；``vram_notice`` 只提示、不擋。"""
    return {
        "devices": [{
            "id": option.id,
            "kind": option.kind,
            "label": option.label,
            "available": option.available,
            "unavailable_reason": option.problem,
            "vram_notice": (vram_notice(model, option.gpu) if option.gpu is not None and option.available
                            else None),
        } for option in menu.options],
        "default_device": menu.default.id if menu.default is not None else None,
    }


@router.get("/local-models/status")
def local_models_status():
    """裝置與權重狀態；下載進行中時同時回報進度。

    ``all_downloaded`` 只看預設模型所需的權重；選用權重以 ``required: false`` 標示。每個權重附上
    Hugging Face 模型卡寫的授權（``license``，照原文）與模型卡的網址（``model_card_url``）。
    裝置選單見 :func:`_devices`；``local_problem`` 是顯卡和 CPU 都用不了時本機不能轉錄的原因與下一步，
    可以直接顯示給使用者。
    """
    menu = device_menu.detect(None)
    models = [
        {
            "repo_id": repo,
            "downloaded": weights.repo_is_ready(repo),
            "required": repo in weights.REQUIRED_REPOS,
            "used_by": [m for m, repos in weights.MODEL_REPOS.items() if repo in repos],
            "license": _MODEL_CARD_LICENSES[repo][1],
            "model_card_url": _model_card_url(repo),
        }
        for repo in weights.ALL_REPOS
    ]
    download = _download_status()
    return {
        "standalone": get_settings().is_standalone,
        **_devices(None, menu),
        "local_problem": str(menu.problem) if menu.problem is not None else None,
        "hf_home": get_settings().hf_home,
        "default_model": weights.DEFAULT_LOCAL_MODEL,
        "required_size_gb": weights.size_gb(weights.REQUIRED_REPOS),
        "optional_size_gb": weights.size_gb(
            r for r in weights.ALL_REPOS if r not in weights.REQUIRED_REPOS),
        "models": models,
        "all_downloaded": all(m["downloaded"] for m in models if m["required"]),
        "optional_downloaded": all(m["downloaded"] for m in models if not m["required"]),
        "download": download,
    }


@router.get("/local-models/readiness")
def local_readiness(
    model: Optional[str] = Query(None, description="轉錄頁選的本機模型；省略＝預設模型"),
):
    """轉錄頁選本機時先問的事（#11）：現在能不能用這個模型轉錄，不能時的原因與 ``reason``
    （見 :class:`weights.LocalNotReady`），以及裝置選單（#406，見 :func:`_devices`）。

    能不能轉錄和用哪個裝置無關：裝置選單裡能用的都能轉，只差所選模型的套件與模型權重；一個都不能用時才不能轉。
    畫面換裝置不必重問。和轉錄前的檢查是同一套判斷，不載入模型。只在免安裝模式查：Docker 模式的本機轉錄在
    主機的 GPU worker，API 容器看到的不是它的顯卡與模型權重（和設定頁的「測試」相同），回 ``checked: false``，
    轉錄頁不提示也不擋、不顯示裝置選單（#402 Q14），由任務時的檢查把關。
    """
    if not get_settings().is_standalone:
        return {"checked": False, "ready": None, "reason": None, "message": None,
                "devices": [], "default_device": None}
    menu = device_menu.detect(model)
    try:
        menu.pick()
        weights.ensure_installed(model)
    except weights.LocalNotReady as e:
        reason, message = e.reason, str(e)
    else:
        reason = message = None
    return {"checked": True, "ready": reason is None, "reason": reason, "message": message,
            **_devices(model, menu)}


@router.get("/local-models/power")
def local_power():
    """這台電腦現在是不是在用電池（#410）：轉錄頁選 CPU 時，分頁看得到就每隔 10 秒問一次，正在用電池就建議接上電源
    （#402 Q11）。只讀 Windows 的電源狀態（:func:`app.utils.power_status.on_battery`），不跑就緒檢查；沒有電池的電腦、
    讀不到、不是 Windows（Docker 模式的 API 容器）時是 false。"""
    return {"on_battery": power_status.on_battery()}


@router.post("/local-models/download")
def start_local_models_download(
    model: Optional[str] = Query(
        None, description="省略＝預設模型所需；all＝所有本機模型；或指定模型名稱"),
):
    """啟動（或續傳）權重下載。已在下載中或目標已齊備時為 no-op。"""
    global _plan
    repos = _target_repos(model)
    hf_home = Path(get_settings().hf_home)
    with _lock:
        if _state["state"] == "downloading":
            return {"started": False, "reason": "already-downloading"}

        missing = [r for r in repos if not weights.repo_is_ready(r)]
        if not missing:
            _state.update(state="completed", error=None)
            return {"started": False, "reason": "already-downloaded"}

        hf_home.mkdir(parents=True, exist_ok=True)
        need_gb = weights.size_gb(missing) + _FREE_SPACE_MARGIN_GB
        free = shutil.disk_usage(hf_home).free
        if free < need_gb * 1024 ** 3:
            raise HTTPException(
                status_code=400,
                detail=f"磁碟空間不足：需要約 {need_gb:.0f} GB，"
                       f"目前剩餘 {free / 1024 ** 3:.1f} GB",
            )

        _state.update(
            state="downloading", target=model or weights.DEFAULT_LOCAL_MODEL, error=None,
            repo_index=0, repo_count=len(missing), current_repo=None,
            downloaded_bytes=None, total_bytes=None)
        _plan = None
    threading.Thread(
        target=_download_worker, args=(missing,), daemon=True,
        name="hf-weights-download").start()
    return {"started": True, "repos": missing}
