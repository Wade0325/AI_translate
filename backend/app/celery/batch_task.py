from app.celery.celery import celery_app
from app.tasks.batch_core import run_batch, run_recover


@celery_app.task(bind=True)
def batch_transcribe_task(self, task_params_dict: dict):
    return run_batch(task_params_dict, self.request.id)


@celery_app.task(name="batch_recover_task", bind=True, max_retries=0)
def batch_recover_task(self, batch_id: str, api_key: str):
    return run_recover(batch_id, api_key)
