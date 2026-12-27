"""Celery 任務名由 module + 函式名決定，shim 留在原處原名，broker 上的任務名因此不變"""

from celery.signals import task_revoked

from app.celery.celery import celery_app
from app.tasks import heartbeat
from app.tasks.transcribe_core import abandon_transcription, run_transcription


@celery_app.task(bind=True)
def transcribe_media_task(self, task_params_dict: dict):
    with heartbeat.kept(task_params_dict["file_path"]):
        return run_transcription(task_params_dict, self.request.id)


@task_revoked.connect(sender=transcribe_media_task)
def _finish_revoked(request=None, terminated=False, **_) -> None:
    if terminated:
        return
    abandon_transcription(request.args[0], request.id, cancelled=True)
