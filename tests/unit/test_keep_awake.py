"""取消計時器時，計時器可能已經在呼叫的路上、正在等鎖（``threading.Timer.cancel`` 擋不住），
所以這裡的假計時器取消不了。
"""
from app.runtime.keep_awake import KeepAwake
from tests.support.fake_system_power import FakeSystemPower, ManualTimers


def test_a_grace_timer_that_fires_late_does_not_cut_a_newer_grace_period_short():
    power = FakeSystemPower()
    timers = ManualTimers()
    keep_awake = KeepAwake(power, later=timers.later)

    keep_awake.hold()()
    keep_awake.hold()()
    first, second = timers.started

    first()
    assert power.awake
    second()
    assert (power.awake, len(power.reasons), power.withdrawn) == (False, 1, 1)


class LateChecks:
    def __init__(self):
        self.started = []

    def every(self, seconds, fn):
        self.started.append(fn)
        return lambda: None


def test_a_battery_check_that_runs_late_does_not_keep_the_display_on_after_everything_is_withdrawn():
    power = FakeSystemPower()
    power.uses_modern_standby = True
    checks = LateChecks()
    keep_awake = KeepAwake(power, later=power.later, every=checks.every)

    keep_awake.hold()()
    power.end_grace()
    [check] = checks.started
    power.uses_battery = True
    check()

    assert (power.awake, power.display_on) == (False, False)
