import threading

import pytest

from app.core.config import Settings
from app.runtime import run_mode
from app.runtime.celery_redis import CeleryRedisRunMode
from app.runtime.in_process import InProcessRunMode
from tests.support.waiting import TIMEOUT


@pytest.fixture
def restore_current():
    previous = run_mode.use(None)
    yield
    run_mode.close()
    run_mode.use(previous)


def test_standalone_selects_in_process(tmp_path):
    mode = run_mode.select(Settings(_env_file=None, app_mode="standalone",
                                    data_dir=str(tmp_path)))
    try:
        assert isinstance(mode, InProcessRunMode)
    finally:
        mode.close()


def test_docker_selects_celery_redis():
    mode = run_mode.select(Settings(_env_file=None, app_mode="docker"))
    try:
        assert isinstance(mode, CeleryRedisRunMode)
    finally:
        mode.close()


def test_get_selects_once(restore_current):
    first = run_mode.get()
    assert run_mode.get() is first


def test_use_swaps_the_current_mode(restore_current):
    mode = InProcessRunMode(concurrency=1)
    run_mode.use(mode)
    assert run_mode.get() is mode


def test_get_after_close_fails_instead_of_selecting_a_new_mode(restore_current):
    run_mode.use(InProcessRunMode(concurrency=1))
    run_mode.close()

    with pytest.raises(run_mode.RunModeClosedError):
        run_mode.get()


def test_a_wait_ends_when_closing_starts_not_when_it_is_done(restore_current):
    woken = threading.Event()

    class ClosesAfterTheWait(InProcessRunMode):
        def close(self, wait: bool = False) -> None:
            assert woken.wait(TIMEOUT / 2)
            super().close(wait)

    def wait() -> None:
        with pytest.raises(run_mode.RunModeClosedError):
            run_mode.wait(TIMEOUT)
        woken.set()

    run_mode.use(ClosesAfterTheWait(concurrency=1))
    waiting = threading.Thread(target=wait)
    waiting.start()
    run_mode.close()
    waiting.join()


def test_waiting_works_again_with_a_new_mode_after_closing(restore_current):
    run_mode.use(InProcessRunMode(concurrency=1))
    run_mode.close()
    run_mode.use(InProcessRunMode(concurrency=1))

    run_mode.wait(0.01)


def test_celery_worker_selects_the_run_mode_when_it_starts(restore_current):
    from celery.signals import worker_init

    import app.celery.celery  # noqa: F401

    worker_init.send(sender=None)

    selected = run_mode.use(None)
    if selected is not None:
        selected.close()
    assert isinstance(selected, CeleryRedisRunMode)
