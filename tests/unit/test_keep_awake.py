"""本機有任務時不讓電腦自動睡眠（#411）：KeepAwake 本身，只測計時器晚到這個邊界（寬限時間的計時器、新式待命的
筆電定期看電源狀態的檢查）。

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
    keep_awake = KeepAwake(power, later=timers.later)

    keep_awake.hold()()  # 第一個任務結束：寬限時間開始
    keep_awake.hold()()  # 寬限時間內下一個任務開始、又結束：新的寬限時間開始
    first, second = timers.started

    first()  # 第一段寬限時間的計時器晚到
    assert power.awake
    second()
    assert (power.awake, len(power.reasons), power.withdrawn) == (False, 1, 1)


class LateChecks:
    """停不下來的定期檢查：依序記下，由測試呼叫。"""

    def __init__(self):
        self.started = []

    def every(self, seconds, fn):
        self.started.append(fn)
        return lambda: None


def test_a_battery_check_that_runs_late_does_not_keep_the_display_on_after_everything_is_withdrawn():
    # 新式待命的筆電定期看電源狀態（#402 Q29）。寬限時間過了、停掉檢查時，那次檢查可能已經在等鎖
    power = FakeSystemPower()
    power.uses_modern_standby = True
    checks = LateChecks()
    keep_awake = KeepAwake(power, later=power.later, every=checks.every)

    keep_awake.hold()()  # 接著電源跑完一個任務：寬限時間開始
    power.end_grace()  # 寬限時間過了：撤銷、停掉檢查
    [check] = checks.started
    power.uses_battery = True  # 拔掉電源
    check()  # 停掉之前就在等鎖的那次檢查，這時才跑

    assert (power.awake, power.display_on) == (False, False)
