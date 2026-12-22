"""本機有任務時不讓電腦自動睡眠的寬限時間（#411）：KeepAwake 本身，只測計時器晚到這個邊界。

其他行為（任務開始時要求、結束後過了寬限時間才撤銷、接著跑的任務中間不撤銷）透過 API 測，見
tests/integration/test_keep_awake.py 與 Docker 模式的 test_docker_mode_dispatch.py、test_celery_task.py。

寬限時間的計時器在別的執行緒呼叫。新的任務開始、取消計時器時，計時器可能已經在呼叫的路上、正在等鎖
（``threading.Timer.cancel`` 擋不住），所以這裡的假計時器取消不了，由測試決定什麼時候呼叫。
"""
from app.runtime.keep_awake import KeepAwake
from tests.support.fake_system_power import FakeSystemPower


class LateTimers:
    """取消來不及的計時器：依序記下，由測試呼叫。"""

    def __init__(self):
        self.started = []

    def later(self, seconds, fn):
        self.started.append(fn)
        return lambda: None


def test_a_grace_timer_that_fires_late_does_not_cut_a_newer_grace_period_short():
    power = FakeSystemPower()
    timers = LateTimers()
    keep_awake = KeepAwake(power.stay_awake, later=timers.later)

    keep_awake.hold()()  # 第一個任務結束：寬限時間開始
    keep_awake.hold()()  # 寬限時間內下一個任務開始、又結束：新的寬限時間開始
    first, second = timers.started

    first()  # 第一段寬限時間的計時器晚到
    assert power.awake
    second()
    assert (power.awake, len(power.reasons), power.withdrawn) == (False, 1, 1)
